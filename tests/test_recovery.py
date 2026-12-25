"""Crash boundaries using real checkpoints and receipts without a model."""

import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/tianluo-eval-run/scripts"))
from runtime.adapters import Event, SessionExport
from runtime.adapters.cli import CLIAdapter
from runtime.core import dialogue, environment, scheduler
from runtime.core.store import RecoveryRequired, read, write
from runtime.core.trial import Cancelled, Trial


class ReceiptTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.job = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.task = SimpleNamespace(task_id="local", target_timeout=300, instruction="原题",
                                    user=None, prepare=None, cleanup=None)
        self.cli = CLIAdapter("fixture", "test")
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

    async def test_correction_cannot_be_spent_again_after_resume(self):
        self.task.user = "@correct 负责人报错时，更正为小王。"
        self.task.max_user_replies = 5
        self.trial.ask = AsyncMock(side_effect=["负责人是小李", "@correct 1 小王", RecoveryRequired()])
        with self.assertRaises(RecoveryRequired):
            await dialogue.converse(self.trial)
        resumed = self.open_trial()
        resumed.ask = AsyncMock(side_effect=["负责人是小李", "@correct 1 小王"])
        with self.assertRaisesRegex(ValueError, "授权"):
            await dialogue.converse(resumed)
        self.assertEqual(resumed.ask.await_args_list[0].args, ("target", "小王"))
        self.assertNotIn("更正为", resumed.ask.await_args_list[1].args[1])

    async def test_resume_multiline_user_response_without_replaying_either_role(self):
        self.task.user = "只回答追问。"
        self.task.max_user_replies = 1
        prompts = []

        def submit(meta, folder, text):
            folder.mkdir(parents=True)
            (folder / "prompt.txt").write_text(text, encoding="utf-8")
            prompts.append((meta["role"], meta["id"], text))

        self.cli.submit.side_effect = submit
        answer = "负责人是小王。\n优先级 P2。"
        self.cli.wait.side_effect = [
            Event("turn_end", "谁负责，优先级呢？"), RecoveryRequired(),
            Event("turn_end", answer), Event("turn_end", "已登记。"),
        ]
        with self.assertRaises(RecoveryRequired):
            await dialogue.converse(self.trial)
        resumed = self.open_trial()
        self.assertEqual(await dialogue.converse(resumed), "reply_limit")
        self.assertEqual([role for role, *_ in prompts], ["target", "user", "target"])
        self.assertEqual(prompts[0][1], prompts[2][1])
        self.assertEqual(prompts[2][2], answer)
        self.assertEqual(resumed.state["messages"][2]["text"], answer)

    async def test_resume_never_resubmits_an_old_format_check(self):
        self.trial.state["sessions"]["user"] = {"position": "2:followup", "count": 2}
        self.trial.checkpoint()
        with self.assertRaisesRegex(RecoveryRequired, "禁止重发"):
            await self.open_trial().ask("user", "TL_USER")
        self.cli.submit.assert_not_called()

    async def test_shared_workspace_serializes_queued_judges_after_resume(self):
        config = {"runtime_type": "shared", "target_concurrency": 2, "judge_concurrency": 3}
        trials = []
        active = 0

        async def resume(trial):
            nonlocal active
            active += 1
            await asyncio.sleep(0)
            self.assertEqual(active, 1)
            active -= 1
            trial.phase = "TERMINAL"

        for _ in range(3):
            trial = SimpleNamespace(phase="EVALUATION_QUEUED",
                                    result={"verdict": "pass", "cleanup_status": "skipped"})
            trial.resume = lambda t=trial: resume(t)
            trials.append(trial)
        with patch.object(scheduler, "catalog", return_value={"shared": SimpleNamespace(serial=True)}):
            status = await scheduler.schedule(self.job, config, trials)
        self.assertEqual(status["terminal"], 3)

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
        adapter = CLIAdapter("fixture", "test")
        cancel = Mock(side_effect=[None] * 6 + [RuntimeError("cancel")])
        with (
            patch("asyncio.sleep", new_callable=AsyncMock) as sleep,
            self.assertRaisesRegex(RuntimeError, "cancel"),
        ):
            await adapter.wait(meta, folder, cancel)
        self.assertEqual([c.args[0] for c in sleep.await_args_list], [0.1, 0.2, 0.4, 0.8, 1, 1])

    async def test_judge_keeps_staged_skill_identity_before_and_after_submission(self):
        self.task.grading_mode = "judge"
        self.task.judge_timeout = 300
        self.task.path = self.job / "snapshot/tasks/local"
        self.task.judge_dir = self.task.path / "tests"
        source = self.task.judge_dir / "judge-skill"
        source.mkdir(parents=True)
        (source / "SKILL.md").write_text("---\nname: grade\ndescription: test\n---\nok", encoding="utf-8")
        (self.trial.path / "target").mkdir()
        self.cli.private_dir = ".test"
        self.trial.checkpoint()
        self.trial.save("EVALUATION_QUEUED")
        with (
            patch.object(self.trial, "ask", side_effect=RecoveryRequired("before submit")),
            self.assertRaisesRegex(RecoveryRequired, "before submit"),
        ):
            await self.trial.resume()
        staged, = (self.trial.cwd("judge") / ".test/skills").iterdir()
        self.cli.submit.assert_not_called()

        def submit(meta, folder, text):
            folder.mkdir(parents=True)
            (folder / "prompt.txt").write_text(text, encoding="utf-8", newline="")
            (folder / "started").write_text(self.cli.receipt_id(meta), encoding="ascii")
            (folder / "exit").write_text("0", encoding="ascii")

        self.cli.submit.side_effect = submit
        reply = '{"verdict":"pass","reward":1,"reason":"ok","judge_metrics":{"count":3}}'
        self.cli.wait.side_effect = [RecoveryRequired("after submit"), Event("turn_end", reply)]
        self.cli._loaded = Mock(return_value=True)
        self.cli.export = Mock(return_value=SessionExport({}))
        with self.assertRaisesRegex(RecoveryRequired, "after submit"):
            await self.open_trial().resume()
        resumed = self.open_trial()
        await resumed.resume()
        self.assertEqual(resumed.result["verdict"], "pass")
        self.assertEqual(read(resumed.path / "result.json")["judge_metrics"], {"count": 3})
        self.cli.submit.assert_called_once()
        meta, folder, text = self.cli.submit.call_args.args
        self.assertIn(staged.name, text)
        self.assertEqual(list(staged.parent.iterdir()), [staged])
        self.cli._loaded.assert_called_once_with(folder / "events.jsonl", meta["id"], staged.name, staged)

    async def test_resume_judge_script_requires_matching_exit_receipt_even_if_reward_exists(self):
        self.task.grading_mode = "script"
        self.task.judge_timeout = 300
        self.trial.state.update(judge_script_id="attempt", judge_deadline=1e10)
        self.trial.checkpoint()
        self.trial.save("EVALUATING")
        write(self.trial.cwd("judge") / "output/reward.json", {"verdict": "pass", "reward": 1, "reason": "ok"})
        receipt = self.trial.path / "judge.json"
        with patch.object(environment, "run_local") as run:
            for data in (None, {"run_id": "other", "exit_code": 0}, {"run_id": "attempt", "exit_code": False}):
                if data:
                    write(receipt, data)
                with self.assertRaisesRegex(RecoveryRequired, "judge.py"):
                    await self.open_trial().resume()
            (self.job / "cancel.json").touch()
            with self.assertRaises(RecoveryRequired):
                await self.open_trial().resume()
            (self.job / "cancel.json").unlink()
            write(receipt, {"run_id": "attempt", "exit_code": 0})
            resumed = self.open_trial()
            await resumed.resume()
            self.assertEqual((resumed.phase, resumed.result["verdict"]), ("TERMINAL", "pass"))
            run.assert_not_called()
        self.cli.submit.assert_not_called()

    async def test_deadline_during_script_cancellation_waits_for_stop_receipt(self):
        proc = Mock(pid=123, returncode=None, wait=AsyncMock(return_value=-9))
        receipt = self.trial.path / "judge.json"

        async def during_stop(func, pid, *, force):
            self.assertIs(func, environment.stop_tree)
            task.cancel()  # The outer scoring deadline expires during process shutdown.
            await asyncio.sleep(0)
            proc.returncode = -9

        with (
            patch.object(asyncio, "create_subprocess_exec", return_value=proc),
            patch.object(asyncio, "to_thread", new=during_stop),
        ):
            task = asyncio.create_task(environment.run_local(
                ["judge.py"], self.job, None, receipt, check_cancel=Mock(side_effect=Cancelled),
            ))
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual(read(receipt)["exit_code"], -9)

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
