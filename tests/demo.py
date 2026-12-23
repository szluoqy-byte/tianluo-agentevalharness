"""Drive the real Run CLI with OpenCode and the loopback model, preserving the Job."""

import argparse
import json
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from unittest.mock import patch

import opencode_fixture

ROOT = Path(__file__).resolve().parents[1]


def is_initial_turn(prompt):
    # Only the initial payload carries the role definition.
    return "user_definition" in json.loads(prompt.splitlines()[-1])


def interrupt_and_resume(cmd, tmp):
    """Interrupt our own Run process after a durable submit. Leave the in-flight CLI turn running."""
    waiting, release = threading.Event(), threading.Event()
    respond = opencode_fixture._response

    def hold_first_user_turn(messages):
        prompt = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "")
        if isinstance(prompt, str) and prompt.startswith("TL_USER") and is_initial_turn(prompt):
            waiting.set()
            release.wait(30)
        return respond(messages)

    with patch.object(opencode_fixture, "_response", hold_first_user_turn):
        with subprocess.Popen(cmd, cwd=tmp, stderr=subprocess.PIPE, encoding="utf-8") as process:
            try:
                if not waiting.wait(25):
                    sys.exit("未观察到模拟用户请求，无法验证中断恢复")
                line = process.stderr.readline().strip()
                if not line.startswith("job_dir="):
                    sys.exit(f"未获得 Job 目录 · {line}")
                job = Path(line.removeprefix("job_dir="))
                checkpoint = job / "trials/ticket-002/trial-001/checkpoint.json"
                if json.loads(checkpoint.read_bytes())["sessions"]["user"]["count"] != 1:
                    sys.exit("未获得模拟用户首轮提交回执")
            finally:
                if process.poll() is None:
                    process.terminate()
                process.wait(timeout=5)
                release.set()
        resumed = subprocess.run(
            [*cmd[:2], "resume", "--job", str(job)],
            cwd=tmp,
            encoding="utf-8",
            capture_output=True,
            check=False,
            timeout=75,
        )
        if resumed.returncode:
            sys.exit(resumed.stderr or resumed.stdout)
        return job


def main():
    parser = argparse.ArgumentParser(description="本机 OpenCode 离线演示。使用固定响应模型。")
    parser.add_argument("--workspace", type=Path, default=Path.cwd())
    parser.add_argument(
        "--count", type=int, default=2, help="依次演示求和、工单、混合评分，默认仅前两个"
    )
    parser.add_argument(
        "--interrupt", action="store_true", help="在本次工单交互中断开并恢复测试进程"
    )
    args = parser.parse_args()
    workspace = args.workspace.resolve(strict=True)
    if not shutil.which("opencode") or not shutil.which(opencode_fixture.PYTHON.split()[0]):
        parser.error("请先在 PATH 中提供 OpenCode v1 和 Python 3.11+")
    if args.count < 1:
        parser.error("至少需要 1 个任务")

    if args.interrupt and args.count not in (2, 3):
        parser.error("中断演示仅接受 2 或 3 个样例")
    with opencode_fixture.local_opencode() as (tmp, _):
        tasks = tmp / "dataset/tasks"
        cases = [("single", "total"), ("ticket", "ticket"), ("hybrid", "notice")]
        for index in range(args.count):
            dataset, name = cases[index % len(cases)]
            task = tasks / f"{name}-{index + 1:03d}"
            shutil.copytree(ROOT / "examples" / dataset / "tasks" / f"{name}-001", task)
        # The local model, source assets and credentials live only as long as this local fixture.
        cmd = [
            sys.executable,
            str(ROOT / "skills/tianluo-eval-run/scripts/run.py"),
            "start",
            "--workspace",
            str(workspace),
            "--tasks",
            str(tasks),
        ]
        if args.interrupt:
            job = interrupt_and_resume(cmd, tmp)
        else:
            started = subprocess.run(cmd, cwd=tmp, encoding="utf-8", capture_output=True, check=False)
            if started.returncode:
                sys.exit(started.stderr or started.stdout)
            job = Path(json.loads(started.stdout)["job_dir"])
        print(f"OpenCode 离线演示 · {job}", flush=True)
        state = json.loads((job / "status.json").read_bytes())
        if state["state"] != "FINISHED":
            sys.exit(str(state))
        cli = ROOT / "skills/tianluo-eval-analysis/scripts/analyze.py"
        reports = subprocess.check_output([sys.executable, cli, "--job", job, "--report"])
        verify_archive(job, args.count, args.interrupt, json.loads(reports))


def verify_archive(job, count, restarted, reports):
    if restarted:
        trial = job / "trials/ticket-002/trial-001"
        record = json.loads((trial / "user/session/session.json").read_text(encoding="utf-8-sig"))
        prompts = [
            part["text"]
            for msg in record["messages"]
            if msg["info"]["role"] == "user"
            for part in msg["parts"]
            if part.get("type") == "text" and part["text"].startswith("TL_USER")
        ]
        dialogue = json.loads((trial / "target/conversation.json").read_text(encoding="utf-8-sig"))
        if sum(map(is_initial_turn, prompts)) != 1 or dialogue["reply_count"] != 1:
            sys.exit("模拟用户的初始请求或答复次数不符合预期")
        print("已在模拟用户等待回复时中断并恢复，首轮请求仅发送一次。")
    summary = json.loads(Path(reports["summary"]).read_bytes())
    print(f"已归档 {summary['terminal']} 条，通过 {summary['passed']} 条")
    print(reports["html"])
    if summary["passed"] != count:
        sys.exit("本地样例有未通过项，详见报告。")
    trial = job / "trials/total-001/trial-001"
    score = json.loads((trial / "result.json").read_bytes())
    receipt = json.loads((trial / "judge.json").read_bytes())
    if score["grading_mode"] != "script" or receipt["exit_code"] != 0 or (trial / "judge/session").exists():
        sys.exit("求和任务应仅由 Run 直接执行 judge.py 判分")
    if count >= 3:
        trial = job / "trials/notice-003/trial-001"
        facts = json.loads((trial / "work/judge/output/notice-checks.json").read_text(encoding="utf-8-sig"))
        details = json.loads((trial / "result.json").read_bytes())
        if (
            not all(facts["checks"].values())
            or facts["text"] != (trial / "target/artifacts/notice.txt").read_text(encoding="utf-8-sig").strip()
            or details["reward"] != 1 or "14:00 延至 16:00" not in details["reason"]
            or (trial / "work/judge/output/reward.json").exists()
        ):
            sys.exit("混合评分与短信交付物不一致")


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    main()
