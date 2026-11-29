"""A message sent while a turn is ending reaches the model, at every moment of the ending.

The page draws a turn over at the model's last words, while the host is still writing them down, and a
message written during a turn is sent as a follow-up that expects the turn to be there. Both were refused
with "the run changed since the message was composed" when they met the other side of that moment, and
the words never reached the model: the page only showed a toast. Each case holds the turn at one point
of its ending, sends the message the way the page would have composed it, and then lets the turn go.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import pytest
from protocore.contracts.llm import ProviderDelta, ProviderDeltaKind

from daedalus.config import Settings
from daedalus.host.session_runner import SessionManager
from daedalus.stores.database import Database
from tests.unit.test_session_runner import ScriptedProvider, _manager

SENDS: dict[str, dict[str, Any]] = {
    # No expectation at all: Telegram, the API.
    "plain": {},
    # The page drew the session idle.
    "idle": {"expected_running": False},
    # The page drew the turn running: its composer queues the words for the turn's end.
    "queued": {"follow_up": True, "expected_running": True},
}


class HeldProvider(ScriptedProvider):
    """Answers each request with text; the first answer is held after its words, before its end, until released."""

    def __init__(self) -> None:
        super().__init__([])
        self.holding = asyncio.Event()
        self.release = asyncio.Event()

    async def stream_with_tools(self, request: Any) -> AsyncIterator[ProviderDelta]:  # type: ignore[override]
        self.requests.append(request)
        yield ProviderDelta(kind=ProviderDeltaKind.text, content=f"answer {len(self.requests)}")
        if len(self.requests) == 1:
            self.holding.set()
            await self.release.wait()
        yield ProviderDelta(kind=ProviderDeltaKind.usage, usage={"input_tokens": 10, "output_tokens": 5, "cache_read_tokens": 0})
        yield ProviderDelta(kind=ProviderDeltaKind.finish, finish_reason="stop")


async def reaches_the_model(provider: ScriptedProvider, words: str, timeout: float = 10) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if any(words in repr(request.messages) for request in provider.requests[1:]):
            return
        await asyncio.sleep(0.02)
    raise AssertionError(f"{words!r} never reached the model in {len(provider.requests)} requests")


def hold_at(manager: SessionManager, provider: HeldProvider, where: str, monkeypatch: pytest.MonkeyPatch) -> tuple[asyncio.Event, asyncio.Event]:
    """Stop the first turn's ending at ``where`` once: ``held`` is set when it stops, ``go`` lets it on."""
    held, go = asyncio.Event(), asyncio.Event()
    once = {"done": False}

    async def hold() -> None:
        if not once["done"]:
            once["done"] = True
            held.set()
            await go.wait()

    if where == "history":
        # The answer is stored; the run's task has not ended.
        real_persist = manager._persist_history

        async def persist(*args: Any, **kwargs: Any) -> None:
            await real_persist(*args, **kwargs)
            if len(provider.requests) == 1 and not kwargs and len(args) == 3:
                await hold()

        monkeypatch.setattr(manager, "_persist_history", persist)
    elif where == "status":
        # The run's record is being closed, still inside its task.
        real_status = manager.runs.update_status

        async def update_status(*args: Any, **kwargs: Any) -> Any:
            await hold()
            return await real_status(*args, **kwargs)

        monkeypatch.setattr(manager.runs, "update_status", update_status)
    elif where == "callbacks":
        # The run is over; what it owes afterwards runs before the queue is drained.
        async def finished(session_id: str, run_id: str, status: str) -> None:
            await hold()

        manager.on_finished(finished)
    else:
        # The queue is being drained, under the session's submit lock.
        real_take = manager.live.take

        async def take(*args: Any, **kwargs: Any) -> Any:
            if kwargs.get("outcome") == "consumed":
                await hold()
            return await real_take(*args, **kwargs)

        monkeypatch.setattr(manager.live, "take", take)
    return held, go


@pytest.mark.parametrize("sent", ["plain", "queued"])
async def test_a_message_sent_while_the_last_answer_streams_reaches_the_model(settings: Settings, db: Database, sent: str) -> None:
    provider = HeldProvider()
    manager = await _manager(settings, db, provider)
    sid = (await manager.create_session("t")).session.id
    await manager.submit(sid, "the first message")
    await asyncio.wait_for(provider.holding.wait(), 10)
    await manager.submit(sid, "the second message", **SENDS[sent])
    provider.release.set()
    await reaches_the_model(provider, "the second message")
    await manager.close()


@pytest.mark.parametrize("sent", sorted(SENDS))
@pytest.mark.parametrize("where", ["history", "status", "callbacks", "drain"])
async def test_a_message_sent_while_the_run_is_ending_reaches_the_model(settings: Settings, db: Database, where: str, sent: str, monkeypatch: pytest.MonkeyPatch) -> None:
    provider = HeldProvider()
    provider.release.set()
    manager = await _manager(settings, db, provider)
    sid = (await manager.create_session("t")).session.id
    held, go = hold_at(manager, provider, where, monkeypatch)
    await manager.submit(sid, "the first message")
    await asyncio.wait_for(held.wait(), 10)
    sending = asyncio.ensure_future(manager.submit(sid, "the second message", **SENDS[sent]))
    await asyncio.sleep(0.2)
    go.set()
    await asyncio.wait_for(sending, 10)
    await reaches_the_model(provider, "the second message")
    await manager.close()


async def test_what_the_check_is_for_is_still_refused(settings: Settings, db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    """Words composed for a quiet session would steer a turn that started meanwhile (a schedule, a wake-up),
    and a steer was meant for a turn that has ended: both writers are still asked to look first."""
    provider = HeldProvider()
    manager = await _manager(settings, db, provider)
    sid = (await manager.create_session("t")).session.id
    await manager.submit(sid, "the first message")
    await asyncio.wait_for(provider.holding.wait(), 10)
    with pytest.raises(RuntimeError, match="the run changed"):
        await manager.submit(sid, "composed for a quiet session", expected_running=False)
    provider.release.set()
    state = await manager.get_state(sid)
    assert state is not None
    for _ in range(500):
        if not state.running:
            break
        await asyncio.sleep(0.01)
    with pytest.raises(RuntimeError, match="the run changed"):
        await manager.submit(sid, "a steer for the turn that ended", steer=True, expected_running=True)
    await manager.close()
