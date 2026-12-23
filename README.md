# agent-handoff

Lets the coding agents on your computer hand work to each other: Claude Code, Codex and Antigravity. You tell
one of them what you want. It sends tasks to the others, passes results along, and reports back to you.

It is a local MCP server and only carries messages. **The agents decide who does what, from your instructions.**
Each one runs as its own official program under your own sign-in. This project never reads or stores credentials.

## What has been tested

This is an early version. So far it has only been run on Linux.

| | Status |
| --- | --- |
| Claude Code 2.1.357 | Works: tasks, unattended edits, follow-ups and questions to earlier sessions. |
| Claude desktop app | The app's own copy of Claude Code is found and used, tested on Linux with a copy of its folder layout. **Not tried with the app itself yet.** |
| Codex 0.180.0 | The real program works, but only with a stand-in for OpenAI's model, not with a signed-in account. |
| Antigravity 1.6.3 | **Has not completed a real task yet.** It registers, accepts the options used and reports a missing sign-in. |
| Windows and macOS | **Not tested.** There is code for both. |

If something fails, please open an issue with the output of `agent-handoff show <task id>`. Check it for private
details first.

## Install

Needs Python 3.11 or later, [uv](https://docs.astral.sh/uv/) (or pipx), and at least two of the agents installed
and signed in.

```bash
uv tool install git+https://github.com/utkrisht26/agent-handoff
agent-handoff setup
```

From a copy of this repository, `uv tool install .` does the same.

If the command is not found, run `uv tool update-shell` and open a new terminal.

`setup` registers the server with every agent it finds, through that agent's own `mcp add` command. It also prints
the setting that stops each agent from asking you before every hand-off. Restart any agent that is open.
`agent-handoff setup --remove` undoes the registration.

### With the Claude desktop app

The Code tab uses the same settings as Claude Code in a terminal, so `setup` covers it too. Afterwards, quit the app
fully, reopen it and start a new **local** session. Cloud sessions run on another computer and cannot reach your agents.

The app comes with its own copy of Claude Code and its own sign-in, and other programs cannot use that sign-in. So
without a separate Claude Code install, Claude can send tasks to other agents straight away, but they cannot send tasks
to Claude until you sign in once more. `setup` prints the command for that.

## Use

Talk to any of the agents as usual:

> Have Antigravity build the settings page. When it is done, have Codex write tests for it, then review both
> yourself and get whatever you find fixed.

> Ask my last Codex session in this project why we dropped the cache, then plan the change with that in mind.

| Tool | What it does |
| --- | --- |
| `send_task` | Gives an agent a task. `input_from` passes on the results of other tasks, even ones still running. |
| `get_tasks` | Waits for tasks and returns their results. |
| `reply` | Sends a follow-up to the same agent in the same session. |
| `list_sessions`, `ask_session` | Finds an earlier session, yours included, and asks it a question. |
| `cancel_task`, `list_agents` | Stops a task. Shows which agents are available. |

To look for yourself: `agent-handoff tasks`, `agent-handoff show <id>` and `agent-handoff cancel <id>`.

## What an unattended agent may do

Nobody is there to approve anything, so each task is sent as `read` or `write`:

| | `read` | `write` |
| --- | --- | --- |
| Claude Code | `dontAsk` mode, editing tools off | `auto` mode |
| Codex | `read-only` sandbox | workspace sandbox with automatic review |
| Antigravity | `plan` mode | `auto` mode |

An action that is not allowed is refused, and most refusals show up as a warning on the task. Rules you set in an
agent's own settings still apply. The "skip all permissions" options are never used.

- **Changes happen in your project folder**, not in a copy. In a Git repository, each write task records the files
  it changed and a commit of how things were before, uncommitted work included. To go back:
  `git restore --source=<commit> -- <file>`. Git may clean these commits up after about two weeks.
- **One writer at a time** per project. Other write tasks wait.
- **Tasks cannot send tasks**, so agents cannot call each other in circles.
- **Results go from one company's model to another's.** Common key formats are removed from them first, but not
  every secret looks like one.

## Settings

Optional, in `~/.agent-handoff/config.json`:

```json
{
  "max_running": 4,
  "max_per_hour": 40,
  "timeout_minutes": 45,
  "keep_api_keys": false,
  "agents": {
    "antigravity": { "enabled": false },
    "codex": { "command": "/path/to/codex", "args": ["--effort", "high"] }
  }
}
```

`ANTHROPIC_API_KEY` and `CODEX_API_KEY` are hidden from the agents, because they would bill the API and not your
plan. Set `keep_api_keys` to `true` to pass them on. Tasks and logs are kept in `~/.agent-handoff/tasks` for 14 days.

## Good to know

- **Antigravity accounts:** Google restricts the use of Antigravity sign-ins by third-party tools, and people have
  reported suspensions. This runs only the official `agy` program, but check Google's terms before you rely on it.
- **Antigravity sessions cannot be copied**, so `ask_session` adds your question to the conversation itself. With
  Claude Code and Codex the original stays as it was.
- **It does not write into a chat you have open.** Every task gets its own session, which you can open later with
  the agent's resume command.
- **Codex ends a tool call after 60 seconds** by default and then has to ask again. `setup` prints how to raise that.

## Development

`uv run pytest` runs the server against stand-in agents in `tests/fake_agent.py`. Each agent's flags and output
format are in one file under `src/agent_handoff/agents`. To add another agent, add a file there and list it in
`ADAPTERS`, its ID in `AgentId` in `config.py` and `_ID` in `store.py`, its program in `PROGRAMS` in `process.py`, and
its registration in `setup.py`.

## License

[MIT](LICENSE)
