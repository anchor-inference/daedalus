"""Google calendars without an OAuth client: the secret address, and a signed-in browser faked here.

Nothing reaches Google. The fake below is Google seen through the signed-in browser, as the service
sees it: a few calendars, each with a secret iCal feed served through httpx's mock transport, and an
editor that changes them. A lag switch holds new writes out of the feed, which is how Google's feed
can trail its editor. The browser itself is the contour's, exercised in the integration test.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from urllib.parse import quote

import httpx
import pytest
from fastapi import FastAPI
from icalendar import Calendar, Event

from daedalus.extensions import api_calendar, calendar_sync
from daedalus.extensions.api_calendar import register
from daedalus.extensions.calendar_google_session import AddressRefused, GoogleCalendars, google_address
from daedalus.extensions.calendar_google_web import SelfTest, SessionExpired, StepReport, WebCalendar
from daedalus.extensions.calendar_sync import CalendarSync
from daedalus.stores.calendar import CalendarStore
from daedalus.stores.database import Database

SECRET = "https://calendar.google.com/calendar/ical/{id}/private-0123456789abcdef/basic.ics"


def secret(calendar_id: str) -> str:
    return SECRET.format(id=quote(calendar_id, safe=""))


class FakeGoogle:
    def __init__(self) -> None:
        self.known = [
            WebCalendar("someone@example.org", "Личный календарь с очень длинным названием для проверки переноса строк", "#039be5", True, True),
            WebCalendar("team@group.calendar.google.com", "Команда · планирование релизов", "#33b679", True),
            WebCalendar("ru.russian#holiday@group.v.calendar.google.com", "Праздники России", "#0b8043", False),
        ]
        self.events: dict[str, dict[str, dict[str, str]]] = {c.id: {} for c in self.known}
        self.expired = False
        self.signed = False
        self.forgotten = 0
        self.lag = False
        self.held: list[tuple[str, str, dict[str, str]]] = []
        self.writes: list[tuple[str, str]] = []
        self.counter = 0
        for day in range(240):
            start = datetime(2026, 9, 1, 8, tzinfo=UTC) + timedelta(days=day, hours=day % 9)
            self.events["someone@example.org"][f"seed{day}@google.com"] = {"title": f"Встреча {day} — обсуждение проекта «Атлас» / roadmap", "start": start.isoformat(), "end": (start + timedelta(hours=1)).isoformat(), "description": ""}
        self.events["team@group.calendar.google.com"]["shared@google.com"] = {"title": "Planning", "start": "2026-10-05T08:00:00+00:00", "end": "2026-10-05T09:00:00+00:00", "description": ""}

    def _check(self) -> None:
        if self.expired:
            raise SessionExpired("Google asks to sign in again")

    async def open_sign_in(self):
        # The operator signs in through the live view at once, here.
        self.expired = False
        self.signed = True
        return "v-gcal-fake"

    async def signed_in(self):
        return self.signed and not self.expired

    async def forget(self):
        self.forgotten += 1

    async def calendars(self):
        self._check()
        return list(self.known)

    async def secret_address(self, calendar_id):
        self._check()
        return secret(calendar_id)

    def _put(self, calendar_id: str, uid: str, data: dict[str, str]) -> None:
        if self.lag:
            self.held.append((calendar_id, uid, data))
        else:
            self.events[calendar_id][uid] = data

    async def create(self, calendar_id, event):
        self._check()
        self.counter += 1
        self.writes.append(("create", event.title))
        description = event.description + (f"\n\n{event.marker}" if event.marker else "")
        self._put(calendar_id, f"made{self.counter}@google.com", {"title": event.title, "start": event.start_at, "end": event.end_at, "description": description})

    async def update(self, calendar_id, event_id, event):
        await self.create(calendar_id, event)
        await self.delete(calendar_id, event_id)

    async def delete(self, calendar_id, event_id):
        self._check()
        self.writes.append(("delete", event_id))
        self.events[calendar_id].pop(f"{event_id}@google.com", None)

    async def self_test(self):
        if self.expired:
            return SelfTest(False, [StepReport("open", True), StepReport("signed_in", False, "Google asks to sign in again")])
        return SelfTest(True, [StepReport(step, True) for step in ("open", "signed_in", "calendars", "secret_address", "editor")])

    def release(self) -> None:
        for calendar_id, uid, data in self.held:
            self.events[calendar_id][uid] = data
        self.held.clear()

    def feed(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == "calendar.google.com"
        calendar_id = request.url.path.split("/")[3]
        calendar = Calendar()
        calendar.add("prodid", "-//Google Inc//Google Calendar 70.9054//EN")
        calendar.add("version", "2.0")
        for uid, data in self.events.get(calendar_id, {}).items():
            event = Event()
            event.add("uid", uid)
            event.add("summary", data["title"])
            event.add("dtstart", datetime.fromisoformat(data["start"]))
            event.add("dtend", datetime.fromisoformat(data["end"]))
            event.add("description", data["description"])
            calendar.add_component(event)
        return httpx.Response(200, content=calendar.to_ical(), headers={"content-type": "text/calendar"})


@pytest.fixture
async def db(tmp_path):
    database = Database(tmp_path / "google.sqlite")
    await database.open()
    try:
        yield database
    finally:
        await database.close()


@pytest.fixture
def google(monkeypatch):
    fake = FakeGoogle()
    real = fake.real_client = httpx.AsyncClient
    monkeypatch.setattr(calendar_sync.httpx, "AsyncClient", lambda **_: real(transport=httpx.MockTransport(fake.feed)))
    return fake


async def _public(host: str) -> bool:
    return True


async def _sign_in(service: GoogleCalendars, name: str = ""):
    owner, group = await service.begin_sign_in()
    assert owner.startswith("gcal-") and group == "v-gcal-fake"
    assert await service.signed_in(owner)
    return await service.finish_sign_in(owner, name)


def _service(db, tmp_path, fake) -> tuple[CalendarStore, GoogleCalendars, CalendarSync]:
    store = CalendarStore(db)
    service = GoogleCalendars(store, tmp_path / "secrets", lambda owner: fake, resolve=_public)
    return store, service, CalendarSync(store, google=service)


def test_only_a_google_secret_address_is_taken_without_confirmation():
    assert google_address("webcal://calendar.google.com/calendar/ical/a%40b.c/private-ab12/basic.ics").startswith("https://calendar.google.com/")
    for bad, why in (
        ("http://calendar.google.com/calendar/ical/x/private-1/basic.ics", "https://"),
        ("https://calendar.google.com/calendar/ical/x/public/basic.ics", "public address"),
        ("https://calendar.google.com/calendar/r/settings", "iCal address"),
        ("https://example.org/feed.ics", "confirm"),
        ("https://user:pw@calendar.google.com/calendar/ical/x/private-1/basic.ics", "user name"),
    ):
        with pytest.raises(AddressRefused, match=why):
            google_address(bad)
    assert google_address("https://example.org/feed.ics", other_host=True) == "https://example.org/feed.ics"
    for private in ("https://127.0.0.1/feed.ics", "https://10.1.2.3/a.ics", "https://[::1]/a.ics", "https://localhost/a.ics", "https://nas.local/a.ics"):
        with pytest.raises(AddressRefused, match="this machine"):
            google_address(private, other_host=True)


async def test_the_quick_way_reads_at_once_counts_and_never_shows_the_address(db, tmp_path, google):
    store, service, sync = _service(db, tmp_path, google)
    address = secret("someone@example.org")
    result = await service.quick(sync, "Google — личный", address)
    assert result["events"] == 240
    stored = (await db.fetchone("SELECT credentials_json FROM calendar_accounts"))["credentials_json"]
    assert "private-0123456789abcdef" not in stored
    view = json.dumps(await store.accounts())
    assert "private-" not in view and result["account"]["host"] == "calendar.google.com"
    assert result["account"]["provider"] == "ics"


async def test_a_quick_address_that_fails_its_first_read_leaves_nothing(db, tmp_path, monkeypatch):
    real = httpx.AsyncClient
    monkeypatch.setattr(calendar_sync.httpx, "AsyncClient", lambda **_: real(transport=httpx.MockTransport(lambda request: httpx.Response(404))))
    store, service, sync = _service(db, tmp_path, FakeGoogle())
    with pytest.raises(calendar_sync.CalendarSyncFailed) as raised:
        await service.quick(sync, "", secret("someone@example.org"))
    assert "private-" not in str(raised.value) and "404" in str(raised.value)
    assert await store.accounts() == []


async def test_a_host_that_resolves_privately_is_refused(db, tmp_path, google):
    store = CalendarStore(db)

    async def private(host: str) -> bool:
        return False

    service = GoogleCalendars(store, tmp_path / "secrets", lambda owner: google, resolve=private)
    with pytest.raises(AddressRefused, match="public address"):
        await service.quick(CalendarSync(store, google=service), "", "https://feeds.example.org/a.ics", other_host=True)


async def test_signing_in_keeps_the_session_sealed_and_offers_every_calendar(db, tmp_path, google):
    store, service, sync = _service(db, tmp_path, google)
    account = await _sign_in(service, "Google")
    row = await db.fetchone("SELECT credentials_json, provider FROM calendar_accounts")
    # The sign-in lives in the browser's profile; the account keeps only whose browser it is.
    assert row["provider"] == "google_session" and set(json.loads(row["credentials_json"])) == {"browser", "feeds", "writes", "discovered"}
    choices = await service.choices(account["id"])
    assert [c["selected"] for c in choices] == [False, False, False]
    await service.select(account["id"], ["someone@example.org", "team@group.calendar.google.com", "ru.russian#holiday@group.v.calendar.google.com"])
    assert "private-" not in (await db.fetchone("SELECT credentials_json FROM calendar_accounts"))["credentials_json"]
    result = await sync.sync(account["id"])
    assert result["changed"] == 241
    accounts = await store.accounts()
    assert len(accounts) == 1 and len(accounts[0]["calendars"]) == 3
    # Writes are off until the operator turns them on, so nothing here can be edited yet.
    assert {c["writable"] for c in accounts[0]["calendars"]} == {False}
    await service.select(account["id"], ["someone@example.org"])
    assert (await db.fetchone("SELECT count(*) AS n FROM calendar_events"))["n"] == 240


async def test_the_same_event_on_two_calendars_does_not_collide(db, tmp_path, google):
    google.events["someone@example.org"]["shared@google.com"] = dict(google.events["team@group.calendar.google.com"]["shared@google.com"])
    store, service, sync = _service(db, tmp_path, google)
    account = await _sign_in(service)
    await service.select(account["id"], ["someone@example.org", "team@group.calendar.google.com"])
    await sync.sync(account["id"])
    rows = await db.fetchall("SELECT calendar_id FROM calendar_events WHERE title='Planning'")
    assert len({row["calendar_id"] for row in rows}) == 2


async def _writable(db, tmp_path, google):
    store, service, sync = _service(db, tmp_path, google)
    account = await _sign_in(service)
    await service.select(account["id"], ["someone@example.org", "ru.russian#holiday@group.v.calendar.google.com"])
    await service.set_writes(account["id"], True)
    await sync.sync(account["id"])
    calendars = {c["remote_calendar_id"]: c for c in (await store.accounts())[0]["calendars"]}
    assert calendars["someone@example.org"]["writable"] and not calendars["ru.russian#holiday@group.v.calendar.google.com"]["writable"]
    return store, service, sync, account, calendars["someone@example.org"]["id"]


async def test_a_write_counts_only_once_the_feed_shows_it_and_is_never_sent_twice(db, tmp_path, google):
    store, service, sync, account, calendar_id = await _writable(db, tmp_path, google)
    google.lag = True
    made = await store.create({"calendar_id": calendar_id, "title": "Созвон с командой", "start_at": "2026-12-01T09:00:00Z", "end_at": "2026-12-01T10:00:00Z"})
    await sync.sync(account["id"])
    assert google.writes == [("create", "Созвон с командой")]
    assert (await store.get(made["id"]))["pending_sync"] is True
    assert (await store.accounts())[0]["pending_writes"] == 1
    # The feed still lags: a second sync waits instead of creating a second copy.
    await sync.sync(account["id"])
    assert google.writes == [("create", "Созвон с командой")]
    google.release()
    await sync.sync(account["id"])
    event = await store.get(made["id"])
    assert event["pending_sync"] is False and event["description"] == ""
    assert (await db.fetchone("SELECT count(*) AS n FROM calendar_events WHERE title='Созвон с командой'"))["n"] == 1
    assert (await store.accounts())[0]["pending_writes"] == 0


async def test_an_edit_replaces_the_event_and_a_delete_is_confirmed_by_its_absence(db, tmp_path, google):
    store, service, sync, account, calendar_id = await _writable(db, tmp_path, google)
    made = await store.create({"calendar_id": calendar_id, "title": "Ревью", "start_at": "2026-12-02T09:00:00Z", "end_at": "2026-12-02T10:00:00Z"})
    await sync.sync(account["id"])
    first = (await db.fetchone("SELECT remote_id FROM calendar_events WHERE id=?", (made["id"],)))["remote_id"]
    await store.update(made["id"], {"title": "Ревью кода", "version": (await store.get(made["id"]))["version"]})
    await sync.sync(account["id"])
    row = await db.fetchone("SELECT remote_id, dirty FROM calendar_events WHERE id=?", (made["id"],))
    assert row["dirty"] == "" and row["remote_id"] != first
    assert (await db.fetchone("SELECT count(*) AS n FROM calendar_events WHERE title LIKE 'Ревью%'"))["n"] == 1
    await store.delete(made["id"])
    await sync.sync(account["id"])
    assert await db.fetchone("SELECT id FROM calendar_events WHERE id=?", (made["id"],)) is None
    assert not any(data["title"].startswith("Ревью") for data in google.events["someone@example.org"].values())


async def test_an_expired_session_keeps_reading_keeps_the_write_and_asks_to_sign_in(db, tmp_path, google):
    store, service, sync, account, calendar_id = await _writable(db, tmp_path, google)
    google.expired = True
    made = await store.create({"calendar_id": calendar_id, "title": "Из Атласа", "start_at": "2026-12-03T09:00:00Z", "end_at": "2026-12-03T10:00:00Z"})
    google.events["someone@example.org"]["new@google.com"] = {"title": "Added in Google", "start": "2026-12-04T09:00:00+00:00", "end": "2026-12-04T10:00:00+00:00", "description": ""}
    await sync.sync(account["id"])
    view = (await store.accounts())[0]
    assert view["status"] == "reauth_required"
    assert (await store.get(made["id"]))["pending_sync"] is True
    assert await db.fetchone("SELECT id FROM calendar_events WHERE title='Added in Google'") is not None
    assert (await service.check(account["id"]))["ok"] is False
    await service.begin_reauth(account["id"])
    await service.finish_reauth(account["id"])
    await sync.sync(account["id"])
    assert (await store.get(made["id"]))["pending_sync"] is False
    assert (await store.accounts())[0]["status"] == "ok"


async def test_the_routes_never_answer_with_a_secret(db, tmp_path, google, monkeypatch):
    from daedalus.extensions import calendar_google_session

    monkeypatch.setattr(calendar_google_session, "public_host", _public)
    monkeypatch.setattr(api_calendar, "ContourGoogleWeb", lambda browsers, owner: google)
    monkeypatch.setattr(api_calendar, "SIGN_IN_POLL", 0.01)
    app = FastAPI()
    host = SimpleNamespace(db=db, notifications=None, extensions={"browser": SimpleNamespace(configured=lambda: True)},
                           settings=SimpleNamespace(secrets_dir=tmp_path / "secrets", miniapp_public_url=""))
    register(app, host, lambda: {"user_id": "operator"})
    async with google.real_client(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
        refused = await client.post("/api/calendar/google/ical", json={"url": "https://127.0.0.1/a.ics", "other_host": True})
        assert refused.status_code == 400
        quick = await client.post("/api/calendar/google/ical", json={"name": "Quick", "url": secret("someone@example.org")})
        assert quick.status_code == 201 and quick.json()["events"] == 240
        started = (await client.post("/api/calendar/google-session/start", json={"name": "Google"})).json()
        assert started["group_id"] == "v-gcal-fake"
        for _ in range(50):
            await asyncio.sleep(0.02)
            state = (await client.get(f"/api/calendar/google-session/sign-ins/{started['id']}")).json()
            if state["status"] != "waiting":
                break
        assert state["status"] == "done"
        account_id = state["account"]["id"]
        offered = (await client.get(f"/api/calendar/google-session/{account_id}/calendars")).json()
        assert len(offered) == 3
        kept = await client.put(f"/api/calendar/google-session/{account_id}/calendars", json={"remote_calendar_ids": ["team@group.calendar.google.com"]})
        assert kept.status_code == 200
        checked = (await client.post(f"/api/calendar/google-session/{account_id}/check")).json()
        assert checked["ok"] is True
        everything = json.dumps([(await client.get("/api/calendar/accounts")).json(), (await client.get("/api/calendar/calendars")).json(), quick.json(), state])
        assert "private-" not in everything
        # Disconnecting closes the connection's browser and deletes its profile, with the sign-in.
        assert (await client.delete(f"/api/calendar/accounts/{account_id}")).status_code == 200
        assert google.forgotten == 1


async def test_a_repeating_event_is_held_back_with_its_reason_instead_of_waiting_unsaid(db, tmp_path, google):
    store, service, sync, account, calendar_id = await _writable(db, tmp_path, google)
    series = await store.create({"calendar_id": calendar_id, "title": "Планёрка по понедельникам", "start_at": "2026-12-07T09:00:00Z",
                                 "end_at": "2026-12-07T09:30:00Z", "recurrence": "FREQ=WEEKLY;COUNT=4"})
    plain = await store.create({"calendar_id": calendar_id, "title": "Один раз", "start_at": "2026-12-08T09:00:00Z", "end_at": "2026-12-08T10:00:00Z"})
    await sync.sync(account["id"])
    # The plain event went; the series was not sent as one event, and the account says why it waits.
    assert google.writes == [("create", "Один раз")]
    assert (await store.get(plain["id"]))["pending_sync"] is False
    view = (await store.accounts())[0]
    assert view["held_writes"] == 1 and view["pending_writes"] == 0
    found = await store.occurrences("2026-12-01T00:00:00Z", "2026-12-31T00:00:00Z", [calendar_id])
    # A series made here is named by its first occurrence; its occurrences carry the series' own id.
    weekly = [item for item in found if item["event_id"] == series["id"].split(":")[0]]
    assert len(weekly) == 4 and all(item["sync_held"] == "repeating" for item in weekly)
    assert next(item for item in found if item["title"] == "Один раз")["sync_held"] is None
