from __future__ import annotations

import contextlib
import os
import re
import signal
import subprocess
import sys
from pathlib import Path

import psutil

from .config import AgentId, Config, HandoffError, load_config
from .git import NO_WINDOW
from .store import ProcessRef

WINDOWS = sys.platform == "win32"
MACOS = sys.platform == "darwin"
PROGRAMS: dict[AgentId, str] = {"claude": "claude", "codex": "codex", "antigravity": "agy"}

TASK_ENV = "AGENT_HANDOFF_TASK"
"""Marks a process tree as belonging to a task, so that a task cannot start further tasks."""

# Identity of the session that called us. A child that kept these would act as part of it.
_SESSION_ENV = (
    "CLAUDECODE",
    "CLAUDE_CODE_SESSION_ID",
    "CLAUDE_CODE_CHILD_SESSION",
    "CLAUDE_CODE_ENTRYPOINT",
    "CLAUDE_CODE_MESSAGING_SOCKET",
    "CLAUDE_CODE_MESSAGING_TOKEN",
    "CLAUDE_CODE_BRIDGE_SESSION_ID",
    "CLAUDE_CODE_REMOTE_SESSION_ID",
)
_API_KEY_ENV = ("ANTHROPIC_API_KEY", "CODEX_API_KEY")


def _search_path(config: Config) -> str:
    home = Path.home()
    if WINDOWS:
        extra = [
            Path(os.environ.get("APPDATA", home), "npm"),
            Path(os.environ.get("LOCALAPPDATA", home), "agy", "bin"),
            home / ".local" / "bin",
        ]
    else:
        extra = [home / ".local" / "bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin")]
    joined = os.pathsep.join([os.environ.get("PATH", ""), config.path or "", *map(str, extra)])
    return os.pathsep.join(dict.fromkeys(part for part in joined.split(os.pathsep) if part))


def child_env(config: Config, task_id: str | None = None) -> dict[str, str]:
    hidden = _SESSION_ENV if config.keep_api_keys else _SESSION_ENV + _API_KEY_ENV
    env = {name: value for name, value in os.environ.items() if name not in hidden}
    env["PATH"] = _search_path(config)
    if task_id:
        env[TASK_ENV] = task_id
    return env


def find_agent(config: Config, agent: AgentId) -> str | None:
    """Path of an agent's own program. Does not use shutil.which, which looks in the current folder,
    and so in the user's project, first on Windows."""
    configured = config.agent(agent).command
    if configured:
        return configured if Path(configured).is_file() else None
    for folder in _search_path(config).split(os.pathsep):
        if agent == "claude" and Path(folder).name.lower() == "windowsapps":
            continue  # Older Claude desktop apps put a Claude.exe here that opens the app itself.
        for extension in (".exe", ".cmd", ".bat") if WINDOWS else ("",):
            file = Path(folder, PROGRAMS[agent] + extension)
            if file.is_absolute() and file.is_file() and os.access(file, os.X_OK):
                return str(file)
    return desktop_app_claude() if agent == "claude" else None


def desktop_app_claude() -> str | None:
    """The copy of Claude Code that the Claude desktop app downloads for its Code tab. It is not on the PATH,
    and its folder changes with every update, so this looks for the newest one each time."""
    home = Path.home()
    program = "claude"
    if WINDOWS:
        local = Path(os.environ.get("LOCALAPPDATA") or home / "AppData" / "Local")
        roaming = Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming")
        # The app has moved this folder over time, and Windows redirects it for packaged installs.
        roots = [
            *local.glob("Claude-Data/claude_*/claude-code"),
            *local.glob("Packages/Claude_*/LocalCache/Roaming/Claude/claude-code"),
            roaming / "Claude" / "claude-code",
        ]
        program = "claude.exe"
    elif MACOS:
        roots = [home / "Library" / "Application Support" / "Claude" / "claude-code"]
        program = "claude.app/Contents/MacOS/claude"
    else:
        roots = [Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "Claude" / "claude-code"]
    found = []
    for version in (folder for root in roots for folder in root.glob("[0-9]*")):
        number = [int(part) for part in re.findall(r"\d+", version.name)]
        # Newer apps put a build folder between the version and the program.
        for file in (version / program, *version.glob(f"*/{program}")):
            if file.is_file() and os.access(file, os.X_OK):
                found.append((number, file.stat().st_mtime, str(file)))
    return max(found)[2] if found else None


def spawn_agent(agent: AgentId, args: list[str], cwd: str, task_id: str | None = None) -> subprocess.Popen[bytes]:
    config = load_config()
    program = find_agent(config, agent)
    if not program:
        raise HandoffError(f"{PROGRAMS[agent]} was not found on this computer.")
    return subprocess.Popen(
        [program, *args],
        cwd=cwd,
        env=child_env(config, task_id),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=NO_WINDOW,
        # Its own process group, so that stopping it also stops whatever it started.
        start_new_session=not WINDOWS,
    )


def spawn_worker(task_id: str, folder: Path) -> None:
    """Starts the process that carries out a task, detached so that it outlives the calling session."""
    command = [*self_command(), "_work", task_id]
    if not WINDOWS:
        _spawn_silent(command, folder)
        return
    flags = NO_WINDOW | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    try:
        # The calling agent may hold its servers in a job object that ends everything inside with it.
        _spawn_silent(command, folder, flags | getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0))
    except OSError:
        _spawn_silent(command, folder, flags)


def _spawn_silent(command: list[str], folder: Path, flags: int = 0) -> None:
    subprocess.Popen(
        command,
        cwd=folder,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
        start_new_session=not WINDOWS,
    )


def self_command() -> list[str]:
    """How to run this program. -P keeps modules in the current folder, which is often the user's
    project, from being imported in place of the real ones."""
    return [sys.executable, "-P", "-m", "agent_handoff"]


def kill_tree(ref: ProcessRef, force: bool = False) -> None:
    process = ref.find()
    if WINDOWS:
        tree = [process, *process.children(recursive=True)] if process else []
        for member in tree:
            try:
                member.kill()
            except psutil.Error:
                continue
    elif process or force:
        # When forcing, the agent itself may be gone while programs it started are still in its group.
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(ref.pid, signal.SIGKILL if force else signal.SIGTERM)


def agent_version(agent: AgentId, cwd: str) -> str | None:
    try:
        process = spawn_agent(agent, ["--version"], cwd)
    except (HandoffError, OSError):
        return None
    try:
        out, _ = process.communicate(timeout=15)
    except subprocess.TimeoutExpired:
        process.kill()
        return None
    match = re.search(r"\d+\.\d+[\w.-]*", out.decode("utf-8", "replace"))
    return match.group() if match else None
