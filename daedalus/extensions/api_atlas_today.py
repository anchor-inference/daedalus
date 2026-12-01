"""Today's routes: the brief, the suggestions and their three answers, and the mutes "Never about this" left.

Every route is the mode itself, used by the operator, under ``/api/atlas/`` like the rest of the mode's, so
no live link or side panel reaches them. The work is :class:`daedalus.extensions.atlas_assistant.Assistant`'s.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Query
from pydantic import BaseModel, Field

from daedalus.atlas import brief as atlas_brief
from daedalus.atlas.nudges import Policy, nudge_dict
from daedalus.extensions.api_atlas import refusal
from daedalus.extensions.atlas import atlas_service
from daedalus.extensions.atlas_assistant import Assistant, assistant_of

if TYPE_CHECKING:
    from daedalus.app import Application


class ActBody(BaseModel):
    choice: Literal["do", "later", "never"]


class MuteBody(BaseModel):
    subject: str = Field(max_length=64)
    reason: str = Field("", max_length=300)


class OfferBody(BaseModel):
    on: bool


def register(api: FastAPI, app: Application, auth: Callable[..., Any]) -> None:
    def running() -> Assistant:
        found = assistant_of(app)
        if found is None or atlas_service(app) is None:
            raise HTTPException(404, "Atlas is not running on this installation")
        return found

    @api.get("/api/atlas/today")
    async def atlas_today(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Today: the brief, the suggestions waiting for an answer, what the last background run did, the state."""
        return await running().today()

    @api.post("/api/atlas/today/brief")
    async def atlas_brief_now(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """The brief gathered again now; nothing is posted (that is the morning's job)."""
        assistant = running()
        made = await assistant.regenerate()
        return {"brief": atlas_brief.brief_dict(made, lang=assistant.language(), offer_telegram=await assistant.offer_telegram())}

    @api.post("/api/atlas/today/brief/telegram")
    async def atlas_brief_offer(body: OfferBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """The brief's one-time offer answered: on turns ``[atlas] brief_telegram`` on; either way it is not offered again."""
        assistant = running()
        await assistant.answer_offer(body.on)
        return {"brief_telegram": app.config.atlas.brief_telegram, "offer_telegram": await assistant.offer_telegram()}

    @api.get("/api/atlas/nudges")
    async def atlas_nudges(status: str = Query("", max_length=16), _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Suggestions of one status; with none, the ones shown and waiting for an answer."""
        if status and status not in ("queued", "shown", "done", "later", "never", "expired"):
            raise HTTPException(400, f"unknown status {status!r}")
        return {"nudges": [nudge_dict(n) for n in await running().book.listing(status or None)]}

    @api.post("/api/atlas/nudges/scan")
    async def atlas_nudges_scan(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Look for suggestions now (code only, no model call), under the same rules as the background scan."""
        assistant = running()
        settings = assistant.settings()
        tally = await assistant.book.scan(datetime.now(UTC), zone=settings["zone"], quiet_hours=settings["quiet_hours"],
                                          policy=Policy(settings["per_day"], settings["repeat_days"]), lang=settings["lang"], deliver=assistant.deliver)
        return {"tally": tally, "nudges": [nudge_dict(n) for n in await assistant.book.listing()]}

    @api.post("/api/atlas/nudges/{nudge_id}/act")
    async def atlas_nudge_act(nudge_id: str, body: ActBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Do it, Later or Never about this. 404 for no such suggestion, 409 when it was already answered."""
        try:
            return await running().act(nudge_id, body.choice)
        except LookupError:
            raise refusal(404, "atlas.not_found", "no such suggestion") from None
        except ValueError as exc:
            raise refusal(409, "atlas.conflict", str(exc)) from None

    @api.get("/api/atlas/nudges/mutes")
    async def atlas_nudge_mutes(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """What "Never about this" silenced, newest first, for the mode's Settings to list with an undo."""
        return {"mutes": await running().book.mutes()}

    @api.post("/api/atlas/nudges/mutes", status_code=201)
    async def atlas_nudge_mute(body: MuteBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Mute a whole kind of suggestion ("kind:<kind>"), from the weekly review's list of the kinds he keeps
        turning away. Only kinds: a page or a subject is muted by answering its suggestion."""
        assistant = running()
        if not body.subject.startswith("kind:") or not body.subject.removeprefix("kind:").replace("_", "").isalnum():
            raise refusal(422, "atlas.refused", "only a kind is muted here")
        await assistant.book.mute(body.subject, body.reason or body.subject, datetime.now(UTC))
        return {"mutes": await assistant.book.mutes()}

    @api.delete("/api/atlas/nudges/mutes/{subject:path}")
    async def atlas_nudge_unmute(subject: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        assistant = running()
        if not await assistant.book.unmute(subject):
            raise HTTPException(404, "no such mute")
        return {"mutes": await assistant.book.mutes()}


__all__ = ["register"]
