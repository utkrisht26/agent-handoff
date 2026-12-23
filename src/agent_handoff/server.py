from __future__ import annotations

import os
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from functools import wraps
from typing import Annotated, Any

import anyio
import anyio.to_thread
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from . import __version__
from .agents import ADAPTERS
from .agents.base import one_line
from .config import AGENT_IDS, SERVER_NAME, AgentId, HandoffError, load_config
from .process import TASK_ENV, agent_version, find_agent
from .store import Access, Resume, Task, list_tasks, load_task
from .tasks import cancel_task as stop_task
from .tasks import require_agent, resolve_project, wait_for_tasks
from .tasks import send_task as start_task

_MAX_RESULT_CHARS = 40_000

HOST = os.environ.get("HANDOFF_HOST")
"""Which agent started this server. `setup` records it at registration."""

# Claude Code allows a call to stay quiet for 30 minutes. Codex ends one after 60 seconds by default.
MAX_WAIT = float(os.environ.get("HANDOFF_MAX_WAIT") or (1500 if HOST == "claude" else 50))

INSTRUCTIONS = """\
Hands work to the other coding agents on this computer (Claude Code, Codex, Antigravity) and brings their results \
back. Each agent runs under the user's own sign-in.

You decide which agent does what, from what the user asked for. This server never chooses one.

- send_task gives an agent a task and returns a task ID at once. The agent has not seen this conversation, so put \
everything it needs in the task.
- To pass one agent's result to another, send the second task right away with input_from set to the first task's ID. \
It starts by itself when the first is done and receives the result, so do not copy the text over or wait in between.
- get_tasks waits for tasks and returns their results. Wait for the last task in a chain and report its result, so \
that the user need not step in.
- reply continues with the same agent in the same session, for example to have it fix what another agent found.
- ask_session asks a question of an earlier session, which answers from everything it already knows.

Use access "write" only when the task is to change files."""

# These end up as program arguments, so nothing that could be read as an option gets through.
FlagValue = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/\[\]-]*$")]
Cwd = Annotated[str, Field(description="Absolute path of the project folder.")]
Wait = Annotated[
    float,
    Field(ge=0, description=f"Seconds to wait for the result before returning, at most {MAX_WAIT:g}."),
]
InputFrom = Annotated[
    list[str] | None,
    Field(description="IDs of tasks whose results this task needs. They may still be running."),
]

server = MCPServer(SERVER_NAME, version=__version__, instructions=INSTRUCTIONS, log_level="WARNING")


def tool(description: str, **hints: Any) -> Callable[[Callable[..., Awaitable[str]]], Any]:
    """Registers a tool whose problems come back as text the calling model can act on."""

    def register(run: Callable[..., Awaitable[str]]) -> Any:
        @wraps(run)
        async def guarded(*args: Any, **kwargs: Any) -> str:
            try:
                return await run(*args, **kwargs)
            except HandoffError as err:
                raise ToolError(str(err)) from err

        return server.tool(description=description, annotations=ToolAnnotations(**hints), structured_output=False)(
            guarded
        )

    return register


def _refuse_inside_task() -> None:
    if os.environ.get(TASK_ENV):
        raise HandoffError(
            "You are carrying out a hand-off task yourself, and a task cannot start others. Finish it, and name any "
            "work another agent should do in your final message."
        )


def describe(task: Task, with_result: bool) -> str:
    seconds = (task.finished_at or time.time()) - (task.started_at or task.created_at)
    lines = [f"{task.id} | {ADAPTERS[task.agent].name} | {task.status} | {seconds:.0f}s | {task.title}"]
    if task.note:
        lines.append(f"Now: {task.note}")
    if task.status == "running" and task.log_path.exists():
        lines.append(f"Last sign of activity: {time.time() - task.log_path.stat().st_mtime:.0f}s ago")
    if task.error:
        lines.append(f"Error: {task.error}")
    lines += [f"Warning: {warning}" for warning in task.warnings]
    if not (with_result and task.finished):
        return "\n".join(lines)
    if task.changed_files:
        lines.append(f"Files that changed during the task: {', '.join(task.changed_files[:100])}")
        lines.append(f"Files as they were before it: git commit {task.snapshot}")
    elif task.changed_files is not None:
        lines.append("No files changed during the task.")
    output = task.output
    if len(output) > _MAX_RESULT_CHARS:
        lines += ["", output[:_MAX_RESULT_CHARS], "", f"[Cut here. The full result is in {task.output_path}]"]
    elif output:
        lines += ["", output]
    elif task.status == "failed":
        lines.append(f"Full log: {task.log_path}")
    return "\n".join(lines)


async def _report(task_ids: list[str], seconds: float) -> str:
    tasks = await wait_for_tasks(task_ids, min(seconds, MAX_WAIT))
    text = "\n\n---\n\n".join(describe(task, True) for task in tasks)
    unfinished = [task.id for task in tasks if not task.finished]
    if not unfinished:
        return text
    waiting_for = ", ".join(unfinished)
    return f"{text}\n\nNot finished yet. Call get_tasks with wait_seconds {MAX_WAIT:g} to wait for {waiting_for}."


@tool("Lists the coding agents on this computer that can receive tasks.", readOnlyHint=True, openWorldHint=False)
async def list_agents() -> str:
    config = load_config()
    lines: dict[AgentId, str] = {}

    async def look_up(agent: AgentId) -> None:
        if not config.agent(agent).enabled:
            state = "turned off in the configuration"
        elif not find_agent(config, agent):
            state = "not installed"
        else:
            version = await anyio.to_thread.run_sync(agent_version, agent, os.getcwd())
            state = f"installed, version {version or 'unknown'}"
        you = ", the agent you are" if agent == HOST else ""
        lines[agent] = f"- {agent} ({ADAPTERS[agent].name}){you}: {state}"

    async with anyio.create_task_group() as group:
        for agent in AGENT_IDS:
            group.start_soon(look_up, agent)
    return "\n".join(lines[agent] for agent in AGENT_IDS)


@tool(
    "Sends a task to a coding agent, which runs it in the background in a new session of its own. Returns a task ID. "
    "Use input_from to give it the results of other tasks.",
    readOnlyHint=False,
    destructiveHint=True,
    openWorldHint=True,
)
async def send_task(
    agent: Annotated[AgentId, Field(description="Who does the task.")],
    task: Annotated[
        str,
        Field(min_length=1, description="Everything the agent needs to know. It has not seen this conversation."),
    ],
    cwd: Cwd,
    access: Annotated[Access, Field(description='"read" to look and answer, "write" to change files in the project.')],
    input_from: InputFrom = None,
    title: Annotated[str | None, Field(max_length=100, description="A few words naming the task.")] = None,
    model: Annotated[
        FlagValue | None, Field(description="A model name the agent accepts. Leave out for the agent's default.")
    ] = None,
    effort: Annotated[
        FlagValue | None,
        Field(description="Reasoning effort, such as low or high. Leave out for the agent's default."),
    ] = None,
    wait_seconds: Wait = 0,
) -> str:
    _refuse_inside_task()
    sent = start_task(
        Task(
            agent=agent,
            title=one_line(title or task, 80),
            cwd=cwd,
            access=access,
            timeout_minutes=load_config().timeout_minutes,
            model=model,
            effort=effort,
            inputs=input_from or [],
            sender=HOST,
        ),
        task,
    )
    return await _report([sent.id], wait_seconds)


@tool(
    "Sends another message to the agent that did a finished task, in the same session, so it still knows its earlier "
    "work. Returns a new task ID.",
    readOnlyHint=False,
    destructiveHint=True,
    openWorldHint=True,
)
async def reply(
    task_id: str,
    message: Annotated[str, Field(min_length=1)],
    access: Annotated[Access | None, Field(description="Same as the earlier task when left out.")] = None,
    input_from: InputFrom = None,
    wait_seconds: Wait = 0,
) -> str:
    _refuse_inside_task()
    earlier = load_task(task_id)
    if not earlier.finished:
        raise HandoffError(f"{earlier.id} is still {earlier.status}. Wait for it first.")
    if not earlier.session_id:
        raise HandoffError(f"{earlier.id} has no session to continue. Send a new task.")
    sent = start_task(
        Task(
            agent=earlier.agent,
            title=one_line(message, 80),
            cwd=earlier.cwd,
            access=access or earlier.access,
            timeout_minutes=load_config().timeout_minutes,
            model=earlier.model,
            effort=earlier.effort,
            inputs=input_from or [],
            resume=Resume(earlier.session_id, fork=False),
            sender=HOST,
        ),
        message,
    )
    return await _report([sent.id], wait_seconds)


@tool(
    "Returns the state and results of tasks. With wait_seconds it waits until all of them are finished. Without IDs "
    "it lists the most recent tasks.",
    readOnlyHint=True,
    openWorldHint=False,
)
async def get_tasks(task_ids: Annotated[list[str] | None, Field(max_length=20)] = None, wait_seconds: Wait = 0) -> str:
    if task_ids:
        return await _report(task_ids, wait_seconds)
    return "\n".join(describe(task, False) for task in list_tasks()[:15]) or "There are no tasks yet."


@tool(
    "Stops a task. Files it already changed stay changed.",
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)
async def cancel_task(task_id: str) -> str:
    return describe(await stop_task(task_id), True)


@tool(
    "Lists an agent's recent sessions in a project, newest first, including ones the user started.",
    readOnlyHint=True,
    openWorldHint=False,
)
async def list_sessions(agent: AgentId, cwd: Cwd, limit: Annotated[int, Field(ge=1, le=50)] = 15) -> str:
    require_agent(agent)
    project = resolve_project(cwd)
    sessions = await anyio.to_thread.run_sync(ADAPTERS[agent].list_sessions, project, limit)
    lines = []
    for session in sessions:
        when = "unknown date"
        if session.updated_at:
            when = datetime.fromtimestamp(session.updated_at, UTC).strftime("%Y-%m-%d %H:%M UTC")
        lines.append(f"{session.id} | {when} | {session.title}")
    return "\n".join(lines) or f"{ADAPTERS[agent].name} has no sessions in {project}."


@tool(
    "Asks a question of an earlier session, which answers from everything in it. Use it to get context from another "
    "chat. Claude Code and Codex answer in a copy, so the session itself is unchanged. Antigravity cannot copy, so "
    "there the question is added to the conversation. Returns a task ID.",
    readOnlyHint=False,
    destructiveHint=False,
    openWorldHint=True,
)
async def ask_session(
    agent: AgentId,
    session_id: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$", description="From list_sessions.")],
    question: Annotated[str, Field(min_length=1)],
    cwd: Cwd,
    wait_seconds: Wait = 0,
) -> str:
    _refuse_inside_task()
    sent = start_task(
        Task(
            agent=agent,
            title=one_line(question, 80),
            cwd=cwd,
            access="read",
            timeout_minutes=load_config().timeout_minutes,
            resume=Resume(session_id, fork=agent != "antigravity"),
            sender=HOST,
        ),
        f"Answer this from what you already know in this conversation:\n\n{question}",
    )
    return await _report([sent.id], wait_seconds)
