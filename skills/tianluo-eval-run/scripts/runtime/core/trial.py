"""Durable state transitions for one execution. Only the scheduler owns a Trial."""

import asyncio
import re
import uuid
from pathlib import Path
from time import time

from . import dialogue, environment, evaluator, evidence
from .store import RecoveryRequired, now, read, write


class Cancelled(Exception):
    pass


# Unknown implementation errors are handled by the scheduler's recovery barrier.
STAGE_ERRORS = (OSError, ValueError, LookupError, RuntimeError, Cancelled)


class Trial:
    def __init__(self, job, task, repeat, config, adapter):
        self.job, self.task, self.config = job, task, config
        self.mode, self.adapter = config["mode"], adapter
        self.id = f"trial-{repeat:03d}"
        self.path = job / "trials" / task.task_id / self.id
        self.path.mkdir(parents=True, exist_ok=True)
        self.state = self._get("checkpoint", {"sessions": {}})
        self.result = self._get(
            "result",
            {
                "job_id": job.name,
                "task_id": task.task_id,
                "trial_id": self.id,
                "repeat_index": repeat,
                "phase": "PENDING",
                "outcome": None,
                "verdict": None,
                "reward": None,
                "cleanup_status": "pending",
                "error": None,
                "evidence_path": None,
                "evidence_status": "unknown",
                "metrics": {"token_usage": {}, "actual_models": {}},
            },
        )
        self.metrics = self.result["metrics"]

    def _get(self, name, default):
        file = self.path / f"{name}.json"
        return read(file) if file.exists() else default

    @property
    def phase(self):
        return self.result["phase"]

    def cwd(self, role):
        return self.path / "work" / role

    def turn(self, role):
        count = self.state["sessions"][role]["count"]
        return self.path / role / "session" / f"turn-{count:03d}"

    def checkpoint(self):
        write(self.path / "checkpoint.json", self.state)

    def save(self, phase):
        self.result.update(phase=phase, updated_at=now())
        write(self.path / "result.json", self.result)

    def check_cancel(self):
        if (self.job / "cancel.json").exists():
            raise Cancelled("用户已请求取消")

    def judge_session_id(self):
        """Reserve the ID before staging, without marking a turn as submitted."""
        if "judge" in self.state["sessions"]:
            return self.state["sessions"]["judge"]["id"]
        if "pending_judge_id" not in self.state:
            self.state["pending_judge_id"] = str(uuid.uuid4())
            self.checkpoint()
        return self.state["pending_judge_id"]

    async def ask(self, role, text):
        """Persist each submission before sending and resume only the same turn."""
        self.check_cancel()
        sessions = self.state["sessions"]
        work = self.cwd(role)
        if role not in sessions:
            work.mkdir(parents=True, exist_ok=True)
            sid = self.state.pop("pending_judge_id") if role == "judge" else str(uuid.uuid4())
            sessions[role] = {
                "id": sid, "role": role, "directory": str(work), "count": 0,
            }
        meta = sessions[role]
        position = len(self.state.get("messages", []))
        # An older private format confirmation is already in flight. Never resubmit it.
        if "position" in meta and type(meta["position"]) is not int:
            raise RecoveryRequired(f"{role} 原会话轮次格式不匹配，禁止重发")
        if meta.get("position") != position:
            meta.update(position=position, count=meta["count"] + 1)
            if role == "target":
                meta["can_reply"] = self.task.user is not None and meta["count"] <= self.task.max_user_replies
            self.checkpoint()
            try:
                await asyncio.to_thread(self.adapter.submit, meta, self.turn(role), text)
            except (ValueError, OSError, RuntimeError) as exc:
                raise RecoveryRequired(f"{role} 提交未确认，禁止重发") from exc
        elif (self.turn(role) / "prompt.txt").read_bytes() != text.encode("utf-8"):
            raise RecoveryRequired(f"{role} 原消息与本轮不符，禁止重发")

        event = await self.adapter.wait(meta, self.turn(role), self.check_cancel)
        if event.kind == "permission":
            # Do not include tool arguments in a report.
            name = event.text
            safe = isinstance(name, str) and re.fullmatch(r"[a-z][a-z0-9_-]{0,39}", name)
            label = f"（{name}）" if safe else ""
            raise RuntimeError(f"{role} 工具权限被拒绝{label}，禁止代批")
        if event.kind == "question" and role == "target" and meta["can_reply"]:
            self.state["pending_question"] = True
            return event.text
        if event.kind != "turn_end":
            raise RuntimeError(f"{role} 执行异常: {event.text}")
        return event.text

    async def stop(self):
        for role, meta in self.state["sessions"].items():
            if role in self.metrics["token_usage"] or role in self.result.get("export_errors", {}):
                continue
            folder = self.turn(role)
            try:
                await self.adapter.stop(meta, folder)
            except STAGE_ERRORS as exc:
                raise RecoveryRequired(f"无法确认停止: {role}") from exc
            try:
                exported = await asyncio.to_thread(self.adapter.export, meta, folder.parent)
                self.metrics["token_usage"][role] = exported.usage
                self.metrics["actual_models"][role] = list(exported.models)
            except STAGE_ERRORS as exc:
                self.result.setdefault("export_errors", {})[role] = str(exc)
            self.save(self.phase)

    def classify(self, exc, default):
        outcome = default
        message = str(exc) or type(exc).__name__
        if isinstance(exc, Cancelled):
            outcome = "CANCELLED"
        elif isinstance(exc, TimeoutError) and default == "EXECUTION_ERROR":
            outcome = "TIMEOUT"
        elif isinstance(exc, TimeoutError) and default == "EVALUATION_ERROR":
            scorer = "judge.py" if self.task.grading_mode == "script" else "Judge"
            message = str(exc) or f"{scorer} 评分超时"
        self.result.update(outcome=outcome, error={"phase": self.phase, "message": message})

    async def resume(self):
        """Run one scheduler lane, entering at the last durable phase."""
        if self.phase == "TERMINAL":
            return
        if self.phase == "PENDING":
            if (self.state["sessions"] or "judge_script_id" in self.state
                    or (self.path / "environment/prepare.json").exists()):
                raise RecoveryRequired("试次进度缺失，禁止重复执行")
            self.state.setdefault("started", time())
            self.checkpoint()
        elif not (self.path / "checkpoint.json").is_file():
            raise RecoveryRequired("缺少试次检查点，禁止重复执行")
        elif self.phase in ("EXECUTING", "EVALUATING", "COLLECTING", "PERSISTING"):
            if self.phase == "EVALUATING" and "judge_script_id" in self.state:
                # Even cancellation/expiry must not start cleanup under a live script.
                evaluator.confirm_judge_script(self)
            for role, meta in self.state["sessions"].items():
                if meta["role"] != role or meta["directory"] != str(self.cwd(role)):
                    raise RecoveryRequired("会话与工作目录不匹配")
                self.adapter.confirm(meta, self.turn(role))
        self.result.pop("recovery_reason", None)

        if self.phase in ("PENDING", "PREPARING", "EXECUTING", "COLLECTING"):
            if self.mode == "rejudge":
                await self.rejudge()
            else:
                await self.execute()
            if not self.result["outcome"]:
                self.save("EVALUATION_QUEUED")
                return  # Release the Target slot before queueing for scoring.
        elif self.phase in ("EVALUATION_QUEUED", "EVALUATING", "PERSISTING"):
            await self.evaluate()
        elif self.phase != "CLEANING":
            raise RecoveryRequired(f"无法识别的阶段 {self.phase}")
        await self.finish()

    async def execute(self):
        if self.phase in ("PENDING", "PREPARING"):
            try:
                if self.phase == "PENDING":
                    self.check_cancel()
                    self.cwd("target").mkdir(parents=True, exist_ok=True)
                await environment.script(self, "prepare")
            except STAGE_ERRORS as exc:
                self.classify(exc, "PREPARE_ERROR")
                return
        if self.phase != "COLLECTING":
            reason = await self.run_stage("target", dialogue.converse)
            self.result["stop_reason"] = reason or self.result["outcome"].lower()
            self.checkpoint()
            self.save("COLLECTING")
        await self.stop()
        if "target" in self.state["sessions"]:
            try:
                await asyncio.to_thread(evidence.archive, self)
            except STAGE_ERRORS as exc:
                if not self.result["outcome"]:
                    self.classify(exc, "EXECUTION_ERROR")

    async def rejudge(self):
        try:
            self.check_cancel()
            await asyncio.to_thread(evidence.reuse, Path(self.config["parent_job"]), self)
        except Cancelled as exc:
            self.classify(exc, "CANCELLED")
        except (KeyError, ValueError, FileNotFoundError) as exc:
            self.result.update(
                outcome="INSUFFICIENT_EVIDENCE", evidence_status="insufficient", reason=str(exc)
            )

    async def run_stage(self, role, action):
        """Both lanes use a single deadline across turns and restarts."""
        if role == "target":
            phase, timer, error = "EXECUTING", "deadline", "EXECUTION_ERROR"
            limit = self.config.get("target_timeout") or self.task.target_timeout
        else:
            phase, timer, error = "EVALUATING", "judge_deadline", "EVALUATION_ERROR"
            limit = self.config.get("judge_timeout") or self.task.judge_timeout
        if self.phase != phase:
            self.state.setdefault(timer, time() + limit)
            self.checkpoint()
            self.save(phase)
        remaining = self.state[timer] - time()
        try:
            self.check_cancel()
            if remaining <= 0:
                raise TimeoutError(f"{role} 阶段已超时")
            async with asyncio.timeout(remaining):
                return await action(self)
        except STAGE_ERRORS as exc:
            self.classify(exc, error)
        finally:
            self.metrics[f"{role}_duration_sec"] = max(0, time() - self.state[timer] + limit)

    async def evaluate(self):
        if self.phase != "PERSISTING":
            self.result["grading_mode"] = self.task.grading_mode
            await self.run_stage("judge", evaluator.evaluate)
            self.checkpoint()
            self.save("PERSISTING")
        await self.stop()

    async def finish(self):
        cleanup = self.mode == "full" and self.task.cleanup and self.cwd("target").exists()
        if cleanup or self.phase == "CLEANING":
            try:
                await environment.script(self, "cleanup")
                self.result["cleanup_status"] = "succeeded"
            except STAGE_ERRORS as exc:
                self.result.update(
                    cleanup_status="failed", cleanup_error=str(exc) or type(exc).__name__
                )
        else:
            self.result["cleanup_status"] = "skipped"
        self.metrics["total_duration_sec"] = max(0, time() - self.state.get("started", time()))
        self.save("TERMINAL")
