"""Job snapshot, lifecycle and the optional Analysis command-line handoff."""

import asyncio
import sys
import uuid
from pathlib import Path

from ..adapters.registry import bind
from .loader import load_tasks, snapshot_tasks
from .scheduler import schedule
from .store import is_link, now, read, write, writer
from .trial import Trial


def inspect_job(job):
    status = read(job / "status.json")
    config = read(job / "config.json")
    manifest = read(job / "manifest.json")
    if any(file.get("job_id") != job.name for file in (config, manifest, status)):
        raise ValueError("Job 标识不一致")
    if manifest.get("protocol_version") != "1.0":
        raise ValueError("Job 协议版本不匹配")
    return status, config, manifest


async def initialize(args):
    parent = None
    if args.command == "rejudge":
        parent = args.job.resolve(strict=True)
        old, previous, old_manifest = inspect_job(parent)
        if old["state"] not in ("FINISHED", "CANCELLED"):
            raise ValueError("历史重评要求原 Job 已结束")
        args.repeat = previous["repeat"]
        args.tasks = args.tasks or (parent / "snapshot")
        args.workspace = args.workspace or Path(previous["workspace"])
    workspace = args.workspace.resolve(strict=True)
    if not workspace.is_dir():
        raise ValueError("workspace 必须是已存在的目录")
    source = args.tasks.resolve(strict=True)
    planned = load_tasks(source)
    if parent:
        originals = {item["task_id"]: item for item in old_manifest["tasks"]}
        if {task.task_id for task in planned} != originals.keys():
            raise ValueError("重评要求完整保留原 Task ID 集合")
    adapter = await bind(workspace)
    job = workspace / "jobs" / str(uuid.uuid4())
    if is_link(job.parent):
        raise ValueError("jobs 目录不能是符号链接或目录联接")
    tasks = snapshot_tasks(source, job / "snapshot")
    config = {
        "job_id": job.name,
        "workspace": str(workspace),
        "tasks_path": str(source),
        "target_concurrency": args.target_concurrency,
        "judge_concurrency": args.judge_concurrency,
        "target_timeout": args.target_timeout,
        "judge_timeout": args.judge_timeout,
        "repeat": args.repeat,
        "mode": "rejudge" if parent else "full",
    }
    manifest = {
        "protocol_version": "1.0",
        "job_id": job.name,
        "runtime_type": adapter.type,
        "runtime_version": adapter.runtime_version,
        "instance_id": adapter.instance_id,
        "adapter_version": adapter.version,
        "model_config": adapter.model_config,
        "created_at": now(),
        "tasks": [],
    }
    if parent:
        config["parent_job"] = str(parent)
        manifest["parent_job_id"] = parent.name
    for task in tasks:
        input_hash = originals[task.task_id]["input_hash"] if parent else task.input_hash
        manifest["tasks"].append(
            {
                "task_id": task.task_id,
                "input_hash": input_hash,
                "eval_hash": task.eval_hash,
                "snapshot_path": task.path.relative_to(job).as_posix(),
            }
        )
    write(job / "config.json", config)
    write(job / "manifest.json", manifest)
    write(
        job / "status.json",
        {
            "job_id": job.name,
            "state": "INITIALIZING",
            "updated_at": now(),
            "planned": len(tasks) * args.repeat,
            "terminal": 0,
            "phase_counts": {},
            "report_state": "pending",
        },
    )
    return job, adapter


async def report(job):
    # Public command only. The Run skill itself has no dependency on Analysis internals.
    sibling = Path(__file__).resolve().parents[4] / "tianluo-eval-analysis"
    command = sibling / "scripts/analyze.py"
    if not (sibling / "SKILL.md").is_file() or not command.is_file():
        return {
            "report_state": "unavailable",
            "report_message": "请安装 tianluo-eval-analysis 后重新分析",
        }
    with (job / "analysis.log").open("ab") as log:
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-X", "utf8",
            str(command),
            "--job",
            str(job),
            stdout=log,
            stderr=log,
            stdin=asyncio.subprocess.DEVNULL,
        )
        try:
            async with asyncio.timeout(180):
                code = await process.wait()
        except TimeoutError:
            process.kill()
            await process.wait()
            code = -1
    if code or not all(
        (job / "reports" / name).is_file() for name in ("report.md", "report.html", "summary.json")
    ):
        return {"report_state": "error", "report_message": "报告生成失败，详见 analysis.log"}
    return {"report_state": "generated"}


async def worker(job, worker_id, adapter=None):
    with writer(job):
        status, config, manifest = inspect_job(job)
        if status["state"] in ("CANCELLED", "FINISHED") and status["report_state"] != "pending":
            return status
        try:
            if adapter is None:
                adapter = await bind(Path(config["workspace"]), manifest)
            elif (adapter.type, adapter.instance_id) != (
                manifest["runtime_type"], manifest["instance_id"]
            ):
                raise ValueError("不能确认原运行态实例，已停止恢复")
            tasks = load_tasks(job / "snapshot")
            if [t.task_id for t in tasks] != [t["task_id"] for t in manifest["tasks"]]:
                raise RuntimeError("计划与快照不符")
            trials = [
                Trial(job, t, i, config, adapter)
                for t in tasks
                for i in range(1, config["repeat"] + 1)
            ]
            status = await schedule(job, config, trials, worker_id)
        except Exception as exc:
            status.update(
                state="RECOVERY_REQUIRED",
                worker_id=worker_id,
                updated_at=now(),
                error=str(exc) or type(exc).__name__,
            )
            write(job / "status.json", status)
            raise
        if status["state"] in ("CANCELLED", "FINISHED"):
            try:
                status.update(await report(job))
            except (OSError, ValueError, RuntimeError) as exc:
                status.update(report_state="error", report_message=str(exc))
            status["updated_at"] = now()
            write(job / "status.json", status)
        return status
