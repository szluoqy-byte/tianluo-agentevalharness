"""Keep all control instructions in the separate simulator session."""

import json
from time import monotonic

from .store import prompt


def decide(raw: str, definition: str):
    """Keep the control word and any private authorization out of the public reply."""
    lines = raw.strip().splitlines()
    if not lines:
        raise ValueError("模拟用户未给出答复")
    command, *body = lines[0].split(maxsplit=1)
    text = body[0].strip() if body else ""
    if command == "stop" and len(lines) == 1 and not text:
        return None
    if command == "reply" and len(lines) == 1 and text:
        return text
    if command == "correct" and len(lines) == 2 and lines[1].strip():
        if not text or text not in definition:
            raise ValueError("主动纠正缺少 user.md 授权原文")
        return lines[1].strip()
    raise ValueError("模拟用户须返回 reply 答复、stop 或附授权的 correct")


async def converse(trial):
    """One Target, zero or one simulator. No permission event ever goes to the model."""
    instruction = trial.task.instruction
    definition = trial.task.user
    state = trial.state
    history = state.setdefault("messages", [])
    replies = sum(m["role"] == "user" for m in history[1:])

    def record(role, kind, text):
        history.append({"seq": len(history) + 1, "role": role, "kind": kind, "text": text})

    if not history:
        record("user", "initial", instruction)
    while True:
        if history[-1]["role"] == "user":
            record("target", "text", await trial.ask("target", history[-1]["text"]))
            trial.checkpoint()
        if definition is None:
            return "single_turn"
        if replies >= trial.task.max_user_replies:
            return "reply_limit"
        payload = {"messages": history[-2:]}
        policy = ""
        if not replies:
            payload["user_definition"] = definition
            policy = prompt("user") + "\n"
        start = monotonic()
        try:
            raw = await trial.ask("user", "TL_USER\n" + policy + json.dumps(payload, ensure_ascii=False))
            answer = decide(raw, definition)
        finally:
            trial.metrics["user_duration_sec"] = (
                trial.metrics.get("user_duration_sec", 0) + monotonic() - start
            )
        if answer is None:
            return "user_stop"
        record("user", "text", answer)
        replies += 1
        trial.checkpoint()
