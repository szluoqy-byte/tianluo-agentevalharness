"""Loopback Messages API for one Claude Code ticket. Only the CLI executes tools."""

import json
import os
import re
import secrets
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from cli_environment import PYTHON, isolated_environment, requested_judge_skill, temporary_project

RUN_COMMAND = f"{PYTHON} -B .claude/skills/tianluo-eval-run/scripts/run.py start --tasks ticket"
HOST_PROMPT = "请用天罗 Run 技能评测 ticket 目录。"


def _blocks(content):
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return content or []


def _tool(name, **kwargs):
    return {
        "type": "tool_use",
        "id": "toolu_" + secrets.token_hex(10),
        "name": name,
        "input": kwargs,
    }


def _text(value):
    return {"type": "text", "text": value}


def _reply(request):
    messages = request["messages"]
    prompts = [
        part["text"]
        for message in messages
        if message["role"] == "user"
        for part in _blocks(message["content"])
        if part["type"] == "text"
    ]
    calls = [
        part["name"]
        for message in messages
        if message["role"] == "assistant"
        for part in _blocks(message["content"])
        if part["type"] == "tool_use"
    ]
    system = "\n".join(part.get("text", "") for part in _blocks(request.get("system")))
    match = re.search(r"(?i)working directory:\s*((?:/|[a-z]:[\\/]|\\\\)[^\r\n]+)", system)
    cwd = Path(match[1].strip()) if match else Path(".")

    def write(name, data):
        return _tool(
            "Write", file_path=str(cwd / name), content=json.dumps(data, ensure_ascii=False)
        )

    if any(HOST_PROMPT in p for p in prompts):
        if not calls:
            return _tool("Skill", skill="tianluo-eval-run")
        if calls == ["Skill"]:
            tools = {item.get("name") for item in request.get("tools", [])}
            shell = "PowerShell" if "PowerShell" in tools and "Bash" not in tools else "Bash"
            return _tool(shell, command=RUN_COMMAND)
        return _text("已提交。")

    question = "请提供负责人和优先级。"
    user = next((p for p in reversed(prompts) if "TL_USER\n" in p), None)
    if user:
        if question in user:
            return _text("reply 小王，P2。")
        return _text("stop")
    if judge := next((p for p in prompts if "TL_JUDGE\n" in p), None):
        if not calls:
            return _tool("Skill", skill=requested_judge_skill(judge))
        return _text(json.dumps({
            "verdict": "pass", "reward": 1, "reason": "对话中已核实负责人和优先级，工单内容与答复一致。"
        }, ensure_ascii=False))
    if any("登录页白屏" in p for p in prompts):
        if not any("小王，P2。" in p for p in prompts):
            return _text(question)
        if not calls:
            return write(
                "ticket.json", {"title": "登录页白屏", "assignee": "小王", "priority": "P2"}
            )
        return _text("已登记登录页白屏，负责人小王，优先级 P2。")
    return _text("OK")


def _stream(message):
    (block,) = message["content"]
    yield {"type": "message_start", "message": {**message, "content": [], "stop_reason": None}}
    if block["type"] == "text":
        start = _text("")
        delta = {"type": "text_delta", "text": block["text"]}
    else:
        start = {**block, "input": {}}
        delta = {"type": "input_json_delta", "partial_json": json.dumps(block["input"])}
    yield {"type": "content_block_start", "index": 0, "content_block": start}
    yield {"type": "content_block_delta", "index": 0, "delta": delta}
    yield {"type": "content_block_stop", "index": 0}
    stop = {"stop_reason": message["stop_reason"], "stop_sequence": None}
    yield {"type": "message_delta", "delta": stop, "usage": {"output_tokens": 4}}
    yield {"type": "message_stop"}


class Messages(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        path = urlsplit(self.path).path
        if path == "/v1/messages/count_tokens":
            self._send("application/json", b'{"input_tokens":10}')
            return
        if path != "/v1/messages":
            self.send_error(404)
            return
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append(request)
        block = _reply(request)
        message = {
            "id": "msg_" + secrets.token_hex(10),
            "type": "message",
            "model": request["model"],
            "role": "assistant",
            "content": [block],
            "stop_sequence": None,
            "stop_reason": "end_turn" if block["type"] == "text" else "tool_use",
            "usage": {"input_tokens": 10, "output_tokens": 4},
        }
        if request.get("stream"):
            body = "".join(
                f"event: {event['type']}\ndata: {json.dumps(event)}\n\n"
                for event in _stream(message)
            )
            self._send("text/event-stream", body.encode())
        else:
            self._send("application/json", json.dumps(message).encode())

    def _send(self, content_type, body):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@contextmanager
def local_anthropic():
    """Use a throwaway home, a local-only endpoint and no inherited credentials."""
    with (
        temporary_project() as tmp,
        ThreadingHTTPServer(("127.0.0.1", 0), Messages) as server,
    ):
        root = Path(tmp).resolve()
        home, config = root / "home", root / "config"
        home.mkdir()
        config.mkdir()
        settings = {
            "model": "claude-sonnet-4-5-20250929",
            "permissions": {"allow": ["Read", "Skill", "Write", "Edit"]},
        }
        (config / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
        env = isolated_environment(home)
        if os.name == "nt" and "CLAUDE_CODE_GIT_BASH_PATH" in os.environ:
            env["CLAUDE_CODE_GIT_BASH_PATH"] = os.environ["CLAUDE_CODE_GIT_BASH_PATH"]
        env.update(
            HOME=str(home),
            CLAUDE_CONFIG_DIR=str(config),
            ANTHROPIC_API_KEY="local-test-only",
            ANTHROPIC_BASE_URL=f"http://127.0.0.1:{server.server_port}",
            CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
            DISABLE_AUTOUPDATER="1",
            ENABLE_TOOL_SEARCH="false",
            HTTP_PROXY="http://127.0.0.1:1",
            HTTPS_PROXY="http://127.0.0.1:1",
            NO_PROXY="127.0.0.1,localhost",
        )
        server.requests = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with patch.dict(os.environ, env, clear=True):
                yield root, server
        finally:
            server.shutdown()
