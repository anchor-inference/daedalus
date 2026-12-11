"""Keep a Windows server listening when a client leaves before its connection is accepted.

Under the proactor loop asyncio accepts with AcceptEx. When the client resets a connection between the
kernel queueing it and the accept completing, the accept fails with ERROR_NETNAME_DELETED (64) or one
of its kin, and CPython 3.12's ``BaseProactorEventLoop._start_serving`` takes any failed accept for the
death of the listening socket: it logs "Accept failed on a socket" and closes that socket. The process
goes on running with nothing listening. That is how, on the operator's Windows machine, the key proxy
on 127.0.0.1:3201 went deaf (every model call failed with "All connection attempts failed" until a
restart) and later the agent's own 127.0.0.1:8765 (the app could no longer be opened), one dropped
connection each.

The repair is made at the accept rather than in the server: a failure that belongs to the one
connection that went away is not handed on, and another accept is issued on the same listener, so
the server never sees it. Any other failure reaches the server as before. CPython still logs the
dropped accept's own task ("Task exception was never retrieved", WinError 64); that line now marks a
client that left, not a server that stopped.

Every process that serves on Windows calls ``install()`` before its loop starts: the agent, the
supervisor, the key proxy and the guest door. This file uses the standard library only, because the
supervisor loads it by path and must keep working when the agent's own package does not import.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from typing import Any

DROPPED = frozenset({64, 1236, 10053, 10054, 10057})
"""ERROR_NETNAME_DELETED, ERROR_CONNECTION_ABORTED, WSAECONNABORTED, WSAECONNRESET and WSAENOTCONN
(``getpeername`` on a connection already reset): the client left, the listener is fine."""


def dropped_before_accepted(error: BaseException | None) -> bool:
    return isinstance(error, OSError) and getattr(error, "winerror", None) in DROPPED


def keep_listening(accept: Callable[[Any, Any], Any]) -> Callable[[Any, Any], Any]:
    """Wrap ``IocpProactor.accept`` so a connection dropped before it was accepted is skipped.

    The future handed back stands for the next connection that is really there. Cancelling it, which
    is how a closing server stops accepting, cancels the accept in flight."""

    def accept_again(self: Any, listener: Any) -> Any:
        settled = self._loop.create_future()
        attempt: Any = None

        def arm() -> None:
            nonlocal attempt
            attempt = accept(self, listener)
            attempt.add_done_callback(settle)

        def settle(done: Any) -> None:
            if settled.done():
                return
            if done.cancelled():
                settled.cancel()
                return
            error = done.exception()
            if error is None:
                settled.set_result(done.result())
            elif dropped_before_accepted(error):
                try:
                    arm()
                except OSError as again:
                    settled.set_exception(again)
            else:
                settled.set_exception(error)

        def forward_cancel(outcome: Any) -> None:
            if outcome.cancelled() and attempt is not None:
                attempt.cancel()

        arm()
        settled.add_done_callback(forward_cancel)
        return settled

    accept_again.keeps_listening = True  # type: ignore[attr-defined]
    return accept_again


def install() -> None:
    """Wrap the proactor's accept once per process; nothing to do off Windows."""
    if sys.platform != "win32":
        return
    from asyncio import windows_events  # Lazy: the module exists only on Windows

    proactor: Any = windows_events.IocpProactor
    if not getattr(proactor.accept, "keeps_listening", False):
        proactor.accept = keep_listening(proactor.accept)
