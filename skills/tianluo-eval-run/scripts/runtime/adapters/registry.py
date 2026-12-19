"""Only import bundled modules in the installed Run skill, never the dataset."""

from importlib import import_module
from pathlib import Path

from .base import Adapter


def discover() -> dict[str, type[Adapter]]:
    registered = {}
    for path in sorted(Path(__file__).parent.glob("*/adapter.py")):
        name = path.parent.name
        if not name.isidentifier() or name.startswith("_"):
            continue
        try:
            driver = import_module(f".{name}.adapter", __package__).ADAPTER
        except Exception as exc:
            raise RuntimeError(f"Adapter {name} 加载失败: {exc}") from exc
        if not driver.type or driver.type in registered:
            raise ValueError(f"Adapter 标识为空或重复: {driver.type}")
        registered[driver.type] = driver
    return registered


async def bind(workspace: Path, binding: dict | None = None) -> Adapter:
    drivers = discover()
    if binding:
        driver = drivers.get(binding["runtime_type"])
        if not driver:
            raise ValueError("原 Job 的 Adapter 未安装")
    else:
        matches = [d for d in drivers.values() if d.detect(workspace)]
        if not matches:
            raise ValueError(
                "未识别当前运行态。请检查平台注入的连接上下文，参见 references/opencode.md"
            )
        if len(matches) != 1:
            raise ValueError(f"运行态匹配存在歧义: {[d.type for d in matches]}")
        driver = matches[0]
    instance = await driver.connect(workspace)
    if not instance.instance_id or (binding and binding["instance_id"] != instance.instance_id):
        raise ValueError("不能确认原运行态实例，已停止恢复")
    return instance
