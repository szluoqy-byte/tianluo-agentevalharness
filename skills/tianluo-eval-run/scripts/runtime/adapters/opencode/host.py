"""Resolve the calling OpenCode v1 process without probing any network endpoint."""

import os
import re
import stat
import subprocess
import sys
from ipaddress import ip_address
from pathlib import Path

_BINARIES = {"opencode", ".opencode"}
_SHELLS = {"sh", "bash", "zsh", "fish", "dash", "ksh", "nu"}
_PROCESS_ERRORS = (OSError, subprocess.SubprocessError, KeyError, IndexError, UnicodeError)


def _run(*command):
    return subprocess.run(
        command,
        env={"LC_ALL": "C"},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=3,
    )


def _mac_executable(pid):
    # ps comm can be only argv[0] when the CLI was launched through PATH.
    import ctypes

    path = ctypes.create_string_buffer(4096)
    if ctypes.CDLL("/usr/lib/libproc.dylib").proc_pidpath(pid, path, len(path)) <= 0:
        raise ValueError("无法核实 OpenCode 宿主可执行路径")
    return Path(os.fsdecode(path.value))


def _process(pid):
    if sys.platform == "darwin":
        result = _run("/bin/ps", "-ww", "-p", str(pid), "-o", "uid=,ppid=")
        if result.returncode or result.stderr:
            raise ValueError("无法核实 OpenCode 进程")
        uid, parent = result.stdout.split()
        return int(uid), int(parent), _mac_executable(pid)
    if sys.platform == "linux":
        proc = Path("/proc") / str(pid)
        fields = dict(line.split(b":", 1) for line in (proc / "status").read_bytes().splitlines())
        return int(fields[b"Uid"].split()[1]), int(fields[b"PPid"]), (proc / "exe").readlink()
    raise ValueError("当前系统不支持 OpenCode 宿主识别")


def _mac_listeners(pid):
    result = _run(
        "/usr/sbin/lsof", "-nP", "-a", "-p", str(pid), "-iTCP", "-sTCP:LISTEN", "-Fn"
    )
    if result.returncode == 1 and not result.stdout and not result.stderr:
        return []
    records = result.stdout.splitlines()
    listeners = [row[1:] for row in records if row.startswith("n")]
    owners = [row for row in records if row.startswith("p")]
    if result.returncode or result.stderr or owners != [f"p{pid}"] or not listeners:
        raise ValueError("无法核实 OpenCode 宿主监听地址")
    return listeners


def _linux_listeners(proc):
    # Linux TCP tables cover a namespace. Only decode rows owned by the verified PID.
    sockets = set()
    for fd in (proc / "fd").iterdir():
        try:
            info = fd.stat()
        except FileNotFoundError:
            continue  # An unrelated descriptor closed during enumeration.
        if stat.S_ISSOCK(info.st_mode):
            sockets.add(str(info.st_ino))
    listeners = []
    for name in ("tcp", "tcp6"):
        table = proc / "net" / name
        if name == "tcp6" and not table.exists():
            continue
        with table.open() as rows:
            next(rows, None)
            for row in rows:
                fields = row.split()
                if fields[9] not in sockets or fields[3] != "0A":
                    continue
                address, port = fields[1].split(":")
                raw = b"".join(
                    int(address[i:i + 8], 16).to_bytes(4, sys.byteorder)
                    for i in range(0, len(address), 8)
                )
                host = str(ip_address(raw))
                if name == "tcp6":
                    host = f"[{host}]"
                listeners.append(f"{host}:{int(port, 16)}")
    return listeners


def _ancestor(target):
    pid = os.getppid()
    while pid > 1:
        uid, parent, command = _process(pid)
        if uid != os.geteuid():
            break
        if pid == target or (target is None and command.name in _BINARIES):
            # The official npm launcher also caches a native binary at bin/.opencode.
            if (
                command.name not in _BINARIES
                or not command.is_absolute()
                or not command.is_file()
                or not os.access(command, os.X_OK)
            ):
                raise ValueError("无法确认 OpenCode 宿主可执行文件")
            return pid, (uid, parent, command)
        # Embedded TUI workers can omit both markers. Only cross shell wrappers
        # in that case, never infer an active host from PATH or a project directory.
        if target is None and command.name not in _SHELLS:
            break
        pid = parent
    raise ValueError("OPENCODE_PID 与当前用户的 OpenCode 祖先进程不匹配")


def detected() -> bool:
    if os.getenv("OPENCODE") == "1":
        return True
    try:
        _ancestor(None)
        return True
    except (ValueError, *_PROCESS_ERRORS):
        return False


def resolve_host() -> tuple[str, str | None]:
    """Return the verified ancestor's executable and unique loopback listener, if any."""
    raw = os.getenv("OPENCODE_PID", "")
    target = None
    if raw or os.getenv("OPENCODE") == "1":
        if not re.fullmatch(r"[1-9][0-9]{0,9}", raw):
            raise ValueError("缺少有效的 OpenCode 宿主标识")
        target = int(raw)
    try:
        pid, identity = _ancestor(target)
        if sys.platform == "darwin":
            listeners = _mac_listeners(pid)
        else:
            listeners = _linux_listeners(Path("/proc") / str(pid))
        if _process(pid) != identity:
            raise ValueError("OpenCode 宿主发生变化")
    except _PROCESS_ERRORS as exc:
        raise ValueError("无法核实 OpenCode 宿主进程或监听地址") from exc
    binary = str(identity[2])
    if not listeners:
        return binary, None
    if len(listeners) != 1:
        raise ValueError("OpenCode 宿主有多个监听地址，无法唯一绑定")
    match = re.fullmatch(r"(?:127\.0\.0\.1|\[::1\]):([0-9]{1,5})", listeners[0])
    if not match or not 0 < int(match[1]) <= 65535:
        raise ValueError("OpenCode 宿主未使用本机回环地址")
    return binary, f"http://{listeners[0]}"
