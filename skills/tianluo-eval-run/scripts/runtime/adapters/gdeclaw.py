"""本机 GDEClaw

使用完整 Job。先启动服务，显式设置 TL_GDECLAW_URL，例如 http://127.0.0.1:8088/api。仅允许回环地址，不要把令牌写入 URL。
GDECLAW_HOME 指向包含 workspaces/default 的主目录，默认按本机配置或 ~/.gdeclaw 查找。
通过环境提供 TL_GDECLAW_TOKEN，或用能导入 gdeclaw 包的 Python 读取已登录的 OAuth 会话。
各角色独立聊天，共享工作区。不要同时运行其他 Job 或日常会话。Target 的文件目录由提示指定，工具隔离须由服务端保证。
追问走原会话的文字消息。遇到 ask_user_question 时，核实本轮弹框、中断回执及历史中的原问题后转为文字续聊。
不能核实或已超时则报异常，不计分。若服务不实时写入 trajectory，建议在评测环境禁用该弹框工具。
Run 拒收模拟用户调用工具后的答复，无法撤销操作。Judge 以唯一名称临时发布快照并更新 skill.json，核对调用及回执后清理。
恢复时保留原服务、认证方式和工作区。按每轮 task.json 查任务标识，events.jsonl 查终态，模型与用量来自聊天历史。
"""

import asyncio
import json
import os
import re
import shutil
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from ..core.store import RecoveryRequired, is_link, read, write, writer
from . import Adapter, Event, SessionExport

BASE = "TL_GDECLAW_URL"
TOKEN = "TL_GDECLAW_TOKEN"
_POLL_INTERVAL = 1.0
_TERMINAL = {"finished", "failed", "error", "cancelled", "canceled", "stopped", "timeout"}
_POPUP = "ask_user_question"
_POPUP_ERROR = "无法核实 GDEClaw 的 ask_user_question 原问题和中断回执，请检查本轮轨迹与聊天历史"


def _workspace_root():
    home = os.getenv("GDECLAW_HOME")
    if not home:
        try:
            from gdeclaw.utils.paths import gdeclaw_home
        except ImportError:
            home = Path.home() / ".gdeclaw"
        else:
            home = gdeclaw_home()
    root = Path(home).expanduser().resolve() / "workspaces" / "default"
    if not root.is_dir() or is_link(root.parent) or is_link(root) or is_link(root / "skills"):
        raise ValueError("请用 GDECLAW_HOME 指定本机 GDEClaw 的已有工作区根目录")
    return root


def _local_token():
    try:
        from gdeclaw.domain.oauth.session import load_oauth2_user
    except ImportError:
        return None
    user = load_oauth2_user()
    return user.get("access_token") if isinstance(user, dict) else None


def _session_id(meta):
    return f"tianluo-{meta['role']}-{meta['id']}"


def _identifier(value):
    if not isinstance(value, (int, str)) or not re.fullmatch(r"[a-zA-Z0-9_-]+", str(value)):
        raise ValueError("GDEClaw 返回了无效的任务或会话标识")
    return str(value)


def _extract_reply(result):
    # A task can contain assistant progress before the final tool result.
    for item in reversed(result.get("output") or []):
        if (isinstance(item, dict) and item.get("type") == "message"
                and item.get("role") == "assistant" and item.get("status") == "completed"):
            text = [b["text"] for b in item.get("content") or []
                    if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)]
            if text:
                return "\n".join(text)
    return None


def _calls(messages):
    # Console records plugin calls separately. Native messages can contain tool blocks.
    for item in messages or []:
        if not isinstance(item, dict):
            continue
        kind = item.get("type")
        if kind in ("plugin_call", "plugin_call_output"):
            for block in item.get("content") or [None]:
                data = block.get("data") if isinstance(block, dict) else None
                yield kind, data if isinstance(data, dict) else item
        elif kind in ("tool_call", "tool_result"):
            yield kind, item
        else:
            for block in item.get("content") or []:
                if isinstance(block, dict) and block.get("type") in ("tool_call", "tool_result"):
                    yield block["type"], block


def _question_text(args):
    """Expose only the displayed question and options. Never pick a suggested/default value."""
    if isinstance(args, str):
        args = json.loads(args)
    lines = []
    for question in args.get("questions") or [args]:
        title = question["title"]
        options = [option["text"] for option in question.get("options") or []]
        if not isinstance(title, str) or not title.strip() or any(not value for value in options):
            raise ValueError(_POPUP_ERROR)
        lines.append(title + (" " + " / ".join(options) if options else ""))
    return "\n".join(lines)


def _popup_state(path, meta):
    """Read only the session's own top-level turn. A queued call or approval is not a question."""
    sid = _session_id(meta)
    turn, trace, call, state = 0, None, None, None
    with path.open("rb") as stream:
        for line in stream:
            if not line.endswith(b"\n"):  # The service may still be writing this record.
                break
            if b"trace.started" not in line and b"ask_user_question" not in line:
                continue
            event = json.loads(line)
            kind, data = event["type"], event.get("data") or {}
            if kind == "trace.started" and event.get("session") == sid and event.get("agent") == "default":
                turn += 1
                trace = event["trace"]
                call = state = None
            if (turn != meta["count"] or not trace or event.get("trace") != trace
                    or data.get("tool_name") != _POPUP or data.get("session_id") != sid
                    or data.get("root_session_id") != sid or data.get("agent_id") != "default"):
                continue
            if kind == "tool.started":
                call, state = _identifier(data["tool_call_id"]), "waiting"
            elif kind in ("tool.completed", "tool.cancelled", "tool.error") and call == data.get("tool_call_id"):
                state = "interrupted" if kind == "tool.cancelled" and data.get("state") == "interrupted" else "closed"
    return call, state


class GDEClawAdapter(Adapter):
    type = "gdeclaw"
    private_dir = ".gdeclaw"
    signals = ("TL_GDECLAW_URL",)
    secrets = ("TL_GDECLAW_TOKEN",)
    serial = True
    configured_model = None

    @classmethod
    def connect(cls, workspace):
        return cls(os.getenv(BASE, ""))

    def __init__(self, base_url):
        url = urlsplit(base_url.rstrip("/"))
        if (url.scheme not in ("http", "https") or url.hostname not in ("127.0.0.1", "::1", "localhost")
                or url.username is not None or url.query or url.fragment):
            raise ValueError("TL_GDECLAW_URL 须为本机服务地址，例如 http://127.0.0.1:8088/api")
        self.url = url
        self.root = _workspace_root()
        self.token_mode = "header" if os.getenv(TOKEN) else "session"
        info = self._request("/version")
        version = info.get("version") if isinstance(info, dict) else None
        if not isinstance(version, str) or not re.fullmatch(r"\d+\.\d+\.\d+\S*", version):
            raise ValueError("GDEClaw 版本信息无效")
        self.runtime_version = version
        self.instance_id = self.fingerprint(url.geturl(), version, self.token_mode, str(self.root))

    def _request(self, path, payload=None):
        token = os.getenv(TOKEN) if self.token_mode == "header" else _local_token()
        if not token:
            raise ValueError("请在 GDEClaw 登录，或通过 TL_GDECLAW_TOKEN 提供本机服务凭据")
        headers = {"X-Agent-Id": "default", "Authorization": f"Bearer {token}"}
        body = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(payload, ensure_ascii=False).encode()
        # Direct connection only. Never proxy or redirect a local login token.
        client = HTTPSConnection if self.url.scheme == "https" else HTTPConnection
        conn = client(self.url.hostname, self.url.port, timeout=15)
        try:
            conn.request("POST" if body is not None else "GET", self.url.path + path, body, headers)
            response = conn.getresponse()
            if not 200 <= response.status < 300:
                raise RuntimeError(f"GDEClaw 服务返回 HTTP {response.status}")
            data = response.read()
            return json.loads(data) if data else {}
        except (OSError, HTTPException, ValueError) as exc:
            raise RuntimeError("GDEClaw 服务请求失败，请检查本地服务和认证") from exc
        finally:
            conn.close()

    def _published(self, meta):
        return self.root / "skills" / ("tl-" + _identifier(meta["id"]))

    def _publish(self, meta, source):
        """Only the Judge may publish a uniquely named copy in the shared Skill catalog."""
        dest = self._published(meta)
        path = self.root / "skill.json"
        with writer(self.root):
            present = path.exists() or is_link(path)
            manifest = read(path) if present else {}
            created = "file" if not present else "section" if "skills" not in manifest else None
            skills = manifest.setdefault("skills", {})
            if not isinstance(skills, dict) or dest.name in skills or is_link(dest.parent):
                raise ValueError("无法安全添加 GDEClaw 临时 Skill")
            dest.mkdir(parents=True)
            try:
                shutil.copytree(source, dest, dirs_exist_ok=True)
                entry = dest / "SKILL.md"
                text = re.sub(r"^name:.*$", f"name: {dest.name}", entry.read_text(encoding="utf-8"),
                              count=1, flags=re.MULTILINE)
                entry.write_text(text, encoding="utf-8", newline="\n")
                skills[dest.name] = {"enabled": True, "channels": ["all"]}
                write(path, manifest)
            except BaseException:
                shutil.rmtree(dest)
                raise
        return dest, created

    def _unpublish(self, meta, created):
        dest = self._published(meta)
        path = self.root / "skill.json"
        with writer(self.root):
            if is_link(dest.parent) or is_link(dest):
                raise RecoveryRequired("GDEClaw 临时 Skill 目录已改变")
            manifest = read(path) if path.exists() or is_link(path) else {}
            skills = manifest.get("skills", {})
            if not isinstance(skills, dict):
                raise RecoveryRequired("GDEClaw 的 Skill 配置已改变")
            if skills.pop(dest.name, None) is not None:
                if created and not skills:
                    del manifest["skills"]
                if created == "file" and not manifest:
                    path.unlink()
                else:
                    write(path, manifest)
            if dest.exists():
                shutil.rmtree(dest)

    def submit(self, meta, folder, text):
        folder.mkdir(mode=0o700, parents=True)
        (folder / "prompt.txt").write_text(text, encoding="utf-8", newline="")
        work = Path(meta["directory"])
        sid = _session_id(meta)
        content = [{"type": "text", "text": text}]
        receipt = {"session_id": sid, "receipt": self.receipt_id(meta)}
        if meta["role"] == "judge":
            source, = (work / self.private_dir / "skills").iterdir()
            dest, receipt["created"] = self._publish(meta, source)
            content[0]["text"] = text.replace(f" {source.name}。", f" {dest.name}。", 1)
            content.append({"type": "text", "text": f"本次评估上下文为 {work / 'eval-context.json'}，Skill 目录为 {dest}。"})
        elif meta["role"] == "target" and meta["count"] == 1:
            # The console API has no per-chat process cwd. Keep the request itself verbatim.
            content.append({"type": "text", "text": (
                f"本次文件操作仅使用工作目录 {work}，相对路径以此为准。"
                "本会话只支持文字交互，禁止使用 ask_user_question 或弹框。"
                "如需向用户提问，请在本轮最后一条文字回复中直接提问并结束本轮，等待下一条用户消息。"
            )})
        try:
            response = self._request("/console/chat/task", {
                "session_id": sid, "user_id": "tianluo", "timeout": 3600,
                "input": [{"role": "user", "content": content}],
            })
            receipt["task_id"] = _identifier(response.get("task_id"))
            write(folder / "task.json", receipt)
        except Exception as exc:
            if meta["role"] == "judge":
                self._unpublish(meta, receipt["created"])
            raise RecoveryRequired("GDEClaw 任务提交未确认，禁止重发") from exc

    def confirm(self, meta, folder):
        if is_link(folder) or is_link(folder / "prompt.txt") or is_link(folder / "events.jsonl"):
            raise RecoveryRequired("GDEClaw 回执路径不能是链接")
        try:
            record = read(folder / "task.json")
            if record.get("receipt") == self.receipt_id(meta) and record.get("session_id") == _session_id(meta):
                return _identifier(record.get("task_id"))
        except (ValueError, OSError) as exc:
            raise RecoveryRequired("无法核实 GDEClaw 回执，禁止重发") from exc
        raise RecoveryRequired("GDEClaw 会话或轮次不匹配，禁止重发")

    def _poll(self, meta, folder):
        task_id = self.confirm(meta, folder)
        path = folder / "events.jsonl"
        cached = path.exists()
        data = read(path) if cached else self._request(f"/console/chat/task/{task_id}")
        if (not isinstance(data, dict) or str(data.get("task_id", task_id)) != task_id
                or (cached and (data.get("type") != "task_result" or data.get("task_id") != task_id))):
            raise RecoveryRequired("GDEClaw 任务标识不匹配")
        result = data.get("result") or {}
        sid = _session_id(meta)
        if (not isinstance(result, dict) or data.get("session_id", sid) != sid
                or result.get("session_id", sid) != sid):
            raise RecoveryRequired("GDEClaw 返回了其他会话的结果")
        if data.get("status") in _TERMINAL:
            row = {"type": "task_result", "task_id": task_id, "status": data["status"], "result": result}
            if not cached:
                write(path, row, indent=None)
            return row
        if data.get("status") not in {"pending", "queued", "running", "processing", "started"}:
            raise RecoveryRequired("GDEClaw 任务状态未知")
        return None

    async def wait(self, meta, folder, check_cancel):
        bridge = read(folder / "task.json").get("question_call")
        trace = self.root / "trajectory" / _identifier(_session_id(meta)) / "events.jsonl"
        size = call = state = None
        retries = 2
        while True:
            check_cancel()
            row = await asyncio.to_thread(self._poll, meta, folder)
            if trace.is_file() and trace.stat().st_size != size:
                if any(is_link(p) for p in (trace.parent.parent, trace.parent, trace)):
                    raise ValueError("GDEClaw 轨迹路径不能是链接")
                size = trace.stat().st_size
                call, state = await asyncio.to_thread(_popup_state, trace, meta)
            if state == "closed":
                return Event("error", "GDEClaw 的 ask_user_question 已结束，模拟用户未能补答，请改用文字追问")
            if row and bridge and state == "waiting" and retries:
                # The terminal HTTP status may arrive before the tool cancellation is flushed.
                retries -= 1
                await asyncio.sleep(_POLL_INTERVAL)
                continue
            if row:
                break
            if state == "waiting":
                if meta["role"] == "user":
                    return Event("error", "模拟用户不能调用工具")
                if meta["role"] != "target" or not meta.get("can_reply"):
                    return Event("error", "本轮没有可用的模拟用户补答，无法响应 GDEClaw 的 ask_user_question")
                if bridge and bridge != call:
                    return Event("error", _POPUP_ERROR)
                check_cancel()
                await self.stop(meta, folder, question=call)
                bridge = read(folder / "task.json").get("question_call")
                continue
            await asyncio.sleep(_POLL_INTERVAL)
        check_cancel()
        result = row["result"]
        if bridge or call:
            if (not bridge or bridge != call or state != "interrupted"
                    or row["status"] not in ("cancelled", "canceled", "stopped")):
                return Event("error", _POPUP_ERROR)
        elif row["status"] != "finished" or result.get("status") != "completed":
            return Event("error", "GDEClaw 任务未成功结束")
        meta["native_id"] = _session_id(meta)
        # Some console versions only expose plugin calls in the chat history.
        history = await asyncio.to_thread(self._history, meta, folder.parent, refresh=True)
        return self._turn(meta, result, history, bridge)

    @staticmethod
    def _turn(meta, result, history, bridge):
        question = None
        for source, entries in (("task", result.get("output")), ("chat", history.get("messages"))):
            for kind, tool in _calls(entries):
                if meta["role"] == "user":
                    return Event("error", "模拟用户不能调用工具")
                if tool.get("name") != _POPUP:
                    continue
                key = tool.get("call_id") or tool.get("id")
                if key != bridge and key in meta.get("questions", ()):
                    continue
                if not bridge or key != bridge:
                    return Event("error", _POPUP_ERROR)
                args = tool.get("arguments") or tool.get("input")
                if source == "chat" and kind in ("tool_call", "plugin_call") and args:
                    try:
                        question = _question_text(args)
                    except (ValueError, TypeError, KeyError, AttributeError):
                        return Event("error", _POPUP_ERROR)
        if bridge:
            if not question:
                return Event("error", _POPUP_ERROR)
            if bridge not in meta.setdefault("questions", []):
                meta["questions"].append(bridge)
            return Event("question", question)
        reply = _extract_reply(result)
        return Event("turn_end", reply) if reply is not None else Event("error", "GDEClaw 缺少最终回复")

    def _chat(self, meta):
        chats = self._request("/chats?user_id=tianluo")
        if isinstance(chats, list):
            ids = [chat.get("id") for chat in chats if isinstance(chat, dict)
                   and chat.get("session_id") == _session_id(meta) and chat.get("user_id", "tianluo") == "tianluo"]
            if len(ids) == 1:
                return _identifier(ids[0])
        raise RuntimeError("无法唯一定位对应的 GDEClaw 会话")

    async def stop(self, meta, folder, *, question=None):
        path = folder / "task.json"
        if not await asyncio.to_thread(self._poll, meta, folder):
            receipt = read(path)
            if not receipt.get("question_call"):
                chat_id = await asyncio.to_thread(self._chat, meta)
                await asyncio.to_thread(self._request, "/console/chat/stop?" + urlencode({"chat_id": chat_id}), {})
                if question:
                    # Only our acknowledged interrupt may become a question after recovery.
                    write(path, {**receipt, "question_call": question})
            async with asyncio.timeout(15):
                while not await asyncio.to_thread(self._poll, meta, folder):
                    await asyncio.sleep(_POLL_INTERVAL)
        if meta["role"] == "judge":
            await asyncio.to_thread(self._unpublish, meta, read(path)["created"])

    def _history(self, meta, dest, refresh=False):
        path = dest / "session.json"
        cached = path.exists() and not refresh
        history = read(path) if cached else self._request(f"/chats/{self._chat(meta)}")
        if not isinstance(history, dict) or history.get("session_id", _session_id(meta)) != _session_id(meta):
            raise ValueError("GDEClaw 会话记录不匹配")
        if not cached:
            write(path, history)
        return history

    def verify_skill(self, meta, folder, name):
        source = self.skill_directory(Path(meta["directory"]), name) / "SKILL.md"
        body = re.split(r"(?m)^---[ \t]*$", source.read_text(encoding="utf-8"), maxsplit=2)[-1].strip()
        expected = self._published(meta)
        messages = self._history(meta, folder.parent).get("messages") or []
        outputs = {data["call_id"]: data.get("output") for kind, data in _calls(messages)
                   if kind == "plugin_call_output" and data.get("call_id") and not data.get("is_error")}
        for kind, data in _calls(messages):
            if kind != "plugin_call" or data.get("name") != "Skill" or not data.get("call_id"):
                continue
            args = data.get("arguments")
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except ValueError:
                    continue
            if not isinstance(args, dict) or args.get("skill") != expected.name:
                continue
            output = outputs.get(data["call_id"])
            if isinstance(output, str):
                try:
                    output = json.loads(output)
                except ValueError:
                    pass
            if isinstance(output, list):
                output = "\n".join(b.get("text", "") for b in output if isinstance(b, dict))
            if isinstance(output, str) and (str(expected) in output or (body and body in output)):
                return True
        return False

    def export(self, meta, dest):
        usage, models, seen = {}, [], set()
        for message in self._history(meta, dest).get("messages") or []:
            if not isinstance(message, dict):
                continue
            metadata = message.get("metadata") or {}
            native = metadata.get("metadata") or {}
            turn = native.get("qwenpaw_turn_usage") or {}
            values = turn.get("usage") or {}
            # One assistant turn can be split into many text, plugin and output records.
            turn_id = native.get("trace_id") or metadata.get("original_id")
            if values and turn_id:
                if turn_id in seen:
                    continue
                seen.add(turn_id)
            for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
                value = values.get(key)
                if type(value) is int and value >= 0:
                    usage[key] = usage.get(key, 0) + value
            if model := values.get("model_name"):
                provider = values.get("provider_id")
                models.append(f"{provider}/{model}" if provider else model)
        return SessionExport(usage, tuple(dict.fromkeys(models)))
