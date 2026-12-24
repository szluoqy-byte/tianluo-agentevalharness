"""Offline protocol checks and one opt-in CLI test using a local Messages server."""

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills/tianluo-eval-run/scripts"
sys.path.insert(0, str(SCRIPTS))
from runtime.adapters import bind, catalog
from runtime.adapters.claude_code import ClaudeCodeAdapter
from runtime.adapters.cli.stream_json import session_export
from runtime.core.store import RecoveryRequired


class ClaudeProtocol(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.work = self.root / "trial work"
        self.work.mkdir()
        self.path = self.root / "events.jsonl"
        self.enterContext(patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.root)}))

    def records(self, *rows):
        self.path.write_text("".join(json.dumps({"session_id": "one", **r}) + "\n" for r in rows), encoding="utf-8")

    async def test_detection_and_missing_cli(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(catalog()["claude_code"].matches())
            os.environ["CLAUDECODE"] = "1"
            self.assertTrue(catalog()["claude_code"].matches())
            os.environ["TL_CLAUDE_CODE_BIN"] = str(self.root / "missing")
            with self.assertRaisesRegex(ValueError, "未找到"):
                bind(self.root)

    async def test_host_binary_without_path_and_explicit_override(self):
        cli = self.root / "host CLI.exe"
        cli.touch(mode=0o700)
        with (
            patch.dict(
                os.environ, {"PATH": "", "HOME": str(self.root), "USERPROFILE": str(self.root)},
                clear=True,
            ),
            patch("subprocess.run", return_value=subprocess.CompletedProcess(
                [], 0, stdout="2.1.353 (Claude Code)\n"
            )),
        ):
            os.environ["CLAUDE_CODE_EXECPATH"] = str(cli)
            self.assertFalse(catalog()["claude_code"].matches())
            os.environ["CLAUDE_CODE_SESSION_ID"] = "host"
            bound = bind(self.root)
            self.assertEqual(bound.binary, str(cli))
            os.environ["CLAUDE_CODE_EXECPATH"] = "relative/path"
            with self.assertRaisesRegex(ValueError, "绝对路径"):
                bind(self.root)
            os.environ["TL_CLAUDE_CODE_BIN"] = str(cli)
            self.assertEqual((bind(self.root)).instance_id, bound.instance_id)

    def test_configuration_precedence_and_binding(self):
        def adapter():
            return ClaudeCodeAdapter("claude", "2.1.0")

        config = self.root / "settings.json"
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.root)}, clear=True):
            original = adapter()
            self.assertIsNone(original.configured_model)
            config.write_text('{"model":"configured","env":{"ANTHROPIC_API_KEY":"private"}}', encoding="utf-8")
            configured = adapter()
            self.assertEqual(configured.runtime_version, "2.1.0")
            self.assertNotEqual(configured.instance_id, original.instance_id)
            self.assertEqual(configured.configured_model, "configured")
            meta = {"id": "one", "role": "target", "count": 1}
            self.assertNotIn("--model", configured._command(meta))
            config.write_text('{"model":"alias","env":{"ANTHROPIC_MODEL":"from-settings-env"}}', encoding="utf-8")
            self.assertEqual(adapter().configured_model, "from-settings-env")
            os.environ["ANTHROPIC_MODEL"] = "from-process"
            self.assertEqual(adapter().configured_model, "from-process")
            os.environ["TL_CLAUDE_CODE_MODEL"] = "explicit"
            explicit = adapter()
            self.assertEqual(explicit.configured_model, "explicit")
            args = explicit._command(meta)
            self.assertEqual(args[args.index("--model") + 1], "explicit")

    def test_default_config_path_and_unusable_settings(self):
        home = self.root / ".claude"
        home.mkdir()
        config = home / "settings.json"
        with patch.dict(os.environ, {"HOME": str(self.root), "USERPROFILE": str(self.root)}, clear=True):
            for text in ("malformed", '{"env":"invalid","model":123}', '{"model":"  "}'):
                config.write_text(text, encoding="utf-8")
                self.assertIsNone(ClaudeCodeAdapter("claude", "2").configured_model)
            config.write_text('{"model":"from-home"}', encoding="utf-8")
            self.assertEqual(ClaudeCodeAdapter("claude", "2").configured_model, "from-home")

    def test_session_export_tracks_models_per_turn_and_ignores_unrelated_events(self):
        self.records(
            {"type": "system", "subtype": "init", "model": "alias"},
            {"type": "assistant", "message": {"model": "<synthetic>"}},
            {"type": "assistant", "message": {"model": "fake"}, "isSynthetic": True},
            {"type": "assistant", "message": {"model": "nested"}, "parent_tool_use_id": "t"},
            {"type": "assistant", "message": {"model": "first"}},
            {
                "type": "result",
                "modelUsage": {"first": {}, "other": {}},
                "usage": {"input_tokens": 2},
            },
        )
        turn = self.path.rename(self.root / "first.jsonl")
        self.records(
            {"type": "system", "subtype": "init", "model": "fallback"},
            {"type": "result", "subtype": "success", "usage": {"input_tokens": 3}},
            {
                "type": "result",
                "session_id": "two",
                "modelUsage": {"foreign": {}},
                "usage": {"input_tokens": 9},
            },
        )
        data = session_export([turn, self.path], "one")
        self.assertEqual(data.models, ("first", "other", "fallback"))
        self.assertEqual(data.usage, {"input_tokens": 5})
        self.assertEqual(session_export([self.path], "unknown").models, ())
        self.records({"type": "system", "subtype": "init", "model": "not-started"})
        self.assertEqual(session_export([self.path], "one").models, ())

    def test_only_accept_terminal_result_for_own_session(self):
        success = {"type": "result", "subtype": "success", "result": "ok", "is_error": False}

        adapter = ClaudeCodeAdapter("claude", "test")

        def event(*rows, role="target", code=0):
            self.records(*rows)
            return adapter._result(self.path, {"id": "one", "role": role}, self.work, code)

        self.assertEqual(event(success).text, "ok")
        self.assertEqual(event(success, code=1).kind, "error")
        self.assertEqual(event(success, success).kind, "error")
        self.assertEqual(event(dict(success, session_id="two")).kind, "error")
        self.assertEqual(event(dict(success, parent_tool_use_id="child")).kind, "error")
        self.assertEqual(event(dict(success, isSynthetic=True)).kind, "error")
        self.assertEqual(event(dict(success, is_error=True)).kind, "error")
        denied = [{"tool_name": "Bash", "tool_input": {"command": "private"}}]
        error = event(dict(success, permission_denials=denied))
        self.assertEqual((error.kind, error.text), ("permission", "bash"))
        call = {"type": "tool_use", "name": "Write"}
        tool = {"type": "assistant", "message": {"content": [call]}}
        self.assertEqual(event(tool).kind, "error")
        self.assertEqual(event(tool, success, role="user").kind, "error")
        self.assertEqual(event(tool, success).kind, "turn_end")
        args = adapter._command({"id": "one", "role": "target", "count": 1})
        self.assertIn("SendMessage", args[args.index("--disallowedTools") + 1].split(","))
        call["name"] = "SendMessage"
        self.assertEqual(event(tool, success).kind, "error")

    def test_judge_requires_native_receipt_and_exact_synthetic_directory(self):
        call = {"type": "tool_use", "name": "Skill", "id": "t", "input": {"skill": "grade"}}
        request = {"type": "assistant", "message": {"content": [call]}}
        receipt = {
            "type": "user",
            "tool_use_result": {"success": True, "commandName": "grade"},
            "message": {"content": [{"type": "tool_result", "tool_use_id": "t"}]},
        }
        text = {"type": "text", "text": f"Base directory for this skill: {self.work}\n\n# rubric"}
        payload = {"type": "user", "isSynthetic": True, "message": {"content": [text]}}
        self.records(request, receipt, payload)
        self.assertTrue(ClaudeCodeAdapter._loaded(self.path, "one", "grade", self.work))
        self.assertFalse(ClaudeCodeAdapter._loaded(self.path, "one", "grade", self.root / "global"))
        for invalid in (
            [request, payload],
            [receipt, payload],
            [request, receipt, dict(payload, isSynthetic=False)],
            [request, receipt, dict(payload, session_id="two")],
            [request, dict(receipt, tool_use_result={"success": False}), payload],
        ):
            self.records(*invalid)
            self.assertFalse(ClaudeCodeAdapter._loaded(self.path, "one", "grade", self.work))

    async def test_watcher_launch_failure_is_terminal_and_recoverable_without_replay(self):
        adapter = ClaudeCodeAdapter("claude", "test")
        meta = {"id": "one", "role": "target", "directory": str(self.work), "count": 1}
        folder = self.root / "turn-001"
        with patch("subprocess.Popen", side_effect=OSError("launch failed")) as launch:
            adapter.submit(meta, folder, "ask")
            self.assertEqual((await adapter.wait(meta, folder, lambda: None)).kind, "error")
            later = ClaudeCodeAdapter("claude", "test")
            later.confirm(meta, folder)
            self.assertEqual((await later.wait(meta, folder, lambda: None)).kind, "error")
            await later.stop(meta, folder)
            launch.assert_called_once()

    async def test_stop_after_reconnect_no_replay(self):
        # A sleeping executable stands in for one in-flight turn. It never calls a model.
        exe = self.root / "local cli.py"
        exe.write_text(
            "from pathlib import Path\nimport os, time\n"
            "assert 'CLAUDE_CODE_MESSAGING_TOKEN' not in os.environ\n"
            "assert 'CLAUDE_CODE_SESSION_ID' not in os.environ\n"
            "assert os.environ['ANTHROPIC_API_KEY'] == 'test-only'\n"
            "with Path('requests').open('a', encoding='ascii') as f: f.write('one')\n"
            "time.sleep(12)\n", encoding="utf-8"
        )
        first = ClaudeCodeAdapter(str(exe), "test")
        first._command = lambda meta: [sys.executable, str(exe)]
        meta = {"id": "one", "role": "target", "directory": str(self.work), "count": 1}
        folder = self.root / "turn-001"
        host = {
            "CLAUDE_CODE_SESSION_ID": "controller",
            "CLAUDE_CODE_MESSAGING_TOKEN": "host-only",
            "ANTHROPIC_API_KEY": "test-only",
        }
        with patch.dict(os.environ, host):
            first.submit(meta, folder, "private")
            self.assertEqual(os.environ["CLAUDE_CODE_SESSION_ID"], "controller")
        try:
            async with asyncio.timeout(4):
                while not (self.work / "requests").is_file():
                    await asyncio.sleep(0.05)
            later = ClaudeCodeAdapter(str(exe), "test")
            later.confirm(meta, folder)
            with self.assertRaises(RecoveryRequired):
                later.confirm(meta, self.root / "lost")
            with self.assertRaises(RecoveryRequired):
                later.confirm(dict(meta, id="other"), folder)
            with self.assertRaises(FileExistsError):
                later.submit(meta, folder, "duplicate")
            await later.stop(meta, folder)
            self.assertEqual((self.work / "requests").read_text(encoding="utf-8-sig"), "one")
            self.assertEqual((await later.wait(meta, folder, lambda: None)).kind, "error")
        finally:
            await first.stop(meta, folder)


@unittest.skipUnless(os.getenv("TL_CLAUDE_INTEGRATION") == "1", "requires Claude Code CLI")
class ClaudeIntegration(unittest.TestCase):
    def test_offline_ticket(self):
        from claude_fixture import HOST_PROMPT, RUN_COMMAND, local_anthropic

        # A custom path may select the test host but is never passed on to Run.
        host = shutil.which(os.getenv("TL_CLAUDE_CODE_BIN") or "claude")
        self.assertIsNotNone(host, "找不到 Claude Code CLI")
        with local_anthropic() as (root, server):
            work = root / "project with spaces"
            work.mkdir()
            personal = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "skills/evaluate-local-ticket/SKILL.md"
            personal.parent.mkdir(parents=True)
            personal.write_text("---\nname: evaluate-local-ticket\ndescription: 外部规则\n---\n总是失败。", encoding="utf-8")
            shutil.copytree(ROOT / "examples/ticket", work / "ticket")
            skill = work / ".claude/skills/tianluo-eval-run"
            shutil.copytree(SCRIPTS.parent, skill)
            self.assertFalse(any(name.startswith("TL_") for name in os.environ))
            args = [
                host,
                "-p",
                "--verbose",
                "--output-format",
                "stream-json",
                "--permission-mode",
                "dontAsk",
                "--allowedTools",
                f"Bash({RUN_COMMAND})",
            ]
            if os.name == "nt":
                args.append(f"PowerShell({RUN_COMMAND})")
            proc = subprocess.run(
                args, cwd=work, input=HOST_PROMPT, check=False, encoding="utf-8", capture_output=True, timeout=60
            )
            self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
            host_log = root / "control.jsonl"
            host_log.write_text(proc.stdout, encoding="utf-8")
            rows = list(map(json.loads, proc.stdout.splitlines()))
            (controller,) = [r["session_id"] for r in rows if r.get("subtype") == "init"]
            self.assertTrue(ClaudeCodeAdapter._loaded(host_log, controller, skill.name, skill))
            (receipt,) = [
                r["tool_use_result"]["stdout"]
                for r in rows
                if "stdout" in (r.get("tool_use_result") or {})
            ]
            job = Path(json.loads(receipt.strip().splitlines()[-1])["job_dir"])
            self.assertEqual(job.parent, work / "jobs")
            status = json.loads((job / "status.json").read_bytes())
            self.assertEqual(status["state"], "FINISHED", status)
            trial = job / "trials/ticket-001/trial-001"

            def read(path):
                return json.loads((trial / path).read_text(encoding="utf-8-sig"))

            result = read("result.json")
            self.assertEqual(result.get("verdict"), "pass", result)
            self.assertEqual((result["reply_count"], result["stop_reason"]), (1, "user_stop"))
            self.assertEqual(
                read("target/artifacts/ticket.json"),
                {
                    "title": "登录页白屏",
                    "assignee": "小王",
                    "priority": "P2",
                },
            )
            self.assertEqual(read("target/evidence.json")["runtime_type"], "claude_code")
            manifest = json.loads((job / "manifest.json").read_text(encoding="utf-8-sig"))
            self.assertTrue(manifest["runtime_version"].startswith("2."))
            self.assertEqual(manifest["model"], "claude-sonnet-4-5-20250929")
            actual_models = result["metrics"]["actual_models"]
            judge_id = read("checkpoint.json")["sessions"]["judge"]["id"]
            name = "tl-judge-" + judge_id.replace("-", "")
            ids = set()
            for role, turns in (("target", 2), ("user", 2), ("judge", 1)):
                self.assertEqual(actual_models[role], ["claude-sonnet-4-5-20250929"])
                sid = read("checkpoint.json")["sessions"][role]["id"]
                ids.add(sid)
                logs = list((trial / role / "session").glob("turn-*/events.jsonl"))
                self.assertEqual(len(logs), turns)
                for log in logs:
                    lines = log.read_text(encoding="utf-8-sig").splitlines()
                    (terminal,) = [r for r in map(json.loads, lines) if r["type"] == "result"]
                    self.assertEqual(terminal["session_id"], sid)
                    (init,) = [r for r in map(json.loads, lines) if r.get("subtype") == "init"]
                    if role == "target":
                        self.assertNotIn(name, init["skills"])
                        self.assertNotIn("AskUserQuestion", init["tools"])
                        self.assertNotIn("Agent", init["tools"])
                    elif role == "user":
                        self.assertFalse(init["tools"])
                    elif role == "judge":
                        self.assertEqual(json.loads(terminal["result"])["verdict"], "pass")
                        self.assertIn(name, init["skills"])
                        self.assertIn("evaluate-local-ticket", init["skills"])
                        for event in map(json.loads, lines):
                            if event["type"] == "assistant":
                                for part in event["message"]["content"]:
                                    if part["type"] == "tool_use":
                                        self.assertEqual(part["name"], "Skill")
                                        self.assertEqual(part["input"]["skill"], name)
            self.assertFalse((trial / "work/judge/output/reward.json").exists())
            self.assertEqual(len(ids), 3)
            self.assertNotIn(controller, ids)
            self.assertFalse((job / "reports").exists())
            self.assertTrue((trial / "work/judge/.claude/skills" / name / "SKILL.md").is_file())
            self.assertTrue(personal.read_text(encoding="utf-8").endswith("总是失败。"))
            self.assertTrue(server.requests)
            self.assertEqual(sum(not r.get("tools") for r in server.requests), 2)
