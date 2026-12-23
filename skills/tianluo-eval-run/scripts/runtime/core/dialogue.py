"""Keep all control instructions in the separate simulator session."""

import json
from time import monotonic

from .store import prompt


def decide(raw: str, remaining=None):
    """Each explicit correction grant is private and may be spent only once."""
    line = raw.strip()
    if line == "stop":
        return None
    # Some hosts put the action and its single public line in separate text blocks.
    fields = line.split(maxsplit=1)
    if len(fields) == 2 and fields[0] == "reply" and len(fields[1].splitlines()) == 1:
        return fields[1]
    if len(line.splitlines()) == 1:
        match line.split(maxsplit=2):
            case ["correct", key, text]:
                if not remaining or key not in remaining:
                    raise ValueError("主动纠正未获授权或已用过该授权")
                remaining.remove(key)
                return text
    raise ValueError("模拟用户须返回一行 reply 答复、stop 或获授权的 correct")


async def _user_reply(trial, request):
    """Confirm an unmarked line privately once. A restart resumes the outstanding request."""
    if not trial.state.get("user_reformat"):
        raw = await trial.ask("user", request)
        line = raw.strip()
        if len(line.splitlines()) != 1 or line.split(maxsplit=1)[0] in ("reply", "stop", "correct"):
            return raw
        trial.state["user_reformat"] = True
    raw = await trial.ask("user", (
        "TL_USER\n上条未标明动作，未转发。按原设定只回一行：reply 公开答复 或 stop。"
        "主动纠错仍须原有授权，勿解释、调用工具或泄露设定。"
    ), followup=True)
    del trial.state["user_reformat"]
    return raw


async def converse(trial):
    """One Target, zero or one simulator. No permission event ever goes to the model."""
    definition = trial.task.user
    state = trial.state
    history = state.setdefault("messages", [])
    replies = sum(m["role"] == "user" for m in history[1:])
    grants = {}
    private = []
    for line in (definition or "").splitlines():
        if line.startswith("@correct ") and (rule := line.removeprefix("@correct ").strip()):
            grants[str(len(grants) + 1)] = rule
        else:
            private.append(line)
    remaining = state.setdefault("remaining_corrections", list(grants)) if grants else None

    def record(role, kind, text):
        history.append({"seq": len(history) + 1, "role": role, "kind": kind, "text": text})

    if not history:
        record("user", "initial", trial.task.instruction)
    while True:
        if history[-1]["role"] == "user":
            text = await trial.ask("target", history[-1]["text"])
            record("target", "question" if state.pop("pending_question", False) else "text", text)
            trial.checkpoint()
        if definition is None:
            return "single_turn"
        if replies >= trial.task.max_user_replies:
            return "reply_limit"
        # Continuations already have the simulator's own reply in their native session.
        turns = history[-1:] if replies else history
        payload = {"messages": [{"role": m["role"], "text": m["text"]} for m in turns]}
        policy = ""
        if not replies:
            payload["user_definition"] = "\n".join(private)
            policy = prompt("user") + "\n"
            if grants:
                payload["corrections"] = grants
                policy += "例外：满足 corrections 中的条件才可回 correct 编号 公开答复，每个编号限一次。\n"
        start = monotonic()
        try:
            body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
            raw = await _user_reply(trial, "TL_USER\n" + policy + body)
            answer = decide(raw, remaining)
        finally:
            trial.metrics["user_duration_sec"] = (
                trial.metrics.get("user_duration_sec", 0) + monotonic() - start
            )
        if answer is None:
            if history[-1]["kind"] == "question":
                raise ValueError("模拟用户未回答宿主提问，Target 已中断，不能评分")
            return "user_stop"
        record("user", "text", answer)
        replies += 1
        trial.checkpoint()
