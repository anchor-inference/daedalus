"""The composer's long recordings and meeting notes: send one, follow it, ask for its note, save the note."""

from __future__ import annotations

import secrets
from collections.abc import Callable
from datetime import date
from typing import Any

from fastapi import Depends, FastAPI, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, ConfigDict

from daedalus.extensions.meetings import UPLOAD_MAX, MeetingJob, MeetingService, forget_old, safe_suffix
from daedalus.stores.notes import NoteError


class CalendarBody(BaseModel):
    day: str
    """The day the entry goes on, ``YYYY-MM-DD``."""


class NoteBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = ""
    body: str = ""
    """The note as the operator left it after reading it over; empty is the note as it was written."""


def register(api: FastAPI, app: Any, auth: Callable[..., Any]) -> None:
    def service() -> MeetingService:
        found = app.extensions.get("meetings")
        if found is None:
            raise HTTPException(503, "meeting notes are not installed")
        return found  # type: ignore[no-any-return]

    async def job_of(session_id: str, job_id: str) -> MeetingJob:
        try:
            return await service().get(job_id, session_id)
        except KeyError:
            raise HTTPException(404, "no such recording; it was cancelled, or it is more than a week old") from None

    @api.post("/api/sessions/{session_id}/meeting")
    async def start_meeting(
        session_id: str,
        audio: UploadFile = File(...),
        keep: bool = Form(False),
        notes: bool = Form(True),
        _: dict[str, Any] = Depends(auth),
    ) -> dict[str, Any]:
        """A long recording; answers at once with the job to follow. ``notes`` writes its note when the
        words are in; without it the job ends with the words, and the note can be asked for later."""
        meetings = service()
        if not meetings.available():
            raise HTTPException(409, "speech-to-text is not set up (Settings → Voice input)")
        try:
            folder = await meetings.folder(session_id)
        except KeyError:
            raise HTTPException(404, "no such session") from None
        folder.mkdir(parents=True, exist_ok=True)
        forget_old(folder)
        target = folder / f"upload-{secrets.token_hex(6)}{safe_suffix(audio.filename or '', audio.content_type or '')}"
        size = 0
        try:
            with target.open("wb") as fh:
                while chunk := await audio.read(1 << 20):
                    size += len(chunk)
                    if size > UPLOAD_MAX:
                        raise HTTPException(413, f"a recording may be up to {UPLOAD_MAX >> 20} MB")
                    fh.write(chunk)
        except BaseException:
            target.unlink(missing_ok=True)
            raise
        job = meetings.start(session_id, target, name=audio.filename or target.name, keep=keep, notes=notes)
        return job.view()

    @api.get("/api/sessions/{session_id}/meeting/{job_id}")
    async def meeting_progress(session_id: str, job_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        return (await job_of(session_id, job_id)).view()

    @api.delete("/api/sessions/{session_id}/meeting/{job_id}")
    async def meeting_cancel(session_id: str, job_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Stop a recording's work and forget it, the recording with it."""
        await service().cancel(await job_of(session_id, job_id))
        return {"cancelled": job_id}

    @api.post("/api/sessions/{session_id}/meeting/{job_id}/notes")
    async def meeting_notes(session_id: str, job_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Write the note of a recording whose words are in, again if it was written before."""
        try:
            return service().write(await job_of(session_id, job_id)).view()
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc

    @api.post("/api/sessions/{session_id}/meeting/{job_id}/note")
    async def meeting_save(session_id: str, job_id: str, body: NoteBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """The note into the conversation's Notes."""
        try:
            return await service().save_note(await job_of(session_id, job_id), title=body.title, body=body.body)
        except NoteError as exc:
            raise HTTPException(exc.status, str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc

    @api.post("/api/sessions/{session_id}/meeting/{job_id}/calendar")
    async def meeting_calendar(session_id: str, job_id: str, body: CalendarBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """The action items as one calendar entry with a checklist on the chosen day."""
        job = await job_of(session_id, job_id)
        try:
            day = date.fromisoformat(body.day)
        except ValueError:
            raise HTTPException(400, "the day is YYYY-MM-DD") from None
        try:
            event = await service().add_to_calendar(job, day)
        except (RuntimeError, ValueError) as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"event_id": event.get("id"), "day": day.isoformat()}
