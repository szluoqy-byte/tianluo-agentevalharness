"""Drive real OpenCode sessions with a loopback-only scripted model. No external LLM."""

import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
from contextlib import ExitStack, contextmanager
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from cli_environment import PYTHON, isolated_environment, temporary_project

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/tianluo-eval-run/scripts"))
from runtime.processes import detached, stop_tree

HOST_PROMPT = "TL_HOST_START_TICKET"
HOST_COMMAND = f"{PYTHON} .opencode/skills/tianluo-eval-run/scripts/run.py start --tasks ticket"
CHECK = f"{PYTHON} .opencode/skills/grade-sum/scripts/check.py eval-context.json"
EXTRACT = f"{PYTHON} .opencode/skills/grade-notice/scripts/extract.py eval-context.json"
NOTICE = (
    "您好，订单 A102 的取货时间由今天 14:00 延至 16:00。"
    "给您带来不便，十分抱歉。如新时间不便，请回复短信另约。"
)
REVERSED_NOTICE = NOTICE.replace("14:00 延至 16:00", "16:00 提前至 14:00")


def _question():
    def field(name, label):
        return {
            "header": name,
            "question": f"{name}？",
            "options": [{"label": label, "description": "选项"}],
        }

    return "question", {"questions": [field("负责人", "小王"), field("优先级", "P2")]}


def _write(filename, data):
    return "write", {"filePath": filename, "content": json.dumps(data, ensure_ascii=False)}


def _notice_judge(tools):
    if not tools:
        return "skill", {"name": "grade-notice"}
    if len(tools) == 1:
        return "bash", {"command": EXTRACT, "description": "提取短信证据"}
    if len(tools) > 3:
        return "Done"
    try:
        report = json.loads(tools[1])
    except (TypeError, ValueError):
        return "未获得提取脚本的 JSON 输出"
    if "insufficient" in report:
        if report["mode"] == "rejudge" and len(tools) == 2:
            return _write("output/insufficient-evidence.json", {"reason": report["insufficient"]})
        return report["insufficient"]

    checks = report["checks"]
    evidence = ["verifier/notice-checks.json"]
    if checks["file"]:
        evidence.append("target/artifacts/notice.txt")
    failed = [key for key, passed in checks.items() if not passed]
    if failed:
        semantic = {}
        reward = 0
        reason = "脚本检查未通过，跳过语义判定。未通过项为 " + ", ".join(failed)
    else:
        # Only these two texts have a pre-scripted semantic assessment.
        if report["text"] not in (NOTICE, REVERSED_NOTICE):
            return "未配置该短信的离线语义判定"
        correct = report["text"] == NOTICE
        semantic = {"reschedule": correct, "next_step": True}
        reward = 0.5 + 0.25 * sum(semantic.values())
        timing = "明确从 14:00 延至 16:00" if correct else "原时间和新时间写反"
        reason = f"文件、长度和字段均通过脚本检查。{timing}，已致歉并说明可回复短信另约。"
    if len(tools) == 2:
        return _write("output/reward.json", {"reward": reward})
    return _write(
        "output/reward-details.json",
        {
            "verdict": "pass" if reward == 1 else "fail",
            "reason": reason,
            "semantic": semantic,
            "evidence": evidence,
        },
    )


def _response(messages):
    prompt = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "")
    tools = [m["content"] for m in messages if m["role"] == "tool"]
    if not isinstance(prompt, str):
        return "OK"
    if prompt == HOST_PROMPT:
        if not tools:
            return "skill", {"name": "tianluo-eval-run"}
        if len(tools) == 1:
            return "bash", {"command": HOST_COMMAND, "description": "Start one local test"}
        return "Started"
    if prompt.startswith("TL_USER"):
        request = json.loads(prompt.splitlines()[-1])
        if request["event"] == "question":
            return '{"action":"reply","answers":[["小王"],["P2"]]}'
        if request["messages"][-1]["text"] == "请提供负责人和优先级。":
            return '{"action":"reply","text":"小王，P2。"}'
        return '{"action":"stop"}'
    if prompt.startswith("TL_JUDGE"):
        if "grade-notice" in prompt:
            return _notice_judge(tools)
        if "grade-sum" in prompt:
            if not tools:
                return "skill", {"name": "grade-sum"}
            if len(tools) == 1:
                return "bash", {"command": CHECK, "description": "local test only"}
            return "Done"
        if not tools:
            return "skill", {"name": "evaluate-local-ticket"}
        if len(tools) == 1:
            return _write("output/reward.json", {"reward": 1.0})
        if len(tools) == 2:
            return _write(
                "output/reward-details.json", {"verdict": "pass", "reason": "offline test"}
            )
        return "Done"
    if "notice.txt" in prompt:
        if not tools:
            text = REVERSED_NOTICE if prompt.startswith("时间写反") else NOTICE
            return "write", {"filePath": "notice.txt", "content": text + "\n"}
        return "已在本地起草取货短信，未发送。"
    if "登录页白屏" in prompt:
        if prompt.startswith("普通追问"):
            return "请提供负责人和优先级。"
        if not tools:
            return _question()
        if len(tools) == 1 and "小王" in str(tools[0]) and "P2" in str(tools[0]):
            return _write(
                "ticket.json", {"title": "登录页白屏", "assignee": "小王", "priority": "P2"}
            )
        return "登记完成。"
    if "17 + 25" in prompt:
        return "41" if prompt.startswith("错误答案") else "42"
    if prompt == "小王，P2。":
        if not tools:
            return _write(
                "ticket.json", {"title": "登录页白屏", "assignee": "小王", "priority": "P2"}
            )
        return "登记完成。"
    if prompt == "please ask" and not tools:
        return _question()
    if prompt == "ask permission" and not tools:
        return "bash", {"command": "echo hello", "description": "test permissions"}
    return "Done" if tools else "answer: " + prompt


class ScriptedModel(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["content-length"])))
        self.server.requests.append(request)
        result = _response(request["messages"])
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def send(delta, finish=None):
            data = {
                "id": "chatcmpl-1",
                "object": "chat.completion.chunk",
                "created": int(time.time()),
                "model": "test-model",
                "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
            }
            self.wfile.write(b"data: " + json.dumps(data).encode() + b"\n\n")

        send({"role": "assistant"})
        if isinstance(result, str):
            send({"content": result})
            send({}, "stop")
        else:
            name, args = result
            call = {"name": name, "arguments": json.dumps(args)}
            send(
                {
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": "call_" + secrets.token_hex(6),
                            "type": "function",
                            "function": call,
                        }
                    ]
                }
            )
            send({}, "tool_calls")
        self.wfile.write(b"data: [DONE]\n\n")


@contextmanager
def local_opencode(*, native=False, embedded=False):
    with ExitStack() as stack:
        root = Path(stack.enter_context(temporary_project())).resolve()
        server = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), ScriptedModel))
        server.requests = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        stack.callback(server.shutdown)
        with socket.socket() as tmp:
            tmp.bind(("127.0.0.1", 0))
            port = tmp.getsockname()[1]
        config = {
            "model": "test/test-model",
            "small_model": "test/test-model",
            "permission": {
                "bash": {
                    "*": "ask",
                    HOST_COMMAND: "allow",
                    CHECK: "allow",
                    EXTRACT: "allow",
                }
            },
            "enabled_providers": ["test"],
            "provider": {
                "test": {
                    "npm": "@ai-sdk/openai-compatible",
                    "name": "Loopback",
                    "options": {
                        "baseURL": f"http://127.0.0.1:{server.server_port}/v1",
                        "apiKey": "local",
                    },
                    "models": {"test-model": {"name": "Scripted"}},
                }
            },
        }
        password = secrets.token_hex(16)
        env = {
            **isolated_environment(root),
            "XDG_CACHE_HOME": str(root / "cache"),
            "XDG_DATA_HOME": str(root / "data"),
            "XDG_CONFIG_HOME": str(root / "config"),
            "XDG_STATE_HOME": str(root / "state"),
            "OPENCODE_CONFIG_CONTENT": json.dumps(config),
            "OPENCODE_SERVER_PASSWORD": password,
            "OPENCODE_DISABLE_MODELS_FETCH": "1",
            "OPENCODE_DISABLE_AUTOUPDATE": "1",
            "OPENCODE_DISABLE_DEFAULT_PLUGINS": "1",
            "OPENCODE_ENABLE_QUESTION_TOOL": "1",
            "OPENCODE_EXPERIMENTAL_DISABLE_FILEWATCHER": "1",
            "HTTP_PROXY": "http://127.0.0.1:1",
            "HTTPS_PROXY": "http://127.0.0.1:1",
            "NO_PROXY": "127.0.0.1,localhost",
        }
        if native:
            env.pop("OPENCODE_ENABLE_QUESTION_TOOL")
        if embedded:
            env.pop("OPENCODE_SERVER_PASSWORD")
            with patch.dict(os.environ, env, clear=True):
                yield root, server.requests
            return
        command = [
            shutil.which("opencode"),
            "serve",
            "--hostname",
            "127.0.0.1",
            "--port",
            str(port),
            "--pure",
        ]
        process = subprocess.Popen(command, cwd=root, env=env, stdout=subprocess.DEVNULL, **detached())

        def cleanup():
            if process.poll() is not None:
                return
            try:
                stop_tree(process.pid)
                process.wait(timeout=5)
            except (OSError, RuntimeError, subprocess.TimeoutExpired):
                process.kill()
                process.wait()

        stack.callback(cleanup)
        # Keep the runner as isolated as the fixture server, also in demo.py.
        env["TL_LARGE_TESTS"] = os.getenv("TL_LARGE_TESTS", "0")
        stack.enter_context(patch.dict(os.environ, env, clear=True))
        stack.enter_context(
            patch.dict(
                os.environ,
                {
                    "TL_OPENCODE_URL": f"http://127.0.0.1:{port}",
                    "TL_CLAUDE_CODE_BIN": "",
                    "CLAUDE_CODE_SESSION_ID": "",
                    "CLAUDECODE": "",
                    "OPENCODE_SERVER_USERNAME": "opencode",
                    "OPENCODE_SERVER_PASSWORD": password,
                },
            )
        )
        for _ in range(100):
            if process.poll() is not None:
                raise RuntimeError("OpenCode failed to start")
            conn = HTTPConnection("127.0.0.1", port, timeout=0.5)
            try:
                conn.request("GET", "/global/health")
                if conn.getresponse().status in (200, 401):
                    break
            except OSError:
                time.sleep(0.1)
            finally:
                conn.close()
        else:
            raise RuntimeError("OpenCode did not become ready")
        yield root, server.requests
