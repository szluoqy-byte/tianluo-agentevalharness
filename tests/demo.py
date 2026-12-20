"""Drive the real Run CLI with OpenCode and the loopback model, preserving the Job."""

import argparse
import json
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest.mock import patch

import opencode_fixture

ROOT = Path(__file__).resolve().parents[1]


def is_initial_turn(prompt):
    # All turns contain the same policy. Only the first payload includes the definition.
    return "user_definition" in json.loads(prompt.splitlines()[-1])


def interrupt_and_resume(cmd, tmp):
    """Interrupt our own worker after a durable submit. Keep the same OpenCode server."""
    waiting, release = threading.Event(), threading.Event()
    respond = opencode_fixture._response

    def hold_first_user_turn(messages):
        prompt = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "")
        if isinstance(prompt, str) and prompt.startswith("TL_USER") and is_initial_turn(prompt):
            waiting.set()
            release.wait(30)
        return respond(messages)

    with patch.object(opencode_fixture, "_response", hold_first_user_turn):
        with subprocess.Popen([*cmd, "--foreground"], cwd=tmp, stdout=subprocess.PIPE) as process:
            try:
                if not waiting.wait(25):
                    sys.exit("未观察到模拟用户请求，无法验证中断恢复")
                jobs = Path(cmd[cmd.index("--workspace") + 1]) / "jobs"
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    for status in jobs.glob("*/status.json"):
                        info = json.loads(status.read_text(encoding="utf-8-sig"))
                        if info.get("worker_pid") != process.pid or info["state"] != "RUNNING":
                            continue
                        checkpoint = status.parent / "trials/ticket-002/trial-001/checkpoint.json"
                        if checkpoint.exists() and "user" in json.loads(checkpoint.read_text(encoding="utf-8-sig")).get(
                            "sent", {}
                        ):
                            job = status.parent
                            break
                    else:
                        time.sleep(0.05)
                        continue
                    break
                else:
                    sys.exit("未获得该进程的提交回执")
            finally:
                if process.poll() is None:
                    process.terminate()
                process.wait(timeout=5)
                release.set()
        resumed = subprocess.run(
            [*cmd[:2], "resume", "--job", str(job), "--foreground"],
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
        "--restart-worker", action="store_true", help="在本次工单交互中断开并恢复测试进程"
    )
    args = parser.parse_args()
    workspace = args.workspace.resolve(strict=True)
    if not shutil.which("opencode") or not shutil.which(opencode_fixture.PYTHON.split()[0]):
        parser.error("请先在 PATH 中提供 OpenCode v1 和 Python 3.11+")
    if args.count < 1:
        parser.error("至少需要 1 个任务")

    if args.restart_worker and args.count not in (2, 3):
        parser.error("中断演示仅接受 2 或 3 个样例")
    with opencode_fixture.local_opencode() as (tmp, _):
        tasks = tmp / "dataset/tasks"
        cases = [("single", "total"), ("ticket", "ticket"), ("hybrid", "notice")]
        for index in range(args.count):
            dataset, name = cases[index % len(cases)]
            task = tasks / f"{name}-{index + 1:03d}"
            shutil.copytree(ROOT / "examples" / dataset / "tasks" / f"{name}-001", task)
        # The server, source assets and credentials live only as long as this local fixture.
        cmd = [
            sys.executable,
            str(ROOT / "skills/tianluo-eval-run/scripts/run.py"),
            "start",
            "--workspace",
            str(workspace),
            "--tasks",
            str(tasks),
        ]
        if args.restart_worker:
            job = interrupt_and_resume(cmd, tmp)
        else:
            started = subprocess.run(cmd, cwd=tmp, encoding="utf-8", capture_output=True, check=False)
            if started.returncode:
                sys.exit(started.stderr or started.stdout)
            job = Path(json.loads(started.stdout)["job_dir"])
        print(f"OpenCode 离线演示 · {job}", flush=True)
        deadline = time.monotonic() + max(90, 5 * args.count)
        while True:
            state = json.loads((job / "status.json").read_text(encoding="utf-8-sig"))
            if state["state"] in ("FAILED", "RECOVERY_REQUIRED", "CANCELLED"):
                sys.exit(str(state))
            if state["state"] == "FINISHED" and state["report_state"] != "pending":
                break
            if time.monotonic() > deadline:
                sys.exit("演示等待超时，请核查该 Job 的状态和日志")
            time.sleep(0.25)
        if state["report_state"] != "generated":
            sys.exit(str(state))
        verify_archive(job, args.count, args.restart_worker)


def verify_archive(job, count, restarted):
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
    summary = json.loads((job / "reports/summary.json").read_text(encoding="utf-8-sig"))
    print(f"已归档 {summary['terminal']} 条，通过 {summary['passed']} 条")
    print(job / "reports/report.html")
    if summary["passed"] != count:
        sys.exit("本地样例有未通过项，详见报告。")
    if count >= 3:
        trial = job / "trials/notice-003/trial-001"
        facts = json.loads((trial / "verifier/notice-checks.json").read_text(encoding="utf-8-sig"))
        details = json.loads((trial / "verifier/reward-details.json").read_text(encoding="utf-8-sig"))
        if (
            not all(facts["checks"].values())
            or facts["text"] != (trial / "target/artifacts/notice.txt").read_text(encoding="utf-8-sig").strip()
            or details["semantic"] != {"reschedule": True, "next_step": True}
        ):
            sys.exit("混合评分与短信交付物不一致")


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    main()
