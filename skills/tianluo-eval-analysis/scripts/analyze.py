#!/usr/bin/env python3
"""Generate a read-only analysis of one Job or compare two Jobs."""

import argparse
import json
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

if sys.flags.safe_path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from protocol import load_job, safe
from summary import compare, summarize, trial_state


def overview(data):
    """Return aggregates and a few locations for follow-up, without copying evidence."""
    if "pairs" in data:
        pairs = data.pop("pairs")
        data["baseline"] = overview(data["baseline"])
        data["candidate"] = overview(data["candidate"])
        data["examples"] = [
            p for p in pairs if p["transition"] in ("pass_to_fail", "fail_to_pass")
        ][:3]
    else:
        data.pop("tasks")
        if "stability" in data:
            data["stability"].pop("tasks")
        rows = data.pop("trials")
        examples = {}
        for row in rows:
            state = trial_state(row)
            if row["cleanup_status"] == "failed":
                state = "CLEANUP_FAILED"
            if state != "PASS" and state not in examples:
                examples[state] = {"task_id": row["task_id"], "repeat_index": row["repeat_index"]}
        data["examples"] = examples
    return data


def publish(data, job, candidate):
    from report import render

    reports = safe(job / "reports")
    reports.mkdir(exist_ok=True)
    kind = "compare" if candidate else ("partial" if data["partial"] else "job")
    names = {"summary": "summary.json", "markdown": "report.md", "html": "report.html"}
    # Publish the directory once. Simultaneous callers never share or overwrite files.
    with tempfile.TemporaryDirectory(dir=reports, prefix=".building-") as temporary:
        stage = Path(temporary)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        destination = reports / f"{kind}-{stamp}-{stage.name[-8:]}"
        markdown, page = render(data, job, destination, candidate)
        summary = json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2)
        for key, content in (("markdown", markdown), ("html", page), ("summary", summary + "\n")):
            (stage / names[key]).write_text(content, encoding="utf-8", newline="\n")
        stage.rename(destination)
    return {"report_dir": str(destination), **{k: str(destination / v) for k, v in names.items()}}


def main():
    parser = argparse.ArgumentParser(description="天罗 Job 分析或对比。不会创建任何会话。")
    parser.add_argument(
        "--job", type=Path, required=True, help="要分析的 Job 目录，双 Job 时作为基线"
    )
    parser.add_argument("--compare", type=Path, help="可选的对照 Job 目录，变化按对照减基线计算")
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--report", action="store_true", help="另存完整 JSON、Markdown 和 HTML 报告并返回路径")
    output.add_argument("--details", action="store_true", help="在终端返回全部任务、试次和配对明细")
    args = parser.parse_args()
    try:
        job = safe(args.job.expanduser()).resolve(strict=True)
        candidate = safe(args.compare.expanduser()).resolve(strict=True) if args.compare else None
        data = summarize(load_job(job))
        if candidate:
            data = compare(data, summarize(load_job(candidate)))
        if args.report:
            data = publish(data, job, candidate)
        elif not args.details:
            data = overview(data)
        print(json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")))
    except (OSError, ValueError, OverflowError, RecursionError) as exc:
        print(f"无法分析 Job · {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    sys.exit(main())
