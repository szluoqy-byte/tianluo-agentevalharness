"""Business scripts run only from the job snapshot, never via a shell string."""

import asyncio
import os
import shutil
import subprocess
import sys
from pathlib import Path
from time import monotonic

from ..processes import detached, stop_tree
from .store import RecoveryRequired, read, write


def _bash():
    binary = shutil.which("bash")
    if os.name != "nt":
        return binary
    # System32/bash.exe launches WSL, which cannot consume native Windows paths.
    if binary and Path(binary).parent.name.lower() != "system32":
        return binary
    candidates = []
    if git := shutil.which("git.exe"):
        candidates.append(Path(git).resolve().parents[1] / "bin/bash.exe")
    for key in ("ProgramFiles", "ProgramW6432", "LOCALAPPDATA"):
        if location := os.getenv(key):
            base = Path(location) / "Programs" if key == "LOCALAPPDATA" else Path(location)
            candidates.append(base / "Git/bin/bash.exe")
    return next((str(path) for path in candidates if path.is_file()), None)


def script_command(source: Path):
    suffix = source.suffix.lower()
    if suffix == ".py":
        return [sys.executable, "-X", "utf8", str(source)]
    if suffix == ".ps1":
        shell = shutil.which("pwsh") or shutil.which("powershell.exe")
        if not shell:
            raise ValueError("执行 .ps1 需要 PowerShell 7 或 Windows PowerShell")
        if Path(shell).name.lower() == "powershell.exe":
            data = source.read_bytes()
            if not data.isascii() and not data.startswith((b"\xef\xbb\xbf", b"\xff\xfe", b"\xfe\xff")):
                raise ValueError("Windows PowerShell 5.1 的非 ASCII 脚本请保存为 UTF-8 BOM 或使用 pwsh")
        return [shell, "-NoLogo", "-NoProfile", "-NonInteractive", "-File", str(source)]
    if suffix == ".sh":
        if not (shell := _bash()):
            raise ValueError("执行 .sh 需要 Bash，Windows 可安装 Git for Windows 或改用 .py/.ps1")
        return [shell, source.as_posix()]
    raise ValueError(f"不支持的环境脚本类型: {suffix}")


async def script(trial, phase):
    source = getattr(trial.task, phase)
    if not source:
        return
    folder = trial.path / "environment"
    receipt = folder / f"{phase}.json"
    stage = "PREPARING" if phase == "prepare" else "CLEANING"
    if trial.phase == stage:
        # Persisting the phase already records intent. Never rerun without a receipt.
        try:
            code = read(receipt)["exit_code"]
            if type(code) is not int:
                raise ValueError("无效的退出码")
        except (OSError, ValueError, KeyError) as exc:
            raise RecoveryRequired("环境脚本中断，须先核实副作用") from exc
    else:
        folder.mkdir(exist_ok=True)
        receipt.unlink(missing_ok=True)
        code = await _run(trial, phase, source, folder, stage)
    if code:
        raise RuntimeError(f"{phase} 退出码 {code}，请查看 environment/{phase}.log")


async def _run(trial, phase, source, folder, stage):
    cwd = trial.cwd("target")
    cwd.mkdir(parents=True, exist_ok=True)
    env = {
        **os.environ,
        "TL_JOB_ID": trial.job.name,
        "TL_TASK_ID": trial.task.task_id,
        "TL_TRIAL_ID": trial.id,
        "TL_TASK_DIR": str(trial.task.path),
        "TL_WORK_DIR": str(cwd),
        "TL_OUTPUT_DIR": str(folder),
    }
    env.update(PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    for key in (
        "OPENCODE_CONFIG_CONTENT", "OPENCODE_SERVER_PASSWORD", "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_MESSAGING_SOCKET",
        "CLAUDE_CODE_MESSAGING_TOKEN", "TL_GDECLAW_TOKEN", "CODEAGENT_API_KEY",
        "CODEAGENT_AUTH_TOKEN", "CODEAGENT_SNAP_TRACE_ID",
    ):
        env.pop(key, None)
    command = script_command(source)
    start = monotonic()
    with (folder / f"{phase}.log").open("ab") as log:
        trial.save(stage)
        try:
            proc = await asyncio.create_subprocess_exec(
                *command,
                cwd=cwd,
                env=env,
                stdout=log,
                stderr=log,
                **detached(),
                stdin=asyncio.subprocess.DEVNULL,
            )
        except OSError:
            write(folder / f"{phase}.json", {"exit_code": 127, "duration_sec": monotonic() - start})
            raise
        try:
            async with asyncio.timeout(trial.task.environment_timeout):
                waiter = asyncio.create_task(proc.wait())
                while not waiter.done():
                    if phase == "prepare":
                        trial.check_cancel()
                    await asyncio.wait([waiter], timeout=0.1)
        finally:
            if proc.returncode is None:
                try:
                    await asyncio.to_thread(stop_tree, proc.pid, force=True)
                    await asyncio.wait_for(proc.wait(), timeout=5)
                except (OSError, RuntimeError, TimeoutError, subprocess.TimeoutExpired) as exc:
                    if proc.returncode is None:
                        raise RecoveryRequired("无法确认环境脚本及其子进程停止，请核实后恢复") from exc
            write(
                folder / f"{phase}.json",
                {"exit_code": proc.returncode, "duration_sec": monotonic() - start},
            )
    return proc.returncode
