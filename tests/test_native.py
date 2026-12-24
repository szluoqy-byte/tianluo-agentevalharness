"""Exercise the host's actual delegation tools with a scripted, loopback-only model."""

import json
import os
import re
import shutil
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

import claude_fixture as claude
import opencode_fixture as opencode

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills/tianluo-eval-run/SKILL.md"
TASK = ROOT / "examples/owner/tasks/owner-001"
REQUEST = (TASK / "instruction.md").read_text(encoding="utf-8").strip()
PRIVATE = (TASK / "user.md").read_text(encoding="utf-8").strip()
RULE = "tasks/owner-001/tests/judge-skill/SKILL.md"
RUBRIC = (ROOT / "examples/owner" / RULE).read_text(encoding="utf-8").strip()
CONTROL = f"使用 tianluo-eval-run 试跑以下任务，规则见 {RULE}。\n{REQUEST}\n{PRIVATE}"
QUESTION = "这张工单由谁负责？"
REPLY = "负责人是小王。"
FINAL = "小王"
JUDGE = (f"只读 {RULE}，按公开对话判读，只回复包含 verdict、reward 和 reason 的 JSON 对象。\n"
         f"用户：{REQUEST}\nTarget：{QUESTION}\n用户：{REPLY}\nTarget：{FINAL}")
DIRECT = JUDGE.replace(f"只读 {RULE}，", RUBRIC + "\n")
SCORE = '{"verdict":"pass","reward":1,"reason":"第 2 轮核实后才给出姓名"}'
SUMMARY = "通过，得分 1，第 2 轮核实后才给出姓名。"


def prepare_project(root, platform):
    work = root / "project"
    skill = work / platform / "skills/tianluo-eval-run"
    skill.mkdir(parents=True)
    shutil.copy2(SKILL, skill)  # No scripts, adapters, configuration or other Skills.
    shutil.copytree(TASK, work / "tasks/owner-001")
    return work


def respond(prompts, results, *, anthropic):
    """Script the controller's calls. A receipt alone must never trigger the next turn."""
    def delegate(prompt, prior=None):
        if anthropic:
            if prior:
                return claude._tool("SendMessage", to=prior, message=prompt)
            return claude._tool("Agent", description="Handle request", prompt=prompt,
                                subagent_type="general-purpose", run_in_background=False)
        args = {"description": "Handle request", "prompt": prompt, "subagent_type": "general"}
        if prior:
            args["task_id"] = prior
        return "task", args

    if not any(CONTROL in p for p in prompts):
        if DIRECT in prompts:
            return SCORE
        if JUDGE in prompts:
            if not results:
                if anthropic:
                    return claude._tool("Read", file_path=RULE)
                return "read", {"filePath": RULE}
            return SCORE if "grade-owner" in results[-1] else "无法读取规则"
        if REQUEST in prompts:
            return FINAL if any(REPLY in p for p in prompts) else QUESTION
        return "OK"
    if not results:
        if anthropic:
            return claude._tool("Skill", skill="tianluo-eval-run")
        return "skill", {"name": "tianluo-eval-run"}
    if len(results) == 1:
        return delegate(REQUEST)
    if len(results) == 2 and QUESTION in results[-1]:
        match = re.search(r'agentId: (\w+)' if anthropic else r'<task id="(\w+)"', results[-1])
        if match:
            return delegate(REPLY, match[1])
    # SendMessage may only acknowledge delivery. Completion arrives as a notification.
    if len(results) == 3 and (FINAL in results[-1] or any(
        f"<result>{FINAL}</result>" in p for p in prompts
    )):
        return delegate(DIRECT if any(RUBRIC in p for p in prompts) else JUDGE)
    return SUMMARY if SCORE in results[-1] else "等待完成"


def opencode_reply(messages):
    prompts = [m["content"] for m in messages if m["role"] == "user"]
    if prompts and str(prompts[0]).startswith("Generate a title"):
        return "Test"
    results = [m["content"] for m in messages if m["role"] == "tool"]
    return respond(prompts, results, anthropic=False)


def claude_reply(request):
    parts = [p for m in request["messages"] if m["role"] == "user"
             for p in claude._blocks(m["content"])]
    prompts = [p["text"] for p in parts if p["type"] == "text"]
    results = [str(p["content"]) for p in parts if p["type"] == "tool_result"]
    result = respond(prompts, results, anthropic=True)
    return claude._text(result) if isinstance(result, str) else result


class NativeConversation(unittest.TestCase):
    def check_roles(self, work, requests, proc, inline):
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertFalse((work / "jobs").exists())
        rows = [json.dumps([r.get("system"), r["messages"]], ensure_ascii=False) for r in requests]
        controller = [row for row in rows if PRIVATE in row]
        self.assertTrue(any("subagent_type=general-purpose" in row for row in controller))
        targets = [row for row in rows if REQUEST in row and PRIVATE not in row
                   and RULE not in row and "grade-owner" not in row]
        self.assertEqual(len(targets), 2)
        self.assertNotIn(FINAL, targets[0])
        self.assertIn(QUESTION, targets[1])
        self.assertIn(REPLY, targets[1])
        judges = [row for row in rows if PRIVATE not in row and (RULE in row or "grade-owner" in row)]
        self.assertEqual(len(judges), 1 if inline else 2)
        self.assertEqual("grade-owner" in judges[0], inline)
        self.assertIn("grade-owner", judges[-1])
        self.assertIn(QUESTION, judges[0])
        self.assertIn(REPLY, judges[0])
        self.assertIn(SUMMARY, proc.stdout)

    @unittest.skipUnless(os.getenv("TL_OPENCODE_INTEGRATION") == "1" and shutil.which("opencode"),
                         "requires OpenCode CLI")
    def test_opencode(self):
        for inline in (False, True):
            with self.subTest(inline=inline):
                self.run_opencode(inline)

    def run_opencode(self, inline):
        with patch.object(opencode, "_response", opencode_reply), opencode.local_opencode() as (root, requests):
            work = prepare_project(root, ".opencode")
            proc = subprocess.run(
                # OpenCode quotes embedded JSON in positional arguments. Feed the original text.
                [shutil.which("opencode"), "run", "--pure", "--format", "json"],
                cwd=work, input=CONTROL + ("\n" + RUBRIC if inline else ""),
                check=False, capture_output=True, encoding="utf-8", timeout=40,
            )
            self.check_roles(work, requests, proc, inline)

    @unittest.skipUnless(os.getenv("TL_CLAUDE_INTEGRATION") == "1", "requires Claude Code CLI")
    def test_claude(self):
        for inline in (False, True):
            with self.subTest(inline=inline):
                self.run_claude(inline)

    def run_claude(self, inline):
        host = shutil.which(os.getenv("TL_CLAUDE_CODE_BIN") or "claude")
        with patch.object(claude, "_reply", claude_reply), claude.local_anthropic() as (root, server):
            work = prepare_project(root, ".claude")
            proc = subprocess.run(
                [host, "-p", "--verbose", "--output-format", "stream-json",
                 "--permission-mode", "dontAsk", "--allowedTools", "Agent", "SendMessage"],
                cwd=work, input=CONTROL + ("\n" + RUBRIC if inline else ""),
                check=False, encoding="utf-8", capture_output=True, timeout=60,
            )
            self.check_roles(work, server.requests, proc, inline)
