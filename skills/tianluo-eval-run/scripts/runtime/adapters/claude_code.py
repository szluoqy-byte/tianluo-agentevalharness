"""Claude Code CLI

宿主设置 CLAUDECODE=1 或 CLAUDE_CODE_SESSION_ID 时优先使用 CLAUDE_CODE_EXECPATH 绝对路径，缺失时查找 claude。
普通终端设置 TL_CLAUDE_CODE_BIN=claude 或绝对路径。支持 Claude Code 2.x 及以上。TL_CLAUDE_CODE_MODEL 可覆盖角色模型。
用 Agent 分派子会话，SendMessage 续接。完整 Job 使用 claude -p --verbose --output-format stream-json，首轮 --session-id，续聊 --resume。
使用 dontAsk，模型不能代批。模拟用户禁用工具、技能和外部 MCP。项目规则与 Hooks 仍可能生效。
Judge 必须有匹配的 Skill 调用、成功回执和快照路径。配置模型取显式设置、ANTHROPIC_MODEL 或用户设置，实际模型以原生消息和用量为准。
"""

import os
from pathlib import Path

from ..core.store import read
from .cli import cli_version, events, host_path
from .cli.stream_json import StreamJSONAdapter, blocks


def _settings_model(home):
    """Keep only the model hint. Never persist settings or override CLI defaults."""
    try:
        settings = read(home / "settings.json")
    except (OSError, ValueError):
        return None
    env = settings.get("env")
    env_model = env.get("ANTHROPIC_MODEL") if isinstance(env, dict) else None
    for value in (env_model, settings.get("model")):
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


class ClaudeCodeAdapter(StreamJSONAdapter):
    type = "claude_code"
    private_dir = ".claude"
    signals = ("TL_CLAUDE_CODE_BIN", "CLAUDECODE=1", "CLAUDE_CODE_SESSION_ID")
    secrets = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN",
               "CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDE_CODE_MESSAGING_TOKEN")

    controller_env = ("CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDE_CODE_MESSAGING_TOKEN",
                      "CLAUDE_CODE_SESSION_ID", "CLAUDE_PID", "CLAUDE_CODE_CHILD_NOTES_DIR")
    resume_flag = "--resume"

    def __init__(self, binary, version):
        super().__init__(binary, version)
        self.model = os.getenv("TL_CLAUDE_CODE_MODEL") or None
        env_model = self.model or os.getenv("ANTHROPIC_MODEL")
        home = host_path(os.getenv("CLAUDE_CONFIG_DIR") or str(Path.home() / self.private_dir))
        home = home.expanduser().resolve()
        self.configured_model = env_model or _settings_model(home)
        self.instance_id = self.fingerprint(binary, version, str(home), self.configured_model,
                                            os.getenv("ANTHROPIC_BASE_URL"))

    @classmethod
    def connect(cls, workspace):
        binary = cls.executable("claude", "CLAUDE_CODE_EXECPATH")
        version = cli_version(
            binary, r"\b((?:[2-9]|\d{2,})\.\d+\.\d+)\s+\(Claude Code\)",
            "需要 Claude Code CLI 2.x 或更高版本",
        )
        return cls(binary, version)

    @staticmethod
    def _loaded(path, sid, name, expected):
        """Match a top-level Skill call, its successful receipt, and the injected skill path."""
        requests = set()
        launched = False
        for row in events(path):
            if row.get("session_id") != sid or row.get("parent_tool_use_id"):
                continue
            if row.get("type") == "assistant":
                launched = False
                for part in blocks(row):
                    if (
                        part.get("type") == "tool_use"
                        and part.get("name") == "Skill"
                        and part.get("input", {}).get("skill") == name
                        and part.get("id")
                    ):
                        requests.add(part["id"])
            if row.get("type") != "user":
                continue
            for part in blocks(row):
                if part.get("type") == "tool_result" and part.get("tool_use_id") in requests:
                    receipt = row.get("tool_use_result") or {}
                    launched = (
                        not part.get("is_error")
                        and isinstance(receipt, dict)
                        and receipt.get("success") is True
                        and receipt.get("commandName") == name
                    )
                if launched and row.get("isSynthetic") and part.get("type") == "text":
                    first = part.get("text", "").partition("\n")[0].rstrip("\r")
                    prefix = "Base directory for this skill: "
                    if first.startswith(prefix):
                        return host_path(first[len(prefix) :]).resolve() == expected.resolve()
        return False
