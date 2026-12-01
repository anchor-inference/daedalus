"""Atlas speaking first, on the real host: suggestions within the day's budget, the brief, Telegram and quiet
hours, and a reminder the operator asked for, once across a restart.

A Telegram bot and a push device stand in for the real ones: the bot is what the notifications send through
(their ``front`` callable, read at each post) and the device is the ``push`` channel, so what the host would
send to his phone is what they record. Nothing reaches them until the operator turns a channel on.
"""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from playwright.sync_api import Browser, expect

from tests.browser.atlas_e2e_parts import base
from tests.browser.atlas_e2e_parts.base import Host, atlas_settings, ok, open_app

MARKS = ("MARK-nudge-flat", "MARK-nudge-dentist", "MARK-nudge-secret", "MARK-nudge-quiet")
RECORDED: dict[str, Any] = {}
"""What the first host's part leaves for the check after the restart: the reminder's id."""


class Bot:
    """The Telegram bot's side the notifications use: the General chat and its buttons."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, list[list[tuple[str, str]]]]] = []
        self.callback_hooks: dict[str, Any] = {}
        self.command_hooks: dict[str, Any] = {}
        self.config: Any = None

    async def notify(self, text: str, *, markdown: bool = True) -> None:
        self.sent.append((text, []))

    def _general_outbox(self) -> object:
        return object()

    async def post(self, outbox: object, text: str, rows: list[list[tuple[str, str]]] | None = None) -> int:
        self.sent.append((text, rows or []))
        return len(self.sent)

    async def outbox_for_session(self, session_id: str) -> None:
        return None


class Device:
    name = "push"

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    def available(self) -> bool:
        return True

    async def deliver(self, view: Any, *, more: int) -> Any:
        self.sent.append(dict(view))
        return {"queued": 1}


def _attach(host: Host) -> tuple[Bot, Device, Any]:
    bot, device = Bot(), Device()

    async def attach(app: Any) -> Any:
        previous = (app.notifications._front, app.notifications._channels.get("push"))
        app.notifications._front = lambda: bot
        app.notifications.register_channel(device)
        return previous

    return bot, device, host.call(attach)


def _detach(host: Host, previous: Any) -> None:
    async def detach(app: Any) -> None:
        front, push = previous
        app.notifications._front = front
        if push is not None:
            app.notifications.register_channel(push)
        else:
            app.notifications._channels.pop("push", None)

    host.call(detach)


def _notifications(host: Host, config: dict[str, Any]) -> None:
    async def save(app: Any) -> None:
        current = app.config.notifications.model_dump()
        await app.save_config(app.config.model_copy(update={"notifications": type(app.config.notifications).model_validate({**current, **config})}))

    host.call(save)


def _compile_with_dates(host: Host) -> None:
    """The scripted compiler names a date for the drops of this part: two days ahead, as a dated note would."""
    model = host.model

    def answer(text: str, _request: Any) -> str:
        found = model.compile_answer(text)
        drop = text.split("<drop>", 1)[-1].split("</drop>", 1)[0]
        mark = next((m for m in MARKS if m in drop), "")
        if mark:
            day = (datetime.now(UTC) + timedelta(days=2)).date().isoformat()
            found["dates"] = [{"page": "new", "date": day, "what": f"Встреча {mark}"}]
            if mark == "MARK-nudge-secret":
                found["sensitivity"] = found["create"][0]["sensitivity"] = "sensitive"
                found["create"][0]["body_md"] = "Диагноз и анализы, подробно. MARK-nudge-secret"
        return json.dumps(found, ensure_ascii=False)

    model.answers["atlas.compile"] = answer


def _drop(host: Host, text: str) -> dict[str, Any]:
    made = ok(host.api.post("/api/atlas/drops", json={"text": text}), 201)["drop"]
    end = time.monotonic() + 60
    while time.monotonic() < end:
        drop = ok(host.api.get(f"/api/atlas/drops/{made['id']}"))
        # A date still to come may be offered for the calendar after its pages are written: filed either way.
        if drop["status"] in ("done", "failed", "needs_clarification"):
            assert drop["status"] != "failed", drop
            return drop
        time.sleep(0.3)
    raise AssertionError(f"the drop {text!r} did not finish")


def _scan(host: Host) -> dict[str, Any]:
    return ok(host.api.post("/api/atlas/nudges/scan"))


def _shown_today(host: Host) -> int:
    row = host.call(lambda app: app.db.fetchone(
        "SELECT count(*) AS n FROM atlas_nudges WHERE kind != 'remind' AND shown_at >= ?", (datetime.now(UTC).replace(hour=0, minute=0).isoformat(),)))
    return int(row["n"])


def _clear_queue(host: Host) -> None:
    """What waits from the parts before this one is answered as the operator would, so the budget below is ours."""
    _scan(host)
    for status in ("queued", "shown"):
        for nudge in ok(host.api.get("/api/atlas/nudges", params={"status": status}))["nudges"]:
            ok(host.api.post(f"/api/atlas/nudges/{nudge['id']}/act", json={"choice": "never"}))


def _syntheses(host: Host) -> None:
    """Five subjects of three fresh pages each, none tying them together: three are shown, two wait."""
    planted: list[list[str]] = []
    for c in range(5):
        slugs = [ok(host.api.post("/api/atlas/nodes", json={"title": f"Ремонт ванной: заметка {n} о плитке, вариант {c}", "kind": "thought",
                                                             "body_md": f"Плитка, затирка, вариант {c}."}), 201)["slug"] for n in range(3)]
        for left, right in zip(slugs, slugs[1:], strict=False):
            ok(host.api.post("/api/atlas/edges", json={"from_slug": left, "to_slug": right, "relation": "mentions", "why": "Одна ванная"}), 201)
        planted.append(slugs)
    host.call(lambda app: app.extensions["atlas"].recompute_clusters())
    atlas_settings(host, nudges_per_day=_shown_today(host) + 3)
    tally = _scan(host)["tally"]
    ours = {s for group in planted for s in group}
    rows = host.call(lambda app: app.db.fetchall("SELECT status, pages_json FROM atlas_nudges WHERE kind = 'synthesis'"))
    mine = [r["status"] for r in rows if {p["slug"] for p in json.loads(r["pages_json"])} <= ours]
    assert tally["shown"] == 3, tally
    assert sorted(mine) == ["queued", "queued", "shown", "shown", "shown"], mine
    # Do it on one collects its pages under a hub page, inside the wiki; the two still waiting are dismissed,
    # as he would, so the dates below have the day to themselves.
    shown = [n for n in ok(host.api.get("/api/atlas/nudges"))["nudges"] if n["kind"] == "synthesis"]
    done = ok(host.api.post(f"/api/atlas/nudges/{shown[0]['id']}/act", json={"choice": "do"}))
    assert done["result"]["type"] == "collected", done
    hub = ok(host.api.get(f"/api/atlas/nodes/{done['result']['slug']}"))["node"]
    assert all(f"[[{slug}]]" in hub["body_md"] for slug in shown[0]["action"]["pages"]), hub["body_md"]
    for nudge in ok(host.api.get("/api/atlas/nudges", params={"status": "queued"}))["nudges"]:
        ok(host.api.post(f"/api/atlas/nudges/{nudge['id']}/act", json={"choice": "never"}))


def _dates(host: Host, browser: Browser, word: Any, bot: Bot, device: Device) -> None:
    """A dated drop for the day after tomorrow is in the brief and a date suggestion; Do it opens the page and only
    offers the calendar; Never and a rescan do not bring a second one back."""
    _compile_with_dates(host)
    flat = _drop(host, "Посмотреть квартиру на Ленина послезавтра MARK-nudge-flat")
    dentist = _drop(host, "Стоматолог послезавтра MARK-nudge-dentist")
    atlas_settings(host, nudges_per_day=_shown_today(host) + 2)
    _scan(host)
    brief = ok(host.api.post("/api/atlas/today/brief"))["brief"]
    day = (datetime.now(UTC) + timedelta(days=2)).date().isoformat()
    dated = [i for i in brief["items"] if i["section"] == "date" and i["on"] == day]
    assert any("MARK-nudge-flat" in i["page"]["title"] for i in dated), brief["items"]
    today = ok(host.api.get("/api/atlas/today"))
    by_page = {n["pages"][0]["slug"]: n for n in today["nudges"] if n["kind"] == "date"}
    flat_slug = next(s for s in flat["created_nodes"] if not s.startswith("patched:"))
    dentist_slug = next(s for s in dentist["created_nodes"] if not s.startswith("patched:"))
    assert flat_slug in by_page and dentist_slug in by_page, today["nudges"]
    events = host.call(lambda app: app.db.fetchone("SELECT count(*) AS n FROM calendar_events"))["n"]
    done = ok(host.api.post(f"/api/atlas/nudges/{by_page[flat_slug]['id']}/act", json={"choice": "do"}))
    assert done["result"]["type"] == "opened" and flat_slug in done["result"]["link"].replace("%", ""), done
    offered = done["result"]["offered"][0]
    assert (offered["kind"], offered["date"]) == ("calendar", day)
    actions = ok(host.api.get("/api/atlas/chat/actions", params={"session": done["result"]["session_id"]}))["actions"]
    assert any(a["id"] == offered["id"] and a["date"] == day and not a["done"] for a in actions), actions
    assert host.call(lambda app: app.db.fetchone("SELECT count(*) AS n FROM calendar_events"))["n"] == events, "Do it booked an event unseen"
    context = browser.new_context(viewport={"width": 1440, "height": 900}, color_scheme="dark")
    page = context.new_page()
    try:
        open_app(page, host, done["result"]["link"].removeprefix("/app"))
        expect(page.locator("body")).to_contain_text("MARK-nudge-flat", timeout=20000)
        open_app(page, host, "/inbox")
        row = page.locator(".inbox-row", has_text="MARK-nudge-dentist").first
        expect(row).to_be_visible(timeout=20000)
        row.click()
        never = page.locator("[data-action='never']").first
        expect(never).to_be_visible(timeout=10000)
        never.click()
        end = time.monotonic() + 15
        while time.monotonic() < end and ok(host.api.get("/api/atlas/nudges", params={"status": "never"}))["nudges"] == []:
            time.sleep(0.3)
    finally:
        context.close()
    mutes = [m["subject"] for m in ok(host.api.get("/api/atlas/nudges/mutes"))["mutes"]]
    assert dentist_slug in mutes, mutes
    _scan(host)
    again = [n for n in ok(host.api.get("/api/atlas/today"))["nudges"] if n["pages"] and n["pages"][0]["slug"] == dentist_slug]
    assert again == [], "Never about this came back after a rescan"
    assert bot.sent == [] and device.sent == [], f"a default installation sent something outside the app: {bot.sent[:2]} {device.sent[:1]}"


def _publish(host: Host) -> Any:
    async def publish(app: Any) -> Any:
        from types import SimpleNamespace

        assistant = app.extensions["atlas_assistant"]
        await app.db.kv_set("atlas.brief.published", "")
        return await assistant.publish_brief(SimpleNamespace(run_id="", wake="morning", now=datetime.now(UTC), budget=None, service=None))

    return host.call(publish)


def _telegram_brief(host: Host, bot: Bot, device: Device) -> None:
    """Turned on from the first brief's one offer, the brief reaches the bot without a sensitive page's title or body."""
    secret = _drop(host, "Анализы у врача послезавтра MARK-nudge-secret")
    assert ok(host.api.post("/api/atlas/today/brief"))["brief"]["offer_telegram"] is True
    answered = ok(host.api.post("/api/atlas/today/brief/telegram", json={"on": True}))
    assert answered == {"brief_telegram": True, "offer_telegram": False}
    ok(host.api.post("/api/atlas/today/brief"))
    bot.sent.clear()
    _publish(host)
    texts = [text for text, _ in bot.sent]
    assert len(texts) == 1, texts
    secret_title = ok(host.api.get(f"/api/atlas/nodes/{next(s for s in secret['created_nodes'] if not s.startswith('patched:'))}"))["node"]["title"]
    assert "MARK-nudge-flat" in texts[0], texts[0]
    for leak in (secret_title, "MARK-nudge-secret", "Диагноз", "анализы"):
        assert leak not in texts[0], f"the brief to Telegram carried {leak!r}: {texts[0]}"
    assert device.sent == [], "Telegram carried the brief, so no push"


def _quiet_hours(host: Host, browser: Browser, bot: Bot, device: Device) -> None:
    """Inside quiet hours nothing reaches the bot, the brief included, while Today shows the suggestion."""
    now = datetime.now().astimezone()
    window = f"{(now - timedelta(hours=1)).hour:02d}:00-{(now + timedelta(hours=2)).hour:02d}:00"
    matrix = host.call(lambda app: _matrix(app))
    _notifications(host, {"quiet_hours": window, "matrix": {**matrix, "assistant": {"in_app": "on", "push": "on", "desktop": "off", "telegram": "on"}}})
    try:
        bot.sent.clear()
        device.sent.clear()
        quiet = _drop(host, "Забрать посылку послезавтра MARK-nudge-quiet")
        atlas_settings(host, nudges_per_day=_shown_today(host) + 2)  # this one and the sensitive date of the brief above
        _scan(host)
        _publish(host)
        assert bot.sent == [] and device.sent == [], f"inside quiet hours something left the app: {bot.sent[:2]}"
        slug = next(s for s in quiet["created_nodes"] if not s.startswith("patched:"))
        shown = [n for n in ok(host.api.get("/api/atlas/today"))["nudges"] if n["pages"] and n["pages"][0]["slug"] == slug]
        assert shown, "Today does not show the suggestion made in quiet hours"
        context = browser.new_context(viewport={"width": 1440, "height": 900}, color_scheme="dark")
        page = context.new_page()
        try:
            open_app(page, host, "/inbox")
            expect(page.locator(".inbox-row", has_text="MARK-nudge-quiet").first).to_be_visible(timeout=20000)
        finally:
            context.close()
        # The quiet hours end: the brief they held goes out then, once, instead of being lost for the day.
        _notifications(host, {"quiet_hours": "", "matrix": matrix})

        async def owed(app: Any) -> Any:
            return await app.extensions["atlas_assistant"].deliver_owed_brief(datetime.now(UTC))

        host.call(owed)
        end = time.monotonic() + 10
        while time.monotonic() < end and not bot.sent:
            time.sleep(0.3)
        texts = [text for text, _ in bot.sent]
        assert len(texts) == 1 and "MARK-nudge-secret" not in texts[0], f"the brief held over quiet hours: {texts}"
        assert device.sent == [], "the brief's push is off; nothing else went to the device"
    finally:
        _notifications(host, {"quiet_hours": "", "matrix": matrix})


def _weekly(host: Host, browser: Browser, word: Any, bot: Bot, device: Device) -> None:
    """The weekly review, counted by the host, drawn on Today in the real app, and kept in the app."""
    bot.sent.clear()
    device.sent.clear()

    async def review(app: Any) -> Any:
        from types import SimpleNamespace

        assistant = app.extensions["atlas_assistant"]
        return await assistant.weekly_review(SimpleNamespace(run_id="", wake="weekly", now=datetime.now(UTC), budget=None, service=None))

    assert host.call(review).status == "done"
    served = ok(host.api.get("/api/atlas/today"))["review"]
    assert served and served["added"]["pages"] > 0, served
    context = browser.new_context(viewport={"width": 1440, "height": 900}, color_scheme="dark")
    page = context.new_page()
    try:
        open_app(page, host, "/atlas")
        part = page.locator("[data-part='review']").first
        expect(part).to_be_visible(timeout=20000)
        expect(part).to_contain_text(word("The week", "Неделя"))
        expect(part.locator("[data-section='added']")).to_contain_text(str(served["added"]["pages"]))
    finally:
        context.close()
    assert bot.sent == [] and device.sent == [], f"the weekly review left the app: {bot.sent[:1]} {device.sent[:1]}"


def _matrix(app: Any) -> Any:
    async def read() -> dict[str, Any]:
        return {k: v.model_dump() for k, v in app.config.notifications.matrix.items()}

    return read()


def _remind(host: Host, bot: Bot) -> None:
    """RemindMe a minute ahead, from the conversation: one reminder notification at its minute."""
    session = ok(host.api.post("/api/atlas/chat"))["session_id"]
    at = (datetime.now().astimezone() + timedelta(minutes=1)).replace(microsecond=0).isoformat()
    host.model.archivist[:] = [
        {"tool": "RemindMe", "args": {"text": "Позвонить в банк MARK-nudge-remind", "at": at}},
        {"text": "Напомню через минуту."},
    ]
    bot.sent.clear()
    host.call(lambda app: app.manager.submit(session, "Напомни через минуту позвонить в банк"))
    end = time.monotonic() + 40
    made = None
    while time.monotonic() < end and made is None:
        made = host.call(lambda app: app.db.fetchone("SELECT id FROM atlas_nudges WHERE kind = 'remind' AND title LIKE '%MARK-nudge-remind%'"))
        time.sleep(0.5)
    assert made is not None, "RemindMe made no reminder"
    RECORDED["reminder"] = str(made["id"])
    end = time.monotonic() + 120
    count = 0
    while time.monotonic() < end and count == 0:
        count = _reminders(host)
        time.sleep(1)
    assert count == 1, f"the reminder fired {count} times"
    assert any("MARK-nudge-remind" in text for text, _ in bot.sent), "a reminder he asked for reaches Telegram, as reminders do"


def _reminders(host: Host) -> int:
    row = host.call(lambda app: app.db.fetchone("SELECT count(*) AS n FROM notifications WHERE kind = 'atlas_reminder' AND title LIKE '%MARK-nudge-remind%'"))
    return int(row["n"])


def after_restart(page: Any, host: Host) -> None:
    """On the host that took over the same state: a scheduler tick later, the reminder has still fired once."""
    if not RECORDED.get("reminder"):
        return
    time.sleep(35)
    assert _reminders(host) == 1, "the restart fired the reminder again"
    status = host.call(lambda app: app.db.fetchone("SELECT status FROM atlas_nudges WHERE id = ?", (RECORDED["reminder"],)))["status"]
    assert status == "shown"


base.AFTER.append(("nudges", after_restart))


CLEAR_OF_MIDNIGHT = timedelta(minutes=8)
"""Longer than the part takes. The host counts "shown today" and the brief's day by the clock, and so do the part's
own expectations; a run that crossed a midnight (UTC, or the machine's own, at which the host's day turns) counted
yesterday's suggestions against today's budget and failed."""


def clear_of_midnight(now: datetime | None = None) -> float:
    """Seconds to wait so the part runs inside one day by both clocks: none unless a midnight is near."""
    moment = now or datetime.now(UTC)
    wait = 0.0
    for clock in (moment.astimezone(UTC), moment.astimezone()):
        midnight = (clock + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        if midnight - clock < CLEAR_OF_MIDNIGHT:
            wait = max(wait, (midnight - clock).total_seconds() + 5)
    return wait


def run(host: Host, browser: Browser, word: Any) -> None:
    wait = clear_of_midnight()
    if wait:
        print(f"  nudges: a midnight is {wait:.0f} s away; starting after it")
        time.sleep(wait)
    bot, device, previous = _attach(host)
    try:
        _clear_queue(host)
        _syntheses(host)
        _dates(host, browser, word, bot, device)
        _telegram_brief(host, bot, device)
        _quiet_hours(host, browser, bot, device)
        _weekly(host, browser, word, bot, device)
        _remind(host, bot)
    finally:
        host.model.answers.pop("atlas.compile", None)
        atlas_settings(host, nudges_per_day=3, brief_telegram=False)
        _detach(host, previous)
