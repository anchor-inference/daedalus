"""The stdio MCP shim `agy` starts, run as the child process it really is, against a loopback stand-in
for the host's `/api/native/sessions/{id}/tools/*` routes."""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
WAIT_S = 20


class Route:
    """The host's tool routes. `status` answers every request with that HTTP status instead; a call
    named `Hold` waits for `release` the way the host holds a call while the operator decides."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, dict[str, str], dict[str, Any]]] = []
        self.status = 200
        self.release = threading.Event()
        route = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 - the name http.server calls
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
                route.requests.append((self.path, dict(self.headers), body))
                if route.status != 200:
                    answer: dict[str, Any] = {"detail": "wrong token"}
                elif self.path.endswith("/tools/list"):
                    answer = {"tools": [
                        {"name": "Notify", "description": "Tell the operator.", "input_schema": {"type": "object", "properties": {"text": {"type": "string"}}}},
                        {"name": "Bare"},
                    ]}
                else:
                    if body["name"] == "Hold":
                        route.release.wait(WAIT_S)
                    answer = {"content": [{"type": "text", "text": f"ran {body['name']}"}, {"type": "image", "data": "AAA=", "mimeType": "image/png"}],
                              "is_error": body["name"] == "Broken"}
                data = json.dumps(answer).encode()
                self.send_response(route.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


class Shim:
    def __init__(self, env: dict[str, str]) -> None:
        full = {**os.environ, "PYTHONPATH": str(ROOT), **env}
        self.process = subprocess.Popen([sys.executable, "-P", "-m", "daedalus.native.mcp_stdio"], env=full,
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.lines: queue.Queue[dict[str, Any]] = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        assert self.process.stdout is not None
        for line in self.process.stdout:
            self.lines.put(json.loads(line))

    def send(self, message: dict[str, Any]) -> None:
        assert self.process.stdin is not None
        self.process.stdin.write((json.dumps({"jsonrpc": "2.0", **message}) + "\n").encode())
        self.process.stdin.flush()

    def read(self) -> dict[str, Any]:
        return self.lines.get(timeout=WAIT_S)

    def ask(self, ident: int, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self.send({"id": ident, "method": method, "params": params or {}})
        return self.read()

    def close(self) -> None:
        if self.process.stdin is not None:
            self.process.stdin.close()
        self.process.wait(WAIT_S)


@pytest.fixture
def route() -> Iterator[Route]:
    served = Route()
    yield served
    served.release.set()
    served.server.shutdown()
    served.server.server_close()


@pytest.fixture
def shim(route: Route) -> Iterator[Shim]:
    started = Shim({"DAEDALUS_NATIVE_URL": route.url, "DAEDALUS_NATIVE_TOKEN": "run-token", "DAEDALUS_NATIVE_SESSION": "chat/1"})
    yield started
    started.close()


def test_initialize_answers_the_clients_version_and_offers_tools(shim: Shim) -> None:
    reply = shim.ask(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "agy"}})
    assert reply["id"] == 1
    assert reply["result"]["protocolVersion"] == "2025-06-18"
    assert reply["result"]["capabilities"] == {"tools": {"listChanged": False}}
    assert reply["result"]["serverInfo"]["name"] == "daedalus"
    assert shim.ask(2, "initialize", {"protocolVersion": "1999-01-01"})["result"]["protocolVersion"] == "2025-11-25"


def test_tools_list_relays_to_the_host_with_the_run_token(shim: Shim, route: Route) -> None:
    shim.send({"method": "notifications/initialized"})
    reply = shim.ask(3, "tools/list")
    assert reply["result"]["tools"] == [
        {"name": "Notify", "description": "Tell the operator.", "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}}},
        {"name": "Bare", "description": "", "inputSchema": {"type": "object"}},
    ]
    [(path, headers, body)] = route.requests
    assert path == "/api/native/sessions/chat%2F1/tools/list"
    assert headers["X-Native-Token"] == "run-token" and body == {}


def test_tools_call_relays_the_call_and_maps_the_result(shim: Shim, route: Route) -> None:
    reply = shim.ask(4, "tools/call", {"name": "Notify", "arguments": {"text": "hi"}})
    assert reply["result"] == {"content": [{"type": "text", "text": "ran Notify"}, {"type": "image", "data": "AAA=", "mimeType": "image/png"}],
                               "isError": False}
    [(path, headers, body)] = route.requests
    assert path == "/api/native/sessions/chat%2F1/tools/call"
    assert headers["X-Native-Token"] == "run-token"
    assert (body["name"], body["arguments"]) == ("Notify", {"text": "hi"}) and body["call_id"].startswith("mcp-")
    assert shim.ask(5, "tools/call", {"name": "Broken"})["result"]["isError"] is True


def test_a_call_held_for_an_approval_does_not_hold_up_the_next_request(shim: Shim, route: Route) -> None:
    shim.send({"id": 10, "method": "tools/call", "params": {"name": "Hold", "arguments": {}}})
    assert shim.ask(11, "ping") == {"jsonrpc": "2.0", "id": 11, "result": {}}
    assert shim.ask(12, "tools/call", {"name": "Notify", "arguments": {}})["id"] == 12
    route.release.set()
    held = shim.read()
    assert held["id"] == 10 and held["result"]["content"][0]["text"] == "ran Hold"


def test_a_host_refusal_is_a_tool_error_for_a_call_and_a_protocol_error_for_a_list(shim: Shim, route: Route) -> None:
    route.status = 403
    called = shim.ask(20, "tools/call", {"name": "Notify", "arguments": {}})
    assert called["result"]["isError"] is True
    assert "403" in called["result"]["content"][0]["text"]
    listed = shim.ask(21, "tools/list")
    assert listed["error"]["code"] == -32603 and "403" in listed["error"]["message"]


def test_an_unknown_method_is_refused_and_a_notification_is_not_answered(shim: Shim) -> None:
    shim.send({"method": "notifications/cancelled", "params": {"requestId": 1}})
    reply = shim.ask(30, "resources/list")
    assert reply["id"] == 30 and reply["error"]["code"] == -32601


def test_a_proxy_in_the_environment_is_not_used_for_the_host(route: Route) -> None:
    started = Shim({"DAEDALUS_NATIVE_URL": f"{route.url}/api/native", "DAEDALUS_NATIVE_TOKEN": "t", "DAEDALUS_NATIVE_SESSION": "s",
                    "HTTP_PROXY": "http://127.0.0.1:9", "http_proxy": "http://127.0.0.1:9", "NO_PROXY": "", "no_proxy": ""})
    try:
        assert shim_tools(started) == ["Notify", "Bare"]
        # A URL that already ends in /api/native is not given a second one.
        assert route.requests[0][0] == "/api/native/sessions/s/tools/list"
    finally:
        started.close()


def shim_tools(started: Shim) -> list[str]:
    return [tool["name"] for tool in started.ask(1, "tools/list")["result"]["tools"]]


def test_without_its_environment_the_shim_says_what_is_missing_and_exits() -> None:
    env = {key: value for key, value in os.environ.items() if not key.startswith("DAEDALUS_NATIVE_")}
    result = subprocess.run([sys.executable, "-P", "-m", "daedalus.native.mcp_stdio"], env={**env, "PYTHONPATH": str(ROOT)},
                            input=b"", capture_output=True, timeout=WAIT_S)
    assert result.returncode == 2
    assert b"DAEDALUS_NATIVE_URL" in result.stderr and b"DAEDALUS_NATIVE_TOKEN" in result.stderr
