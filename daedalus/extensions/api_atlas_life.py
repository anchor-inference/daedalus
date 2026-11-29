"""The routes of the assistant's background life: what it did (the journal, each entry with its undo), how
its runs went and what they cost, "think now", and the dry run of one imported day filed as a batch.

Every route is the mode's own and under ``/api/atlas/``, so the guard that keeps live links and the side
panel away from the mode keeps them away from these too.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from daedalus.atlas.budget import life_spend
from daedalus.atlas.ingest import CompilerUnavailable
from daedalus.atlas.life import MANUAL_WAKES
from daedalus.atlas.settle import UndoRefused
from daedalus.extensions.atlas import AtlasService, atlas_service, journal_row
from daedalus.stores.atlas import AtlasConflict, AtlasError, AtlasNotFound

if TYPE_CHECKING:
    from daedalus.app import Application

UNDOABLE = ("unmerge", "unlink")


class LifeRun(BaseModel):
    model_config = ConfigDict(extra="forbid")
    wake: Literal["night", "material", "weekly"]


class DryRun(BaseModel):
    model_config = ConfigDict(extra="forbid")
    day: str = ""


def entry_view(entry: dict[str, Any]) -> dict[str, Any]:
    undo = entry.get("undo") or {}
    return {"id": entry["id"], "run_id": entry["run_id"], "at": entry["at"], "actor": entry["actor"], "action": entry["action"],
            "summary": entry["summary"], "slugs": entry["slugs"], "undone_at": entry["undone_at"],
            "can_undo": not entry["undone_at"] and undo.get("op") in UNDOABLE}


def run_view(row: Any) -> dict[str, Any]:
    return {"id": row["id"], "wake": row["wake"], "job": row["job"], "started_at": row["started_at"], "finished_at": row["finished_at"],
            "status": row["status"], "calls": int(row["calls"] or 0), "cost_usd": row["cost_usd"], "summary": row["summary"]}


def register(api: FastAPI, app: Application, auth: Callable[..., Any]) -> None:
    def service() -> AtlasService:
        found = atlas_service(app)
        if found is None:
            raise HTTPException(404, "the Atlas mode is off")
        return found

    @api.get("/api/atlas/journal")
    async def atlas_journal(cursor: str = "", run: str = "", limit: int = Query(50, ge=1, le=500),
                            _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """What the assistant did by itself, newest first, each entry with whether it can be undone."""
        s = service()
        clauses, args = [], []
        if run:
            clauses.append("run_id = ?")
            args.append(run)
        if cursor:
            at, _sep, entry_id = cursor.partition("|")
            clauses.append("(at < ? OR (at = ? AND id < ?))")
            args += [at, at, entry_id]
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = await s.store.db.fetchall(f"SELECT * FROM atlas_journal {where} ORDER BY at DESC, id DESC LIMIT ?", (*args, limit + 1))
        entries = [entry_view(journal_row(r)) for r in rows[:limit]]
        last = rows[limit - 1] if len(rows) > limit else None
        return {"entries": entries, "next": f"{last['at']}|{last['id']}" if last is not None else None}

    @api.post("/api/atlas/journal/{entry_id}/undo")
    async def atlas_journal_undo(entry_id: str, _: dict[str, Any] = Depends(auth)) -> Any:
        """Undo one entry; 409 with the later revisions when someone changed its pages since."""
        try:
            done = await service().undo_journal(entry_id)
        except UndoRefused as exc:
            return JSONResponse({"detail": str(exc), "later": exc.later}, status_code=409)
        except AtlasNotFound as exc:
            raise HTTPException(404, str(exc)) from None
        except AtlasConflict as exc:
            raise HTTPException(409, str(exc)) from None
        except AtlasError as exc:
            raise HTTPException(400, str(exc)) from None
        return {"entry": entry_view(done["entry"]), "reverted": done["reverted"]}

    @api.get("/api/atlas/runs")
    async def atlas_runs(limit: int = Query(30, ge=1, le=500), _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """The background runs, newest first, with the next one by the clock and what the last 24 hours cost."""
        s = service()
        rows = await s.store.db.fetchall("SELECT * FROM atlas_runs ORDER BY started_at DESC, rowid DESC LIMIT ?", (limit,))
        spent = await life_spend(s.store.db)
        config = s.config
        return {"runs": [run_view(r) for r in rows], "next_run_at": await s.life.next_run_at(), "running": s.life.current,
                "spend_24h": spent, "cap": {"usd": config.life_usd_per_day, "tokens": config.life_tokens_per_day, "on": config.life}}

    @api.post("/api/atlas/life/run", status_code=202)
    async def atlas_life_run(body: LifeRun, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Run a wake's jobs now ("think now"); its runs follow as ``atlas.run`` events."""
        if body.wake not in MANUAL_WAKES:
            raise HTTPException(400, f"wake one of {', '.join(MANUAL_WAKES)}")
        try:
            return {"run_id": await service().life.run_now(body.wake)}
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    @api.get("/api/atlas/import/{job}/days")
    async def atlas_import_days(job: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """An import's local days and their message counts, for choosing the day of a dry run."""
        return {"job": job, "days": await service().import_days(job)}

    @api.post("/api/atlas/import/{job}/dry-run")
    async def atlas_import_dry_run(job: str, body: DryRun, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """One day of an import filed as a batch would be, writing nothing: the messages, the episode with its
        quotes, the pages it would create or patch, what stays in the episode alone, and the call's cost."""
        try:
            return await service().dry_run_day(job, body.day)
        except AtlasNotFound as exc:
            raise HTTPException(404, str(exc)) from None
        except AtlasConflict as exc:
            raise HTTPException(409, str(exc)) from None
        except AtlasError as exc:
            raise HTTPException(400, str(exc)) from None
        except CompilerUnavailable as exc:
            raise HTTPException(503, str(exc)) from None


__all__ = ["register"]
