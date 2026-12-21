"""CodeAgentCLI

使用完整 Job。CODEAGENT=1 时优先用 EXE_PATH 绝对路径，缺失时查找 codeagent。普通终端设置 TL_CODEAGENT_BIN=codeagent 或绝对路径。
版本须包含 1.2.3 (codeAgentCLI) 形式的标识，也支持四段版本号。TL_CODEAGENT_MODEL 可覆盖模型。
仅运行可信任务。--skip-safe-check 会跳过工作区信任对话，--permission-mode dontAsk 不代批。首轮 --session-id，后续 --sessions。
模拟用户禁用工具。Judge 核对本地快照和同会话 init.skills 名称，只能证明可用，重要判定须复查实际调用。
"""

import os
from pathlib import Path

from .cli import cli_version, events
from .cli.stream_json import StreamJSONAdapter


class CodeAgentCLIAdapter(StreamJSONAdapter):
    type = "codeagent_cli"
    private_dir = ".cac"
    signals = ("TL_CODEAGENT_BIN", "CODEAGENT=1")
    secrets = ("CODEAGENT_API_KEY", "CODEAGENT_AUTH_TOKEN", "CODEAGENT_SNAP_TRACE_ID")

    controller_env = ("CODEAGENT_SNAP_TRACE_ID",)
    resume_flag = "--sessions"
    extra_args = ("--skip-safe-check",)  # Suppress the trust prompt before the JSON stream.

    def __init__(self, binary, version):
        super().__init__(binary, version)
        self.configured_model = self.model = os.getenv("TL_CODEAGENT_MODEL") or None
        self.instance_id = self.fingerprint(binary, version, self.model,
                                            os.getenv("CODEAGENT3_CONFIG_DIR"), str(Path.home()))

    @classmethod
    def connect(cls, workspace):
        binary = cls.executable("codeagent", "EXE_PATH")
        version = cli_version(
            binary, r"\b([1-9]\d*\.\d+\.\d+(?:\.\d+)?)\s+\(codeAgentCLI\)",
            "需要 CodeAgentCLI 1.x 或更高版本",
        )
        return cls(binary, version)

    @staticmethod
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
