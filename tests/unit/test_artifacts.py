"""Artifacts: the store's versions and its per-file conflict rule, the type rules, the routes the app
calls, the door that serves an artifact in its sandbox, and the agent's tools."""

from __future__ import annotations

import asyncio
import base64
import json
import re
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from protocore.contracts.tools import ToolContext

from daedalus.artifacts import serving
from daedalus.artifacts import types as artifact_types
from daedalus.config import RuntimeConfig, Settings
from daedalus.host.events import EventFilter
from daedalus.host.session_runner import SessionManager
from daedalus.stores.artifacts import ArtifactError, ArtifactStore, Conflict, EditFailed, NotFound, store_for
from daedalus.stores.database import Database
from daedalus.stores.notes import Scope
from daedalus.tools import artifacts as artifact_tools
from tests.unit.test_projects import HEADERS, _app

REPO = Path(__file__).resolve().parents[2]


class Published:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any], dict[str, Any]]] = []

    async def __call__(self, name: str, payload: dict[str, Any], **ids: Any) -> None:
        self.events.append((name, payload, ids))


async def _chat(db: Database, sid: str, project: str = "p") -> None:
    if not await db.fetchone("SELECT 1 FROM projects WHERE id=?", (project,)):
        await db.execute("INSERT INTO projects(id, name, created_at, settings) VALUES (?, ?, 'now', '{}')", (project, project.upper()))
    await db.execute(
        "INSERT INTO sessions(id, tenant_id, title, created_at, last_message_at, metadata, project_id, kind) VALUES (?, 't', ?, 'now', 'now', '{}', ?, 'chat')",
        (sid, f"Chat {sid}", project),
    )


@pytest.fixture
def published() -> Published:
    return Published()


@pytest.fixture
def store(db: Database, published: Published) -> ArtifactStore:
    return ArtifactStore(db, publish=published)


def _skill_block(name: str, language: str) -> str:
    """A code block of a skill, the first of its language: the examples the skills teach are checked
    against the rules the store applies, so a skill that drifts fails here rather than in the agent's
    first write."""
    text = (REPO / "skills" / name / "SKILL.md").read_text(encoding="utf-8")
    found = re.search(rf"```{language}\n(.*?)```", text, re.DOTALL)
    assert found is not None, f"{name} has no {language} example"
    return found.group(1)


# -- the store -------------------------------------------------------------------------------------


async def test_two_writers_on_different_files_both_land_and_the_same_file_is_refused(db: Database, store: ArtifactStore, published: Published) -> None:
    await _chat(db, "c1")
    made = await store.create("page", "Report", Scope("chat", "c1"))
    assert made["version"] == 0 and made["link"] == f"/app/artifacts/{made['id']}" and made["session_id"] == "c1"
    first = await store.publish_files(made["id"], 0, {"index.html": b"<p>one</p>", "style.css": b"p{}"}, author="agent", session_id="c1")
    assert first.changed and first.version["n"] == 1 and [f["path"] for f in first.version["files"]] == ["index.html", "style.css"]
    assert first.version["files"][0]["content_type"] == "text/html" and first.version["session_id"] == "c1"

    # The operator changes the style while the agent, still on version 1, rewrites the page.
    await store.publish_files(made["id"], 1, {"style.css": b"p{color:red}"}, author="operator")
    agent = await store.publish_files(made["id"], 1, {"index.html": b"<p>two</p>"}, author="agent")
    assert agent.version["n"] == 3
    files = {f["path"]: f for f in agent.version["files"]}
    assert (await store.read(made["id"], "style.css"))[0] == b"p{color:red}", "applied on the live version, not on the base"
    assert (await store.read(made["id"], "index.html"))[0] == b"<p>two</p>" and files["style.css"]["size"] == 12

    with pytest.raises(Conflict) as refused:
        await store.publish_files(made["id"], 1, {"style.css": b"p{}", "new.js": b"1"}, author="agent")
    assert refused.value.files == ["style.css"] and refused.value.live_version == 3
    assert (await store.require(made["id"]))["version"] == 3, "a refused write leaves nothing behind"
    # A file absent in the base and added since counts as changed too.
    await store.publish_files(made["id"], 3, {"data.json": b"{}"}, author="operator")
    with pytest.raises(Conflict, match="data.json"):
        await store.publish_files(made["id"], 3, {"data.json": b"[]"}, author="agent")
    with pytest.raises(ArtifactError, match="not a version"):
        await store.publish_files(made["id"], 9, {"x.txt": b""}, author="agent")

    changed = [payload for name, payload, _ in published.events if name == "artifact.changed" and payload["change"] == "updated"]
    assert changed[0] == {"id": made["id"], "version": 1, "author": "agent", "paths": ["index.html", "style.css"], "change": "updated", "scope": "chat", "scope_id": "c1", "shared": False}
    assert [payload["author"] for payload in changed] == ["agent", "operator", "agent", "operator"]


async def test_a_write_that_changes_nothing_makes_no_version_and_removal_is_null(db: Database, store: ArtifactStore, published: Published) -> None:
    await _chat(db, "c1")
    made = await store.create("page", "Page", Scope("chat", "c1"))
    await store.publish_files(made["id"], 0, {"index.html": b"<p>x</p>", "old.css": b""}, author="agent")
    before = len(published.events)
    same = await store.publish_files(made["id"], 1, {"index.html": b"<p>x</p>", "ghost.css": None}, author="agent")
    assert not same.changed and same.version["n"] == 1 and len(published.events) == before
    assert not (await store.edit(made["id"], 1, "index.html", [{"old": "x", "new": "x"}], author="agent")).changed
    gone = await store.publish_files(made["id"], 1, {"old.css": None}, author="operator")
    assert gone.changed and gone.paths == ["old.css"] and [f["path"] for f in gone.version["files"]] == ["index.html"]
    assert (await store.version(made["id"], 0)) == {"n": 0, "author": None, "label": None, "session_id": None, "created_at": made["created_at"], "files": []}
    assert [v["n"] for v in await store.versions(made["id"])] == [2, 1] and "files" not in (await store.versions(made["id"]))[0]


async def test_an_edit_needs_each_old_text_once_and_the_file_unchanged_since_its_base(db: Database, store: ArtifactStore) -> None:
    await _chat(db, "c1")
    made = await store.create("page", "Page", Scope("chat", "c1"))
    await store.publish_files(made["id"], 0, {"index.html": b"<h1>Hi</h1><p>aaa</p>", "a.css": b""}, author="agent")
    done = await store.edit(made["id"], 1, "index.html", [{"old": "Hi", "new": "Привет"}, {"old": "Привет</h1>", "new": "Привет!</h1>"}], author="agent")
    assert done.version["n"] == 2 and (await store.read(made["id"], "index.html"))[0].decode() == "<h1>Привет!</h1><p>aaa</p>"
    with pytest.raises(EditFailed) as missing:
        await store.edit(made["id"], 2, "index.html", [{"old": "Привет", "new": "Hey"}, {"old": "nowhere", "new": ""}], author="agent")
    assert (missing.value.index, missing.value.reason) == (1, "not_found")
    with pytest.raises(EditFailed) as overlapping:
        await store.edit(made["id"], 2, "index.html", [{"old": "aa", "new": "b"}], author="agent")
    assert overlapping.value.reason == "ambiguous", "two overlapping places are still two"
    with pytest.raises(EditFailed, match="ambiguous"):
        await store.edit(made["id"], 2, "index.html", [{"old": "", "new": "x"}], author="agent")
    assert (await store.require(made["id"]))["version"] == 2, "a failed edit applies none of its edits"

    await store.publish_files(made["id"], 2, {"a.css": b"x"}, author="operator")
    assert (await store.edit(made["id"], 2, "index.html", [{"old": "aaa", "new": "b"}], author="agent")).version["n"] == 4, "another file changed: still lands"
    with pytest.raises(Conflict, match="index.html"):
        await store.edit(made["id"], 2, "index.html", [{"old": "b", "new": "c"}], author="agent")
    with pytest.raises(NotFound):
        await store.edit(made["id"], 4, "missing.html", [{"old": "a", "new": "b"}], author="agent")
    await store.publish_files(made["id"], 4, {"logo.png": b"\x89PNG\xff\xfe"}, author="agent")
    with pytest.raises(ArtifactError, match="not UTF-8"):
        await store.edit(made["id"], 5, "logo.png", [{"old": "PNG", "new": "x"}], author="agent")


async def test_restore_is_a_new_version_and_blobs_are_shared_and_collected(db: Database, store: ArtifactStore) -> None:
    await _chat(db, "c1")
    one = await store.create("page", "One", Scope("chat", "c1"))
    two = await store.create("page", "Two", Scope("chat", "c1"))
    big = b"x" * 5000
    await store.publish_files(one["id"], 0, {"index.html": b"<p>v1</p>", "lib.js": big}, author="agent")
    await store.publish_files(one["id"], 1, {"index.html": b"<p>v2</p>"}, author="agent")
    await store.publish_files(two["id"], 0, {"vendor/lib.js": big}, author="agent")
    shared = await db.fetchone("SELECT COUNT(*) AS n FROM artifact_blobs WHERE size=5000")
    assert shared["n"] == 1, "the same bytes are stored once across versions and artifacts"

    restored = await store.restore(one["id"], 1)
    assert restored.version["n"] == 3 and restored.version["author"] == "operator" and restored.version["label"] == "restored version 1"
    assert (await store.read(one["id"], "index.html"))[0] == b"<p>v1</p>" and restored.paths == ["index.html"]
    assert not (await store.restore(one["id"], 3)).changed
    with pytest.raises(NotFound):
        await store.restore(one["id"], 42)

    asset = await store.add_asset(one["id"], b"<svg/>", "logo.svg")
    assert asset["url"] == f"_blob/{asset['id']}" and asset["content_type"] == "image/svg+xml"
    assert await store.asset(one["id"], asset["id"]) == (b"<svg/>", "image/svg+xml")
    assert await store.asset(two["id"], asset["id"]) is None, "an asset is served under its own artifact only"

    await store.delete(one["id"])
    assert await store.get(one["id"]) is None and [a["id"] for a in await store.list(session_id="c1")] == [two["id"]]
    await store.purge(before="9999")
    assert await db.fetchone("SELECT 1 FROM artifacts WHERE id=?", (one["id"],)) is None
    sizes = sorted(row["size"] for row in await db.fetchall("SELECT size FROM artifact_blobs"))
    assert sizes == [5000], "the deleted artifact's own bytes and asset are collected; the shared library stays"


@pytest.mark.parametrize("path", ["../x.html", ".env", "/abs.html", "a//b.html", "a/../b", "_blob/x.png", "js/support.js", "sp ace.html", "x" * 201])
async def test_a_path_outside_the_rules_is_refused(db: Database, store: ArtifactStore, path: str) -> None:
    await _chat(db, "c1")
    made = await store.create("page", "Page", Scope("chat", "c1"))
    with pytest.raises(ArtifactError):
        await store.publish_files(made["id"], 0, {path: b"x"}, author="agent")


async def test_scopes_list_and_the_type_and_title_are_checked(db: Database, store: ArtifactStore) -> None:
    await _chat(db, "c1", project="firm")
    await _chat(db, "c2", project="firm")
    mine = await store.create("page", "Mine", Scope("chat", "c1"))
    theirs = await store.create("design", "Shared", Scope("project", "firm"))
    other = await store.create("page", "Other", Scope("chat", "c2"))
    assert {a["id"] for a in await store.list(session_id="c1")} == {mine["id"], theirs["id"]}
    assert [a["id"] for a in await store.list(project_id="firm")] == [theirs["id"]]
    assert {a["id"] for a in await store.list()} == {mine["id"], theirs["id"], other["id"]}
    with pytest.raises(ArtifactError, match="type"):
        await store.create("deck", "No", Scope("chat", "c1"))
    with pytest.raises(ArtifactError, match="title"):
        await store.create("page", "   ", Scope("chat", "c1"))
    with pytest.raises(NotFound):
        await store.create("page", "Nowhere", Scope("chat", "ghost"))
    assert (await store.rename(mine["id"], "  Renamed   page "))["title"] == "Renamed page"
    # A chat deleted takes its artifacts with it; their bytes go at the next purge.
    await store.publish_files(other["id"], 0, {"index.html": b"<p>gone soon</p>"}, author="agent")
    await db.execute("DELETE FROM sessions WHERE id='c2'")
    await store.purge()
    assert await db.fetchone("SELECT 1 FROM artifact_blobs WHERE size=16") is None


# -- the type rules --------------------------------------------------------------------------------


def test_the_design_skills_own_example_passes_every_rule_without_a_warning() -> None:
    index, html = json.loads(_skill_block("artifact-design", "json")), _skill_block("artifact-design", "html")
    assert artifact_types.check_index(json.dumps(index).encode()) == index
    paths = {"canvas.json", *index["boards"]}
    assert artifact_types.check("design", paths, {"canvas.json": json.dumps(index).encode(), "Cart.html": html.encode()}) == []
    page = _skill_block("artifact-page", "html")
    assert artifact_types.check("page", {"index.html"}, {"index.html": page.encode()}) == []


@pytest.mark.parametrize(("index", "words"), [
    ([], "JSON object"),
    ({"boards": {}}, "v is 2"),
    ({"v": 2, "boards": {"A.html": {"x": 0, "y": 0, "w": 20, "h": 100}}}, "40 to 8000"),
    ({"v": 2, "boards": {"A.png": {"x": 0, "y": 0, "w": 100, "h": 100}}}, ".html"),
    ({"v": 2, "boards": {"A.html": {"x": "0", "y": 0, "w": 100, "h": 100}}}, "x is a number"),
    ({"v": 2, "boards": {}, "order": ["Ghost.html"]}, "order"),
    ({"v": 2, "launch": {"view": "focused"}}, "launch.file"),
    ({"v": 2, "elements": {"n": {"type": "sticky", "x": 0, "y": 0, "style": {"fill": "neon"}}}}, "fill"),
    ({"v": 2, "elements": {"n": {"type": "sticky", "x": 0}}}, "y is a number"),
])
def test_a_broken_design_index_is_refused_in_words(index: Any, words: str) -> None:
    with pytest.raises(artifact_types.TypeRuleError, match=words):
        artifact_types.check("design", {"canvas.json"}, {"canvas.json": json.dumps(index).encode()})


def test_warnings_name_what_the_canvas_cannot_do() -> None:
    board = b'<html><head><script src="https://unpkg.com/x.js"></script><link href="https://fonts.googleapis.com/css2?family=Inter" rel="stylesheet"></head><body><iframe src="x"></iframe></body></html>'
    index = json.dumps({"v": 2, "boards": {"A.html": {"x": 0, "y": 0, "w": 390, "h": 844}, "B.html": {"x": 470, "y": 0, "w": 390, "h": 844}}}).encode()
    warnings = artifact_types.check("design", {"canvas.json", "A.html"}, {"canvas.json": index, "A.html": board})
    text = "\n".join(warnings)
    assert "B.html" in text and "support.js" in text and "<iframe>" in text and "unpkg.com" in text and "googleapis" not in text
    tweaks = b'<head><script src="./support.js"></script><script type="application/json" id="tweaks">{"accent": {"editor": "paint"}}</script></head>'
    assert "tweak 'accent'" in "\n".join(artifact_types.check("design", {"A.html"}, {"A.html": tweaks}))
    assert artifact_types.check("page", {"style.css"}, {"style.css": b"p{}"}) == ["there is no index.html yet; the viewer opens index.html"]
    assert artifact_types.check("page", {"index.html"}, {"index.html": b'<a href="https://example.com">a plain link is fine</a>'}) == []


async def test_a_broken_index_refuses_the_write_and_a_restore_skips_the_rules(db: Database, store: ArtifactStore) -> None:
    await _chat(db, "c1")
    made = await store.create("design", "Flows", Scope("chat", "c1"))
    with pytest.raises(ArtifactError, match="canvas.json"):
        await store.publish_files(made["id"], 0, {"canvas.json": b"{not json"}, author="agent")
    written = await store.publish_files(made["id"], 0, {"canvas.json": b'{"v":2,"boards":{"A.html":{"x":0,"y":0,"w":390,"h":844}}}'}, author="agent")
    assert written.changed and "A.html" in written.warnings[0]


def test_the_guide_is_the_skill_without_its_front_matter() -> None:
    guide = artifact_types.guide("design", REPO / "skills")
    assert guide.startswith("# Design artifacts") and "canvas.json" in guide and "requires:" not in guide
    assert artifact_types.guide("deck", REPO / "skills") == ""


# -- the routes and the door -----------------------------------------------------------------------


@pytest.fixture
async def manager(settings: Settings, config: RuntimeConfig, db: Database) -> Any:
    manager = SessionManager(settings, config, db=db)
    await manager.start()
    yield manager
    await manager.close()


def _clients(settings: Settings, config: RuntimeConfig, db: Database, manager: SessionManager) -> tuple[httpx.AsyncClient, httpx.AsyncClient]:
    from daedalus.extensions.api import build_app
    from daedalus.extensions.api_services_door import ServicesDoor

    api = build_app(_app(settings, config, db, manager), "tok")  # type: ignore[arg-type]
    app_client = httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="http://app.test")
    door_client = httpx.AsyncClient(transport=httpx.ASGITransport(app=ServicesDoor(api)), base_url="http://door.test:8766")
    return app_client, door_client


async def test_the_routes_answer_the_shapes_the_app_builds_against(settings: Settings, config: RuntimeConfig, db: Database, manager: SessionManager) -> None:
    chat = (await manager.create_session("Chat")).session.id
    app_client, door_client = _clients(settings, config, db, manager)
    async with app_client, door_client:
        assert (await app_client.get("/api/artifacts")).status_code == 401
        assert (await app_client.post("/api/artifacts", headers=HEADERS, json={"type": "page", "title": "x"})).status_code == 400
        made = await app_client.post("/api/artifacts", headers=HEADERS, json={"type": "page", "title": "Report", "session_id": chat})
        assert made.status_code == 200, made.text
        artifact = made.json()
        assert set(artifact) == {"id", "type", "title", "session_id", "project_id", "version", "created_at", "updated_at", "link", "shared"}
        aid = artifact["id"]
        assert (await app_client.get(f"/api/artifacts?session_id={chat}", headers=HEADERS)).json()["artifacts"][0]["id"] == aid
        empty = (await app_client.get(f"/api/artifacts/{aid}", headers=HEADERS)).json()
        assert empty["artifact"]["version"] == 0 and empty["version"]["n"] == 0 and empty["version"]["files"] == []

        published = await app_client.post(f"/api/artifacts/{aid}/publish", headers=HEADERS, json={"base_version": 0, "files": {"index.html": "<p>hi</p>"}, "label": "first"})
        assert published.status_code == 200, published.text
        version = published.json()["version"]
        assert version["n"] == 1 and version["author"] == "operator" and version["label"] == "first"
        assert version["files"] == [{"path": "index.html", "sha256": version["files"][0]["sha256"], "size": 9, "content_type": "text/html"}]
        binary = await app_client.post(f"/api/artifacts/{aid}/publish", headers=HEADERS, json={"base_version": 1, "encoding": "base64", "files": {"pic.png": base64.b64encode(b"\x89PNG").decode()}})
        assert binary.status_code == 200 and binary.json()["version"]["n"] == 2
        assert (await app_client.post(f"/api/artifacts/{aid}/publish", headers=HEADERS, json={"base_version": 2, "encoding": "base64", "files": {"x.png": "!!"}})).status_code == 400

        clash = await app_client.post(f"/api/artifacts/{aid}/publish", headers=HEADERS, json={"base_version": 0, "files": {"index.html": "<p>mine</p>"}})
        assert clash.status_code == 409
        assert {key: clash.json()[key] for key in ("error", "live_version", "files")} == {"error": "conflict", "live_version": 2, "files": ["index.html"]}
        miss = await app_client.post(f"/api/artifacts/{aid}/edit", headers=HEADERS, json={"base_version": 2, "path": "index.html", "edits": [{"old": "hi", "new": "hey"}, {"old": "zzz", "new": ""}]})
        assert miss.status_code == 422 and {key: miss.json()[key] for key in ("error", "index", "reason")} == {"error": "edit", "index": 1, "reason": "not_found"}
        stale = await app_client.post(f"/api/artifacts/{aid}/edit", headers=HEADERS, json={"base_version": 0, "path": "index.html", "edits": [{"old": "hi", "new": "hey"}]})
        assert stale.status_code == 409 and stale.json()["error"] == "conflict"
        edited = await app_client.post(f"/api/artifacts/{aid}/edit", headers=HEADERS, json={"base_version": 2, "path": "index.html", "edits": [{"old": "hi", "new": "hey"}]})
        assert edited.status_code == 200 and edited.json()["version"]["n"] == 3

        raw = await app_client.get(f"/api/artifacts/{aid}/file/index.html", headers=HEADERS)
        assert raw.text == "<p>hey</p>" and raw.headers["content-type"].startswith("text/html")
        assert "sandbox" in raw.headers["content-security-policy"], "an active document is inert on the app's origin"
        assert (await app_client.get(f"/api/artifacts/{aid}/file/index.html?version=1", headers=HEADERS)).text == "<p>hi</p>"
        assert (await app_client.get(f"/api/artifacts/{aid}/file/pic.png", headers=HEADERS)).content == b"\x89PNG"
        assert (await app_client.get(f"/api/artifacts/{aid}/file/nope.html", headers=HEADERS)).status_code == 404

        restored = await app_client.post(f"/api/artifacts/{aid}/restore", headers=HEADERS, json={"version": 1})
        assert restored.status_code == 200 and restored.json()["version"]["n"] == 4
        versions = (await app_client.get(f"/api/artifacts/{aid}/versions", headers=HEADERS)).json()["versions"]
        assert [v["n"] for v in versions] == [4, 3, 2, 1] and "files" not in versions[0]
        at_two = (await app_client.get(f"/api/artifacts/{aid}?version=2", headers=HEADERS)).json()["version"]
        assert [f["path"] for f in at_two["files"]] == ["index.html", "pic.png"]
        assert (await app_client.get(f"/api/artifacts/{aid}?version=9", headers=HEADERS)).status_code == 404

        uploaded = await app_client.post(f"/api/artifacts/{aid}/assets", headers=HEADERS, files={"file": ("logo.svg", b"<svg xmlns='http://www.w3.org/2000/svg'/>", "image/svg+xml")})
        assert uploaded.status_code == 200 and set(uploaded.json()) >= {"id", "url", "content_type", "name"} and uploaded.json()["url"].startswith("_blob/")
        renamed = await app_client.patch(f"/api/artifacts/{aid}", headers=HEADERS, json={"title": "Final report"})
        assert renamed.json()["title"] == "Final report"
        assert (await app_client.delete(f"/api/artifacts/{aid}", headers=HEADERS)).json() == {"ok": True}
        assert (await app_client.get(f"/api/artifacts/{aid}", headers=HEADERS)).status_code == 404


async def test_the_door_serves_an_artifact_in_its_sandbox_and_nowhere_else(settings: Settings, config: RuntimeConfig, db: Database, manager: SessionManager) -> None:
    chat = (await manager.create_session("Chat")).session.id
    store = store_for(manager)
    made = await store.create("design", "Flows", Scope("chat", chat))
    aid = made["id"]
    board = '<!doctype html><html><head><script src="./support.js"></script></head><body><p>Board one</p></body></html>'
    await store.publish_files(aid, 0, {"Main.html": board.encode(), "screens/Plain.html": b"<!doctype html><p>no runtime</p>", "data.json": b"{}"}, author="agent")
    asset = await store.add_asset(aid, b"\x89PNG", "logo.png")
    app_client, door_client = _clients(settings, config, db, manager)
    async with app_client, door_client:
        settings.services_door_port = 0
        needs = await app_client.get(f"/api/artifacts/{aid}/frame", headers=HEADERS)
        assert needs.status_code == 409 and needs.json()["error"] == "needs_door"
        settings.services_door_port = 8766
        settings.services_public_url = "http://door.test:8766"
        frame = await app_client.get(f"/api/artifacts/{aid}/frame", headers={**HEADERS, "Origin": "http://app.test"})
        assert frame.status_code == 200, frame.text
        base = frame.json()["base"]
        assert base.startswith("http://door.test:8766/a/") and base.endswith("/") and frame.json()["expires_at"] > time.time()
        prefix = base.removeprefix("http://door.test:8766")
        assert (await app_client.get(prefix + "Main.html")).status_code == 404, "never on the app's own origin"

        page = await door_client.get(prefix + "Main.html")
        assert page.status_code == 200 and page.text == board, "a board that loads the runtime is served byte for byte"
        csp = page.headers["content-security-policy"]
        assert "sandbox allow-scripts allow-forms allow-popups allow-popups-to-escape-sandbox" in csp and "allow-same-origin" not in csp
        assert "frame-ancestors http://app.test" in csp and f"script-src http://door.test:8766{prefix} 'unsafe-inline'" in csp
        assert "https://fonts.googleapis.com" in csp and "https://fonts.gstatic.com" in csp and f"connect-src http://door.test:8766{prefix}" in csp
        assert page.headers["x-content-type-options"] == "nosniff" and page.headers["cache-control"] == "no-store"

        plain = await door_client.get(prefix + "screens/Plain.html")
        assert plain.text.startswith(f'<!doctype html><script src="{prefix}support.js"></script>'), "a page without the runtime gets it after the doctype"
        runtime = await door_client.get(prefix + "screens/support.js")
        assert runtime.status_code == 200 and runtime.headers["content-type"].startswith("text/javascript") and b"dae: 1" in runtime.content
        assert (await door_client.get(prefix + asset["url"])).content == b"\x89PNG"
        assert (await door_client.get(prefix + "_blob/nope")).status_code == 404
        assert (await door_client.get(prefix + "missing.html")).status_code == 404
        assert (await door_client.head(prefix + "Main.html")).content == b""
        assert (await door_client.get(prefix.rstrip("/"))).status_code in (307, 308)

        # A pinned version keeps showing that version; the live address follows every write.
        pinned = (await app_client.get(f"/api/artifacts/{aid}/frame?version=1", headers=HEADERS)).json()["base"].removeprefix("http://door.test:8766")
        await store.publish_files(aid, 1, {"data.json": b'{"v": 2}'}, author="operator")
        assert (await door_client.get(prefix + "data.json")).content == b'{"v": 2}'
        assert (await door_client.get(pinned + "data.json")).content == b"{}"
        assert "max-age" in (await door_client.get(pinned + "data.json")).headers["cache-control"]

        token = prefix.split("/")[2]
        forged = token[:-3] + ("AAA" if not token.endswith("AAA") else "BBB")
        assert (await door_client.get(f"/a/{forged}/Main.html")).status_code == 410
        signer = serving.signer_for(manager)
        old = await signer.sign(serving.Address(aid, None, int(time.time()) - 5, "http://app.test"))
        assert (await door_client.get(f"/a/{old}/Main.html")).status_code == 410, "an expired address answers nothing"
        assert (await door_client.get(prefix + "Main.html", headers={"Host": "door.test;script-src *"})).status_code == 400
        await store.delete(aid)
        assert (await door_client.get(prefix + "Main.html")).status_code == 410, "a deleted artifact stops answering at once"


def test_the_runtime_speaks_the_bridge_envelope() -> None:
    script = serving.runtime().decode()
    for word in ('type: "ready"', 'type: "error"', '"tweaks"', '"mode"', "dae: 1", "unhandledrejection", "console.error", 'getElementById("tweaks")'):
        assert word in script, word
    assert "event.source !== parent" in script, "only the frame's own parent is listened to"


def test_injection_goes_after_the_doctype_past_comments() -> None:
    assert serving.inject(b"<!-- c --><!DOCTYPE html><p>", "T") == b'<!-- c --><!DOCTYPE html><script src="/a/T/support.js"></script><p>'
    assert serving.inject(b"<p>bare</p>", "T") == b'<script src="/a/T/support.js"></script><p>bare</p>'
    assert serving.inject(b'<head><script src="support.js"></script>', "T") == b'<head><script src="support.js"></script>'


# -- the agent's tools -----------------------------------------------------------------------------


class FakeFS:
    remote = False

    async def is_file(self, path: Path) -> bool:
        return Path(path).is_file()

    async def read_bytes(self, path: Path, limit: int | None = None) -> bytes:
        return Path(path).read_bytes()


async def test_the_agent_creates_reads_writes_and_edits_beside_the_operator(
    settings: Settings, config: RuntimeConfig, db: Database, manager: SessionManager, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    member = (await manager.create_session("Member")).session.id
    stranger = (await manager.create_session("Stranger")).session.id
    foreign = await store_for(manager).create("page", "Not yours", Scope("chat", stranger))
    workspace = tmp_path / "ws"
    (workspace / "dist").mkdir(parents=True)
    (workspace / "dist" / "lib.js").write_bytes(b"export const x = 1;")
    (workspace / "logo.png").write_bytes(b"\x89PNG\r\n")
    services = SimpleNamespace(
        max_tool_output_chars=60_000, extra={"manager": manager}, workspace_dir=workspace, resolve=lambda path: workspace / path,
        fs=FakeFS(), is_protected=lambda _: False, session_id=member,
    )
    monkeypatch.setattr("daedalus.tools._common.services_for", lambda _: services)
    monkeypatch.setattr(artifact_tools, "services_for", lambda _: services)
    context = ToolContext(tenant_id="operator", run_id="run", session_id=member, metadata={"tool_call_id": "call-1"})

    async def call(tool: Any, **arguments: Any) -> Any:
        return await tool().invoke(context, arguments)

    async with manager.bus.subscribe(EventFilter(types=("artifact.changed",))) as subscription:
        made = await call(artifact_tools.artifact_create, type="design", title="Checkout")
        assert not made.is_error, made.content
        event = await asyncio.wait_for(subscription.__anext__(), 2)
    assert event.payload["author"] == "agent" and event.payload["change"] == "created" and event.session_id == member
    aid = made.metadata["artifact_id"]
    assert f"/app/artifacts/{aid}" in made.content and "# Design artifacts" in made.content and "support.js" in made.content
    assert (await call(artifact_tools.artifact_create, type="page", title="x", scope="project")).is_error, "a plain chat has no project scope"
    assert (await call(artifact_tools.artifact_create, type="deck", title="x")).is_error

    index = json.dumps({"v": 2, "boards": {"Cart.html": {"x": 0, "y": 0, "w": 390, "h": 844}}, "order": ["Cart.html"]})
    wrote = await call(artifact_tools.artifact_write, id=aid, base_version=0, files={"canvas.json": index, "Cart.html": "<html><head></head><body><p>Cart</p></body></html>"},
                       from_workspace={"vendor/lib.js": "dist/lib.js"})
    assert not wrote.is_error, wrote.content
    assert "saved version 1" in wrote.content and "warnings" in wrote.content and "support.js" in wrote.content
    assert (await store_for(manager).read(aid, "vendor/lib.js"))[0] == b"export const x = 1;"
    assert (await store_for(manager).version(aid))["session_id"] == member

    listed = await call(artifact_tools.artifact_list)
    assert aid in listed.content and "Not yours" not in listed.content
    read = await call(artifact_tools.artifact_read, id=aid, paths=["Cart.html", "missing.css"])
    assert "version 1 (live)" in read.content and "Cart.html  " in read.content and "     1\t<html>" in read.content and "missing.css: no such file" in read.content
    assert (await call(artifact_tools.artifact_read, id=foreign["id"])).is_error

    # The operator moves the board; the agent, still on version 1, changes the artboard and lands.
    await store_for(manager).publish_files(aid, 1, {"canvas.json": index.replace('"x": 0', '"x": 80').encode()}, author="operator")
    edited = await call(artifact_tools.artifact_edit, id=aid, base_version=1, path="Cart.html", edits=[{"old": "<head>", "new": '<head><script src="./support.js"></script>'}])
    assert not edited.is_error and "saved version 3" in edited.content and "warnings" not in edited.content
    refused = await call(artifact_tools.artifact_write, id=aid, base_version=1, files={"canvas.json": index})
    assert refused.is_error and "canvas.json changed after version 1" in refused.content and "base_version=3" in refused.content
    missed = await call(artifact_tools.artifact_edit, id=aid, base_version=3, path="Cart.html", edits=[{"old": "Basket", "new": "Cart"}])
    assert missed.is_error and "is not in the file" in missed.content
    same = await call(artifact_tools.artifact_write, id=aid, base_version=3, files={"vendor/lib.js": "export const x = 1;"})
    assert "nothing changed" in same.content

    uploaded = await call(artifact_tools.artifact_upload, id=aid, workspace_path="logo.png")
    assert not uploaded.is_error and uploaded.metadata["url"].startswith("_blob/")
    assert (await call(artifact_tools.artifact_upload, id=aid, workspace_path="nope.png")).is_error
    assets = await call(artifact_tools.artifact_read, id=aid)
    assert "logo.png" in assets.content and "_blob/" in assets.content
