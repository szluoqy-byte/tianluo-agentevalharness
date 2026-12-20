#!/usr/bin/env python3
"""Generate a read-only analysis of one Job or compare two Jobs."""

import argparse
import json
import os
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from protocol import load_job, safe
from report import render
from summary import compare, summarize


def publish(data, job, candidate):
    reports = safe(job / "reports")
    reports.mkdir(exist_ok=True)
    kind = "compare" if candidate else ("partial" if data["partial"] else "reanalysis")
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S.%fZ")
    names = {"summary": "summary.json", "markdown": "report.md", "html": "report.html"}
    with tempfile.TemporaryDirectory(dir=reports, prefix=".building-") as temporary:
        stage = Path(temporary)
        version = reports / f"{kind}-{stamp}-{stage.name[-8:]}"
        destination = reports
        if kind != "reanalysis" or any(
            safe(reports / n).exists() for n in names.values()
        ):
            destination = version

        def prepare(path):
            markdown, page = render(data, job, path, candidate)
            summary = json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2)
            for name, content in (
                ("markdown", markdown),
                ("html", page),
                ("summary", summary + "\n"),
            ):
                with (stage / names[name]).open("w", encoding="utf-8", newline="\n") as stream:
                    stream.write(content)
                    stream.flush()
                    os.fsync(stream.fileno())

        prepare(destination)
        # Publish the original filenames exactly once, even with simultaneous readers/writers.
        # summary.json is the completion marker. Never replace another invocation's files.
        if destination == reports:
            published = []
            try:
                for name in ("html", "markdown", "summary"):
                    target = reports / names[name]
                    source = stage / names[name]
                    if os.name == "nt":
                        # Windows rename fails on a collision and works without hard links.
                        source.rename(target)
                    else:
                        os.link(source, target)
                    published.append(target)
            except OSError as exc:
                for target in published:
                    target.unlink()
                if not isinstance(exc, FileExistsError):
                    raise
                destination = version
                prepare(version)
        if destination == version:
            stage.rename(destination)
    return {"report_dir": str(destination), **{k: str(destination / v) for k, v in names.items()}}


def main():
    parser = argparse.ArgumentParser(description="天罗 Job 分析或对比。不会创建任何会话。")
    parser.add_argument(
        "--job", type=Path, required=True, help="要分析的 Job 目录，双 Job 时作为基线"
    )
    parser.add_argument("--compare", type=Path, help="可选的对照 Job 目录，变化按对照减基线计算")
    args = parser.parse_args()
    try:
        job = safe(args.job.expanduser()).resolve(strict=True)
        candidate = safe(args.compare.expanduser()).resolve(strict=True) if args.compare else None
        data = summarize(load_job(job))
        if candidate:
            data = compare(data, summarize(load_job(candidate)))
        paths = publish(data, job, candidate)
    except (OSError, ValueError, OverflowError, RecursionError) as exc:
        print(f"无法生成报告 · {exc}", file=sys.stderr)
        return 1
    print(json.dumps(paths, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    sys.exit(main())
