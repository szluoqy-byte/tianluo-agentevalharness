"""Private OpenCode HTTP transport for hosts using in-process RPC."""

import os
import re
import secrets
import subprocess
import sys
import threading
from pathlib import Path

if not __package__:  # Launched with -I from the installed Skill.
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from runtime.processes import detached, stop_tree


def _receipt(stream, result):
    # Windows select() only supports sockets. A pipe reader also handles partial lines.
    with stream:
        remaining = 8192
        while remaining:
            line = stream.readline(remaining)
            if not line:
                return
            remaining -= len(line)
            match = re.fullmatch(
                rb"opencode server listening on (http://127\.0\.0\.1:\d+)\r?\n", line
            )
            if match:
                result.append(match[1].decode("ascii"))
                return


def start(command, workspace):
    # The CLI owns the listener. Accept only its startup receipt, never a guessed port.
    password = secrets.token_urlsafe(32)
    guard = subprocess.Popen(
        [sys.executable, "-I", str(Path(__file__).resolve()), *command],
        cwd=workspace,
        env={**os.environ, "OPENCODE_SERVER_PASSWORD": password},
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        **detached(),
    )
    try:
        result = []
        reader = threading.Thread(target=_receipt, args=(guard.stdout, result), daemon=True)
        reader.start()
        reader.join(timeout=15)
        if result:
            return result[0], password, guard
        raise RuntimeError("未能启动当前 OpenCode 的临时本机服务，请检查宿主版本和本机监听权限")
    except BaseException:
        guard.stdin.close()
        guard.wait(timeout=10)
        raise


def supervise(command):
    # The launcher and worker share the write end. Kernel EOF also covers a killed
    # worker. Only this process may stop its own child, never a discovered listener.
    server = subprocess.Popen(
        [*command, "serve", "--hostname", "127.0.0.1", "--port", "0", "--mdns", "false"],
        stdin=subprocess.DEVNULL,
        **detached(),
    )
    closed = threading.Event()

    def watch_lease():
        try:
            os.read(0, 1)
        finally:
            closed.set()

    try:
        threading.Thread(target=watch_lease, daemon=True).start()
        while server.poll() is None and not closed.wait(0.5):
            pass
    finally:
        if server.poll() is None:
            try:
                stop_tree(server.pid)
                server.wait(timeout=3)
            except (OSError, RuntimeError, subprocess.TimeoutExpired):
                server.kill()
                server.wait()


if __name__ == "__main__":
    supervise(sys.argv[1:])
