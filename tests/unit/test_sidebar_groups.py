"""Groups in the sidebar: a named, coloured place for projects and chats of one theme.

A group holds projects, and chats by their scratch projects, as a pin does: so a chat that becomes a
project stays in its group, and a deleted chat or project leaves it by the foreign key. An item is in
one group at most; moving it to another is one write. Ungrouping returns what the group held to the
plain lists and touches nothing of the projects themselves. The listing carries the groups, so the
sidebar draws them from its first read.
"""

from __future__ import annotations

import asyncio
from typing import Any

from daedalus.host.events import EventFilter
from daedalus.stores.database import Database
from daedalus.stores.sidebar_groups import SidebarGroups
from tests.unit.test_project_commands import running  # noqa: F401 — the fixture is used by name
from tests.unit.test_project_folders_api import HEADERS


async def _listed(client: Any) -> dict[str, Any]:
    answer = await client.get("/api/sessions", headers=HEADERS)
    assert answer.status_code == 200, answer.text
    return answer.json()


async def _group(client: Any, name: str, **fields: Any) -> dict[str, Any]:
    made = await client.post("/api/groups", headers=HEADERS, json={"name": name, **fields})
    assert made.status_code == 200, made.text
    return made.json()


async def _place(client: Any, project_id: str, group_id: str, position: int | None = None) -> Any:
    return await client.put(f"/api/projects/{project_id}/group", headers=HEADERS, json={"group_id": group_id, **({"position": position} if position is not None else {})})


async def test_make_fill_rename_pin_and_ungroup(running: Any) -> None:  # noqa: F811
    manager, client = running
    bakery = (await client.post("/api/projects", headers=HEADERS, json={"name": "Bakery"})).json()
    revision = bakery["entity_revision"]
    chat = await manager.create_session("a loose chat")
    work = await _group(client, "  Work   stuff ", color="orange")
    assert work["name"] == "Work stuff" and work["color"] == "orange" and work["pinned_at"] == "" and work["items"] == []

    assert (await _place(client, bakery["id"], work["id"])).status_code == 200
    assert (await _place(client, chat.project.id, work["id"], position=0)).status_code == 200
    listed = await _listed(client)
    assert [(g["id"], g["items"]) for g in listed["groups"]] == [(work["id"], [chat.project.id, bakery["id"]])]

    renamed = await client.patch(f"/api/groups/{work['id']}", headers=HEADERS, json={"name": "Job", "color": "cyan", "pinned": True})
    assert renamed.status_code == 200, renamed.text
    stamp = renamed.json()["pinned_at"]
    assert renamed.json()["name"] == "Job" and renamed.json()["color"] == "cyan" and stamp
    # Pinning again from another screen keeps the first time, which is the group's place in the block.
    assert (await client.patch(f"/api/groups/{work['id']}", headers=HEADERS, json={"pinned": True})).json()["pinned_at"] == stamp

    gone = await client.delete(f"/api/groups/{work['id']}", headers=HEADERS)
    assert gone.status_code == 200 and sorted(gone.json()["released"]) == sorted([bakery["id"], chat.project.id])
    assert (await _listed(client))["groups"] == []
    # A group is only a place in the list: the project's own record was never written.
    project = next(p for p in (await client.get("/api/projects", headers=HEADERS)).json() if p["id"] == bakery["id"])
    assert project["entity_revision"] == revision and project["name"] == "Bakery"


async def test_an_item_is_in_one_group_and_moves_whole(running: Any) -> None:  # noqa: F811
    _, client = running
    ids = [(await client.post("/api/projects", headers=HEADERS, json={"name": name})).json()["id"] for name in ("A", "B", "C")]
    first, second = await _group(client, "First"), await _group(client, "Second")
    for project_id in ids:
        await _place(client, project_id, first["id"])
    await _place(client, ids[2], second["id"])
    # The insertion line's position puts it between the others.
    await _place(client, ids[2], first["id"], position=1)
    held = {g["id"]: g["items"] for g in (await _listed(client))["groups"]}
    assert held == {first["id"]: [ids[0], ids[2], ids[1]], second["id"]: []}
    # Out of any group: an empty group id.
    await _place(client, ids[0], "")
    assert {g["id"]: g["items"] for g in (await _listed(client))["groups"]}[first["id"]] == [ids[2], ids[1]]


async def test_groups_reorder_and_an_unnamed_one_keeps_its_place(running: Any) -> None:  # noqa: F811
    _, client = running
    a, _, c = [await _group(client, name) for name in ("A", "B", "C")]
    answer = await client.put("/api/groups/order", headers=HEADERS, json={"ids": [c["id"], a["id"]]})
    assert answer.status_code == 200, answer.text
    assert [g["name"] for g in answer.json()["groups"]] == ["C", "A", "B"]
    assert [g["name"] for g in (await client.get("/api/groups", headers=HEADERS)).json()["groups"]] == ["C", "A", "B"]


async def test_a_deleted_chat_or_project_leaves_its_group(running: Any) -> None:  # noqa: F811
    manager, client = running
    chat = await manager.create_session("first")
    bakery = (await client.post("/api/projects", headers=HEADERS, json={"name": "Bakery"})).json()
    group = await _group(client, "Mixed", project_ids=[chat.project.id, bakery["id"]])
    assert group["items"] == [chat.project.id, bakery["id"]]
    await manager.delete_session(chat.session.id)
    assert (await client.delete(f"/api/projects/{bakery['id']}", headers=HEADERS)).status_code == 200
    assert (await _listed(client))["groups"][0]["items"] == []


async def test_a_chat_that_becomes_a_project_stays_in_its_group(running: Any) -> None:  # noqa: F811
    manager, client = running
    chat = await manager.create_session("first")
    group = await _group(client, "Theme")
    await _place(client, chat.project.id, group["id"])
    await manager.create_session("second", project_id=chat.project.id)
    project = await manager.projects.get(chat.project.id)
    assert project is not None and not project.settings.ephemeral
    assert (await _listed(client))["groups"][0]["items"] == [chat.project.id]


async def test_a_chat_started_in_a_group_joins_it(running: Any) -> None:  # noqa: F811
    manager, client = running
    group = await _group(client, "Theme")
    made = await client.post("/api/sessions", headers=HEADERS, json={"title": "inside", "group_id": group["id"]})
    assert made.status_code == 200, made.text
    state = await manager.get_state(made.json()["id"])
    assert state is not None and state.project is not None
    assert (await _listed(client))["groups"][0]["items"] == [state.project.id]
    # A chat started in a project is the project's: the group is not asked.
    bakery = (await client.post("/api/projects", headers=HEADERS, json={"name": "Bakery"})).json()
    inside = await client.post("/api/sessions", headers=HEADERS, json={"title": "in bakery", "project_id": bakery["id"], "group_id": group["id"]})
    assert inside.status_code == 200, inside.text
    assert (await _listed(client))["groups"][0]["items"] == [state.project.id]
    # A group ungrouped elsewhere a moment ago does not cost the chat: it is made outside any group.
    lost = await client.post("/api/sessions", headers=HEADERS, json={"title": "lost", "group_id": "gnothing"})
    assert lost.status_code == 200, lost.text
    assert (await _listed(client))["groups"][0]["items"] == [state.project.id]


async def test_refusals(running: Any) -> None:  # noqa: F811
    _, client = running
    assert (await client.post("/api/groups", headers=HEADERS, json={"name": "   "})).status_code == 400
    assert (await client.post("/api/groups", headers=HEADERS, json={"name": "x", "color": "#ff0000"})).status_code == 400
    assert (await client.post("/api/groups", headers=HEADERS, json={"name": "x", "project_ids": ["nothing"]})).status_code == 404
    assert (await client.patch("/api/groups/gnothing", headers=HEADERS, json={"name": "y"})).status_code == 404
    assert (await client.delete("/api/groups/gnothing", headers=HEADERS)).status_code == 404
    group = await _group(client, "Real")
    assert (await _place(client, "nothing", group["id"])).status_code == 404
    bakery = (await client.post("/api/projects", headers=HEADERS, json={"name": "Bakery"})).json()
    assert (await _place(client, bakery["id"], "gnothing")).status_code == 404
    assert (await client.put(f"/api/projects/{bakery['id']}/group", headers=HEADERS, json={"group_id": group["id"], "position": -1})).status_code == 422


async def test_every_change_is_announced(running: Any) -> None:  # noqa: F811
    manager, client = running
    async with manager.bus.subscribe(EventFilter(types=("groups.changed",))) as subscription:
        group = await _group(client, "Told")
        await client.patch(f"/api/groups/{group['id']}", headers=HEADERS, json={"pinned": True})
        await client.delete(f"/api/groups/{group['id']}", headers=HEADERS)
        changes = [(await asyncio.wait_for(subscription.__anext__(), 2)).payload["change"] for _ in range(3)]
    assert changes == ["created", "updated", "deleted"]


async def test_the_store_moves_and_reads_by_project(running: Any, db: Database) -> None:  # noqa: F811
    manager, _ = running
    project = await manager.projects.create("One")
    store = SidebarGroups(db)
    made = await store.create("Kept", "green", [project.id])
    assert (await store.get(made["id"]))["items"] == [project.id] and await store.group_of(project.id) == made["id"]
    await store.place(project.id, None)
    assert await store.group_of(project.id) == ""


async def test_the_pinned_block_keeps_the_order_it_was_dragged_into(running: Any, db: Database) -> None:  # noqa: F811
    _, client = running
    ids = [(await client.post("/api/projects", headers=HEADERS, json={"name": name})).json()["id"] for name in ("A", "B")]
    group = await _group(client, "G")
    key = f"group:{group['id']}"
    for project_id in ids:
        await client.put(f"/api/projects/{project_id}/pin", headers=HEADERS, json={"pinned": True})
    await client.patch(f"/api/groups/{group['id']}", headers=HEADERS, json={"pinned": True})
    store = SidebarGroups(db)
    # A new pin heads the block: the group above the projects pinned before it, the later project first.
    assert await store.pin_order() == [key, ids[1], ids[0]]
    answer = await client.put("/api/pins/order", headers=HEADERS, json={"keys": [ids[0], key]})
    assert answer.status_code == 200, answer.text
    # What was not named keeps its place after what was.
    assert answer.json()["keys"] == [ids[0], key, ids[1]]
    listed = await _listed(client)
    assert {p["id"]: p["pin_position"] for p in listed["projects"] if p["id"] in ids} == {ids[0]: 0, ids[1]: 2}
    assert listed["groups"][0]["pin_position"] == 1
    # Pinned again from another screen it keeps its place; a new pin still heads the block.
    await client.patch(f"/api/groups/{group['id']}", headers=HEADERS, json={"pinned": True})
    third = (await client.post("/api/projects", headers=HEADERS, json={"name": "C"})).json()["id"]
    await client.put(f"/api/projects/{third}/pin", headers=HEADERS, json={"pinned": True})
    assert await store.pin_order() == [third, ids[0], key, ids[1]]
    # An unpinned group leaves the block, and one pinned anew heads it.
    await client.patch(f"/api/groups/{group['id']}", headers=HEADERS, json={"pinned": False})
    assert key not in await store.pin_order()
    await client.patch(f"/api/groups/{group['id']}", headers=HEADERS, json={"pinned": True})
    assert (await store.pin_order())[0] == key


async def test_an_item_reorders_within_its_own_group(running: Any) -> None:  # noqa: F811
    _, client = running
    ids = [(await client.post("/api/projects", headers=HEADERS, json={"name": name})).json()["id"] for name in ("A", "B", "C")]
    group = await _group(client, "G", project_ids=ids)
    # The last dropped where the insertion line stood before the first, as the drag sends it.
    assert (await _place(client, ids[2], group["id"], position=0)).status_code == 200
    assert (await _listed(client))["groups"][0]["items"] == [ids[2], ids[0], ids[1]]
