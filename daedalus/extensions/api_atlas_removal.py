"""Removals: the card the operator answers with one press, whoever proposed the set.

The assistant proposes through ``WikiRemove``; the operator proposes his own from Memory or Sources here. Either
way the set is frozen when proposed and carried out only by ``POST …/answer``, which is the operator's route under
his own login: no tool reaches it, so the assistant cannot approve what it proposed.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Literal

from fastapi import Depends, FastAPI, Query
from pydantic import BaseModel, Field

from daedalus.atlas import removal, strike
from daedalus.extensions.api_atlas import _answering, refusal
from daedalus.extensions.atlas import AtlasService, atlas_service

if TYPE_CHECKING:
    from daedalus.app import Application


class ProposeBody(BaseModel):
    slugs: list[str] = Field(default_factory=list, max_length=removal.MAX_PAGES)
    raws: list[str] = Field(default_factory=list, max_length=removal.MAX_PAGES)
    sources: bool = False
    reason: str = Field("", max_length=500)
    suggested: Literal["archive", "delete"] = "archive"


class AnswerBody(BaseModel):
    action: Literal["archive", "delete", "strike", "cancel"]
    keep: list[str] = Field(default_factory=list, max_length=removal.MAX_PAGES)
    keep_raws: list[str] = Field(default_factory=list, max_length=removal.MAX_PAGES)


def register(api: FastAPI, app: Application, auth: Callable[..., Any]) -> None:
    def service() -> AtlasService:
        found = atlas_service(app)
        if found is None:
            raise refusal(404, "atlas.off", "The Atlas mode is switched off")
        return found

    @api.get("/api/atlas/removals")
    async def atlas_removals(session: str = Query("", max_length=64), _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """The removals of a conversation still waiting for the operator's answer (the card under the answer), and the
        strikes, which wait on the same card."""
        store = service().store
        return {"removals": await removal.pending(store, session), "strikes": await strike.pending(store, session)}

    @api.post("/api/atlas/removals", status_code=201)
    async def atlas_removal_propose(body: ProposeBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """The operator's own set (pages picked in Memory, sources in Sources): frozen and shown on the same card."""
        s = service()
        with _answering():
            return await removal.propose(s, removal.Wanted(slugs=body.slugs, raws=body.raws, sources=body.sources),
                                         reason=body.reason.strip() or "-", suggested=body.suggested, proposed_by="operator")

    @api.get("/api/atlas/sources")
    async def atlas_sources(q: str = Query("", max_length=200), group: str = Query("", max_length=16), state: str = Query("", max_length=16),
                            offset: int = Query(0, ge=0), limit: int = Query(removal.SOURCES_PAGE, ge=1, le=500),
                            _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Every source the wiki keeps, for the Sources list: filtered, searched, one page at a time."""
        return await removal.sources_page(service().store, text=q, group=group, state=state, offset=offset, limit=limit)

    @api.get("/api/atlas/removals/{removal_id}")
    async def atlas_removal(removal_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        with _answering():
            return await removal.view(service().store, removal_id)

    @api.post("/api/atlas/removals/{removal_id}/answer")
    async def atlas_removal_answer(removal_id: str, body: AnswerBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """The one press: archive, delete for good, or cancel; 409 when it was answered already or expired."""
        s = service()
        with _answering():
            if strike.is_strike(removal_id):
                return await strike.answer(s, removal_id, body.action, keep=body.keep, lang=s.language())
            return await removal.answer(s, removal_id, body.action, keep=body.keep, keep_raws=body.keep_raws, lang=s.language())
