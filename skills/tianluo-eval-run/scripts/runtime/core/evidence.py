"""Archive immutable Target evidence independently of the evaluator."""

from pathlib import Path

from .store import copy_files, read, write


def archive(t):
    target = t.path / "target"
    target.mkdir(exist_ok=True)
    sid = t.state["sessions"]["target"]
    skipped = copy_files(t.cwd("target"), target / "artifacts", artifacts=True)
    relative = target.relative_to(t.job).as_posix()
    state = t.state
    reason = state.get("stop_reason", "error")
    write(
        target / "response.json",
        {"session_id": sid, "text": state.get("last_text"), "status": reason},
    )
    write(target / "instruction.json", {"text": t.instruction})
    records = [
        {"path": p.relative_to(t.job).as_posix(), "format": p.suffix.lstrip(".") or "native"}
        for p in sorted((target / "session").rglob("*"))
        if p.is_file()
    ]
    unavailable = [{"item": name, "reason": "未归档链接、特殊文件或内部目录"} for name in skipped]
    if not records:
        unavailable.append(
            {
                "item": "session",
                "reason": state.get("export_errors", {}).get("target", "没有可用原生记录"),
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
    if (t.task.path / "user.md").is_file():
        write(
            target / "conversation.json",
            {
                "messages": state.get("messages", []),
                "reply_count": state.get("replies", 0),
                "stop_reason": reason,
            },
        )
        evidence["conversation_path"] = f"{relative}/conversation.json"
    write(target / "evidence.json", evidence)
    t.result.update(
        evidence_path=f"{relative}/evidence.json",
        reply_count=state.get("replies", 0),
        stop_reason=reason,
    )


def reuse(parent: Path, t):
    original = parent / t.path.relative_to(t.job)
    source = original / "target"
    result = read(original / "result.json")
    if result["phase"] != "TERMINAL" or result["outcome"] not in (
        "COMPLETED",
        "INSUFFICIENT_EVIDENCE",
        "EVALUATION_ERROR",
    ):
        raise ValueError("原执行未产生可评估的终态证据")
    index = read(source / "evidence.json")
    if not index.get("ready", True):
        raise ValueError("Target 证据尚未完整提交")
    read(source / "response.json")
    if index.get("conversation_path"):
        read(source / "conversation.json")
    if not (source / "artifacts").is_dir():
        raise ValueError("原交付物目录已丢失")
    t.instruction = read(source / "instruction.json")["text"]
    if copy_files(source, t.path / "target"):
        raise ValueError("原始证据包含无法归档的文件")
    t.result.update(
        evidence_path=(t.path / "target/evidence.json").relative_to(t.job).as_posix(),
        reply_count=result.get("reply_count", 0),
        stop_reason=result.get("stop_reason"),
    )
