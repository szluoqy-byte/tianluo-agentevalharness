"""Only import bundled modules in the installed Run skill, never the dataset."""

import inspect
from functools import cache
from importlib import import_module
from pathlib import Path

from .base import Adapter, AdapterSpec, NativeQuestions, WorkerContext


def _check_methods(driver, protocol):
    # Keep the Protocol as the single list of calls made by the core. Class
    # methods are bound here, ordinary methods still include their receiver.
    for name, definition in vars(protocol).items():
        if name.startswith("_"):
            continue
        expected = getattr(protocol, name)
        actual = getattr(driver, name, None)
        method = inspect.getattr_static(driver, name, None)
        if not callable(actual) or method is definition:
            raise ValueError(f"Adapter {driver.type} 缺少方法 {name}")
        if isinstance(method, (classmethod, staticmethod)) and not isinstance(
            definition, classmethod
        ):
            raise ValueError(f"Adapter {driver.type}.{name} 必须是实例方法")
        if inspect.iscoroutinefunction(actual) != inspect.iscoroutinefunction(expected):
            raise ValueError(f"Adapter {driver.type}.{name} 同步/异步声明不匹配")
        try:
            args = [None] * len(inspect.signature(expected).parameters)
            inspect.signature(actual).bind(*args)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Adapter {driver.type}.{name} 参数不匹配") from exc


def _validate(driver, name):
    if not isinstance(driver, type):
        raise ValueError(f"Adapter {name} 的 ADAPTER 必须导出类")
    for field in ("type", "version"):
        value = getattr(driver, field, None)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"Adapter {name} 缺少有效的 {field}")
    spec = getattr(driver, "spec", None)
    if not isinstance(spec, AdapterSpec):
        raise ValueError(f"Adapter {name} 缺少 AdapterSpec 声明")
    _check_methods(driver, Adapter)
    if spec.native_questions:
        _check_methods(driver, NativeQuestions)
    if hasattr(driver, "worker_context"):
        _check_methods(driver, WorkerContext)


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
        _validate(driver, name)
        if driver.type in registered:
            raise ValueError(f"Adapter 标识重复: {driver.type}")
        registered[driver.type] = driver
    return registered


@cache
def installed_specs() -> tuple[AdapterSpec, ...]:
    """Snapshot all privacy exclusions once per worker, including inactive drivers."""
    return tuple(driver.spec for driver in discover().values())


async def bind(workspace: Path, binding: dict | None = None) -> Adapter:
    drivers = discover()
    if binding:
        driver = drivers.get(binding["runtime_type"])
        if not driver:
            raise ValueError("原 Job 的 Adapter 未安装")
    else:
        matches = [d for d in drivers.values() if d.detect(workspace)]
        if not matches:
            hints = "。".join(d.spec.hint for d in drivers.values())
            raise ValueError(f"未识别当前运行态。{hints or '未安装任何 Adapter'}")
        if len(matches) != 1:
            raise ValueError(f"运行态匹配存在歧义: {[d.type for d in matches]}")
        driver = matches[0]
    instance = await driver.connect(workspace)
    if not isinstance(instance, driver):
        raise ValueError(f"Adapter {driver.type}.connect 返回的实例类型不匹配")
    for field in ("instance_id", "runtime_version"):
        value = getattr(instance, field, None)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"Adapter {driver.type} 未提供有效的 {field}")
    if not isinstance(getattr(instance, "model_config", None), dict):
        raise ValueError(f"Adapter {driver.type} 未提供有效的 model_config")
    if binding and binding["instance_id"] != instance.instance_id:
        raise ValueError("不能确认原运行态实例，已停止恢复")
    return instance
