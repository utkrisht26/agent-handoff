from __future__ import annotations

import json
import re
from pathlib import Path

import psutil
import pytest

from agent_handoff.redact import redact

pytestmark = pytest.mark.anyio


async def test_a_chain_passes_results_and_changed_files_on(workspace):
    async with workspace.connect() as agent:
        build = await agent.send("antigravity", "Build it. SLEEP:1 WRITE:page.html SAY:built-the-page", "write")
        review = await agent.send("claude", "Review it. SAY:looks-good", input_from=[build])
        text = await agent.wait(review)
    assert "| done |" in text
    assert "looks-good" in text
    first, second = workspace.runs()
    assert (first["kind"], second["kind"]) == ("agy", "claude")
    assert second["cwd"] == str(workspace.project)
    assert second["prompt"].startswith("Hand-off from Claude Code: Review it")
    assert "## Antigravity: Build it" in second["prompt"]
    assert "built-the-page" in second["prompt"]
    assert "- added page.html" in second["prompt"]


async def test_results_of_several_tasks_reach_the_one_that_needs_them(workspace):
    async with workspace.connect() as agent:
        one = await agent.send("codex", "SAY:from-codex SLEEP:1")
        two = await agent.send("antigravity", "SAY:from-agy")
        await agent.wait(await agent.send("claude", "Compare", input_from=[one, two]))
    prompt = next(run["prompt"] for run in workspace.runs() if run["kind"] == "claude")
    assert "from-codex" in prompt and "from-agy" in prompt


async def test_a_failure_stops_the_rest_of_the_chain_and_says_why(workspace):
    async with workspace.connect() as agent:
        one = await agent.send("codex", "FAIL:usage-limit-reached")
        two = await agent.send("claude", "Never runs", input_from=[one])
        three = await agent.send("antigravity", "Never runs either", input_from=[two])
        text = await agent.wait(one, two, three)
    assert "Error: usage-limit-reached" in text
    assert f'Not started, because {one} ended as "failed".' in text
    assert f'Not started, because {two} ended as "skipped".' in text
    assert len(workspace.runs()) == 1


@pytest.mark.parametrize(
    ("name", "kind", "access", "flags"),
    [
        ("claude", "claude", "read", "--permission-mode dontAsk --disallowedTools Edit,Write,NotebookEdit"),
        ("claude", "claude", "write", "--permission-mode auto"),
        ("codex", "codex", "read", "--sandbox read-only"),
        ("codex", "codex", "write", "--approve-for-me"),
        ("antigravity", "agy", "read", "--mode plan"),
        ("antigravity", "agy", "write", "--mode auto"),
    ],
)
async def test_access_maps_to_the_right_flags(workspace, name, kind, access, flags):
    async with workspace.connect() as agent:
        await agent.wait(await agent.send(name, "x", access, model="some-model", effort="high"))
    [run] = workspace.runs()
    args = " ".join(run["args"])
    assert run["kind"] == kind
    assert flags in args
    assert "--model some-model --effort high" in args
    assert not re.search("dangerously|bypass", args)
    rule = "You may change files" if access == "write" else "Do not change any files"
    assert rule in run["prompt"]


@pytest.mark.parametrize("name", ["claude", "codex", "antigravity"])
async def test_reply_continues_the_session_and_ask_session_leaves_the_original_alone(workspace, name):
    async with workspace.connect() as agent:
        first = await agent.send(name, "x")
        await agent.wait(first)
        assert "| done |" in await agent.call("reply", task_id=first, message="Fix that", wait_seconds=30)
        question = {"session_id": "old-1", "question": "Why?", "cwd": agent.project, "wait_seconds": 30}
        assert "| done |" in await agent.call("ask_session", agent=name, **question)
    new, again, asked = (" ".join(run["args"]) for run in workspace.runs())
    if name == "claude":
        session = re.search(r"--session-id ([0-9a-f-]{36})$", new)[1]
        assert again.endswith(f"--resume {session}")
        assert re.search(r"--resume old-1 --fork-session --session-id [0-9a-f-]{36}$", asked)
        assert session not in asked
    elif name == "codex":
        assert again.endswith(" resume codex-thread -")
        assert asked.endswith(" fork old-1 -")
    else:
        assert again.endswith("--conversation agy-conversation")
        assert asked.endswith("--conversation old-1")


async def test_writers_in_one_project_take_turns_and_readers_do_not_wait(workspace):
    async with workspace.connect() as agent:
        one = await agent.send("codex", "SLEEP:2", "write")
        await agent.wait_until_running(one)
        two = await agent.send("claude", "x", "write")
        reader = await agent.send("antigravity", "x")
        assert "| done |" in await agent.wait(reader)
        assert f"Now: waiting for {one}" in await agent.call("get_tasks", task_ids=[two])
        await agent.wait(one, two)
    start = {run["kind"]: run["start"] for run in workspace.runs()}
    assert start["claude"] - start["codex"] >= 2


async def test_a_write_task_records_its_changes_and_the_state_before_it(workspace):
    (workspace.project / "a.txt").write_text("uncommitted work\n", "utf-8")
    (workspace.project / "staged.txt").write_text("staged\n", "utf-8")
    workspace.git("add", "staged.txt")
    async with workspace.connect() as agent:
        text = await agent.wait(await agent.send("codex", "WRITE:a.txt", "write"))
    assert "Files that changed during the task: modified a.txt\n" in text
    commit = re.search(r"git commit (\w+)", text)[1]
    assert workspace.git("show", f"{commit}:a.txt") == "uncommitted work\n"
    assert workspace.git("diff", "--cached", "--name-only") == "staged.txt\n"
    assert len(workspace.git("log", "--all", "--oneline").splitlines()) == 1


async def test_a_project_without_git_works(workspace):
    plain = workspace.root / "plain folder"
    plain.mkdir()
    async with workspace.connect() as agent:
        text = await agent.wait(await agent.send("codex", "WRITE:new.txt", "write", cwd=str(plain)))
    assert "| done |" in text
    assert (plain / "new.txt").exists()


async def test_cancel_stops_the_agent_and_what_depends_on_it(workspace):
    async with workspace.connect() as agent:
        one = await agent.send("codex", "SLEEP:60 WRITE:never.txt", "write")
        two = await agent.send("claude", "x", input_from=[one])
        await agent.wait_until_running(one)
        process = json.loads((workspace.home / "tasks" / one / "task.json").read_text("utf-8"))["process"]
        assert "| cancelled |" in await agent.call("cancel_task", task_id=one)
        assert "| skipped |" in await agent.wait(two)
    assert not psutil.pid_exists(process["pid"])


async def test_a_crashed_task_is_reported_and_does_not_block_the_project(workspace):
    async with workspace.connect() as agent:
        one = await agent.send("codex", "SLEEP:60", "write")
        await agent.wait_until_running(one)
        state = json.loads((workspace.home / "tasks" / one / "task.json").read_text("utf-8"))
        psutil.Process(state["worker"]["pid"]).kill()
        assert "stopped unexpectedly" in await agent.wait(one)
        assert "| done |" in await agent.wait(await agent.send("claude", "x", "write"))
        await agent.call("cancel_task", task_id=one)
    psutil.wait_procs([psutil.Process(pid) for pid in [state["process"]["pid"]] if psutil.pid_exists(pid)], timeout=5)
    assert not psutil.pid_exists(state["process"]["pid"])


async def test_a_task_that_takes_too_long_is_stopped(workspace):
    workspace.configure(timeout_minutes=0.02)
    async with workspace.connect() as agent:
        text = await agent.wait(await agent.send("claude", "SLEEP:60"))
    assert "| failed |" in text and "Stopped after 0.02 minutes." in text


async def test_a_program_left_running_does_not_hold_up_the_result(workspace):
    async with workspace.connect() as agent:
        text = await agent.call(
            "send_task", agent="codex", task="LINGER", access="read", cwd=agent.project, wait_seconds=15
        )
    assert "| done |" in text


async def test_a_task_goes_on_after_the_session_that_sent_it_is_gone(workspace):
    async with workspace.connect() as agent:
        task = await agent.send("codex", "SLEEP:2 SAY:still-here")
    async with workspace.connect() as agent:
        assert "still-here" in await agent.wait(task)


async def test_a_task_cannot_send_tasks(workspace):
    async with workspace.connect(AGENT_HANDOFF_TASK="codex-aaaaaa") as agent:
        text = await agent.fail("send_task", agent="claude", task="x", cwd=agent.project, access="read")
    assert "cannot start others" in text


async def test_a_runaway_exchange_hits_the_hourly_limit(workspace):
    workspace.configure(max_per_hour=1)
    async with workspace.connect() as agent:
        await agent.send("claude", "x")
        text = await agent.fail("send_task", agent="claude", task="x", cwd=agent.project, access="read")
    assert "limit of 1 tasks an hour" in text


async def test_agents_run_on_the_plan_and_outside_the_calling_session(workspace):
    hidden = ["ANTHROPIC_API_KEY", "CODEX_API_KEY", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_REMOTE_SESSION_ID"]
    async with workspace.connect(OTHER="kept", **dict.fromkeys(hidden, "value")) as agent:
        await agent.wait(await agent.send("claude", "x"))
    env = workspace.runs()[0]["env"]
    assert not set(hidden) & set(env)
    assert env["OTHER"] == "kept"
    assert env["AGENT_HANDOFF_TASK"].startswith("claude-")


async def test_modules_in_the_project_are_not_imported(workspace):
    for name in ("json", "mcp", "psutil"):
        (workspace.project / f"{name}.py").write_text("raise SystemExit('imported from the project')\n", "utf-8")
    async with workspace.connect() as agent:
        assert "| done |" in await agent.wait(await agent.send("codex", "x"))


async def test_bad_calls_come_back_as_errors_the_model_can_act_on(workspace):
    cases = [
        ({"cwd": "relative"}, "absolute path"),
        ({"cwd": str(workspace.root / "missing")}, "does not exist"),
        ({"cwd": str(Path.home())}, "must be a project folder"),
        ({"input_from": ["codex-zzzzzz"]}, 'no task "codex-zzzzzz"'),
        ({"input_from": ["../../etc"]}, "is not a task ID"),
        ({"model": "--dangerously-skip-permissions"}, "model"),
    ]
    async with workspace.connect() as agent:
        for args, expected in cases:
            call = {"agent": "claude", "task": "x", "cwd": agent.project, "access": "read", **args}
            assert expected in await agent.fail("send_task", **call)
        workspace.configure(disabled="codex")
        call = {"agent": "codex", "task": "x", "cwd": agent.project, "access": "read"}
        assert "turned off" in await agent.fail("send_task", **call)
        assert "codex (Codex): turned off" in await agent.call("list_agents")
        (workspace.home / "config.json").write_text('{"max_runing": 2}', "utf-8")
        assert "max_runing" in await agent.fail("list_agents")


async def test_an_empty_answer_fails_a_read_task(workspace):
    async with workspace.connect() as agent:
        text = await agent.wait(await agent.send("claude", "SILENT"))
    assert "| failed |" in text and "without a final message" in text


async def test_secrets_are_removed_from_results(workspace):
    async with workspace.connect() as agent:
        text = await agent.wait(await agent.send("codex", f"SAY:token=ghp_{'a1B2' * 9}"))
    assert "\ntoken=[redacted secret]" in text
    assert "1 value(s) that looked like secrets" in text
    assert redact("task-abcdefghijklmnopqrstuvwxyz sk-short")[1] == 0


async def test_text_in_any_language_survives(workspace):
    async with workspace.connect() as agent:
        text = await agent.wait(await agent.send("claude", "SAY:नमस्ते-✓-日本"))
    assert "नमस्ते-✓-日本" in text
