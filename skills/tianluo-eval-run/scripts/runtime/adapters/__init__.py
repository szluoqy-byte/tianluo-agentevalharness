"""Only the two bundled CLIs can run a Job."""

from .claude_code import ClaudeCodeAdapter
from .opencode import OpenCodeAdapter


def bind(workspace, plan=None):
    drivers = (ClaudeCodeAdapter, OpenCodeAdapter)
    if plan:
        driver = next((d for d in drivers if d.type == plan["runtime_type"]), None)
        if not driver:
            raise ValueError("无法识别原 CLI")
    else:
        matches = [d for d in drivers if d.detect()]
        if not matches:
            raise ValueError("未识别当前 CLI，请指定 TL_OPENCODE_BIN 或 TL_CLAUDE_CODE_BIN")
        if len(matches) != 1:
            raise ValueError("运行态匹配存在歧义，请只保留一个 CLI 的环境标识")
        driver = matches[0]
    instance = driver.connect(workspace)
    if plan and plan["instance_id"] != instance.instance_id:
        raise ValueError("不能确认原 CLI 实例，已停止恢复")
    return instance
