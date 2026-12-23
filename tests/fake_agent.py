"""Stands in for an agent program. Speaks the output format of the program it is named after, and does what the
markers in the prompt say: SLEEP:<seconds>, WRITE:<file>, FAIL:<message>, SAY:<text>, LINGER, SILENT."""

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

kind, *args = sys.argv[1:]
if args[:1] == ["--version"]:
    print(f"{kind} 1.6.3")
    sys.exit()
if args[:1] in (["mcp"], ["auth"]):
    with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as log:
        log.write(json.dumps({"kind": kind, "args": args}) + "\n")
    if args[0] == "auth":
        print(json.dumps({"loggedIn": "FAKE_SIGNED_OUT" not in os.environ}))
    sys.exit()

prompt = sys.stdin.buffer.read().decode("utf-8")
if kind == "agy":
    prompt = json.loads(prompt)["message"]["content"]
run = {"kind": kind, "args": args, "prompt": prompt, "cwd": os.getcwd(), "start": time.time(), "env": dict(os.environ)}
with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps(run) + "\n")

task = prompt.split("# Task\n")[1].split("# Results from other agents")[0]


def marker(name):
    match = re.search(rf"{name}:(\S+)", task)
    return match and match[1]


def after(flag):
    return args[args.index(flag) + 1] if flag in args else None


def emit(**event):
    print(json.dumps(event), flush=True)


if "LINGER" in task:  # Leaves a program behind that keeps the output pipe open.
    subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)"])
time.sleep(float(marker("SLEEP") or 0))
if marker("WRITE"):
    Path(marker("WRITE")).write_text(f"by {kind}\n", "utf-8")
failure = marker("FAIL")
text = "" if "SILENT" in task else marker("SAY") or f"{kind} did it"

if kind == "claude":
    session = after("--session-id") or after("--resume")
    emit(type="system", subtype="init", session_id=session)
    emit(type="result", subtype="success", is_error=bool(failure), result=failure or text, session_id=session)
elif kind == "codex":
    emit(type="thread.started", thread_id=after("resume") or "codex-thread")
    if failure:
        emit(type="turn.failed", error={"message": failure})
    else:
        emit(type="item.completed", item={"type": "agent_message", "text": "Working on it"})
        emit(type="item.completed", item={"type": "agent_message", "text": text})
        emit(type="turn.completed", usage={})
else:
    session = after("--conversation") or "agy-conversation"
    emit(event="init", conversation_id=session)
    status = "ERROR" if failure else "SUCCESS"
    emit(event="result", result={"conversation_id": session, "status": status, "error": failure, "response": text})
sys.exit(1 if failure else 0)
