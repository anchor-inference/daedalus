"""Which tool call the code running now belongs to, for a backend that has to say so to another machine.

An :class:`~daedalus.host.filesystem.ExecBackend` is handed a command and nothing else: the tool
that called it is not one of its arguments, and threading it through every file tool would change
every signature for the sake of one backend. The remote backend needs it anyway, for three reasons:
a request to the operator's machine names the call it serves, so the operator's terminal can show
it and its guard can judge it; a request with no call behind it is one the host made up on its own,
which the backend refuses to run on someone's computer; and a call handed over again after a
disconnect has to issue the same requests in the same order, so the machine's journal answers the
ones it already ran.

So every tool invocation opens a :class:`CallScope` (``daedalus.tools._guarded`` does it for every
tool), and the backend reads it from this context variable. Parallel calls run in tasks of their own,
each with a copy of the context, so one call's scope never leaks into a sibling's.
"""

from __future__ import annotations

import asyncio
from contextvars import ContextVar
from dataclasses import dataclass, field


@dataclass(slots=True)
class CallScope:
    """One tool invocation: its session, its call id, its tool, and how many requests it has made."""

    session_id: str
    tool_call_id: str
    tool: str
    requests: int = 0

    def next_request(self) -> int:
        """The ordinal of the invocation's next request to another machine, counting from 1.

        Counted per invocation, not per call: a call handed over again starts from 1, which is what
        makes its requests the same requests as the first time."""
        self.requests += 1
        return self.requests


CURRENT: ContextVar[CallScope | None] = ContextVar("daedalus_tool_call", default=None)


def current() -> CallScope | None:
    return CURRENT.get()


@dataclass(slots=True)
class Running:
    """A tool invocation under way: the task its work runs in, and whether the operator broke it off."""

    task: asyncio.Task[object]
    interrupted: bool = False


@dataclass(slots=True)
class _Registry:
    calls: dict[str, dict[str, Running]] = field(default_factory=dict)


_RUNNING = _Registry()


def track(session_id: str, tool_call_id: str, task: asyncio.Task[object]) -> Running:
    """Note an invocation's task, so a message sent past the queue can break it off (``interrupt``)."""
    running = Running(task)
    _RUNNING.calls.setdefault(session_id, {})[tool_call_id or str(id(task))] = running
    return running


def untrack(session_id: str, running: Running) -> None:
    calls = _RUNNING.calls.get(session_id)
    if calls is None:
        return
    for key, entry in list(calls.items()):
        if entry is running:
            del calls[key]
    if not calls:
        _RUNNING.calls.pop(session_id, None)


def interrupt(session_id: str) -> int:
    """Break off every tool call the session has under way; how many there were.

    Each is cancelled the way the operator's Stop cancels it — a command is ended, a wait gives up —
    but the run goes on: the call answers that it was interrupted, and the run's next step reads the
    message that did it."""
    calls = list((_RUNNING.calls.get(session_id) or {}).values())
    for running in calls:
        if not running.task.done():
            running.interrupted = True
            running.task.cancel()
    return sum(1 for running in calls if running.interrupted)


__all__ = ["CURRENT", "CallScope", "Running", "current", "interrupt", "track", "untrack"]
