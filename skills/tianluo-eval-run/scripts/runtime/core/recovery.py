"""Reconcile durable operation intents with the original runtime before resuming."""

from .store import read


class RecoveryRequired(Exception):
    """The worker must pause instead of guessing about external effects."""


async def reconcile(trial):
    state = trial.state
    phase = trial.phase
    sessions = state["sessions"]
    adapter = trial.adapter

    if script := state.get("environment"):
        marker = trial.path / "environment" / f"{script}.json"
        if script not in ("prepare", "cleanup") or not marker.is_file():
            raise RecoveryRequired("环境脚本中断，须先核实副作用")
        read(marker)["exit_code"]
        del state["environment"]
        trial.checkpoint()

    if phase == "COLLECTING":
        state.setdefault("stop_reason", trial.result.get("stop_reason", "interrupted"))
    if phase not in ("EXECUTING", "EVALUATING"):
        return
    timer = "deadline" if phase == "EXECUTING" else "judge_deadline"
    if timer not in state or "sent" not in state:
        raise RecoveryRequired("缺少可恢复的提交记录或截止时间，请核实原会话")

    pending = state.get("operation")
    if pending:
        role = pending["role"]
        op = pending["id"]
        if pending["kind"] == "create":
            lookup = getattr(adapter, "find_session", None)
            sid = await lookup(role, trial.cwd(role), op) if lookup else None
            if not sid or sid in sessions.values():
                raise RecoveryRequired(f"{role} 无法唯一匹配原会话，禁止重复创建")
            sessions[role] = sid
            trial.acknowledged()
        elif pending["kind"] == "answer":
            # Absence from the pending queue doesn't prove the submitted answers were accepted.
            if not (trial.job / "cancel.json").exists():
                raise RecoveryRequired(f"原生问答 {pending['event_id']} 无回执，须核实或取消")
            state["unconfirmed_answer"] = state.pop("operation")
            trial.checkpoint()
        elif pending["kind"] != "submit":
            raise RecoveryRequired("未知操作，禁止重放")

    # Rebind poll() to the last specific message, never to a stale earlier turn.
    receipts = state.get("submissions", {}).copy()
    if pending and pending["kind"] == "submit":
        receipts[pending["role"]] = pending["id"]
    restore = getattr(adapter, "restore_submission", None)
    for role, op in receipts.items():
        if role in state["stopped"]:
            continue
        if not restore or not await restore(sessions[role], trial.cwd(role), op):
            raise RecoveryRequired(f"{role} 原消息无法确认，未重复发送")
    if pending and pending["kind"] == "submit":
        trial.acknowledged()
