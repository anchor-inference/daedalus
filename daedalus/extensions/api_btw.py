"""The routes of a chat's side question (``/btw``): open it from the composer, and close its window.

The window embeds the side question's session like any other, so its answer streams and renders, and its
messages, with their files and pictures, go through the ordinary send the way a chat's do
(:mod:`daedalus.host.btw`).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from daedalus.host import btw

if TYPE_CHECKING:
    from daedalus.app import Application


class BtwBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(default="", max_length=btw.QUESTION_MAX_CHARS)
    """What ``/btw`` carried; empty opens the conversation for the operator to write in, files and all."""
    fresh: bool = False
    """"New question": replace the chat's side question even while it is open."""


def register(api: FastAPI, app: Application, auth: Callable[..., Any]) -> None:
    def manager() -> Any:
        found = getattr(app, "manager", None)
        if found is None:
            raise HTTPException(503, "sessions are not available in this installation")
        return found

    @api.post("/api/sessions/{session_id}/btw")
    async def btw_open(session_id: str, body: BtwBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """The chat's side question, open or new, asked what ``/btw`` carried; the chat's run goes on untouched."""
        try:
            opened = await btw.open_btw(manager(), session_id, body.question, fresh=body.fresh)
        except KeyError:
            raise HTTPException(404, "no such session") from None
        except btw.BtwRefused as exc:
            raise HTTPException(400, str(exc)) from None
        except (RuntimeError, ValueError) as exc:
            # The chat's folder is out of reach (a host folder with the daemon down, an unmounted one).
            raise HTTPException(409, str(exc)) from None
        return {"btw": opened}

    @api.delete("/api/sessions/{session_id}/btw")
    async def btw_close(session_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """The window closed: the chat's side question goes, an answer still being written included."""
        return {"deleted": await btw.close_btw(manager(), session_id)}
