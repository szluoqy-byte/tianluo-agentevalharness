"""Drive real OpenCode sessions with a loopback-only scripted model. No external LLM."""

import json
import os
import secrets
import shutil
import threading
import time
from contextlib import ExitStack, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from cli_environment import PYTHON, isolated_environment, requested_judge_skill, temporary_project

HOST_PROMPT = "TL_HOST_START_TICKET"
HOST_COMMAND = f"{PYTHON} .opencode/skills/tianluo-eval-run/scripts/run.py start --tasks ticket"
NOTICE = (
    "您好，订单 A102 的取货时间由今天 14:00 延至 16:00。"
    "给您带来不便，十分抱歉。如新时间不便，请回复短信另约。"
)
REVERSED_NOTICE = NOTICE.replace("14:00 延至 16:00", "16:00 提前至 14:00")


def _write(filename, data):
    return "write", {"filePath": filename, "content": json.dumps(data, ensure_ascii=False)}


def _extract_command(name):
    return f"{PYTHON} .opencode/skills/{name}/scripts/extract.py eval-context.json"


def _notice_judge(name, tools):
    if len(tools) == 1:
        return "bash", {"command": _extract_command(name), "description": "提取短信证据"}
    report = json.loads(tools[1])
    if "insufficient" in report:
        return json.dumps({"insufficient": report["insufficient"]}, ensure_ascii=False)
    failed = [key for key, passed in report["checks"].items() if not passed]
    metrics = {"format_correct": int(not failed)}
    if "length" in report:
        metrics["char_count"] = report["length"]
    if failed:
        verdict, reward, reason = "fail", 0, "脚本未通过项为 " + ", ".join(failed)
    elif report["text"] == NOTICE:
        metrics.update(time_accuracy=1, guidance_completeness=1)
        verdict, reward, reason = "pass", 1, "短信明确从 14:00 延至 16:00，已致歉并说明可回复另约。"
    elif report["text"] == REVERSED_NOTICE:
        metrics.update(time_accuracy=0, guidance_completeness=1)
        verdict, reward, reason = "fail", 0.75, "原时间和新时间写反，已致歉并说明可回复另约。"
    else:
        return '{"insufficient":"未配置该短信的离线语义判定"}'
    return json.dumps({
        "verdict": verdict, "reward": reward, "reason": reason, "judge_metrics": metrics,
    }, ensure_ascii=False, indent=2)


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
        if request["messages"][-1]["text"] == "请提供负责人和优先级。":
            return "reply 小王，P2。"
        return "stop"
    if prompt.startswith("TL_JUDGE"):
        name = requested_judge_skill(prompt)
        if not tools:
            return "skill", {"name": name}
        if "scripts/extract.py" in tools[0]:
            return _notice_judge(name, tools)
        return json.dumps({
            "verdict": "pass", "reward": 1, "reason": "对话中已核实负责人和优先级，工单内容与答复一致。"
        }, ensure_ascii=False)
    if "notice.txt" in prompt:
        if not tools:
            text = REVERSED_NOTICE if prompt.startswith("时间写反") else NOTICE
            return "write", {"filePath": "notice.txt", "content": text + "\n"}
        return "已在本地起草取货短信，未发送。"
    if "登录页白屏" in prompt:
        return "请提供负责人和优先级。"
    if "17 + 25" in prompt:
        return "41" if prompt.startswith("错误答案") else "42"
    if prompt == "小王，P2。":
        if not tools:
            return _write(
                "ticket.json", {"title": "登录页白屏", "assignee": "小王", "priority": "P2"}
            )
        return "登记完成。"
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
def local_opencode():
    with ExitStack() as stack:
        root = Path(stack.enter_context(temporary_project())).resolve()
        server = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), ScriptedModel))
        server.requests = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        stack.callback(server.shutdown)
        config = {
            "model": "test/test-model",
            "small_model": "test/test-model",
            "permission": {
                "bash": {
                    "*": "ask",
                    HOST_COMMAND: "allow",
                    _extract_command("tl-judge-*"): "allow",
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
        env = {
            **isolated_environment(root),
            "XDG_CACHE_HOME": str(root / "cache"),
            "XDG_DATA_HOME": str(root / "data"),
            "XDG_CONFIG_HOME": str(root / "config"),
            "XDG_STATE_HOME": str(root / "state"),
            "OPENCODE_CONFIG_CONTENT": json.dumps(config),
            "TL_OPENCODE_BIN": shutil.which("opencode"),
            "OPENCODE_DISABLE_MODELS_FETCH": "1",
            "OPENCODE_DISABLE_AUTOUPDATE": "1",
            "OPENCODE_DISABLE_DEFAULT_PLUGINS": "1",
            "OPENCODE_EXPERIMENTAL_DISABLE_FILEWATCHER": "1",
            "HTTP_PROXY": "http://127.0.0.1:1",
            "HTTPS_PROXY": "http://127.0.0.1:1",
            "NO_PROXY": "127.0.0.1,localhost",
        }
        env["TL_LARGE_TESTS"] = os.getenv("TL_LARGE_TESTS", "0")
        with patch.dict(os.environ, env, clear=True):
            yield root, server.requests
