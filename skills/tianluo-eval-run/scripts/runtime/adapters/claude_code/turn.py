"""Watch one CLI process independently of the Job worker, including across resume."""

import os
import signal
import subprocess
import sys
from pathlib import Path


def run(folder, command):
    # Only this process, while it still owns the child, may signal its group.
    # A resumed worker uses a stop request, never a PID read from a Job file.
    cancel = folder / "stop"
    (folder / "started").touch(exist_ok=False)
    if cancel.exists():
        return 130
    with (folder / "prompt.txt").open("rb") as prompt, (folder / "events.jsonl").open("xb") as log:
        try:
            child = subprocess.Popen(
                command, stdin=prompt, stdout=log, stderr=subprocess.DEVNULL, start_new_session=True
            )
        except OSError:
            return 127
        while child.poll() is None:
            if cancel.exists():
                for sig in (signal.SIGTERM, signal.SIGKILL):
                    try:
                        os.killpg(child.pid, sig)
                    except ProcessLookupError:
                        break
                    try:
                        child.wait(timeout=2)
                        break
                    except subprocess.TimeoutExpired:
                        continue
                child.wait()
                return 130
            try:
                child.wait(timeout=0.15)
            except subprocess.TimeoutExpired:
                continue
        return child.returncode


if __name__ == "__main__":
    path = Path(sys.argv[1])
    code = run(path, sys.argv[2:])
    temp = path / "exit.tmp"
    temp.write_text(str(code), encoding="ascii")
    temp.replace(path / "exit")
