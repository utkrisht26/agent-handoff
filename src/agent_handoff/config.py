from __future__ import annotations

import os
from pathlib import Path
from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, ValidationError

AgentId = Literal["claude", "codex", "antigravity"]
AGENT_IDS: tuple[AgentId, ...] = get_args(AgentId)

SERVER_NAME = "handoff"
"""Name this server is registered under in every agent."""


class HandoffError(Exception):
    """A problem to explain to whoever made the call."""


class AgentSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    command: str | None = None
    """Path to the agent's own program. Found automatically when left out."""
    args: list[str] = []
    """Extra flags added to every run of this agent."""
    enabled: bool = True


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str | None = None
    """PATH recorded by `setup`, because desktop apps start servers with a minimal one."""
    agents: dict[AgentId, AgentSettings] = {}
    max_running: int = Field(default=4, ge=1)
    """Tasks running at once, over all agents. Others wait."""
    max_per_hour: int = Field(default=40, ge=1)
    """Stops a runaway conversation between agents from draining a plan."""
    timeout_minutes: float = Field(default=45, gt=0)
    keep_api_keys: bool = False
    """Keep ANTHROPIC_API_KEY and CODEX_API_KEY, which would bill the API and not the plan."""

    def agent(self, agent: AgentId) -> AgentSettings:
        return self.agents.get(agent) or AgentSettings()


def home_dir() -> Path:
    return Path(os.environ.get("AGENT_HANDOFF_HOME") or Path.home() / ".agent-handoff")


def private_dir(*parts: str) -> Path:
    """Creates a folder inside the home folder, which only the user can open."""
    home = home_dir()
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder = home.joinpath(*parts)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    return folder


def config_path() -> Path:
    return home_dir() / "config.json"


def load_config() -> Config:
    try:
        text = config_path().read_text("utf-8")
    except FileNotFoundError:
        return Config()
    try:
        return Config.model_validate_json(text)
    except ValidationError as err:
        problems = "; ".join(f"{'.'.join(map(str, e['loc'])) or 'file'}: {e['msg']}" for e in err.errors())
        raise HandoffError(f"{config_path()} is not valid: {problems}") from err
