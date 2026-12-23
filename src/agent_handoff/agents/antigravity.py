from __future__ import annotations

import json
import re
from datetime import datetime

from ..config import AgentId
from ..rpc import Message, rpc
from .base import Event, RunPlan, RunRequest, RunResult, SessionInfo, last, last_line, one_line


class Antigravity:
    id: AgentId = "antigravity"
    name = "Antigravity"
    login_hint = "Run `agy login`."

    def plan(self, request: RunRequest, prompt: str) -> RunPlan:
        args = []
        version = re.match(r"(\d+)\.(\d+)", request.version or "")
        if version and (int(version[1]), int(version[2])) >= (1, 6):
            # From 1.6 a run may attach to a shared server, which would not see this task's environment.
            args.append("--no-server")
        args += ["--input-format", "stream-json", "--output-format", "stream-json", "--disable-slash-commands"]
        args += ["--mode", "auto" if request.access == "write" else "plan"]
        if request.model:
            args += ["--model", request.model]
        if request.effort:
            args += ["--effort", request.effort]
        for folder in request.read_dirs:
            args += ["--add-dir", str(folder)]
        if request.resume:
            # There is no fork option, so a question to an existing conversation is added to it.
            args += ["--conversation", request.resume.session_id]
        return RunPlan(args, json.dumps({"event": "user", "message": {"content": prompt}}) + "\n")

    def parse(self, events: list[Event], stderr: str, exit_code: int) -> RunResult:
        result = (last(events, "event", "result") or {}).get("result") or {}
        started = last(events, "event", "init") or {}
        session_id = result.get("conversation_id") or started.get("conversation_id")
        # Denied tools do not fail the run: they are only reported on stderr.
        refusal = re.compile(r"denied|not allowed|requires approval", re.IGNORECASE)
        warnings = [one_line(line, 300) for line in stderr.splitlines() if refusal.search(line)][:5]
        if result.get("status") != "SUCCESS":
            error = result.get("error") or last_line(stderr) or f"agy exited with code {exit_code}"
            return RunResult(session_id=session_id, error=error, warnings=warnings)
        return RunResult(result.get("response") or "", session_id, warnings=warnings)

    def list_sessions(self, cwd: str, limit: int) -> list[SessionInfo]:
        result = rpc(
            self.id,
            ["acp"],
            cwd,
            [
                Message("initialize", {"protocolVersion": 1, "clientCapabilities": {}}),
                Message("session/list", {"cwd": cwd}),
            ],
        )
        return [
            SessionInfo(
                session["sessionId"],
                one_line(session.get("title") or "(untitled)"),
                datetime.fromisoformat(session["updatedAt"]).timestamp() if session.get("updatedAt") else None,
            )
            for session in result["sessions"][:limit]
        ]
