"""Archive immutable Target evidence independently of the evaluator."""

from pathlib import Path

from .store import copy_files, is_link, read, write


def archive(t):
    target = t.path / "target"
    target.mkdir(exist_ok=True)
    session = t.state["sessions"]["target"]
    sid = session.get("native_id", session["id"])
    skipped = copy_files(t.cwd("target"), target / "artifacts", artifacts=True)
    relative = target.relative_to(t.job).as_posix()
    state = t.state
    reason = t.result.get("stop_reason", "error")
    messages = state.get("messages", [])
    replies = sum(m["role"] == "user" for m in messages[1:])
    last = next((m["text"] for m in reversed(messages) if m["role"] == "target"), None)
    write(
        target / "response.json",
        {"session_id": sid, "text": last, "status": reason},
    )
    instruction = target / "instruction.md"
    if is_link(instruction):
        raise ValueError("指令归档路径不能是链接")
    instruction.write_text(t.task.instruction, encoding="utf-8", newline="")
    records = [
        {"path": p.relative_to(t.job).as_posix(), "format": p.suffix.lstrip(".") or "native"}
        for p in sorted((target / "session").rglob("*"))
        if p.is_file() and p.name in {"session.json", "events.jsonl"}
    ]
    unavailable = [{"item": name, "reason": "未归档链接、特殊文件或内部目录"} for name in skipped]
    if not records:
        unavailable.append(
            {
                "item": "session",
                "reason": t.result.get("export_errors", {}).get("target", "没有可用原生记录"),
            }
        )
    evidence = {
        "runtime_type": t.adapter.type,
        "session_id": sid,
        "response_path": f"{relative}/response.json",
        "artifacts_path": f"{relative}/artifacts",
        "session_records": records,
        "unavailable": unavailable,
        "ready": not t.result["outcome"],
    }
    if t.task.user is not None:
        write(
            target / "conversation.json",
            {
                "messages": messages,
                "reply_count": replies,
                "stop_reason": reason,
            },
        )
        evidence["conversation_path"] = f"{relative}/conversation.json"
    write(target / "evidence.json", evidence)
    t.result.update(
        evidence_path=f"{relative}/evidence.json",
        reply_count=replies,
    )


def reuse(parent: Path, t):
    original = parent / t.path.relative_to(t.job)
    source = original / "target"
    result = read(original / "result.json")
    if (
        result["job_id"] != parent.name or result["task_id"] != t.task.task_id
        or result["trial_id"] != t.id or result["repeat_index"] != t.result["repeat_index"]
    ):
        raise ValueError("原始结果与 Job、任务或试次不匹配")
    if result["phase"] != "TERMINAL" or result["outcome"] not in (
        "COMPLETED",
        "INSUFFICIENT_EVIDENCE",
        "EVALUATION_ERROR",
    ):
        raise ValueError("原执行未产生可评估的终态证据")
    index = read(source / "evidence.json")
    base = source.relative_to(parent).as_posix()
    if (index["ready"] is not True or result["evidence_path"] != f"{base}/evidence.json"
            or index["response_path"] != f"{base}/response.json"
            or index["artifacts_path"] != f"{base}/artifacts"):
        raise ValueError("Target 证据不完整或与原试次不符")
    response = read(source / "response.json")
    if (
        not index.get("session_id") or response.get("session_id") != index["session_id"]
        or not isinstance(response.get("text"), str) or response.get("status") != result["stop_reason"]
    ):
        raise ValueError("原回复缺失或与证据会话不符")
    if not (source / "artifacts").is_dir():
        raise ValueError("原交付物目录已丢失")
    instruction = source / "instruction.md"
    if is_link(instruction) or not (request := instruction.read_bytes().decode("utf-8")).strip():
        raise ValueError("原始指令缺失")
    if result["stop_reason"] != "single_turn" or "conversation_path" in index:
        conversation = read(source / "conversation.json")
        turns = conversation["messages"]
        count = conversation["reply_count"]
        if (index.get("conversation_path") != f"{base}/conversation.json"
                or type(count) is not int or count < 0 or count != result["reply_count"]
                or not isinstance(turns, list) or len(turns) != 2 + 2 * count
                or any(not isinstance(m, dict) or m.get("role") != ("user", "target")[i % 2]
                       or not isinstance(m.get("text"), str) for i, m in enumerate(turns))
                or turns[0]["text"] != request or turns[-1]["text"] != response["text"]
                or conversation["stop_reason"] != result["stop_reason"]):
            raise ValueError("公开对话与原始指令、回复或补答记录不符")
    if copy_files(source, t.path / "target"):
        raise ValueError("原始证据包含无法归档的文件")
    t.result.update(
        evidence_path=(t.path / "target/evidence.json").relative_to(t.job).as_posix(),
        reply_count=result.get("reply_count", 0),
        stop_reason=result.get("stop_reason"),
    )
