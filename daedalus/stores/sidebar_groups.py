"""Groups in the sidebar: a named, coloured place holding projects and chats that belong to one theme.

A group is only a place in the list. It changes no folder, permission or secret of what it holds, and
deleting it ungroups: its projects and chats go back to the plain lists. It lives on the host because
the operator opens the same list on several devices.

What a group holds is keyed by project, the way a pin is: a chat is held by its scratch project. So a
chat that becomes a project stays in its group with nothing moving it, a chat deleted with its scratch
project leaves the group by the foreign key, and a project deleted leaves it the same way. A key per
session was the other choice, and it would have needed a trigger on two tables and a rule for every way
a chat stops being a loose chat. The primary key on the project is the rule that an item is in at most
one group.
"""

from __future__ import annotations

import secrets
from datetime import UTC, datetime
from typing import Any

from daedalus.stores.database import Database

COLORS = ("violet", "orange", "cyan", "green", "rose")
"""Names, not colours: the app draws each from the theme's own tokens."""

NAME_MAX = 80
TOP_PIN = "(SELECT COALESCE(MIN(p), 0) - 1 FROM (SELECT position AS p FROM project_pins UNION ALL SELECT pin_position FROM sidebar_groups WHERE pinned_at != ''))"
"""The place a new pin takes in the pinned block: above the topmost, whether that is a project's, a
chat's or a group's, so a new pin heads the block however the operator has ordered the rest. One
expression for both tables, because the block is one list drawn from the two."""

GROUPS_MAX = 200
"""A sidebar with more groups than this is a list nobody reads; the cap keeps a runaway client from
filling the table."""


class GroupError(ValueError):
    """A request the store will not carry out; ``status`` is what the API answers with."""

    status = 400


class NoSuchGroup(GroupError):
    status = 404


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _name(raw: str) -> str:
    name = " ".join(raw.split())
    if not name:
        raise GroupError("a group needs a name")
    if len(name) > NAME_MAX:
        raise GroupError(f"a group's name is at most {NAME_MAX} characters")
    return name


def _color(raw: str) -> str:
    if raw not in COLORS:
        raise GroupError(f"a group's colour is one of {', '.join(COLORS)}")
    return raw


class SidebarGroups:
    """The groups and what each holds. Holds no state of its own: made where it is needed."""

    def __init__(self, db: Database) -> None:
        self._db = db

    async def list(self) -> list[dict[str, Any]]:
        """Every group in the operator's order, each with its projects in theirs."""
        groups = await self._db.fetchall("SELECT id, name, color, pinned_at, pin_position, position, created_at FROM sidebar_groups ORDER BY position, created_at, id")
        items = await self._db.fetchall("SELECT project_id, group_id FROM sidebar_group_items ORDER BY position, project_id")
        held: dict[str, list[str]] = {}
        for row in items:
            held.setdefault(str(row["group_id"]), []).append(str(row["project_id"]))
        return [{**dict(row), "items": held.get(str(row["id"]), [])} for row in groups]

    async def get(self, group_id: str) -> dict[str, Any]:
        found = next((g for g in await self.list() if g["id"] == group_id), None)
        if found is None:
            raise NoSuchGroup("no such group")
        return found

    async def create(self, name: str, color: str = COLORS[0], project_ids: list[str] | tuple[str, ...] = ()) -> dict[str, Any]:
        """A new group at the end of the list, holding the projects named (each taken from any group
        it was in)."""
        label, hue = _name(name), _color(color)
        group_id = "g" + secrets.token_hex(6)
        async with self._db.transaction() as conn:
            count = await (await conn.execute("SELECT COUNT(*), COALESCE(MAX(position), -1) FROM sidebar_groups")).fetchone()
            assert count is not None
            if int(count[0]) >= GROUPS_MAX:
                raise GroupError(f"at most {GROUPS_MAX} groups")
            await conn.execute(
                "INSERT INTO sidebar_groups(id, name, color, pinned_at, position, created_at) VALUES (?, ?, ?, '', ?, ?)",
                (group_id, label, hue, int(count[1]) + 1, _now()),
            )
            for index, project_id in enumerate(dict.fromkeys(project_ids)):
                await conn.execute("DELETE FROM sidebar_group_items WHERE project_id = ?", (project_id,))
                await conn.execute("INSERT INTO sidebar_group_items(project_id, group_id, position) VALUES (?, ?, ?)", (project_id, group_id, index))
        return await self.get(group_id)

    async def update(self, group_id: str, *, name: str | None = None, color: str | None = None, pinned: bool | None = None) -> dict[str, Any]:
        """Rename, recolour, pin or unpin. Pinning what is pinned keeps the first time, which is the
        group's place in the pinned block, as a project's pin does."""
        await self.get(group_id)
        if name is not None:
            await self._db.execute("UPDATE sidebar_groups SET name = ? WHERE id = ?", (_name(name), group_id))
        if color is not None:
            await self._db.execute("UPDATE sidebar_groups SET color = ? WHERE id = ?", (_color(color), group_id))
        if pinned is not None:
            # Both sides read the row as it was: a group pinned only now takes the top of the block, one
            # pinned already keeps the place the operator gave it.
            await self._db.execute(
                f"UPDATE sidebar_groups SET pin_position = CASE WHEN ? AND pinned_at = '' THEN {TOP_PIN} ELSE pin_position END, "
                "pinned_at = CASE WHEN ? THEN CASE pinned_at WHEN '' THEN ? ELSE pinned_at END ELSE '' END WHERE id = ?",
                (1 if pinned else 0, 1 if pinned else 0, _now(), group_id),
            )
        return await self.get(group_id)

    async def reorder(self, ids: list[str]) -> list[dict[str, Any]]:
        """Put the groups named first, in that order, and the rest after them in the order they had:
        a list read on another device a moment ago may lack a group made since, and it must not be lost."""
        known = [str(row["id"]) for row in await self._db.fetchall("SELECT id FROM sidebar_groups ORDER BY position, created_at, id")]
        named = [group_id for group_id in dict.fromkeys(ids) if group_id in known]
        order = named + [group_id for group_id in known if group_id not in named]
        async with self._db.transaction() as conn:
            for position, group_id in enumerate(order):
                await conn.execute("UPDATE sidebar_groups SET position = ? WHERE id = ?", (position, group_id))
        return await self.list()

    async def pin_order(self) -> list[str]:
        """The pinned block's keys in its order: a project's (a chat's by its scratch project) is its id,
        a group's is ``group:<id>``. Sorted by place, then newest pin first, as the app draws it."""
        rows = await self._db.fetchall(
            "SELECT project_id AS key, position, pinned_at FROM project_pins "
            "UNION ALL SELECT 'group:' || id, pin_position, pinned_at FROM sidebar_groups WHERE pinned_at != ''"
        )
        ordered = sorted(rows, key=lambda row: str(row["key"]))
        ordered.sort(key=lambda row: str(row["pinned_at"]), reverse=True)
        ordered.sort(key=lambda row: int(row["position"]))
        return [str(row["key"]) for row in ordered]

    async def order_pins(self, keys: list[str]) -> list[str]:
        """Put the pinned items named first, in that order, and every other pin after them in the order it
        had: a block read on another device a moment ago may lack a pin made since, and it must keep its
        place rather than jump. Pins are numbered from 0 again, so a later new pin's ``TOP_PIN`` is -1."""
        known = await self.pin_order()
        named = [key for key in dict.fromkeys(keys) if key in known]
        order = named + [key for key in known if key not in named]
        async with self._db.transaction() as conn:
            for position, key in enumerate(order):
                if key.startswith("group:"):
                    await conn.execute("UPDATE sidebar_groups SET pin_position = ? WHERE id = ?", (position, key.removeprefix("group:")))
                else:
                    await conn.execute("UPDATE project_pins SET position = ? WHERE project_id = ?", (position, key))
        return order

    async def delete(self, group_id: str) -> list[str]:
        """Ungroup: the group goes, and what it held returns to the plain lists. The projects it held."""
        group = await self.get(group_id)
        await self._db.execute("DELETE FROM sidebar_groups WHERE id = ?", (group_id,))
        return list(group["items"])

    async def place(self, project_id: str, group_id: str | None, position: int | None = None) -> None:
        """Move a project, or a chat by its scratch project, into a group at ``position`` among what the
        group holds (the end when None), or out of any group when ``group_id`` is None. Leaving one group
        for another is one write, so the item is never in two and never in none on the way."""
        if group_id is not None:
            await self.get(group_id)
        async with self._db.transaction() as conn:
            await conn.execute("DELETE FROM sidebar_group_items WHERE project_id = ?", (project_id,))
            if group_id is None:
                return
            rows = await (await conn.execute("SELECT project_id FROM sidebar_group_items WHERE group_id = ? ORDER BY position, project_id", (group_id,))).fetchall()
            order = [str(row[0]) for row in rows]
            at = len(order) if position is None else max(0, min(position, len(order)))
            order.insert(at, project_id)
            await conn.execute("INSERT INTO sidebar_group_items(project_id, group_id, position) VALUES (?, ?, ?)", (project_id, group_id, at))
            for index, held in enumerate(order):
                await conn.execute("UPDATE sidebar_group_items SET position = ? WHERE project_id = ?", (index, held))

    async def group_of(self, project_id: str) -> str:
        row = await self._db.fetchone("SELECT group_id FROM sidebar_group_items WHERE project_id = ?", (project_id,))
        return str(row["group_id"]) if row else ""
