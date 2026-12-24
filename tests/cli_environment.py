"""Keep integration tests on the local fixture, including on native Windows."""

import os
import re
import shutil
import tempfile
import time
from contextlib import contextmanager


def requested_judge_skill(prompt):
    return re.search(r"加载 (tl-judge-[0-9a-f]{32})。", prompt)[1]


@contextmanager
def temporary_project():
    """Windows can briefly hold files after a CLI exits."""
    temp = tempfile.TemporaryDirectory()
    try:
        yield temp.name
    finally:
        deadline = time.monotonic() + 10
        while True:
            try:
                temp.cleanup()
                break
            except OSError as exc:
                if getattr(exc, "winerror", None) not in (5, 32, 33, 145) or time.monotonic() >= deadline:
                    raise
                time.sleep(0.1)


def isolated_environment(home):
    env = {"PATH": os.environ["PATH"], "HOME": str(home)}
    if os.name == "nt":
        # CreateProcess and native CLIs need these even for an isolated user profile.
        for key in ("SystemRoot", "WINDIR", "COMSPEC", "PATHEXT", "ProgramFiles",
                    "ProgramFiles(x86)", "ProgramW6432"):
            if key in os.environ:
                env[key] = os.environ[key]
        env["USERPROFILE"] = str(home)
        for key in ("TEMP", "TMP", "APPDATA", "LOCALAPPDATA"):
            folder = home / key
            folder.mkdir(exist_ok=True)
            env[key] = str(folder)
    return env


if os.name == "nt":
    PYTHON = "py -3 -X utf8" if shutil.which("py") else "python -X utf8"
else:
    PYTHON = "python3.11" if shutil.which("python3.11") else "python3"
