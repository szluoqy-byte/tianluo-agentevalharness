"""Business scripts run only from the job snapshot, never via a shell string."""

import asyncio
import os
import signal
import sys
from time import monotonic

from ..adapters.registry import installed_specs
from .store import write


async def script(trial, phase):
    source = getattr(trial.task, phase)
    if not source:
        return
    folder = trial.path / "environment"
    folder.mkdir(exist_ok=True)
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
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    for spec in installed_specs():
        for credential in spec.secret_env:
            env.pop(credential, None)
    command = {".sh": "bash", ".py": sys.executable}[source.suffix]
    start = monotonic()
    trial.state["environment"] = phase
    trial.checkpoint()
    with (folder / f"{phase}.log").open("ab") as log:
        proc = await asyncio.create_subprocess_exec(
            command,
            str(source),
            cwd=cwd,
            env=env,
            stdout=log,
            stderr=log,
            start_new_session=True,
            stdin=asyncio.subprocess.DEVNULL,
        )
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
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                await proc.wait()
            write(
                folder / f"{phase}.json",
                {"exit_code": proc.returncode, "duration_sec": monotonic() - start},
            )
            trial.state.pop("environment")
            trial.checkpoint()
    if proc.returncode:
        raise RuntimeError(f"{phase} 退出码 {proc.returncode}，请查看 environment/{phase}.log")
