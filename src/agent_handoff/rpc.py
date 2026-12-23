from __future__ import annotations

import json
import queue
import threading
import time
from dataclasses import dataclass
from typing import Any

from .config import AgentId, HandoffError
from .process import PROGRAMS, kill_tree, spawn_agent
from .store import ProcessRef

_TIMEOUT_SECONDS = 20


@dataclass
class Message:
    method: str
    params: Any = None
    notification: bool = False


def rpc(agent: AgentId, args: list[str], cwd: str, messages: list[Message]) -> Any:
    """Sends messages in order to an agent's own JSON-RPC server and returns the last one's result."""
    process = spawn_agent(agent, args, cwd)
    ref = ProcessRef.of(process.pid)
    assert process.stdin and process.stdout and process.stderr
    lines: queue.Queue[bytes | None] = queue.Queue()

    def read(stream: Any, keep: bool) -> None:
        for line in stream:
            if keep:
                lines.put(line)
        if keep:
            lines.put(None)

    threading.Thread(target=read, args=(process.stdout, True), daemon=True).start()
    threading.Thread(target=read, args=(process.stderr, False), daemon=True).start()
    deadline = time.monotonic() + _TIMEOUT_SECONDS
    result = None
    try:
        for number, message in enumerate(messages):
            body: dict[str, Any] = {"jsonrpc": "2.0", "method": message.method}
            if message.params is not None:
                body["params"] = message.params
            if not message.notification:
                body["id"] = number
            process.stdin.write(json.dumps(body).encode() + b"\n")
            process.stdin.flush()
            if not message.notification:
                result = _answer(lines, number, deadline, agent)
        return result
    except OSError as err:
        raise HandoffError(f"{PROGRAMS[agent]} closed the connection.") from err
    finally:
        if ref:
            kill_tree(ref)


def _answer(lines: queue.Queue[bytes | None], number: int, deadline: float, agent: AgentId) -> Any:
    while True:
        try:
            line = lines.get(timeout=max(0.0, deadline - time.monotonic()))
        except queue.Empty:
            raise HandoffError(f"{PROGRAMS[agent]} did not answer in {_TIMEOUT_SECONDS} seconds.") from None
        if line is None:
            raise HandoffError(f"{PROGRAMS[agent]} closed the connection.")
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if not isinstance(message, dict) or "method" in message or message.get("id") != number:
            continue
        if message.get("error"):
            raise HandoffError(f"{PROGRAMS[agent]}: {message['error'].get('message')}")
        return message.get("result")
