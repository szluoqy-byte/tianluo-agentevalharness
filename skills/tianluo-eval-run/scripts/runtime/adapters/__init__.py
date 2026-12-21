"""Read adapter declarations without executing code. Import only the selected driver."""

import ast
import hashlib
import json
import os
import re
from dataclasses import dataclass
from functools import cache
from importlib import import_module
from importlib.util import find_spec
from pathlib import Path


@dataclass(frozen=True)
class SessionExport:
    usage: dict
    models: tuple[str, ...] = ()


@dataclass(frozen=True)
class Event:
    kind: str
    text: str


class Adapter:
    def skill_directory(self, workspace, name):
        return workspace / self.private_dir / "skills" / name

    @staticmethod
    def receipt_id(meta):
        return f"{meta['id']}:{meta['count']}"

    @staticmethod
    def fingerprint(*parts):
        return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


@dataclass(frozen=True)
class Spec:
    driver: str
    guide: str
    private_dir: str
    signals: tuple[str, ...]
    secrets: tuple[str, ...] = ()
    serial: bool = False
    install_dir: str = ""

    def __post_init__(self):
        if not self.guide or not isinstance(self.serial, bool):
            raise ValueError("须有模块使用说明，serial 须为布尔值")
        for directory in (self.private_dir, self.install_dir):
            if directory != "." and not re.fullmatch(r"\.[a-zA-Z0-9_-]+", directory):
                raise ValueError("目录须为单层隐藏目录名")
        if self.private_dir == ".":
            raise ValueError("私有目录不能是项目根目录")
        if not isinstance(self.signals, tuple) or not self.signals or not isinstance(self.secrets, tuple):
            raise ValueError("signals 和 secrets 须为元组，signals 不能为空")
        if any(not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*(=.+)?", s) for s in self.signals):
            raise ValueError("signals 应使用变量名或 变量名=值")
        if any(not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", s) for s in self.secrets):
            raise ValueError("secrets 只填变量名")

    @property
    def title(self):
        return self.guide.splitlines()[0]

    def matches(self):
        for signal in self.signals:
            key, equal, value = signal.partition("=")
            current = os.getenv(key, "").strip()
            if current and (not equal or current == value):
                return True
        return False


@cache
def catalog():
    """Only concrete *Adapter classes in sibling source files can declare a runtime."""
    specs = {}
    for path in sorted(Path(__file__).parent.glob("*.py")):
        if path.name.startswith("_") or path.is_symlink() or not path.is_file():
            continue
        source = path.read_bytes()
        if not re.search(rb"(?m)^class\s+\w+Adapter\b", source):
            continue
        try:
            tree = ast.parse(source, filename=str(path))
        except SyntaxError as exc:
            raise ValueError(f"{path.name} 第 {exc.lineno} 行语法错误：{exc.msg}") from exc
        for node in tree.body:
            if not isinstance(node, ast.ClassDef) or not node.name.endswith("Adapter"):
                continue
            fields = {item.targets[0].id: item.value for item in node.body
                      if isinstance(item, ast.Assign) and isinstance(item.targets[0], ast.Name)}
            if "type" not in fields:
                continue
            try:
                key = ast.literal_eval(fields["type"])
                if (key != path.stem or not re.fullmatch(r"[a-z][a-z0-9_]*", key)
                        or key in specs or path.with_suffix("").is_dir()):
                    raise ValueError("type 必须与唯一的文件名一致")
                values = {k: ast.literal_eval(fields[k]) for k in
                          ("private_dir", "signals", "secrets", "serial", "install_dir") if k in fields}
                values.setdefault("install_dir", values["private_dir"])
                specs[key] = Spec(node.name, ast.get_docstring(tree) or "", **values)
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError(f"{path.name} 适配器声明无效：{exc}") from exc
    return specs


def bind(workspace, plan=None):
    specs = catalog()
    if plan:
        key = plan["runtime_type"]
        if key not in specs:
            raise ValueError("无法识别原运行态，请恢复对应的适配器文件")
    else:
        matches = [name for name, spec in specs.items() if spec.matches()]
        if not matches:
            raise ValueError("未识别运行态，用 run.py adapters 查看可用宿主和环境标识")
        if len(matches) != 1:
            raise ValueError(f"运行态匹配存在歧义，请只保留一种环境标识：{', '.join(matches)}")
        key = matches[0]
    name = f"{__name__}.{key}"
    source = find_spec(name)
    if not source or source.origin != str(Path(__file__).with_name(f"{key}.py")):
        raise ValueError(f"适配器 {key} 的导入路径不匹配")
    try:
        driver = getattr(import_module(name), specs[key].driver, None)
        if getattr(driver, "type", None) != key or not callable(getattr(driver, "connect", None)):
            raise ValueError(f"适配器 {key} 的类型不匹配或未提供 connect")
        instance = driver.connect(workspace)
    except ImportError as exc:
        raise ValueError(f"适配器 {key} 无法加载依赖：{exc}") from exc
    if getattr(instance, "type", None) != key or instance.private_dir != specs[key].private_dir:
        raise ValueError(f"适配器 {key} 的实例与声明不一致")
    if plan and plan["instance_id"] != instance.instance_id:
        raise ValueError("不能确认原运行实例，已停止恢复")
    return instance
