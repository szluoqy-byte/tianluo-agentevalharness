"""本机 GDEClaw

使用完整 Job。先启动服务，显式设置 TL_GDECLAW_URL，例如 http://127.0.0.1:8088/api。仅允许回环地址，不要把令牌写入 URL。
GDECLAW_HOME 指向包含 workspaces/default 的主目录，默认按本机配置或 ~/.gdeclaw 查找。
通过环境提供 TL_GDECLAW_TOKEN，或用能导入 gdeclaw 包的 Python 读取已登录的 OAuth 会话。
各角色独立聊天，共享工作区。不要同时运行其他 Job 或日常会话。Target 的文件目录由提示指定，工具隔离须由服务端保证。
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
    for message in messages:
        if not isinstance(message, dict) or message.get("type") not in ("plugin_call", "plugin_call_output"):
            continue
        for block in message.get("content") or []:
            data = block.get("data") if isinstance(block, dict) else None
            if isinstance(data, dict) and data.get("call_id"):
                yield message["type"], data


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
            content.append({"type": "text", "text": f"本次文件操作仅使用工作目录 {work}，相对路径以此为准。"})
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
        if data.get("status") in _TERMINAL:
            result = data.get("result") or {}
            if not isinstance(result, dict) or result.get("session_id", _session_id(meta)) != _session_id(meta):
                raise RecoveryRequired("GDEClaw 返回了其他会话的结果")
            row = {"type": "task_result", "task_id": task_id, "status": data["status"], "result": result}
            if not cached:
                write(path, row, indent=None)
            return row
        if data.get("status") not in {"pending", "queued", "running", "processing", "started"}:
            raise RecoveryRequired("GDEClaw 任务状态未知")
        return None

    async def wait(self, meta, folder, check_cancel):
        while True:
            check_cancel()
            row = await asyncio.to_thread(self._poll, meta, folder)
            if row:
                break
            await asyncio.sleep(_POLL_INTERVAL)
        result = row["result"]
        if row["status"] != "finished" or result.get("status") != "completed":
            return Event("error", "GDEClaw 任务未成功结束")
        meta["native_id"] = _session_id(meta)
        if meta["role"] == "user":
            # Some console versions only expose plugin calls in the chat history.
            history = await asyncio.to_thread(self._history, meta, folder.parent, refresh=True)
            for entries in (result.get("output"), history.get("messages")):
                if any(isinstance(m, dict) and m.get("type") in ("plugin_call", "tool_call")
                       for m in entries or []):
                    return Event("error", "模拟用户不能调用工具")
        reply = _extract_reply(result)
        return Event("turn_end", reply) if reply is not None else Event("error", "GDEClaw 缺少最终回复")

    def _chat(self, meta):
        chats = self._request("/chats?user_id=tianluo")
        if isinstance(chats, list):
            for chat in chats:
                if chat.get("session_id") == _session_id(meta):
                    return _identifier(chat.get("id"))
        raise RuntimeError("无法找到对应的 GDEClaw 会话")

    async def stop(self, meta, folder):
        if not await asyncio.to_thread(self._poll, meta, folder):
            chat_id = await asyncio.to_thread(self._chat, meta)
            await asyncio.to_thread(self._request, "/console/chat/stop?" + urlencode({"chat_id": chat_id}), {})
            async with asyncio.timeout(15):
                while not await asyncio.to_thread(self._poll, meta, folder):
                    await asyncio.sleep(_POLL_INTERVAL)
        if meta["role"] == "judge":
            await asyncio.to_thread(self._unpublish, meta, read(folder / "task.json")["created"])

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
                   if kind == "plugin_call_output" and not data.get("is_error")}
        for kind, data in _calls(messages):
            if kind != "plugin_call" or data.get("name") != "Skill":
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
        usage, models = {}, []
        for message in self._history(meta, dest).get("messages") or []:
            if not isinstance(message, dict):
                continue
            turn = ((message.get("metadata") or {}).get("metadata") or {}).get("qwenpaw_turn_usage") or {}
            values = turn.get("usage") or {}
            for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
                value = values.get(key)
                if type(value) is int and value >= 0:
                    usage[key] = usage.get(key, 0) + value
            if model := values.get("model_name"):
                provider = values.get("provider_id")
                models.append(f"{provider}/{model}" if provider else model)
        return SessionExport(usage, tuple(dict.fromkeys(models)))
