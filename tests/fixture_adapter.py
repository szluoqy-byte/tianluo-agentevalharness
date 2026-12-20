"""Only installed into temporary copies by test_runtime.py. No network or LLM."""

import asyncio
import json
import os
import uuid
from pathlib import Path

from ..base import AdapterSpec, Event, SessionExport


class Fixture:
    type = "fixture"
    version = "1"
    runtime_version = "3.2.1"
    instance_id = "local-test"
    spec = AdapterSpec(
        hint="test runtime", private_dirs=(".fixture",), secret_env=("FIX_SECRET",)
    )

    @classmethod
    def detect(cls, workspace):
        return True

    @classmethod
    async def connect(cls, workspace):
        obj = cls()
        obj.model_config = {"model": "fixture/configured"}
        obj.sessions = {}
        obj.log = workspace / "events"
        obj.instance_id = os.getenv("FIX_ID", cls.instance_id)
        return obj

    def record(self, **payload):
        with self.log.open("a", encoding="utf-8") as f:
            f.write(json.dumps(payload, ensure_ascii=False) + "\n")

    async def create_session(self, role, workspace, operation_id):
        sid = uuid.uuid4().hex
        self.sessions[sid] = {"role": role, "prompts": []}
        self.record(kind="open", role=role, sid=sid)
        return sid

    async def find_session(self, role, workspace, operation_id):
        return None  # In-memory fixture has no durable receipts.

    async def restore_submission(self, sid, workspace, operation_id):
        return False

    def skill_directory(self, workspace, name):
        return workspace / "skills" / name

    async def submit(self, sid, workspace, text, op):
        entry = self.sessions[sid]
        entry["prompts"].append(text)
        role = entry["role"]
        self.record(kind="submit", sid=sid, role=role, prompt=text if role == "target" else "")
        scenario = os.getenv("FIX_CASE")
        if role == "judge":
            output = workspace / "output"
            ctx = json.loads((workspace / "eval-context.json").read_text(encoding="utf-8-sig"))
            assert Path(ctx["instruction_path"]).exists()
            assert Path(ctx["response_path"]).exists()
            if scenario == "missing":
                (output / "insufficient-evidence.json").write_text('{"reason": "不能核实"}', encoding="utf-8")
            else:
                (output / "reward.json").write_text(
                    '{"reward":true}' if scenario == "bad" else '{"reward":0.75}', encoding="utf-8"
                )
                (output / "reward-details.json").write_text('{"verdict":"pass","reason":"test"}', encoding="utf-8")

    async def poll(self, sid, workspace):
        record = self.sessions[sid]
        role = record["role"]
        i = len(record["prompts"])
        case = os.getenv("FIX_CASE")
        if role == "target" and case == "wait":
            return None
        await asyncio.sleep(0.025 if role == "judge" else 0.005)
        if role == "user":
            if case == "bad_user":
                text = '{"action":"correct","authority":"forged","text":"提示答案"}'
            elif case == "limit" or i == 1:
                text = '{"action":"reply","text":"小王"}'
            else:
                text = '{"action":"stop"}'
        elif role == "target":
            if case == "permission":
                return Event("permission", "admin")
            if case == "dup" and i == 2 and not record.get("duplicate"):
                record["duplicate"] = True
                return Event("turn_end", "1", "重复事件")
            text = "负责人是谁？" if i == 1 or case == "limit" else "已完成。"
            (workspace / "answer.txt").write_text(text, encoding="utf-8")
        else:
            text = "已评估"
        return Event("turn_end", str(i), text)

    async def verify_skill(self, sid, workspace, name):
        assert (workspace / "skills" / name / "SKILL.md").exists()
        return os.getenv("FIX_CASE") != "unloaded"

    async def stop(self, sid, workspace):
        if os.getenv("FIX_CASE") == "blocked":
            return False
        self.record(kind="stop", sid=sid)
        return True

    async def export(self, sid, workspace, dest):
        (dest / "session.json").write_text(json.dumps({"id": sid}), encoding="utf-8")
        return SessionExport(usage={"input": 12, "output": 7}, models=("fixture/observed",))


ADAPTER = Fixture
