"""The app's side of a conversation that runs in a terminal (:mod:`daedalus.remote.mirror`).

The app works with such a conversation through the routes it uses for every other: it posts a message,
answers a question, allows a call. :class:`MirrorRoutes` stands in front of them and hands the ones a
mirrored session has to their counterparts here, which ask the terminal. Every other request that would
change the session is refused with ``409`` and code ``mirror``: the list says what is open, so a feature
added to sessions later stays closed here until somebody opens it on purpose.

Also here: the two routes the terminal exchanges images by, its own models for the app's picker, and the
public word that a Daedalus answers at this address.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable
from pathlib import PureWindowsPath
from typing import TYPE_CHECKING, Any, cast

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from daedalus.extensions.api_remote import device_of
from daedalus.remote.link import CONTRACT
from daedalus.remote.mirror import ELSEWHERE, IMAGE_MAX_BYTES, IMAGES_MAX, TEXT_MAX, MirrorDesk, MirrorRefused

if TYPE_CHECKING:
    from daedalus.app import Application

EXTENSION_KEY = "mirrors"

_SESSION = re.compile(r"/api/sessions/(?P<sid>[A-Za-z0-9_-]{1,64})(?:/(?P<tail>.*))?")

ASKED: tuple[tuple[str, re.Pattern[str]], ...] = tuple((method, re.compile(tail)) for method, tail in (
    ("PATCH", ""),
    ("POST", "messages|upload|stop|answer|model|compact"),
    ("POST", "policy/(?:grant|grant-similar|refuse)"),
    ("GET", "steer|suggestion|policy/similar/[^/]+"),
    ("DELETE", "steer/[^/]+"),
    ("POST", "steer/[^/]+"),
))
"""What the terminal is asked, or what is answered from what it said: served by the routes below."""
KEPT: tuple[tuple[str, re.Pattern[str]], ...] = tuple((method, re.compile(tail)) for method, tail in (
    ("DELETE", ""),
    ("(?:POST|PATCH|PUT|DELETE)", "notes(?:/.*)?"),
    ("(?:POST|DELETE)", "transcribe(?:/.*)?"),
))
"""Writes about the app's copy of the conversation, or about the field the operator types in."""


class MirrorRoutes:
    """ASGI middleware, inside the doors that check who is asking and in front of the sessions' routes."""

    def __init__(self, asgi: Any, *, desk: Callable[[], MirrorDesk | None]) -> None:
        self.asgi = asgi
        self.desk = desk

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") == "http" and (found := _SESSION.fullmatch(str(scope.get("path") or ""))) is not None:
            desk, method, tail = self.desk(), str(scope.get("method") or ""), found["tail"] or ""
            if desk is not None and desk.holds(found["sid"]):
                if any(method == wanted and pattern.fullmatch(tail) for wanted, pattern in ASKED):
                    path = f"/api/mirrors/{found['sid']}" + (f"/{tail}" if tail else "")
                    scope = {**scope, "path": path, "raw_path": path.encode()}
                elif method not in ("GET", "HEAD", "OPTIONS") and not any(re.fullmatch(wanted, method) and pattern.fullmatch(tail) for wanted, pattern in KEPT):
                    await JSONResponse({"detail": ELSEWHERE, "code": "mirror"}, status_code=409)(scope, receive, send)
                    return
        await self.asgi(scope, receive, send)


class MessageBody(BaseModel):
    text: str = Field(max_length=TEXT_MAX)
    steer: bool = False
    follow_up: bool = False
    client_message_id: str = Field(default="", max_length=64)


class DecisionBody(BaseModel):
    key: str = Field(max_length=64)
    feedback: str = Field(default="", max_length=8000)
    """Why the call was denied. With it the agent goes on and is told; without it its turn ends, as the
    same two answers do at the keyboard."""


class AnswersBody(BaseModel):
    answers: list[dict[str, Any]] = Field(max_length=20)


class ModelBody(BaseModel):
    model: str = Field(default="", max_length=200)
    effort: str = Field(default="", max_length=40)


class CompactBody(BaseModel):
    instructions: str = Field(default="", max_length=8000)


class PatchBody(BaseModel):
    title: str | None = Field(default=None, max_length=400)
    archived: bool | None = None


def register(api: FastAPI, app: Application, auth: Callable[..., Any]) -> None:
    manager = app.manager
    assert manager is not None

    def held() -> MirrorDesk | None:
        return cast("MirrorDesk | None", app.extensions.get(EXTENSION_KEY))

    api.add_middleware(MirrorRoutes, desk=held)

    def desk(session_id: str) -> MirrorDesk:
        found = held()
        if found is None or not found.holds(session_id):
            raise HTTPException(404, "no such session")
        return found

    def operator(who: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """The signed-in app. A terminal's, a live link's or a side panel's credential is stopped at its own
        door already; what reaches a person's machine is not left to one check."""
        if who.get("via") in ("device", "share", "panel"):
            raise HTTPException(403, "only the signed-in app answers for a conversation that runs in a terminal")
        return who

    async def ask(session_id: str, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        return await desk(session_id).ask(session_id, method, params)

    @api.exception_handler(MirrorRefused)
    async def refused(_: Request, exc: MirrorRefused) -> JSONResponse:
        return JSONResponse({"detail": str(exc), "code": exc.code}, status_code=409)

    async def deliver(session_id: str, text: str, ident: str, *, queue: bool, files: list[dict[str, Any]]) -> dict[str, Any]:
        found = desk(session_id)
        state = await manager.get_state(session_id)
        assert state is not None
        told = await found.ask(session_id, "mirror.send", {"text": text, "id": ident, "queue": queue, "files": files})
        if told.get("command"):
            # The terminal ran it as a command of the session. No message need ever come of it, so the app
            # is told not to wait for one.
            return {"run_id": state.run_id or "", "receipt": {"status": "consumed"}, "command": True}
        mirror = found.of(session_id)
        status = "queued" if ident in mirror.queued or (state.running and ident not in mirror.sent) else "consumed"
        return {"run_id": state.run_id or "", "receipt": {"status": status}}

    @api.post("/api/mirrors/{session_id}/messages")
    async def send(session_id: str, body: MessageBody, _: dict[str, Any] = Depends(operator)) -> dict[str, Any]:
        if not body.text.strip():
            raise HTTPException(400, "nothing to send")
        return await deliver(session_id, body.text, body.client_message_id or uuid.uuid4().hex, queue=body.follow_up and not body.steer, files=[])

    @api.post("/api/mirrors/{session_id}/upload")
    async def upload(
        session_id: str,
        text: str = Form("", max_length=TEXT_MAX),
        client_message_id: str = Form("", max_length=64),
        steer: bool = Form(False),
        follow_up: bool = Form(False),
        files: list[UploadFile] = File(default=[]),
        _: dict[str, Any] = Depends(operator),
    ) -> dict[str, Any]:
        """A message with images. They are kept here and fetched by the terminal, which hands them to its model."""
        found = desk(session_id)
        state = await manager.get_state(session_id)
        assert state is not None
        if not found.of(session_id).online:
            await found.ask(session_id, "mirror.send")  # says that it is offline, before anything is stored
        if len(files) > IMAGES_MAX:
            raise HTTPException(400, f"at most {IMAGES_MAX} images go with one message")
        named: list[dict[str, Any]] = []
        for one in files:
            data = await one.read(IMAGE_MAX_BYTES + 1)
            file_id = uuid.uuid4().hex
            try:
                entry = found.keep_file(state, file_id, PureWindowsPath(one.filename or "image.png").name, data)
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
            named.append({"id": file_id, "name": entry["name"], "mime": entry["mime"], "size": entry["size"]})
        if not text.strip() and not named:
            raise HTTPException(400, "nothing to send")
        return await deliver(session_id, text, client_message_id or uuid.uuid4().hex, queue=follow_up and not steer, files=named)

    @api.get("/api/mirrors/{session_id}/steer")
    async def waiting(session_id: str, _: dict[str, Any] = Depends(operator)) -> list[dict[str, Any]]:
        return desk(session_id).cards(session_id)

    @api.post("/api/mirrors/{session_id}/steer/{msg_id}")
    async def steer_now(session_id: str, msg_id: str, _: dict[str, Any] = Depends(operator)) -> dict[str, Any]:
        """Hand a waiting message to the turn now: taken back there, and sent again past the queue."""
        taken = await ask(session_id, "mirror.withdraw", {"id": msg_id})
        await ask(session_id, "mirror.send", {"text": str(taken.get("text") or ""), "id": msg_id, "queue": False, "files": taken.get("files") or []})
        return {"steered": True}

    @api.delete("/api/mirrors/{session_id}/steer/{msg_id}")
    async def withdraw(session_id: str, msg_id: str, _: dict[str, Any] = Depends(operator)) -> dict[str, Any]:
        taken = await ask(session_id, "mirror.withdraw", {"id": msg_id})
        desk(session_id).of(session_id).left_queue.discard(msg_id)
        return {"deleted": True, "message": {"id": msg_id, "text": str(taken.get("text") or "")}}

    @api.post("/api/mirrors/{session_id}/stop")
    async def stop(session_id: str, _: dict[str, Any] = Depends(operator)) -> dict[str, Any]:
        await ask(session_id, "mirror.interrupt")
        return {"stopped": True}

    @api.post("/api/mirrors/{session_id}/answer")
    async def answer(session_id: str, body: AnswersBody, _: dict[str, Any] = Depends(operator)) -> dict[str, Any]:
        state = await manager.get_state(session_id)
        if state is None or state.pending is None:
            raise MirrorRefused("mirror_gone", "this question was already answered in the terminal")
        await ask(session_id, "mirror.answer", {
            "id": desk(session_id).request_of(session_id, state.pending.tool_call_id),
            "answers": [{"selected": [str(label) for label in one.get("selected") or []], "custom": str(one.get("custom") or "")} for one in body.answers],
        })
        return {"run_id": state.run_id or ""}

    async def decide(session_id: str, body: DecisionBody, decision: str) -> dict[str, Any]:
        await ask(session_id, "mirror.decide", {"id": desk(session_id).request_of(session_id, body.key), "decision": decision, "feedback": body.feedback.strip()})
        return {"resolved": [body.key]}

    @api.post("/api/mirrors/{session_id}/policy/grant")
    async def grant(session_id: str, body: DecisionBody, _: dict[str, Any] = Depends(operator)) -> dict[str, Any]:
        return await decide(session_id, body, "allow")

    @api.post("/api/mirrors/{session_id}/policy/grant-similar")
    async def grant_similar(session_id: str, body: DecisionBody, _: dict[str, Any] = Depends(operator)) -> dict[str, Any]:
        return await decide(session_id, body, "similar")

    @api.post("/api/mirrors/{session_id}/policy/refuse")
    async def refuse(session_id: str, body: DecisionBody, _: dict[str, Any] = Depends(operator)) -> dict[str, Any]:
        return await decide(session_id, body, "deny")

    @api.get("/api/mirrors/{session_id}/policy/similar/{key}")
    async def similar(session_id: str, key: str, _: dict[str, Any] = Depends(operator)) -> dict[str, Any]:
        desk(session_id)
        state = await manager.get_state(session_id)
        entry = ((state.metadata.get("policy_pending") or {}) if state is not None else {}).get(key) or {}
        return {"similar": entry.get("similar"), "server": None, "project": None}

    @api.get("/api/mirrors/{session_id}/suggestion")
    async def suggestion(session_id: str, _: dict[str, Any] = Depends(operator)) -> dict[str, Any]:
        """Nothing: the guess is a call to a model of this server's, which spends nothing on this session."""
        return {"text": ""}

    @api.post("/api/mirrors/{session_id}/model")
    async def model(session_id: str, body: ModelBody, _: dict[str, Any] = Depends(operator)) -> dict[str, Any]:
        await ask(session_id, "mirror.model", {"model": body.model, "effort": body.effort})
        return {"ok": True}

    @api.post("/api/mirrors/{session_id}/compact")
    async def compact(session_id: str, body: CompactBody | None = None, _: dict[str, Any] = Depends(operator)) -> dict[str, Any]:
        await ask(session_id, "mirror.compact", {"focus": body.instructions if body is not None else ""})
        return {"ok": True}

    @api.patch("/api/mirrors/{session_id}")
    async def change(session_id: str, body: PatchBody, _: dict[str, Any] = Depends(operator)) -> dict[str, Any]:
        desk(session_id)
        state = await manager.get_state(session_id)
        assert state is not None
        title = " ".join((body.title or "").split())[:128]
        if body.title is not None:
            if not title:
                raise HTTPException(400, "empty title")
            await ask(session_id, "mirror.rename", {"title": title})
            state = await manager.rename_session(session_id, title)
        if body.archived is not None:
            state.session.metadata["archived"] = body.archived
            await manager.sessions.update_metadata(session_id, state.session.metadata)
        return {"id": session_id, "title": state.session.title, "archived": bool(state.session.metadata.get("archived"))}

    @api.get("/api/sessions/{session_id}/mirror/models")
    async def models(session_id: str, _: dict[str, Any] = Depends(operator)) -> dict[str, Any]:
        """What the terminal can answer with: its own list, under its own keys."""
        told = await ask(session_id, "mirror.models")
        return {"models": [item for item in told.get("models") or [] if isinstance(item, dict)], "model": told.get("model") or "", "effort": told.get("effort") or ""}

    # -- the terminal's own ------------------------------------------------------------------------

    @api.get("/api/cli/hello")
    async def hello() -> dict[str, Any]:
        """Public, and says only what it is: how a terminal finds the Daedalus on its own machine."""
        return {"service": "daedalus", "contract": CONTRACT}

    def owned(request: Request, session_id: str) -> MirrorDesk:
        found = held()
        if found is None or not found.owned_by(device_of(request), session_id):
            raise HTTPException(404, "no such session")
        return found

    @api.put("/api/cli/mirrors/{session_id}/files/{file_id}")
    async def put_file(session_id: str, file_id: str, request: Request, name: str = Query("image.png", max_length=200), _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        found = owned(request, session_id)
        state = await manager.get_state(session_id)
        assert state is not None
        data = bytearray()
        async for chunk in request.stream():
            data += chunk
            if len(data) > IMAGE_MAX_BYTES:
                raise HTTPException(413, f"an image is at most {IMAGE_MAX_BYTES >> 20} MB")
        try:
            entry = found.keep_file(state, file_id, name, bytes(data))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"id": file_id, "name": entry["name"], "mime": entry["mime"], "size": entry["size"]}

    @api.get("/api/cli/mirrors/{session_id}/files/{file_id}")
    async def get_file(session_id: str, file_id: str, request: Request, _: dict[str, Any] = Depends(auth)) -> FileResponse:
        found = owned(request, session_id)
        state = await manager.get_state(session_id)
        path = found.file(state, file_id) if state is not None else None
        if path is None:
            raise HTTPException(404, "no such file")
        return FileResponse(path)


__all__ = ["ASKED", "EXTENSION_KEY", "KEPT", "MirrorRoutes", "register"]
