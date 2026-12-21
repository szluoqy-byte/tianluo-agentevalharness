"""Durable per-turn receipts for local CLI sessions."""

import asyncio
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from ...core.store import RecoveryRequired, decode, is_link
from ...processes import detached
from .. import Adapter, catalog


def host_path(value: str) -> Path:
    """Accept drive paths reported by a Git Bash or Cygwin host on native Windows."""
    if os.name == "nt" and (match := re.fullmatch(r"/(?:cygdrive/)?([A-Za-z])/(.*)", value)):
        value = f"{match[1]}:/{match[2]}"
    return Path(value)


def cli_path(command: str, setting: str) -> str:
    """Reject implicit current-directory matches, including on Windows."""
    path = host_path(command)
    binary = shutil.which(str(path)) if path.is_absolute() or command == path.name else None
    if not binary or not Path(binary).is_absolute():
        raise ValueError(f"未找到 CLI 的绝对路径，请用 {setting} 指定可执行文件绝对路径")
    return str(Path(binary).resolve())


def events(path):
    with path.open(encoding="utf-8-sig") as stream:
        for line in stream:
            if line.strip():
                yield decode(line)


def cli_version(binary, pattern, requirement):
    try:
        check = subprocess.run(
            [binary, "--version"], stdin=subprocess.DEVNULL, capture_output=True,
            timeout=10, check=False, encoding="utf-8", errors="replace",
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(requirement) from exc
    match = re.search(pattern, check.stdout)
    if check.returncode or not match:
        raise ValueError(requirement)
    return match[1]


class CLIAdapter(Adapter):
    def __init__(self, binary, version):
        self.binary = binary
        self.runtime_version = version
        self._processes = {}

    @classmethod
    def executable(cls, default, host_bin=None):
        """The first CLI signal is the user's binary override."""
        setting = cls.signals[0]
        command = os.getenv(setting, "").strip()
        if not command and host_bin and catalog()[cls.type].matches():
            command = os.getenv(host_bin)
            if command and not host_path(command).is_absolute():
                raise ValueError(f"宿主提供的 {host_bin} 必须是绝对路径")
        return cli_path(command or default, setting)

    def verify_skill(self, meta, folder, name):
        return self._loaded(
            folder / "events.jsonl", meta.get("native_id", meta["id"]), name,
            self.skill_directory(Path(meta["directory"]), name),
        )

    def submit(self, meta, folder, text):
        """Each turn owns one exclusive directory. Never overwrite an existing receipt."""
        folder.mkdir(mode=0o700, parents=True)
        command = self._command(meta)
        (folder / "prompt.txt").write_text(text, encoding="utf-8", newline="")
        env = self._role_env(meta["role"])
        # Do not forward another adapter's TianLuo credentials to a model's shell.
        for name, spec in catalog().items():
            if name != self.type:
                for key in spec.secrets:
                    if key.startswith("TL_"):
                        env.pop(key, None)
        env["PWD"] = meta["directory"]
        try:
            self._processes[meta["id"]] = subprocess.Popen(
                [sys.executable, "-I", str(Path(__file__).with_name("turn.py")),
                 str(folder), self.receipt_id(meta), *command],
                cwd=meta["directory"], env=env, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **detached(),
            )
        except OSError:
            # No watcher started. Its failure is a known outcome.
            (folder / "started").write_text(self.receipt_id(meta), encoding="ascii")
            (folder / "exit").write_text("127", encoding="ascii")

    def confirm(self, meta, folder):
        marker = folder / "started"
        if is_link(folder) or any(is_link(folder / name) for name in (
            "started", "prompt.txt", "events.jsonl", "exit",
        )):
            raise RecoveryRequired("CLI 回执路径不能是链接")
        if not marker.is_file() or marker.read_text(encoding="ascii") != self.receipt_id(meta):
            raise RecoveryRequired(f"{meta['role']} 无法核实原轮次，禁止重发")

    async def wait(self, meta, folder, check_cancel):
        process = self._processes.get(meta["id"])
        receipt = folder / "exit"
        delay = 0.1
        while True:
            check_cancel()
            if process is None or process.poll() is not None:
                if receipt.is_file():
                    break
                if process is not None:
                    raise RecoveryRequired("CLI 子进程没有留下退出回执")
            await asyncio.sleep(delay)
            delay = min(1, delay * 2)
        self.confirm(meta, folder)
        return await asyncio.to_thread(
            self._result, folder / "events.jsonl", meta, Path(meta["directory"]),
            int(receipt.read_text(encoding="ascii")),
        )

    async def stop(self, meta, folder):
        receipt = folder / "exit"
        process = self._processes.pop(meta["id"], None)
        if not receipt.exists():
            (folder / "stop").touch()
            # Allow time for Windows taskkill and the exit receipt.
            async with asyncio.timeout(10):
                while not receipt.is_file():
                    if process and process.poll() is not None and not receipt.is_file():
                        raise RecoveryRequired("无法核实 CLI 退出")
                    await asyncio.sleep(0.1)
        self.confirm(meta, folder)
        if process:
            await asyncio.to_thread(process.wait)
