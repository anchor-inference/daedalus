"""A stand-in for `codex app-server`: a real child process on stdio that plays a scenario.

The scenario is a JSON file named by `FAKE_CODEX_SCENARIO`. Every message the client sends is
written to the log named by `FAKE_CODEX_LOG`, one JSON object a line, beside the client's answers to
the server's own requests, so a test reads back exactly what crossed the pipe.

Scenario keys, all optional:

- `version`: the Codex version the `initialize` reply names (default 0.167.0).
- `account`: the `account/read` reply (default: signed in with a ChatGPT plan).
- `thread`: the id `thread/start` gives (default `thread-1`).
- `errors`: method → `{code, message}`, answered instead of the usual reply.
- `refuse_dynamic_tools`: a `thread/start` carrying `dynamicTools` is refused, as a server without
  the experimental API would refuse it.
- `turns`: one list of steps per `turn/start`, in order.
- `compact`: the steps played after `thread/compact/start`.

A step is `{"notify": method, "params": {...}}`, `{"request": method, "params": {...}}` (sent,
and the client's answer waited for), or `{"wait": method}` (wait for the client to send that
request, which is answered as usual). `$THREAD` and `$TURN` in a step are the thread and the
running turn.
"""

from __future__ import annotations

import json
import os
import queue
import sys
import threading
from typing import Any

SIGNED_IN = {"account": {"type": "chatgpt", "email": None, "planType": "pro", "workspaceName": None}, "requiresOpenaiAuth": True}


class Server:
    def __init__(self, scenario: dict[str, Any], log_path: str) -> None:
        self.scenario = scenario
        self.log = open(log_path, "a", buffering=1)  # noqa: SIM115 — open for the life of the process
        self.inbox: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self.thread = str(scenario.get("thread") or "thread-1")
        self.turn = ""
        self.turns = list(scenario.get("turns") or [])
        self.started_turns = 0
        self.next_id = 0
        self.deferred: list[dict[str, Any]] = []

    def record(self, entry: dict[str, Any]) -> None:
        self.log.write(json.dumps(entry) + "\n")

    def send(self, message: dict[str, Any]) -> None:
        sys.stdout.write(json.dumps(message) + "\n")
        sys.stdout.flush()

    def fill(self, value: Any) -> Any:
        text = json.dumps(value).replace("$THREAD", self.thread).replace("$TURN", self.turn)
        return json.loads(text)

    def read(self) -> None:
        for line in sys.stdin:
            line = line.strip()
            if line:
                self.inbox.put(json.loads(line))
        self.inbox.put(None)

    def next_message(self) -> dict[str, Any] | None:
        message = self.inbox.get()
        if message is not None:
            self.record({"in": message})
        return message

    def run(self) -> None:
        threading.Thread(target=self.read, daemon=True).start()
        while True:
            message = self.deferred.pop(0) if self.deferred else self.next_message()
            if message is None:
                return
            self.handle(message, in_turn=False)

    def handle(self, message: dict[str, Any], *, in_turn: bool) -> None:
        method = message.get("method")
        if method is None or "id" not in message:
            return  # a notification, or an answer nobody waits for
        if method == "turn/start" and in_turn:
            # A second turn while one plays: answered after it, as Codex would queue it.
            self.deferred.append(message)
            return
        error = (self.scenario.get("errors") or {}).get(method)
        if method == "thread/start" and self.scenario.get("refuse_dynamic_tools") and (message.get("params") or {}).get("dynamicTools"):
            error = {"code": -32600, "message": "dynamicTools requires the experimentalApi capability"}
        if error:
            self.send({"id": message["id"], "error": error})
            return
        reply, then = self.reply(method, message.get("params") or {})
        self.send({"id": message["id"], "result": reply})
        if then is not None:
            self.play(then)

    def reply(self, method: str, params: dict[str, Any]) -> tuple[Any, list[dict[str, Any]] | None]:
        if method == "initialize":
            version = self.scenario.get("version") or "0.167.0"
            # As codex-cli 0.167.0 answered on this machine, with the home folder replaced.
            return {"userAgent": f"daedalus/{version} (Ubuntu 24.4.0; x86_64) xterm-256color (daedalus; 1)", "codexHome": "/home/you/.codex", "platformFamily": "unix", "platformOs": "linux"}, None
        if method == "account/read":
            return self.scenario.get("account", SIGNED_IN), None
        if method == "thread/start":
            return {"thread": {"id": self.thread, "status": {"type": "idle"}}, "model": params.get("model") or "gpt-5.6-luna", "reasoningEffort": None}, None
        if method == "thread/resume":
            self.thread = str(params.get("threadId"))
            return {"thread": {"id": self.thread, "status": {"type": "idle"}}, "model": params.get("model") or "gpt-5.6-luna"}, None
        if method == "turn/start":
            self.started_turns += 1
            self.turn = f"turn-{self.started_turns}"
            steps = self.turns.pop(0) if self.turns else [
                {"notify": "turn/started", "params": {"threadId": "$THREAD", "turn": {"id": "$TURN", "status": "inProgress"}}},
                {"notify": "turn/completed", "params": {"threadId": "$THREAD", "turn": {"id": "$TURN", "status": "completed"}}},
            ]
            return {"turn": {"id": self.turn, "items": [], "itemsView": "notLoaded", "status": "inProgress", "error": None}}, steps
        if method == "turn/steer":
            return {"turnId": self.turn}, None
        if method == "thread/compact/start":
            return {}, list(self.scenario.get("compact") or [])
        return {}, None

    def play(self, steps: list[dict[str, Any]]) -> None:
        for step in steps:
            step = self.fill(step)
            if "notify" in step:
                self.send({"method": step["notify"], "params": step.get("params") or {}})
            elif "request" in step:
                self.next_id += 1
                ident = f"srv-{self.next_id}"
                self.send({"id": ident, "method": step["request"], "params": step.get("params") or {}})
                answer = self.wait(lambda m, ident=ident: m.get("id") == ident and "method" not in m)
                self.record({"answer": step["request"], "result": answer.get("result"), "error": answer.get("error")})
            elif "wait" in step:
                self.wait(lambda m, method=step["wait"]: m.get("method") == method)

    def wait(self, wanted: Any) -> dict[str, Any]:
        while True:
            message = self.next_message()
            if message is None:
                sys.exit(0)
            self.handle(message, in_turn=True)
            if wanted(message):
                return message


def main() -> None:
    if sys.argv[1:2] == ["--version"]:
        print("codex-cli 0.167.0")
        return
    with open(os.environ["FAKE_CODEX_SCENARIO"]) as handle:
        scenario = json.load(handle)
    server = Server(scenario, os.environ["FAKE_CODEX_LOG"])
    server.record({"argv": sys.argv[1:], "env": {k: v for k, v in os.environ.items() if k.startswith(("DAEDALUS_", "CODEX_", "FAKE_"))}})
    server.run()


if __name__ == "__main__":
    main()
