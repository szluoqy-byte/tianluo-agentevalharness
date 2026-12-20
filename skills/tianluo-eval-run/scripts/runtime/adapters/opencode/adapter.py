"""Local OpenCode v1 HTTP adapter, tested against 1.17.8."""

import asyncio
import base64
import hashlib
import http.client
import json
import logging
import os
import re
import time
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from ...core.store import write
from ..base import AdapterSpec, Event, SessionExport, host_path
from . import host, managed

URL = "TL_OPENCODE_URL"
PASSWORD = "OPENCODE_SERVER_PASSWORD"
MANAGED = "_TIANLUO_OPENCODE_PARENT_BINARY"


class TransientReadError(RuntimeError):
    """The server could not complete a read. Writes never take the retry path."""


def _message_suffix(session_id: str, operation_id: str) -> str:
    return hashlib.sha256(f"{session_id}:{operation_id}".encode()).hexdigest()[:14]


def _message_id(session_id: str, operation_id: str) -> str:
    # OpenCode v1 sorts messages by ID. Use its 48-bit millisecond prefix, not a UUID.
    stamp = (time.time_ns() // 1_000_000 << 12) & 0xFFFFFFFFFFFF
    suffix = _message_suffix(session_id, operation_id)
    return f"msg_{stamp:012x}{suffix}"


def _turn(messages: list[dict], expected: str | None) -> Event | None:
    """An idle window during admission or a completed tool step is not a final answer."""
    if not messages:
        return None
    last = messages[-1]
    info = last["info"]
    if info["role"] != "assistant" or (expected and info.get("parentID") != expected):
        return None
    if error := info.get("error"):
        return Event("error", info["id"], error.get("name", "OpenCode error"))
    if info.get("finish") in (None, "tool-calls", "unknown") or not info["time"].get("completed"):
        return None
    text = "\n".join(
        p["text"]
        for p in last["parts"]
        if p["type"] == "text" and not p.get("ignored") and not p.get("synthetic")
    )
    return Event("turn_end", info["id"], text)


def _loaded(messages: list[dict], name: str, expected: Path) -> bool:
    # A global skill can have the same name as the Task's local copy.
    for message in messages:
        for part in message["parts"]:
            if part.get("type") != "tool" or part.get("tool") != "skill":
                continue
            state = part["state"]
            if state.get("status") != "completed" or state["input"].get("name") != name:
                continue
            directory = state.get("metadata", {}).get("dir")
            if directory and host_path(directory).resolve() == expected.resolve():
                return True
    return False


class OpenCodeAdapter:
    type = "opencode"
    version = "0.4.0"
    spec = AdapterSpec(
        hint="在 OpenCode 会话中调用 Run，参见 references/opencode.md",
        private_dirs=(".opencode",),
        secret_env=(PASSWORD, "OPENCODE_CONFIG_CONTENT", MANAGED),
        native_questions=True,
    )

    def __init__(self, endpoint: str, password: str | None = None):
        url = urlsplit(endpoint)
        if (
            url.scheme not in {"http", "https"}
            or url.hostname not in {"localhost", "127.0.0.1", "::1"}
            or not url.port
            or url.username is not None
            or url.path not in ("", "/")
            or url.query
            or url.fragment
        ):
            raise ValueError(
                "TL_OPENCODE_URL 必须指向本机 OpenCode 服务，例如 http://127.0.0.1:4096"
            )
        self._url = url
        self._guard = None
        self._worker_env = {URL: endpoint}
        self._headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if password := password or os.environ.get(PASSWORD):
            user = os.getenv("OPENCODE_SERVER_USERNAME", "opencode")
            token = base64.b64encode(f"{user}:{password}".encode()).decode()
            self._headers["Authorization"] = f"Basic {token}"
        self._parents: dict[str, str] = {}
        self._directories: dict[str, Path] = {}

    @classmethod
    def detect(cls, workspace: Path) -> bool:
        return bool(os.getenv(URL)) or host.detected()

    def worker_context(self):
        fds = (self._guard.stdin.fileno(),) if self._guard else ()
        return self._worker_env, fds

    @classmethod
    async def connect(cls, workspace: Path) -> "OpenCodeAdapter":
        endpoint = os.getenv(URL)
        binary = os.getenv(MANAGED) if endpoint else None
        if not endpoint:
            program, endpoint = await asyncio.to_thread(host.resolve_host)
            if not endpoint:
                binary = program
        if endpoint:
            adapter = cls(endpoint)
        else:
            endpoint, password, guard = await asyncio.to_thread(managed.start, [binary], workspace)
            adapter = cls(endpoint, password)
            adapter._guard = guard
            adapter._worker_env.update({PASSWORD: password, MANAGED: binary})
        try:
            await adapter._validate(workspace, binary)
        except BaseException:
            if adapter._guard:
                adapter._guard.stdin.close()
            raise
        return adapter

    async def _validate(self, workspace, binary):
        health = await self._get("/global/health", workspace)
        if not health.get("healthy") or not str(health.get("version")).startswith("1."):
            raise RuntimeError("需要健康的 OpenCode v1 服务")
        paths = await self._get("/path", workspace)
        if host_path(paths["directory"]).resolve() != workspace.resolve():
            raise RuntimeError("OpenCode 的工作目录与调用方不一致")
        config = await self._get("/config", workspace)
        self.runtime_version = health["version"]
        self.model_config = {"opencode_version": health["version"], "model": config.get("model")}
        # Temporary ports can change across recovery. Bind those Jobs to the same
        # executable, configuration and session store. Preserve legacy endpoint IDs.
        origin = self._url.netloc
        if binary:
            self.model_config["transport"] = "managed"
            origin = [binary, self.runtime_version, config.get("model"), paths.get("data")]
        identity = [origin, paths["home"], paths["state"], paths["config"]]
        self.instance_id = hashlib.sha256(json.dumps(identity).encode()).hexdigest()

    def _request(self, path: str, directory: Path, data: dict | None):
        # Direct loopback request. No environment proxy, redirect or credentials in diagnostics.
        transport = (
            http.client.HTTPSConnection
            if self._url.scheme == "https"
            else http.client.HTTPConnection
        )
        conn = transport(self._url.hostname, self._url.port, timeout=10)
        route = path + "?" + urlencode({"directory": str(directory.resolve())})
        try:
            body = None if data is None else json.dumps(data, ensure_ascii=False).encode()
            conn.request("GET" if data is None else "POST", route, body, self._headers)
            resp = conn.getresponse()
            if data is None and resp.status in (408, 502, 503, 504):
                raise TransientReadError(f"OpenCode GET {path} HTTP {resp.status}")
            if not 200 <= resp.status < 300:
                raise RuntimeError(f"OpenCode {path} HTTP {resp.status}")
            raw = resp.read()
            return json.loads(raw) if raw else None
        except (TimeoutError, ConnectionError, http.client.IncompleteRead) as exc:
            error = TransientReadError if data is None else RuntimeError
            raise error(f"OpenCode {path} 连接中断 ({type(exc).__name__})") from exc
        except (OSError, http.client.HTTPException, ValueError) as exc:
            raise RuntimeError(f"OpenCode {path} 请求失败 ({type(exc).__name__})") from exc
        finally:
            conn.close()

    async def _get(self, path: str, directory: Path):
        for attempt in range(3):
            try:
                return await asyncio.to_thread(self._request, path, directory, None)
            except TransientReadError as exc:
                if attempt == 2:
                    raise
                logging.getLogger(__name__).warning(
                    "OpenCode 只读请求重试 %d/2: %s", attempt + 1, exc
                )
                await asyncio.sleep(0.25 * 2**attempt)

    async def _post(self, path: str, directory: Path, data: dict):
        return await asyncio.to_thread(self._request, path, directory, data)

    async def _check(self, sid: str, workspace: Path):
        if not re.fullmatch(r"ses_[A-Za-z0-9]+", sid):
            raise ValueError("无效 OpenCode session_id")
        if sid not in self._directories:
            # On recovery, validate the saved session before sending any state-changing request.
            info = await self._get(f"/session/{sid}", workspace)
            if info["id"] != sid or info.get("parentID"):
                raise RuntimeError("OpenCode 会话身份不匹配")
            self._directories[sid] = host_path(info["directory"]).resolve()
        if self._directories[sid] != workspace.resolve():
            raise RuntimeError("OpenCode 会话与试验工作目录不匹配")

    async def create_session(self, role: str, workspace: Path, operation_id: str) -> str:
        data = {"title": f"TianLuo {role} {operation_id}"}
        if role == "user":
            data["permission"] = [{"permission": "*", "pattern": "*", "action": "deny"}]
        info = await self._post("/session", workspace, data)
        sid = info["id"]
        if info.get("parentID") or sid in self._directories:
            raise RuntimeError("OpenCode 未创建独立普通会话")
        self._directories[sid] = host_path(info["directory"]).resolve()
        await self._check(sid, workspace)
        return sid

    async def find_session(self, role: str, workspace: Path, operation_id: str) -> str | None:
        """Recover a lost create receipt only on a unique title + directory match."""
        sessions = await self._get("/session", workspace)
        matches = [
            item["id"]
            for item in sessions
            if item.get("title") == f"TianLuo {role} {operation_id}"
            and not item.get("parentID")
            and item.get("directory")
            and host_path(item["directory"]).resolve() == workspace.resolve()
        ]
        if len(matches) != 1:
            return None
        await self._check(matches[0], workspace)
        return matches[0]

    async def restore_submission(self, sid: str, workspace: Path, operation_id: str) -> bool:
        """Rebind polling to the exact submitted message, including after a worker restart."""
        await self._check(sid, workspace)
        suffix = _message_suffix(sid, operation_id)
        # The async POST may be acknowledged before the history endpoint can see it.
        # Wait only for visibility. Never post the prompt again or accept an older turn.
        for delay in (0, 0.25, 0.5, 1):
            if delay:
                await asyncio.sleep(delay)
            messages = await self._messages(sid, workspace)
            users = [item["info"]["id"] for item in messages if item["info"]["role"] == "user"]
            matches = [mid for mid in users if mid.endswith(suffix)]
            if matches:
                if len(matches) != 1 or matches[0] != users[-1]:
                    return False
                self._parents[sid] = matches[0]
                return True
        return False

    async def submit(self, session_id: str, workspace: Path, text: str, operation_id: str):
        await self._check(session_id, workspace)
        mid = _message_id(session_id, operation_id)
        self._parents[session_id] = mid
        await self._post(
            f"/session/{session_id}/prompt_async",
            workspace,
            {"messageID": mid, "parts": [{"type": "text", "text": text}]},
        )

    async def _pending(self, sid: str, workspace: Path):
        permissions, questions = await asyncio.gather(
            self._get("/permission", workspace), self._get("/question", workspace)
        )
        for request in permissions:
            if request["sessionID"] == sid:
                return Event("permission", request["id"], request["permission"])
        for request in questions:
            if request["sessionID"] == sid:
                items = request["questions"]
                return Event(
                    "question", request["id"], "\n".join(q["question"] for q in items), items
                )
        return None

    async def _running(self, sid: str, workspace: Path) -> bool:
        status = (await self._get("/session/status", workspace)).get(sid)
        return status is not None and status.get("type") != "idle"

    async def _messages(self, sid: str, workspace: Path) -> list[dict]:
        messages = await self._get(f"/session/{sid}/message", workspace)
        if any(m["info"]["sessionID"] != sid for m in messages):
            raise RuntimeError("原生会话记录归属不匹配")
        return messages

    async def poll(self, session_id: str, workspace: Path) -> Event | None:
        await self._check(session_id, workspace)
        if event := await self._pending(session_id, workspace):
            return event
        if await self._running(session_id, workspace):
            return None
        return _turn(await self._messages(session_id, workspace), self._parents.get(session_id))

    async def respond(
        self,
        session_id: str,
        workspace: Path,
        event: Event,
        answers: list[list[str]],
        operation_id: str,
    ):
        await self._check(session_id, workspace)
        if (
            event.kind != "question"
            or not re.fullmatch(r"que_[A-Za-z0-9]+", event.id)
            or event != await self._pending(session_id, workspace)
        ):
            raise ValueError("拒绝回答失效、跨会话或非业务请求")
        if len(event.questions) != len(answers):
            raise ValueError("OpenCode 问题与回答数量不符")
        accepted = await self._post(f"/question/{event.id}/reply", workspace, {"answers": answers})
        if accepted is not True:
            raise RuntimeError("OpenCode 未确认问题回复")

    async def stop(self, session_id: str, workspace: Path) -> bool:
        await self._check(session_id, workspace)
        aborted = False
        for _ in range(20):
            running = await self._running(session_id, workspace)
            pending = await self._pending(session_id, workspace)
            if running or pending:
                if not aborted:
                    aborted = await self._post(f"/session/{session_id}/abort", workspace, {})
                    if aborted is not True:
                        return False
                elif not running and pending:
                    # OpenCode 1.17.8 leaves the interrupted tool's request pending.
                    # Only dismiss it after aborting this session. Never grant a permission.
                    if pending.kind == "question" and re.fullmatch(r"que_[A-Za-z0-9]+", pending.id):
                        await self._post(f"/question/{pending.id}/reject", workspace, {})
                    elif pending.kind == "permission" and re.fullmatch(
                        r"per_[A-Za-z0-9]+", pending.id
                    ):
                        await self._post(
                            f"/permission/{pending.id}/reply", workspace, {"reply": "reject"}
                        )
                    else:
                        return False
            else:
                mid = self._parents.get(session_id)
                # prompt_async can return before the server has even persisted the user message.
                if not mid:
                    return True
                messages = await self._messages(session_id, workspace)
                if aborted and any(m["info"]["id"] == mid for m in messages):
                    return True
                if _turn(messages, mid) is not None:
                    return True
            await asyncio.sleep(0.1)
        return False

    def skill_directory(self, workspace: Path, name: str) -> Path:
        return workspace / ".opencode" / "skills" / name

    async def verify_skill(self, session_id: str, workspace: Path, name: str) -> bool:
        await self._check(session_id, workspace)
        return _loaded(
            await self._messages(session_id, workspace), name, self.skill_directory(workspace, name)
        )

    async def export(self, session_id: str, workspace: Path, dest: Path) -> SessionExport:
        await self._check(session_id, workspace)
        info = await self._get(f"/session/{session_id}", workspace)
        messages = await self._messages(session_id, workspace)
        write(dest / "session.json", {"session": info, "messages": messages})
        models = []
        for message in messages:
            meta = message["info"]
            model, provider = meta.get("modelID"), meta.get("providerID")
            if meta.get("role") != "assistant" or meta.get("error"):
                continue
            if not isinstance(model, str) or not model.strip():
                continue
            model = model.strip()
            if isinstance(provider, str) and provider.strip():
                model = f"{provider.strip()}/{model}"
            models.append(model)
        return SessionExport(usage=info.get("tokens") or {}, models=tuple(dict.fromkeys(models)))


ADAPTER = OpenCodeAdapter
