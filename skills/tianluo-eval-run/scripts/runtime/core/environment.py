"""Local scripts use an argument vector, a filtered environment and an exit receipt."""

import asyncio
import os
import shutil
import subprocess
import sys
from pathlib import Path
from time import monotonic

from ..adapters import catalog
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
    variables = {
        "TL_JOB_ID": trial.job.name,
        "TL_TASK_ID": trial.task.task_id,
        "TL_TRIAL_ID": trial.id,
        "TL_TASK_DIR": str(trial.task.path),
        "TL_WORK_DIR": str(cwd),
        "TL_OUTPUT_DIR": str(folder),
    }
    command = script_command(source)
    with (folder / f"{phase}.log").open("ab") as log:
        trial.save(stage)
        return await run_local(
            command, cwd, log, folder / f"{phase}.json", variables=variables,
            timeout=trial.task.environment_timeout,
            check_cancel=trial.check_cancel if phase == "prepare" else None,
        )


async def run_local(command, cwd, log, receipt, *, variables=None, timeout=None,
                    check_cancel=None, run_id=None):
    """Supervise prepare, cleanup and judge.py without exposing adapter secrets."""
    env = {**os.environ, **(variables or {})}
    env.update(PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    for spec in catalog().values():
        for key in spec.secrets:
            env.pop(key, None)

    start = monotonic()

    def record(code):
        data = {"exit_code": code, "duration_sec": monotonic() - start}
        if run_id is not None:
            data["run_id"] = run_id
        write(receipt, data)

    # Cancellation during process creation must not orphan a newly started script.
    launch = asyncio.create_task(asyncio.create_subprocess_exec(
        *command, cwd=cwd, env=env, stdout=log, stderr=log, **detached(),
        stdin=asyncio.subprocess.DEVNULL,
    ))

    async def finish():
        try:
            proc = await launch
        except OSError:
            record(127)
            raise
        if proc.returncode is None:
            try:
                await asyncio.to_thread(stop_tree, proc.pid, force=True)
                await asyncio.wait_for(proc.wait(), timeout=5)
            except (OSError, RuntimeError, TimeoutError, subprocess.TimeoutExpired) as exc:
                if proc.returncode is None:
                    raise RecoveryRequired("无法确认脚本及其子进程停止，请核实后恢复") from exc
        record(proc.returncode)

    try:
        proc = await asyncio.shield(launch)
        async with asyncio.timeout(timeout):
            waiter = asyncio.create_task(proc.wait())
            while not waiter.done():
                if check_cancel:
                    check_cancel()
                await asyncio.wait([waiter], timeout=0.1)
            return waiter.result()
    finally:
        # The scoring deadline can expire while a user cancellation is stopping the tree.
        stopping = asyncio.create_task(finish())
        try:
            await asyncio.shield(stopping)
        except asyncio.CancelledError:
            await stopping
            raise
