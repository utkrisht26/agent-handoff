from __future__ import annotations

import contextlib
import hashlib
import json
import os
from dataclasses import asdict
from pathlib import Path

from .config import private_dir
from .store import ProcessRef


class Lock:
    """A lock held by a running task, shared between processes through a file."""

    def __init__(self, key: str, task_id: str) -> None:
        self._file = private_dir("locks") / hashlib.sha256(key.encode()).hexdigest()[:24]
        me = ProcessRef.of(os.getpid())
        assert me
        self._mine = json.dumps({"task": task_id, "process": asdict(me)})

    def acquire(self) -> str | None:
        """Takes the lock, or returns the ID of the task that holds it."""
        # Linking a complete file into place means nobody ever reads a half-written lock.
        draft = self._beside("draft")
        draft.write_text(self._mine, "utf-8")
        try:
            os.link(draft, self._file)
            return None
        except FileExistsError:
            return self._holder()
        finally:
            draft.unlink()

    def release(self) -> None:
        with contextlib.suppress(OSError):
            if self._file.read_text("utf-8") == self._mine:
                self._file.unlink()

    def _beside(self, suffix: str) -> Path:
        return self._file.with_name(f"{self._file.name}.{os.getpid()}.{suffix}")

    def _holder(self) -> str:
        try:
            text = self._file.read_text("utf-8")
        except OSError:
            return "another task"  # Released a moment ago: the caller tries again.
        holder = json.loads(text)
        if not ProcessRef(**holder["process"]).find():
            # Move the dead lock aside, and put it back if someone replaced it in the meantime.
            aside = self._beside("stale")
            with contextlib.suppress(OSError):
                self._file.replace(aside)
                if aside.read_text("utf-8") != text:
                    os.link(aside, self._file)
            aside.unlink(missing_ok=True)
        return holder["task"]
