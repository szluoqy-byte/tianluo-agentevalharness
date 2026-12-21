"""Use CodeAgentCLI print mode with one persistent native session per role."""

import hashlib
import json
import os
from pathlib import Path

from .claude_protocol import result_event, session_export
from .cli import CLIAdapter, cli_path, cli_version, events, host_path

BIN = "TL_CODEAGENT_BIN"
HOST_BIN = "EXE_PATH"


def _in_codeagent():
    return os.getenv("CODEAGENT") == "1"


def _loaded(path, sid, name, expected):
    """CodeAgentCLI reports available skills on init, without a separate path receipt."""
    if not (expected / "SKILL.md").is_file():
        return False
    return any(
        row.get("type") == "system" and row.get("subtype") == "init"
        and row.get("session_id") == sid and not row.get("parent_tool_use_id")
        and isinstance(row.get("skills"), list) and name in row["skills"]
        for row in events(path)
    )


class CodeAgentCLIAdapter(CLIAdapter):
    type = "codeagent_cli"
    private_dir = ".cac"

    def __init__(self, binary, version):
        super().__init__(binary, version)
        self.model = os.getenv("TL_CODEAGENT_MODEL") or None
        self.configured_model = self.model
        identity = [binary, version, self.configured_model,
                    os.getenv("CODEAGENT3_CONFIG_DIR"), str(Path.home())]
        self.instance_id = hashlib.sha256(json.dumps(identity).encode()).hexdigest()

    @staticmethod
    def detect():
        return bool(os.getenv(BIN)) or _in_codeagent()

    @classmethod
    def connect(cls, workspace):
        # Bash tools can see a different PATH from the CLI that launched them.
        command = os.getenv(BIN)
        if not command and _in_codeagent():
            command = os.getenv(HOST_BIN)
            if command and not host_path(command).is_absolute():
                raise ValueError(f"CodeAgentCLI 宿主提供的 {HOST_BIN} 必须是绝对路径")
        binary = cli_path(command or "codeagent", BIN)
        version = cli_version(
            binary, r"\b([1-9]\d*\.\d+\.\d+(?:\.\d+)?)\s+\(codeAgentCLI\)",
            "需要 CodeAgentCLI 1.x 或更高版本",
        )
        return cls(binary, version)

    @staticmethod
    def _role_env(role):
        # Keep the CLI configuration and authentication, not the controller's trace channel.
        env = os.environ.copy()
        env.pop("CODEAGENT_SNAP_TRACE_ID", None)
        return env

    def _command(self, meta):
        command = [
            self.binary,
            "-p",
            "--verbose",
            "--output-format",
            "stream-json",
            # Print mode otherwise prompts a trust dialog on stdout before the JSON stream.
            "--skip-safe-check",
            "--session-id" if meta["count"] == 1 else "--sessions",
            meta["id"],
            "--permission-mode",
            "dontAsk",
        ]
        if self.model:
            command.extend(["--model", self.model])
        if meta["role"] == "user":
            command.extend(["--tools", "", "--strict-mcp-config", "--disable-slash-commands"])
        else:
            command.extend(["--disallowedTools", "Agent,Task,AskUserQuestion,SendMessage"])
        return command

    _loaded = staticmethod(_loaded)

    @staticmethod
    def _result(path, meta, workspace, code):
        return result_event(path, meta["id"], workspace, meta["role"], code, host="CodeAgentCLI")

    @staticmethod
    def export(meta, dest):
        return session_export(sorted(dest.glob("turn-*/events.jsonl")), meta["id"])
