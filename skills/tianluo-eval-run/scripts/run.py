#!/usr/bin/env python3
"""TianLuo public CLI. A detached worker exclusively owns each job."""

import argparse
import asyncio
import json
import math
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

from runtime.adapters.base import WorkerContext
from runtime.adapters.registry import bind
from runtime.core.job import initialize, inspect_job, worker
from runtime.core.store import now, read, write, writer
from runtime.processes import worker_options


def positive(n):
    if int(n) < 1:
        raise argparse.ArgumentTypeError("必须是正整数")
    return int(n)


def seconds(n):
    if not math.isfinite(float(n)) or float(n) <= 0:
        raise argparse.ArgumentTypeError("超时必须为正的有限秒数")
    return float(n)


def parse():
    parser = argparse.ArgumentParser(description="TianLuo 评测 Job")
    commands = parser.add_subparsers(dest="command", required=True)
    for action in ("start", "rejudge", "status", "cancel", "resume", "_worker"):
        sub = commands.add_parser(action)
        if action != "start":
            sub.add_argument("--job", required=True, type=Path)
        if action in ("start", "rejudge"):
            sub.add_argument("--tasks", type=Path, required=action == "start")
            sub.add_argument(
                "--workspace", type=Path, default=Path.cwd() if action == "start" else None
            )
            sub.add_argument("--target-concurrency", type=positive, default=10)
            sub.add_argument("--judge-concurrency", type=positive, default=5)
            sub.add_argument("--target-timeout", type=seconds)
            sub.add_argument("--judge-timeout", type=seconds)
        if action == "start":
            sub.add_argument("--repeat", type=positive, default=1)
        if action in ("start", "rejudge", "resume"):
            sub.add_argument("--foreground", action="store_true", help="前台等待 Job 和报告完成")
        if action == "_worker":
            sub.add_argument("--id", required=True)
    return parser.parse_args()


def launch(job, foreground, adapter):
    identity = uuid.uuid4().hex
    if foreground:
        return asyncio.run(worker(job, identity, adapter))
    # Resolve the host while still in its process tree. The worker can outlive this shell.
    env, fds = adapter.worker_context() if isinstance(adapter, WorkerContext) else ({}, ())
    with (job / "worker.log").open("ab") as log, worker_options(fds) as options:
        child = subprocess.Popen(
            [
                sys.executable,
                "-X", "utf8",
                str(Path(__file__).resolve()),
                "_worker",
                "--job",
                str(job),
                "--id",
                identity,
            ],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            env={**os.environ, **env},
            close_fds=True,
            **options,
        )
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        status = read(job / "status.json")
        if status.get("worker_id") == identity:
            return status
        if child.poll() is not None:
            break
        time.sleep(0.05)
    raise RuntimeError(f"worker 未确认启动，请检查 {job}/worker.log 和 status，不要重新提交任务")


def main(args):
    if args.command in ("start", "rejudge"):
        job, adapter = asyncio.run(initialize(args))
        status = launch(job, args.foreground, adapter)
    else:
        job = args.job.resolve(strict=True)
        status, config, manifest = inspect_job(job)
        final = status["state"] in ("FINISHED", "CANCELLED")
        if args.command == "_worker":
            status = asyncio.run(worker(job, args.id))
        elif args.command == "cancel" and not final:
            write(job / "cancel.json", {"requested_at": now(), "reason": "用户请求取消"})
            status["cancellation_requested"] = True
        elif args.command == "resume" and (not final or status["report_state"] == "pending"):
            with writer(job):
                pass  # Fast preflight. The child acquires its own lifetime lock.
            adapter = asyncio.run(bind(Path(config["workspace"]), manifest))
            status = launch(job, args.foreground, adapter)
        elif args.command == "status" and not final:
            try:
                with writer(job):
                    status["state"] = "RECOVERY_REQUIRED"
                    status["message"] = "当前没有写入中的 worker，请核查后执行 resume"
            except RuntimeError:
                pass
    print(json.dumps({"job_dir": str(job), **status}, ensure_ascii=False))
    return int(status["state"] in ("RECOVERY_REQUIRED", "FAILED") and args.command != "status")


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    os.umask(0o077)
    try:
        sys.exit(main(parse()))
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        message = str(exc)
        if getattr(exc, "winerror", None) == 206 or "[WinError 206]" in message:
            message += "。请缩短工作空间和资产路径，并检查系统的长路径设置"
        print(json.dumps({"error": message}, ensure_ascii=False), file=sys.stderr)
        sys.exit(2)
