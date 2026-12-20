"""Use Claude Code print mode with one persistent native session per role."""

import asyncio
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

from ...core.store import is_link, read, write
from ...processes import detached
from ..base import AdapterSpec, host_path
from .protocol import loaded, result_event, session_export

BIN = "TL_CLAUDE_CODE_BIN"
HOST_BIN = "CLAUDE_CODE_EXECPATH"
HOST_IPC = ("CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDE_CODE_MESSAGING_TOKEN")


def _in_claude():
    return os.getenv("CLAUDECODE") == "1" or bool(os.getenv("CLAUDE_CODE_SESSION_ID", "").strip())


def _role_env():
    # Keep the CLI configuration and authentication, not the controller's private channels.
    env = os.environ.copy()
    for key in (*HOST_IPC, "CLAUDE_CODE_SESSION_ID", "CLAUDE_PID", "CLAUDE_CODE_CHILD_NOTES_DIR"):
        env.pop(key, None)
    return env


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


def _directory(workspace):
    # Keep receipts and private prompts outside the agent's working directory.
    return workspace.parent / f".{workspace.name}.claude-code"


def _turn(workspace, operation):
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", operation):
        raise ValueError("Claude Code 操作标识无效")
    return _directory(workspace) / operation


def _session(workspace, sid=None):
    folder = _directory(workspace)
    if is_link(folder):
        raise ValueError("Claude Code 会话目录不能是链接")
    meta = read(folder / "session.json")
    if host_path(meta["directory"]) != workspace.resolve() or (sid and meta["id"] != sid):
        raise ValueError("Claude Code 会话与工作目录不匹配")
    return meta


class ClaudeCodeAdapter:
    type = "claude_code"
    version = "0.3.0"
    spec = AdapterSpec(
        hint="在 Claude Code 会话中调用 Run，参见 references/claude-code.md",
        private_dirs=(".claude",),
        secret_env=("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", *HOST_IPC),
    )

    def __init__(self, binary, version):
        self.binary = binary
        self.runtime_version = version
        self.model = os.getenv("TL_CLAUDE_CODE_MODEL") or None
        env_model = self.model or os.getenv("ANTHROPIC_MODEL")
        home = host_path(os.getenv("CLAUDE_CONFIG_DIR") or str(Path.home() / ".claude"))
        home = home.expanduser().resolve()
        # Preserve the v0.1 binding fingerprint for jobs created before settings discovery.
        binding = {"claude_code_version": version, "model": env_model}
        identity = [binary, str(home), binding, os.getenv("ANTHROPIC_BASE_URL")]
        self.instance_id = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
        self.model_config = {**binding, "model": env_model or _settings_model(home)}
        self._processes = {}

    @classmethod
    def detect(cls, workspace):
        return bool(os.getenv(BIN)) or _in_claude()

    @classmethod
    async def connect(cls, workspace):
        # Bash tools can see a different PATH from the CLI that launched them.
        command = os.getenv(BIN)
        if not command and _in_claude():
            command = os.getenv(HOST_BIN)
            if command and not host_path(command).is_absolute():
                raise ValueError(f"Claude Code 宿主提供的 {HOST_BIN} 必须是绝对路径")
        binary = shutil.which(str(host_path(command)) if command else "claude")
        if not binary:
            raise ValueError("未找到 Claude Code CLI，请检查宿主可执行文件或 PATH")
        binary = str(Path(binary).resolve())
        try:
            check = await asyncio.to_thread(
                subprocess.run,
                [binary, "--version"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=10,
                encoding="utf-8",
                errors="replace",
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ValueError("无法获取 Claude Code CLI 版本") from exc
        match = re.search(r"\b(\d+\.\d+\.\d+)\s+\(Claude Code\)", check.stdout)
        if check.returncode or not match or int(match[1].split(".")[0]) < 2:
            raise ValueError("需要 Claude Code CLI 2.x 或更高版本")
        return cls(binary, match[1])

    async def create_session(self, role, workspace, operation_id):
        sid = str(uuid.uuid4())
        folder = _directory(workspace)
        folder.mkdir(mode=0o700)
        write(
            folder / "session.json",
            {
                "id": sid,
                "role": role,
                "directory": str(workspace.resolve()),
                "creation": operation_id,
                "turns": [],
            },
        )
        return sid

    async def find_session(self, role, workspace, operation_id):
        if not (_directory(workspace) / "session.json").is_file():
            return None
        meta = _session(workspace)
        if meta["role"] == role and meta["creation"] == operation_id:
            return meta["id"]
        return None

    async def restore_submission(self, sid, workspace, operation_id):
        meta = _session(workspace, sid)
        if meta["turns"][-1:] != [operation_id]:
            return False
        return (_turn(workspace, operation_id) / "started").is_file()

    def _command(self, meta):
        command = [
            self.binary,
            "-p",
            "--verbose",
            "--output-format",
            "stream-json",
            "--session-id" if not meta["turns"] else "--resume",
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

    async def submit(self, session_id, workspace, text, operation_id):
        meta = _session(workspace, session_id)
        if meta["turns"] and not (_turn(workspace, meta["turns"][-1]) / "exit").exists():
            raise RuntimeError("Claude Code 上一轮尚未结束")
        folder = _turn(workspace, operation_id)
        folder.mkdir(mode=0o700)
        (folder / "prompt.txt").write_text(text, encoding="utf-8", newline="")
        command = self._command(meta)
        meta["turns"].append(operation_id)
        write(folder.parent / "session.json", meta)
        await asyncio.to_thread(self._launch, session_id, folder, workspace, command)

    def _launch(self, session_id, folder, workspace, command):
        # Keep the watcher alive if the worker disappears after persisting a submission.
        try:
            self._processes[session_id] = subprocess.Popen(
                [
                    sys.executable,
                    "-I",
                    str(Path(__file__).with_name("turn.py")),
                    str(folder),
                    *command,
                ],
                cwd=workspace,
                env=_role_env(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                **detached(),
            )
        except OSError:
            (folder / "exit").write_text("127", encoding="ascii")
            raise

    async def poll(self, session_id, workspace):
        meta = _session(workspace, session_id)
        if not meta["turns"]:
            return None
        op = meta["turns"][-1]
        folder = _turn(workspace, op)
        process = self._processes.get(session_id)
        ended = process is not None and process.poll() is not None
        if not (folder / "exit").is_file() or (process is not None and not ended):
            if ended:
                raise RuntimeError("Claude Code 子进程没有留下退出回执")
            return None
        code = int((folder / "exit").read_text(encoding="ascii"))
        return await asyncio.to_thread(
            result_event, folder / "events.jsonl", session_id, op, workspace, meta["role"], code
        )

    async def stop(self, session_id, workspace):
        meta = _session(workspace, session_id)
        if not meta["turns"]:
            return True
        folder = _turn(workspace, meta["turns"][-1])
        if not (folder / "exit").is_file():
            (folder / "stop").touch()
            # Windows taskkill can take 5s, plus up to 2s to observe the exit.
            for _ in range(100):
                if (folder / "exit").is_file():
                    break
                process = self._processes.get(session_id)
                if process and process.poll() is not None and not (folder / "exit").is_file():
                    return False
                await asyncio.sleep(0.1)
            else:
                return False
        process = self._processes.pop(session_id, None)
        if process:
            await asyncio.to_thread(process.wait)
        return True

    def skill_directory(self, workspace, name):
        return workspace / ".claude" / "skills" / name

    async def verify_skill(self, session_id, workspace, name):
        meta = _session(workspace, session_id)
        if meta["role"] != "judge" or not meta["turns"]:
            return False
        path = _turn(workspace, meta["turns"][-1]) / "events.jsonl"
        return await asyncio.to_thread(
            loaded, path, session_id, name, self.skill_directory(workspace, name)
        )

    async def export(self, session_id, workspace, dest):
        return await asyncio.to_thread(self._export, session_id, workspace, dest)

    @staticmethod
    def _export(session_id, workspace, dest):
        meta = _session(workspace, session_id)
        turns = []
        for i, operation in enumerate(meta["turns"], 1):
            folder = _turn(workspace, operation)
            path = folder / "events.jsonl"
            name = f"turn-{i:03d}.jsonl"
            if path.is_file():
                shutil.copyfile(path, dest / name)
            turns.append(
                {
                    "operation_id": operation,
                    "prompt": (folder / "prompt.txt").read_bytes().decode("utf-8"),
                    "events": name if path.is_file() else None,
                    "exit_code": int((folder / "exit").read_text(encoding="ascii")),
                }
            )
        write(dest / "session.json", {"session": meta, "turns": turns})
        return session_export((dest / t["events"] for t in turns if t["events"]), session_id)


ADAPTER = ClaudeCodeAdapter
