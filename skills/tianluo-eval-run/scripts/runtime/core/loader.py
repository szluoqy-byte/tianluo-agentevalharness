"""Load and freeze TianLuo datasets without running asset code."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import tomllib
from dataclasses import dataclass
from pathlib import Path

_INDEX = ".tianluo-files.json"
_MARKERS = {"task.toml", "instruction.md", "user.md", "environment", "tests", "solution"}
_SCRIPTS = (".py", ".ps1", ".sh")


def _portable_name(name) -> bool:
    """Use the same portable filename rules in each standalone skill."""
    return (
        isinstance(name, str)
        and bool(name)
        and name.isprintable()
        and not name.endswith((" ", "."))
        and not re.search(r'[\\/:*?"<>|]', name)
        and not re.fullmatch(
            r"CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³]",
            name.partition(".")[0].rstrip(" ").upper(),
        )
    )


def _children(directory: Path):
    seen = set()
    for item in sorted(directory.iterdir(), key=lambda p: p.name):
        if not _portable_name(item.name):
            raise ValueError(f"文件或目录名不适用于 Windows: {item}")
        if item.name.casefold() in seen:
            raise ValueError(f"文件或目录名冲突（忽略大小写）: {item}")
        seen.add(item.name.casefold())
        yield item


@dataclass(frozen=True)
class Task:
    task_id: str
    path: Path
    eval_skill: Path
    eval_name: str
    prepare: Path | None
    cleanup: Path | None
    target_timeout: float
    judge_timeout: float
    environment_timeout: float
    max_user_replies: int
    input_hash: str
    eval_hash: str


def _within(root: Path, path: Path) -> Path:
    resolved = path.resolve(strict=True)
    if not resolved.is_relative_to(root):
        raise ValueError(f"资产路径越出 Dataset: {path}")
    return resolved


class _Inventory:
    """Track logical dataset paths, dereferencing only in-dataset links."""

    def __init__(self, root: Path):
        self.root = root
        self.dirs: dict[Path, set[Path]] = {}
        self.files: dict[Path, str] = {}

    def add(self, path: Path, parents: tuple[Path, ...] = ()) -> None:
        if path in self.dirs or path in self.files:
            return
        resolved = _within(self.root, path)
        if resolved in parents:
            raise ValueError(f"循环目录引用: {path}")
        if resolved.is_dir():
            # Index once. Looking up a task must not rescan every preceding task.
            subtree = self.dirs[path] = set()
            for child in _children(path):
                self.add(child, parents + (resolved,))
                subtree.update(self.dirs.get(child, {child}))
        elif resolved.is_file():
            with resolved.open("rb") as stream:
                self.files[path] = hashlib.file_digest(stream, "sha256").hexdigest()
        else:
            raise ValueError(f"资产必须是普通文件或目录: {path}")

    def index(self) -> dict[str, str]:
        return {p.relative_to(self.root).as_posix(): sha for p, sha in self.files.items()}

    def digest(self, paths) -> str:
        value = hashlib.sha256()
        for path in sorted(paths, key=lambda p: p.as_posix()):
            value.update(path.relative_to(self.root).as_posix().encode("utf-8") + b"\0")
            value.update(bytes.fromhex(self.files[path]))
        return value.hexdigest()


def _text(path: Path) -> str:
    value = path.read_text(encoding="utf-8-sig")
    if not value.strip():
        raise ValueError(f"文件内容为空: {path}")
    return value


def _skill_name(path: Path) -> str:
    """Check required scalar fields, leaving other YAML metadata to the runtime."""
    match = re.match(r"\A---[ \t]*\n(.*?)\n---[ \t]*\n(.+)", _text(path), re.DOTALL)
    if not match or not match[2].strip():
        raise ValueError(f"缺少 YAML 头或评估说明: {path}")
    fields = {}
    for key in ("name", "description"):
        found = re.findall(rf"^{key}:[ \t]*(.*)$", match[1], re.MULTILINE)
        if len(found) != 1:
            raise ValueError(f"{path} 应有唯一的 {key}")
        value = found[0].strip()
        if value.startswith("#"):
            value = ""
        elif value.startswith(("'", '"')) and value.endswith(value[0]):
            value = value[1:-1].strip()
        else:
            value = re.split(r"\s+#", value, maxsplit=1)[0]
        if not value or value in {"null", "~"}:
            raise ValueError(f"{path} 缺少有效 {key}")
        fields[key] = value
    name = fields["name"]
    if (
        not _portable_name(name)
        or len(name) > 64
        or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name)
    ):
        raise ValueError(f"{path} 的 name 无效，限 64 位小写字母、数字及连字符，不能是 Windows 设备名")
    return name


def _section(data: dict, name: str) -> dict:
    result = data.get(name, {})
    if isinstance(result, dict):
        return result
    raise ValueError(f"{name} 必须是 TOML 表")


def _timeout(section: dict, default: float) -> float:
    value = section.get("timeout_sec", default)
    if type(value) not in (int, float) or value <= 0 or not math.isfinite(value):
        raise ValueError("timeout_sec 必须为有限正数")
    return float(value)


def _task(files: _Inventory, path: Path) -> Task:
    files.add(path)
    config = tomllib.loads((path / "task.toml").read_text(encoding="utf-8-sig"))
    _text(path / "instruction.md")
    if (path / "user.md").exists():
        _text(path / "user.md")

    tl = _section(config, "tianluo")
    env = _section(tl, "environment")
    task_id = tl.get("task_id", path.name)
    if not _portable_name(task_id):
        raise ValueError("task_id 必须为兼容 Windows 的单层安全目录名")
    replies = tl.get("max_user_replies", 5)
    if type(replies) is not int or replies < 1:
        raise ValueError("max_user_replies 必须为正整数")

    def reference(value: str) -> Path:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"需要相对 Task 的有效资产路径: {value!r}")
        value = value.replace("\\", "/")
        if value.startswith("/") or any(
            part not in ("", ".", "..") and not _portable_name(part) for part in value.split("/")
        ):
            raise ValueError(f"引用应是可移植的相对路径: {value!r}")
        ref = Path(os.path.normpath(path / value))
        if not ref.is_relative_to(files.root):
            raise ValueError(f"引用越出 Dataset: {value}")
        files.add(ref)
        return ref

    def script(key: str) -> Path | None:
        if key in env:
            item = reference(env[key])
        else:
            directory = path / "environment"
            if not directory.is_dir():
                return None
            names = {key + ext for ext in _SCRIPTS}
            found = [p for p in directory.iterdir() if p.name.casefold() in names]
            if len(found) > 1:
                raise ValueError(f"多个默认 {key} 脚本，请在 [tianluo.environment] 指定 {key}")
            if not found:
                return None
            item = found[0]
        if not item.is_file() or item.suffix.lower() not in _SCRIPTS:
            raise ValueError(f"{key} 必须指向 .py、.ps1 或 .sh 文件: {item}")
        return item

    skill = reference(tl.get("eval_skill", "tests/eval-skill"))
    name = _skill_name(skill / "SKILL.md")
    prepare, cleanup = script("prepare"), script("cleanup")
    shared = files.root / "shared"
    scoring = files.dirs[skill].union(
        files.dirs.get(path / "solution", ()), files.dirs.get(shared / "references", ())
    )
    inputs = files.dirs[path].union(files.dirs.get(shared / "environment", ()))
    inputs.update(script for script in (prepare, cleanup) if script is not None)
    return Task(
        task_id,
        path,
        skill,
        name,
        prepare,
        cleanup,
        _timeout(_section(config, "agent"), 600),
        _timeout(_section(config, "verifier"), 300),
        _timeout(env, 300),
        replies,
        files.digest(inputs - scoring),
        files.digest(scoring),
    )


def _scan(path: Path) -> tuple[list[Task], _Inventory]:
    source = Path(path).expanduser().absolute()
    is_tasks = source == source.parent / "tasks" and not (source / "tasks").is_dir()
    parent = source.parent if is_tasks else source
    root = parent.resolve(strict=True)
    tasks_dir = root / "tasks"
    _within(root, tasks_dir)
    inventory = _Inventory(root)
    shared = root / "shared"
    if os.path.lexists(shared):
        inventory.add(shared)
    tasks = {}
    for folder in _children(tasks_dir):
        _within(root, folder)  # Check junctions before enumerating task markers.
        if not folder.is_dir() or not any(p.name.casefold() in _MARKERS for p in folder.iterdir()):
            continue
        try:
            task = _task(inventory, folder)
        except (ValueError, OSError, RuntimeError, OverflowError) as exc:
            raise ValueError(f"{folder.name}: {exc}") from exc
        if task.task_id.casefold() in tasks:
            raise ValueError(f"Task ID 重复（忽略大小写）: {task.task_id}")
        tasks[task.task_id.casefold()] = task
    if not tasks:
        raise ValueError(f"没有可运行的 Task: {tasks_dir}")
    index = root / _INDEX
    if os.path.lexists(index) and json.loads(_text(_within(root, index))) != inventory.index():
        raise ValueError(f"快照内容与文件清单不符: {root}")
    return list(tasks.values()), inventory


def load_tasks(path: Path) -> list[Task]:
    """Accept a dataset root or its tasks/ folder. Validation is all-or-nothing."""
    try:
        return _scan(path)[0]
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"读取资产失败: {exc}") from exc


def snapshot_tasks(path: Path, dest: Path) -> list[Task]:
    """Copy to a new snapshot directory, verify bytes, and bind tasks to that copy."""
    try:
        _, assets = _scan(path)
        dest = Path(dest).resolve()
        if any(dest.is_relative_to(p.resolve()) for p in assets.dirs):
            raise ValueError(f"快照目标不能位于源资产内: {dest}")
        dest.mkdir(parents=True)
        try:
            for folder in assets.dirs:
                (dest / folder.relative_to(assets.root)).mkdir(parents=True, exist_ok=True)
            for file in assets.files:
                output = dest / file.relative_to(assets.root)
                output.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(_within(assets.root, file), output)
            (dest / _INDEX).write_text(
                json.dumps(assets.index(), sort_keys=True, ensure_ascii=False) + "\n",
                encoding="utf-8",
                newline="\n",
            )
            return load_tasks(dest)
        except BaseException:
            shutil.rmtree(dest, ignore_errors=True)
            raise
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"创建资产快照失败: {exc}") from exc
