"""A session manager that has been closed no longer holds its sessions, and nothing holds it."""

from __future__ import annotations

import asyncio
import gc
import weakref
from pathlib import Path

import pytest

from daedalus.config import Settings
from daedalus.host.services import ServiceLocator, SessionServices, locator
from daedalus.stores.database import Database
from tests.unit.test_session_runner import ScriptedProvider, _manager, _wait_finished


async def test_a_closed_manager_unregisters_its_sessions_and_can_be_collected(settings: Settings, db: Database) -> None:
    manager = await _manager(settings, db, ScriptedProvider([{"text": "done"}]))
    state = await manager.create_session("t")
    session_id = state.session.id
    waiter = asyncio.create_task(_wait_finished(manager))
    await manager.submit(session_id, "run it")
    await waiter
    assert locator.get(session_id).session_id == session_id, "the control: a running session is registered"
    await manager.close()
    with pytest.raises(RuntimeError):
        locator.get(session_id)
    reference = weakref.ref(manager)
    del manager, state, waiter
    gc.collect()
    assert reference() is None, "the process-wide locator kept the whole manager alive after it was closed"


def test_a_registration_made_since_is_not_released_by_the_old_owner(tmp_path: Path) -> None:
    places = ServiceLocator()
    old = SessionServices(session_id="s1", workspace_dir=tmp_path)
    new = SessionServices(session_id="s1", workspace_dir=tmp_path)
    places.register(old)
    places.register(new)
    places.release(old)
    assert places.get("s1") is new, "the restarted manager's registration stays"
    places.release(new)
    with pytest.raises(RuntimeError):
        places.get("s1")


async def test_a_shutdown_that_fails_still_releases_the_sessions(settings: Settings, db: Database) -> None:
    manager = await _manager(settings, db, ScriptedProvider([]))
    state = await manager.create_session("t")
    session_id = state.session.id
    assert locator.get(session_id).session_id == session_id

    async def refuse() -> None:
        raise OSError("the presence channel would not close")

    manager.presence.close = refuse  # type: ignore[method-assign]
    with pytest.raises(OSError):
        await manager.close()
    with pytest.raises(RuntimeError):
        locator.get(session_id)
