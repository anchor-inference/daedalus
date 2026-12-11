"""The app tells the operator about a newer desktop launcher, and echoes the launcher's boot id.

The launcher reports what it found in its own status (``desktop/release.go``); the app reads that
through the launcher bridge and posts one entry per release to its notification centre. The boot
id is how the launcher tells this process's answer from one by a stack a crashed launcher left on
the same port (``desktop/ready.go``).
"""

from __future__ import annotations

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from daedalus.config import RuntimeConfig, Settings
from daedalus.extensions import EXTENSIONS, launcher_updates
from daedalus.extensions.api import build_app
from daedalus.host import launcher_bridge
from daedalus.host.session_runner import SessionManager
from daedalus.stores.database import Database
from tests.support.notifications import RecordingNotifications


class _Launcher:
    """A launcher's loopback page answering /api/status with whatever the test sets."""

    def __init__(self) -> None:
        self.status: dict[str, Any] = {}
        self.actions: list[str] = []
        # What an action does to the status, and the refusal a test wants for one (code, text).
        self.effects: dict[str, dict[str, Any]] = {}
        self.refusals: dict[str, tuple[int, str]] = {}
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 — the stdlib's name
                body = json.dumps(outer.status).encode()
                self.send_response(200 if self.path == "/api/status" else 404)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:  # noqa: N802
                action = self.path.removeprefix("/api/action/")
                if self.headers.get("X-Daedalus-Desktop") != "t":
                    self.send_response(403)
                    self.end_headers()
                    return
                outer.actions.append(action)
                if action in outer.refusals:
                    code, text = outer.refusals[action]
                    self.send_response(code)
                    self.end_headers()
                    self.wfile.write(text.encode())
                    return
                outer.status.update(outer.effects.get(action, {}))
                self.send_response(202)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"job": ""}')

            def log_message(self, *args: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()


@pytest.fixture
def launcher(tmp_path: Path) -> Any:
    fake = _Launcher()
    state = tmp_path / "data" / "state"
    state.mkdir(parents=True)
    (tmp_path / "data" / "launcher.json").write_text(json.dumps({"port": fake.port, "token": "t", "pid": os.getpid()}))
    yield SimpleNamespace(fake=fake, state=state)
    fake.close()


def _app(state: Path) -> Any:
    return SimpleNamespace(settings=SimpleNamespace(state_dir=state), notifications=RecordingNotifications())


async def test_a_newer_launcher_is_announced_once_with_the_command(launcher: Any) -> None:
    app = _app(launcher.state)
    command = "'/home/someone/Daedalus/daedalus-desktop' upgrade --data '/home/someone/Daedalus/data'"
    launcher.fake.status = {"busy": "", "upgrade": {"from": "desktop-v0.12.0", "to": "desktop-v0.13.0", "url": "https://example.invalid/notes", "command": command}}
    assert await launcher_updates.check_once(app) is not None
    [draft] = app.notifications.drafts
    assert draft.category == "system" and draft.kind == "launcher_upgrade"
    assert draft.title == "Daedalus 0.13.0 is available"
    assert command in draft.body and "0.12.0" in draft.body and "verified backup" in draft.body and "ext4" in draft.body
    # Once per release, across restarts too: the record is in the state directory.
    assert await launcher_updates.check_once(_app(launcher.state)) is None
    assert await launcher_updates.check_once(app) is None
    assert len(app.notifications.drafts) == 1
    launcher.fake.status["upgrade"] = {**launcher.fake.status["upgrade"], "to": "desktop-v0.14.0"}
    assert await launcher_updates.check_once(app) is not None
    assert app.notifications.drafts[-1].title == "Daedalus 0.14.0 is available"


async def test_the_announcement_is_in_the_operators_language(launcher: Any) -> None:
    app = _app(launcher.state)
    app.notifications.locale = "ru-RU"
    launcher.fake.status = {"busy": "", "upgrade": {"from": "desktop-v0.12.0", "to": "desktop-v0.13.0", "command": "daedalus-desktop upgrade"}}
    assert await launcher_updates.check_once(app) is not None
    [draft] = app.notifications.drafts
    assert draft.title == "Вышел Daedalus 0.13.0"
    assert "daedalus-desktop upgrade" in draft.body and "проверенной резервной копией" in draft.body


async def test_nothing_is_announced_without_an_offer_or_a_launcher(launcher: Any, tmp_path: Path) -> None:
    app = _app(launcher.state)
    launcher.fake.status = {"busy": ""}
    assert await launcher_updates.check_once(app) is None
    launcher.fake.status = {"upgrade": {"to": "not-a-release"}}
    assert await launcher_updates.check_once(app) is None
    elsewhere = tmp_path / "other" / "state"
    elsewhere.mkdir(parents=True)
    assert await launcher_updates.check_once(_app(elsewhere)) is None
    assert app.notifications.drafts == []


async def test_in_the_desktop_window_the_announcement_points_at_the_button_not_a_command(launcher: Any) -> None:
    app = _app(launcher.state)
    command = "daedalus-desktop upgrade --data somewhere"
    launcher.fake.status = {"installable": True, "upgrade": {"from": "desktop-v0.15.1", "to": "desktop-v0.15.2", "command": command}}
    assert await launcher_updates.check_once(app) is not None
    [draft] = app.notifications.drafts
    assert command not in draft.body and "Settings → About" in draft.body
    assert draft.link == "/app/settings/about"


async def test_the_about_page_reads_checks_downloads_and_installs_through_the_launcher(launcher: Any) -> None:
    app = _app(launcher.state)
    launcher.fake.status = {"version": "desktop-v0.15.1", "upgrade_checked": "2026-10-02T17:00:00Z", "download": {"state": "idle"}}
    about = await launcher_updates.describe(app)
    # A launcher older than the update channel reports no code, and the app then offers no channel.
    assert about == {"connected": True, "version": "0.15.1", "upgrade": None, "installable": False, "checked_at": "2026-10-02T17:00:00Z", "error": "", "download": {"state": "idle", "done": 0, "total": 0, "error": "", "ready": False}, "native": False, "code": None}

    offer = {"from": "desktop-v0.15.1", "to": "desktop-v0.15.2", "url": "https://example.invalid/notes", "command": "x", "asset": "a.zip"}
    launcher.fake.effects["check-upgrade"] = {"upgrade": offer, "installable": True}
    about = await launcher_updates.check_now(app)
    assert launcher.fake.actions == ["check-upgrade"]
    assert about["upgrade"]["to"] == "desktop-v0.15.2" and about["installable"] is True

    launcher.fake.effects["download"] = {"download": {"state": "running", "done": 10, "total": 100}}
    about = await launcher_updates.download_now(app)
    assert about["download"] == {"state": "running", "done": 10, "total": 100, "error": "", "ready": False}

    await launcher_updates.install_now(app)
    assert launcher.fake.actions[-1] == "upgrade"
    launcher.fake.refusals["upgrade"] = (409, "there is no newer release to install")
    with pytest.raises(launcher_bridge.LauncherBusy, match="no newer release"):
        await launcher_updates.install_now(app)


async def test_a_launcher_from_before_the_button_installs_in_one_step(launcher: Any) -> None:
    # 0.15.1 reports neither its version, whether it can install, nor a download.
    launcher.fake.status = {"upgrade": {"from": "desktop-v0.15.1", "to": "desktop-v0.15.2", "command": "x"}}
    about = await launcher_updates.describe(_app(launcher.state))
    assert about["direct"] is True and about["installable"] is True and about["version"] == "0.15.1"
    launcher.fake.status = {"upgrade": {"from": "desktop-v0.15.1", "to": "desktop-v0.15.2", "package": "appimage"}}
    assert (await launcher_updates.describe(_app(launcher.state)))["installable"] is False


async def test_the_channel_switch_and_the_code_update_go_through_the_launcher(launcher: Any) -> None:
    """Beta: the switch is the launcher's action, its first look at main is in the answer, and the
    Update runs the launcher's own protected update, whose outcome the app reads once it is back."""
    app = _app(launcher.state)
    launcher.fake.status = {"version": "desktop-v1.0.0", "mode": "native", "download": {"state": "idle"},
                            "code": {"channel": "stable", "update": {"state": "idle"}}}
    about = await launcher_updates.describe(app)
    assert about["native"] is True
    assert about["code"] == {"channel": "stable", "current": None, "offer": None, "checked_at": "", "error": "", "update": {"state": "idle", "error": "", "at": "", "step": "", "step_at": ""}}

    offer = {"commit": "3" * 40, "short": "3333333", "at": "2026-12-09T08:00:00Z", "subject": "Let the operator choose the update channel",
             "commits": [{"commit": "3" * 40, "subject": "Let the operator choose the update channel"}], "url": "https://example.invalid/compare"}
    launcher.fake.effects["channel/beta"] = {"code": {"channel": "beta", "current": {"commit": "2" * 40, "short": "2222222"}, "offer": offer,
                                                      "checked": "2026-12-09T09:00:00Z", "update": {"state": "idle"}}}
    about = await launcher_updates.set_channel(app, "beta")
    assert launcher.fake.actions == ["channel/beta"]
    assert about["code"]["channel"] == "beta" and about["code"]["offer"]["short"] == "3333333"
    assert about["code"]["offer"]["commits"] == [{"commit": "3" * 40, "subject": "Let the operator choose the update channel"}]
    assert about["code"]["offer"]["more"] is False and about["code"]["current"]["short"] == "2222222"
    with pytest.raises(ValueError):
        await launcher_updates.set_channel(app, "nightly")
    assert launcher.fake.actions == ["channel/beta"]

    await launcher_updates.update_code(app)
    assert launcher.fake.actions[-1] == "update"
    launcher.fake.refusals["update"] = (409, "update is already running")
    with pytest.raises(launcher_bridge.LauncherBusy, match="already running"):
        await launcher_updates.update_code(app)

    # After a rollback the version from before is up again and says why.
    launcher.fake.status["code"] = {"channel": "beta", "update": {"state": "failed", "error": "the update failed and was rolled back: npm run build failed", "at": "x"}}
    failed = (await launcher_updates.describe(app))["code"]["update"]
    assert failed == {"state": "failed", "error": "the update failed and was rolled back: npm run build failed", "at": "x", "step": "", "step_at": ""}


async def test_without_a_launcher_the_about_page_has_nothing_to_check(tmp_path: Path) -> None:
    state = tmp_path / "state"
    state.mkdir()
    assert await launcher_updates.describe(_app(state)) == {"connected": False}
    assert await launcher_updates.check_now(_app(state)) == {"connected": False}


def test_the_extension_is_installed() -> None:
    assert "daedalus.extensions.launcher_updates" in EXTENSIONS


@pytest.fixture
async def api_app(settings: Settings, db: Database) -> Any:
    manager = SessionManager(settings, RuntimeConfig(), db=db)
    await manager.start()
    app = SimpleNamespace(settings=settings, config=RuntimeConfig(), db=db, manager=manager, front=None, extensions={}, guard=None)
    app.notifications = RecordingNotifications()
    yield app
    await manager.close()


async def test_the_boot_id_is_on_the_health_check_answers_only(api_app: Any) -> None:
    # The launcher's DAEDALUS_BOOT_ID, as Settings reads it.
    api_app.settings.boot_id = "boot-123"
    api = build_app(api_app, "tok")  # type: ignore[arg-type]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="http://test") as client:  # type: ignore[arg-type]
        # The two answers the launcher's health check reads carry it...
        for path in ("/app", "/app/"):
            response = await client.get(path)
            assert response.headers.get("X-Daedalus-Boot") == "boot-123", (path, response.status_code)
        # ...and nothing else: not the API, not the public shared pages.
        for path in ("/api/status", "/c/a-slug", "/c/a-slug/transcript", "/c/a-slug/media/x", "/s/a-slug", "/app/c/a-slug", "/nowhere"):
            assert "X-Daedalus-Boot" not in (await client.get(path)).headers, path


async def test_the_channel_routes_answer_in_the_apps_terms(api_app: Any) -> None:
    """A channel that does not exist is the app's mistake (400); without a launcher the switch has
    nothing to switch and says so, and an update that cannot be asked for is a 503 with the reason."""
    api_app.settings.boot_id = ""
    api = build_app(api_app, "tok")  # type: ignore[arg-type]
    head = {"X-Daedalus-Token": "tok"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="http://test") as client:  # type: ignore[arg-type]
        assert (await client.post("/api/system/launcher/channel", json={"channel": "nightly"}, headers=head)).status_code == 400
        answer = await client.post("/api/system/launcher/channel", json={"channel": "beta"}, headers=head)
        assert answer.status_code == 200 and answer.json() == {"connected": False}
        refused = await client.post("/api/system/launcher/update-code", headers=head)
        assert refused.status_code == 503 and "no launcher" in refused.json()["detail"]
        assert (await client.post("/api/system/launcher/update-code")).status_code == 401


async def test_without_a_launcher_there_is_no_boot_header(api_app: Any) -> None:
    api_app.settings.boot_id = ""
    api = build_app(api_app, "tok")  # type: ignore[arg-type]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="http://test") as client:  # type: ignore[arg-type]
        assert "X-Daedalus-Boot" not in (await client.get("/api/status")).headers


def test_the_boot_id_is_read_from_its_own_name_only(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A bare BOOT_ID some other program exported is not the launcher's: without its own name the
    settings would echo it, and the launcher would take a stranger's answer for its stack's."""
    monkeypatch.delenv("DAEDALUS_BOOT_ID", raising=False)
    monkeypatch.setenv("BOOT_ID", "not-ours")
    assert Settings(_env_file=None, state_dir=tmp_path, owner_user_id=1).boot_id == ""  # type: ignore[call-arg]


def test_the_boot_id_comes_from_the_launchers_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("DAEDALUS_BOOT_ID", " boot-456 ")
    assert Settings(_env_file=None, state_dir=tmp_path, owner_user_id=1).boot_id == "boot-456"  # type: ignore[call-arg]


def test_a_running_code_update_says_its_step_and_drops_one_it_does_not_know() -> None:
    from daedalus.extensions.launcher_updates import _code

    running = _code({"code": {"channel": "beta", "update": {"state": "running", "step": "environment", "step_at": "2026-12-11T14:27:33Z"}}})
    assert running is not None and running["update"]["step"] == "environment" and running["update"]["step_at"] == "2026-12-11T14:27:33Z"
    odd = _code({"code": {"channel": "beta", "update": {"state": "running", "step": "<b>"}}})
    assert odd is not None and odd["update"]["step"] == ""
