#!/usr/bin/env python3
"""TianLuo public CLI. The host owns the command lifetime."""

import argparse
import json
import math
import os
import sys
from pathlib import Path

if sys.flags.safe_path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from runtime.adapters import catalog
from runtime.core.job import FINAL, execute, inspect_job
from runtime.core.store import now, read, write, writer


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
    adapters = commands.add_parser("adapters", help="查看可用运行态和本机配置说明，不连接宿主")
    adapters.add_argument("name", nargs="?", help="指定适配器 ID 查看详细用法")
    for action in ("start", "rejudge", "status", "cancel", "resume"):
        sub = commands.add_parser(action)
        if action != "start":
            sub.add_argument("--job", required=True, type=Path)
        if action in ("start", "rejudge"):
            sub.add_argument(
                "--tasks", type=Path, required=action == "start",
                help="评测集、tasks 目录或 tasks 下的一条任务",
            )
            sub.add_argument(
                "--workspace", type=Path, default=Path.cwd() if action == "start" else None
            )
            sub.add_argument("--target-concurrency", type=positive, default=10)
            sub.add_argument("--judge-concurrency", type=positive, default=5, help="脚本和 Judge 共用的评分并发上限")
            sub.add_argument("--target-timeout", type=seconds)
            sub.add_argument("--judge-timeout", type=seconds, help="单次评分时限（秒），适用于脚本和 Judge")
        if action == "start":
            sub.add_argument("--repeat", type=positive, default=1)
        if action == "rejudge":
            sub.add_argument("--changed", action="store_true", help="只重评 --tasks 中评分资产有变化的任务")
    return parser.parse_args()


def main(args):
    if args.command == "adapters":
        specs = catalog()
        if args.name and args.name not in specs:
            raise ValueError("未知适配器，请用 run.py adapters 查看可用运行态")
        for name, spec in specs.items():
            if not args.name or name == args.name:
                active = " [匹配]" if spec.matches() else ""
                serial = "  串行" if spec.serial else ""
                print(f"{name}{active}  {spec.title}  {', '.join(spec.signals)}{serial}")
                if args.name:
                    print(spec.guide.partition("\n")[2].strip())
        return 0
    if args.command in ("start", "rejudge", "resume"):
        job, status = execute(args)
    else:
        job = args.job.resolve(strict=True)
        status, _ = inspect_job(job)
        if status["state"] not in FINAL:
            if args.command == "cancel":
                write(job / "cancel.json", {"requested_at": now()})
                status["cancellation_requested"] = True
            else:
                try:
                    with writer(job):
                        status = read(job / "status.json")
                        if status["state"] not in FINAL:
                            status["state"] = "RECOVERY_REQUIRED"
                            status["message"] = "执行进程已退出，请核查后执行 resume"
                except RuntimeError:
                    pass  # The current writer owns the lock.
    print(json.dumps({"job_dir": str(job) if job else None, **status}, ensure_ascii=False, separators=(",", ":")))
    return int(status["state"] == "RECOVERY_REQUIRED" and args.command != "status")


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
