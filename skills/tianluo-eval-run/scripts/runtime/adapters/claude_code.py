"""Use Claude Code print mode with one persistent native session per role."""

import hashlib
import json
import os
from pathlib import Path

from ..core.store import read
from .claude_protocol import loaded, result_event, session_export
from .cli import CLIAdapter, cli_path, cli_version, host_path

BIN = "TL_CLAUDE_CODE_BIN"
HOST_BIN = "CLAUDE_CODE_EXECPATH"
HOST_IPC = ("CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDE_CODE_MESSAGING_TOKEN")


def _in_claude():
    return os.getenv("CLAUDECODE") == "1" or bool(os.getenv("CLAUDE_CODE_SESSION_ID", "").strip())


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


class ClaudeCodeAdapter(CLIAdapter):
    type = "claude_code"
    private_dir = ".claude"

    def __init__(self, binary, version):
        super().__init__(binary, version)
        self.model = os.getenv("TL_CLAUDE_CODE_MODEL") or None
        env_model = self.model or os.getenv("ANTHROPIC_MODEL")
        home = host_path(os.getenv("CLAUDE_CONFIG_DIR") or str(Path.home() / ".claude"))
        home = home.expanduser().resolve()
        self.configured_model = env_model or _settings_model(home)
        identity = [binary, version, str(home), self.configured_model, os.getenv("ANTHROPIC_BASE_URL")]
        self.instance_id = hashlib.sha256(json.dumps(identity).encode()).hexdigest()

    @staticmethod
    def detect():
        return bool(os.getenv(BIN)) or _in_claude()

    @classmethod
    def connect(cls, workspace):
        # Bash tools can see a different PATH from the CLI that launched them.
        command = os.getenv(BIN)
        if not command and _in_claude():
            command = os.getenv(HOST_BIN)
            if command and not host_path(command).is_absolute():
                raise ValueError(f"Claude Code 宿主提供的 {HOST_BIN} 必须是绝对路径")
        binary = cli_path(command or "claude", BIN)
        version = cli_version(
            binary, r"\b((?:[2-9]|\d{2,})\.\d+\.\d+)\s+\(Claude Code\)",
            "需要 Claude Code CLI 2.x 或更高版本",
        )
        return cls(binary, version)

    @staticmethod
    def _role_env(role):
        # Keep the CLI configuration and authentication, not the controller's private channels.
        env = os.environ.copy()
        for key in (*HOST_IPC, "CLAUDE_CODE_SESSION_ID", "CLAUDE_PID", "CLAUDE_CODE_CHILD_NOTES_DIR"):
            env.pop(key, None)
        return env

    def _command(self, meta):
        command = [
            self.binary,
            "-p",
            "--verbose",
            "--output-format",
            "stream-json",
            "--session-id" if meta["count"] == 1 else "--resume",
            meta["id"],
            "--permission-mode",
            "dontAsk",
        ]
        if self.model:
            command.extend(["--model", self.model])
        if meta["role"] == "user":
            command.extend(["--tools", "", "--strict-mcp-config", "--disable-slash-commands"])
        else:
            # Print mode uses normal text follow-ups. Never route a tool approval as a reply.
            command.extend(["--disallowedTools", "Agent,Task,AskUserQuestion"])
        return command

    _loaded = staticmethod(loaded)

    @staticmethod
    def _result(path, meta, workspace, code):
        return result_event(path, meta["id"], workspace, meta["role"], code)

    @staticmethod
    def export(meta, dest):
        return session_export(sorted(dest.glob("turn-*/events.jsonl")), meta["id"])
