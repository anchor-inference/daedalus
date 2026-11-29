"""The assistant's conversation: one long-lived session of the Atlas role, made the first time it is opened.

The assistant is an ordinary Daedalus session in every way the app can see — the session routes, the
stream, attachments, stop, retry, the model chip — and a role in every way the host decides: its metadata
carries ``atlas``, which gives it the assistant's prompt and its own registry of tools
(``SessionManager.atlas_tools``), keeps it out of the Agents and Orchestration lists, and refuses it a live
link. It is also ``private``: it reads sensitive pages, so its transcript is never learned from, indexed or
found from another chat.

The office works like the main orchestrator's: a kv entry names the session that holds it, set by a
compare-and-set so two windows opening Atlas at once make one assistant. "A new conversation" makes another
and moves the office to it; the old one keeps its history and its role.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, HTTPException, Query

from daedalus.atlas.context import FULL_OPEN, assistant_context, delta
from daedalus.atlas.spend import price_of
from daedalus.extensions.api_atlas import refused
from daedalus.extensions.api_atlas_telegram import telegram_services
from daedalus.extensions.atlas import atlas_service
from daedalus.memory.privacy import PRIVATE_KEY
from daedalus.stores.atlas import AtlasError
from daedalus.tools.atlas import HOOK, handed_pages, handover_text

if TYPE_CHECKING:
    from collections.abc import Callable

    from daedalus.app import Application
    from daedalus.host.session_runner import SessionState

logger = logging.getLogger(__name__)

SESSION_KEY = "atlas.archivist.session"
"""kv: the id of the session that holds the assistant's office."""
PROJECT_KIND = "atlas"
PROJECT_DIR = "atlas-archivist"
TITLE = "Atlas"
ROLE_KEY = "atlas"
CONTEXT_KEY = "atlas_context"
"""Session metadata: the hash of each context section as the model was last told it."""


class Archivist:
    """The installation's assistant office."""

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
        """The assistant's session, made the first time anyone opens it and found again afterwards."""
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
        """A new conversation with the assistant; the old one stays, with its history and its role."""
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
        chosen = manager.config.atlas.chat_preset
        if chosen and chosen in manager.config.presets:
            # The operator's choice for the assistant, made in Atlas's settings, is the session's own from its
            # first turn; the chip and the composer's picker then show it and change it like any chat's.
            await manager.set_model(state.session.id, preset=chosen)
        return state.session.id

    async def view(self) -> dict[str, Any]:
        session_id = await self.session_id()
        state = await self.manager.get_state(session_id) if session_id else None
        live = await self.manager.live.load(session_id) if state is not None else {}
        config = self.manager.config
        chosen = config.default_preset(live.get("preset") or config.atlas.chat_preset or None)
        model = chosen[0] if chosen is not None else ""
        return {"session_id": session_id if state is not None else "", "model": model, **self.price(model), "busy": bool(state) and self.manager.is_running(session_id)}

    def price(self, preset_id: str) -> dict[str, Any]:
        """What the answering model costs, for the chip that names it: the conversation is the one place Atlas
        spends on a model the operator picked himself, so the price is always in sight, never looked up."""
        preset = self.manager.config.presets.get(preset_id) if preset_id else None
        if preset is None:
            return {"model_name": "", "billing": "", "usd_in": None, "usd_out": None}
        billing, _dearer, _kind = price_of(self.manager, preset_id)
        usd_in = usd_out = None
        if billing == "metered":
            try:
                found = self.manager.providers.get(preset.provider).endpoint.pricing_for(preset.model)
            except Exception:  # noqa: BLE001 — a provider with no live adapter has no price to show
                found = None
            if found is not None:
                usd_in, usd_out = found.input, found.output
        return {"model_name": preset.display(preset_id), "billing": billing, "usd_in": usd_in, "usd_out": usd_out}

    async def turn_notes(self, state: SessionState) -> str | None:
        """The manager's turn-notes hook: the assistant's context block (:mod:`daedalus.atlas.context`). The whole
        block goes with the first run, and again once the history no longer holds it (a compaction summarised it,
        a revert cut it); every other run carries only the sections that changed, or nothing."""
        if not state.metadata.get(ROLE_KEY):
            return None
        service = atlas_service(self.app)
        if service is None:
            return "\n- Atlas is switched off on this installation: the wiki's tools answer that it is off. Tell the operator."
        # A new turn: the buttons offered under the last answer belong to that answer, not to the next one.
        await service.withdraw_offer(state.session.id)
        try:
            self._attach_telegram()
            told = dict(state.metadata.get(CONTEXT_KEY) or {})
            if told and not await self._history_holds_block(state):
                told = {}
            text, hashes = delta(told, await assistant_context(service, now=datetime.now(UTC)))
            if hashes != told:
                for meta in (state.metadata, state.session.metadata):
                    meta[CONTEXT_KEY] = hashes
                await self.manager.sessions.update_metadata(state.session.id, state.session.metadata)
            return "\n" + text if text else ""
        except Exception:  # noqa: BLE001 — a turn starts without the block rather than not at all
            logger.warning("could not prepare the assistant's turn", exc_info=True)
            return None

    async def _history_holds_block(self, state: SessionState) -> bool:
        for message in await self.manager._working_history(state):
            for block in message.content_blocks:
                if FULL_OPEN in (getattr(block, "text", "") or ""):
                    return True
        return False

    def _attach_telegram(self) -> None:
        # Looked up at the assistant's first turn and not at install: built before the Atlas service had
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
        """The assistant's session (empty until first opened), its model with the model's price, and whether it is answering now."""
        return await office().view()

    @api.post("/api/atlas/chat")
    async def open_archivist(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """The assistant's session, made the first time the operator opens Atlas."""
        return {"session_id": await office().ensure()}

    @api.get("/api/atlas/chat/actions")
    async def archivist_actions(session: str = Query(..., max_length=64), _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """What the assistant offered under its latest answer in ``session`` (``SuggestNext``); empty when nothing."""
        office()
        service = atlas_service(app)
        found = await service.offered(session) if service is not None else None
        return {"actions": list(found["actions"]) if found else [], "at": found["at"] if found else None}

    @api.post("/api/atlas/chat/actions/{action_id}")
    async def archivist_action_do(action_id: str, session: str = Query(..., max_length=64), _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Do one offered action: the event booked (as BridgeCalendar books it), the task put on the project's
        board with the pages handed over, the page created. 409 when it was already done or is no longer offered."""
        office()
        service = atlas_service(app)
        found = await service.offered(session) if service is not None else None
        action = next((a for a in (found or {}).get("actions", []) if a["id"] == action_id), None)
        if service is None or action is None:
            raise HTTPException(409, "that action is no longer offered")
        if action["done"]:
            raise HTTPException(409, "that action was already done")
        try:
            if action["kind"] == "calendar":
                event, _reminder = await service.book_date(action["page"], start_at=action["date"], title=action["title"], all_day=len(action["date"]) == 10,
                                                           actor="operator")
                result = {"event_id": event["event_id"], "date": action["date"]}
            elif action["kind"] == "task":
                add = (getattr(app.manager, "service_hooks", None) or {}).get("board.add")
                if add is None:
                    raise HTTPException(503, "the board is not running on this installation")
                pages, sensitive, _missing = await handed_pages(service, list(action.get("pages") or []))
                if sensitive:
                    raise HTTPException(409, "a sensitive page never leaves Atlas: " + "; ".join(sensitive))
                task = await add(title=action["title"], notes=handover_text(action.get("body") or action["title"], pages), project_id=action["project_id"], operator=True)
                result = {"task_id": task["id"], "project_id": action["project_id"]}
            else:
                node = await service.create_page(title=action["title"], kind="thought", body_md=action.get("body") or "", reason="saved from an answer of the assistant")
                result = {"slug": node["slug"]}
        except (AtlasError, ValueError) as exc:
            raise refused(exc) from None
        action["done"] = result
        await service.offer(session, found)  # type: ignore[arg-type]
        return {"action": action}

    @api.post("/api/atlas/chat/replace")
    async def replace_archivist(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """A fresh conversation with the assistant; the old one keeps its history."""
        return {"session_id": await office().replace()}


async def install(app: Application) -> list[asyncio.Task[None]]:
    archivist = Archivist(app)
    app.extensions["atlas_archivist"] = archivist
    archivist.attach()
    return []


__all__ = ["Archivist", "PROJECT_KIND", "SESSION_KEY", "archivist_of", "install", "register"]
