"""Bind a Job to one explicitly supported runtime."""

from .claude_code import ClaudeCodeAdapter
from .codeagent_cli import CodeAgentCLIAdapter
from .gdeclaw import GDEClawAdapter
from .opencode import OpenCodeAdapter


def bind(workspace, plan=None):
    drivers = (ClaudeCodeAdapter, OpenCodeAdapter, CodeAgentCLIAdapter, GDEClawAdapter)
    if plan:
        driver = next((d for d in drivers if d.type == plan["runtime_type"]), None)
        if not driver:
            raise ValueError("无法识别原运行态")
    else:
        matches = [d for d in drivers if d.detect()]
        if not matches:
            raise ValueError("未识别运行态，请指定 TL_OPENCODE_BIN、TL_CLAUDE_CODE_BIN、TL_CODEAGENT_BIN 或 TL_GDECLAW_URL")
        if len(matches) != 1:
            raise ValueError("运行态匹配存在歧义，请只保留一种运行态的环境标识")
        driver = matches[0]
    instance = driver.connect(workspace)
    if plan and plan["instance_id"] != instance.instance_id:
        raise ValueError("不能确认原运行实例，已停止恢复")
    return instance
