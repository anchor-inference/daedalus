"""A stand-in for the `claude` binary in the Agent SDK's stream-json mode: a real child process that
the real SDK starts, initialises and talks its control protocol with, playing a scenario.

The scenario is a JSON file named by `FAKE_CLAUDE_SCENARIO`; everything the SDK writes to the fake,
its command line, and the answers it gives to the fake's control requests go to the log named by
`FAKE_CLAUDE_LOG`, one JSON object a line. `FAKE_CLAUDE_VERSION` changes what `--version` says.

Scenario keys:

- `turns`: one list of steps per user message that starts a turn, in order. A turn with no script
  ends at once with a plain result.

A step is `{"emit": frame}` (written to stdout), `{"call": request}` (a control request to the SDK,
such as `can_use_tool` or `mcp_message`, whose answer is waited for and logged), or `{"wait":
"user"}` / `{"wait": "interrupt"}`. In a frame, `"$SESSION"` is the session id from the command
line, `"$UUID"` the uuid of the message that started the turn, and `"$UUIDS"` the list of every
message the turn has taken in.
"""

from __future__ import annotations

import json
import os
import queue
import sys
import threading
from typing import Any


class Fake:
    def __init__(self, scenario: dict[str, Any], log_path: str, argv: list[str]) -> None:
        self.turns = list(scenario.get("turns") or [])
        self.log = open(log_path, "a", buffering=1)  # noqa: SIM115 — open for the life of the process
        self.inbox: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self.users: list[dict[str, Any]] = []
        self.session = _flag(argv, "--session-id") or _flag(argv, "--resume") or "no-session"
        self.taken: list[str] = []
        self.next_id = 0
        self.record({"argv": argv, "pid": os.getpid(), "env": {k: v for k, v in os.environ.items() if k.startswith("CLAUDE_CONFIG")}})

    def record(self, entry: dict[str, Any]) -> None:
        self.log.write(json.dumps(entry) + "\n")

    def send(self, message: dict[str, Any]) -> None:
        sys.stdout.write(json.dumps(message) + "\n")
        sys.stdout.flush()

    def fill(self, frame: Any) -> Any:
        if frame == "$SESSION":
            return self.session
        if frame == "$UUID":
            return self.taken[0] if self.taken else None
        if frame == "$UUIDS":
            return list(self.taken)
        if isinstance(frame, dict):
            return {key: self.fill(value) for key, value in frame.items()}
        if isinstance(frame, list):
            return [self.fill(value) for value in frame]
        return frame

    def read(self) -> None:
        for line in sys.stdin:
            if line.strip():
                self.inbox.put(json.loads(line))
        self.inbox.put(None)

    def pump(self, wanted: Any = None) -> dict[str, Any]:
        """Take what the SDK sends, answering its control requests, until `wanted` matches one."""
        while True:
            message = self.inbox.get()
            if message is None:
                sys.exit(0)
            self.record({"in": message})
            kind = message.get("type")
            if kind == "control_request":
                request = message.get("request") or {}
                self.send({"type": "control_response", "response": {"subtype": "success", "request_id": message["request_id"], "response": {"commands": [], "models": []} if request.get("subtype") == "initialize" else {}}})
            elif kind == "user":
                self.users.append(message)
            if wanted is not None and wanted(message):
                return message
            if wanted is None and kind == "user":
                return message

    def run(self) -> None:
        threading.Thread(target=self.read, daemon=True).start()
        while True:
            first = self.users.pop(0) if self.users else None
            if first is None:
                self.pump()
                first = self.users.pop(0)
            self.taken = [first.get("uuid")]
            steps = self.turns.pop(0) if self.turns else [{"emit": RESULT}]
            for step in steps:
                self.step(step)

    def step(self, step: dict[str, Any]) -> None:
        if "emit" in step:
            self.send(self.fill(step["emit"]))
        elif "call" in step:
            self.next_id += 1
            ident = f"cli_{self.next_id}"
            request = self.fill(step["call"])
            self.send({"type": "control_request", "request_id": ident, "request": request})
            answer = self.pump(lambda m: m.get("type") == "control_response" and (m.get("response") or {}).get("request_id") == ident)
            name = request.get("subtype")
            if name == "mcp_message":
                name = f"mcp:{(request.get('message') or {}).get('method')}"
            self.record({"answer": name, "response": answer.get("response")})
        elif step.get("wait") == "user":
            if not self.users:
                self.pump()
            message = self.users.pop(0)
            self.taken.append(message.get("uuid"))
        elif step.get("wait") == "interrupt":
            self.pump(lambda m: m.get("type") == "control_request" and (m.get("request") or {}).get("subtype") == "interrupt")


RESULT = {
    "type": "result", "subtype": "success", "duration_ms": 5, "duration_api_ms": 4, "is_error": False,
    "num_turns": 1, "session_id": "$SESSION", "stop_reason": "end_turn", "total_cost_usd": 0.0,
    "usage": {"input_tokens": 3, "output_tokens": 2, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0},
    "result": "", "uuid": "result-plain", "terminal_reason": "completed", "user_message_uuid": "$UUID", "user_message_uuids": "$UUIDS",
}


def _flag(argv: list[str], name: str) -> str | None:
    for index, arg in enumerate(argv):
        if arg == name and index + 1 < len(argv):
            return argv[index + 1]
        if arg.startswith(name + "="):
            return arg.split("=", 1)[1]
    return None


def main() -> None:
    if sys.argv[1:2] in (["--version"], ["-v"]):
        print(os.environ.get("FAKE_CLAUDE_VERSION") or "2.1.345 (Claude Code)")
        return
    with open(os.environ["FAKE_CLAUDE_SCENARIO"]) as handle:
        scenario = json.load(handle)
    Fake(scenario, os.environ["FAKE_CLAUDE_LOG"], sys.argv[1:]).run()


if __name__ == "__main__":
    main()
