"""Watch one CLI process independently of the calling process, including across resume."""

import os
import subprocess
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from runtime.core.store import replace
from runtime.processes import detached, stop_tree


def run(folder, sid, command):
    # Only this process, while it still owns the child, may signal its group.
    # A resumed command uses a stop request, never a PID read from a Job file.
    cancel = folder / "stop"
    with (folder / "started").open("x", encoding="ascii") as marker:
        marker.write(sid)
    if cancel.exists():
        return 130
    with (folder / "prompt.txt").open("rb") as prompt, (folder / "events.jsonl").open("xb") as log:
        try:
            child = subprocess.Popen(
                command, stdin=prompt, stdout=log, stderr=subprocess.DEVNULL, **detached()
            )
        except OSError:
            return 127
        while child.poll() is None:
            if cancel.exists():
                for force in ((True,) if os.name == "nt" else (False, True)):
                    try:
                        stop_tree(child.pid, force=force)
                        child.wait(timeout=2)
                        break
                    except subprocess.TimeoutExpired:
                        continue
                    except (OSError, RuntimeError):
                        if child.poll() is None:
                            raise
                        break
                if child.poll() is None:
                    # No exit receipt until the process is known to have stopped.
                    raise RuntimeError("无法确认 CLI 子进程已停止")
                return 130
            try:
                child.wait(timeout=0.15)
            except subprocess.TimeoutExpired:
                continue
        return child.returncode


if __name__ == "__main__":
    path = Path(sys.argv[1])
    code = run(path, sys.argv[2], sys.argv[3:])
    temp = path / "exit.tmp"
    temp.write_text(str(code), encoding="ascii")
    replace(temp, path / "exit")
