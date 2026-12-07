"""The routes of a chat's goal.

A session's goal is read, set, paused, resumed and cleared here; the session's own view carries the
same goal so its strip needs no request of its own. ``/goal`` in the composer goes through the slash
command route instead and lands on the same service. The overview is what Settings shows beside the
configuration: the judge's spend today against its allowance, the day's verdicts, and how many goals
are active.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict

from daedalus.extensions.session_goal import SERVICE, Refused
from daedalus.host import goal_judge, predict

if TYPE_CHECKING:
    from daedalus.app import Application


class GoalBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    objective: str


def register(api: FastAPI, app: Application, auth: Callable[..., Any]) -> None:
    def service() -> Any:
        found = getattr(app, "extensions", {}).get(SERVICE)
        if found is None:
            raise HTTPException(503, "goals are not available in this installation")
        return found

    async def view(session_id: str) -> dict[str, Any]:
        return {"goal": await service().view(session_id)}

    @api.get("/api/sessions/{session_id}/goal")
    async def goal_view(session_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        if await app.manager.get_state(session_id) is None:  # type: ignore[union-attr]
            raise HTTPException(404, "no such session")
        return await view(session_id)

    @api.post("/api/sessions/{session_id}/goal")
    async def goal_set(session_id: str, body: GoalBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        try:
            await service().set(session_id, body.objective, via="app")
        except KeyError:
            raise HTTPException(404, "no such session") from None
        except Refused as exc:
            raise HTTPException(400, str(exc)) from None
        return await view(session_id)

    @api.post("/api/sessions/{session_id}/goal/pause")
    async def goal_pause(session_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        await service().pause(session_id, via="app")
        return await view(session_id)

    @api.post("/api/sessions/{session_id}/goal/resume")
    async def goal_resume(session_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        await service().resume(session_id, via="app")
        return await view(session_id)

    @api.delete("/api/sessions/{session_id}/goal")
    async def goal_clear(session_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        await service().clear(session_id, via="app")
        return await view(session_id)

    @api.get("/api/goals")
    async def goals_overview(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """What Settings shows beside the goal's configuration: the judge's spend today, its verdicts, the goals at work."""
        start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
        rows = await app.db.fetchall(
            "SELECT verdict, state, count(*) AS n FROM goal_decisions WHERE created_at >= ? GROUP BY verdict, state", (start,),
        )
        verdicts: dict[str, int] = {}
        for row in rows:
            if row["verdict"] and row["state"] != "skipped":
                verdicts[str(row["verdict"])] = verdicts.get(str(row["verdict"]), 0) + int(row["n"])
        active = await app.db.fetchone("SELECT count(*) AS n FROM session_goals WHERE status = 'active'")
        settings = app.config.goal
        return {
            "preset": predict.helper_preset(app.manager, settings.preset),
            "usd_per_day": settings.usd_per_day,
            "spent_today": round(await predict.spent_today(app.db, goal_judge.PURPOSE), 4),
            "verdicts_today": verdicts,
            "active": int(active["n"]) if active is not None else 0,
        }
