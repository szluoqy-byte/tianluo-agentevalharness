"""Freeze a plan once, then run or resume it in the calling process."""

import asyncio
import platform
import shutil
import sys
import uuid
from pathlib import Path

from ..adapters import Adapter, bind
from .loader import load_tasks, snapshot_tasks
from .scheduler import schedule
from .store import is_link, now, read, write, writer
from .trial import Trial

FINAL = {"FINISHED", "CANCELLED"}


def _runtime(workspace, tasks, mode, plan=None):
    # A rejudge may select only script tasks out of a mixed parent Job.
    if mode == "rejudge" and all(task.grading_mode == "script" for task in tasks):
        version = platform.python_version()
        identity = Adapter.fingerprint(sys.executable, version)
        if plan and (plan["runtime_type"] != "local-python" or plan["instance_id"] != identity):
            raise ValueError("无法确认原脚本重评运行环境")
        return None, dict(runtime_type="local-python", runtime_version=version,
                          instance_id=identity, model=None)
    adapter = bind(workspace, plan)
    return adapter, dict(runtime_type=adapter.type, runtime_version=adapter.runtime_version,
                         instance_id=adapter.instance_id, model=adapter.configured_model)


def inspect_job(job):
    status = read(job / "status.json")
    plan = read(job / "manifest.json")
    if status["job_id"] != job.name or plan["job_id"] != job.name:
        raise ValueError("Job 标识不一致")
    if plan.get("mode") not in ("full", "rejudge") or not plan.get("repeat"):
        raise ValueError("缺少有效的 Job 计划")
    return status, plan


def initialize(args):
    parent = originals = None
    changed = getattr(args, "changed", False)
    if args.command == "rejudge":
        if changed and not args.tasks:
            raise ValueError("--changed 需要用 --tasks 指定更新后的任务集")
        parent = args.job.resolve(strict=True)
        status, previous = inspect_job(parent)
        if status["state"] not in FINAL:
            raise ValueError("历史重评要求原 Job 已结束")
        args.repeat = previous["repeat"]
        originals = {item["task_id"]: item for item in previous["tasks"]}
        args.tasks = args.tasks or parent / "snapshot"
        args.workspace = args.workspace or Path(previous["workspace"])
    workspace = args.workspace.resolve(strict=True)
    if not workspace.is_dir() or is_link(workspace / "jobs"):
        raise ValueError("workspace 必须是目录，jobs 不能是链接")
    job = workspace / "jobs" / str(uuid.uuid4())
    tasks = snapshot_tasks(args.tasks, job / "snapshot", previous=originals, changed=changed)
    if not tasks:
        return None
    mode = "rejudge" if parent else "full"
    try:
        adapter, runtime = _runtime(workspace, tasks, mode)
    except BaseException:
        shutil.rmtree(job / "snapshot", ignore_errors=True)
        job.rmdir()
        raise
    plan = {
        "job_id": job.name,
        "workspace": str(workspace),
        "target_concurrency": args.target_concurrency,
        "judge_concurrency": args.judge_concurrency,
        "target_timeout": args.target_timeout,
        "judge_timeout": args.judge_timeout,
        "repeat": args.repeat,
        "mode": mode,
        **runtime,
        "created_at": now(),
        "tasks": [
            {"task_id": t.task_id, "input_hash": originals[t.task_id]["input_hash"] if parent else t.input_hash,
             "eval_hash": t.eval_hash, "grading_mode": t.grading_mode}
            for t in tasks
        ],
    }
    if parent:
        plan.update(parent_job=str(parent), parent_job_id=parent.name, parent_planned=len(originals) * args.repeat)
    write(job / "manifest.json", plan)
    return job, plan, tasks, adapter


def execute(args):
    if args.command == "resume":
        job = args.job.resolve(strict=True)
    else:
        initialized = initialize(args)
        if initialized is None:
            return None, {"state": "NO_CHANGES", "planned": 0}
        job, plan, tasks, adapter = initialized
    with writer(job):
        if args.command == "resume":
            status, plan = inspect_job(job)
            if status["state"] in FINAL:
                return job, status
            tasks = load_tasks(job / "snapshot")
            for task, item in zip(tasks, plan["tasks"], strict=True):
                if (task.task_id != item["task_id"] or task.eval_hash != item["eval_hash"]
                        or task.grading_mode != item.get("grading_mode")
                        or (plan["mode"] == "full" and task.input_hash != item["input_hash"])):
                    raise ValueError(f"计划与快照不符: {task.task_id}")
            adapter, _ = _runtime(Path(plan["workspace"]), tasks, plan["mode"], plan)
        else:
            write(job / "status.json", {
                "job_id": job.name, "state": "INITIALIZING", "updated_at": now(),
                "planned": len(tasks) * plan["repeat"], "terminal": 0,
            })
        print(f"job_dir={job}", file=sys.stderr, flush=True)
        trials = [
            Trial(job, task, i, plan, adapter)
            for task in tasks for i in range(1, plan["repeat"] + 1)
        ]
        return job, asyncio.run(schedule(job, plan, trials))
