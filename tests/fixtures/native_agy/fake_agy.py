"""A stand-in for `agy acp` that the ACP adapter's tests run as a real child process.

It answers `initialize` with the reply recorded from agy 1.5.25 on a machine without a login
(`initialize.json` beside it), and everything after that from frames written to look like the ones
ACP defines and bb's recorded Antigravity runs show. What a prompt does is chosen by its first word,
so one process can play every scenario a test needs. Like the real `agy`, it starts the stdio MCP
servers `session/new` names and calls their tools itself.

Flags: `--log PATH` appends every frame it receives as JSON lines; `--resume ok|fail`, `--load ok|fail`
decide how a restore goes; `--signed-out` refuses `session/new` the way ACP says a client without a
login is refused; `--die-signed-out` exits before answering anything, saying why on stderr.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
INITIALIZE = json.loads((HERE / "initialize.json").read_text(encoding="utf-8"))["result"]
CONFIG_OPTIONS = [
    {"id": "model", "name": "Model", "category": "model", "type": "select", "currentValue": "gemini-3-pro",
     "options": [{"value": "gemini-3-pro", "name": "Gemini 3 Pro"}, {"value": "gemini-3-flash", "name": "Gemini 3 Flash"}]},
    {"id": "thinking", "name": "Thinking", "category": "thought_level", "type": "select", "currentValue": "high",
     "options": [{"value": "low", "name": "Low"}, {"value": "high", "name": "High"}]},
]

args = argparse.Namespace()
write_lock = threading.Lock()
answers: dict[int, dict] = {}
answered = threading.Condition()
cancelled = threading.Event()
mcp_servers: list[dict] = []
next_request = 1000


def log(message: dict) -> None:
    if args.log:
        with open(args.log, "a", encoding="utf-8") as file:
            file.write(json.dumps(message) + "\n")


def send(message: dict) -> None:
    with write_lock:
        sys.stdout.write(json.dumps(message) + "\n")
        sys.stdout.flush()


def update(session: str, body: dict) -> None:
    send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": session, "update": body}})


def ask(method: str, params: dict) -> dict:
    """A request from the agent to the client, answered on the reader thread."""
    global next_request
    with answered:
        next_request += 1
        ident = next_request
    send({"jsonrpc": "2.0", "id": ident, "method": method, "params": params})
    with answered:
        answered.wait_for(lambda: ident in answers)
        return answers.pop(ident)


def text(session: str, words: str, kind: str = "agent_message_chunk") -> None:
    update(session, {"sessionUpdate": kind, "content": {"type": "text", "text": words}})


def permission(session: str, call: dict) -> str:
    reply = ask("session/request_permission", {
        "sessionId": session,
        "toolCall": call,
        "options": [
            {"optionId": "proceed_once", "name": "Allow", "kind": "allow_once"},
            {"optionId": "proceed_always", "name": "Always allow", "kind": "allow_always"},
            {"optionId": "cancel", "name": "Reject", "kind": "reject_once"},
        ],
    })
    outcome = (reply.get("result") or {}).get("outcome") or {}
    return outcome.get("optionId") or outcome.get("outcome") or ""


def mcp_call(name: str, arguments: dict) -> dict:
    """Start the first MCP server `session/new` named, as agy would, and run one tool through it."""
    server = mcp_servers[0]
    env = {**os.environ, **{item["name"]: item["value"] for item in server.get("env") or []}}
    child = subprocess.Popen([server["command"], *(server.get("args") or [])], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env)
    assert child.stdin is not None and child.stdout is not None

    def rpc(ident: int | None, method: str, params: dict) -> dict:
        frame = {"jsonrpc": "2.0", "method": method, "params": params}
        if ident is not None:
            frame["id"] = ident
        child.stdin.write((json.dumps(frame) + "\n").encode())
        child.stdin.flush()
        return json.loads(child.stdout.readline()) if ident is not None else {}

    try:
        rpc(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "fake-agy", "version": "0"}})
        rpc(None, "notifications/initialized", {})
        listed = rpc(2, "tools/list", {})
        names = [tool["name"] for tool in listed["result"]["tools"]]
        if name not in names:
            return {"content": [{"type": "text", "text": f"no tool {name} in {names}"}], "isError": True}
        return rpc(3, "tools/call", {"name": name, "arguments": arguments})["result"]
    finally:
        child.stdin.close()
        child.wait(5)


def run_prompt(ident: int, params: dict) -> None:
    session = params["sessionId"]
    blocks = params.get("prompt") or []
    words = " ".join(block.get("text", "") for block in blocks if block.get("type") == "text")
    first = words.split()[0] if words.split() else ""
    stop = "end_turn"
    usage = None
    if first == "hello":
        text(session, "Let me think.", "agent_thought_chunk")
        text(session, " Still thinking.", "agent_thought_chunk")
        text(session, "Hello")
        text(session, " there.")
        update(session, {"sessionUpdate": "usage_update", "used": 1200, "size": 1000000})
        usage = {"inputTokens": 100, "outputTokens": 20, "totalTokens": 130, "thoughtTokens": 10, "cachedReadTokens": 40}
    elif first == "tool":
        update(session, {"sessionUpdate": "tool_call", "toolCallId": "call-ls", "title": "`ls`", "kind": "execute", "status": "pending"})
        update(session, {"sessionUpdate": "tool_call_update", "toolCallId": "call-ls", "status": "in_progress", "rawInput": {"command": "ls"}})
        update(session, {"sessionUpdate": "tool_call_update", "toolCallId": "call-ls", "status": "completed",
                         "content": [{"type": "content", "content": {"type": "text", "text": "README.md"}}]})
        update(session, {"sessionUpdate": "plan", "entries": [{"content": "List the files", "status": "completed"}, {"content": "Report", "status": "pending"}]})
        text(session, "One file.")
    elif first == "ask":
        call = {"toolCallId": "call-rm", "title": "`rm notes.txt`", "kind": "execute", "status": "pending", "rawInput": {"command": "rm notes.txt"}}
        update(session, {"sessionUpdate": "tool_call", **call})
        chosen = permission(session, call)
        if chosen in ("proceed_once", "proceed_always"):
            update(session, {"sessionUpdate": "tool_call_update", "toolCallId": "call-rm", "status": "completed"})
            text(session, f"allowed:{chosen}")
        elif chosen == "cancelled":
            stop = "cancelled"
        else:
            update(session, {"sessionUpdate": "tool_call_update", "toolCallId": "call-rm", "status": "failed",
                             "content": [{"type": "content", "content": {"type": "text", "text": "The user refused."}}]})
            text(session, f"denied:{chosen}")
    elif first == "shim":
        call = {"toolCallId": "call-notify", "title": "Run mcp_daedalus_Notify", "name": "mcp_daedalus_Notify", "kind": "other",
                "status": "pending", "rawInput": {"text": "hi"}}
        update(session, {"sessionUpdate": "tool_call", **call})
        chosen = permission(session, call)
        if chosen != "proceed_once":
            text(session, f"the client did not let the tool run: {chosen}")
        else:
            result = mcp_call("Notify", {"text": "hi"})
            shown = "".join(part.get("text", "") for part in result.get("content") or [])
            update(session, {"sessionUpdate": "tool_call_update", "toolCallId": "call-notify",
                             "status": "failed" if result.get("isError") else "completed",
                             "content": [{"type": "content", "content": {"type": "text", "text": shown}}]})
            text(session, "Sent.")
    elif first == "slow":
        text(session, "Working")
        if not cancelled.wait(20):
            text(session, " and done")
        else:
            stop = "cancelled"
    elif first == "wait":
        text(session, f"echo:{words}")
        time.sleep(0.6)
    elif first == "/compact":
        text(session, "The summary.")
    elif first == "refuse":
        send({"jsonrpc": "2.0", "id": ident, "error": {"code": -32603, "message": "The model is overloaded"}})
        return
    else:
        text(session, f"echo:{words}")
    result: dict = {"stopReason": stop}
    if usage:
        result["usage"] = usage
    send({"jsonrpc": "2.0", "id": ident, "result": result})


def handle(message: dict) -> None:
    method = message.get("method")
    ident = message.get("id")
    params = message.get("params") or {}
    if method is None:
        with answered:
            answers[ident] = message
            answered.notify_all()
        return
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": ident, "result": INITIALIZE})
    elif method == "session/new":
        if args.signed_out:
            send({"jsonrpc": "2.0", "id": ident, "error": {"code": -32000, "message": "Authentication required"}})
            return
        mcp_servers[:] = params.get("mcpServers") or []
        send({"jsonrpc": "2.0", "id": ident, "result": {"sessionId": "agy-new", "configOptions": CONFIG_OPTIONS}})
    elif method in ("session/resume", "session/load"):
        outcome = args.resume if method == "session/resume" else args.load
        if outcome != "ok":
            send({"jsonrpc": "2.0", "id": ident, "error": {"code": -32002, "message": f"{method}: no such session"}})
            return
        mcp_servers[:] = params.get("mcpServers") or []
        if method == "session/load":
            # A load replays the conversation before it answers.
            text(params["sessionId"], "old question", "user_message_chunk")
            text(params["sessionId"], "old answer")
        send({"jsonrpc": "2.0", "id": ident, "result": {"configOptions": CONFIG_OPTIONS}})
    elif method == "session/set_config_option":
        for option in CONFIG_OPTIONS:
            if option["id"] == params.get("configId"):
                option["currentValue"] = params.get("value")
        send({"jsonrpc": "2.0", "id": ident, "result": {"configOptions": CONFIG_OPTIONS}})
    elif method == "session/prompt":
        cancelled.clear()
        threading.Thread(target=run_prompt, args=(ident, params), daemon=True).start()
    elif method == "session/cancel":
        cancelled.set()
    elif ident is not None:
        send({"jsonrpc": "2.0", "id": ident, "error": {"code": -32601, "message": f"unknown method {method}"}})


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--log")
    parser.add_argument("--resume", default="ok")
    parser.add_argument("--load", default="ok")
    parser.add_argument("--signed-out", action="store_true")
    parser.add_argument("--die-signed-out", action="store_true")
    parser.parse_args(namespace=args)
    if args.die_signed_out:
        print("Error: Authentication required. Please sign in with: agy acp --login", file=sys.stderr, flush=True)
        sys.exit(1)
    for line in sys.stdin:
        message = json.loads(line)
        log(message)
        handle(message)


if __name__ == "__main__":
    main()
