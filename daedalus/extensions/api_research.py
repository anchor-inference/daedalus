"""Operator-only research attached to a chat. The transcript is never part of a search."""

from typing import Any, Literal

from fastapi import Depends, FastAPI, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from daedalus.extensions import api_research_files
from daedalus.research.artifacts import artifacts
from daedalus.research.models import PRESETS, Limits, ResearchRun
from daedalus.research.service import Research, allowed, reset_workers
from daedalus.research.sources import public_text


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["start", "pause", "resume", "cancel", "extend", "add", "edit"]
    id: str = Field("", max_length=32)
    task: str = Field("", max_length=8)
    question: str = Field("", max_length=600)
    depends: list[str] = Field(default_factory=list, max_length=100)
    worker_preset: str = Field("", max_length=256)
    reviewer_preset: str = Field("", max_length=256)
    consent: bool = False
    profile: Literal["standard", "deep", "exhaustive"] = "standard"
    limits: Limits | None = None


def register(api: FastAPI, app: Any, auth: Any, service: Research):
    path = "/api/sessions/{session_id}/research"

    async def owner(session_id: str, who: dict = Depends(auth)):
        if who.get("via") in ("share", "device", "panel") or not app.manager:
            raise HTTPException(403)
        if not await allowed(app, session_id):
            raise HTTPException(403)

    async def find(session: str, rid: str):
        if len(rid) != 32:
            raise HTTPException(404)
        data = await app.db.kv_get("research:" + rid)
        if not data or data["session"] != session:
            raise HTTPException(404)
        return ResearchRun.model_validate(data)

    @api.get(path)
    async def listing(session_id: str, selected: str | None = None, _: None = Depends(owner)):
        if selected is None:
            runs = await service.runs(session_id)
        else:
            # Changes can arrive several times per second. Old reports have no place in each refresh.
            rows = await app.db.fetchall(
                "SELECT json_extract(value,'$.id') AS id, json_extract(value,'$.topic') AS topic,"
                " json_extract(value,'$.status') AS status FROM kv WHERE key GLOB 'research:*' AND json_valid(value)"
                " AND json_extract(value,'$.session') = ? ORDER BY rowid DESC", (session_id,),
            )
            runs = [await find(session_id, row["id"]) if row["id"] == selected else dict(row) for row in rows]
        choices = {}
        if selected == "":
            agents = app.extensions.get("subagents")
            choices["models"] = await agents.models(session_id) if agents else []
            choices["labels"] = {pid: model.label for pid in choices["models"]
                                 if (model := app.config.presets.get(pid)) and model.label}
            choices["leader"] = app.manager.session_preset_id(await app.manager.live.load(session_id))
        return {**choices, "presets": PRESETS, "runs": [
            r.model_dump(exclude={"aliases": True, "queries": True, "sources": {"__all__": {"links", "pages"}}})
            if isinstance(r, ResearchRun) else r for r in runs
        ]}

    @api.get(path + "/{rid}")
    async def export(session_id: str, rid: str, _: None = Depends(owner)):
        return artifacts(await find(session_id, rid))

    @api.post(path)
    async def control(session_id: str, body: Command, _: None = Depends(owner)):
        return await apply(session_id, body)

    @api.post(path + "/upload")
    async def upload(session_id: str, command: str = Form(...), files: list[UploadFile] = File(...), _: None = Depends(owner)):
        try:
            body = Command.model_validate_json(command)
        except ValidationError as exc:
            raise HTTPException(422, "Invalid research settings") from exc
        if body.action != "start" or not body.consent or not public_text(body.question):
            raise HTTPException(422, "Public topic and consent required")
        texts, images = await api_research_files.prepare(files)
        return await apply(session_id, body, texts, images)

    async def apply(session_id: str, body: Command, texts: list[str] | None = None, images: list[bytes] | None = None):
        action = body.action
        if action in ("start", "add", "edit", "extend") and (not body.consent or not public_text(body.question)):
            raise HTTPException(422, "Public topic and explicit consent required")
        async with service.lock:
            if action in ("start", "resume", "extend") and any(r.status == "running" for r in await service.runs(session_id)):
                raise HTTPException(409, "Research already running")
            if action == "start":
                preset = app.manager.session_preset_id(await app.manager.live.load(session_id))
                agents = app.extensions.get("subagents")
                models = await agents.models(session_id) if agents else []
                if not preset or not {preset, body.worker_preset or preset, body.reviewer_preset or preset}.issubset(models):
                    raise HTTPException(409, "Choose a session preset allowed for subagents")
                vision = ""
                if images:
                    route = app.manager.vision_preset_for(session_id)
                    vision = preset if app.config.presets[preset].images else route[0] if route else ""
                    if vision not in models or not app.config.presets[vision].images:
                        raise HTTPException(422, "Choose an allowed image model in vision settings")
                run = ResearchRun(vision_preset=vision, session=session_id, topic=body.question.strip(), preset=preset,
                                  worker_preset=body.worker_preset, reviewer_preset=body.reviewer_preset,
                                  limits=body.limits or PRESETS[body.profile])
                if texts or images:
                    refs = await api_research_files.store(app.manager, images or [])
                    await app.db.kv_set(f"document:{run.id}:inputs", {"texts": texts, "images": refs})
            else:
                run = await find(session_id, body.id)
                valid = {"pause": ("running",), "cancel": ("running", "paused"), "resume": ("paused", "partial"),
                         "extend": ("completed", "partial", "cancelled"), "add": ("paused",), "edit": ("paused",)}
                if run.status not in valid[action]:
                    raise HTTPException(409)
                if action in ("pause", "cancel"):
                    await service.stop(run.id)
                    run = await find(session_id, run.id)
                    if run.status not in valid[action]:
                        raise HTTPException(409)
                    reset_workers(run)
                    run.status = "paused" if action == "pause" else "cancelled"
                    if action == "cancel":
                        run.reason = run.status
                if action == "edit":
                    target = next((t for t in run.tasks if t.id == body.task), None)
                    if not target or target.status != "pending" or target.rounds:
                        raise HTTPException(409, "Only unstarted questions can be replaced")
                    if any(t.question.casefold() == body.question.strip().casefold() for t in run.tasks):
                        raise HTTPException(422, "Duplicate question")
                    target.question = target.query = body.question.strip()
                    target.candidates = []
                    target.provider = "web"
                if action in ("extend", "add"):
                    if body.limits:
                        run.limits = body.limits
                    if not run.add(body.question, body.depends):
                        raise HTTPException(422, "Invalid or duplicate question")
                    run.tasks[-1].query = body.question
                    run.covered, run.stale, run.synthesis = False, 0, ""
                if action in ("resume", "extend"):
                    if body.limits:
                        run.limits = body.limits
                    if run.status != "paused":
                        run.reason = ""
                    run.status = "running"
            await service.save(run)
            if run.status == "running":
                service.launch(run)
            return {"id": run.id}
