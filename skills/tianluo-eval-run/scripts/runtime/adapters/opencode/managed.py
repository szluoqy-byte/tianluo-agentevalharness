"""Private OpenCode HTTP transport for hosts using in-process RPC."""

import os
import re
import secrets
import select
import subprocess
import sys
from pathlib import Path
from time import monotonic


def start(binary, workspace):
    # The CLI owns the listener. Accept only its startup receipt, never a guessed port.
    password = secrets.token_urlsafe(32)
    guard = subprocess.Popen(
        [sys.executable, "-I", str(Path(__file__).resolve()), binary],
        cwd=workspace,
        env={**os.environ, "OPENCODE_SERVER_PASSWORD": password},
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        deadline = monotonic() + 15
        output = b""
        with guard.stdout as stream:
            while len(output) < 8192:
                if not select.select([stream], [], [], max(0, deadline - monotonic()))[0]:
                    break
                chunk = os.read(stream.fileno(), 1024)
                if not chunk:
                    break
                output += chunk
                match = re.search(
                    rb"(?m)^opencode server listening on (http://127\.0\.0\.1:\d+)\r?\n", output
                )
                if match:
                    return match[1].decode("ascii"), password, guard
        raise RuntimeError("未能启动当前 OpenCode 的临时本机服务，请检查宿主版本和本机监听权限")
    except BaseException:
        guard.stdin.close()
        guard.wait(timeout=5)
        raise


def supervise(binary):
    # The launcher and worker share the write end. Kernel EOF also covers a killed
    # worker. Only this process may stop its own child, never a discovered listener.
    server = subprocess.Popen(
        [binary, "serve", "--hostname", "127.0.0.1", "--port", "0", "--mdns", "false"],
        stdin=subprocess.DEVNULL,
    )
    try:
        while server.poll() is None:
            if select.select([sys.stdin], [], [], 1)[0]:
                break
    finally:
        if server.poll() is None:
            server.terminate()
            try:
                server.wait(timeout=3)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()


if __name__ == "__main__":
    supervise(sys.argv[1])
