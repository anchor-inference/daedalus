"""Line-delimited JSON-RPC with a child process over its stdin and stdout.

The native clients that speak JSON-RPC (`codex app-server`, and ACP agents) run as children of the
host and talk one JSON object per line. Both sides send requests: the host asks the client to start a
turn, and the client asks the host to approve a command or run a tool, then waits for the answer. So
each request from the child is served in a task of its own: an approval holds until the operator
answers, and the reader must go on reading meanwhile, or the tool call the same turn makes next would
never arrive. Notifications are handed over in the reader itself, in the order they came, because a
turn's deltas mean nothing out of order.

The staff harness's Codex client (`daedalus/harness/codex.py`) speaks the same protocol, but over a
WebSocket on a socket the terminal daemon dials, with its state bound into the launch it serves; it
does not fit a process the host owns, and stays as it is.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
from collections import deque
from collections.abc import Awaitable, Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

LINE_LIMIT = 64 * 1024 * 1024
"""The longest line read from the child. A tool result with a picture in it is one line, and the
default limit of 64 KiB ended the connection on the first screenshot."""
STDERR_LINES = 40
CLOSE_GRACE_S = 5.0

RequestHandler = Callable[[str, dict[str, Any]], Awaitable[Any]]
NotificationHandler = Callable[[str, dict[str, Any]], None]


class JsonRpcError(Exception):
    """An error answer, from either side. Raised by a request handler, it becomes the error reply."""

    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


class JsonRpcClosed(ConnectionError):
    """The child's output ended, or the host closed it, while a request waited for its answer."""


class StdioJsonRpc:
    """One child process and the JSON-RPC conversation with it.

    `jsonrpc_field` adds `"jsonrpc": "2.0"` to every message: ACP requires it, and Codex's app server
    neither sends nor needs it. `closed` is set once the child's output has ended, and `close_reason`
    then says why, with the last lines the child wrote to its standard error.
    """

    def __init__(
        self,
        process: asyncio.subprocess.Process,
        *,
        name: str,
        on_request: RequestHandler,
        on_notification: NotificationHandler,
        jsonrpc_field: bool = False,
    ) -> None:
        assert process.stdin is not None and process.stdout is not None
        self.process = process
        self.name = name
        self._on_request = on_request
        self._on_notification = on_notification
        self._jsonrpc_field = jsonrpc_field
        self._next_id = 0
        self._pending: dict[int, asyncio.Future[Any]] = {}
        self._write_lock = asyncio.Lock()
        self._stderr: deque[str] = deque(maxlen=STDERR_LINES)
        self._tasks: set[asyncio.Task[Any]] = set()
        self.closed = asyncio.Event()
        self.close_reason = ""
        self._closing = False
        self._reader = asyncio.create_task(self._read(), name=f"{name}-read")
        self._stderr_reader = asyncio.create_task(self._drain_stderr(), name=f"{name}-stderr")

    @classmethod
    async def spawn(
        cls,
        argv: Sequence[str],
        *,
        name: str,
        on_request: RequestHandler,
        on_notification: NotificationHandler,
        env: Mapping[str, str] | None = None,
        cwd: Path | str | None = None,
        jsonrpc_field: bool = False,
    ) -> StdioJsonRpc:
        """Start the child. `env` is laid over the host's own environment, not instead of it: the
        client needs the host's PATH and HOME to find itself and its login."""
        merged = {**os.environ, **(env or {})}
        process = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=merged,
            cwd=str(cwd) if cwd is not None else None,
            limit=LINE_LIMIT,
        )
        return cls(process, name=name, on_request=on_request, on_notification=on_notification, jsonrpc_field=jsonrpc_field)

    def stderr_tail(self) -> str:
        return "\n".join(self._stderr)

    async def request(self, method: str, params: Mapping[str, Any] | None = None, *, timeout: float | None = None) -> Any:
        if self.closed.is_set():
            raise JsonRpcClosed(self.close_reason or f"{self.name} has exited")
        self._next_id += 1
        ident = self._next_id
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._pending[ident] = future
        try:
            await self._send({"id": ident, "method": method, "params": dict(params or {})})
            answer = await asyncio.wait_for(future, timeout)
        finally:
            self._pending.pop(ident, None)
        if "error" in answer:
            error = answer.get("error") or {}
            raise JsonRpcError(int(error.get("code") or -32603), str(error.get("message") or f"{method} failed"), error.get("data"))
        return answer.get("result")

    async def notify(self, method: str, params: Mapping[str, Any] | None = None) -> None:
        message: dict[str, Any] = {"method": method}
        if params is not None:
            message["params"] = dict(params)
        await self._send(message)

    async def _respond(self, rpc_id: Any, result: Any = None, error: JsonRpcError | None = None) -> None:
        message: dict[str, Any] = {"id": rpc_id}
        if error is not None:
            message["error"] = {"code": error.code, "message": error.message, **({"data": error.data} if error.data is not None else {})}
        else:
            message["result"] = result
        with contextlib.suppress(ConnectionError, JsonRpcClosed):
            await self._send(message)

    async def _send(self, message: dict[str, Any]) -> None:
        if self._jsonrpc_field:
            message = {"jsonrpc": "2.0", **message}
        stdin = self.process.stdin
        assert stdin is not None
        if stdin.is_closing():
            raise JsonRpcClosed(self.close_reason or f"{self.name} has exited")
        line = (json.dumps(message, ensure_ascii=False) + "\n").encode()
        async with self._write_lock:
            try:
                stdin.write(line)
                await stdin.drain()
            except (BrokenPipeError, ConnectionResetError) as exc:
                raise JsonRpcClosed(f"{self.name} stopped reading: {exc}") from exc

    async def _read(self) -> None:
        """Read until the child's output ends, then fail every request still waiting, so nothing
        waits out a timeout on a process that is gone."""
        stdout = self.process.stdout
        assert stdout is not None
        reason = ""
        try:
            while line := await stdout.readline():
                try:
                    message = json.loads(line)
                except ValueError:
                    logger.debug("%s wrote a line that is not JSON: %.200r", self.name, line)
                    continue
                if isinstance(message, dict):
                    self._dispatch(message)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — the conversation is over either way; the reason is kept
            reason = f"reading {self.name} failed: {exc}"
        finally:
            with contextlib.suppress(Exception):
                # The last standard error lines are often the only account of why a child died.
                await asyncio.wait_for(asyncio.shield(self._stderr_reader), 1.0)
            if not reason:
                code = self.process.returncode
                with contextlib.suppress(Exception):
                    code = await asyncio.wait_for(self.process.wait(), 1.0)
                reason = f"{self.name} exited" + (f" with code {code}" if code else "")
            tail = self.stderr_tail()
            self.close_reason = f"{reason}: {tail}" if tail and not self._closing else reason
            for future in self._pending.values():
                if not future.done():
                    future.set_exception(JsonRpcClosed(self.close_reason))
            self.closed.set()

    def _dispatch(self, message: dict[str, Any]) -> None:
        method = message.get("method")
        params = message.get("params")
        if not isinstance(params, dict):
            params = {}
        if isinstance(method, str) and "id" in message:
            task = asyncio.create_task(self._serve(message["id"], method, params), name=f"{self.name}-{method}")
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        elif isinstance(method, str):
            try:
                self._on_notification(method, params)
            except Exception:  # noqa: BLE001 — one notification the host cannot read must not end the conversation
                logger.warning("%s: the %s notification could not be handled", self.name, method, exc_info=True)
        else:
            future = self._pending.get(message.get("id"))  # type: ignore[arg-type]
            if future is not None and not future.done():
                future.set_result(message)

    async def _serve(self, rpc_id: Any, method: str, params: dict[str, Any]) -> None:
        """Answer one request from the child. Every request gets an answer, an error at worst: an
        unanswered one holds the child's turn for good."""
        try:
            result = await self._on_request(method, params)
        except JsonRpcError as exc:
            await self._respond(rpc_id, error=exc)
        except asyncio.CancelledError:
            await asyncio.shield(self._respond(rpc_id, error=JsonRpcError(-32800, "the host stopped serving this request")))
            raise
        except Exception as exc:  # noqa: BLE001 — see the description
            logger.warning("%s: serving %s failed", self.name, method, exc_info=True)
            await self._respond(rpc_id, error=JsonRpcError(-32603, f"the host could not serve {method}: {exc}"))
        else:
            await self._respond(rpc_id, result)

    async def _drain_stderr(self) -> None:
        stderr = self.process.stderr
        if stderr is None:
            return
        # Read even when nobody looks: a child that fills the pipe blocks on its next write to it.
        while line := await stderr.readline():
            text = line.decode("utf-8", "replace").rstrip()
            if text:
                self._stderr.append(text[:500])

    async def close(self, grace: float = CLOSE_GRACE_S) -> None:
        """End the conversation: close the child's input (both clients exit on that), then end the
        process if it does not go within `grace` seconds."""
        self._closing = True
        for task in list(self._tasks):
            task.cancel()
        stdin = self.process.stdin
        if stdin is not None and not stdin.is_closing():
            with contextlib.suppress(Exception):
                stdin.close()
        try:
            await asyncio.wait_for(self.process.wait(), grace)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                self.process.terminate()
            try:
                await asyncio.wait_for(self.process.wait(), grace)
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    self.process.kill()
                await self.process.wait()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(self._reader, grace)
        if not self._reader.done():
            self._reader.cancel()
