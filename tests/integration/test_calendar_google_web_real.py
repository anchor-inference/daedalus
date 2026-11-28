"""The page-driving steps of the signed-in Google calendar, in a real Chromium, against a fake.

The fake is a small server on loopback that answers the addresses the steps open: the sign-in
redirect, the settings page that lists the calendars, one calendar's settings page with its secret
address, the "add to calendar" editor and an existing event's editor. It is shaped after what the
steps expect, not after Google: passing here proves the steps do what they say on such pages, and
nothing about whether Google's real pages still look like this.

Needs ``DAEDALUS_INTEGRATION=1`` and ``CHROMIUM`` pointing at a Chromium binary.
"""

from __future__ import annotations

import base64
import html
import http.server
import json
import os
import threading
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

import pytest

from daedalus.extensions.calendar_google_web import PlaywrightGoogleWeb, SessionExpired, StepFailed, WebEvent

CHROMIUM = os.environ.get("CHROMIUM", "")

pytestmark = [
    pytest.mark.skipif(os.environ.get("DAEDALUS_INTEGRATION") != "1", reason="set DAEDALUS_INTEGRATION=1 to run"),
    pytest.mark.skipif(not CHROMIUM or not Path(CHROMIUM).is_file(), reason="set CHROMIUM to a Chromium binary"),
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


def _web(base: str) -> PlaywrightGoogleWeb:
    return PlaywrightGoogleWeb(base=base, chrome_path=CHROMIUM, timeout_ms=5000, visible_sign_in=False)


async def test_every_step_runs_against_the_fake(served):
    fake, base = served
    web = _web(base)
    state = await web.sign_in()
    assert any(cookie["name"] == "SID" for cookie in state["cookies"])
    found = await web.calendars(state)
    assert [c.id for c in found] == [cid for cid, *_ in CALENDARS]
    assert found[2].writable is False and found[0].name == "Личный календарь"
    address = await web.secret_address(state, "ru.russian#holiday@group.v.calendar.google.com")
    assert address.endswith("/private-0123456789abcdef/basic.ics") and "%23holiday" in address
    event = WebEvent(title="Созвон", start_at="2026-12-01T09:00:00+00:00", end_at="2026-12-01T10:00:00+00:00", timezone="Europe/Moscow", marker="[daedalus:" + "a" * 32 + "]")
    await web.create(state, "someone@example.org", event)
    assert fake.saved[-1]["text"] == "Созвон" and fake.saved[-1]["details"].endswith(event.marker)
    assert fake.saved[-1]["dates"] == "20261201T090000Z/20261201T100000Z" and fake.saved[-1]["src"] == "someone@example.org"
    await web.delete(state, "someone@example.org", "abc123")
    assert fake.deleted == ["abc123"]
    check = await web.self_test(state)
    assert check.ok, check.view()


@pytest.mark.parametrize("step", ["calendars", "secret_address", "editor"])
async def test_the_self_test_names_the_step_that_broke(served, step):
    fake, base = served
    web = _web(base)
    state = await web.sign_in()
    fake.broken = step
    check = await web.self_test(state)
    assert not check.ok and check.steps[-1].step == step
    assert all(report.ok for report in check.steps[:-1])


async def test_a_lost_session_is_seen_as_one(served):
    fake, base = served
    web = _web(base)
    gone = {"cookies": [], "origins": []}
    with pytest.raises(SessionExpired):
        await web.calendars(gone)
    with pytest.raises(SessionExpired):
        await web.create(gone, "someone@example.org", WebEvent(title="x", start_at="2026-12-01T09:00:00+00:00", end_at="2026-12-01T10:00:00+00:00"))
    check = await web.self_test(gone)
    assert [(r.step, r.ok) for r in check.steps] == [("open", True), ("signed_in", False)]


async def test_a_missing_button_is_a_named_failure_not_a_silent_success(served):
    fake, base = served
    web = _web(base)
    state = await web.sign_in()
    fake.broken = "editor"
    with pytest.raises(StepFailed) as raised:
        await web.create(state, "someone@example.org", WebEvent(title="x", start_at="2026-12-01T09:00:00+00:00", end_at="2026-12-01T10:00:00+00:00"))
    assert raised.value.step == "create" and fake.saved == []
