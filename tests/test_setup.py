"""Finding Claude Code when only the Claude desktop app is installed, and registering with it."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from agent_handoff import process
from agent_handoff.config import Config
from agent_handoff.setup import setup

FAKE = Path(__file__).with_name("fake_agent.py")


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A computer with no agent on its PATH."""
    monkeypatch.setattr(process.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(process, "_search_path", lambda config: str(tmp_path / "bin"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "AppData/Local"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "AppData/Roaming"))
    monkeypatch.setenv("AGENT_HANDOFF_HOME", str(tmp_path / "handoff"))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    return tmp_path


def on(monkeypatch, system: str) -> None:
    monkeypatch.setattr(process, "WINDOWS", system == "windows")
    monkeypatch.setattr(process, "MACOS", system == "macos")


def program(file: Path, text: str = "") -> str:
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text, "utf-8")
    file.chmod(0o755)
    return str(file)


@pytest.mark.parametrize(
    ("system", "path"),
    [
        ("windows", "AppData/Local/Claude-Data/claude_abc/claude-code/2.1.345/b1/claude.exe"),
        ("windows", "AppData/Local/Packages/Claude_abc/LocalCache/Roaming/Claude/claude-code/2.1.345/claude.exe"),
        ("windows", "AppData/Roaming/Claude/claude-code/2.1.345/claude.exe"),
        ("macos", "Library/Application Support/Claude/claude-code/2.1.345/b1/claude.app/Contents/MacOS/claude"),
        ("macos", "Library/Application Support/Claude/claude-code/2.1.345/claude.app/Contents/MacOS/claude"),
        ("linux", ".config/Claude/claude-code/2.1.345/claude"),
    ],
)
def test_the_desktop_apps_copy_is_found(home, monkeypatch, system, path):
    on(monkeypatch, system)
    assert process.find_agent(Config(), "claude") is None
    copy = program(home / path)
    assert process.find_agent(Config(), "claude") == copy
    assert process.find_agent(Config(), "codex") is None


def test_the_newest_copy_wins_and_an_unfinished_download_is_ignored(home, monkeypatch):
    on(monkeypatch, "windows")
    root = home / "AppData/Roaming/Claude/claude-code"
    newest = program(root / "2.1.10/claude.exe")
    program(root / "2.1.9/claude.exe")
    (root / "2.1.11").mkdir()
    assert process.find_agent(Config(), "claude") == newest


def test_a_separate_install_wins_but_the_app_launcher_does_not(home, monkeypatch):
    on(monkeypatch, "windows")
    apps, bin_folder = home / "Microsoft/WindowsApps", home / "bin"
    monkeypatch.setattr(process, "_search_path", lambda config: process.os.pathsep.join([str(apps), str(bin_folder)]))
    program(apps / "claude.exe")
    copy = program(home / "AppData/Roaming/Claude/claude-code/2.1.345/claude.exe")
    assert process.find_agent(Config(), "claude") == copy
    installed = program(bin_folder / "claude.exe")
    assert process.find_agent(Config(), "claude") == installed


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in program is a shell script")
@pytest.mark.parametrize("signed_in", [True, False])
def test_setup_registers_with_only_the_desktop_app(home, monkeypatch, capsys, signed_in):
    on(monkeypatch, "linux")
    log = home / "fake.log"
    monkeypatch.setenv("FAKE_LOG", str(log))
    if not signed_in:
        monkeypatch.setenv("FAKE_SIGNED_OUT", "1")
    script = f'#!/bin/sh\nexec "{sys.executable}" "{FAKE}" claude "$@"\n'
    copy = program(home / ".config/Claude/claude-code/2.1.345/claude", script)

    assert setup(remove=False)
    text = capsys.readouterr().out
    assert "- Claude Code 1.6.3: registered\n  Uses the copy that came with the Claude desktop app." in text
    assert (f'"{copy}" auth login' in text) is not signed_in
    calls = [json.loads(line)["args"] for line in log.read_text("utf-8").splitlines()]
    assert ["mcp", "add", "--scope", "user", "handoff"] in [call[:5] for call in calls]


def test_setup_says_what_to_do_when_claude_code_is_missing(home, capsys):
    assert setup(remove=False)
    text = capsys.readouterr().out
    assert "- Claude Code: not found, skipped\n  If you use the Claude desktop app" in text
    assert "- Codex: not found, skipped\n" in text
