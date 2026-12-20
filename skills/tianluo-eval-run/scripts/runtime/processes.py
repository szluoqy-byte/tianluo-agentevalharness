"""Process ownership and handle handoff for the Run CLI and its watchers."""

import os
import signal
import subprocess
from contextlib import contextmanager
from pathlib import Path


def detached():
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


@contextmanager
def worker_options(fds):
    """Keep the service lease alive across launcher exit, without inheriting unrelated handles."""
    if os.name != "nt" or not fds:
        yield {**detached(), **({"pass_fds": fds} if fds else {})}
        return

    import msvcrt

    handles = [msvcrt.get_osfhandle(fd) for fd in fds]
    info = subprocess.STARTUPINFO(lpAttributeList={"handle_list": handles})
    previous = {handle: os.get_handle_inheritable(handle) for handle in handles}
    try:
        for handle in handles:
            os.set_handle_inheritable(handle, True)
        yield {**detached(), "startupinfo": info}
    finally:
        for handle, flag in previous.items():
            os.set_handle_inheritable(handle, flag)


def stop_tree(pid, *, force=False):
    """Called only for a live child owned by the caller, never a PID from an archive."""
    if os.name == "nt":
        taskkill = Path(os.environ["SystemRoot"]) / "System32/taskkill.exe"
        result = subprocess.run(
            [str(taskkill), "/PID", str(pid), "/T", "/F"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if result.returncode:
            raise RuntimeError("Windows 无法确认子进程树已停止")
    else:
        try:
            os.killpg(pid, signal.SIGKILL if force else signal.SIGTERM)
        except ProcessLookupError:
            pass
