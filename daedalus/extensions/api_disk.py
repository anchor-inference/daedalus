"""How much disk each workspace takes, and the operator's clean-up of it.

The overview answers from the guard's last measurements; the per-session and per-project views
measure on the spot (bounded, in a thread), because the operator opening them is asking about now.
A clean-up removes only what the operator chose, inside one top-level directory of the managed
workspaces root, and refuses a link anywhere on the path, the workspace itself, the directories the
installation keeps there, and anything a checkout tracks unless they said to include it.

Every workspace is shown against its own limit: the one the operator set for it, or the default from
the settings when they set none. Only the operator changes a limit, through the route here; the agent
whose workspace it is has no way to, because a limit it could raise would not limit it.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from daedalus.extensions.disk_guard import DiskGuard, level_for
from daedalus.host import disk_usage
from daedalus.host.disk_usage import Measurement

if TYPE_CHECKING:
    from daedalus.app import Application

logger = logging.getLogger(__name__)

LISTED_ENTRIES = 12
LISTED_CHILDREN = 5
MOST_LIMIT_GB = 1_000_000


class LimitBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    limit_gb: float | None = Field(ge=0, le=MOST_LIMIT_GB)
    """Decimal gigabytes, as the setting is written. 0 is "no limit", null is "follow the default"."""


class CachesBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workspace: str = Field(min_length=1, max_length=200)
    confirm: str = Field(default="", max_length=200)
    """The folder's name, typed by the operator: needed only for a folder that is a project's checkout."""


class CleanupBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workspace: str = Field(min_length=1, max_length=200)
    paths: list[str] = Field(min_length=1, max_length=200)
    include_tracked: bool = False


def _iso(timestamp: float) -> str | None:
    return datetime.fromtimestamp(timestamp, UTC).isoformat() if timestamp > 0 else None


def _entries(workspace: Path, measurement: Measurement, patterns: list[str]) -> list[dict[str, Any]]:
    """The largest folders and, inside each, its largest; synchronous, for a thread (git is asked)."""

    def entry(path: str, slot: disk_usage.DirStat, children: list[dict[str, Any]]) -> dict[str, Any]:
        name = path.rsplit("/", 1)[-1]
        protected = path.split("/", 1)[0] in disk_usage.PROTECTED_NAMES or name == ".git"
        return {
            "path": path,
            "bytes": slot.bytes,
            "files": slot.files,
            "newest": _iso(slot.newest),
            "throwaway": disk_usage.matches(name, patterns),
            "tracked": False if protected else disk_usage.git_tracked(workspace / path, workspace),
            "protected": protected,
            "children": children,
        }

    out = []
    for path, slot in measurement.children("")[:LISTED_ENTRIES]:
        kids = [entry(inner, child, []) for inner, child in measurement.children(path)[:LISTED_CHILDREN]]
        out.append(entry(path, slot, kids))
    return out


def _caches(workspace: Path, max_entries: int) -> list[dict[str, Any]]:
    """The workspace's regenerable caches with their sizes; synchronous, for a thread."""
    out = []
    for path, kind in disk_usage.find_caches(workspace):
        size = disk_usage.measure(path, max_entries=max_entries, depth=0).bytes
        if size:
            out.append({"path": path.relative_to(workspace).as_posix(), "kind": kind, "bytes": size})
    return out


def register(api: FastAPI, app: Application, auth: Callable[..., Any]) -> None:
    def guard() -> DiskGuard:
        found = app.extensions.get("disk_guard")
        if isinstance(found, DiskGuard):
            return found
        # The extension did not install (or this is a test's bare app): the routes still answer.
        made = DiskGuard(app)
        app.extensions["disk_guard"] = made
        return made

    async def checkout(name: str, workspace: Path) -> bool:
        """Whether a folder is a project's real checkout: a project's folder, or a repository of its own.
        Its caches are cleared only once the operator has typed its name."""
        owner = (await guard().owners()).get(name)
        return (owner is not None and owner.kind == "project") or (workspace / ".git").exists()

    async def details(names: list[tuple[str, str]], outside: list[dict[str, str]]) -> dict[str, Any]:
        g = guard()
        await g.load()  # The limits are read once; the guard's own first pass waits two minutes after start.
        free, total = await asyncio.to_thread(disk_usage.free_space, g.root)
        patterns = list(g.config.throwaway_patterns)
        workspaces = []
        for name, label in names:
            workspace = g.target_workspace(name)
            if workspace is None:
                continue
            measurement = await g.measure(name)
            entries = await asyncio.to_thread(_entries, workspace, measurement, patterns)
            caches = await asyncio.to_thread(_caches, workspace, g.config.walk_max_entries)
            workspaces.append({
                "caches": caches, "checkout": await checkout(name, workspace),
                "name": name, "label": label, "bytes": measurement.bytes, "truncated": measurement.truncated,
                "limit_bytes": g.limit_for(name), "own_limit": g.has_own_limit(name),
                "over": level_for(measurement.bytes, g.limit_for(name)), "entries": entries,
            })
        return {
            "default_limit_bytes": g.default_limit, "free_bytes": free, "total_bytes": total,
            "low_disk": bool(total) and free < g.floor(total),
            "workspaces": workspaces, "outside": outside,
        }

    @api.get("/api/disk")
    async def disk_overview(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        g = guard()
        await g.load()
        free, total = await asyncio.to_thread(disk_usage.free_space, g.root)
        owners = await g.owners()
        rows = [
            {
                "name": name, "bytes": m.bytes, "truncated": m.truncated, "measured_at": _iso(m.measured_at),
                "limit_bytes": g.limit_for(name), "own_limit": g.has_own_limit(name),
                "over": level_for(m.bytes, g.limit_for(name)), "owner": owners[name].view() if name in owners else {"kind": "none", "id": "", "title": ""},
            }
            for name, m in sorted(g.sizes.items(), key=lambda item: item[1].bytes, reverse=True)
        ]
        return {
            "free_bytes": free, "total_bytes": total, "low_disk": bool(total) and free < g.floor(total),
            "default_limit_bytes": g.default_limit, "checked_at": _iso(g.checked_at or 0.0), "workspaces": rows,
        }

    @api.get("/api/disk/session/{session_id}")
    async def disk_of_session(session_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        row = await app.db.fetchone("SELECT id, project_id FROM sessions WHERE id = ?", (session_id,))
        if row is None:
            raise HTTPException(404, "no such session")
        owners = await guard().owners()
        names = [(name, name) for name, owner in owners.items() if owner.kind == "session" and owner.id == session_id]
        outside: list[dict[str, str]] = []
        if not names and row["project_id"]:
            # A session working in its project's folder: that folder is where its files are.
            names, outside = await _project_folders(str(row["project_id"]))
        return await details(names, outside)

    @api.get("/api/disk/project/{project_id}")
    async def disk_of_project(project_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        if await app.db.fetchone("SELECT id FROM projects WHERE id = ?", (project_id,)) is None:
            raise HTTPException(404, "no such project")
        names, outside = await _project_folders(project_id)
        return await details(names, outside)

    async def _project_folders(project_id: str) -> tuple[list[tuple[str, str]], list[dict[str, str]]]:
        root = guard().root
        names: list[tuple[str, str]] = []
        outside: list[dict[str, str]] = []
        rows = await app.db.fetchall("SELECT path, label, env FROM project_folders WHERE project_id = ? ORDER BY position", (project_id,))
        for folder in rows:
            path = Path(os.path.normpath(str(folder["path"])))
            label = str(folder["label"] or path.name)
            # Only a folder directly under the managed root is measured and cleaned here; one the
            # operator pointed at is their own directory, and this screen does not reach into it.
            if path.parent == root:
                names.append((path.name, label))
            else:
                outside.append({"label": label, "env": str(folder["env"] or "")})
        return names, outside

    @api.put("/api/disk/limit/{workspace}")
    async def disk_limit(workspace: str, body: LimitBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Set one workspace's limit, or hand it back to the default; answers what the view needs to redraw."""
        g = guard()
        try:
            await g.set_limit(workspace, None if body.limit_gb is None else round(body.limit_gb * 1e9))
        except KeyError:
            raise HTTPException(404, "no such workspace") from None
        measurement = g.sizes.get(workspace) or await g.measure(workspace)
        limit = g.limit_for(workspace)
        logger.info("operator set the limit of workspace %s to %s", workspace, "the default" if body.limit_gb is None else disk_usage.human(limit) if limit else "none")
        return {
            "name": workspace, "limit_bytes": limit, "own_limit": g.has_own_limit(workspace),
            "default_limit_bytes": g.default_limit, "over": level_for(measurement.bytes, limit),
        }

    @api.post("/api/disk/caches")
    async def disk_caches(body: CachesBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Clear one folder's regenerable caches, found again here rather than taken from the request, so
        nothing but a cache can go by this route. Never automatic; a project's checkout needs its name."""
        g = guard()
        workspace = g.target_workspace(body.workspace)
        if workspace is None:
            raise HTTPException(404, "no such workspace")
        if await checkout(body.workspace, workspace) and body.confirm != body.workspace:
            raise HTTPException(409, f"{body.workspace} is a project's checkout; type its name to clear its caches")
        found = await asyncio.to_thread(_caches, workspace, g.config.walk_max_entries)
        if not found:
            return {"freed_bytes": 0, "removed": [], "refused": [], "bytes": (await g.measure(body.workspace)).bytes}
        return await g.clean(body.workspace, [cache["path"] for cache in found], include_tracked=False)

    @api.post("/api/disk/cleanup")
    async def disk_cleanup(body: CleanupBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        try:
            return await guard().clean(body.workspace, body.paths, include_tracked=body.include_tracked)
        except KeyError:
            raise HTTPException(404, "no such workspace") from None
