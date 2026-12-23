"""Runs one task from start to end in a process of its own, so it outlives the session that sent it."""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import IO, Any

from . import git
from .agents import ADAPTERS
from .agents.base import Event, RunRequest, RunResult
from .config import load_config
from .lock import Lock
from .process import agent_version, kill_tree, spawn_agent
from .prompt import build_prompt
from .redact import redact
from .store import ProcessRef, Status, Task, list_tasks, load_task

_POLL_SECONDS = 0.4


class Stop(Exception):
    def __init__(self, status: Status, message: str) -> None:
        super().__init__(message)
        self.status = status


def run_task(task_id: str) -> None:
    task = load_task(task_id)
    task.worker = ProcessRef.of(os.getpid())
    task.save()
    locks: list[Lock] = []
    try:
        inputs = _wait_for_inputs(task)
        root = git.repo_root(Path(task.cwd))
        if task.access == "write":
            locks.append(_wait_for_lock(task, f"write:{root or task.cwd}", "project"))
        if task.resume and not task.resume.fork:
            locks.append(_wait_for_lock(task, f"session:{task.resume.session_id}", "session"))
        _wait_for_slot(task)

        track = root if task.access == "write" else None
        task.snapshot = _take_snapshot(task, track)
        result = _run_agent(task, build_prompt(task, task.prompt_path.read_text("utf-8"), inputs), inputs)
        after = _take_snapshot(task, track) if task.snapshot else None
        if track and task.snapshot and after:
            task.changed_files = git.changed_between(track, task.snapshot, after)
        _finish(task, result)
    except Stop as stop:
        task.status, task.error = stop.status, str(stop)
    except Exception as err:
        task.status, task.error = "failed", str(err) or type(err).__name__
    finally:
        for lock in locks:
            lock.release()
        task.note = task.process = None
        task.finished_at = time.time()
        task.save()


def _finish(task: Task, result: RunResult) -> None:
    task.session_id = result.session_id
    task.warnings += result.warnings
    if result.error:
        signed_out = re.search(r"log ?in|logged in|sign(ed)? in|authenticat|unauthorized|\b401\b", result.error, re.I)
        hint = f" ({ADAPTERS[task.agent].login_hint})" if signed_out else ""
        raise Stop("failed", result.error + hint)
    text, count = redact(result.text.strip())
    if not text:
        if task.access == "read":
            raise Stop("failed", "The agent finished without a final message.")
        task.warnings.append("The agent finished without a final message.")
    if count:
        task.warnings.append(f"{count} value(s) that looked like secrets were removed from the result.")
    task.output_path.write_text(text + "\n", "utf-8")
    task.status = "done"


def _pause(task: Task, note: str) -> None:
    if task.note != note:
        task.note = note
        task.save()
    if task.cancel_requested:
        raise Stop("cancelled", "Cancelled before it started.")
    time.sleep(_POLL_SECONDS)


def _wait_for_inputs(task: Task) -> list[Task]:
    while True:
        inputs = [load_task(task_id) for task_id in task.inputs]
        for one in inputs:
            if one.finished and one.status != "done":
                raise Stop("skipped", f'Not started, because {one.id} ended as "{one.status}".')
        unfinished = [one.id for one in inputs if not one.finished]
        if not unfinished:
            return inputs
        _pause(task, f"waiting for {', '.join(unfinished)}")


def _wait_for_lock(task: Task, key: str, place: str) -> Lock:
    """One writer per project and one run per session at a time."""
    lock = Lock(key, task.id)
    while holder := lock.acquire():
        _pause(task, f"waiting for {holder}, which is working in the same {place}")
    return lock


def _wait_for_slot(task: Task) -> None:
    limit = load_config().max_running
    while sum(other.status == "running" for other in list_tasks()) >= limit:
        _pause(task, f"waiting for a free slot ({limit} tasks at once)")


def _take_snapshot(task: Task, root: Path | None) -> str | None:
    if not root:
        return None
    try:
        return git.snapshot(root)
    except (git.GitError, OSError) as err:
        reason = (str(err).splitlines() or ["unknown error"])[0]
        task.warnings.append(f"Changed files could not be recorded: {reason}")
        return None


def _run_agent(task: Task, prompt: str, inputs: list[Task]) -> RunResult:
    adapter = ADAPTERS[task.agent]
    request = RunRequest(
        cwd=task.cwd,
        access=task.access,
        model=task.model,
        effort=task.effort,
        resume=task.resume,
        version=agent_version(task.agent, task.cwd),
        read_dirs=[one.folder for one in inputs],
    )
    plan = adapter.plan(request, prompt)
    if task.cancel_requested:
        raise Stop("cancelled", "Cancelled before it started.")
    process = spawn_agent(task.agent, [*plan.args, *load_config().agent(task.agent).args], task.cwd, task.id)
    task.status, task.note, task.started_at = "running", None, time.time()
    task.process = ProcessRef.of(process.pid)
    task.save()

    events: list[Event] = []
    errors: list[bytes] = []
    with task.log_path.open("ab", buffering=0) as log:
        readers = [
            threading.Thread(target=_read, args=(process.stdout, log, events, None), daemon=True),
            threading.Thread(target=_read, args=(process.stderr, log, None, errors), daemon=True),
        ]
        writer = threading.Thread(target=_write, args=(process.stdin, plan.stdin.encode("utf-8")), daemon=True)
        for thread in (*readers, writer):
            thread.start()
        exit_code = _supervise(task, process)
        for thread in readers:
            # Not for ever: a program the agent left running in the background keeps the pipe open.
            thread.join(timeout=5)
    return adapter.parse(list(events), b"".join(errors).decode("utf-8", "replace"), exit_code)


def _supervise(task: Task, process: subprocess.Popen[bytes]) -> int:
    assert task.started_at
    deadline = task.started_at + task.timeout_minutes * 60
    while True:
        with contextlib.suppress(subprocess.TimeoutExpired):
            return process.wait(timeout=_POLL_SECONDS)
        if task.cancel_requested:
            stop = Stop("cancelled", "Cancelled while running.")
        elif time.time() > deadline:
            stop = Stop("failed", f"Stopped after {task.timeout_minutes:g} minutes.")
        else:
            continue
        ref = task.process or ProcessRef(process.pid, 0)
        kill_tree(ref)
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(timeout=5)
        kill_tree(ref, force=True)
        raise stop


def _read(stream: IO[bytes], log: IO[bytes], events: list[Event] | None, errors: list[bytes] | None) -> None:
    for line in stream:
        with contextlib.suppress(ValueError):  # The log is closed once the agent itself has ended.
            log.write(line)
        if errors is not None:
            errors.append(line)
            del errors[:-500]
        if events is not None:
            with contextlib.suppress(ValueError):
                event: Any = json.loads(line)
                if isinstance(event, dict):
                    events.append(event)


def _write(stream: IO[bytes], data: bytes) -> None:
    with contextlib.suppress(OSError):  # The program may end before it has read everything.
        stream.write(data)
        stream.close()
