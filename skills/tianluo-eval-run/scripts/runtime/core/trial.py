"""Durable state transitions for one execution. Only the scheduler owns a Trial."""

import asyncio
import re
import uuid
from pathlib import Path
from time import time

from ..adapters.base import SessionExport
from . import dialogue, environment, evaluator, evidence
from .recovery import RecoveryRequired, reconcile
from .store import copy_files, now, read, write


class Cancelled(Exception):
    pass


# Unknown implementation errors are handled by the scheduler's recovery barrier.
STAGE_ERRORS = (OSError, ValueError, LookupError, RuntimeError, Cancelled)


class Trial:
    io = staticmethod(asyncio.to_thread)

    def __init__(self, job, task, repeat, config, adapter):
        self.job, self.task, self.config = job, task, config
        self.mode, self.adapter = config["mode"], adapter
        self.id = f"trial-{repeat:03d}"
        self.path = job / "trials" / task.task_id / self.id
        self.path.mkdir(parents=True, exist_ok=True)
        self.state = self._get(
            "checkpoint", {"sessions": {}, "stopped": [], "seen": {}, "sent": {}}
        )
        self.metrics = self._get(
            "metrics",
            {
                "target_duration_sec": None,
                "judge_duration_sec": None,
                "user_duration_sec": None,
                "total_duration_sec": None,
                "token_usage": {},
                "actual_models": {},
            },
        )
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
            },
        )
        self.instruction = (task.path / "instruction.md").read_bytes().decode("utf-8-sig")
        if self.mode == "rejudge" and (self.path / "target/instruction.json").exists():
            self.instruction = read(self.path / "target/instruction.json")["text"]

    def _get(self, name, default):
        file = self.path / f"{name}.json"
        return read(file) if file.exists() else default

    @property
    def phase(self):
        return self.result["phase"]

    def cwd(self, role):
        return self.path / {"target": "work", "user": "user/work", "judge": "judge"}[role]

    def checkpoint(self):
        write(self.path / "checkpoint.json", self.state)

    def save(self, phase):
        self.result.update(phase=phase, updated_at=now())
        write(self.path / "metrics.json", self.metrics)
        write(self.path / "result.json", self.result)

    def check_cancel(self):
        if (self.job / "cancel.json").exists():
            raise Cancelled("用户已请求取消")

    def intent(self, role, kind, **extra):
        self.check_cancel()
        op_id = uuid.uuid4().hex
        self.state["operation"] = dict(id=op_id, role=role, kind=kind, **extra)
        self.checkpoint()
        return op_id

    def acknowledged(self):
        op = self.state.pop("operation")
        self.state["last_ack"] = op["id"]
        if op["kind"] != "create":
            self.state["sent"][op["role"]] = op["turn"]
        if op["kind"] == "submit":
            self.state.setdefault("submissions", {})[op["role"]] = op["id"]
        self.checkpoint()

    async def open_session(self, role):
        if role in self.state["sessions"]:
            return
        self.cwd(role).mkdir(parents=True, exist_ok=True)
        op = self.intent(role, "create")
        sid = await self.adapter.create_session(role, self.cwd(role), op)
        if not sid or sid in self.state["sessions"].values():
            raise RuntimeError("无法确认会话独立性")
        self.state["sessions"][role] = sid
        self.acknowledged()

    async def send(self, role, text, event=None):
        # The same history position is replayed locally only, never as a second API call.
        turn = len(self.state.get("messages", []))
        if self.state.setdefault("sent", {}).get(role) == turn:
            return
        if event and not self.adapter.spec.native_questions:
            raise ValueError("当前运行态不支持原生问答，无法回填")
        op = self.intent(
            role,
            "answer" if event else "submit",
            turn=turn,
            event_id=event.id if event else None,
            body=text,
        )
        sid = self.state["sessions"][role]
        if event:
            await self.adapter.respond(sid, self.cwd(role), event, text, op)
        else:
            await self.adapter.submit(sid, self.cwd(role), text, op)
        self.acknowledged()

    async def receive(self, role):
        sid = self.state["sessions"][role]
        seen = self.state["seen"].setdefault(role, [])
        # Back off within one turn and reset on the next exchange.
        delay = 0.15
        while True:
            self.check_cancel()
            event = await self.adapter.poll(sid, self.cwd(role))
            if not event or event.id in seen:
                await asyncio.sleep(delay)
                delay = min(1.0, delay * 2)
                continue
            if event.kind == "permission":
                # Reports may be shared. Include a permission name, never the command or its arguments.
                name = event.text
                label = (
                    f"（{name}）"
                    if isinstance(name, str) and re.fullmatch(r"[a-z][a-z0-9_-]{0,39}", name)
                    else ""
                )
                raise RuntimeError(f"{role} 等待平台权限{label}，禁止代批")
            if event.kind not in ("question", "turn_end"):
                raise RuntimeError(f"{role} 执行异常: {event.text}")
            if event.kind == "question" and not self.adapter.spec.native_questions:
                raise RuntimeError("适配器未声明原生问答能力却返回了问题事件")
            seen.append(event.id)
            return event

    async def stop(self):
        """Retain the environment if we cannot prove all session activity stopped."""
        uncertain = []
        for role, sid in self.state["sessions"].items():
            if role in self.state["stopped"]:
                continue
            try:
                async with asyncio.timeout(30):
                    if not await self.adapter.stop(sid, self.cwd(role)):
                        uncertain.append(role)
                        continue
            except STAGE_ERRORS:
                uncertain.append(role)
                continue
            try:
                dest = self.path / role / "session"
                dest.mkdir(parents=True, exist_ok=True)
                async with asyncio.timeout(30):
                    exported = await self.adapter.export(sid, self.cwd(role), dest)
                if not isinstance(exported, SessionExport):
                    raise ValueError("Adapter.export 必须返回 SessionExport")
                self.metrics["token_usage"][role] = exported.usage
                self.metrics.setdefault("actual_models", {})[role] = list(exported.models)
            except STAGE_ERRORS as exc:
                self.state.setdefault("export_errors", {})[role] = str(exc)
                self.result["export_errors"] = self.state["export_errors"]
            else:
                # A resumed worker skips stopped sessions. Save metrics before that checkpoint.
                write(self.path / "metrics.json", self.metrics)
            self.state["stopped"].append(role)
            self.checkpoint()
        if self.state.get("operation", {}).get("kind") == "create":
            uncertain.append("会话创建结果未知")
        if uncertain:
            raise RecoveryRequired(f"无法确认停止: {', '.join(uncertain)}")

    def classify(self, exc, default):
        if self.state.get("operation"):
            raise RecoveryRequired("调用结果未知，恢复时先核对原会话和提交记录") from exc
        outcome = default
        if isinstance(exc, Cancelled):
            outcome = "CANCELLED"
        elif isinstance(exc, TimeoutError) and default == "EXECUTION_ERROR":
            outcome = "TIMEOUT"
        self.result.update(
            outcome=outcome, error={"phase": self.phase, "message": str(exc) or type(exc).__name__}
        )

    async def execute(self, prepared=False):
        self.state.setdefault("started", time())
        self.checkpoint()
        try:
            self.check_cancel()
            self.save("PREPARING")
            self.cwd("target").mkdir(exist_ok=True)
            if not prepared:
                await environment.script(self, "prepare")
        except STAGE_ERRORS as exc:
            self.classify(exc, "PREPARE_ERROR")
            await self.finish()
            return
        self.state["deadline"] = time() + (
            self.config.get("target_timeout") or self.task.target_timeout
        )
        self.checkpoint()
        self.save("EXECUTING")
        await self.run_target()

    async def run_target(self):
        limit = self.config.get("target_timeout") or self.task.target_timeout
        remaining = self.state["deadline"] - time()
        try:
            self.check_cancel()
            if remaining <= 0:
                raise TimeoutError("执行阶段已超时")
            async with asyncio.timeout(remaining):
                self.state["stop_reason"] = await dialogue.converse(self)
        except STAGE_ERRORS as exc:
            self.classify(exc, "EXECUTION_ERROR")
            self.state["stop_reason"] = self.result["outcome"].lower()
        self.metrics["target_duration_sec"] = max(0, time() - self.state["deadline"] + limit)
        self.result["stop_reason"] = self.state["stop_reason"]
        self.save("COLLECTING")
        self.checkpoint()
        await self.collect()

    async def collect(self):
        await self.stop()
        if "target" in self.state["sessions"]:
            try:
                await self.io(evidence.archive, self)
            except STAGE_ERRORS as exc:
                if not self.result["outcome"]:
                    self.classify(exc, "EXECUTION_ERROR")
        if self.result["outcome"]:
            await self.finish()
        else:
            self.save("EVALUATION_QUEUED")

    async def rejudge(self):
        self.state["started"] = time()
        self.checkpoint()
        try:
            self.check_cancel()
            await self.io(evidence.reuse, Path(self.config["parent_job"]), self)
            self.save("EVALUATION_QUEUED")
        except Cancelled as exc:
            self.classify(exc, "CANCELLED")
            await self.finish()
        except (KeyError, ValueError, FileNotFoundError) as exc:
            self.result.update(
                outcome="INSUFFICIENT_EVIDENCE", evidence_status="insufficient", reason=str(exc)
            )
            await self.finish()

    async def evaluate(self):
        limit = self.config.get("judge_timeout") or self.task.judge_timeout
        if self.phase != "EVALUATING":
            self.state.setdefault("judge_deadline", time() + limit)
            self.checkpoint()
            self.save("EVALUATING")
        remaining = self.state["judge_deadline"] - time()
        try:
            self.check_cancel()
            if remaining <= 0:
                raise TimeoutError("评估阶段已超时")
            async with asyncio.timeout(remaining):
                await evaluator.judge(self)
        except STAGE_ERRORS as exc:
            self.classify(exc, "EVALUATION_ERROR")
        self.metrics["judge_duration_sec"] = max(0, time() - self.state["judge_deadline"] + limit)
        self.save("PERSISTING")
        await self.persist()

    async def persist(self):
        await self.stop()
        output = self.cwd("judge") / "output"
        try:
            if output.exists():
                await self.io(copy_files, output, self.path / "verifier")
            if not self.result["outcome"]:
                self.result.update(evaluator.validate(self.path / "verifier", self.mode))
        except (ValueError, OSError) as exc:
            self.classify(exc, "EVALUATION_ERROR")
        await self.finish()

    async def finish(self):
        self.save("CLEANING")
        cleanup = self.mode == "full" and self.task.cleanup and self.cwd("target").exists()
        if cleanup:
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

    async def resume(self):
        """Never reissue an unconfirmed submission or repeat a business script."""
        if self.phase == "TERMINAL":
            return
        if self.phase not in ("PENDING", "EVALUATION_QUEUED"):
            await reconcile(self)
        self.result.pop("recovery_reason", None)
        if self.phase == "CLEANING":
            marker = self.path / "environment/cleanup.json"
            if marker.exists():
                ok = read(marker)["exit_code"] == 0
                self.result["cleanup_status"] = "succeeded" if ok else "failed"
                self.save("TERMINAL")
            else:
                await self.finish()
        elif self.phase == "PERSISTING":
            await self.persist()
        elif self.phase == "COLLECTING":
            await self.collect()
        elif self.phase in ("EVALUATION_QUEUED", "EVALUATING"):
            await self.evaluate()
        elif self.phase == "EXECUTING":
            await self.run_target()
        elif self.phase == "PREPARING":
            log = self.path / "environment/prepare.json"
            if log.exists() and read(log)["exit_code"] != 0:
                self.classify(RuntimeError("准备脚本已失败"), "PREPARE_ERROR")
                await self.finish()
            else:
                await self.execute(prepared=log.exists())
        elif self.phase == "PENDING":
            if self.mode == "rejudge":
                await self.rejudge()
            else:
                await self.execute()
        else:
            raise RecoveryRequired(f"无法识别的阶段 {self.phase}")
