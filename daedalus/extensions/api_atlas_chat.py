"""The Archivist's conversation: one long-lived session of the Atlas role, made the first time it is opened.

The Archivist is an ordinary Daedalus session in every way the app can see — the session routes, the
stream, attachments, stop, retry, the model chip — and a role in every way the host decides: its metadata
carries ``atlas``, which gives it the Archivist's prompt and its own registry of tools
(``SessionManager.atlas_tools``), keeps it out of the Agents and Orchestration lists, and refuses it a live
link. It is also ``private``: it reads sensitive pages, so its transcript is never learned from, indexed or
found from another chat.

The office works like the main orchestrator's: a kv entry names the session that holds it, set by a
compare-and-set so two windows opening Atlas at once make one Archivist. "A new conversation" makes another
and moves the office to it; the old one keeps its history and its role.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, HTTPException

from daedalus.atlas.prompts import turn_state
from daedalus.extensions.api_atlas_telegram import telegram_services
from daedalus.extensions.atlas import atlas_service
from daedalus.memory.privacy import PRIVATE_KEY
from daedalus.tools.atlas import HOOK

if TYPE_CHECKING:
    from collections.abc import Callable

    from daedalus.app import Application
    from daedalus.host.session_runner import SessionState

logger = logging.getLogger(__name__)

SESSION_KEY = "atlas.archivist.session"
"""kv: the id of the session that holds the Archivist's office."""
PROJECT_KIND = "atlas"
PROJECT_DIR = "atlas-archivist"
TITLE = "Archivist"
ROLE_KEY = "atlas"


class Archivist:
    """The installation's Archivist office."""

    def __init__(self, app: Application) -> None:
        self.app = app
        assert app.manager is not None
        self.manager = app.manager
        self._lock = asyncio.Lock()
        self._id: str | None = None

    async def session_id(self) -> str:
        """The session holding the office now; empty when there is none yet."""
        if self._id is None:
            self._id = str(await self.manager.db.kv_get(SESSION_KEY, "") or "")
        return self._id

    async def ensure(self) -> str:
        """The Archivist's session, made the first time anyone opens it and found again afterwards."""
        async with self._lock:
            current = await self.session_id()
            if current and await self.manager.get_state(current) is not None:
                return current
            made = await self._new_session()
            if not await self._swap(current, made):
                await self.manager.delete_session(made)
                self._id = None
                return await self.session_id()
            return made

    async def replace(self) -> str:
        """A new conversation with the Archivist; the old one stays, with its history and its role."""
        async with self._lock:
            old = await self.session_id()
            made = await self._new_session()
            if not await self._swap(old, made):
                await self.manager.delete_session(made)
                self._id = None
                return await self.session_id()
            return made

    async def _swap(self, expect: str, value: str) -> bool:
        """Compare-and-set of the office in one statement: two first openings cannot both win."""
        async with self.manager.db.transaction() as conn:
            if expect:
                cursor = await conn.execute("UPDATE kv SET value = ? WHERE key = ? AND value = ?", (json.dumps(value), SESSION_KEY, json.dumps(expect)))
            else:
                cursor = await conn.execute(
                    "INSERT INTO kv(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value WHERE kv.value IN ('\"\"', 'null')",
                    (SESSION_KEY, json.dumps(value)),
                )
            won = cursor.rowcount == 1
            await cursor.close()
        if won:
            self._id = value
        return won

    async def _new_session(self) -> str:
        manager = self.manager
        project = await manager.projects.ensure_system(PROJECT_KIND, name="Atlas", root=manager.settings.workspaces_dir / PROJECT_DIR)
        # Never mirrored to Telegram: the conversation holds sensitive pages, and a chat there is not the mode.
        metadata: dict[str, Any] = {ROLE_KEY: True, PRIVATE_KEY: True, "telegram_detached": True}
        state = await manager.create_session(TITLE, metadata=metadata, project_id=project.id)
        return state.session.id

    async def view(self) -> dict[str, Any]:
        session_id = await self.session_id()
        state = await self.manager.get_state(session_id) if session_id else None
        if state is None:
            return {"session_id": "", "model": "", "busy": False}
        live = await self.manager.live.load(session_id)
        chosen = self.manager.config.default_preset(live.get("preset") or None)
        model = chosen[0] if chosen is not None else ""
        return {"session_id": session_id, "model": model, "busy": self.manager.is_running(session_id)}

    async def turn_notes(self, state: SessionState) -> str | None:
        """The manager's turn-notes hook: the vault's counts and the operator's ``schema.md``, every Archivist turn."""
        if not state.metadata.get(ROLE_KEY):
            return None
        service = atlas_service(self.app)
        if service is None:
            return "\n- Atlas is switched off on this installation: the wiki's tools answer that it is off. Tell the operator."
        self._attach_telegram()
        try:
            return "\n" + await turn_state(service)
        except Exception:  # noqa: BLE001 — a turn starts without the counts rather than not at all
            logger.warning("could not read the state of the Atlas vault", exc_info=True)
            return None

    def _attach_telegram(self) -> None:
        # Looked up at the Archivist's first turn and not at install: built before the Atlas service had
        # started, the Telegram holder would open a second store over the vault, and the store's lock is
        # what keeps an imported message's page from interleaving with an edit.
        if getattr(self.manager, "atlas_telegram", None) is not None:
            return
        self.manager.atlas_telegram = telegram_services(self.app)  # type: ignore[attr-defined]

    def attach(self) -> None:
        manager = self.manager
        # A function rather than the service: the tools find the service the Atlas extension holds now,
        # whichever of the two extensions started first.
        manager.service_hooks[HOOK] = lambda: atlas_service(self.app)
        manager.turn_notes_hooks.append(self.turn_notes)


def archivist_of(app: Application) -> Archivist | None:
    found = app.extensions.get("atlas_archivist")
    return found if isinstance(found, Archivist) else None


def register(api: FastAPI, app: Application, auth: Callable[..., Any]) -> None:
    def office() -> Archivist:
        found = archivist_of(app)
        if found is None or atlas_service(app) is None:
            raise HTTPException(404, "Atlas is not running on this installation")
        return found

    @api.get("/api/atlas/chat")
    async def get_archivist(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """The Archivist's session (empty until first opened), its model and whether it is answering now."""
        return await office().view()

    @api.post("/api/atlas/chat")
    async def open_archivist(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """The Archivist's session, made the first time the operator opens Atlas's chat."""
        return {"session_id": await office().ensure()}

    @api.post("/api/atlas/chat/replace")
    async def replace_archivist(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """A fresh conversation with the Archivist; the old one keeps its history."""
        return {"session_id": await office().replace()}


async def install(app: Application) -> list[asyncio.Task[None]]:
    archivist = Archivist(app)
    app.extensions["atlas_archivist"] = archivist
    archivist.attach()
    return []


__all__ = ["Archivist", "PROJECT_KIND", "SESSION_KEY", "archivist_of", "install", "register"]
