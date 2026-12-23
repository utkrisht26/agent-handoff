from __future__ import annotations

import json
import os
import re
import uuid
from pathlib import Path

from ..config import AgentId
from .base import Event, RunPlan, RunRequest, RunResult, SessionInfo, last, last_line, one_line


class Claude:
    id: AgentId = "claude"
    name = "Claude Code"
    login_hint = "The Claude desktop app's sign-in does not count here. `agent-handoff setup` shows how to sign in."

    def plan(self, request: RunRequest, prompt: str) -> RunPlan:
        args = ["-p", "--output-format", "stream-json", "--verbose", "--strict-mcp-config"]
        if request.access == "write":
            # Auto mode has a classifier review each action, in place of a person.
            args += ["--permission-mode", "auto"]
        else:
            args += ["--permission-mode", "dontAsk", "--disallowedTools", "Edit,Write,NotebookEdit"]
        if request.model:
            args += ["--model", request.model]
        if request.effort:
            args += ["--effort", request.effort]
        for folder in request.read_dirs:
            args += ["--add-dir", str(folder)]
        if request.resume:
            args += ["--resume", request.resume.session_id]
            if request.resume.fork:
                args.append("--fork-session")
        if not request.resume or request.resume.fork:
            # Set explicitly, so that a run can never take over the session it was sent from.
            args += ["--session-id", str(uuid.uuid4())]
        return RunPlan(args, prompt)

    def parse(self, events: list[Event], stderr: str, exit_code: int) -> RunResult:
        result = last(events, "type", "result")
        session_id = next((e["session_id"] for e in reversed(events) if e.get("session_id")), None)
        if not result:
            error = last_line(stderr) or f"claude exited with code {exit_code} and no result"
            return RunResult(session_id=session_id, error=error)
        denied = sorted({str(d.get("tool_name")) for d in result.get("permission_denials") or []})
        warnings = [f"Claude Code was not allowed to use: {', '.join(denied)}"] if denied else []
        text = result.get("result") or ""
        if result.get("is_error") or result.get("subtype") != "success":
            error = text or "; ".join(result.get("errors") or []) or f'run ended with "{result.get("subtype")}"'
            return RunResult(session_id=session_id, error=error, warnings=warnings)
        return RunResult(text, session_id, warnings=warnings)

    def list_sessions(self, cwd: str, limit: int) -> list[SessionInfo]:
        config_dir = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
        folder = config_dir / "projects" / re.sub(r"[^A-Za-z0-9]", "-", cwd)
        files = sorted(folder.glob("*.jsonl"), key=lambda file: file.stat().st_mtime, reverse=True)
        return [SessionInfo(file.stem, _title(file), file.stat().st_mtime) for file in files[:limit]]


def _title(file: Path) -> str:
    named = generated = first_prompt = ""
    with file.open(encoding="utf-8", errors="replace") as lines:
        for line in lines:
            # Parsing only the lines that can hold a title keeps long transcripts cheap.
            if '-title"' not in line and (first_prompt or '"type":"user"' not in line):
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue  # Still being written.
            if entry.get("type") == "custom-title":
                named = entry.get("customTitle") or named
            elif entry.get("type") == "ai-title":
                generated = entry.get("aiTitle") or generated
            elif entry.get("type") == "user" and not entry.get("isMeta") and not first_prompt:
                content = (entry.get("message") or {}).get("content") or ""
                if isinstance(content, list):
                    content = next((part["text"] for part in content if part.get("type") == "text"), "")
                first_prompt = content
    return one_line(named or generated or first_prompt or "(untitled)")
