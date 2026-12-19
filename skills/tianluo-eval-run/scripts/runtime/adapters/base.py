"""Runtime-independent event and session API. Each operation belongs to one Job."""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True)
class Event:
    kind: str
    id: str
    text: str = ""
    questions: list[dict] = field(default_factory=list)


class Adapter(Protocol):
    type: str
    version: str
    instance_id: str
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
    async def respond(
        self,
        session_id: str,
        workspace: Path,
        event: Event,
        answers: list[list[str]],
        operation_id: str,
    ) -> None: ...
    async def stop(self, session_id: str, workspace: Path) -> bool: ...
    async def export(self, session_id: str, workspace: Path, dest: Path) -> dict: ...
    async def verify_skill(self, session_id: str, workspace: Path, name: str) -> bool: ...
