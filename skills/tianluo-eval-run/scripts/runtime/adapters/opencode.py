"""OpenCode CLI

宿主内保留 OPENCODE=1，普通终端设置 TL_OPENCODE_BIN=opencode 或可执行文件绝对路径。支持 OpenCode 1.x。
用 task 分派独立子会话，传回原 task_id 续聊。完整 Job 先初始化本机会话库，再按角色目录执行 opencode run --format json。
后续用 --session 续接。模拟用户禁用工具。Judge 的 skill 回执必须指向本次快照目录。
配置模型从 OPENCODE_CONFIG_CONTENT 读取。用 opencode export 核实会话和目录，导出异常见 result.json 的 export_errors。
"""

import os
import re
import subprocess
from pathlib import Path

from ..core.store import decode, write
from . import Event, SessionExport
from .cli import CLIAdapter, cli_version, events, host_path


def _models(messages):
    for message in messages:
        meta = message["info"]
        model, provider = meta.get("modelID"), meta.get("providerID")
        if meta.get("role") != "assistant" or meta.get("error"):
            continue
        if isinstance(model, str) and model.strip():
            prefix = provider.strip() + "/" if isinstance(provider, str) and provider.strip() else ""
            yield prefix + model.strip()


class OpenCodeAdapter(CLIAdapter):
    type = "opencode"
    private_dir = ".opencode"
    signals = ("TL_OPENCODE_BIN", "OPENCODE=1")
    secrets = ("OPENCODE_CONFIG_CONTENT", "OPENCODE_SERVER_PASSWORD")

    def __init__(self, binary, version):
        super().__init__(binary, version)
        try:
            model = decode(os.getenv("OPENCODE_CONFIG_CONTENT") or "{}").get("model")
        except ValueError:
            model = None  # The CLI also accepts JSONC. Do not guess or dump the configuration.
        self.configured_model = model if isinstance(model, str) else None
        identity = [binary, version, self.configured_model, str(Path.home())] + [
            os.getenv(key) for key in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME",
                                       "OPENCODE_CONFIG", "OPENCODE_CONFIG_DIR")
        ]
        self.instance_id = self.fingerprint(*identity)

    @classmethod
    def connect(cls, workspace):
        binary = cls.executable("opencode")
        version = cli_version(
            binary, r"^\s*(1\.\d+\.\d+)\b", "需要 OpenCode CLI 1.x",
        )
        # First use migrates the local DB. Do this once before admitting concurrent turns.
        try:
            subprocess.run(
                [binary, "session", "list", "-n", "1", "--format", "json", "--pure"],
                cwd=workspace, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, timeout=20, check=True,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError("OpenCode CLI 无法初始化本地会话，请检查 opencode session list") from exc
        return cls(binary, version)

    @staticmethod
    def _loaded(path, sid, name, expected):
        for row in events(path):
            part = row.get("part", {})
            if row.get("sessionID") != sid or part.get("tool") != "skill":
                continue
            state = part.get("state", {})
            directory = state.get("metadata", {}).get("dir")
            if (row.get("type") == "tool_use" and state.get("status") == "completed"
                    and state.get("input", {}).get("name") == name and directory
                    and host_path(directory).resolve() == expected.resolve()):
                return True
        return False

    @staticmethod
    def _role_env(role):
        env = os.environ.copy()
        env.pop("OPENCODE_ENABLE_QUESTION_TOOL", None)
        env.pop("OPENCODE_SERVER_PASSWORD", None)
        if role == "user":
            env["OPENCODE_PERMISSION"] = '{"*":"deny"}'
        return env

    def _command(self, meta):
        # The CLI can prefer the controller's PWD over the process working directory.
        command = [self.binary, "run", "--format", "json", "--dir", meta["directory"]]
        if meta["role"] == "user":
            # A project's named build agent can override global permission defaults.
            name = f"tianluo-user-{meta['id']}"
            if meta["count"] == 1:
                config = Path(meta["directory"]) / "opencode.json"
                write(config, {"agent": {name: {"mode": "primary", "permission": {"*": "deny"}}}})
            command.extend(["--agent", name])
        if meta["count"] == 1:
            return [*command, "--title", f"TianLuo {meta['role']} {meta['id']}"]
        sid = meta.get("native_id")
        if not sid or not re.fullmatch(r"ses_[A-Za-z0-9]+", sid):
            raise ValueError("缺少原 OpenCode 会话 ID，禁止另开会话")
        return [*command, "--session", sid]

    @staticmethod
    def _result(path, meta, workspace, code):
        # The first run assigns the native ID. A later turn must return the very same ID.
        sid = meta.get("native_id")
        if not path.is_file() or code:
            return Event("error", f"OpenCode CLI 退出码 {code}，请检查授权和模型")
        text = []
        finished = False
        for row in events(path):
            sid = sid or row.get("sessionID")
            part = row.get("part", {})
            if (not sid or not re.fullmatch(r"ses_[A-Za-z0-9]+", sid)
                    or row.get("sessionID") != sid or part.get("sessionID", sid) != sid):
                return Event("error", "OpenCode 会话不匹配")
            kind = row.get("type")
            if kind == "error":
                return Event("error", "OpenCode CLI 返回错误，请检查本轮记录")
            if kind == "tool_use":
                tool = part.get("tool")
                if meta["role"] == "user" or tool == "question":
                    return Event("error", "CLI 会话请求了禁用的工具")
                state = part.get("state", {})
                if state.get("status") == "error" and "permission" in state.get("error", "").lower():
                    return Event("permission", tool)
            elif kind == "step_start":
                text.clear()
                finished = False
            elif kind == "text" and not part.get("ignored") and not part.get("synthetic"):
                text.append(part["text"])
            elif kind == "step_finish":
                finished = part.get("reason") == "stop"
        if not finished:
            return Event("error", "OpenCode CLI 未完整结束本轮")
        if "native_id" not in meta:
            meta["native_id"] = sid
        return Event("turn_end", "\n".join(text))

    def export(self, meta, dest):
        workspace = Path(meta["directory"])
        sid = meta.get("native_id")
        if not sid:
            return SessionExport({})

        def fetch():
            result = subprocess.run(
                [self.binary, "export", sid, "--pure"], cwd=workspace,
                stdin=subprocess.DEVNULL, capture_output=True, timeout=20,
                env=self._role_env(meta["role"]), check=True,
            )
            return decode(result.stdout.decode("utf-8-sig"))

        try:
            try:
                data = fetch()
            except (subprocess.SubprocessError, ValueError):
                # Only retry the read-only export. Never replay a turn or retry an identity mismatch.
                data = fetch()
            info, messages = data["info"], data["messages"]
            if (info["id"] != sid or info.get("parentID")
                    or host_path(info["directory"]).resolve() != workspace.resolve()
                    or any(m["info"]["sessionID"] != sid for m in messages)):
                raise ValueError("OpenCode 导出会话或工作目录不匹配")
            write(dest / "session.json", {"session": info, "messages": messages})
            return SessionExport(info.get("tokens") or {}, tuple(dict.fromkeys(_models(messages))))
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
            raise ValueError("无法核实 OpenCode 导出，已保留本地轮次记录") from exc
