from __future__ import annotations

import json
import os
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from mcp import Client, StdioServerParameters

FAKE = Path(__file__).with_name("fake_agent.py")
PROGRAMS = {"claude": "claude", "codex": "codex", "antigravity": "agy"}


@pytest.fixture
def anyio_backend():
    return "asyncio"


class Session:
    """What an agent sees of the server."""

    def __init__(self, client: Client, project: Path) -> None:
        self.client = client
        self.project = str(project)

    async def call(self, tool: str, **args) -> str:
        result = await self.client.call_tool(tool, args)
        assert not result.is_error, result.content[0].text
        return result.content[0].text

    async def fail(self, tool: str, **args) -> str:
        result = await self.client.call_tool(tool, args)
        assert result.is_error, result.content[0].text
        return result.content[0].text

    async def send(self, agent: str, task: str, access: str = "read", **args) -> str:
        text = await self.call("send_task", agent=agent, task=task, access=access, **{"cwd": self.project, **args})
        return text.split(" ")[0]

    async def wait(self, *ids: str) -> str:
        return await self.call("get_tasks", task_ids=list(ids), wait_seconds=30)

    async def wait_until_running(self, task_id: str) -> None:
        import anyio

        while "| running |" not in await self.call("get_tasks", task_ids=[task_id]):
            await anyio.sleep(0.1)


class Workspace:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.home = root / "home"
        self.project = root / "project"
        self.log = root / "fake.log"
        self.home.mkdir()
        self.project.mkdir()
        self.log.touch()
        self.commands = {agent: self._program(name) for agent, name in PROGRAMS.items()}
        self.configure()
        self.git("init", "-q")
        (self.project / "a.txt").write_text("original\n", "utf-8")
        self.git("add", "-A")
        self.git("-c", "user.name=test", "-c", "user.email=test@example.com", "commit", "-qm", "first")

    def _program(self, name: str) -> str:
        if sys.platform == "win32":
            file = self.root / f"{name}.cmd"
            file.write_text(f'@"{sys.executable}" "{FAKE}" {name} %*\n', "utf-8")
        else:
            file = self.root / name
            file.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE}" {name} "$@"\n', "utf-8")
            file.chmod(0o755)
        return str(file)

    def configure(self, disabled: str | None = None, **settings) -> None:
        agents = {agent: {"command": command} for agent, command in self.commands.items()}
        if disabled:
            agents[disabled] = {"enabled": False}
        config = {"agents": agents, "max_per_hour": 1000, **settings}
        (self.home / "config.json").write_text(json.dumps(config), "utf-8")

    def git(self, *args: str) -> str:
        return subprocess.run(["git", *args], cwd=self.project, check=True, capture_output=True, text=True).stdout

    def runs(self) -> list[dict]:
        return [json.loads(line) for line in self.log.read_text("utf-8").splitlines()]

    @asynccontextmanager
    async def connect(self, **env: str):
        server = StdioServerParameters(
            command=sys.executable,
            args=["-P", "-m", "agent_handoff"],
            cwd=str(self.project),
            env={
                **{name: value for name, value in os.environ.items() if name != "AGENT_HANDOFF_TASK"},
                "AGENT_HANDOFF_HOME": str(self.home),
                "FAKE_LOG": str(self.log),
                "HANDOFF_HOST": "claude",
                **env,
            },
        )
        async with Client(server) as client:
            yield Session(client, self.project)


@pytest.fixture
def workspace(tmp_path: Path) -> Workspace:
    return Workspace(tmp_path.resolve())
