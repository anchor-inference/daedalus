"""The stdio MCP server that hands Daedalus's tools to Antigravity's `agy`.

`agy` takes MCP servers over stdio only, so it starts this module as a child process
(`python -m daedalus.native.mcp_stdio`) and speaks newline-delimited JSON-RPC on its stdin and
stdout. Each `tools/list` and `tools/call` goes on to the host's
`POST /api/native/sessions/{id}/tools/list|call` with the run's `X-Native-Token`; the host runs the
call under the chat's policy and holds the answer while the operator decides on an approval.

It reads `DAEDALUS_NATIVE_URL` (the host's address, with or without `/api/native`),
`DAEDALUS_NATIVE_TOKEN` and `DAEDALUS_NATIVE_SESSION` from its environment.

Deliberately standard library only, not the MCP SDK the host already depends on: importing the SDK
(pydantic, anyio, starlette) takes most of a second, and `agy` starts this server with every session,
for three methods.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import IO, Any

PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
LIST_TIMEOUT_S = 60.0
SERVER_INFO = {"name": "daedalus", "version": "1"}


class HostError(Exception):
    """The host answered with an error, or did not answer."""


class Relay:
    """One shim's link to the host, and its half of the MCP conversation."""

    def __init__(self, url: str, token: str, session: str, out: IO[bytes]) -> None:
        base = url.rstrip("/")
        if not base.endswith("/api/native"):
            base += "/api/native"
        self.prefix = f"{base}/sessions/{urllib.parse.quote(session, safe='')}/tools"
        self.token = token
        self.out = out
        self.write_lock = threading.Lock()
        # The host is on this machine. A proxy in the environment (HTTP_PROXY) would carry the
        # call, and the token, through somebody else's server, or fail on a loopback address.
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def post(self, op: str, body: dict[str, Any], timeout: float | None) -> dict[str, Any]:
        request = urllib.request.Request(
            f"{self.prefix}/{op}", data=json.dumps(body).encode(), method="POST",
            headers={"Content-Type": "application/json", "X-Native-Token": self.token},
        )
        try:
            with self.opener.open(request, timeout=timeout) as response:
                answer = json.loads(response.read() or b"{}")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:500]
            raise HostError(f"Daedalus answered {exc.code}: {detail}") from exc
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise HostError(f"Daedalus did not answer: {exc}") from exc
        if not isinstance(answer, dict):
            raise HostError("Daedalus answered something that is not an object")
        return answer

    def write(self, message: dict[str, Any]) -> None:
        data = (json.dumps(message, ensure_ascii=False) + "\n").encode()
        with self.write_lock:
            self.out.write(data)
            self.out.flush()

    def answer(self, ident: Any, result: dict[str, Any] | None = None, error: dict[str, Any] | None = None) -> None:
        message: dict[str, Any] = {"jsonrpc": "2.0", "id": ident}
        if error is not None:
            message["error"] = error
        else:
            message["result"] = result if result is not None else {}
        self.write(message)

    def initialize(self, params: dict[str, Any]) -> dict[str, Any]:
        asked = params.get("protocolVersion")
        version = asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]
        return {"protocolVersion": version, "capabilities": {"tools": {"listChanged": False}}, "serverInfo": SERVER_INFO}

    def tools_list(self) -> dict[str, Any]:
        answer = self.post("list", {}, LIST_TIMEOUT_S)
        tools = []
        for tool in answer.get("tools") or []:
            if not isinstance(tool, dict) or not tool.get("name"):
                continue
            schema = tool.get("input_schema") or tool.get("inputSchema") or {"type": "object"}
            tools.append({"name": tool["name"], "description": tool.get("description") or "", "inputSchema": schema})
        return {"tools": tools}

    def tools_call(self, params: dict[str, Any]) -> dict[str, Any]:
        arguments = params.get("arguments")
        body = {
            # MCP gives a call no id of its own; the host needs one to name the call in its approvals.
            "call_id": f"mcp-{uuid.uuid4().hex}",
            "name": str(params.get("name") or ""),
            "arguments": arguments if isinstance(arguments, dict) else {},
        }
        try:
            # No timeout: the host holds the call while the operator decides, for as long as that takes.
            answer = self.post("call", body, None)
        except HostError as exc:
            return {"content": [{"type": "text", "text": str(exc)}], "isError": True}
        content = [part for part in answer.get("content") or [] if isinstance(part, dict)]
        return {"content": content, "isError": bool(answer.get("is_error", answer.get("isError", False)))}

    def handle(self, message: dict[str, Any]) -> None:
        """Answer one request. A call runs on its own thread, so a call held for an approval does not
        hold up a second call or a `ping` behind it."""
        method = message.get("method")
        ident = message.get("id")
        params = message.get("params") if isinstance(message.get("params"), dict) else {}
        if ident is None:
            return  # a notification: `initialized`, `cancelled`; nothing to answer
        if method == "tools/call":
            threading.Thread(target=self._call, args=(ident, params), daemon=True).start()
            return
        try:
            if method == "initialize":
                self.answer(ident, self.initialize(params))
            elif method == "ping":
                self.answer(ident, {})
            elif method == "tools/list":
                self.answer(ident, self.tools_list())
            else:
                self.answer(ident, error={"code": -32601, "message": f"method not found: {method}"})
        except HostError as exc:
            self.answer(ident, error={"code": -32603, "message": str(exc)})

    def _call(self, ident: Any, params: dict[str, Any]) -> None:
        try:
            self.answer(ident, self.tools_call(params))
        except (BrokenPipeError, ValueError):
            pass  # agy has gone; there is no one to answer


def serve(relay: Relay, source: IO[bytes]) -> None:
    for line in source:
        try:
            message = json.loads(line)
        except ValueError:
            relay.answer(None, error={"code": -32700, "message": "parse error"})
            continue
        if isinstance(message, dict):
            relay.handle(message)


def main() -> int:
    env = os.environ
    missing = [name for name in ("DAEDALUS_NATIVE_URL", "DAEDALUS_NATIVE_TOKEN", "DAEDALUS_NATIVE_SESSION") if not env.get(name)]
    if missing:
        print(f"daedalus mcp_stdio: {', '.join(missing)} not set", file=sys.stderr)
        return 2
    relay = Relay(env["DAEDALUS_NATIVE_URL"], env["DAEDALUS_NATIVE_TOKEN"], env["DAEDALUS_NATIVE_SESSION"], sys.stdout.buffer)
    try:
        serve(relay, sys.stdin.buffer)
    except (BrokenPipeError, KeyboardInterrupt):
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
