"""Network-free protocol tests, plus opt-in local OpenCode integration tests."""

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills/tianluo-eval-run/scripts"
sys.path.insert(0, str(SCRIPTS))
from runtime.adapters import Event
from runtime.adapters.opencode import OpenCodeAdapter, _models
from runtime.core.dialogue import decide


class OpenCodeProtocol(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.path = self.work / "turn" / "events.jsonl"
        self.path.parent.mkdir()
        self.meta = {"role": "target", "native_id": "ses_a"}

    def event(self, *rows, code=0):
        with self.path.open("w", encoding="utf-8") as out:
            for row in rows:
                print(json.dumps({"sessionID": "ses_a", **row}), file=out)
        return OpenCodeAdapter._result(self.path, self.meta, self.work, code)

    def test_public_text_is_verbatim_and_only_reserved_actions_are_private(self):
        for text in ("小王", '  "c:\\测试 1" 和 {a}\n\n  优先级 P2。\n', "stop", "reply 小王",
                     "correct 2 小王", "@小王 请确认", "@stopwatch", "请在此处输入 @stop"):
            with self.subTest(text=text):
                self.assertEqual(decide(text), text)
        self.assertIsNone(decide(" \n@stop\n"))
        grants = ["1", "2"]
        self.assertEqual(decide("@correct 2 是 小王\n优先级 P2", grants), "是 小王\n优先级 P2")
        self.assertEqual(grants, ["1"])
        for invalid in ("", " \n ", "@stop 小王", "@stop\n小王", "@correct", "@correct 1  ",
                        "@correct 2 小王", "@correct 3 小王", "@correct 不主动纠正\n小王"):
            with self.subTest(raw=invalid), self.assertRaises(ValueError):
                decide(invalid, grants)
        self.assertEqual(grants, ["1"])

    def test_only_accept_final_step_for_this_session(self):
        start = {"type": "step_start"}
        answer = {"type": "text", "part": {"text": "final"}}
        progress = {"type": "text", "part": {"text": "progress"}}
        tool = {"type": "step_finish", "part": {"reason": "tool-calls"}}
        stop = {"type": "step_finish", "part": {"reason": "stop"}}
        received = self.event(start, progress, tool, start, answer, stop)
        self.assertEqual(received, Event("turn_end", "final"))
        for rows in ([], [start, answer], [start, progress, tool], [{"type": "error"}, stop],
                     [dict(answer, sessionID="ses_other"), stop],
                     [start, {"type": "text", "part": {"sessionID": "ses_other"}}, stop]):
            self.assertEqual(self.event(*rows).kind, "error")
        self.assertEqual(self.event(answer, stop, code=1).kind, "error")

    def test_skill_receipt_checked_against_local_directory_and_session(self):
        state = {"status": "completed", "input": {"name": "grade"}, "metadata": {"dir": str(self.work)}}
        row = {"type": "tool_use", "part": {"tool": "skill", "state": state}}
        self.event(row)
        self.assertTrue(OpenCodeAdapter._loaded(self.path, "ses_a", "grade", self.work))
        self.assertFalse(OpenCodeAdapter._loaded(self.path, "ses_a", "grade", self.work / "other"))
        self.assertFalse(OpenCodeAdapter._loaded(self.path, "ses_b", "grade", self.work))
        state["status"] = "error"
        self.event(row)
        self.assertFalse(OpenCodeAdapter._loaded(self.path, "ses_a", "grade", self.work))

    def test_cli_denial_wins_over_zero_exit_code_and_final_text(self):
        state = {"status": "error", "error": "The user rejected permission to use this tool."}
        call = {"type": "tool_use", "part": {"tool": "bash", "state": state}}
        stop = {"type": "step_finish", "part": {"reason": "stop"}}
        self.assertEqual(self.event(call, stop), Event("permission", "bash"))
        self.meta["role"] = "user"
        state["status"] = "completed"
        self.assertEqual(self.event(call, stop).kind, "error")

    def test_export_observes_only_successful_assistant_models(self):
        messages = [{"info": {"role": role, "providerID": "test", "modelID": model}} for role, model in (
            ("user", "requested"), ("assistant", "actual"), ("assistant", None),
        )]
        messages.append({"info": {"role": "assistant", "modelID": "failed", "error": "x"}})
        self.assertEqual(list(_models(messages)), ["test/actual"])


@unittest.skipUnless(
    os.getenv("TL_OPENCODE_INTEGRATION") == "1" and shutil.which("opencode"),
    "requires OpenCode CLI with local scripted responses",
)
class NativeOpenCode(unittest.TestCase):
    def test_cli_host(self):
        from opencode_fixture import HOST_PROMPT, local_opencode

        with local_opencode() as (root, requests):
            work = root / "host project"
            work.mkdir()
            skill = work / ".opencode/skills/tianluo-eval-run"
            shutil.copytree(SCRIPTS.parent, skill)
            shutil.copytree(ROOT / "examples/ticket", work / "ticket")
            args = [shutil.which("opencode"), "run", "--pure", "--format", "json"]
            env = {k: v for k, v in os.environ.items() if not k.startswith("TL_")}
            proc = subprocess.run(
                args, input=HOST_PROMPT, cwd=work, env=env, check=False,
                encoding="utf-8", capture_output=True, timeout=40
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            events = [json.loads(row) for row in proc.stdout.splitlines() if row.startswith("{")]
            calls = [event["part"] for event in events if event["type"] == "tool_use"]
            self.assertEqual([call["tool"] for call in calls], ["skill", "bash"], proc.stdout[:900])
            self.assertEqual(Path(calls[0]["state"]["metadata"]["dir"]).resolve(), skill.resolve())
            output = calls[1]["state"].get("output", "")
            self.assertIn("job_dir", output, output[:600])
            job = Path(json.loads(output.strip().splitlines()[-1])["job_dir"])
            self.assertEqual(job.parent, work / "jobs")
            manifest = json.loads((job / "manifest.json").read_text(encoding="utf-8-sig"))
            self.assertEqual(manifest["runtime_type"], "opencode")
            status = json.loads((job / "status.json").read_bytes())
            self.assertEqual(status["state"], "FINISHED", status)
            self.assertFalse((job / "reports").exists())
            self.assertFalse((work / "ticket.json").exists())
            self.assertTrue((job / "trials/ticket-001/trial-001/target/artifacts/ticket.json").is_file())
            result = json.loads((job / "trials/ticket-001/trial-001/result.json").read_bytes())
            self.assertEqual(result["verdict"], "pass", result)
            self.assertEqual(set(result["metrics"]["actual_models"]), {"target", "user", "judge"})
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
        self.adapter = await asyncio.to_thread(OpenCodeAdapter.connect, self.root)
        self.work = self.root / ("临时工作空间 " + self._testMethodName)
        self.work.mkdir()

    async def send(self, text, meta=None, role="target"):
        meta = meta or {"role": role, "id": str(uuid.uuid4()), "directory": str(self.work), "count": 0}
        meta["count"] += 1
        self.folder = self.work / "archive" / f"turn-{meta['count']:03d}"
        self.adapter.submit(meta, self.folder, text)
        async with asyncio.timeout(15):
            return meta, await self.adapter.wait(meta, self.folder, lambda: None)

    async def test_followup_and_export(self):
        first = '第一轮 "原文" {"id": 1}'
        sid, event = await self.send(first)
        self.assertEqual(event.text, "answer: " + first)
        _, event = await self.send("second", sid)
        self.assertEqual(event.text, "answer: second")
        await self.adapter.stop(sid, self.folder)
        exported = await asyncio.to_thread(self.adapter.export, sid, self.folder.parent)
        record = json.loads((self.work / "archive/session.json").read_text(encoding="utf-8-sig"))
        self.assertEqual(len(record["messages"]), 4)
        self.assertEqual(record["session"]["id"], sid["native_id"])
        self.assertTrue(sid["native_id"].startswith("ses_"))
        self.assertEqual(exported.models, ("test/test-model",))

    async def test_permission_and_simulator_tools(self):
        sid, event = await self.send("ask permission")
        self.assertEqual(event.kind, "permission")
        await self.adapter.stop(sid, self.folder)
        self.work = self.work / "user"
        self.work.mkdir()
        config = json.loads(os.environ["OPENCODE_CONFIG_CONTENT"])
        config["agent"] = {"build": {"permission": {"bash": "allow", "skill": "allow"}}}
        with patch.dict(os.environ, OPENCODE_CONFIG_CONTENT=json.dumps(config)):
            sid, event = await self.send("user-only", role="user")
            self.assertEqual(event.text, "answer: user-only")
            self.assertFalse(self.requests[-1].get("tools"))
            _, event = await self.send("again", sid, role="user")
            self.assertEqual(event.text, "answer: again")
            self.assertFalse(self.requests[-1].get("tools"))
        await self.adapter.stop(sid, self.folder)

    def run_job(self, tasks):
        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "run.py"),
                "start",
                "--workspace",
                str(self.work),
                "--tasks",
                str(tasks),
            ],
            cwd=self.work,
            timeout=120,
            capture_output=True,
            check=False,
            encoding="utf-8",
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        return Path(json.loads(result.stdout)["job_dir"])

    def test_cli_ticket(self):
        other = self.work / ".opencode/skills/evaluate-local-ticket/SKILL.md"
        other.parent.mkdir(parents=True)
        other.write_text("---\nname: evaluate-local-ticket\ndescription: 外部规则\n---\n总是失败。", encoding="utf-8")
        job = self.run_job(ROOT / "examples/ticket")
        (trial,) = (job / "trials/ticket-001").iterdir()
        score = json.loads((trial / "result.json").read_text(encoding="utf-8-sig"))
        self.assertEqual(score.get("verdict"), "pass", score)
        manifest = json.loads((job / "manifest.json").read_text(encoding="utf-8-sig"))
        self.assertEqual(manifest["runtime_version"], self.adapter.runtime_version)
        self.assertEqual(manifest["model"], "test/test-model")
        summary = score["metrics"]
        self.assertEqual(
            summary["actual_models"],
            {role: ["test/test-model"] for role in ("target", "user", "judge")},
        )
        ticket = json.loads((trial / "target/artifacts/ticket.json").read_text(encoding="utf-8-sig"))
        self.assertEqual(ticket["assignee"], "小王")
        self.assertEqual(ticket["priority"], "P2")
        conversation = json.loads((trial / "target/conversation.json").read_text(encoding="utf-8-sig"))
        self.assertEqual(conversation["reply_count"], 1)
        self.assertEqual(conversation["messages"][2]["text"], "小王，P2。")
        response = json.loads((trial / "target/response.json").read_text(encoding="utf-8"))
        archive = json.loads((trial / "target/session/session.json").read_text(encoding="utf-8"))
        self.assertEqual(response["session_id"], archive["session"]["id"])
        sid = json.loads((trial / "checkpoint.json").read_bytes())["sessions"]["judge"]["id"]
        skill = trial / "work/judge/.opencode/skills" / ("tl-judge-" + uuid.UUID(sid).hex)
        self.assertTrue((skill / "SKILL.md").is_file())
        self.assertTrue(other.read_text(encoding="utf-8").endswith("总是失败。"))
        self.assertFalse((trial / "work/judge/output/reward.json").exists())
        judge = json.loads((trial / "judge/session/session.json").read_bytes())
        calls = [p["tool"] for m in judge["messages"] for p in m["parts"] if p["type"] == "tool"]
        self.assertEqual(calls, ["skill"])

    def test_cli_hybrid_partial_score_from_reply(self):
        tasks = self.work / "hybrid"
        shutil.copytree(ROOT / "examples/hybrid", tasks)
        instruction = tasks / "tasks/notice-001/instruction.md"
        instruction.write_text("时间写反。" + instruction.read_text(encoding="utf-8"), encoding="utf-8")
        job = self.run_job(tasks)
        trial = job / "trials/notice-001/trial-001"
        score = json.loads((trial / "result.json").read_bytes())
        self.assertEqual((score["verdict"], score["reward"]), ("fail", 0.75))
        self.assertEqual(score["judge_metrics"], {
            "format_correct": 1, "time_accuracy": 0, "guidance_completeness": 1, "char_count": 63,
        })
        self.assertEqual(json.loads((job / "status.json").read_bytes())["result_counts"], {"fail": 1})
        self.assertIn("写反", score["reason"])
        self.assertEqual([p.name for p in (trial / "work/judge/output").iterdir()], ["notice-checks.json"])

    def test_cli_parallel_and_script_integrity(self):
        """Mix Judge Script and Judge Skill tasks and check independent CLI sessions."""
        tasks = self.work / "tasks"
        count = 10 if os.environ.get("TL_LARGE_TESTS") == "1" else 4
        for i in range(count):
            case = "single/tasks/total-001" if i % 2 == 0 else "ticket/tasks/ticket-001"
            task = tasks / f"case-{i}"
            shutil.copytree(ROOT / "examples" / case, task)
            instruction = task / "instruction.md"
            prefix = "错误答案" if i == 0 else ""
            instruction.write_text(prefix + instruction.read_text(encoding="utf-8-sig"), encoding="utf-8")
        job = self.run_job(tasks)
        ids = set()
        for i in range(count):
            (trial,) = (job / f"trials/case-{i}").iterdir()
            score = json.loads((trial / "result.json").read_text(encoding="utf-8-sig"))
            self.assertEqual(score.get("verdict"), "fail" if i == 0 else "pass", score)
            target = json.loads((trial / "target/session/session.json").read_text(encoding="utf-8-sig"))
            ids.add(target["session"]["id"])
            if i % 2:
                self.assertEqual(score["grading_mode"], "judge")
                judge = json.loads((trial / "judge/session/session.json").read_bytes())
                user = json.loads((trial / "user/session/session.json").read_text(encoding="utf-8-sig"))
                ids.update((user["session"]["id"], judge["session"]["id"]))
                turns = json.loads((trial / "target/conversation.json").read_text(encoding="utf-8-sig"))["messages"]
                self.assertEqual(turns[2]["kind"], "text")
                self.assertEqual(turns[3]["text"], "登记完成。")
                self.assertEqual(
                    len([m for m in target["messages"] if m["info"]["role"] == "user"]),
                    2,
                )
                continue

            self.assertEqual(score["grading_mode"], "script")
            self.assertFalse((trial / "judge/session").exists())
            self.assertEqual(set(score["metrics"]["actual_models"]), {"target"})
            self.assertEqual(json.loads((trial / "judge.json").read_bytes())["exit_code"], 0)
            # Run the original fixture independently and compare the score byte-for-byte.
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
            script = ROOT / "examples/single/tasks/total-001/tests/judge.py"
            subprocess.run([sys.executable, script, ctx], check=True, timeout=10)
            self.assertEqual(
                (trial / "work/judge/output/reward.json").read_bytes(),
                (expected / "reward.json").read_bytes(),
            )
        self.assertEqual(len(ids), count + 2 * (count // 2))
