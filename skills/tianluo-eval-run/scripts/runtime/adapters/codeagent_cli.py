"""CodeAgentCLI

使用完整 Job。CODEAGENT=1 时优先用 EXE_PATH 绝对路径，缺失时查找 codeagent。普通终端设置 TL_CODEAGENT_BIN=codeagent 或绝对路径。
版本须包含 1.2.3 (codeAgentCLI) 形式的标识，也支持四段版本号。TL_CODEAGENT_MODEL 可覆盖模型。
仅运行可信任务。--skip-safe-check 会跳过工作区信任对话，--permission-mode dontAsk 不代批。首轮 --session-id，后续 --sessions。
模拟用户禁用工具。Judge 必须有本会话指定 Skill 的调用和成功回执。只有 init.skills 名单时记评分异常，保留证据供重评。
"""

import os
from pathlib import Path

from .cli import cli_version
from .cli.stream_json import StreamJSONAdapter


class CodeAgentCLIAdapter(StreamJSONAdapter):
    type = "codeagent_cli"
    private_dir = ".cac"
    signals = ("TL_CODEAGENT_BIN", "CODEAGENT=1")
    secrets = ("CODEAGENT_API_KEY", "CODEAGENT_AUTH_TOKEN", "CODEAGENT_SNAP_TRACE_ID")

    controller_env = ("CODEAGENT_SNAP_TRACE_ID",)
    resume_flag = "--sessions"
    skill_path_receipt = False  # Require the call and a successful result. init.skills is only a list.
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
