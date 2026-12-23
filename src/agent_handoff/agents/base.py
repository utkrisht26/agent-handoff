from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from ..config import AgentId
from ..store import Access, Resume

Event = dict[str, Any]


@dataclass
class RunRequest:
    cwd: str
    access: Access
    model: str | None = None
    effort: str | None = None
    resume: Resume | None = None
    version: str | None = None
    """The agent's version, when it could be read."""
    read_dirs: list[Path] = field(default_factory=list)
    """Folders outside the project that hold the results of earlier tasks."""


@dataclass
class RunPlan:
    args: list[str]
    stdin: str
    """The prompt. Going through stdin, it never meets a shell or a limit on argument length."""


@dataclass
class RunResult:
    text: str = ""
    session_id: str | None = None
    error: str | None = None
    warnings: list[str] = field(default_factory=list)


@dataclass
class SessionInfo:
    id: str
    title: str
    updated_at: float | None = None


class Adapter(Protocol):
    id: AgentId
    name: str
    login_hint: str

    def plan(self, request: RunRequest, prompt: str) -> RunPlan: ...

    def parse(self, events: list[Event], stderr: str, exit_code: int) -> RunResult: ...

    def list_sessions(self, cwd: str, limit: int) -> list[SessionInfo]: ...


def last(events: list[Event], key: str, value: str) -> Event | None:
    return next((event for event in reversed(events) if event.get(key) == value), None)


def last_line(text: str) -> str | None:
    """The most useful line of stderr when a run ends without an error event."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1] if lines else None


def one_line(text: str, limit: int = 100) -> str:
    flat = re.sub(r"\s+", " ", text).strip()
    return f"{flat[: limit - 1]}…" if len(flat) > limit else flat
