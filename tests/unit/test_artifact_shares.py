"""A public link to an artifact: made, changed, revoked and made again by the operator; read by anyone
holding it, its files only under the sandbox policy, and nothing once it is revoked."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx
import pytest

from daedalus.artifacts import canvas
from daedalus.config import RuntimeConfig, Settings
from daedalus.host.events import EventFilter
from daedalus.host.session_runner import SessionManager
from daedalus.stores.artifacts import store_for
from daedalus.stores.database import Database
from daedalus.stores.notes import Scope
from tests.unit.test_projects import HEADERS, _app


@pytest.fixture
async def manager(settings: Settings, config: RuntimeConfig, db: Database) -> Any:
    manager = SessionManager(settings, config, db=db)
    await manager.start()
    yield manager
    await manager.close()


async def test_a_shared_artifact_is_read_by_link_in_its_sandbox_and_not_after_a_revoke(
    settings: Settings, config: RuntimeConfig, db: Database, manager: SessionManager, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from daedalus.extensions.api import build_app

    built = tmp_path / "repo"
    (built / "miniapp" / "dist").mkdir(parents=True)
    monkeypatch.setattr(settings, "bot_repo_dir", built)
    chat = (await manager.create_session("Chat")).session.id
    store = store_for(manager)
    made = await store.create("design", "Shop", Scope("chat", chat))
    doc = {**canvas.empty("Shop"), "boards": {"Main.html": {"x": 0, "y": 0, "w": 400, "h": 300, "page": "p1"}}}
    await store.publish_files(made["id"], 0, {canvas.INDEX: canvas.encode(doc), "Main.html": b"<!doctype html><p>one</p>"}, author="agent")
    asset = await store.add_asset(made["id"], b"\x89PNG", "logo.png")
    api = build_app(_app(settings, config, db, manager), "tok")  # type: ignore[arg-type]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="http://app.test") as client:
        base = f"/api/artifacts/{made['id']}/share"
        assert (await client.post(base)).status_code == 401, "only the operator makes a link"
        assert (await client.get(base, headers=HEADERS)).json() is None
        async with manager.bus.subscribe(EventFilter(types=("artifact.changed",))) as subscription:
            link = (await client.post(base, headers=HEADERS, json={})).json()
            event = await asyncio.wait_for(subscription.__anext__(), 2)
        assert event.payload["change"] == "shared" and event.payload["shared"] is True
        token = link["token"]
        assert len(token) >= 32 and link["url_path"] == f"/share/{token}/" and link["version"] is None
        assert (await client.get(base, headers=HEADERS)).json()["token"] == token
        listed = (await client.get("/api/artifacts", params={"session_id": chat}, headers=HEADERS)).json()["artifacts"]
        assert listed[0]["shared"] is True

        # The shell is the app's build; without it the link says so instead of a blank page.
        missing = await client.get(f"/share/{token}/")
        assert missing.status_code == 503 and "share.html" in missing.text and "noindex" in missing.headers["x-robots-tag"]
        (built / "miniapp" / "dist" / "share.html").write_text("<!doctype html><div id=share></div>")
        shell = await client.get(f"/share/{token}/")
        assert shell.status_code == 200 and "id=share" in shell.text and "noindex" in shell.headers["x-robots-tag"]

        meta = (await client.get(f"/share/{token}/meta")).json()
        assert (meta["title"], meta["type"], meta["version"]) == ("Shop", "design", 1)
        assert {file["path"] for file in meta["files"]} == {"canvas.json", "Main.html"} and meta["canvas"]["boards"]["Main.html"]["w"] == 400
        assert meta["assets"][0]["url"] == f"_blob/{asset['id']}"

        page = await client.get(f"/share/{token}/a/Main.html")
        policy = page.headers["content-security-policy"]
        assert page.status_code == 200 and policy.startswith("sandbox allow-scripts") and "allow-same-origin" not in policy
        assert f"script-src http://app.test/share/{token}/a/ 'unsafe-inline'" in policy and "frame-ancestors http://app.test" in policy
        assert page.headers["x-robots-tag"].startswith("noindex") and page.headers["cache-control"] == "no-store"
        assert page.content.startswith(f'<!doctype html><script src="/share/{token}/a/support.js"></script>'.encode()), "the runtime goes first"
        runtime = await client.get(f"/share/{token}/a/support.js")
        assert runtime.status_code == 200 and "sandbox" in runtime.headers["content-security-policy"]
        picture = await client.get(f"/share/{token}/a/_blob/{asset['id']}")
        assert picture.content == b"\x89PNG" and "sandbox" in picture.headers["content-security-policy"]
        assert (await client.get(f"/share/{token}/a/secret.html")).status_code == 404

        # Pinned to version 1, the link keeps its address and shows version 1 after a newer write.
        await store.publish_files(made["id"], 1, {"Main.html": b"<!doctype html><p>two</p>"}, author="operator")
        assert b"two" in (await client.get(f"/share/{token}/a/Main.html")).content, "a link that follows the live version shows the newest"
        pinned = (await client.post(base, headers=HEADERS, json={"version": 1})).json()
        assert pinned["token"] == token and pinned["version"] == 1
        old = await client.get(f"/share/{token}/a/Main.html")
        assert b"one" in old.content and old.headers["cache-control"].startswith("private")
        assert (await client.post(base, headers=HEADERS, json={"version": 9})).status_code == 400

        assert (await client.delete(base, headers=HEADERS)).json() == {"revoked": True}
        for path in ("", "meta", "a/Main.html", "a/support.js"):
            gone = await client.get(f"/share/{token}/{path}")
            assert gone.status_code == 404 and "noindex" in gone.headers["x-robots-tag"], path
        assert (await client.get(base, headers=HEADERS)).json() is None
        assert (await client.delete(base, headers=HEADERS)).json() == {"revoked": False}
        again = (await client.post(base, headers=HEADERS)).json()
        assert again["token"] != token, "a link made after a revoke is a new address"
        assert (await client.get(f"/share/{again['token']}/meta")).status_code == 200
        assert (await client.get("/share/short/meta")).status_code == 404

        await store.delete(made["id"])
        assert (await client.get(f"/share/{again['token']}/meta")).status_code == 404, "an artifact in the trash is shown to nobody"
