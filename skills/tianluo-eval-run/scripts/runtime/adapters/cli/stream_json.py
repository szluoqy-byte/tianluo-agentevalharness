"""CLI turn handling for the stream-json protocol."""

import os

from .. import Event, SessionExport
from . import CLIAdapter, events, host_path

BLOCKED_TOOLS = ("Agent", "Task", "AskUserQuestion", "SendMessage")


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
    message = event.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, list):
        yield from (part for part in content if isinstance(part, dict))


def result_event(path, sid, workspace, role, code, *, host):
    """Only a terminal result for this session is a turn, never tool progress."""

    def error(reason):
        return Event("error", reason)

    if not path.is_file():
        return error(f"{host} 未生成记录，退出码 {code}")
    result = None
    for row in events(path):
        if row.get("session_id") not in (None, sid):
            return error(f"{host} 返回了其他会话的记录")
        if row.get("type") == "system" and row.get("subtype") == "init":
            if row.get("cwd") and host_path(row["cwd"]).resolve() != workspace.resolve():
                return error(f"{host} 工作目录不匹配")
            if role == "user" and row.get("tools"):
                return error("模拟用户会话未禁用全部工具")
        if row.get("type") == "assistant":
            for part in blocks(row):
                if part.get("type") != "tool_use":
                    continue
                if role == "user":
                    return error("模拟用户不能调用工具")
                if part.get("name") in BLOCKED_TOOLS:
                    return error(f"{host} 请求了禁用的工具")
        if row.get("type") == "result":
            if (
                result is not None
                or row.get("session_id") != sid
                or row.get("parent_tool_use_id")
                or row.get("isSynthetic")
            ):
                return error(f"{host} 结果无法唯一归属")
            result = row
    if result and result.get("permission_denials"):
        denied = result["permission_denials"][0]
        tool = denied.get("tool_name") if isinstance(denied, dict) else None
        return Event("permission", tool.lower() if isinstance(tool, str) else "")
    if code or not result or result.get("is_error") or result.get("subtype") != "success":
        return error(f"{host} 未成功结束，退出码 {code}，请检查授权、模型与原生记录")
    if not isinstance(result.get("result"), str):
        return error(f"{host} 缺少最终回复")
    return Event("turn_end", result["result"])


class StreamJSONAdapter(CLIAdapter):
    extra_args = ()
    skill_path_receipt = True

    @classmethod
    def _loaded(cls, path, sid, name, expected):
        """Correlate a top-level Skill request with its receipt before the final answer."""
        calls = set()
        loaded = awaiting_path = False
        for row in events(path):
            if row.get("session_id") != sid or row.get("parent_tool_use_id"):
                continue
            kind = row.get("type")
            if kind == "result":
                break
            if kind == "assistant":
                awaiting_path = False
            for part in blocks(row):
                match kind, bool(row.get("isSynthetic")), part:
                    case "assistant", False, {"type": "tool_use", "name": "Skill", "id": str(key),
                                              "input": {"skill": skill}} if key and skill == name:
                        calls.add(key)
                    case "user", False, {"type": "tool_result", "tool_use_id": str(key)} if key in calls:
                        calls.remove(key)
                        receipt = row.get("tool_use_result", {})
                        if part.get("is_error") or not isinstance(receipt, dict):
                            continue
                        if cls.skill_path_receipt:
                            success = receipt.get("success") is True and receipt.get("commandName") == name
                        else:
                            success = (receipt.get("success", part.get("is_error") is False) is True
                                       and receipt.get("commandName", name) == name)
                        awaiting_path = success
                        loaded |= success
                    case "user", True, {"type": "text", "text": str(text)} if awaiting_path:
                        prefix = "Base directory for this skill: "
                        first = text.partition("\n")[0].rstrip("\r")
                        if first.startswith(prefix):
                            return host_path(first[len(prefix):]).resolve() == expected.resolve()
        return loaded and not cls.skill_path_receipt and (expected / "SKILL.md").is_file()

    def _role_env(self, role):
        env = os.environ.copy()
        for key in self.controller_env:
            env.pop(key, None)
        return env

    def _command(self, meta):
        command = [
            self.binary, "-p", "--verbose", "--output-format", "stream-json", *self.extra_args,
            "--session-id" if meta["count"] == 1 else self.resume_flag, meta["id"],
            "--permission-mode", "dontAsk",
        ]
        if self.model:
            command.extend(["--model", self.model])
        if meta["role"] == "user":
            command.extend(["--tools", "", "--strict-mcp-config", "--disable-slash-commands"])
        else:
            command.extend(["--disallowedTools", ",".join(BLOCKED_TOOLS)])
        return command

    def _result(self, path, meta, workspace, code):
        return result_event(path, meta["id"], workspace, meta["role"], code, host=self.type)

    @staticmethod
    def export(meta, dest):
        return session_export(sorted(dest.glob("turn-*/events.jsonl")), meta["id"])
