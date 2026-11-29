"""Every way one session reaches another, closed for the Archivist's conversations.

The Archivist reads the operator's sensitive pages, so what it says quotes them. Nothing outside the
Atlas mode may list its conversations or read their history: not the sidebar and every other list
(they are all fed by ``SessionManager.list_sessions``), not the agent's search across chats, not a side
question, a guest, a contact or an inbound agent talk, not the learning records and the memory pass.
One row per path; each fails if that path is reopened.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from daedalus.extensions.learning import Learning
from daedalus.host import btw, prompt_coach
from daedalus.host.session_runner import SessionManager
from daedalus.search import chats
from daedalus.tools.history import chat_search, history_expand, recent_chats
from tests.unit.test_chat_search import Tools, chat, world  # noqa: F401 — the fixture is used by name

ARCHIVIST = {"atlas": True, "telegram_detached": True}


class State:
    def __init__(self, metadata: dict[str, Any]) -> None:
        self.metadata = metadata
        self.session = SimpleNamespace(id="arch", metadata=metadata)
        self.project = SimpleNamespace(id="p", settings=SimpleNamespace(ephemeral=True, system=""))
        self.guest_turn = None
        self.engine = None
        self.run_history_start = 0


class Manager:
    """Just what the session-reaching checks read, with the manager's own predicates."""

    is_atlas = staticmethod(SessionManager.is_atlas)
    is_dispatcher = staticmethod(SessionManager.is_dispatcher)

    def __init__(self, state: State) -> None:
        self.state = state
        self.db = None

    async def get_state(self, session_id: str) -> State:
        return self.state

    def live_state(self, session_id: str) -> State:
        return self.state

    def is_private(self, session_id: str) -> bool:
        return False

    def touched(self, session_id: str) -> None:
        return None

    def is_orchestrator(self, state: Any) -> bool:
        return False

    def is_companion(self, state: Any) -> bool:
        return False


@pytest.fixture
async def archivist(db: Any, world: Tools) -> Tools:  # noqa: F811 — the fixture by its name
    await chat(db, "arch", "kombain: the Archivist quoted the passport page", plain=True, metadata=ARCHIVIST, at="2026-10-24T10:00:00+00:00")
    await chat(db, "arch-old", "kombain: an earlier Archivist conversation", plain=True, metadata=ARCHIVIST, at="2026-10-24T11:00:00+00:00")
    return world


async def test_the_lists_leave_the_archivist_out() -> None:
    # Every list of chats (the sidebar, the palette, the phone's drawer, the inbox, Telegram's /sessions
    # and /use, the panel and remote lists) is built by SessionManager.list_sessions, which skips these.
    assert prompt_coach.hidden(ARCHIVIST) and prompt_coach.hidden('{"atlas": true}')
    assert not prompt_coach.hidden({"telegram_detached": True})


async def test_the_agents_search_across_chats_never_reaches_the_archivist(db: Any, archivist: Tools) -> None:
    assert not chats.searchable(ARCHIVIST)
    found = await archivist(chat_search, "plain-2", query="kombain")
    assert "arch" not in found.content and "passport" not in found.content
    recent = await archivist(recent_chats, "plain-2", n=20)
    assert "id=arch" not in recent.content
    expand = await archivist(history_expand, "plain-2", from_seq=1, session_id="arch")
    assert expand.is_error and "passport" not in expand.content
    rows = await db.fetchall(f"SELECT s.id FROM sessions s WHERE {chats.SEARCHABLE_SQL}")
    assert {"arch", "arch-old"}.isdisjoint({r["id"] for r in rows}), "the memory pass reads through the same SQL"


async def test_no_guest_contact_or_agent_talk_reaches_the_archivist() -> None:
    manager = Manager(State(ARCHIVIST))
    for level in ("read", "all", "trusted"):
        # A contact's link, a guest link and an inbound agent talk are all held to this, for the turn too.
        refused = await SessionManager.guest_ready(manager, "arch", level)  # type: ignore[arg-type]
        assert "Archivist" in refused, level
    # Agent links belong to an ordinary chat; the Archivist is not one, so it opens no talk either.
    assert not SessionManager.ordinary_chat(manager, manager.state)  # type: ignore[arg-type]


async def test_a_side_question_is_not_lent_the_archivists_history() -> None:
    manager = Manager(State(ARCHIVIST))
    with pytest.raises(btw.BtwRefused, match="Archivist"):
        await btw.open_btw(manager, "arch", "what did it say about the passport?")  # type: ignore[arg-type]


async def test_the_learning_records_keep_nothing_of_an_archivist_turn() -> None:
    written: list[Any] = []

    class Recording:
        async def fetchone(self, *args: Any) -> None:
            return None

        async def execute(self, *args: Any) -> None:
            written.append(args)

    manager = Manager(State(ARCHIVIST))
    app = SimpleNamespace(manager=manager, db=Recording())
    await Learning(app).on_run_finished("arch", "run-1", "completed")  # type: ignore[arg-type]
    assert written == [], "a learning record was written for an Archivist turn"
    manager.state = State({"telegram_detached": True})
    await Learning(app).on_run_finished("chat", "run-2", "completed")  # type: ignore[arg-type]
    assert written, "an ordinary chat's run is recorded (the fake is good enough to tell the two apart)"
