"""The sidebar's groups over HTTP: list, make, rename, recolour, pin, reorder, ungroup, and move a project
or a chat into or out of one. The store (``stores/sidebar_groups.py``) says what a group is; this module
checks that what is named exists and tells the other open screens. Like ``api.py`` this module may
import the HTTP framework.

Every change is announced as ``groups.changed``, live only: each open sidebar reads the listing again,
which carries the groups, so a group made on the phone appears on the desktop without a reload.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from daedalus.stores.sidebar_groups import COLORS, NAME_MAX, GroupError, SidebarGroups

if TYPE_CHECKING:
    from daedalus.app import Application


class NewGroupBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=NAME_MAX * 2)
    color: str = COLORS[0]
    project_ids: list[str] = Field(default_factory=list, max_length=200)
    """Projects, or chats by their scratch projects, the new group holds at once: "New group…" in a
    row's menu makes the group around the row it was opened on."""


class GroupPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=NAME_MAX * 2)
    color: str | None = None
    pinned: bool | None = None


class OrderBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ids: list[str] = Field(max_length=500)


class PinOrderBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    keys: list[str] = Field(max_length=1000)
    """The pinned block top to bottom: a project's or a chat's project id, or ``group:<id>``."""


class PlaceBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    group_id: str = ""
    """The group to move into; empty takes the item out of whatever group holds it."""
    position: int | None = Field(default=None, ge=0)
    """Where among the group's items it lands, from the insertion line a drop shows; the end when absent."""


def refused(exc: GroupError) -> HTTPException:
    return HTTPException(exc.status, str(exc))


def register(api: FastAPI, app: Application, auth: Callable[..., Any]) -> None:
    manager = app.manager
    assert manager is not None

    def groups() -> SidebarGroups:
        return SidebarGroups(manager.db)

    async def announce(change: str, **ids: str) -> None:
        await manager.bus.publish("groups.changed", {"change": change, **{k: v for k, v in ids.items() if v}})

    async def existing(project_id: str) -> None:
        if await manager.projects.get(project_id) is None:
            raise HTTPException(404, "no such project")

    @api.get("/api/groups")
    async def list_groups(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Every group in the operator's order with the projects each holds. The sessions listing
        carries the same, so the sidebar reads both in one request; this is for everything else."""
        return {"groups": await groups().list()}

    @api.post("/api/groups")
    async def create_group(body: NewGroupBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        for project_id in body.project_ids:
            await existing(project_id)
        try:
            made = await groups().create(body.name, body.color, body.project_ids)
        except GroupError as exc:
            raise refused(exc) from exc
        await announce("created", group_id=made["id"])
        return made

    @api.patch("/api/groups/{group_id}")
    async def update_group(group_id: str, body: GroupPatch, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Rename, recolour, pin or unpin. A pin here is the group's own, never its projects'."""
        try:
            changed = await groups().update(group_id, name=body.name, color=body.color, pinned=body.pinned)
        except GroupError as exc:
            raise refused(exc) from exc
        await announce("updated", group_id=group_id)
        return changed

    @api.put("/api/groups/order")
    async def order_groups(body: OrderBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        listed = await groups().reorder(body.ids)
        await announce("order")
        return {"groups": listed}

    @api.put("/api/pins/order")
    async def order_pins(body: PinOrderBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """The pinned block in the order the operator dragged it into. A view preference like the pins
        themselves; told to the other screens as a change of the groups' listing, which they read again."""
        order = await groups().order_pins(body.keys)
        await announce("pins")
        return {"keys": order}

    @api.delete("/api/groups/{group_id}")
    async def delete_group(group_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Ungroup: the group goes and what it held returns to the plain lists, untouched."""
        try:
            released = await groups().delete(group_id)
        except GroupError as exc:
            raise refused(exc) from exc
        await announce("deleted", group_id=group_id)
        return {"group_id": group_id, "released": released}

    @api.put("/api/projects/{project_id}/group")
    async def place_in_group(project_id: str, body: PlaceBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Move a project, or a chat by its scratch project, into a group, or out of any. A view
        preference like a pin, so it is neither revisioned nor journalled with the project."""
        await existing(project_id)
        try:
            await groups().place(project_id, body.group_id or None, body.position)
        except GroupError as exc:
            raise refused(exc) from exc
        await announce("placed", group_id=body.group_id, project_id=project_id)
        return {"project_id": project_id, "group_id": body.group_id}
