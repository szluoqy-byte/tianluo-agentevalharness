"""Offline fixture

No network or model required."""

import asyncio
import json
import os
from pathlib import Path

from . import Event, SessionExport
from .cli import CLIAdapter


class FixtureAdapter(CLIAdapter):
    type = "fixture"
    private_dir = ".fixture"
    signals = ("TL_FIXTURE=1",)
    secrets = ("FIXTURE_SECRET",)
    configured_model = "fixture/configured"

    @classmethod
    def connect(cls, workspace):
        obj = cls("fixture", "3.2.1")
        obj.log = workspace / "events"
        obj.instance_id = os.getenv("FIX_ID", "local-test")
        return obj

    def record(self, **payload):
        with self.log.open("a", encoding="utf-8") as f:
            f.write(json.dumps(payload, ensure_ascii=False) + "\n")

    def submit(self, meta, folder, text):
        sid, role = meta["id"], meta["role"]
        if meta["count"] == 1:
            self.record(kind="open", role=role, sid=sid)
        folder.mkdir(parents=True)
        (folder / "started").write_text(self.receipt_id(meta), encoding="ascii")
        (folder / "prompt.txt").write_text(text, encoding="utf-8", newline="")
        self.record(kind="submit", sid=sid, role=role, prompt=text if role == "target" else "")

    async def wait(self, meta, folder, check_cancel):
        role, i = meta["role"], meta["count"]
        workspace = Path(meta["directory"])
        case = os.getenv("FIX_CASE")
        if role == "target" and case == "wait":
            while True:
                check_cancel()
                await asyncio.sleep(0.02)
        await asyncio.sleep(0.025 if role == "judge" else 0.005)
        if role == "user":
            if case == "bad_user":
                text = "correct forged\n提示答案"
            elif case in ("correct", "repeat_correction"):
                text = "correct 1 小王" if i == 1 or case == "repeat_correction" else "stop"
            elif case == "limit" or i == 1:
                text = "reply 小王"
            else:
                text = "stop"
        elif role == "target":
            if case == "permission":
                return Event("permission", "admin")
            text = "负责人是谁？" if i == 1 or case == "limit" else "已完成。"
            if "17 + 25" in (folder / "prompt.txt").read_text(encoding="utf-8"):
                text = "41" if case == "wrong_sum" else "42"
            if case in ("correct", "repeat_correction"):
                text = "负责人是小李。"
            (workspace / "answer.txt").write_text(text, encoding="utf-8")
        else:
            ctx = json.loads((workspace / "eval-context.json").read_bytes())
            assert Path(ctx["instruction_path"]).exists() and Path(ctx["response_path"]).exists()
            assert not (workspace / "tests/judge.py").exists()
            score = {"verdict": "pass", "reward": 0.75, "reason": "已确认小王"}
            if case == "missing":
                score = {"insufficient": "不能核实"}
            elif case == "bad":
                score["reward"] = 2
            text = os.getenv("FIX_JUDGE_REPLY", json.dumps(score, ensure_ascii=False))
        return Event("turn_end", text)

    def verify_skill(self, meta, folder, name):
        assert (self.skill_directory(Path(meta["directory"]), name) / "SKILL.md").is_file()
        return os.getenv("FIX_CASE") != "unloaded"

    async def stop(self, meta, folder):
        if os.getenv("FIX_CASE") in ("blocked", "blocked_" + meta["role"]):
            raise RuntimeError("cannot confirm stop")
        self.record(kind="stop", sid=meta["id"])

    def export(self, meta, dest):
        return SessionExport(usage={"input": 12, "output": 7}, models=("fixture/observed",))
