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

_OPTIONS = {
    "target_timeout", "judge_timeout", "environment_timeout", "max_user_replies",
    "judge_dir", "prepare", "cleanup",
}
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


def _is_task(folder: Path) -> bool:
    return folder.is_dir() and any(p.name.casefold() in _MARKERS for p in folder.iterdir())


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
    instruction: str
    user: str | None
    judge_dir: Path
    judge_skill_name: str | None
    prepare: Path | None
    cleanup: Path | None
    target_timeout: float
    judge_timeout: float
    environment_timeout: float
    max_user_replies: int
    input_hash: str
    eval_hash: str

    @property
    def grading_mode(self) -> str:
        return "script" if self.judge_skill_name is None else "judge"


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


def _text(path: Path, *, verbatim=False) -> str:
    with path.open(encoding="utf-8-sig", newline="" if verbatim else None) as stream:
        value = stream.read()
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


def _judge_entry(directory: Path) -> Path:
    # Match the reserved names exactly, even on case-insensitive disks.
    names = os.listdir(directory)
    if "judge.py" in names:
        script = directory / "judge.py"
        if not script.is_file():
            raise ValueError(f"保留评分入口必须是 Python 文件: {script}")
        return script
    skill = directory / "judge-skill"
    if "judge-skill" in names and skill.is_dir() and "SKILL.md" in os.listdir(skill):
        return skill / "SKILL.md"
    raise ValueError(f"评分目录缺少 judge.py 或 judge-skill/SKILL.md: {directory}")


def _timeout(config: dict, key: str, default: float) -> float:
    value = config.get(key, default)
    if type(value) not in (int, float) or value <= 0 or not math.isfinite(value):
        raise ValueError(f"{key} 必须为有限正数")
    return float(value)


def _task(files: _Inventory, path: Path) -> Task:
    files.add(path)
    settings = path / "task.toml"
    config = tomllib.loads(settings.read_text(encoding="utf-8-sig")) if settings.exists() else {}
    instruction = _text(path / "instruction.md", verbatim=True)
    profile = path / "user.md"
    user = _text(profile) if profile.exists() else None

    if extra := config.keys() - _OPTIONS:
        raise ValueError(f"task.toml 未知字段: {sorted(extra)}")
    replies = config.get("max_user_replies", 5)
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
        if key in config:
            item = reference(config[key])
        else:
            directory = path / "environment"
            if not directory.is_dir():
                return None
            names = {key + ext for ext in _SCRIPTS}
            found = [p for p in directory.iterdir() if p.name.casefold() in names]
            if len(found) > 1:
                raise ValueError(f"多个默认 {key} 脚本，请在 task.toml 指定 {key}")
            if not found:
                return None
            item = found[0]
        if not item.is_file() or item.suffix.lower() not in _SCRIPTS:
            raise ValueError(f"{key} 必须指向 .py、.ps1 或 .sh 文件: {item}")
        return item

    judge_dir = reference(config.get("judge_dir", "tests"))
    entry = _judge_entry(judge_dir)
    if entry.name == "judge.py":
        name = None
        # Script dependencies live beside judge.py. A dormant Skill is neither
        # an input to the script nor a reason to request a new evaluation.
        rules = files.dirs[judge_dir].difference(files.dirs.get(judge_dir / "judge-skill", ()))
    else:
        name = _skill_name(entry)
        rules = files.dirs[entry.parent]
    prepare, cleanup = script("prepare"), script("cleanup")
    shared = files.root / "shared"
    scoring = rules.union(
        files.dirs.get(path / "solution", ()), files.dirs.get(shared / "references", ())
    )
    inputs = files.dirs[path].difference(
        files.dirs.get(path / "tests", ()), files.dirs[judge_dir], files.dirs.get(path / "solution", ())
    )
    inputs.update(files.dirs.get(shared / "environment", ()))
    inputs.update(script for script in (prepare, cleanup) if script is not None)
    return Task(
        path.name,
        path,
        instruction,
        user,
        judge_dir,
        name,
        prepare,
        cleanup,
        _timeout(config, "target_timeout", 600),
        _timeout(config, "judge_timeout", 300),
        _timeout(config, "environment_timeout", 300),
        replies,
        files.digest(inputs),
        files.digest(scoring),
    )


def _scan(path: Path) -> tuple[list[Task], _Inventory]:
    source = Path(path).expanduser().absolute()
    # Preserve the logical path until the dataset boundary has been checked.
    single = False
    if source.parent == source.parent.parent / "tasks":
        # A dataset itself may live under a directory called tasks.
        root = source.parent.parent.resolve(strict=True)
        _within(root, source)
        single = _is_task(source)
    if not single:
        container = source == source.parent / "tasks" and not (source / "tasks").is_dir()
        root = (source.parent if container else source).resolve(strict=True)
    tasks_dir = root / "tasks"
    _within(root, tasks_dir)
    inventory = _Inventory(root)
    shared = root / "shared"
    if os.path.lexists(shared):
        inventory.add(shared)
    tasks = []
    folders = [tasks_dir / source.name] if single else _children(tasks_dir)
    for folder in folders:
        if not _portable_name(folder.name):
            raise ValueError(f"任务目录名不适用于 Windows: {folder}")
        _within(root, folder)  # Check junctions before enumerating task markers.
        if not _is_task(folder):
            continue
        try:
            task = _task(inventory, folder)
        except (ValueError, OSError, RuntimeError, OverflowError) as exc:
            raise ValueError(f"{folder.name}: {exc}") from exc
        tasks.append(task)
    if not tasks:
        raise ValueError(f"没有可运行的 Task: {tasks_dir}")
    index = root / _INDEX
    if os.path.lexists(index):
        expected = json.loads(_text(_within(root, index)))
        actual = inventory.index()
        if single and isinstance(expected, dict):
            # A single task reads only its own and shared assets from a larger snapshot.
            prefixes = (f"tasks/{source.name}/", "shared/")
            expected = {k: v for k, v in expected.items() if k.startswith(prefixes) or k in actual}
        if expected != actual:
            raise ValueError(f"快照内容与文件清单不符: {root}")
    return tasks, inventory


def load_tasks(path: Path) -> list[Task]:
    """Accept a dataset, its tasks/ folder or a single tasks/<name>."""
    try:
        return _scan(path)[0]
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"读取资产失败: {exc}") from exc


def snapshot_tasks(path: Path, dest: Path, *, previous=None, changed=False) -> list[Task]:
    """Copy to a new snapshot directory, verify bytes, and bind tasks to that copy."""
    try:
        planned, assets = _scan(path)
        if previous is not None and {t.task_id for t in planned} != previous.keys():
            raise ValueError("重评要求完整保留原 Task ID 集合")
        dest = Path(dest).resolve()
        if any(dest.is_relative_to(p.resolve()) for p in assets.dirs):
            raise ValueError(f"快照目标不能位于源资产内: {dest}")
        if changed:
            planned = [t for t in planned if t.eval_hash != previous[t.task_id]["eval_hash"]]
            if not planned:
                return []
            selected = {t.task_id for t in planned}

            def keep(item):
                parts = item.relative_to(assets.root).parts
                return len(parts) < 2 or parts[0] != "tasks" or parts[1] in selected

            # A selective Job has a self-contained snapshot, also used for resume.
            assets.dirs = {p: v for p, v in assets.dirs.items() if keep(p)}
            assets.files = {p: v for p, v in assets.files.items() if keep(p)}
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
            frozen = load_tasks(dest)
            if [t.task_id for t in planned] != [t.task_id for t in frozen]:
                raise ValueError("快照与选定任务不符，请把共享资产放在 shared/ 中")
            return frozen
        except BaseException:
            shutil.rmtree(dest, ignore_errors=True)
            raise
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"创建资产快照失败: {exc}") from exc
