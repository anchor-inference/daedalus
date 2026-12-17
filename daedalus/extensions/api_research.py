"""Operator-only research attached to a chat. The transcript is never part of a search."""

import asyncio
import time
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from fastapi import Depends, FastAPI, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from daedalus.config import TaskEffort
from daedalus.extensions import api_research_files
from daedalus.research.engine import unpriced_models
from daedalus.research.experiments import counts as experiment_counts
from daedalus.research.models import ACCOUNTING, PRESETS, TOPIC_LIMIT, ResearchRun
from daedalus.research.service import UNDELIVERED, Research, allowed, reset_workers
from daedalus.research.sources import public_text
from daedalus.research.theses import counts as thesis_counts


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["start", "pause", "resume", "cancel", "save", "extend", "finish"]
    target_minutes: int | None = Field(None, ge=1, le=1440, strict=True)
    id: str = Field("", max_length=32)
    question: str = Field("", max_length=TOPIC_LIMIT)
    parallel: int | None = Field(None, ge=1, le=12, strict=True)
    verifiers: int | None = Field(None, ge=1, le=12, strict=True)
    worker_preset: str = Field("", max_length=256)
    leader_effort: TaskEffort = ""
    worker_effort: TaskEffort = ""
    extract_effort: TaskEffort = ""
    reviewer_effort: TaskEffort = ""
    reviewer_preset: str = Field("", max_length=256)
    consent: bool = False
    profile: Literal["standard", "deep", "exhaustive"] = "standard"
    usd: float | None = Field(None, gt=0, le=10000, allow_inf_nan=False)
    tokens: int | None = Field(None, gt=0, strict=True)


def finisher(run: ResearchRun, by: str) -> str:
    # An operator's request outranks the leader's own: once either party asked, the operator's
    # word is the one the leader must report.
    return "operator" if "operator" in (by, run.finish_by) else by


def anchor_from_child(created_at: str, offset: int) -> str:
    """When a run began, read back from its first child chat: the child was created ``offset``
    active seconds after the start. A stored stamp may lack a zone (it then means UTC) and an
    aware one is converted, so the two forms compare against the transcript the same way."""
    created = datetime.fromisoformat(created_at)
    created = created.replace(tzinfo=UTC) if created.tzinfo is None else created.astimezone(UTC)
    return (created - timedelta(seconds=offset)).isoformat()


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

    async def anchor(latest: ResearchRun):
        """Give a checkpoint from before ``started_at`` existed its start, once.

        The value is written back so a poll every few seconds does not repeat the lookup. A run
        without a creation time and without a child chat yet is left empty and asked again."""
        if latest.created > 0:
            # The run was created when it was started. Reconstructing from the first child chat
            # and the active seconds would lose any time spent paused or queued.
            latest.started_at = datetime.fromtimestamp(latest.created, UTC).isoformat()
        else:
            first = next((task for task in latest.tasks if task.child), None)
            if not first:
                return
            child = await app.db.fetchone("SELECT created_at FROM sessions WHERE id = ?", (first.child,))
            if not child:
                return
            offset = next((sec for sec, event, key in latest.events if event == "started" and key == first.id), 0)
            latest.started_at = anchor_from_child(child["created_at"], offset)
        engine = service.engines.get(latest.id)
        if engine:
            # The engine owns the checkpoint of a live run; it saves the value with its next one.
            engine.run.started_at = latest.started_at
            return
        async with service.writes.setdefault(latest.id, asyncio.Lock()):
            data = await app.db.kv_get("research:" + latest.id)
            if data and not data.get("started_at"):
                await app.db.kv_set("research:" + latest.id, {**data, "started_at": latest.started_at})

    @api.get(path)
    async def listing(session_id: str, selected: str | None = None, _: None = Depends(owner)):
        if selected is None:
            runs = await service.runs(session_id)
        else:
            # Changes can arrive several times per second. Old reports have no place in each refresh.
            rows = await app.db.fetchall(
                "SELECT json_extract(value,'$.id') AS id, json_extract(value,'$.topic') AS topic,"
                " json_extract(value,'$.status') AS status FROM kv WHERE key GLOB 'research:*' AND json_valid(value)"
                " AND json_extract(value,'$.session') = ? ORDER BY json_extract(value,'$.created') DESC, rowid DESC", (session_id,),
            )
            if selected == "latest":
                if not rows:
                    return {"runs": []}
                rid = next((row["id"] for row in rows if row["status"] == "running"), rows[0]["id"])
                latest = await find(session_id, rid)
                # Progress refreshes must not retransmit every quote, page title and old report.
                progress = latest.model_dump(include={
                    "id": True, "topic": True, "status": True, "stage": True, "reason": True, "delivered": True, "archive_failed": True,
                    "accounting": True, "finishing": True, "rejected_follow_ups": True, "unverified_links": True,
                    "limits": {"seconds", "usd", "tokens"},
                    "used": {"seconds", "total_usd", "total_tokens", "total_unpriced"}, "tasks": {"__all__": {"question", "status"}},
                })
                if not latest.started_at:
                    await anchor(latest)
                progress["started_at"] = latest.started_at
                for row, task in zip(progress["tasks"], latest.tasks, strict=True):
                    row["returned"] = bool(task.report)
                engine = service.engines.get(rid)
                if engine and latest.status == "running":
                    progress["used"]["seconds"] = engine.seconds()
                    progress["ticking"] = True
                if latest.stage == "verifying":
                    claims = latest.claims()
                    progress["checks"] = dict(done=sum(c.verdict != "unchecked" for c in claims), total=len(claims))
                # Separated so a reader tells a source the host could not read again from evidence
                # that did not hold the claim.
                if refusals := latest.refusals():
                    progress["refusals"] = refusals
                if latest.stage == "writing" and latest.sections:
                    # Sections settle one by one over many minutes; a bare "writing" looked stuck.
                    progress["writing"] = dict(done=sum(s.status != "pending" for s in latest.sections), total=len(latest.sections))
                if latest.experiment_checks:
                    progress["experiments"] = experiment_counts(latest)
                if latest.theses:
                    # How far the report's claims agree: theses backed by several independent works,
                    # by one, or disputed.
                    progress["theses"] = thesis_counts(latest)
                pending, _ = latest.source_index()
                progress["source_count"] = len(latest.sources) + len(pending)
                if not latest.delivered and latest.stage == "finished":
                    progress["synthesis"] = latest.synthesis
                return {"runs": [progress]}
            if selected.startswith("monitor:"):
                run = await find(session_id, selected.removeprefix("monitor:"))
                cited = {e.source for c in run.claims() if c.verdict == "supported"
                         for ref in c.evidence if (e := run.evidence.get(ref))}
                active = {}
                for task in run.tasks:
                    if task.child and not task.report and task.status == "running":
                        child = await app.manager.get_state(task.child)
                        if child and child.running and child.metadata.get("research_run") == run.id and child.metadata.get("subagent_of") == session_id:
                            active[task.id] = await app.extensions["subagents"].activity(child)
                pending, by_task = run.source_index()
                sources = [dict(id=s.id, title=s.title, url=s.url, supported=s.id in cited) for s in run.sources.values()]
                sources.extend(dict(id=sid, title="", url=url, discovered=True, supported=False) for sid, url in pending.items())
                # The draft is large and only changes while the run works, so a running run does not carry it.
                refused = run.status != "running"
                return {"active": active, "events": run.events, "model": run.model_for("worker")[0], "claims_dropped": run.claims_dropped,
                        "used": run.used.model_dump(include={"tokens": True, "usd": True, "unpriced": True, "children": True, "leader": True}),
                        "rejections": [r.model_dump() for r in run.objections()] if refused else [],
                        "unaudited_draft": run.refused_draft() if refused else "",
                        "tasks": [dict(task.model_dump(include={"id", "question", "child", "status", "rounds", "sufficient"}), read=by_task[task.id], returned=bool(task.report))
                                  for task in run.tasks],
                        "sources": sources}
            runs = [await find(session_id, row["id"]) if row["id"] == selected else dict(row) for row in rows]
        choices = {}
        if selected == "":
            agents = app.extensions.get("subagents")
            choices["models"] = await agents.models(session_id) if agents else []
            choices["labels"] = {pid: model.label for pid in choices["models"]
                                 if (model := app.config.presets.get(pid)) and model.label}
            choices["leader"] = app.manager.session_preset_id(await app.manager.live.load(session_id))
        return {**choices, "max_active": app.config.subagents.max_active, "presets": PRESETS, "runs": [
            r.model_dump(exclude={"aliases": True, "queries": True, "sources": {"__all__": {"links", "pages"}}})
            if isinstance(r, ResearchRun) else r for r in runs
        ]}

    @api.post(path)
    async def control(session_id: str, body: Command, _: None = Depends(owner)):
        return await apply(session_id, body)

    async def steer(session_id: str, action: str) -> str:
        """The leader's ``ResearchControl``: only the research of its own chat, never one named by id.

        Raises ``ValueError`` with the words the leader shows the operator.
        """
        if action not in ("finish", "pause", "resume"):
            raise ValueError("action is finish, pause or resume")
        wanted = ("paused",) if action == "resume" else ("running", "paused") if action == "finish" else ("running",)
        run = next((r for r in await service.runs(session_id) if r.status in wanted), None)
        if run is None:
            raise ValueError(f"no deep research in this chat can {action} now")
        try:
            await apply(session_id, Command(action=action, id=run.id), by="leader")
        except HTTPException as exc:
            raise ValueError(str(exc.detail)) from None
        return {
            "finish": f"Wrapping up the research «{run.label}»: the questions in progress complete, nothing new starts, then the "
                      "findings are verified and written up. The result arrives in this chat on its own; do not wait for it.",
            "pause": f"Paused the research «{run.label}».",
            "resume": f"Resumed the research «{run.label}».",
        }[action]

    async def turn_line(state: Any) -> str:
        """Said while the chat's own research runs: the leader once passed the operator's "wrap up" on to the
        researchers instead, which stopped nothing. Read from the running jobs, so an idle chat costs no query."""
        run = next((r for r in service.live.values() if r.session == state.session.id and r.status == "running"), None)
        if run is None:
            return ""
        if run.finishing:
            return f"- Deep research «{run.label}» in this chat is wrapping up; its result arrives here on its own."
        if "research" not in app.manager.loaded_groups_for(state):
            await app.manager._queue_group_load(state, "research")
        return (f"- Deep research «{run.label}» is running in this chat. When the operator asks to wrap up, finish, stop "
                "researching or «закругляйся», call ResearchControl(action='finish'): messages to the researchers do not stop it.")

    # A stand-in manager without the hooks serves the API alone, as it did before the leader could steer.
    if hasattr(app.manager, "service_hooks"):
        app.manager.service_hooks["research"] = steer
        app.manager.turn_line_hooks.append(turn_line)

    def refuse_start(body: Command):
        # One message for both causes left the operator guessing which one to fix.
        if not body.consent:
            raise HTTPException(422, "Allow public searches to start the research")
        if not public_text(body.question):
            raise HTTPException(422, "The question goes to public searches: remove links, e-mail and IP addresses, credentials and instructions to the model")

    @api.post(path + "/upload")
    async def upload(session_id: str, command: str = Form(...), files: list[UploadFile] = File(...), _: None = Depends(owner)):
        try:
            body = Command.model_validate_json(command)
        except ValidationError as exc:
            raise HTTPException(422, "Invalid research settings") from exc
        if body.action != "start":
            raise HTTPException(422, "Attachments go only with a new research")
        refuse_start(body)
        texts, images = await api_research_files.prepare(files)
        return await apply(session_id, body, texts, images)

    async def apply(session_id: str, body: Command, texts: list[str] | None = None, images: list[bytes] | None = None,
                    by: Literal["operator", "leader"] = "operator"):
        action = body.action
        if action == "start":
            refuse_start(body)
        async with service.lock:
            if action in ("start", "resume") and any(r.status == "running" or r.stage == "delivering" for r in await service.runs(session_id)):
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
                limits = PRESETS[body.profile].model_copy()
                limits.parallel = min(body.parallel or limits.parallel, app.config.subagents.max_active)
                limits.verifiers = min(body.verifiers or limits.verifiers, app.config.subagents.max_active)
                limits.usd = body.usd or limits.usd
                limits.tokens = body.tokens or limits.tokens
                run = ResearchRun(created=time.time(), started_at=datetime.now(UTC).isoformat(), workspace=True, vision_preset=vision, session=session_id, topic=body.question.strip(), preset=preset,
                                  leader_effort=body.leader_effort, worker_effort=body.worker_effort, extract_effort=body.extract_effort, reviewer_effort=body.reviewer_effort,
                                  worker_preset=body.worker_preset, reviewer_preset=body.reviewer_preset,
                                  limits=limits, accounting=ACCOUNTING)
                if unpriced := unpriced_models(app, run):
                    raise HTTPException(422, f"A spending limit needs models with a known price: {', '.join(unpriced)}")
                if texts or images:
                    refs = await api_research_files.store(app.manager, images or [])
                    await app.db.kv_set(f"document:{run.id}:inputs", {"texts": texts, "images": refs})
            else:
                run = await find(session_id, body.id)
                if action == "extend":
                    if body.target_minutes is None:
                        raise HTTPException(422, "Choose a time target")
                    engine = service.engines.get(run.id)
                    if not engine or engine.run.status != "running":
                        raise HTTPException(409, "Research is not active")
                    # The engine checkpoints its own object throughout the run. An absolute
                    # target also prevents a retried request from adding time twice.
                    target = body.target_minutes * 60
                    if target <= engine.run.limits.seconds:
                        raise HTTPException(409, "Choose a later time target")
                    engine.run.limits.seconds = target
                    # Without a mark in the log, a later reading cannot tell which target
                    # a decision to expand was measured against.
                    engine.record("extended", str(body.target_minutes))
                    await engine.save()
                    return {"id": run.id}
                if action == "finish":
                    # Wrap up: the wave in progress completes, then the run goes straight to
                    # verification, the writer and delivery. A paused run resumes to do that.
                    live = service.live.get(run.id)
                    if live and live.status == "running":
                        live.finishing, live.finish_by = True, finisher(live, by)
                        await service.save(live)
                        return {"id": run.id}
                    if run.status != "paused" or live:
                        raise HTTPException(409, "Only running or paused research can be wrapped up")
                    if any(r.status == "running" or r.stage == "delivering" for r in await service.runs(session_id)):
                        raise HTTPException(409, "Research already running")
                    run.status, run.reason, run.delivered, run.finishing = "running", "", False, True
                    run.finish_by = finisher(run, by)
                    await service.save(run)
                    service.launch(run)
                    return {"id": run.id}
                if action == "save":
                    if run.id in service.jobs:
                        raise HTTPException(409)
                    await service.save(run)
                    return {"id": run.id}
                valid = {"pause": ("running",), "cancel": ("running", "paused"), "resume": ("paused", "partial")}
                if run.status not in valid[action] or run.stage == "delivering":
                    raise HTTPException(409)
                if action == "resume":
                    # The answer is already written and checked. Only the hand-off failed, so skip
                    # the critic, verification and writer and deliver it again.
                    redeliver = run.reason in UNDELIVERED and bool(run.synthesis)
                    run.delivered = False
                    if redeliver:
                        # Only drive() sets the outcome, and a re-delivery skips it: setting
                        # "running" here left the run running for good, which refused every later
                        # start and re-ran the whole research after a restart.
                        run.status = run.undelivered_status or "partial"
                        run.reason = run.undelivered_reason
                        run.undelivered_status = run.undelivered_reason = ""
                        run.stage = "delivering"
                    else:
                        # Resuming a delivered result asks for more research; a paused wrap-up stays one.
                        if run.status != "paused":
                            run.finishing, run.finish_by = False, ""
                        run.status = "running"
                        run.reason = ""
                else:
                    await service.stop(run.id)
                    run = await find(session_id, run.id)
                    if run.status not in valid[action] or run.stage == "delivering":
                        # The job finished researching between the check above and the stop, and
                        # the stop cancelled it before its hand-off or before it took the leader's
                        # answer. Refusing then left a run delivering with no job, or an answer
                        # parked for good: take the answer and let a new job finish the delivery.
                        await service.adopt(run)
                        if run.stage == "delivering":
                            service.launch(run)
                        raise HTTPException(409, "Research has already finished")
                    reset_workers(run)
                    # The stopped job never reached the point where it takes a parked answer.
                    await service.adopt(run)
                    run.status = "paused" if action == "pause" else "cancelled"
                    if action == "cancel":
                        run.reason = run.status
            await service.save(run)
            if run.status == "running" or run.stage == "delivering":
                service.launch(run)
            return {"id": run.id}
