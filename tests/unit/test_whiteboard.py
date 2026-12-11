"""Whiteboards: the board's checks, writer and item operations, the merge that lets two writers share one
file, the agent's tools, the migration that turned the old canvases into whiteboards, and the link that
still takes an old canvas address to the artifact it became."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from protocore.contracts.tools import ToolContext

from daedalus.artifacts import types as artifact_types
from daedalus.artifacts import whiteboard
from daedalus.config import RuntimeConfig, Settings, _migrate_canvas_to_artifacts
from daedalus.host.session_runner import SessionManager
from daedalus.stores import database as schema
from daedalus.stores import whiteboard_migration
from daedalus.stores.artifacts import ArtifactError, store_for
from daedalus.stores.database import Database
from daedalus.stores.notes import Scope
from daedalus.tools import artifacts as artifact_tools
from tests.unit.test_projects import HEADERS, _app


def _card(node_id: str, x: int = 0, y: int = 0, text: str = "", **extra: Any) -> dict[str, Any]:
    return {"id": node_id, "type": "text", "text": text or node_id, "x": x, "y": y, "width": 200, "height": 80, **extra}


BOARD = {
    "nodes": [_card("a"), _card("b", 300), {"id": "g", "type": "group", "label": "Both", "x": -40, "y": -40, "width": 600, "height": 200}],
    "edges": [{"id": "a-b", "fromNode": "a", "toNode": "b"}],
}


# -- the board -------------------------------------------------------------------------------------


def test_the_board_keeps_what_it_does_not_know_and_writes_one_item_per_line() -> None:
    doc = {**BOARD, "nodes": [*BOARD["nodes"], {"id": "p", "type": "artifact", "artifact": "abc123", "x": 0, "y": 300, "width": 1280.0, "height": 800, "plugin": {"k": 1}}], "theme": "dark"}
    checked = whiteboard.check(doc)
    assert checked["nodes"][-1]["width"] == 1280 and checked["nodes"][-1]["plugin"] == {"k": 1} and checked["theme"] == "dark"
    text = whiteboard.write(checked)
    assert text.startswith('{\n\t"nodes":[\n\t\t{"id":"a","type":"text"') and not text.endswith("\n")
    assert '\t\t\t"plugin":{"k":1}' in text, "an item holding an object is spread over lines, as Obsidian writes it"
    assert whiteboard.parse(text.encode()) == checked
    assert whiteboard.parse(b"  ") == whiteboard.empty(), "Obsidian's new canvas is an empty file"


@pytest.mark.parametrize(("doc", "words"), [
    ({"nodes": [{"id": "x", "type": "artifact", "x": 0, "y": 0, "width": 9, "height": 9}]}, "names the artifact"),
    ({"nodes": [{"id": "x", "type": "artifact", "artifact": "../etc", "x": 0, "y": 0, "width": 9, "height": 9}]}, "names the artifact"),
    ({"nodes": [_card("a"), _card("a")]}, "used twice"),
    ({"nodes": [_card("a")], "edges": [{"id": "e", "fromNode": "a", "toNode": "ghost"}]}, "ghost"),
    ({"nodes": [{**_card("a"), "color": "red"}]}, "colour"),
    ({"nodes": [{**_card("a"), "type": "shape"}]}, "type is one of"),
])
def test_a_board_the_app_cannot_draw_is_refused_in_words(doc: dict[str, Any], words: str) -> None:
    with pytest.raises(whiteboard.WhiteboardError, match=words):
        whiteboard.check(doc)
    with pytest.raises(artifact_types.TypeRuleError, match=words):
        artifact_types.check("whiteboard", {whiteboard.BOARD}, {whiteboard.BOARD: json.dumps(doc).encode()})


def test_the_type_rules_warn_about_a_whiteboard_without_its_board() -> None:
    assert artifact_types.check("whiteboard", {"notes.md"}, {"notes.md": b"x"}) == ["there is no board.json yet; the whiteboard draws only what it holds"]
    assert artifact_types.check("whiteboard", {whiteboard.BOARD}, {whiteboard.BOARD: whiteboard.encode(BOARD)}) == []


def test_operations_put_delete_and_order_as_the_board_does() -> None:
    doc, touched = whiteboard.apply_ops(BOARD, [
        {"op": "put", "kind": "node", "item": _card("c", 600)},
        {"op": "put", "kind": "node", "item": {**BOARD["nodes"][2]}, "at": "back"},
        {"op": "delete", "id": "a"},
    ])
    assert [node["id"] for node in doc["nodes"]] == ["g", "b", "c"] and doc["edges"] == []
    assert touched == {"a", "a-b", "c", "g"}, "a node's deletion takes its edges and counts them as touched"
    with pytest.raises(whiteboard.WhiteboardError, match="no node or edge"):
        whiteboard.apply_ops(BOARD, [{"op": "delete", "id": "ghost"}])
    with pytest.raises(whiteboard.WhiteboardError, match="already names an edge"):
        whiteboard.apply_ops(BOARD, [{"op": "put", "kind": "node", "item": _card("a-b")}])


def test_a_stale_writer_lands_beside_other_changes_and_is_refused_on_its_own_items() -> None:
    live, _ = whiteboard.apply_ops(BOARD, [{"op": "put", "kind": "node", "item": _card("b", 900)}])
    merged, _ = whiteboard.merge(BOARD, live, [{"op": "put", "kind": "node", "item": _card("a", text="renamed")}])
    assert [node.get("x") for node in merged["nodes"] if node["id"] == "b"] == [900], "the other writer's move is kept"
    assert next(node for node in merged["nodes"] if node["id"] == "a")["text"] == "renamed"
    with pytest.raises(whiteboard.Stale) as refused:
        whiteboard.merge(BOARD, live, [{"op": "put", "kind": "node", "item": _card("b", text="mine")}])
    assert refused.value.ids == ["b"]
    gone, _ = whiteboard.apply_ops(BOARD, [{"op": "delete", "id": "b"}])
    with pytest.raises(whiteboard.Stale) as refused:
        whiteboard.merge(BOARD, gone, [{"op": "put", "kind": "edge", "item": {"id": "b-a", "fromNode": "b", "toNode": "a"}}])
    assert refused.value.ids == ["b"], "an edge onto a node the other writer deleted is a conflict about the node"


def test_edits_merge_fields_size_new_cards_and_lay_a_graph_out_beside_the_board() -> None:
    ops = whiteboard.edit_ops(
        BOARD,
        nodes=[{"id": "a", "color": "4"}, {"id": "note", "text": "a longer card that needs more room than the default"},
               {"id": "frame", "type": "group", "label": "Later"}, {"type": "artifact", "artifact": "pg1"}],
        edges=[{"from": "a", "to": "b"}, {"from": "note", "to": "x1", "label": "then"}],
        delete_ids=["a-b"],
        layout_graph={"nodes": [{"id": "x1", "text": "one"}, {"id": "x2", "text": "two"}], "edges": [{"from": "x1", "to": "x2"}]},
    )
    doc, _ = whiteboard.apply_ops(BOARD, ops)
    nodes = {node["id"]: node for node in doc["nodes"]}
    assert nodes["a"]["color"] == "4" and nodes["a"]["text"] == "a" and nodes["a"]["width"] == 200, "only the fields given change"
    assert nodes["note"]["x"] == 560 + whiteboard.GAP and nodes["note"]["width"] > 200
    assert doc["nodes"][0]["id"] == "frame", "a new group goes behind the cards"
    embedded = next(node for node in doc["nodes"] if node["type"] == "artifact")
    assert (embedded["width"], embedded["height"]) == whiteboard.EMBED_SIZE and embedded["artifact"] == "pg1"
    assert {edge["id"] for edge in doc["edges"]} == {"a-b-2", "note-x1", "x1-x2"}, "a new edge takes no id the board had, even one deleted in the same call"
    assert nodes["x1"]["x"] > nodes["note"]["x"] - 1
    with pytest.raises(whiteboard.WhiteboardError, match="already on the board"):
        whiteboard.edit_ops(BOARD, layout_graph={"nodes": [{"id": "a", "text": "again"}], "edges": []})
    with pytest.raises(whiteboard.WhiteboardError, match="direction"):
        whiteboard.laid_out([{"id": "a"}], [], "sideways")


def test_the_summary_names_ids_places_groups_assets_and_embedded_artifacts() -> None:
    doc = {**BOARD, "nodes": [*BOARD["nodes"], {"id": "pic", "type": "file", "file": "_blob/as1", "x": 0, "y": 400, "width": 300, "height": 200},
                              {"id": "pg", "type": "artifact", "artifact": "zz9", "x": 0, "y": 700, "width": 1280, "height": 800}]}
    text = whiteboard.summary(doc, assets={"as1": "preview.svg"}, titles={})
    assert "a text at 0,0 size 200x80: \"a\"" in text and "holds a, b" in text and "a-b a.auto -> b.auto" in text
    assert "_blob/as1 (preview.svg)" in text and "shows artifact zz9 (not in this chat or its project)" in text


# -- the agent's tools ----------------------------------------------------------------------------


@pytest.fixture
async def manager(settings: Settings, config: RuntimeConfig, db: Database) -> Any:
    manager = SessionManager(settings, config, db=db)
    await manager.start()
    yield manager
    await manager.close()


async def test_the_agent_draws_a_board_and_edits_it_beside_the_operator(manager: SessionManager, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    chat = (await manager.create_session("Plan")).session.id
    services = SimpleNamespace(max_tool_output_chars=60_000, extra={"manager": manager}, workspace_dir=tmp_path, resolve=lambda path: tmp_path / path,
                               is_protected=lambda _: False, session_id=chat)
    monkeypatch.setattr("daedalus.tools._common.services_for", lambda _: services)
    monkeypatch.setattr(artifact_tools, "services_for", lambda _: services)
    context = ToolContext(tenant_id="operator", run_id="run", session_id=chat, metadata={"tool_call_id": "call-1"})

    async def call(tool: Any, **arguments: Any) -> Any:
        return await tool().invoke(context, arguments)

    made = await call(artifact_tools.artifact_create, type="whiteboard", title="Checkout flow",
                      nodes=[{"id": "cart", "text": "**Cart**"}, {"id": "pay", "text": "Pay"}], edges=[{"from": "cart", "to": "pay", "label": "next"}])
    assert not made.is_error, made.content
    board_id = made.metadata["artifact_id"]
    assert made.metadata["version"] == 1 and "2 cards and 1 edges" in made.content and "# Whiteboard artifacts" in made.content
    assert (await call(artifact_tools.artifact_create, type="page", title="x", nodes=[{"id": "a"}])).is_error
    store = store_for(manager)
    first = whiteboard.parse((await store.read(board_id, whiteboard.BOARD))[0])
    assert [node["id"] for node in first["nodes"]] == ["cart", "pay"] and first["edges"][0]["fromSide"] == "right"

    read = await call(artifact_tools.artifact_read, id=board_id)
    assert "pass base_version=1" in read.content and "cart text at" in read.content and "cart-pay cart.right -> pay.left \"next\"" in read.content

    # The operator drags the payment card; the agent, still on version 1, recolours the cart and lands.
    moved = {**first, "nodes": [first["nodes"][0], {**first["nodes"][1], "x": 900}]}
    await store.publish_files(board_id, 1, {whiteboard.BOARD: whiteboard.encode(moved)}, author="operator")
    edited = await call(artifact_tools.whiteboard_edit, id=board_id, base_version=1, nodes=[{"id": "cart", "color": "4"}, {"id": "done", "text": "Done"}],
                        edges=[{"from": "pay", "to": "done"}])
    assert not edited.is_error and "now version 3" in edited.content and "operator's newer changes" in edited.content, edited.content
    now = whiteboard.parse((await store.read(board_id, whiteboard.BOARD))[0])
    nodes = {node["id"]: node for node in now["nodes"]}
    assert nodes["pay"]["x"] == 900 and nodes["cart"]["color"] == "4" and "done" in nodes and (await store.version(board_id))["author"] == "agent"

    # A card both changed is the agent's to look at again, and nothing of the call is saved.
    stale = await call(artifact_tools.whiteboard_edit, id=board_id, base_version=1, nodes=[{"id": "pay", "text": "Pay now"}])
    assert stale.is_error and "changed pay after version 1" in stale.content
    assert (await store.require(board_id))["version"] == 3

    page = await store.create("page", "Menu", Scope("chat", chat), author="agent")
    shown = await call(artifact_tools.whiteboard_edit, id=board_id, base_version=3, nodes=[{"id": "menu", "type": "artifact", "artifact": page["id"]}], title="Checkout")
    assert not shown.is_error and (await store.require(board_id))["title"] == "Checkout"
    assert f"shows artifact {page['id']} \"Menu\"" in (await call(artifact_tools.artifact_read, id=board_id)).content
    assert (await call(artifact_tools.whiteboard_edit, id=page["id"], base_version=0, nodes=[{"id": "x"}])).is_error
    assert (await call(artifact_tools.whiteboard_edit, id=board_id, base_version=4, nodes=[{"type": "artifact", "artifact": "nowhere123"}])).is_error
    inside = await call(artifact_tools.whiteboard_edit, id=board_id, base_version=4, nodes=[{"type": "artifact", "artifact": board_id}])
    assert inside.is_error and "shows pages and designs" in inside.content
    assert (await call(artifact_tools.whiteboard_edit, id=board_id, base_version=4)).is_error, "an edit that names nothing is refused"
    nothing = await call(artifact_tools.whiteboard_edit, id=board_id, base_version=4, nodes=[{"id": "cart", "color": "4"}])
    assert "nothing changed" in nothing.content
    with pytest.raises(ArtifactError, match=r"board\.json"):
        await store.publish_files(board_id, 4, {whiteboard.BOARD: b'{"nodes":[{"id":"x"}]}'}, author="agent")
    blocked = await call(artifact_tools.artifact_export_tool, id=board_id, format="png")
    assert blocked.is_error and "exported as zip" in blocked.content


# -- the migration --------------------------------------------------------------------------------

OLD_CANVAS_SQL = """
CREATE TABLE canvases (
    id TEXT PRIMARY KEY, title TEXT NOT NULL,
    session_id TEXT REFERENCES sessions(id) ON DELETE CASCADE, project_id TEXT REFERENCES projects(id) ON DELETE CASCADE,
    owner_session_id TEXT REFERENCES sessions(id) ON DELETE SET NULL, doc_json TEXT NOT NULL, clock_json TEXT NOT NULL DEFAULT '{}',
    version INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL DEFAULT 'operator' CHECK (updated_by IN ('operator', 'agent')), share_token TEXT NOT NULL DEFAULT '',
    preview_svg TEXT NOT NULL DEFAULT '', node_count INTEGER NOT NULL DEFAULT 0, edge_count INTEGER NOT NULL DEFAULT 0,
    CHECK ((session_id IS NULL) <> (project_id IS NULL))
);
CREATE TABLE canvas_revisions (
    canvas_id TEXT NOT NULL REFERENCES canvases(id) ON DELETE CASCADE, version INTEGER NOT NULL, title TEXT NOT NULL, doc_json TEXT NOT NULL,
    saved_at TEXT NOT NULL, started_at TEXT, source TEXT NOT NULL CHECK (source IN ('operator', 'agent')),
    kind TEXT NOT NULL CHECK (kind IN ('create', 'edit', 'restore', 'import')), restored_from INTEGER,
    summary_json TEXT NOT NULL DEFAULT '{}', preview_svg TEXT NOT NULL DEFAULT '', PRIMARY KEY (canvas_id, version)
);
CREATE TABLE canvas_files (
    id TEXT NOT NULL, canvas_id TEXT NOT NULL REFERENCES canvases(id) ON DELETE CASCADE, name TEXT NOT NULL, mime TEXT NOT NULL,
    size INTEGER NOT NULL, data BLOB NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY (canvas_id, id)
);
CREATE TABLE canvas_frames (
    canvas_id TEXT NOT NULL REFERENCES canvases(id) ON DELETE CASCADE, node_id TEXT NOT NULL, root TEXT NOT NULL, entry TEXT NOT NULL,
    generation INTEGER NOT NULL DEFAULT 1, secret TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    PRIMARY KEY (canvas_id, node_id)
);
CREATE TABLE canvas_snapshots (
    canvas_id TEXT NOT NULL REFERENCES canvases(id) ON DELETE CASCADE, node_id TEXT NOT NULL, html TEXT NOT NULL, width INTEGER NOT NULL,
    height INTEGER NOT NULL, captured_at TEXT NOT NULL, PRIMARY KEY (canvas_id, node_id)
);
CREATE TABLE canvas_origins (canvas_id TEXT NOT NULL, origin TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY (canvas_id, origin));
"""
"""The canvas tables as the last build that had them made them."""


def _frame(node_id: str, path: str, y: int) -> dict[str, Any]:
    return {"id": node_id, "type": "file", "file": path, "x": 0, "y": y, "width": 1280, "height": 800, "daedalus": {"frame": {"device": "desktop", "rev": 2}, "shape": "text"}}


def _old_database(path: Path, site: Path) -> dict[str, Any]:
    """A database one migration short of now, holding canvases of every kind the old store made."""
    with sqlite3.connect(path) as conn:
        conn.executescript(OLD_CANVAS_SQL)
        conn.execute("INSERT INTO projects(id,name,created_at,settings) VALUES ('home','Home','2026-01-01','{}')")
        conn.execute("INSERT INTO sessions(id,tenant_id,title,created_at,last_message_at,metadata,project_id,kind) VALUES ('chat','t','Chat','2026-01-01','2026-01-01','{}','home','chat')")
        picture = b"<svg xmlns='http://www.w3.org/2000/svg'/>"
        first = {"nodes": [_card("a"), {"id": "pic", "type": "file", "file": "files/f1/preview.svg", "x": 0, "y": 200, "width": 300, "height": 200}], "edges": []}
        second = {**first, "nodes": [*first["nodes"], _card("b", 300)], "edges": [{"id": "a-b", "fromNode": "a", "toNode": "b"}]}
        current = {**second, "nodes": [*second["nodes"], _frame("snap", "site/old.html", 500), _frame("disk", "site/index.html", 1400), _frame("lost", "gone/x.html", 2300)]}
        conn.execute(
            "INSERT INTO canvases(id,title,session_id,project_id,owner_session_id,doc_json,version,created_at,updated_at,updated_by,share_token)"
            " VALUES ('c1','Plan',NULL,'home','chat',?,7,'2026-02-01T10:00:00+00:00','2026-02-03T10:00:00+00:00','agent','public-token')",
            (json.dumps(current),),
        )
        revisions = [(1, first, "create", "agent", None), (3, second, "edit", "operator", None), (5, first, "restore", "operator", 1)]
        for version, doc, kind, source, restored in revisions:
            conn.execute("INSERT INTO canvas_revisions(canvas_id,version,title,doc_json,saved_at,source,kind,restored_from) VALUES ('c1',?,?,?,?,?,?,?)",
                         (version, "Plan", json.dumps(doc), f"2026-02-0{version // 2 + 1}T09:00:00+00:00", source, kind, restored))
        conn.execute("INSERT INTO canvas_files(id,canvas_id,name,mime,size,data,created_at) VALUES ('f1','c1','preview.svg','image/svg+xml',?,?,'2026-02-01')", (len(picture), picture))
        conn.execute("INSERT INTO canvas_files(id,canvas_id,name,mime,size,data,created_at) VALUES ('f2','c1','unused.json','application/json',2,?,'2026-02-01')", (b"{}",))
        conn.execute("INSERT INTO canvas_snapshots(canvas_id,node_id,html,width,height,captured_at) VALUES ('c1','snap','<p>still copy</p>',1280,800,'2026-02-02')")
        conn.execute("INSERT INTO canvas_frames(canvas_id,node_id,root,entry,created_at,updated_at) VALUES ('c1','disk',?,'index.html','x','x')", (str(site),))
        conn.execute("INSERT INTO canvas_frames(canvas_id,node_id,root,entry,created_at,updated_at) VALUES ('c1','lost','/nowhere/at/all','x.html','x','x')")
        conn.execute("INSERT INTO canvas_origins(canvas_id,origin,created_at) VALUES ('*','https://cdn.example','x')")
        conn.execute("INSERT INTO canvases(id,title,session_id,project_id,owner_session_id,doc_json,version,created_at,updated_at)"
                     " VALUES ('c2','Empty','chat',NULL,'chat','{\"nodes\":[],\"edges\":[]}',1,'2026-03-01','2026-03-01')")
        conn.execute("INSERT INTO kv(key,value) VALUES ('canvas_frame_key','\"secret\"')")
        conn.execute("INSERT INTO notes(id,session_id,title,body,created_at,updated_at) VALUES ('n1','chat','Links','see [plan](/app/canvas/c1) and /app/canvas/c1','x','x')")
    return {"picture": picture}


async def test_the_migration_turns_every_canvas_into_a_whiteboard_and_drops_the_tables(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "old.sqlite"
    site = tmp_path / "workspace" / "site"
    (site / "img").mkdir(parents=True)
    (site / "index.html").write_text("<h1>menu</h1>")
    (site / "img" / "a.png").write_bytes(b"\x89PNG")
    (site / ".secret").write_text("never")
    (site / "имя.txt").write_text("a name an artifact cannot hold")
    migrations = schema.MIGRATIONS
    # Up to the migration under test and no further: it is not the last one any more.
    at = next(index for index, step in enumerate(migrations) if getattr(step, "step", None) is whiteboard_migration.canvases_to_whiteboards)
    monkeypatch.setattr(schema, "MIGRATIONS", migrations[:at])
    db = Database(path)
    await db.open()
    await db.close()
    made = _old_database(path, site)
    monkeypatch.setattr(schema, "MIGRATIONS", migrations)

    db = Database(path)
    await db.open()
    try:
        assert (await db.fetchone("SELECT version FROM schema_version"))["version"] == len(migrations)
        tables = {row["name"] for row in await db.fetchall("SELECT name FROM sqlite_master WHERE type='table'")}
        assert not tables & set(whiteboard_migration.CANVAS_TABLES)
        assert await db.fetchone("SELECT 1 FROM kv WHERE key='canvas_frame_key'") is None
        links = {row["canvas_id"]: row["artifact_id"] for row in await db.fetchall("SELECT * FROM artifact_canvas_links")}
        assert set(links) == {"c1", "c2"}
        store = store_for(SimpleNamespace(service_hooks={}, db=db))
        plan = await store.require(links["c1"])
        assert (plan["type"], plan["title"], plan["project_id"], plan["session_id"]) == ("whiteboard", "Plan", "home", None)
        assert (plan["created_at"], plan["updated_at"]) == ("2026-02-01T10:00:00+00:00", "2026-02-03T10:00:00+00:00")
        versions = await store.versions(plan["id"])
        assert [(v["n"], v["author"], v["label"]) for v in versions] == [(4, "agent", None), (3, "operator", "restored version 1"), (2, "operator", None), (1, "agent", None)]
        assert versions[-1]["session_id"] == "chat" and versions[-2]["session_id"] is None

        assets = await store.assets(plan["id"])
        assert [(asset["name"], asset["content_type"]) for asset in assets] == [("preview.svg", "image/svg+xml")], "an attachment no board names is dropped"
        assert (await store.asset(plan["id"], assets[0]["id"]))[0] == made["picture"]
        board = whiteboard.parse((await store.read(plan["id"], whiteboard.BOARD))[0])
        nodes = {node["id"]: node for node in board["nodes"]}
        assert nodes["pic"]["file"] == f"_blob/{assets[0]['id']}"
        first = whiteboard.parse((await store.read(plan["id"], whiteboard.BOARD, 1))[0])
        assert first["nodes"][1]["file"] == f"_blob/{assets[0]['id']}", "the history names the asset too"

        assert nodes["snap"]["type"] == "artifact" and "file" not in nodes["snap"] and nodes["snap"]["daedalus"] == {"shape": "text"}
        still = await store.require(nodes["snap"]["artifact"])
        assert (still["type"], still["title"], still["project_id"]) == ("page", "old.html", "home")
        assert (await store.read(still["id"], "index.html"))[0] == b"<p>still copy</p>"
        disk = await store.require(nodes["disk"]["artifact"])
        assert sorted(f["path"] for f in (await store.version(disk["id"]))["files"]) == ["img/a.png", "index.html"]
        assert nodes["lost"]["type"] == "file" and nodes["lost"]["file"] == "gone/x.html" and "frame" not in nodes["lost"].get("daedalus", {})

        empty = await store.require(links["c2"])
        assert empty["session_id"] == "chat" and empty["version"] == 1
        note = await db.fetchone("SELECT body FROM notes WHERE id='n1'")
        assert note["body"] == f"see [plan](/app/artifacts/{plan['id']}) and /app/artifacts/{plan['id']}"
        assert [tuple(row) for row in await db.fetchall("PRAGMA integrity_check")] == [("ok",)]
        assert await db.fetchall("PRAGMA foreign_key_check") == []
        counts = {name: (await db.fetchone(f"SELECT count(*) AS n FROM {name}"))["n"] for name in ("artifacts", "artifact_versions", "artifact_blobs", "artifact_assets")}
        # The step again, by hand, on the database it has already seen: nothing to convert, nothing moves.
        await whiteboard_migration.canvases_to_whiteboards(db.conn)
        assert {name: (await db.fetchone(f"SELECT count(*) AS n FROM {name}"))["n"] for name in counts} == counts
    finally:
        await db.close()
    db = Database(path)
    await db.open()
    try:
        assert (await db.fetchone("SELECT count(*) AS n FROM artifacts"))["n"] == counts["artifacts"] == 4
    finally:
        await db.close()


async def test_a_database_made_from_scratch_has_no_canvas_tables(db: Database) -> None:
    tables = {row["name"] for row in await db.fetchall("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "artifact_canvas_links" in tables and not tables & {*whiteboard_migration.CANVAS_TABLES, "diagrams", "diagram_revisions"}


def test_the_navigation_puts_artifacts_where_the_canvas_was() -> None:
    raw = {"navigation": {"more": ["calendar", "canvas", "artifacts", "inbox"], "pinned": ["diagrams"], "hidden": ["canvas", "usage"], "icons": {"canvas": "pen"}}}
    assert _migrate_canvas_to_artifacts(raw)
    assert raw["navigation"] == {"more": ["calendar", "artifacts", "inbox"], "pinned": ["artifacts"], "hidden": ["usage"], "icons": {"artifacts": "pen"}}
    assert not _migrate_canvas_to_artifacts(raw)


# -- the routes -----------------------------------------------------------------------------------


async def test_an_old_canvas_address_finds_its_artifact_and_assets_are_read_from_the_app(settings: Settings, config: RuntimeConfig, db: Database, manager: SessionManager) -> None:
    from daedalus.extensions.api import build_app

    chat = (await manager.create_session("Chat")).session.id
    store = store_for(manager)
    made = await store.create("whiteboard", "Board", Scope("chat", chat))
    asset = await store.add_asset(made["id"], b"<svg xmlns='http://www.w3.org/2000/svg'><script>x</script></svg>", "pic.svg")
    await db.execute("INSERT INTO artifact_canvas_links(canvas_id, artifact_id) VALUES ('0123abcd', ?)", (made["id"],))
    api = build_app(_app(settings, config, db, manager), "tok")  # type: ignore[arg-type]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="http://app.test") as client:
        assert (await client.get("/api/canvas-links/0123abcd")).status_code == 401
        found = await client.get("/api/canvas-links/0123abcd", headers=HEADERS)
        assert found.json() == {"id": made["id"], "link": f"/app/artifacts/{made['id']}"}
        assert (await client.get("/api/canvas-links/ffff", headers=HEADERS)).status_code == 404
        listed = (await client.get(f"/api/artifacts/{made['id']}/assets", headers=HEADERS)).json()["assets"]
        assert [(item["id"], item["name"], item["url"]) for item in listed] == [(asset["id"], "pic.svg", f"_blob/{asset['id']}")]
        raw = await client.get(f"/api/artifacts/{made['id']}/assets/{asset['id']}", headers=HEADERS)
        assert raw.status_code == 200 and "sandbox" in raw.headers["content-security-policy"], "an SVG read on the app's origin runs nothing"
        assert (await client.get(f"/api/artifacts/{made['id']}/assets/nope", headers=HEADERS)).status_code == 404
        await store.delete(made["id"])
        assert (await client.get("/api/canvas-links/0123abcd", headers=HEADERS)).status_code == 404, "a deleted artifact is not where an old link lands"
