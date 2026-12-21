"""Run's Windows branches, including checks that can run without Windows or an LLM."""

import asyncio
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/tianluo-eval-run/scripts"))
from runtime import processes
from runtime.adapters import cli
from runtime.core import environment, store


class PortableRun(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "测试 workspace"
        self.root.mkdir()

    def test_single_writer_and_release(self):
        with store.writer(self.root), self.assertRaisesRegex(RuntimeError, "已有进程"), store.writer(self.root):
            self.fail("duplicate writer")
        with store.writer(self.root):
            store.write(self.root / "status.json", {"state": "检查通过"})

    def test_windows_files_and_short_lived_sharing_violation(self):
        path = self.root / "状态.json"
        for codec in ("utf-8-sig", "utf-16"):
            path.write_bytes('{"状态":"成功"}\r\n'.encode(codec))
            self.assertEqual(store.read(path), {"状态": "成功"})
        source = self.root / "new.json"
        store.write(source, {"状态": "成功"})
        data = source.read_bytes()
        self.assertEqual(data, '{\n  "状态": "成功"\n}\n'.encode())
        replace = Mock(side_effect=[PermissionError(), None])
        with patch.object(store, "os", SimpleNamespace(name="nt", replace=replace)):
            store.replace(source, path)
            self.assertEqual(replace.call_count, 2)
            replace.side_effect = PermissionError()
            with patch.object(store.time, "sleep"), self.assertRaises(PermissionError):
                store.replace(source, path)

    def test_cli_does_not_pick_up_a_project_executable(self):
        with patch.object(shutil, "which", return_value="./opencode.exe") as lookup:
            for command in ("opencode", "./opencode"):
                with self.assertRaisesRegex(ValueError, "TL_OPENCODE_BIN"):
                    cli.cli_path(command, "TL_OPENCODE_BIN")
            lookup.assert_called_once_with("opencode")

    def test_windows_host_paths(self):
        with (
            patch.object(cli, "os", SimpleNamespace(name="nt")),
            patch.object(cli, "Path", PureWindowsPath),
        ):
            for directory in ("/c/目录 A/cli", "/cygdrive/c/目录 A/cli", "C:/目录 A/cli"):
                self.assertEqual(cli.host_path(directory), PureWindowsPath(r"C:\目录 A\cli"))
            unc = r"\\storage\shared\任务"
            self.assertEqual(cli.host_path(unc), PureWindowsPath(unc))
            self.assertFalse(cli.host_path("relative/cli").is_absolute())

    def test_powershell_arguments_and_legacy_encoding(self):
        script = self.root / "准备 & 检查.ps1"
        command = "Write-Output '中文'\r\n"
        script.write_bytes(command.encode())
        with patch.object(environment.shutil, "which", return_value="pwsh.exe"):
            self.assertEqual(environment.script_command(script), [
                "pwsh.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-File", str(script)
            ])
        with patch.object(environment.shutil, "which", side_effect=lambda name: (
            "powershell.exe" if name == "powershell.exe" else None
        )):
            with self.assertRaisesRegex(ValueError, "BOM"):
                environment.script_command(script)
            script.write_bytes(command.encode("utf-8-sig"))
            self.assertEqual(environment.script_command(script)[0], "powershell.exe")
        with (
            patch.object(environment.shutil, "which", return_value=None),
            self.assertRaisesRegex(ValueError, "PowerShell"),
        ):
            environment.script_command(script)

    def test_bash_and_python_argument_boundaries(self):
        script = self.root / "run & test.sh"
        with patch.object(environment, "_bash", return_value="git bash.exe"):
            self.assertEqual(environment.script_command(script), ["git bash.exe", script.as_posix()])
        with (
            patch.object(environment, "_bash", return_value=None),
            self.assertRaisesRegex(ValueError, "Bash"),
        ):
            environment.script_command(script)
        source = script.with_suffix(".py")
        self.assertEqual(environment.script_command(source), [sys.executable, "-X", "utf8", str(source)])

    def test_run_powershell_script_if_available(self):
        shell = shutil.which("pwsh") or shutil.which("powershell.exe")
        if not shell:
            self.skipTest("PowerShell unavailable")
        if os.name == "nt":
            policy = subprocess.check_output(
                [shell, "-NoProfile", "-NonInteractive", "-Command", "Get-ExecutionPolicy"],
                encoding="ascii", errors="replace", timeout=15,
            ).strip()
            if policy in ("Restricted", "AllSigned"):
                self.skipTest(f"PowerShell script execution policy: {policy}")
        source = self.root / "准备 & 检查.ps1"
        source.write_text(
            "$ErrorActionPreference = 'Stop'\n"
            "if ($env:TL_TASK_ID -ne '示例') { exit 3 }\n"
            "Set-Content -LiteralPath '.\\结果.txt' -Encoding UTF8 -Value '中文'\n",
            encoding="utf-8-sig", newline="\r\n",
        )
        work = self.root / "work"
        trial = SimpleNamespace(
            job=self.root, path=self.root, id="trial-001", state={}, phase="PENDING", save=Mock(),
            task=SimpleNamespace(path=self.root, prepare=source, task_id="示例", environment_timeout=20),
            cwd=lambda role: work, checkpoint=Mock(), check_cancel=Mock(),
        )
        asyncio.run(environment.script(trial, "prepare"))
        self.assertEqual((work / "结果.txt").read_text(encoding="utf-8-sig").strip(), "中文")
        self.assertEqual(store.read(self.root / "environment/prepare.json")["exit_code"], 0)
        self.assertNotIn("environment", trial.state)

    def test_taskkill_targets_only_child_tree_and_reports_failure(self):
        win = SimpleNamespace(name="nt", environ={"SystemRoot": str(self.root)})
        with (
            patch.object(processes, "os", win),
            patch.object(subprocess, "CREATE_NO_WINDOW", 8, create=True),
            patch.object(subprocess, "run") as run,
        ):
            run.return_value.returncode = 0
            processes.stop_tree(1234)
            self.assertEqual(run.call_args.args[0], [
                str(self.root / "System32/taskkill.exe"), "/PID", "1234", "/T", "/F",
            ])
            run.return_value.returncode = 1
            with self.assertRaisesRegex(RuntimeError, "无法确认"):
                processes.stop_tree(1234)

    @unittest.skipUnless(os.name == "nt", "requires native Windows filesystem")
    def test_artifacts_skip_junctions_and_mixed_case_private_dirs(self):
        source = self.root / "work"
        (source / ".ClAuDe").mkdir(parents=True)
        outside = self.root / "private"
        outside.mkdir()
        (outside / "secret").touch()
        link = source / "link"
        subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/j", str(link), str(outside)],
                       check=True, capture_output=True)
        skipped = store.copy_files(source, self.root / "out", artifacts=True)
        self.assertEqual(set(skipped), {".ClAuDe", "link"})
        self.assertEqual(list((self.root / "out").iterdir()), [])
