from __future__ import annotations

import json
import os
import re
import secrets
import time
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Literal

import psutil

from .config import AgentId, HandoffError, home_dir, private_dir

Access = Literal["read", "write"]
Status = Literal["waiting", "running", "done", "failed", "skipped", "cancelled"]
FINISHED = frozenset({"done", "failed", "skipped", "cancelled"})

_ID = re.compile(r"(claude|codex|antigravity)-[a-z0-9]{6}")
_ID_CHARS = "abcdefghjkmnpqrstuvwxyz23456789"


@dataclass
class ProcessRef:
    """A process ID with its start time, since the system gives an ID to a new process later on."""

    pid: int
    started: float

    @classmethod
    def of(cls, pid: int) -> ProcessRef | None:
        try:
            return cls(pid, psutil.Process(pid).create_time())
        except psutil.Error:
            return None

    def find(self) -> psutil.Process | None:
        """The process, if it is still the same one."""
        try:
            process = psutil.Process(self.pid)
            same = abs(process.create_time() - self.started) < 1
            return process if same and process.status() != psutil.STATUS_ZOMBIE else None
        except psutil.Error:
            return None


@dataclass
class Resume:
    """Continues one of the agent's existing sessions, or a copy of it."""

    session_id: str
    fork: bool


@dataclass
class Task:
    agent: AgentId
    title: str
    cwd: str
    access: Access
    timeout_minutes: float
    model: str | None = None
    effort: str | None = None
    inputs: list[str] = field(default_factory=list)
    """Tasks whose results are placed in this task's prompt."""
    resume: Resume | None = None
    sender: str | None = None
    """Agent that sent the task."""

    id: str = ""
    status: Status = "waiting"
    created_at: float = 0
    started_at: float | None = None
    finished_at: float | None = None
    worker: ProcessRef | None = None
    process: ProcessRef | None = None
    session_id: str | None = None
    """The agent's own session ID, for follow-ups."""
    note: str | None = None
    """Why the task is waiting."""
    error: str | None = None
    warnings: list[str] = field(default_factory=list)
    changed_files: list[str] | None = None
    snapshot: str | None = None
    """Git commit holding the working tree as it was before a write task."""

    @property
    def finished(self) -> bool:
        return self.status in FINISHED

    @property
    def folder(self) -> Path:
        return home_dir() / "tasks" / self.id

    @property
    def prompt_path(self) -> Path:
        return self.folder / "prompt.md"

    @property
    def output_path(self) -> Path:
        return self.folder / "output.md"

    @property
    def log_path(self) -> Path:
        return self.folder / "agent.log"

    @property
    def output(self) -> str:
        try:
            return self.output_path.read_text("utf-8").strip()
        except FileNotFoundError:
            return ""

    @property
    def cancel_requested(self) -> bool:
        return (self.folder / "cancel").exists()

    def request_cancel(self) -> None:
        (self.folder / "cancel").touch()

    def save(self) -> None:
        file = self.folder / "task.json"
        draft = self.folder / f"task.{os.getpid()}.tmp"
        draft.write_text(json.dumps(asdict(self), indent=2), "utf-8")
        for attempt in range(40):
            try:
                draft.replace(file)
                return
            except PermissionError:
                # On Windows this fails while another process has the file open for reading.
                if attempt == 39:
                    raise
                time.sleep(0.025)


def create_task(task: Task, prompt: str) -> Task:
    suffix = "".join(secrets.choice(_ID_CHARS) for _ in range(6))
    task = replace(task, id=f"{task.agent}-{suffix}", created_at=time.time())
    private_dir("tasks")
    task.folder.mkdir()
    task.prompt_path.write_text(prompt, "utf-8")
    task.save()
    return task


def load_task(task_id: str) -> Task:
    if not _ID.fullmatch(task_id):
        raise HandoffError(f'"{task_id}" is not a task ID.')
    try:
        data = json.loads((home_dir() / "tasks" / task_id / "task.json").read_text("utf-8"))
        for name, kind in (("resume", Resume), ("worker", ProcessRef), ("process", ProcessRef)):
            if data[name]:
                data[name] = kind(**data[name])
        task = Task(**data)
    except (OSError, ValueError, TypeError, KeyError) as err:
        raise HandoffError(f'There is no task "{task_id}".') from err
    return _check_worker(task)


def _check_worker(task: Task) -> Task:
    """Only a task's worker writes its state, so whoever reads it has to notice that a worker died."""
    if task.finished:
        return task
    lost = not task.worker.find() if task.worker else time.time() - task.created_at > 30
    if not lost:
        return task
    return replace(task, status="failed", error="The process running this task stopped unexpectedly.")


def list_tasks() -> list[Task]:
    tasks = []
    folder = home_dir() / "tasks"
    for name in os.listdir(folder) if folder.exists() else []:
        try:
            tasks.append(load_task(name))
        except HandoffError:
            continue  # Being created right now, or not a task.
    return sorted(tasks, key=lambda task: task.created_at, reverse=True)
