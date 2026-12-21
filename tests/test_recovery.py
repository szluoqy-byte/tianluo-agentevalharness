"""Crash boundaries using real checkpoints and receipts without a model."""

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/tianluo-eval-run/scripts"))
from runtime.adapters.claude_code import ClaudeCodeAdapter
from runtime.adapters.cli import Event
from runtime.core import environment
from runtime.core.store import RecoveryRequired, write
from runtime.core.trial import Trial


class ReceiptTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.job = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.task = SimpleNamespace(task_id="local", target_timeout=300, instruction="原题",
                                    user=None, prepare=None, cleanup=None)
        self.cli = ClaudeCodeAdapter("claude", "test")
        self.cli.submit = Mock()
        self.cli.wait = AsyncMock(return_value=Event("turn_end", "回答"))
        self.trial = self.open_trial()
        self.trial.state["deadline"] = 1e10
        self.trial.save("EXECUTING")

    def open_trial(self):
        return Trial(self.job, self.task, 1, {"mode": "full"}, self.cli)

    async def submit(self):
        self.trial.state["messages"] = [{"role": "user", "text": self.task.instruction}]
        await self.trial.ask("target", self.task.instruction)
        meta, folder, text = self.cli.submit.call_args.args
        folder.mkdir(parents=True)
        (folder / "prompt.txt").write_text(text, encoding="utf-8")
        (folder / "started").write_text(self.cli.receipt_id(meta), encoding="ascii")
        return folder

    async def test_resume_consumes_original_turn_once(self):
        folder = await self.submit()
        original = self.open_trial()
        self.assertEqual(await original.ask("target", "原题"), "回答")
        with self.assertRaises(RecoveryRequired):
            await original.ask("target", "另一个请求")
        self.cli.submit.assert_called_once()
        self.assertEqual(self.cli.wait.call_args.args[1], folder)

    async def test_absent_or_stale_receipt_cannot_authorize_replay(self):
        folder = await self.submit()
        marker = folder / "started"
        marker.unlink()
        with self.assertRaises(RecoveryRequired):
            await self.open_trial().resume()
        sid = self.trial.state["sessions"]["target"]["id"]
        marker.write_text(f"{sid}:0", encoding="ascii")
        with self.assertRaises(RecoveryRequired):
            await self.open_trial().resume()
        self.cli.submit.assert_called_once()

    async def test_missing_result_or_checkpoint_does_not_start_over(self):
        await self.submit()
        for name in ("result.json", "checkpoint.json"):
            path = self.trial.path / name
            original = path.read_bytes()
            path.unlink()
            with self.assertRaises(RecoveryRequired):
                await self.open_trial().resume()
            path.write_bytes(original)
        self.cli.submit.assert_called_once()

    async def test_moved_workdir_is_not_rebound(self):
        await self.submit()
        trial = self.open_trial()
        trial.state["sessions"]["target"]["directory"] = str(self.job)
        with self.assertRaisesRegex(RecoveryRequired, "目录"):
            await trial.resume()
        self.cli.submit.assert_called_once()

    async def test_permission_error_names_tool_without_copying_arguments(self):
        for permission, label in (("bash", "（bash）"), ("bash private.txt", ""), (None, "")):
            self.cli.wait.return_value = Event("permission", permission)
            trial = self.open_trial()
            trial.state["sessions"] = {}
            with self.assertRaises(RuntimeError) as error:
                await trial.ask("target", "原题")
            self.assertEqual(str(error.exception), f"target 工具权限被拒绝{label}，禁止代批")

    async def test_wait_checks_cancellation_and_backs_off(self):
        folder = await self.submit()
        meta = self.trial.state["sessions"]["target"]
        adapter = ClaudeCodeAdapter("claude", "test")
        cancel = Mock(side_effect=[None] * 6 + [RuntimeError("cancel")])
        with (
            patch("asyncio.sleep", new_callable=AsyncMock) as sleep,
            self.assertRaisesRegex(RuntimeError, "cancel"),
        ):
            await adapter.wait(meta, folder, cancel)
        self.assertEqual([c.args[0] for c in sleep.await_args_list], [0.1, 0.2, 0.4, 0.8, 1, 1])

    async def test_resume_script_requires_receipt_and_never_repeats_it(self):
        for phase, code in (("prepare", 0), ("cleanup", 1)):
            setattr(self.task, phase, self.job / f"{phase}.py")
            trial = self.trial
            trial.save("PREPARING" if phase == "prepare" else "CLEANING")
            receipt = trial.path / "environment" / f"{phase}.json"
            with patch.object(environment, "_run") as run:
                with self.assertRaises(RecoveryRequired):
                    await environment.script(trial, phase)
                write(receipt, {"exit_code": False})
                with self.assertRaises(RecoveryRequired):
                    await environment.script(trial, phase)
                write(receipt, {"exit_code": code})
                if code:
                    with self.assertRaisesRegex(RuntimeError, "退出码 1"):
                        await environment.script(trial, phase)
                else:
                    await environment.script(trial, phase)
                run.assert_not_called()

    async def test_cancel_cannot_clean_up_unconfirmed_prepare(self):
        self.task.prepare = self.job / "prepare.py"
        self.task.cleanup = self.job / "cleanup.py"
        self.trial.cwd("target").mkdir(parents=True)
        self.trial.checkpoint()
        self.trial.save("PREPARING")
        (self.job / "cancel.json").touch()
        with patch.object(environment, "_run") as run, self.assertRaises(RecoveryRequired):
            await self.open_trial().resume()
        run.assert_not_called()
        self.cli.submit.assert_not_called()
