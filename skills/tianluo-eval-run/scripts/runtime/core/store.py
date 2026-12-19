"""Single-writer persistence and local evidence handling."""

import fcntl
import json
import os
import shutil
import tempfile
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from ..adapters.registry import installed_specs


def now():
    return datetime.now(UTC).isoformat()


def _invalid(value):
    raise ValueError(f"非法 JSON 数值 {value}")


def _object(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError(f"JSON 字段重复: {key}")
        result[key] = value
    return result


def decode(text: str) -> dict:
    value = json.loads(text, parse_constant=_invalid, object_pairs_hook=_object)
    if isinstance(value, dict):
        return value
    raise ValueError("期望 JSON 对象")


def read(path: Path) -> dict:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"找不到普通文件 {path}")
    return decode(path.read_text(encoding="utf-8"))


def write(path: Path, value: dict):
    data = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


@contextmanager
def writer(job: Path):
    with (job / ".writer").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("该 Job 已有 worker 正在运行") from exc
        yield


def copy_files(source: Path, dest: Path, *, artifacts=False) -> list[str]:
    """Copy ordinary files only. Never follow session-supplied links into other trials."""
    if source.is_symlink() or not source.is_dir():
        raise ValueError(f"不是有效目录: {source}")
    excluded = set()
    if artifacts:
        excluded.add(".git")
        for spec in installed_specs():
            excluded.update(spec.private_dirs)
    skipped = []
    dest.mkdir(parents=True, exist_ok=True)
    for root, dirs, files in os.walk(source):
        base = Path(root)
        out = dest / base.relative_to(source)
        out.mkdir(exist_ok=True)
        for name in list(dirs):
            path = base / name
            if path.is_symlink() or name in excluded:
                dirs.remove(name)
                skipped.append(str(path.relative_to(source)))
        for name in files:
            path = base / name
            if path.is_symlink() or not path.is_file():
                skipped.append(str(path.relative_to(source)))
                continue
            shutil.copy2(path, out / name)
    return skipped
