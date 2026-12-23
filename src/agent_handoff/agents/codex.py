from __future__ import annotations

from .. import __version__
from ..config import SERVER_NAME, AgentId
from ..rpc import Message, rpc
from .base import Event, RunPlan, RunRequest, RunResult, SessionInfo, last, last_line, one_line


class Codex:
    id: AgentId = "codex"
    name = "Codex"
    login_hint = "Run `codex login`."

    def plan(self, request: RunRequest, prompt: str) -> RunPlan:
        args = ["exec", "--json", "--skip-git-repo-check"]
        if request.access == "write":
            # Workspace sandbox, with a reviewer model deciding on requests to go beyond it.
            args.append("--approve-for-me")
        else:
            args += ["--sandbox", "read-only"]
        # Codex starts MCP servers without this task's environment, so the marker that stops a task from
        # sending tasks would not arrive. The command makes the entry valid when it is not registered.
        args += ["-c", f"mcp_servers.{SERVER_NAME}.command=python", "-c", f"mcp_servers.{SERVER_NAME}.enabled=false"]
        if request.model:
            args += ["--model", request.model]
        if request.effort:
            args += ["--effort", request.effort]
        if request.resume:
            args += ["fork" if request.resume.fork else "resume", request.resume.session_id]
        return RunPlan([*args, "-"], prompt)

    def parse(self, events: list[Event], stderr: str, exit_code: int) -> RunResult:
        started = last(events, "type", "thread.started")
        session_id = started.get("thread_id") if started else None
        failure = last(events, "type", "turn.failed")
        if failure or exit_code or not last(events, "type", "turn.completed"):
            error = ((failure or {}).get("error") or {}).get("message")
            error = error or (last(events, "type", "error") or {}).get("message")
            error = error or last_line(stderr) or f"codex exited with code {exit_code}"
            return RunResult(session_id=session_id, error=error)
        items = [event.get("item") or {} for event in events if event.get("type") == "item.completed"]
        messages = [item.get("text") or "" for item in items if item.get("type") == "agent_message"]
        declined = sum(item.get("status") == "declined" for item in items)
        warnings = [f"Codex had {declined} command(s) declined"] if declined else []
        return RunResult(messages[-1] if messages else "", session_id, warnings=warnings)

    def list_sessions(self, cwd: str, limit: int) -> list[SessionInfo]:
        client = {"name": SERVER_NAME, "title": None, "version": __version__}
        sources = ["cli", "vscode", "exec", "appServer"]
        result = rpc(
            self.id,
            ["app-server"],
            cwd,
            [
                Message("initialize", {"clientInfo": client, "capabilities": None}),
                Message("initialized", notification=True),
                Message("thread/list", {"cwd": cwd, "limit": limit, "sortKey": "updated_at", "sourceKinds": sources}),
            ],
        )
        return [
            SessionInfo(
                thread["id"],
                one_line(thread.get("name") or thread.get("preview") or "(untitled)"),
                thread.get("updatedAt"),
            )
            for thread in result["data"]
        ]
