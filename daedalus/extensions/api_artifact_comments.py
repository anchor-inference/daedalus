"""The comment threads of an artifact, as the app reads and writes them.

Every message written here is the operator's. A thread is created with its first message and its
anchor; a message goes on to the agent when ``send_to_agent`` is true or its text names ``@agent``
(``daedalus.artifacts.comment_delivery`` has the rule and the chat it goes to). The comment is kept
whether or not a chat takes it: the answer's ``delivery`` says what happened, and ``…/send`` tries again
once the operator names a chat.

Refusals carry their reason as fields beside ``detail``, as the other artifact routes do.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from daedalus.artifacts import comment_delivery
from daedalus.stores.artifact_comments import TEXT_MAX, comments_for
from daedalus.stores.artifacts import ArtifactError, NotFound

if TYPE_CHECKING:
    from daedalus.app import Application


class Anchor(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file: str | None = Field(default=None, max_length=200)
    address: str | None = Field(default=None, max_length=260)
    words: str | None = Field(default=None, max_length=1000)
    x: float | None = None
    y: float | None = None
    version: int | None = Field(default=None, ge=0)


class ThreadBody(BaseModel):
    anchor: Anchor = Field(default_factory=Anchor)
    text: str = Field(max_length=TEXT_MAX)
    send_to_agent: bool = False
    session_id: str | None = Field(default=None, max_length=80)
    """The chat to send to, instead of the one the artifact's work happens in."""


class ReplyBody(BaseModel):
    text: str = Field(max_length=TEXT_MAX)
    send_to_agent: bool = False
    session_id: str | None = Field(default=None, max_length=80)


class StatusBody(BaseModel):
    status: Literal["open", "resolved"]


class SendBody(BaseModel):
    message_id: str | None = Field(default=None, max_length=40)
    """The message to send; the thread's latest message of the operator's when absent."""
    session_id: str | None = Field(default=None, max_length=80)


def _refused(exc: Exception) -> HTTPException:
    if isinstance(exc, NotFound):
        return HTTPException(404, "no such artifact or thread")
    return HTTPException(400, str(exc))


def register(api: FastAPI, app: Application, auth: Callable[..., Any]) -> None:
    def comments() -> Any:
        return comments_for(app.manager)

    async def sent(artifact_id: str, thread: dict[str, Any], message_id: str, wanted: bool, session_id: str | None) -> dict[str, Any]:
        if not wanted:
            return {"thread": thread, "delivery": None}
        delivery = await comment_delivery.deliver(app.manager, artifact_id, thread["id"], message_id, session_id)
        if delivery["sent"]:
            thread = await comments().thread(artifact_id, thread["id"])
        return {"thread": thread, "delivery": delivery}

    @api.get("/api/artifacts/{artifact_id}/comments")
    async def comment_list(
        artifact_id: str, status: Literal["open", "resolved", "all"] = Query(default="all"), _: dict[str, Any] = Depends(auth),
    ) -> dict[str, Any]:
        try:
            return {"threads": await comments().threads(artifact_id, None if status == "all" else status)}
        except (ArtifactError, NotFound) as exc:
            raise _refused(exc) from exc

    @api.post("/api/artifacts/{artifact_id}/comments")
    async def comment_thread(artifact_id: str, body: ThreadBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        try:
            thread = await comments().open_thread(artifact_id, body.anchor.model_dump(exclude_none=True), body.text, author="operator")
        except (ArtifactError, NotFound) as exc:
            raise _refused(exc) from exc
        wanted = comment_delivery.wants_agent(body.text, body.send_to_agent)
        return await sent(artifact_id, thread, thread["messages"][-1]["id"], wanted, body.session_id)

    @api.post("/api/artifacts/{artifact_id}/comments/{thread_id}/messages")
    async def comment_reply(artifact_id: str, thread_id: str, body: ReplyBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        try:
            thread = await comments().reply(artifact_id, thread_id, body.text, author="operator")
        except (ArtifactError, NotFound) as exc:
            raise _refused(exc) from exc
        wanted = comment_delivery.wants_agent(body.text, body.send_to_agent)
        return await sent(artifact_id, thread, thread["messages"][-1]["id"], wanted, body.session_id)

    @api.post("/api/artifacts/{artifact_id}/comments/{thread_id}/send")
    async def comment_send(artifact_id: str, thread_id: str, body: SendBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Send a kept message to the agent after all: the first try found no chat, or it was not asked."""
        try:
            thread = await comments().thread(artifact_id, thread_id)
        except NotFound as exc:
            raise _refused(exc) from exc
        mine = [each for each in thread["messages"] if each["author"] == "operator"]
        message = next((each for each in mine if each["id"] == body.message_id), None) if body.message_id else (mine[-1] if mine else None)
        if message is None:
            raise HTTPException(404, "no such message of the operator's in this thread")
        if message["sent_to_agent"]:
            raise HTTPException(409, "that message has gone to the agent already")
        return await sent(artifact_id, thread, message["id"], True, body.session_id)

    @api.patch("/api/artifacts/{artifact_id}/comments/{thread_id}")
    async def comment_status(artifact_id: str, thread_id: str, body: StatusBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        try:
            return {"thread": await comments().set_status(artifact_id, thread_id, body.status, author="operator")}
        except (ArtifactError, NotFound) as exc:
            raise _refused(exc) from exc

    @api.delete("/api/artifacts/{artifact_id}/comments/{thread_id}")
    async def comment_delete(artifact_id: str, thread_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, bool]:
        try:
            await comments().delete(artifact_id, thread_id, author="operator")
        except NotFound as exc:
            raise _refused(exc) from exc
        return {"ok": True}


__all__ = ["register"]
