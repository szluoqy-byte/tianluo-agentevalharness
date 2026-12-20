"""Runtime-independent event and session API. Each operation belongs to one Job."""

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import ClassVar, Protocol, runtime_checkable


def host_path(value: str) -> Path:
    """Accept drive paths reported by a Git Bash or Cygwin host on native Windows."""
    if os.name == "nt" and (match := re.fullmatch(r"/(?:cygdrive/)?([A-Za-z])/(.*)", value)):
        value = f"{match[1]}:/{match[2]}"
    return Path(value)


@runtime_checkable
class WorkerContext(Protocol):
    """Optional private handoff to the detached worker. Never serialized into the Job."""

    def worker_context(self) -> tuple[dict[str, str], tuple[int, ...]]: ...


@dataclass(frozen=True)
class AdapterSpec:
    """Bundled adapter metadata, available even when its runtime is offline."""

    hint: str
    private_dirs: tuple[str, ...] = ()
    secret_env: tuple[str, ...] = ()
    native_questions: bool = False

    def __post_init__(self):
        if not isinstance(self.hint, str) or not self.hint.strip():
            raise ValueError("hint 必须是非空连接说明")
        if type(self.native_questions) is not bool:
            raise ValueError("native_questions 必须是布尔值")
        for field_name in ("private_dirs", "secret_env"):
            names = getattr(self, field_name)
            if not isinstance(names, tuple) or any(
                not isinstance(name, str) or not name.strip() or any(c in name for c in "/\\\0")
                for name in names
            ):
                raise ValueError(f"{field_name} 必须是由非空名称组成的元组")


@dataclass(frozen=True)
class SessionExport:
    """Usage and model IDs observed in this role's native session records."""

    usage: dict
    models: tuple[str, ...] = ()

    def __post_init__(self):
        if not isinstance(self.usage, dict):
            raise ValueError("SessionExport.usage 必须是字典")
        if not isinstance(self.models, tuple) or any(
            not isinstance(name, str) or not name.strip() for name in self.models
        ):
            raise ValueError("SessionExport.models 必须是由非空模型名称组成的元组")


@dataclass(frozen=True)
class Event:
    kind: str
    id: str
    text: str = ""
    questions: list[dict] = field(default_factory=list)


class Adapter(Protocol):
    type: ClassVar[str]
    version: ClassVar[str]
    spec: ClassVar[AdapterSpec]
    instance_id: str
    runtime_version: str
    model_config: dict

    @classmethod
    def detect(cls, workspace: Path) -> bool: ...

    @classmethod
    async def connect(cls, workspace: Path) -> "Adapter": ...

    async def create_session(self, role: str, workspace: Path, operation_id: str) -> str: ...
    async def find_session(self, role: str, workspace: Path, operation_id: str) -> str | None: ...
    async def restore_submission(self, sid: str, workspace: Path, operation_id: str) -> bool: ...
    async def submit(
        self, session_id: str, workspace: Path, text: str, operation_id: str
    ) -> None: ...
    async def poll(self, session_id: str, workspace: Path) -> Event | None: ...
    async def stop(self, session_id: str, workspace: Path) -> bool: ...
    async def export(self, session_id: str, workspace: Path, dest: Path) -> SessionExport: ...
    def skill_directory(self, workspace: Path, name: str) -> Path: ...
    async def verify_skill(self, session_id: str, workspace: Path, name: str) -> bool: ...


class NativeQuestions(Protocol):
    """Only adapters declaring native_questions may emit question events."""

    async def respond(
        self,
        session_id: str,
        workspace: Path,
        event: Event,
        answers: list[list[str]],
        operation_id: str,
    ) -> None: ...
