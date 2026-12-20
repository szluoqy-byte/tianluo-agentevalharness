"""Interpret native Claude Code stream-json. Never score task contents here."""

from ...core.store import decode
from ..base import Event, SessionExport, host_path


def events(path):
    with path.open(encoding="utf-8-sig") as stream:
        for line in stream:
            if line.strip():
                yield decode(line)


def _models(values):
    return [
        value.strip()
        for value in values
        if isinstance(value, str) and value.strip() not in ("", "<synthetic>")
    ]


def session_export(paths, sid):
    """Only a completed turn may fall back to the model from its init event."""
    totals = {}
    models = []
    for path in paths:
        initial = None
        completed = False
        observed = []
        for row in events(path):
            if (
                row.get("session_id") != sid
                or row.get("parent_tool_use_id")
                or row.get("isSynthetic")
            ):
                continue
            kind = row.get("type")
            if kind == "system" and row.get("subtype") == "init":
                initial = row.get("model")
            elif kind == "assistant" and isinstance(row.get("message"), dict):
                observed.append(row["message"].get("model"))
            elif kind == "result":
                completed = row.get("subtype") == "success" and not row.get("is_error")
                if isinstance(row.get("modelUsage"), dict):
                    observed.extend(row["modelUsage"])
                for key, value in (row.get("usage") or {}).items():
                    if key.endswith("_tokens") and type(value) is int:
                        totals[key] = totals.get(key, 0) + value
        models.extend(_models(observed) or (_models([initial]) if completed else []))
    return SessionExport(usage=totals, models=tuple(dict.fromkeys(models)))


def blocks(event):
    content = event.get("message", {}).get("content", [])
    if isinstance(content, list):
        yield from (part for part in content if isinstance(part, dict))


def result_event(path, sid, operation, workspace, role, code):
    """Only a terminal result for this session is a turn, never tool progress."""

    def error(reason):
        return Event("error", operation, reason)

    if not path.is_file():
        return error(f"Claude Code 未生成记录，退出码 {code}")
    result = None
    for row in events(path):
        if row.get("session_id") not in (None, sid):
            return error("Claude Code 返回了其他会话的记录")
        if row.get("type") == "system" and row.get("subtype") == "init":
            if row.get("cwd") and host_path(row["cwd"]).resolve() != workspace.resolve():
                return error("Claude Code 工作目录不匹配")
            if role == "user" and row.get("tools"):
                return error("模拟用户会话未禁用全部工具")
        if row.get("type") == "assistant":
            for part in blocks(row):
                if part.get("type") != "tool_use":
                    continue
                if role == "user":
                    return error("模拟用户不能调用工具")
                if part.get("name") in {"AskUserQuestion", "Task", "Agent"}:
                    return error("Claude Code 请求了禁用的工具")
        if row.get("type") == "result":
            if result is not None or row.get("session_id") != sid:
                return error("Claude Code 结果无法唯一归属")
            result = row
    if result and result.get("permission_denials"):
        denied = result["permission_denials"][0]
        tool = denied.get("tool_name") if isinstance(denied, dict) else None
        return Event("permission", operation, tool.lower() if isinstance(tool, str) else "")
    if code or not result or result.get("is_error") or result.get("subtype") != "success":
        return error(f"Claude Code 未成功结束，退出码 {code}，请检查授权、模型与原生记录")
    if not isinstance(result.get("result"), str):
        return error("Claude Code 缺少最终回复")
    return Event("turn_end", operation, result["result"])


def loaded(path, sid, name, expected):
    """Match a top-level Skill call, its successful receipt, and the injected skill path."""
    requests = set()
    launched = False
    for row in events(path):
        if row.get("session_id") != sid or row.get("parent_tool_use_id"):
            continue
        if row.get("type") == "assistant":
            launched = False
            for part in blocks(row):
                if (
                    part.get("type") == "tool_use"
                    and part.get("name") == "Skill"
                    and part.get("input", {}).get("skill") == name
                    and part.get("id")
                ):
                    requests.add(part["id"])
        if row.get("type") != "user":
            continue
        for part in blocks(row):
            if part.get("type") == "tool_result" and part.get("tool_use_id") in requests:
                receipt = row.get("tool_use_result") or {}
                launched = (
                    not part.get("is_error")
                    and isinstance(receipt, dict)
                    and receipt.get("success") is True
                    and receipt.get("commandName") == name
                )
            if launched and row.get("isSynthetic") and part.get("type") == "text":
                first = part.get("text", "").partition("\n")[0].rstrip("\r")
                prefix = "Base directory for this skill: "
                if first.startswith(prefix):
                    return host_path(first[len(prefix) :]).resolve() == expected.resolve()
    return False
