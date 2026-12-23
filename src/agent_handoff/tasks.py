from __future__ import annotations

import shutil
import time
from pathlib import Path

import anyio

from .agents import ADAPTERS
from .config import AgentId, HandoffError, load_config
from .process import PROGRAMS, find_agent, kill_tree, spawn_worker
from .store import Task, create_task, list_tasks, load_task

_KEEP_DAYS = 14


def resolve_project(cwd: str) -> str:
    path = Path(cwd)
    if not path.is_absolute():
        raise HandoffError(f'cwd must be an absolute path, not "{cwd}".')
    path = path.resolve()
    if not path.is_dir():
        raise HandoffError(f"The folder {cwd} does not exist.")
    if path in (Path(path.anchor), Path.home().resolve()):
        raise HandoffError(f"cwd must be a project folder, not {cwd}.")
    return str(path)


def require_agent(agent: AgentId) -> None:
    config = load_config()
    if not config.agent(agent).enabled:
        raise HandoffError(f"{ADAPTERS[agent].name} is turned off in the agent-handoff configuration.")
    if not find_agent(config, agent):
        raise HandoffError(f'{ADAPTERS[agent].name} is not installed here (no "{PROGRAMS[agent]}" program found).')


def send_task(task: Task, prompt: str) -> Task:
    """Records a task and starts a separate process that carries it out."""
    require_agent(task.agent)
    task.cwd = resolve_project(task.cwd)
    task.inputs = list(dict.fromkeys(task.inputs))
    for task_id in task.inputs:
        load_task(task_id)
    limit = load_config().max_per_hour
    if sum(time.time() - other.created_at < 3600 for other in list_tasks()) >= limit:
        raise HandoffError(
            f"The limit of {limit} tasks an hour is reached. It protects the user's plans from a runaway "
            "exchange. Tell the user, who can raise max_per_hour in the agent-handoff configuration."
        )
    _prune()
    task = create_task(task, prompt)
    spawn_worker(task.id, task.folder)
    return task


async def wait_for_tasks(task_ids: list[str], seconds: float) -> list[Task]:
    deadline = anyio.current_time() + seconds
    while True:
        tasks = [load_task(task_id) for task_id in task_ids]
        left = deadline - anyio.current_time()
        if left <= 0 or all(task.finished for task in tasks):
            return tasks
        await anyio.sleep(min(0.4, left))


async def cancel_task(task_id: str) -> Task:
    task = load_task(task_id)
    if task.finished:
        if task.process:
            kill_tree(task.process)  # Its worker died, but the agent it started may still be running.
        return task
    task.request_cancel()
    return (await wait_for_tasks([task_id], 10))[0]


def _prune() -> None:
    oldest = time.time() - _KEEP_DAYS * 86_400
    for task in list_tasks():
        if task.finished and (task.finished_at or task.created_at) < oldest:
            shutil.rmtree(task.folder, ignore_errors=True)
