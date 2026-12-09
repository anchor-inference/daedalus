"""A Windows server keeps listening when a client leaves before its connection is accepted.

The proactor cannot run here, so the wrapped accept is driven with a stand-in that hands out futures
the test settles: what the server sees is exactly what ``_start_serving`` would read from them."""

from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location("win_accept_under_test", Path(__file__).parents[2] / "launcher" / "win_accept.py")
assert _spec is not None and _spec.loader is not None
win_accept = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(win_accept)


def dropped(code: int = 64) -> OSError:
    error = OSError(22, "The specified network name is no longer available")
    error.winerror = code  # type: ignore[attr-defined]
    return error


class Proactor:
    """Hands out one pending future per accept, as IocpProactor does."""

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        self.attempts: list[asyncio.Future] = []

    def accept(self, listener: object) -> asyncio.Future:
        future = self._loop.create_future()
        self.attempts.append(future)
        return future


def wrapped(loop: asyncio.AbstractEventLoop) -> tuple[Proactor, object]:
    proactor = Proactor(loop)
    return proactor, win_accept.keep_listening(Proactor.accept)


async def test_a_client_that_left_before_the_accept_is_skipped_and_the_next_one_is_accepted() -> None:
    proactor, accept = wrapped(asyncio.get_running_loop())
    settled = accept(proactor, "listener")
    proactor.attempts[0].set_exception(dropped(64))
    await asyncio.sleep(0)
    assert not settled.done(), "the server must not see the connection that went away"
    assert len(proactor.attempts) == 2, "another accept is issued on the same listener"
    proactor.attempts[1].set_exception(dropped(1236))
    await asyncio.sleep(0)
    proactor.attempts[2].set_result(("connection", ("127.0.0.1", 50000)))
    assert await settled == ("connection", ("127.0.0.1", 50000))


async def test_any_other_failure_still_reaches_the_server() -> None:
    proactor, accept = wrapped(asyncio.get_running_loop())
    settled = accept(proactor, "listener")
    failure = dropped(10038)  # WSAENOTSOCK: the listener itself is gone
    proactor.attempts[0].set_exception(failure)
    with pytest.raises(OSError) as raised:
        await settled
    assert raised.value is failure
    assert len(proactor.attempts) == 1


async def test_closing_the_server_cancels_the_accept_in_flight() -> None:
    proactor, accept = wrapped(asyncio.get_running_loop())
    settled = accept(proactor, "listener")
    proactor.attempts[0].set_exception(dropped(10054))
    await asyncio.sleep(0)
    settled.cancel()
    await asyncio.sleep(0)
    assert proactor.attempts[1].cancelled()


async def test_an_accept_cancelled_underneath_cancels_what_the_server_waits_on() -> None:
    proactor, accept = wrapped(asyncio.get_running_loop())
    settled = accept(proactor, "listener")
    proactor.attempts[0].cancel()
    await asyncio.sleep(0)
    assert settled.cancelled()


def test_installing_off_windows_changes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(win_accept.sys, "platform", "linux")
    win_accept.install()
    assert win_accept.dropped_before_accepted(dropped(64))
    assert not win_accept.dropped_before_accepted(ConnectionResetError())
    assert not win_accept.dropped_before_accepted(None)
