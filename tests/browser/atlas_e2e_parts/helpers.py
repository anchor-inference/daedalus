"""The assistant's helpers on a real host: asked for work its own tools cannot do, the assistant starts a helper;
its card stands under the conversation with the mark of where it works, the helper's report wakes the
assistant, and the card ends done. The check's host runs natively, where there is no sandbox: every helper
works on the operator's machine, so even the one the assistant meant for the container waits for his press on
the ordinary approval card, worded as a question about his machine; Allow starts it, Deny starts nothing.
Settings → Atlas carries the helpers' four rows, kept after a reload. Phone and desktop, dark."""

from __future__ import annotations

from collections.abc import Callable

from playwright.sync_api import Browser, expect

from tests.browser.atlas_e2e_parts.assistant import tool_names
from tests.browser.atlas_e2e_parts.base import Host, atlas_settings, ok, open_app, shot

PHONE = {"viewport": {"width": 390, "height": 844}, "color_scheme": "dark", "is_mobile": True, "has_touch": True}
DESKTOP = {"viewport": {"width": 1920, "height": 1080}, "color_scheme": "dark"}


def _ask(page, text: str) -> None:  # type: ignore[no-untyped-def]
    field = page.locator(".atlas-today .composer-field")
    field.wait_for()
    field.fill(text)
    page.locator(".atlas-today .composer .roundbtn.primary").click()


def run(host: Host, browser: Browser, word: Callable[[str, str], str]) -> None:
    # A fresh conversation, so the turn's card and answer are the newest thing on the screen.
    ok(host.api.post("/api/atlas/chat/replace", json={}))
    trains = {"tool": "Helper", "args": {"task": "Сравни поезда Токио–Киото по времени и цене и сведи в таблицу", "title": "Поезда MARK-helper", "where": "container"}}
    host.model.archivist[:] = [
        trains,
        {"text": "Жду вашего разрешения."},
        # The grant's nudge: the same call again, which goes through once.
        trains,
        {"text": "Запустил помощника; вернусь с таблицей."},
        # The helper's report wakes the assistant: this is its answer to that.
        {"text": "Помощник вернулся с таблицей MARK-report."},
    ]
    host.model.ordinary[:] = [{"text": "Готово: Nozomi быстрее всех. MARK-done"}]
    context = browser.new_context(**PHONE)
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    open_app(page, host, "/atlas")
    _ask(page, "Сравни поезда Токио–Киото")
    approval = page.locator(".approval-card")
    expect(approval).to_be_visible(timeout=40000)
    expect(approval).to_contain_text(word("Start a helper on your machine?", "Запустить помощника на вашей машине?"))
    # The reason is the app's own sentence in the app's language, and the task is what Allow lets through: the
    # host's English ("start a helper on your machine, …") is the agent's, never the card's.
    expect(approval).to_contain_text(word("It would work on your machine", "Он будет работать на вашей машине"))
    expect(approval).to_contain_text("Сравни поезда Токио–Киото по времени и цене")
    expect(approval).not_to_contain_text("start a helper on your machine")
    shot(page, "helpers-host-card-phone")
    approval.locator("[data-action='allow']").click()
    page.locator(".atlas-today .subagents-trigger").click()
    card = page.locator(".subagent-card[data-subagent]").first
    expect(card).to_be_visible(timeout=40000)
    expect(card.locator(".subagent-place[data-where='host']")).to_have_text(word("Your machine", "Ваша машина"))
    expect(card).to_contain_text("MARK-helper")
    talk = page.locator(".atlas-today-talk")
    try:
        expect(talk).to_contain_text("MARK-report", timeout=40000)
    except AssertionError:
        raise AssertionError(f"the helper's report did not wake the assistant; the conversation reads: {talk.inner_text()[-800:]!r}") from None
    expect(card).to_have_attribute("data-phase", "done", timeout=20000)
    archivist = ok(host.api.get("/api/atlas/chat"))["session_id"]
    helpers = ok(host.api.get(f"/api/sessions/{archivist}/subagents"))["subagents"]
    assert [h["where"] for h in helpers] == ["host"], helpers
    box = card.bounding_box()
    assert box and box["x"] >= 8 and box["x"] + box["width"] <= 390 - 8, f"the helper's card leaves the phone's gutters: {box}"
    assert page.evaluate("() => document.documentElement.scrollWidth <= 390"), "the conversation scrolls sideways on a phone"
    shot(page, "helpers-phone")
    assert tool_names(page) == [], tool_names(page)
    # The card opens the helper's whole conversation in the ordinary chat screen.
    card.locator(".subagent-card-head").click()
    page.wait_for_url(f"**{helpers[0]['session_id']}**", timeout=15000)
    expect(page.locator("body")).to_contain_text("MARK-done", timeout=15000)

    # Deny: nothing starts.
    host.model.archivist[:] = [
        {"tool": "Helper", "args": {"task": "Разложи файлы папки Downloads по типам", "title": "Downloads MARK-host", "where": "host"}},
        {"text": "Жду вашего разрешения."},
    ]
    open_app(page, host, "/atlas")
    _ask(page, "Разбери мою папку Downloads")
    approval = page.locator(".approval-card")
    expect(approval).to_be_visible(timeout=40000)
    approval.locator("[data-action='deny']").click()
    expect(approval).to_have_count(0, timeout=15000)
    assert len(ok(host.api.get(f"/api/sessions/{archivist}/subagents"))["subagents"]) == 1, "a denied host helper was started"
    assert not errors, errors[:3]
    context.close()

    # The desktop: the card beside the conversation's column, and the four rows of Settings → Atlas, kept.
    desk = browser.new_context(**DESKTOP)
    page = desk.new_page()
    open_app(page, host, "/atlas")
    page.locator(".atlas-today .subagents-trigger").click()
    expect(page.locator(".subagent-card[data-subagent]").first).to_be_visible(timeout=20000)
    shot(page, "helpers-desktop")
    open_app(page, host, "/atlas/settings")
    group = page.locator("[data-setting='atlas.helpers']").first
    expect(group).to_be_visible(timeout=15000)
    for key in ("atlas.helpers_on", "atlas.helpers_where", "atlas.helpers_host_unasked", "atlas.helpers_usd_per_day"):
        expect(page.locator(f"[data-setting='{key}']").first).to_be_visible()
    page.locator("[data-setting='atlas.helpers_host_unasked'] [role='switch'], [data-setting='atlas.helpers_host_unasked'] input[type='checkbox']").first.click()
    page.wait_for_timeout(800)
    assert ok(host.api.get("/api/settings"))["atlas"]["helpers_host_unasked"] is True
    page.reload()
    expect(page.locator("[data-setting='atlas.helpers_host_unasked'] [role='switch'], [data-setting='atlas.helpers_host_unasked'] input[type='checkbox']").first).to_be_checked(timeout=15000)
    group.scroll_into_view_if_needed()
    shot(page, "helpers-settings-desktop")
    atlas_settings(host, helpers_host_unasked=False)
    desk.close()


__all__ = ["run"]
