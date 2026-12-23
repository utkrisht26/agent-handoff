from __future__ import annotations

import json
import os
import subprocess

from .agents import ADAPTERS
from .config import AGENT_IDS, SERVER_NAME, AgentId, config_path, load_config, private_dir
from .process import WINDOWS, agent_version, desktop_app_claude, find_agent, self_command, spawn_agent

_HINTS: dict[AgentId, str] = {
    "claude": f"""\
  To stop it asking before each hand-off, add "mcp__{SERVER_NAME}" to permissions.allow in
  ~/.claude/settings.json""",
    "codex": f"""\
  Codex ends a tool call after 60 seconds. To let it wait longer and not ask before each hand-off, add this
  under [mcp_servers.{SERVER_NAME}] in ~/.codex/config.toml:
    tool_timeout_sec = 1800
    default_tools_approval_mode = "approve"
  and this under [mcp_servers.{SERVER_NAME}.env]:
    HANDOFF_MAX_WAIT = "1500\"""",
    "antigravity": f"""\
  To stop it asking before each hand-off, add "mcp({SERVER_NAME}/*)" to permissions.allow in
  ~/.gemini/antigravity-cli/settings.json
  Google restricts use of Antigravity sign-ins by third-party tools and has suspended accounts for it.
  This only runs the official agy program, but check Google's terms before relying on it.""",
}

_NOT_FOUND: dict[AgentId, str] = {
    "claude": """
  If you use the Claude desktop app, start a local session in its Code tab once, so that it downloads
  Claude Code, and run this again. Or install Claude Code: https://code.claude.com/docs/en/setup""",
}


def _add_args(agent: AgentId) -> list[str]:
    env = ["--env", f"HANDOFF_HOST={agent}"]
    command = ["--", *self_command()]
    if agent == "claude":
        return ["mcp", "add", "--scope", "user", SERVER_NAME, *env, *command]
    if agent == "codex":
        return ["mcp", "add", SERVER_NAME, *env, *command]
    return ["mcp", "add", *env, SERVER_NAME, *command]


def _remove_args(agent: AgentId) -> list[str]:
    scope = ["--scope", "user"] if agent == "claude" else []
    return ["mcp", "remove", *scope, SERVER_NAME]


def _run(agent: AgentId, args: list[str]) -> tuple[int, str]:
    process = spawn_agent(agent, args, os.getcwd())
    try:
        out, err = process.communicate(timeout=60)
    except subprocess.TimeoutExpired:
        process.kill()
        return 1, "It did not finish within 60 seconds."
    return process.returncode, (out + err).decode("utf-8", "replace").strip()


def _claude_notes(program: str) -> str:
    notes = ""
    if program == desktop_app_claude():
        notes += "  Uses the copy that came with the Claude desktop app.\n"
    _, output = _run("claude", ["auth", "status"])
    try:
        signed_in = json.loads(output)["loggedIn"]
    except (ValueError, KeyError, TypeError):
        return notes  # A version that reports it in another way.
    if not signed_in:
        # The desktop app keeps its own sign-in, which programs outside it cannot use.
        shell, call = ("PowerShell", "& ") if WINDOWS else ("a terminal", "")
        notes += f"""\
  ONE STEP LEFT: Claude can send tasks, but cannot be given any yet, because Claude Code is not signed in.
  A sign-in in the Claude desktop app does not count here. Run this once in {shell}:
    {call}"{program}" auth login
"""
    return notes


def setup(remove: bool) -> bool:
    """Registers the server with every installed agent, or undoes that. Returns whether all went well."""
    config = load_config()
    if not remove:
        private_dir()
        saved = json.loads(config_path().read_text("utf-8")) if config_path().exists() else {}
        saved["path"] = os.environ.get("PATH", "")
        config_path().write_text(json.dumps(saved, indent=2) + "\n", "utf-8")
    ok = True
    for agent in AGENT_IDS:
        name = ADAPTERS[agent].name
        if not config.agent(agent).enabled:
            print(f"- {name}: turned off in {config_path()}, skipped")
            continue
        program = find_agent(config, agent)
        if not program:
            print(f"- {name}: not found, skipped{_NOT_FOUND.get(agent, '')}")
            continue
        # Removing first makes a second setup replace the entry. It fails harmlessly when there is none.
        code, _ = _run(agent, _remove_args(agent))
        if remove:
            print(f"- {name}: {'was not registered' if code else 'removed'}")
            continue
        code, output = _run(agent, _add_args(agent))
        if code:
            ok = False
            print(f"- {name}: could not register\n    " + output.replace("\n", "\n    "))
            continue
        notes = _claude_notes(program) if agent == "claude" else ""
        print(f"- {name} {agent_version(agent, os.getcwd()) or ''}: registered\n{notes}{_HINTS[agent]}")
    if not remove:
        print("\nRestart any agent that is open, so that it picks up the server.")
        print("In the Claude desktop app, quit it fully, reopen it and start a new local session in the Code tab.")
    return ok
