"""A local console API exercises the HTTP adapter without a GDEClaw installation."""

import asyncio
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from cli_environment import isolated_environment

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills/tianluo-eval-run/scripts"
sys.path.insert(0, str(SCRIPTS))
from runtime.adapters import bind, catalog
from runtime.core.store import RecoveryRequired, read, write


def message(text):
    return {"type": "message", "role": "assistant", "status": "completed",
            "content": [{"type": "text", "text": text}]}


def plugin(kind, **data):
    return {"type": kind, "content": [{"data": dict(call_id="call-1", **data)}]}


class Console(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def respond(self, data, status=200):
        self.send_response(status)
        self.end_headers()
        self.wfile.write(json.dumps(data).encode())

    def handle_api(self):
        if self.headers.get("Authorization") != "Bearer local-only" or self.headers.get("X-Agent-Id") != "default":
            return self.respond({}, 401)
        server = self.server
        if self.path == "/api/version":
            return self.respond({"version": "1.2.3"})
        if self.path == "/api/console/chat/task":
            req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            sid = req["session_id"]
            blocks = req["input"][0]["content"]
            prompt = blocks[0]["text"]
            history = server.chats.setdefault(sid, [])
            if sid.startswith("tianluo-judge-"):
                name = re.search(r"加载 ([-a-z0-9]+)。", prompt)[1]
                skill = server.root / "skills" / name
                assert name.startswith("tl-") and read(server.root / "skill.json")["skills"][name]["enabled"]
                assert f"name: {name}\n" in (skill / "SKILL.md").read_text(encoding="utf-8")
                path = Path(blocks[1]["text"].split("为 ")[1].split("，")[0])
                assert read(Path(read(path)["response_path"]))["text"] == "小王"
                history.extend([
                    plugin("plugin_call", name="Skill", arguments=json.dumps({"skill": name})),
                    plugin("plugin_call_output", output=str(skill) if server.receipt else "unrelated"),
                ])
                text = "pass 1 已核实负责人"
            elif sid.startswith("tianluo-user-"):
                text = "reply 小王" if not history else "stop"
            else:
                assert not list((server.root / "skills").glob("tl-*"))
                text = "谁负责？" if not history else "小王"
            output = message(text)
            output["metadata"] = {"metadata": {"qwenpaw_turn_usage": {"usage": {
                "prompt_tokens": 3, "completion_tokens": 1, "provider_id": "test", "model_name": "local"
            }}}}
            history.append(output)
            task = f"task-{len(server.tasks)}"
            server.tasks[task] = {"status": server.status, "result": {
                "status": "completed", "session_id": sid, "output": [message("正在处理"), output],
            }}
            return self.respond({"task_id": task})
        if self.path.startswith("/api/console/chat/task/"):
            return self.respond(server.tasks[self.path.rsplit("/", 1)[1]])
        if self.path == "/api/chats?user_id=tianluo":
            return self.respond([{"session_id": sid, "id": sid} for sid in server.chats])
        if self.path.startswith("/api/chats/"):
            sid = self.path.rsplit("/", 1)[1]
            return self.respond({"session_id": sid, "messages": server.chats[sid]})
        if self.path.startswith("/api/console/chat/stop?chat_id="):
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            sid = self.path.split("=")[-1]
            for task in server.tasks.values():
                if task["result"]["session_id"] == sid:
                    task.update(status="cancelled", result={})
            return self.respond({})
        self.respond({}, 404)

    do_GET = do_POST = handle_api


class GDEClaw(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root = self.work / "工作区/workspaces/default"
        original = self.root / "skills/grade-owner"
        original.mkdir(parents=True)
        (original / "SKILL.md").write_text("existing", encoding="utf-8")
        self.manifest = {"other": 42, "skills": {"grade-owner": {"enabled": False}}}
        write(self.root / "skill.json", self.manifest)
        self.server = server = ThreadingHTTPServer(("127.0.0.1", 0), Console)
        server.root, server.tasks, server.chats = self.root, {}, {}
        server.status, server.receipt = "finished", True
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        env = isolated_environment(self.work)
        env.update(GDECLAW_HOME=str(self.root.parents[1]), TL_GDECLAW_TOKEN="local-only",
                   TL_GDECLAW_URL=f"http://127.0.0.1:{server.server_port}/api/")
        self.enterContext(patch.dict(os.environ, env, clear=True))

    def run_job(self, *args):
        proc = subprocess.run([sys.executable, "-B", SCRIPTS / "run.py", *args], cwd=self.work,
                              capture_output=True, encoding="utf-8", timeout=20, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        job = Path(json.loads(proc.stdout)["job_dir"])
        config = self.root / "skill.json"
        self.assertEqual(read(config) if config.exists() else None, self.manifest)
        self.assertEqual([p.name for p in (self.root / "skills").iterdir()], ["grade-owner"])
        self.assertEqual((self.root / "skills/grade-owner/SKILL.md").read_text(encoding="utf-8"), "existing")
        self.assertFalse(any(b"local-only" in p.read_bytes() for p in job.rglob("*") if p.is_file()))
        return job

    def test_full_job_rejudge_and_analysis(self):
        job = self.run_job("start", "--tasks", ROOT / "examples/owner", "--repeat", "2")
        self.assertEqual(read(job / "status.json")["result_counts"], {"pass": 2})
        self.assertEqual(len(self.server.chats), 6)
        self.assertEqual(len(self.server.tasks), 10)
        trial = job / "trials/owner-001/trial-001"
        self.assertEqual(read(trial / "target/evidence.json")["runtime_type"], "gdeclaw")
        self.assertEqual(read(trial / "result.json")["metrics"]["token_usage"]["target"]["prompt_tokens"], 6)
        self.assertEqual(read(trial / "target/session/session.json")["messages"][-1]["content"][0]["text"], "小王")
        new = self.run_job("rejudge", "--job", job)
        self.assertEqual(len(self.server.tasks), 12)
        analyze = ROOT / "skills/tianluo-eval-analysis/scripts/analyze.py"
        result = json.loads(subprocess.check_output([sys.executable, "-B", analyze, "--job", new]))
        self.assertEqual(result["actual_models"], {"judge": ["test/local"]})
        self.assertEqual(result["passed"], 2)

    def test_unverified_skill_and_failed_task(self):
        self.server.receipt = False
        job = self.run_job("start", "--tasks", ROOT / "examples/owner")
        self.assertEqual(read(job / "status.json")["result_counts"], {"EVALUATION_ERROR": 1})
        self.server.status = "failed"
        job = self.run_job("start", "--tasks", ROOT / "examples/owner")
        self.assertEqual(read(job / "status.json")["result_counts"], {"EXECUTION_ERROR": 1})

    def test_judge_leaves_no_new_catalog_or_section(self):
        config = self.root / "skill.json"
        for original in (None, {}, {"other": 42}, {"skills": {}}):
            with self.subTest(original=original):
                self.manifest = original
                if original is None:
                    config.unlink()
                else:
                    write(config, original)
                self.run_job("start", "--tasks", ROOT / "examples/owner")

    def test_resume_and_stop_only_original_task(self):
        self.server.status = "running"
        adapter = bind(self.work)
        meta = {"id": "sample", "count": 1, "directory": str(self.work), "role": "target"}
        folder = self.work / "turn-001"
        adapter.submit(meta, folder, "用原生 Skill 工具加载 unrelated。")
        self.assertEqual(read(self.root / "skill.json"), self.manifest)
        plan = {"runtime_type": "gdeclaw", "instance_id": adapter.instance_id}
        later = bind(self.work, plan)
        with self.assertRaises(RecoveryRequired):
            later.confirm(dict(meta, count=2), folder)
        asyncio.run(later.stop(meta, folder))
        self.assertEqual(read(folder / "events.jsonl")["status"], "cancelled")
        self.assertEqual(len(self.server.tasks), 1)
        with patch.dict(os.environ, {"TL_GDECLAW_URL": ""}):
            self.assertFalse(catalog()["gdeclaw"].matches())
            with self.assertRaisesRegex(ValueError, "本机"):
                bind(self.work, plan)

    def test_reconnect_reads_the_same_task_and_blocks_simulator_tools(self):
        agent = bind(self.work)
        meta = {"id": "sim", "count": 1, "directory": str(self.work), "role": "user"}
        folder = self.work / "turn-001"
        agent.submit(meta, folder, "TL_USER")
        later = bind(self.work, {"runtime_type": agent.type, "instance_id": agent.instance_id})
        event = asyncio.run(later.wait(meta, folder, lambda: None))
        self.assertEqual(event.text, "reply 小王")
        self.server.chats[meta["native_id"]].append(plugin("plugin_call", name="Write"))
        self.assertEqual(asyncio.run(later.wait(meta, folder, lambda: None)).kind, "error")
        self.assertEqual(len(self.server.tasks), 1)
        row = read(folder / "events.jsonl")
        row["result"]["session_id"] = "foreign"
        write(folder / "events.jsonl", row)
        with self.assertRaises(RecoveryRequired):
            asyncio.run(later.wait(meta, folder, lambda: None))

    def test_no_implicit_login_or_redirect_to_remote_service(self):
        with patch("runtime.adapters.gdeclaw._local_token") as token:
            for url in ("http://example.org/api", "http://user:pw@localhost/api", "file:///tmp/api"):
                with (
                    patch.dict(os.environ, {"TL_GDECLAW_URL": url, "TL_GDECLAW_TOKEN": ""}),
                    self.assertRaises(ValueError),
                ):
                    bind(self.work)
            token.assert_not_called()
            with patch.dict(os.environ, {"TL_GDECLAW_TOKEN": ""}):
                token.return_value = "local-only"
                self.assertEqual(bind(self.work).runtime_version, "1.2.3")
