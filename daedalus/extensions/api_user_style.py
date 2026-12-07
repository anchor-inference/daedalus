"""The routes of the operator's style profile: shown as it is and forgotten, never edited by hand,
since the next update would write over the edit."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI

from daedalus.host import user_style

if TYPE_CHECKING:
    from daedalus.app import Application


def register(api: FastAPI, app: Application, auth: Callable[..., Any]) -> None:
    @api.get("/api/user-style")
    async def style_view(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        return (await user_style.load(app.db)).view()

    @api.delete("/api/user-style")
    async def style_reset(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        return (await user_style.reset(app.db)).view()
