"""Protocol-only regression tests: no server, task execution or model requests."""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/tianluo-eval-run/scripts"))
from runtime.adapters.base import Event
from runtime.adapters.opencode.adapter import (
    OpenCodeAdapter,
    TransientReadError,
    _message_id,
)
from runtime.core.recovery import RecoveryRequired, reconcile
from runtime.core.trial import Trial


class TransportTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.oc = OpenCodeAdapter("http://localhost:4096")
        self.cwd = Path.cwd()
        self.oc._directories["ses_1"] = self.cwd

    async def test_idle_polling_backs_off_and_resets_after_each_turn(self):
        trial = object.__new__(Trial)
        trial.adapter = self.oc
        trial.state = {"sessions": {"target": "ses_1"}, "seen": {}}
        trial.cwd = Mock(return_value=self.cwd)
        trial.check_cancel = Mock()
        first = Event("question", "que_1")
        final = Event("turn_end", "msg_2", "done")
        self.oc.poll = AsyncMock(side_effect=[None] * 5 + [first, first, final])
        with patch("asyncio.sleep", new_callable=AsyncMock) as sleep:
            self.assertEqual(await trial.receive("target"), first)
            self.assertEqual(await trial.receive("target"), final)
        self.assertEqual([c.args[0] for c in sleep.await_args_list], [0.15, 0.3, 0.6, 1, 1, 0.15])
        self.assertEqual(trial.check_cancel.call_count, self.oc.poll.await_count)

    async def test_permission_error_names_tool_without_copying_arguments(self):
        trial = object.__new__(Trial)
        trial.adapter = self.oc
        trial.state = {"sessions": {"target": "ses_1"}, "seen": {}}
        trial.cwd = Mock(return_value=self.cwd)
        trial.check_cancel = Mock()
        self.oc._post = AsyncMock()
        for permission, label in (("bash", "（bash）"), ("bash private.txt", ""), (None, "")):
            request = {
                "sessionID": "ses_1",
                "id": "per_1",
                "permission": permission,
                "patterns": ["cat private.txt"],
                "metadata": {"command": "cat private.txt"},
            }
            self.oc._get = AsyncMock(
                side_effect=lambda path, cwd: [request] if path == "/permission" else []
            )
            with self.assertRaises(RuntimeError) as error:
                await trial.receive("target")
            self.assertEqual(str(error.exception), f"target 等待平台权限{label}，禁止代批")
        self.oc._post.assert_not_awaited()

    async def test_retry_read_but_never_mutation(self):
        transient = TransientReadError("503")
        self.oc._request = Mock(side_effect=[transient, transient, {"ok": True}])
        with (
            patch("asyncio.sleep", new_callable=AsyncMock) as sleep,
            self.assertLogs(level="WARNING"),
        ):
            self.assertEqual(await self.oc._get("/path", self.cwd), {"ok": True})
            self.assertEqual([c.args[0] for c in sleep.await_args_list], [0.25, 0.5])
        self.oc._request = Mock(side_effect=transient)
        with self.assertRaises(TransientReadError):
            await self.oc._post("/session", self.cwd, {})
        self.oc._request.assert_called_once()
        self.oc._request = Mock(side_effect=RuntimeError("401"))
        with self.assertRaises(RuntimeError):
            await self.oc._get("/path", self.cwd)
        self.oc._request.assert_called_once()

    async def test_read_retries_bounded(self):
        self.oc._request = Mock(side_effect=TransientReadError("502"))
        with (
            patch("asyncio.sleep"),
            self.assertLogs(level="WARNING"),
            self.assertRaises(TransientReadError),
        ):
            await self.oc._get("/path", self.cwd)
        self.assertEqual(self.oc._request.call_count, 3)

    async def test_async_receipt_and_foreign_turn(self):
        mid = _message_id("ses_1", "op")
        item = {"info": {"id": mid, "role": "user"}}
        later = {"info": {"id": "other", "role": "user"}}
        self.oc._messages = AsyncMock(side_effect=[[], [item], [item, later]])
        with patch("asyncio.sleep"):
            self.assertTrue(await self.oc.restore_submission("ses_1", self.cwd, "op"))
            self.assertEqual(self.oc._parents["ses_1"], mid)
            self.assertFalse(await self.oc.restore_submission("ses_1", self.cwd, "op"))

    async def test_creation_requires_one_matching_workspace(self):
        entry = {"title": "TianLuo target op", "id": "ses_1", "directory": str(self.cwd)}
        other = {**entry, "directory": str(self.cwd.parent)}
        self.oc._get = AsyncMock(side_effect=[[entry, other], [entry, entry], [other]])
        self.assertEqual(await self.oc.find_session("target", self.cwd, "op"), "ses_1")
        self.assertIsNone(await self.oc.find_session("target", self.cwd, "op"))
        self.assertIsNone(await self.oc.find_session("target", self.cwd, "op"))


class ReceiptTests(unittest.IsolatedAsyncioTestCase):
    async def test_pending_message_is_not_replayed(self):
        trial = object.__new__(Trial)
        trial.result = {"phase": "EXECUTING"}
        trial.state = {
            "sent": {},
            "stopped": [],
            "deadline": 123,
            "sessions": {"target": "sid"},
            "operation": {"kind": "submit", "role": "target", "id": "op", "turn": 0},
        }
        trial.path = Path.cwd()
        trial.adapter = SimpleNamespace(
            restore_submission=AsyncMock(return_value=False), submit=AsyncMock()
        )
        trial.checkpoint = Mock()
        with self.assertRaises(RecoveryRequired):
            await reconcile(trial)
        self.assertIn("operation", trial.state)
        trial.adapter.restore_submission.return_value = True
        await reconcile(trial)
        await trial.send("target", "original")
        trial.adapter.submit.assert_not_called()
        self.assertNotIn("operation", trial.state)
        self.assertEqual(trial.state["submissions"]["target"], "op")
