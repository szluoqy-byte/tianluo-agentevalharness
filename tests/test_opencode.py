"""Network-free protocol tests, plus opt-in local OpenCode integration tests."""

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills/tianluo-eval-run/scripts"
sys.path.insert(0, str(SCRIPTS))
from runtime.adapters.base import Event
from runtime.adapters.opencode.adapter import OpenCodeAdapter, _loaded, _turn
from runtime.core.dialogue import decide


class OpenCodeProtocol(unittest.IsolatedAsyncioTestCase):
    def test_native_answers_keep_question_boundaries_and_respect_custom_input(self):
        free = {"question": "负责人和优先级？", "options": [{"label": "待定"}]}
        choices = [{"label": "A"}, {"label": "B"}]
        multi = {"question": "相关模块？", "multiple": True, "custom": False, "options": choices}
        event = Event("question", "que_1", questions=[free, multi])
        answers = [["小王，P2"], ["A", "B"]]
        raw = json.dumps({"action": "reply", "answers": answers})
        self.assertEqual(decide(event, raw, ""), answers)
        for invalid in ([["小王"], ["P2"], ["A", "B"]], [["小王", "P2"], ["A"]], [["小王"], ["C"]]):
            with self.assertRaises(ValueError):
                decide(event, json.dumps({"action": "reply", "answers": invalid}), "")

    def test_only_final_message_for_current_turn(self):
        info = {
            "role": "assistant",
            "id": "m",
            "parentID": "old",
            "finish": "stop",
            "time": {"completed": 100},
        }
        messages = [
            {
                "info": info,
                "parts": [
                    {"type": "reasoning", "text": "private"},
                    {"type": "text", "text": "answer"},
                ],
            }
        ]
        self.assertIsNone(_turn([], "new"))
        self.assertIsNone(_turn(messages, "new"))
        info["parentID"] = "new"
        self.assertEqual(_turn(messages, "new"), Event("turn_end", "m", "answer"))
        info["finish"] = "tool-calls"
        self.assertIsNone(_turn(messages, "new"))

    def test_verify_specific_skill_directory(self):
        state = {
            "status": "completed",
            "input": {"name": "evaluate"},
            "metadata": {"dir": "/global/evaluate"},
        }
        messages = [{"parts": [{"type": "tool", "tool": "skill", "state": state}]}]
        self.assertFalse(_loaded(messages, "evaluate", Path("/trial/evaluate")))
        self.assertTrue(_loaded(messages, "evaluate", Path("/global/evaluate")))
        state["status"] = "error"
        self.assertFalse(_loaded(messages, "evaluate", Path("/global/evaluate")))

    async def test_export_observes_only_session_assistant_models(self):
        adapter = OpenCodeAdapter("http://127.0.0.1:4096")
        sid = "ses_1"
        adapter._directories[sid] = Path.cwd()
        messages = [
            {"info": {"sessionID": sid, "role": role, "providerID": "local", "modelID": model}}
            for role, model in (
                ("user", "requested"),
                ("assistant", "first"),
                ("assistant", "first"),
                ("assistant", "second"),
                ("assistant", None),
            )
        ]
        messages.append(
            {"info": {"sessionID": sid, "role": "assistant", "modelID": "failed", "error": "x"}}
        )
        adapter._get = AsyncMock(side_effect=[{"tokens": {"input": 5}}, messages])
        with tempfile.TemporaryDirectory() as dest:
            result = await adapter.export(sid, Path.cwd(), Path(dest))
        self.assertEqual(result.usage, {"input": 5})
        self.assertEqual(result.models, ("local/first", "local/second"))

    async def test_binding_and_session_boundaries(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(OpenCodeAdapter.detect(Path.cwd()))
            for url in ["", "http://remote:4096", "http://u:p@127.0.0.1:4096"]:
                with self.assertRaises(ValueError):
                    OpenCodeAdapter(url)
        adapter = OpenCodeAdapter("http://127.0.0.1:4096")
        adapter._get = AsyncMock(return_value={"directory": "/other", "id": "ses_1"})
        adapter._post = AsyncMock()
        with self.assertRaises(RuntimeError):
            await adapter.submit("ses_1", Path("/trial"), "hello", "op")
        with self.assertRaises(ValueError):
            await adapter.respond("ses_1", Path("/other"), Event("permission", "per_1"), [], "op")
        adapter._post.assert_not_called()


@unittest.skipUnless(
    os.getenv("TL_OPENCODE_INTEGRATION") == "1" and shutil.which("opencode"),
    "requires OpenCode CLI with local scripted responses",
)
class NativeOpenCode(unittest.TestCase):
    def test_embedded_host(self):
        self.run_from_skill(embedded=True)

    def test_listening_host(self):
        self.run_from_skill(embedded=False)

    def run_from_skill(self, embedded):
        from opencode_fixture import HOST_PROMPT, local_opencode

        with local_opencode(native=True, embedded=embedded) as (root, requests):
            work = root / "host project"
            work.mkdir()
            subprocess.run(
                [sys.executable, str(ROOT / "examples/install_opencode.py"), "--project", str(work)],
                check=True, capture_output=True, timeout=10,
            )
            shutil.copytree(ROOT / "examples/ticket", work / "ticket")
            args = [shutil.which("opencode"), "run", "--pure", "--format", "json"]
            env = {k: v for k, v in os.environ.items() if not k.startswith("TL_")}
            if not embedded:
                args.extend(["--attach", os.environ["TL_OPENCODE_URL"], "--dir", str(work)])
            proc = subprocess.run(
                [*args, HOST_PROMPT], cwd=work, env=env, encoding="utf-8", capture_output=True, timeout=40
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            events = [json.loads(row) for row in proc.stdout.splitlines() if row.startswith("{")]
            calls = [event["part"] for event in events if event["type"] == "tool_use"]
            self.assertEqual([call["tool"] for call in calls], ["skill", "bash"], proc.stdout[:900])
            skill = work / ".opencode/skills/tianluo-eval-run"
            self.assertTrue(_loaded([{"parts": calls}], skill.name, skill))
            output = calls[1]["state"].get("output", "")
            self.assertIn("job_dir", output, output[:600])
            job = Path(json.loads(output)["job_dir"])
            self.assertEqual(job.parent, work / "jobs")
            manifest = json.loads((job / "manifest.json").read_text(encoding="utf-8-sig"))
            self.assertEqual(manifest["runtime_type"], "opencode")
            self.assertEqual(manifest["model_config"].get("transport") == "managed", embedded)
            deadline = time.monotonic() + 45
            while True:
                status = json.loads((job / "status.json").read_text(encoding="utf-8-sig"))
                if status["report_state"] != "pending":
                    break
                if status["state"] == "RECOVERY_REQUIRED" or time.monotonic() > deadline:
                    self.fail(str(status))
                time.sleep(0.1)
            self.assertEqual(status["report_state"], "generated")
            summary = json.loads((job / "reports/summary.json").read_text(encoding="utf-8-sig"))
            self.assertEqual(summary["passed"], 1, summary["trials"][0].get("error"))
            self.assertEqual(set(summary["actual_models"]), {"target", "user", "judge"})
            self.assertTrue(requests)


@unittest.skipUnless(
    os.getenv("TL_OPENCODE_INTEGRATION") == "1" and shutil.which("opencode"),
    "set TL_OPENCODE_INTEGRATION=1 with OpenCode v1 installed",
)
class LocalOpenCode(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        from opencode_fixture import local_opencode

        cls.root, cls.requests = cls.enterClassContext(local_opencode())

    async def asyncSetUp(self):
        self.adapter = await OpenCodeAdapter.connect(self.root)
        self.work = self.root / ("临时工作空间 " + self._testMethodName)
        self.work.mkdir()

    async def send(self, text, sid=None, role="target"):
        a, path = self.adapter, self.work
        sid = sid or await a.create_session(role, path, text)
        await a.submit(sid, path, text, text)
        async with asyncio.timeout(15):
            while not (event := await a.poll(sid, path)):
                await asyncio.sleep(0.05)
        return sid, event

    async def test_followup_and_export(self):
        sid, event = await self.send("first")
        self.assertEqual(event.text, "answer: first")
        _, event = await self.send("second", sid)
        self.assertEqual(event.text, "answer: second")
        self.assertTrue(await self.adapter.stop(sid, self.work))
        await self.adapter.export(sid, self.work, self.work / "archive")
        record = json.loads((self.work / "archive/session.json").read_text(encoding="utf-8-sig"))
        self.assertEqual(len(record["messages"]), 4)
        self.assertEqual(record["session"]["id"], sid)

    async def test_concurrent_questions_and_abort(self):
        (sid, q), (other, q2) = await asyncio.gather(
            self.send("please ask"), self.send("please ask")
        )
        self.assertEqual(q.kind, "question")
        self.assertNotEqual(q.id, q2.id)
        answers = [["小王"], ["P2"]]
        with self.assertRaises(ValueError):
            await self.adapter.respond(other, self.work, q, answers, "wrong")
        self.assertTrue(await self.adapter.stop(other, self.work))
        await self.adapter.respond(sid, self.work, q, answers, "reply")
        with self.assertRaises(ValueError):
            await self.adapter.respond(sid, self.work, q, answers, "duplicate")
        async with asyncio.timeout(10):
            while not (event := await self.adapter.poll(sid, self.work)):
                await asyncio.sleep(0.05)
        self.assertEqual(event.text, "Done")

    async def test_permission_and_simulator_tools(self):
        sid, event = await self.send("ask permission")
        self.assertEqual(event.kind, "permission")
        with self.assertRaises(ValueError):
            await self.adapter.respond(sid, self.work, event, [["yes"]], "invalid")
        self.assertTrue(await self.adapter.stop(sid, self.work))
        sid, event = await self.send("user-only", role="user")
        self.assertEqual(event.text, "answer: user-only")
        self.assertFalse(self.requests[-1].get("tools"))

    def run_job(self, tasks):
        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "run.py"),
                "start",
                "--foreground",
                "--workspace",
                str(self.work),
                "--tasks",
                str(tasks),
            ],
            cwd=self.work,
            timeout=60,
            capture_output=True,
            check=False,
            encoding="utf-8",
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        return Path(json.loads(result.stdout)["job_dir"])

    def test_cli_ticket(self):
        job = self.run_job(ROOT / "examples/ticket")
        (trial,) = (job / "trials/ticket-001").iterdir()
        score = json.loads((trial / "result.json").read_text(encoding="utf-8-sig"))
        self.assertEqual(score.get("verdict"), "pass", score)
        manifest = json.loads((job / "manifest.json").read_text(encoding="utf-8-sig"))
        self.assertEqual(manifest["runtime_version"], self.adapter.runtime_version)
        self.assertEqual(manifest["model_config"]["model"], "test/test-model")
        summary = json.loads((job / "reports/summary.json").read_text(encoding="utf-8-sig"))
        self.assertEqual(
            summary["actual_models"],
            {role: ["test/test-model"] for role in ("target", "user", "judge")},
        )
        ticket = json.loads((trial / "target/artifacts/ticket.json").read_text(encoding="utf-8-sig"))
        self.assertEqual(ticket["assignee"], "小王")
        self.assertEqual(ticket["priority"], "P2")
        conversation = json.loads((trial / "target/conversation.json").read_text(encoding="utf-8-sig"))
        self.assertEqual(conversation["reply_count"], 1)
        self.assertEqual(conversation["messages"][2]["answers"], [["小王"], ["P2"]])
        skill = trial / "judge/.opencode/skills/evaluate-local-ticket"
        self.assertTrue((skill / "SKILL.md").is_file())

    def test_cli_parallel_and_script_integrity(self):
        """Alternate two local eval Skills and exercise both forms of user reply."""
        tasks = self.work / "tasks"
        count = 10 if os.environ.get("TL_LARGE_TESTS") == "1" else 4
        for i in range(count):
            case = "single/tasks/total-001" if i % 2 == 0 else "ticket/tasks/ticket-001"
            task = tasks / f"case-{i}"
            shutil.copytree(ROOT / "examples" / case, task)
            instruction = task / "instruction.md"
            prefix = "错误答案" if i == 0 else "普通追问" if i % 4 == 1 else ""
            instruction.write_text(prefix + instruction.read_text(encoding="utf-8-sig"), encoding="utf-8")
        job = self.run_job(tasks)
        ids = set()
        for i in range(count):
            (trial,) = (job / f"trials/case-{i}").iterdir()
            score = json.loads((trial / "result.json").read_text(encoding="utf-8-sig"))
            self.assertEqual(score.get("verdict"), "fail" if i == 0 else "pass", score)
            target = json.loads((trial / "target/session/session.json").read_text(encoding="utf-8-sig"))
            judge = json.loads((trial / "judge/session/session.json").read_text(encoding="utf-8-sig"))
            ids.update((target["session"]["id"], judge["session"]["id"]))
            if i % 2:
                user = json.loads((trial / "user/session/session.json").read_text(encoding="utf-8-sig"))
                ids.add(user["session"]["id"])
                turns = json.loads((trial / "target/conversation.json").read_text(encoding="utf-8-sig"))["messages"]
                self.assertEqual(turns[2]["kind"], "text" if i % 4 == 1 else "answer")
                self.assertEqual(turns[3]["text"], "登记完成。")
                self.assertEqual(
                    len([m for m in target["messages"] if m["info"]["role"] == "user"]),
                    2 if i % 4 == 1 else 1,
                )
                continue

            calls = [p for m in judge["messages"] for p in m["parts"] if p["type"] == "tool"]
            self.assertEqual([p["tool"] for p in calls], ["skill", "bash"])
            self.assertEqual(calls[1]["state"]["status"], "completed")
            self.assertEqual(calls[1]["state"]["metadata"]["exit"], 0)
            # Run the original fixture independently and compare both output files byte-for-byte.
            expected = self.work / f"expected-{i}"
            expected.mkdir()
            ctx = expected / "eval-context.json"
            ctx.write_text(
                json.dumps(
                    {
                        "mode": "full",
                        "response_path": str(trial / "target/response.json"),
                        "output_dir": str(expected),
                    }
                ), encoding="utf-8"
            )
            script = ROOT / "examples/single/tasks/total-001/tests/eval-skill/scripts/check.py"
            subprocess.run([sys.executable, script, ctx], check=True, timeout=10)
            for name in ("reward.json", "reward-details.json"):
                self.assertEqual(
                    (trial / "verifier" / name).read_bytes(), (expected / name).read_bytes()
                )
        self.assertEqual(len(ids), count * 2 + count // 2)
