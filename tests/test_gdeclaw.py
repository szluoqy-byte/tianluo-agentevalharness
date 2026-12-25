"""A local console API exercises the HTTP adapter without a GDEClaw installation."""

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from cli_environment import isolated_environment, requested_judge_skill

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills/tianluo-eval-run/scripts"
sys.path.insert(0, str(SCRIPTS))
from runtime.adapters import bind, catalog
from runtime.adapters.gdeclaw import _popup_state
from runtime.core.store import RecoveryRequired, read, write

QUESTION = {"questions": [
    {"title": "负责人是谁？", "question_type": "text_input"},
    {"title": "优先级选哪个？", "question_type": "single_choice",
     "options": [{"id": "high", "text": "高"}, {"id": "low", "text": "低"}], "default_value": "high"},
]}
ANSWER = "负责人是小王，优先级 P2。"
TICKET = {"title": "登录页白屏", "assignee": "小王", "priority": "P2"}


def message(text):
    return {"type": "message", "role": "assistant", "status": "completed",
            "content": [{"type": "text", "text": text}]}


def plugin(kind, **data):
    return {"type": kind, "content": [{"data": dict(call_id="call-1", **data)}]}


def trajectory(root, sid, *kinds):
    path = root / "trajectory" / sid / "events.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        for kind in kinds:
            data = {"tool_call_id": "call-1", "tool_name": "ask_user_question",
                    "session_id": sid, "root_session_id": sid, "agent_id": "default"}
            if kind == "tool.queued":
                data["input"] = json.dumps(QUESTION, ensure_ascii=False)
            elif kind == "tool.cancelled":
                data["state"] = "interrupted"
            elif kind == "tool.completed":
                data.update(state="success", wait_reason="user_answer", waiting_user_ms=300019)
            event = {"type": kind, "trace": "trace-1", "data": data}
            if kind == "trace.started":
                event.update(session=sid, agent="default", data={"status": "running"})
            print(json.dumps(event, ensure_ascii=False), file=stream)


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
            server.inputs.append((sid, blocks))
            status = server.status
            if sid.startswith("tianluo-judge-"):
                name = requested_judge_skill(prompt)
                skill = server.root / "skills" / name
                assert name == "tl-judge-" + sid.removeprefix("tianluo-judge-").replace("-", "")
                assert read(server.root / "skill.json")["skills"][name]["enabled"]
                assert f"name: {name}\n" in (skill / "SKILL.md").read_text(encoding="utf-8")
                path = Path(blocks[1]["text"].split("为 ")[1].split("，")[0])
                staged = path.parent / ".gdeclaw/skills" / name / "SKILL.md"
                assert staged.read_bytes() == (skill / "SKILL.md").read_bytes()
                context = read(path)
                if server.ticket:
                    assert read(Path(context["artifacts_path"]) / "ticket.json") == TICKET
                    turns = read(Path(context["conversation_path"]))["messages"]
                    assert [m["role"] for m in turns] == ["user", "target", "user", "target"]
                    assert "负责人" in turns[1]["text"] and "优先级" in turns[1]["text"]
                    assert turns[2]["text"] == server.expected_answer
                else:
                    assert read(Path(context["response_path"]))["text"] == "小王"
                history.extend([
                    plugin("plugin_call", name="Skill", arguments=json.dumps({"skill": name})),
                    plugin("plugin_call_output", output=str(skill) if server.receipt else "unrelated"),
                ])
                text = json.dumps({"verdict": "pass", "reward": 1, "reason": "已核实负责人"}, ensure_ascii=False)
            elif sid.startswith("tianluo-user-"):
                text = next(server.answers) if server.answers else ("小王" if not history else "@stop")
            elif server.ticket:
                if not history:
                    server.directory = Path(blocks[1]["text"].split("工作目录 ")[1].split("，")[0])
                    text = "负责人是谁？优先级选哪个？"
                    if server.popup:
                        trajectory(server.root, sid, "trace.started", "tool.queued", "tool.started")
                        if server.popup != "lost":
                            history.append(plugin("plugin_call", name="ask_user_question",
                                                  arguments=json.dumps(QUESTION)))
                        if server.popup == "timeout":
                            trajectory(server.root, sid, "tool.completed", "trace.completed")
                            history.append(plugin("plugin_call_output", output="auto_continue_timeout"))
                            text = "工单已登记。"
                        else:
                            status = "running"
                else:
                    assert prompt == server.expected_answer
                    write(server.directory / "ticket.json", TICKET)
                    text = "已登记登录页白屏，交给小王，优先级 P2。"
            else:
                assert not list((server.root / "skills").glob("tl-*"))
                text = "谁负责？" if not history else "小王"
            output = message(text)
            output["metadata"] = {"metadata": {"qwenpaw_turn_usage": {"usage": {
                "prompt_tokens": 3, "completion_tokens": 1, "provider_id": "test", "model_name": "local"
            }}}}
            if status != "running":
                history.append(output)
            task = f"task-{len(server.tasks)}"
            server.tasks[task] = {"status": status, "result": {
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
            server.stopped.append(sid)
            if server.popup:
                trajectory(server.root, sid, "tool.cancelled", "trace.cancelled")
            for task in server.tasks.values():
                if task["status"] == "running" and task["result"]["session_id"] == sid:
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
        server.inputs, server.stopped = [], []
        server.ticket, server.popup, server.answers = False, None, None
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

    def ticket(self, *answers, popup=None, expected=ANSWER):
        self.server.ticket, self.server.popup, self.server.answers = True, popup, iter(answers)
        self.server.expected_answer = expected
        job = self.run_job("start", "--tasks", ROOT / "examples/ticket", "--target-timeout", "5")
        return job / "trials/ticket-001/trial-001"

    def test_ticket_text_questions_keep_exact_request_and_original_target(self):
        trial = self.ticket(ANSWER, "@stop")
        self.assertEqual(read(trial / "result.json")["verdict"], "pass")
        (target, blocks), (user, _), (again, answer), (later, _), (judge, _) = self.server.inputs
        self.assertEqual((again, later), (target, user))
        self.assertEqual(len({target, user, judge}), 3)
        self.assertEqual(blocks[0]["text"], (trial / "target/instruction.md").read_text(encoding="utf-8"))
        self.assertIn("禁止使用 ask_user_question", blocks[1]["text"])
        self.assertNotIn("小王", str(blocks))
        self.assertEqual(answer, [{"type": "text", "text": ANSWER}])
        self.assertEqual(read(trial / "target/conversation.json")["reply_count"], 1)

    def test_multiline_answer_is_forwarded_once_without_a_format_round_trip(self):
        answer = "负责人是小王。\n\n优先级 P2。"
        trial = self.ticket(answer, "@stop", expected=answer)
        self.assertEqual(read(trial / "result.json")["verdict"], "pass")
        (target, _), (user, _), sent, (later, blocks), _ = self.server.inputs
        self.assertEqual(sent, (target, [{"type": "text", "text": answer}]))
        self.assertEqual(user, later)
        self.assertNotIn("user_definition", str(blocks))
        convo = read(trial / "target/conversation.json")
        self.assertEqual(convo["reply_count"], 1)
        self.assertEqual(convo["messages"][2]["text"], answer)
        self.assertNotIn("@stop", str(convo))

    def test_malformed_stop_never_reaches_target(self):
        trial = self.ticket("@stop " + ANSWER)
        self.assertEqual(read(trial / "result.json")["outcome"], "EXECUTION_ERROR")
        self.assertEqual(len(self.server.inputs), 2)
        self.assertNotIn(ANSWER, str(read(trial / "target/conversation.json")))

    def test_pending_popup_continues_only_after_verified_interrupt(self):
        trial = self.ticket(ANSWER, "@stop", popup="live")
        self.assertEqual(read(trial / "result.json")["verdict"], "pass")
        target, user, resumed, _, _ = self.server.inputs
        self.assertEqual(self.server.stopped, [target[0]])
        self.assertEqual(resumed, (target[0], [{"type": "text", "text": ANSWER}]))
        self.assertIn("负责人是谁？", str(user))
        conversation = read(trial / "target/conversation.json")
        self.assertEqual(conversation["messages"][1]["kind"], "question")
        self.assertIn("高", conversation["messages"][1]["text"])
        self.assertNotIn("P2", conversation["messages"][1]["text"])
        self.assertEqual(read(trial / "target/session/turn-001/events.jsonl")["status"], "cancelled")

    def test_reconnect_after_interrupt_reuses_the_same_question_and_stop(self):
        self.server.ticket, self.server.popup = True, "live"
        agent = bind(self.work)
        meta = {"id": "sample", "count": 1, "directory": str(self.work), "role": "target", "can_reply": True}
        folder = self.work / "turn-001"
        agent.submit(meta, folder, "创建一张测试工单")
        with patch.object(agent, "_history", side_effect=RecoveryRequired()), self.assertRaises(RecoveryRequired):
            asyncio.run(agent.wait(meta.copy(), folder, lambda: None))
        later = bind(self.work, {"runtime_type": agent.type, "instance_id": agent.instance_id})
        event = asyncio.run(later.wait(meta, folder, lambda: None))
        self.assertEqual(event.kind, "question")
        self.assertIn("负责人是谁", event.text)
        self.assertEqual(self.server.stopped, [meta["native_id"]])
        self.assertEqual(len(self.server.tasks), 1)

    def test_stopped_simulator_cannot_turn_an_interruption_into_a_score(self):
        trial = self.ticket("@stop", popup="live")
        result = read(trial / "result.json")
        self.assertEqual(result["outcome"], "EXECUTION_ERROR")
        self.assertIsNone(result["verdict"])
        self.assertNotIn("judge", read(trial / "checkpoint.json")["sessions"])
        self.assertEqual(len(self.server.inputs), 2)

    def test_manual_cancel_and_expired_reply_budget_cannot_deliver_questions(self):
        self.server.ticket, self.server.popup = True, "live"
        agent = bind(self.work)
        for manual in (True, False):
            meta = {"id": str(manual), "count": 1, "directory": str(self.work),
                    "role": "target", "can_reply": manual}
            folder = self.work / str(manual)
            agent.submit(meta, folder, "创建一张测试工单")
            if manual:
                asyncio.run(agent.stop(meta, folder))
            event = asyncio.run(agent.wait(meta, folder, lambda: None))
            self.assertEqual(event.kind, "error")
            self.assertNotIn("question_call", read(folder / "task.json"))
            asyncio.run(agent.stop(meta, folder))

    def test_popup_must_belong_to_this_session_turn_and_not_an_approval(self):
        sid = "tianluo-target-sample"
        meta = {"id": "sample", "count": 1, "role": "target"}
        path = self.root / "trajectory" / sid / "events.jsonl"
        trajectory(self.root, sid, "trace.started", "tool.queued", "approval.requested")
        self.assertEqual(_popup_state(path, meta), (None, None))
        trajectory(self.root, sid, "tool.started")
        self.assertEqual(_popup_state(path, meta), ("call-1", "waiting"))
        for other in (dict(meta, count=2), dict(meta, id="foreign")):
            self.assertEqual(_popup_state(path, other), (None, None))
        with path.open("ab") as stream:
            stream.write(b'{"type":"tool.completed","data":{"tool_name":"ask_user_question"')
        self.assertEqual(_popup_state(path, meta), ("call-1", "waiting"))

    def test_history_or_result_alone_cannot_authorize_a_queued_or_unanswered_question(self):
        agent = bind(self.work)
        meta = {"role": "target"}
        final = message("回复里提到 ask_user_question 是普通文字。")
        call = {"type": "tool_call", "name": "ask_user_question", "id": "one",
                "input": json.dumps(QUESTION), "state": "finished"}
        native = {"role": "assistant", "content": [call, {
            "type": "tool_result", "name": "ask_user_question", "id": "one", "state": "success",
            "output": [{"type": "text", "text": "auto_continue_timeout"}],
        }]}
        result = {"output": [final]}
        self.assertEqual(agent._turn(meta, result, {}, None).text, final["content"][0]["text"])
        for output, history, receipt in (
            ([native, final], [], None), ([final], [native], None), ([final], [native], "other"),
            ([native], [], "one"), ([final], [plugin("plugin_call", name="ask_user_question")], None),
        ):
            event = agent._turn(meta, {"output": output}, {"messages": history}, receipt)
            self.assertEqual(event.kind, "error")
        self.assertEqual(agent._turn({"role": "user"}, result, {"messages": [native]}, None).kind, "error")

    def test_lost_or_timed_out_popup_never_becomes_a_business_score(self):
        for mode in ("timeout", "lost"):
            with self.subTest(mode=mode):
                trial = self.ticket(popup=mode)
                result = read(trial / "result.json")
                self.assertEqual(result["outcome"], "EXECUTION_ERROR")
                self.assertIn("ask_user_question", result["error"]["message"])
                self.assertIsNone(result["reward"])
                self.assertFalse(read(trial / "target/evidence.json")["ready"])
                self.assertFalse((trial / "user").exists())
                self.assertFalse((trial / "judge").exists())

    def test_usage_is_per_native_turn_not_per_split_block(self):
        adapter = bind(self.work)
        meta = {"id": "sample", "role": "target"}
        usage = {"prompt_tokens": 74990, "completion_tokens": 504, "total_tokens": 75494}
        messages = [{"metadata": {"original_id": key, "metadata": {"qwenpaw_turn_usage": {"usage": usage}}}}
                    for key in ("one", "two") for _ in range(7)]
        write(self.work / "session.json", {"messages": messages})
        self.assertEqual(adapter.export(meta, self.work).usage, {k: 2 * v for k, v in usage.items()})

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
        self.assertEqual(event.text, "小王")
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
