"""CodeAgentCLI stream-json and real closed-loop Run with a temporary CLI stand-in."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from cli_environment import isolated_environment

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills/tianluo-eval-run/scripts"))
from runtime.adapters import bind, catalog
from runtime.adapters.codeagent_cli import CodeAgentCLIAdapter
from runtime.core.job import execute
from runtime.core.store import read

CLI = r'''
import json, os, sys
from pathlib import Path
args = sys.argv
assert "--skip-safe-check" in args and args[args.index("--permission-mode")+1] == "dontAsk"
assert "CODEAGENT_SNAP_TRACE_ID" not in os.environ
target = Path.cwd().name == "target"
user = Path.cwd().name == "user"
first = "--session-id" in args
sid = args[args.index("--session-id" if first else "--sessions")+1]
prompt = sys.stdin.buffer.read().decode()
def emit(**row):
    print(json.dumps(dict(row, session_id=sid)))
skills = [p.parent.name for p in Path(".cac/skills").glob("*/SKILL.md")]
emit(type="system", subtype="init", skills=skills, cwd=str(Path.cwd()), tools=[] if user else ["Skill"])
if first:
    Path(".cac").mkdir(exist_ok=True)
    Path(".cac/session").write_text(sid)
else:
    assert Path(".cac/session").read_text() == sid
if target:
    assert not skills
    if not first:
        assert prompt.strip() == "小王"
    text = "谁负责？" if first else "小王"
elif user:
    assert prompt.startswith("TL_USER") and args[args.index("--tools")+1] == ""
    text = "reply 小王" if first else "stop"
else:
    name = "tl-judge-" + sid.replace("-", "")
    assert skills == [name] and name in prompt and "grade-owner" not in prompt
    assert f"name: {name}\n" in (Path(".cac/skills") / name / "SKILL.md").read_text(encoding="utf-8")
    if not os.getenv("LIST_ONLY"):
        emit(type="assistant", message={"content":[{"type":"tool_use","name":"Skill","id":"load",
             "input":{"skill":os.getenv("REQUESTED_SKILL", skills[0])}}]})
        emit(type="user", message={"content":[{"type":"tool_result","tool_use_id":"load","is_error":False}]})
    ctx = json.loads(Path("eval-context.json").read_bytes())
    assert json.loads(Path(ctx["response_path"]).read_bytes())["text"] == "小王"
    text = json.dumps({"verdict": "pass", "reward": 1, "reason": "第 2 轮确认小王"})
emit(type="result", subtype="success", result=text, modelUsage={"observed":{}}, usage={"input_tokens":2})
'''


class CodeAgentCLI(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, isolated_environment(self.root), clear=True))

    def test_discovery_and_identity(self):
        os.environ["EXE_PATH"] = sys.executable
        self.assertFalse(catalog()["codeagent_cli"].matches())
        os.environ["CODEAGENT"] = "1"
        version = subprocess.CompletedProcess([], 0, "1.4.2.3 (codeAgentCLI)\n")
        with patch("subprocess.run", return_value=version):
            agent = bind(self.root)
            self.assertEqual((agent.type, agent.runtime_version), ("codeagent_cli", "1.4.2.3"))
            os.environ["TL_CODEAGENT_MODEL"] = "new"
            with self.assertRaisesRegex(ValueError, "停止恢复"):
                bind(self.root, {"runtime_type": agent.type, "instance_id": agent.instance_id})
            os.environ["EXE_PATH"] = "relative/codeagent"
            with self.assertRaisesRegex(ValueError, "绝对路径"):
                bind(self.root)
            os.environ["TL_CODEAGENT_BIN"] = sys.executable
            self.assertIn("new", bind(self.root)._command({"id": "s", "count": 1, "role": "target"}))

    def test_receipts_and_failure_paths(self):
        adapter = CodeAgentCLIAdapter("codeagent", "1")
        meta = {"id": "s", "role": "judge", "directory": str(self.root)}
        folder = self.root / "turn"
        folder.mkdir()
        path = folder / "events.jsonl"
        skill = adapter.skill_directory(self.root, "grade")
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text("test", encoding="utf-8")
        init = {"type": "system", "subtype": "init", "skills": ["grade"], "session_id": "s"}
        result = {"type": "result", "subtype": "success", "session_id": "s",
                  "result": '{"verdict":"pass","reward":1,"reason":"ok"}'}

        def check(*rows):
            path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
            return adapter._result(path, meta, self.root, 0).kind

        self.assertEqual(check(init, result), "turn_end")
        self.assertFalse(adapter.verify_skill(meta, folder, "grade"))
        call = {"type": "assistant", "session_id": "s", "message": {"content": [
            {"type": "tool_use", "id": "t", "name": "Skill", "input": {"skill": "grade"}}]}}
        receipt = {"type": "user", "session_id": "s", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "t"}]}}
        success = dict(receipt, tool_use_result={"success": True, "commandName": "grade"})
        check(init, call, success, result)
        self.assertTrue(adapter.verify_skill(meta, folder, "grade"))
        other_path = dict(receipt, isSynthetic=True, message={"content": [
            {"type": "text", "text": f"Base directory for this skill: {self.root / 'global'}"}]})
        for rows in [(call, receipt), (success, call), (call, result, success),
                     (call, success, other_path), (call, dict(success, isSynthetic=True)),
                     (dict(call, isSynthetic=True), success), (dict(call, parent_tool_use_id="nested"), success),
                     (call, dict(success, session_id="other")),
                     (call, dict(receipt, tool_use_result={"success": False})),
                     (call, dict(receipt, tool_use_result={"success": True, "commandName": "other"}))]:
            check(init, *rows)
            self.assertFalse(adapter.verify_skill(meta, folder, "grade"))
        self.assertEqual(check(dict(result, session_id="foreign")), "error")
        self.assertEqual(check(result, result), "error")
        self.assertEqual(check(dict(result, permission_denials=[{"tool_name": "Write"}])), "permission")
        self.assertEqual(check(dict(init, cwd=str(folder)), result), "error")
        meta["role"] = "user"
        self.assertEqual(check(dict(init, tools=["Read"]), result), "error")

    def cli_job(self):
        os.environ.update(CODEAGENT="1", TL_CODEAGENT_MODEL="selected", CODEAGENT_SNAP_TRACE_ID="private")
        driver = CodeAgentCLIAdapter(sys.executable, "1.4.2")
        command = driver._command
        driver._command = lambda meta: [sys.executable, "-c", CLI, *command(meta)[1:]]
        args = SimpleNamespace(command="start", tasks=ROOT / "examples/owner", workspace=self.root,
                               target_concurrency=1, judge_concurrency=1, target_timeout=30, judge_timeout=30, repeat=1)
        self.enterContext(patch.object(CodeAgentCLIAdapter, "connect", return_value=driver))
        return args

    def test_full_job_with_native_turn_processes(self):
        job, status = execute(self.cli_job())
        trial = job / "trials/owner-001/trial-001"
        result = read(trial / "result.json")
        self.assertEqual(status["result_counts"], {"pass": 1}, result)
        self.assertEqual(read(job / "manifest.json")["model"], "selected")
        self.assertEqual(read(trial / "target/evidence.json")["runtime_type"], "codeagent_cli")
        self.assertFalse((trial / "target/artifacts/.cac").exists())
        self.assertEqual(result["metrics"]["token_usage"]["target"], {"input_tokens": 4})
        self.assertEqual(result["metrics"]["actual_models"]["judge"], ["observed"])

    def test_successful_call_to_original_name_cannot_score(self):
        os.environ["REQUESTED_SKILL"] = "grade-owner"
        job, status = execute(self.cli_job())
        self.assertEqual(status["result_counts"], {"EVALUATION_ERROR": 1})
        result = read(job / "trials/owner-001/trial-001/result.json")
        self.assertIn("未核实", result["error"]["message"])
        self.assertIsNone(result["reward"])

    def test_init_alone_preserves_evidence_for_rejudge(self):
        os.environ["LIST_ONLY"] = "1"
        args = self.cli_job()
        job, status = execute(args)
        self.assertEqual(status["result_counts"], {"EVALUATION_ERROR": 1})
        trial = job / "trials/owner-001/trial-001"
        self.assertIsNone(read(trial / "result.json")["reward"])
        self.assertTrue(read(trial / "target/evidence.json")["ready"])
        self.assertTrue((trial / "judge/session/turn-001/events.jsonl").is_file())
        os.environ.pop("LIST_ONLY")
        args.command, args.job = "rejudge", job
        _, status = execute(args)
        self.assertEqual(status["result_counts"], {"pass": 1})
