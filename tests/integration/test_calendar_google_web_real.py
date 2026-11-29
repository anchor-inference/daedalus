"""The page-driving steps of the signed-in Google calendar, in the real browser contour, against a fake.

The fake is a small server on loopback that answers the addresses the steps open: the sign-in
redirect, the settings page that lists the calendars, one calendar's settings page with its secret
address, the "add to calendar" editor and an existing event's editor. It is shaped after what the
steps expect, not after Google: passing here proves the steps do what they say on such pages, and
nothing about whether Google's real pages still look like this.

The browser is a real ``browserd`` with a real Chromium, driven through the host's ``Browsers`` for a
service owner, exactly as the installation drives it; the network wall is told the fake's port is a
service of this machine, as an operator's own preview server would be.

Needs ``DAEDALUS_INTEGRATION=1``, ``DAEDALUS_BROWSERD_BIN`` (a built browserd) and ``CHROMIUM``;
``DAEDALUS_BROWSERD_NO_SANDBOX=1`` where Chromium's sandbox cannot start.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import html
import http.server
import json
import os
import shutil
import tempfile
import threading
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

import pytest

from daedalus.browser.model import Owner
from daedalus.browser.owners import DatabaseOwners
from daedalus.browser.service import Browsers
from daedalus.config import BrowserConfig
from daedalus.extensions import calendar_google_web
from daedalus.extensions.calendar_google_web import ContourGoogleWeb, SessionExpired, StepFailed, WebEvent
from daedalus.stores.database import Database

CHROMIUM = os.environ.get("CHROMIUM", "")
BINARY = os.environ.get("DAEDALUS_BROWSERD_BIN", "")

pytestmark = [
    pytest.mark.skipif(os.environ.get("DAEDALUS_INTEGRATION") != "1", reason="set DAEDALUS_INTEGRATION=1 to run"),
    pytest.mark.skipif(not CHROMIUM or not Path(CHROMIUM).is_file(), reason="set CHROMIUM to a Chromium binary"),
    pytest.mark.skipif(not BINARY or not Path(BINARY).is_file(), reason="set DAEDALUS_BROWSERD_BIN to a built browserd"),
]

CALENDARS = [
    ("someone@example.org", "Личный календарь", "#039be5", "owner"),
    ("team@group.calendar.google.com", "Команда · планирование релизов", "#33b679", "owner"),
    ("ru.russian#holiday@group.v.calendar.google.com", "Праздники России", "#0b8043", "reader"),
]


class Fake:
    def __init__(self) -> None:
        self.saved: list[dict[str, str]] = []
        self.deleted: list[str] = []
        self.broken = ""
        """A step whose markup is taken away, to see the self-test name it."""


def _page(body: str, script: str = "") -> bytes:
    return f"<!doctype html><html><body>{body}<script>{script}</script></body></html>".encode()


def handler(fake: Fake) -> type[http.server.BaseHTTPRequestHandler]:
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args: object) -> None:
            pass

        def _send(self, status: int, body: bytes = b"", headers: dict[str, str] | None = None) -> None:
            self.send_response(status)
            for key, value in {"Content-Type": "text/html; charset=utf-8", **(headers or {})}.items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)

        def _signed_in(self) -> bool:
            return "SID=ok" in (self.headers.get("Cookie") or "")

        def do_GET(self) -> None:
            url = urlparse(self.path)
            if url.path.startswith("/v3/signin"):
                # The operator's part, done by the page itself: a cookie, then back to the calendar.
                return self._send(200, _page("<h1>Sign in</h1>", "setTimeout(() => { document.cookie = 'SID=ok; path=/'; location.href = '/calendar/u/0/r'; }, 300);"))
            if not self._signed_in():
                return self._send(302, headers={"Location": "/v3/signin/identifier?continue=" + quote(self.path)})
            if url.path in ("/calendar/u/0/r", "/calendar/u/0/r/"):
                return self._send(200, _page("<div>Calendar</div>"))
            if url.path == "/calendar/u/0/r/settings":
                items = "" if fake.broken == "calendars" else "".join(
                    f'<div data-calendar-id="{html.escape(cid)}" data-color="{color}" data-access="{access}" aria-label="{html.escape(name)}">{html.escape(name)}</div>'
                    for cid, name, color, access in CALENDARS
                )
                return self._send(200, _page(items))
            if url.path.startswith("/calendar/u/0/r/settings/calendar/"):
                encoded = url.path.rsplit("/", 1)[1]
                calendar_id = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)).decode()
                address = f"https://calendar.google.com/calendar/ical/{quote(calendar_id, safe='')}/private-0123456789abcdef/basic.ics"
                shown = "" if fake.broken == "secret_address" else f"<div>Secret address in iCal format</div><input readonly value=\"{html.escape(address)}\">"
                return self._send(200, _page(shown))
            if url.path == "/calendar/render":
                query = {key: values[0] for key, values in parse_qs(url.query).items()}
                save = "" if fake.broken == "editor" else (
                    "<button aria-label=\"Save\" onclick=\"fetch('/save', {method: 'POST', body: JSON.stringify(window.QUERY)})"
                    ".then(() => { location.href = '/calendar/u/0/r'; })\">Save</button>"
                )
                return self._send(200, _page(f'<input aria-label="Title" value="{html.escape(query.get("text", ""))}">{save}', f"window.QUERY = {json.dumps(query)};"))
            if url.path.startswith("/calendar/u/0/r/eventedit/"):
                eid = unquote(url.path.rsplit("/", 1)[1])
                event_id = base64.urlsafe_b64decode(eid + "=" * (-len(eid) % 4)).decode().split(" ", 1)[0]
                return self._send(200, _page(f"<button aria-label=\"Delete event\" onclick=\"fetch('/delete', {{method: 'POST', body: '{event_id}'}}).then(() => {{ location.href = '/calendar/u/0/r'; }})\">Delete</button>"))
            return self._send(404)

        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
            if self.path == "/save":
                fake.saved.append(json.loads(body))
            elif self.path == "/delete":
                fake.deleted.append(body)
            self._send(204)

    return Handler


@pytest.fixture
def served() -> Iterator[tuple[Fake, str]]:
    fake = Fake()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler(fake))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield fake, f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
async def daemon() -> AsyncIterator[Path]:
    base = Path(tempfile.mkdtemp(prefix="bd-"))
    run, state = base / "run", base / "state"
    # A test machine may restrict the user namespaces Chromium's sandbox needs (Ubuntu's AppArmor);
    # the daemon's own file is the one place that may switch it off, as an installation's would.
    settings = base / "browserd.json"
    settings.write_text(json.dumps({"chromium": {"path": CHROMIUM, "no_sandbox": os.environ.get("DAEDALUS_BROWSERD_NO_SANDBOX") == "1"}}))
    proc = await asyncio.create_subprocess_exec(
        BINARY, "serve", "--env", "host", "--run-dir", str(run), "--state-dir", str(state), "--config", str(settings),
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        async with asyncio.timeout(20):
            while not (run / "endpoint").is_file():
                await asyncio.sleep(0.05)
        yield run
    finally:
        with contextlib.suppress(ProcessLookupError):
            proc.terminate()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(proc.wait(), 10)
        shutil.rmtree(base, ignore_errors=True)


@pytest.fixture
async def contour(db: Database, daemon: Path, served: tuple[Fake, str], monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Browsers]:
    port = int(served[1].rsplit(":", 1)[1])
    rules = {"sealed_ports": [], "services_ports": [[port, port]], "local_sites": "ask", "lan_allow": []}
    service = Browsers(db, run_dirs={"container": None, "host": daemon}, config=lambda: BrowserConfig(env="host"), owners=DatabaseOwners(db), wall=lambda env: rules)
    await service.start()
    assert await service.wait_available("host", timeout=20)
    monkeypatch.setattr(calendar_google_web, "SETTLE_SECONDS", 1.0)
    try:
        yield service
    finally:
        await service.close()


async def _signed_in(web: ContourGoogleWeb) -> None:
    group = await web.open_sign_in()
    assert group.startswith("v-gcal-")
    async with asyncio.timeout(20):
        while not await web.signed_in():
            await asyncio.sleep(0.3)


def _web(contour: Browsers, base: str, owner: str = "gcal-test") -> ContourGoogleWeb:
    return ContourGoogleWeb(contour, Owner("service", owner), base=base, timeout_ms=10_000)


async def test_every_step_runs_in_the_contour_against_the_fake(contour, served):
    fake, base = served
    web = _web(contour, base)
    await _signed_in(web)
    found = await web.calendars()
    assert [c.id for c in found] == [cid for cid, *_ in CALENDARS]
    assert found[2].writable is False and found[0].name == "Личный календарь"
    address = await web.secret_address("ru.russian#holiday@group.v.calendar.google.com")
    assert address.endswith("/private-0123456789abcdef/basic.ics") and "%23holiday" in address
    event = WebEvent(title="Созвон", start_at="2026-12-01T09:00:00+00:00", end_at="2026-12-01T10:00:00+00:00", timezone="Europe/Moscow", marker="[daedalus:" + "a" * 32 + "]")
    await web.create("someone@example.org", event)
    assert fake.saved[-1]["text"] == "Созвон" and fake.saved[-1]["details"].endswith(event.marker)
    assert fake.saved[-1]["dates"] == "20261201T090000Z/20261201T100000Z" and fake.saved[-1]["src"] == "someone@example.org"
    await web.delete("someone@example.org", "abc123")
    assert fake.deleted == ["abc123"]
    check = await web.self_test()
    assert check.ok, check.view()
    # The sign-in lives in the daemon's profile of the service owner, and goes with it.
    await web.forget()
    assert await contour.db.fetchone("SELECT 1 FROM browser_profiles WHERE id = 'service-gcal-test'") is None


@pytest.mark.parametrize("step", ["calendars", "secret_address", "editor"])
async def test_the_self_test_names_the_step_that_broke(contour, served, step):
    fake, base = served
    web = _web(contour, base, f"gcal-{step.replace('_', '')}")
    await _signed_in(web)
    fake.broken = step
    check = await web.self_test()
    assert not check.ok and check.steps[-1].step == step, check.view()
    assert all(report.ok for report in check.steps[:-1])


async def test_a_profile_without_the_sign_in_is_seen_as_signed_out(contour, served):
    fake, base = served
    web = _web(contour, base, "gcal-never")
    with pytest.raises(SessionExpired):
        await web.calendars()
    with pytest.raises(SessionExpired):
        await web.create("someone@example.org", WebEvent(title="x", start_at="2026-12-01T09:00:00+00:00", end_at="2026-12-01T10:00:00+00:00"))
    check = await web.self_test()
    assert [(r.step, r.ok) for r in check.steps] == [("open", True), ("signed_in", False)]
    assert fake.saved == []


async def test_a_missing_button_is_a_named_failure_not_a_silent_success(contour, served):
    fake, base = served
    web = _web(contour, base, "gcal-button")
    await _signed_in(web)
    fake.broken = "editor"
    with pytest.raises(StepFailed) as raised:
        await web.create("someone@example.org", WebEvent(title="x", start_at="2026-12-01T09:00:00+00:00", end_at="2026-12-01T10:00:00+00:00"))
    assert raised.value.step == "create" and fake.saved == []
