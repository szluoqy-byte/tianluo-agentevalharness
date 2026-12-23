"""Single-writer persistence and local evidence handling."""

import errno
import json
import os
import shutil
import stat
import tempfile
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from ..adapters import catalog


class RecoveryRequired(Exception):
    """Stop and preserve the workspace when an external effect is uncertain."""


def prompt(role: str) -> str:
    path = Path(__file__).resolve().parents[3] / "assets" / f"{role}.md"
    return path.read_text(encoding="utf-8-sig").strip()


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
    value = json.loads(text.removeprefix("\ufeff"), parse_constant=_invalid, object_pairs_hook=_object)
    if isinstance(value, dict):
        return value
    raise ValueError("期望 JSON 对象")


def is_link(path: Path) -> bool:
    """Include Windows junctions, also on Python 3.11 without Path.is_junction()."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    # Only name-surrogate reparse tags redirect paths. Cloud files can have other tags.
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_reparse_tag", 0) & 0x20000000)


def read(path: Path) -> dict:
    if is_link(path) or not path.is_file():
        raise ValueError(f"找不到普通文件 {path}")
    raw = path.read_bytes()
    # Windows PowerShell 5.1 Out-File defaults to UTF-16LE with BOM.
    encoding = "utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
    return decode(raw.decode(encoding))


def replace(source, destination):
    # Windows may briefly deny rename while status readers or antivirus have the file open.
    for delay in (0.01, 0.03, 0.08, 0.16, None):
        try:
            os.replace(source, destination)
            return
        except PermissionError:
            if os.name != "nt" or delay is None:
                raise
            time.sleep(delay)


def write(path: Path, value: dict, *, indent=2):
    data = json.dumps(value, ensure_ascii=False, indent=indent, allow_nan=False) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


@contextmanager
def writer(job: Path):
    # Lock the same byte even when the file is empty. Closing releases either OS lock.
    with (job / ".writer").open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt

                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise
            raise RuntimeError("该 Job 已有进程正在运行") from exc
        yield


def copy_files(source: Path, dest: Path, *, artifacts=False, omit_dir: Path | None = None) -> list[str]:
    """Copy ordinary files only. Never follow session-supplied links into other trials."""
    if is_link(source) or not source.is_dir() or is_link(dest):
        raise ValueError(f"不是有效目录: {source}")
    excluded = set()
    if artifacts:
        excluded.add(".git")
        excluded.update(spec.private_dir.casefold() for spec in catalog().values())

    def fail(error):
        # An unreadable directory cannot be treated as an empty delivery.
        raise error

    skipped = []
    dest.mkdir(parents=True, exist_ok=True)
    for root, dirs, files in os.walk(source, onerror=fail):
        base = Path(root)
        out = dest / base.relative_to(source)
        if is_link(out):
            raise ValueError(f"归档目标目录包含链接: {out}")
        out.mkdir(exist_ok=True)
        for name in list(dirs):
            path = base / name
            if path == omit_dir:
                dirs.remove(name)
                continue
            if is_link(path) or name.casefold() in excluded:
                dirs.remove(name)
                skipped.append(path.relative_to(source).as_posix())
        for name in files:
            path = base / name
            if is_link(path) or not path.is_file():
                skipped.append(path.relative_to(source).as_posix())
                continue
            if is_link(out / name):
                raise ValueError(f"归档目标文件包含链接: {out / name}")
            shutil.copy2(path, out / name)
    return skipped
