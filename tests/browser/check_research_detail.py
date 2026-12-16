"""Research card and panel: waiting for a slot, wrapping up on request, the spend, the links no checked claim backs and the refused draft."""

import os

from api_stub import DEFAULT_APP
from playwright.sync_api import expect, sync_playwright
from screenshots import MESSAGES_S2, S2, ago, stub

SHOTS = os.environ.get("RESEARCH_SHOTS", "")
URL = "https://example.com/unchecked"


def run_view(**changes):
    run = dict(id="a" * 32, topic="Public libraries", preset="deep", started_at="2026-12-16T10:00:00+00:00",
               limits=dict(seconds=3600, usd=2.0, tokens=None), used=dict(seconds=600, total_tokens=482000, total_usd=1.37, total_unpriced=False),
               accounting=1, finishing=False, unverified_links=[], rejected_follow_ups={}, delivered=False, archive_failed=False,
               status="running", reason="", stage="collecting", source_count=12, synthesis="",
               tasks=[dict(status="done", question="Which libraries opened", returned=True),
                      dict(status="running", question="Funding per capita", returned=False),
                      dict(status="retired", question="Late follow-up", returned=False)])
    run.update(changes)
    return run


MONITOR = dict(
    active={}, events=[[30, "found", "s1"]], model="reader", claims_dropped={"quote_mismatch": 3, "odd_new_reason": 1},
    used=dict(tokens=120000, usd=0.4, unpriced=False, children=dict(tokens=300000, usd=0.9, unpriced=0), leader=dict(tokens=62000, usd=0.07, unpriced=0)),
    rejections=[dict(by="audit", revision="Cite the figure.", issues=[dict(kind="overstatement", quote="doubled", detail="too strong")], length=900)],
    unaudited_draft="UNAUDITED DRAFT. The libraries doubled.",
    tasks=[dict(id="t1", question="Which libraries opened", child="", status="done", returned=True, read=["s1"]),
           dict(id="t2", question="Funding per capita", child="", status="running", returned=False, read=[]),
           dict(id="t3", question="Late follow-up", child="", status="retired", returned=False, read=[])],
    sources=[dict(id="s1", title="Annual report", url="https://example.com/report", supported=True)])


def check(page, lang):
    state = dict(run=run_view(stage="queued"), posts=[])

    def respond(route):
        request = route.request
        if request.method == "POST":
            state["posts"].append(request.post_data_json)
            if request.post_data_json["action"] == "finish":
                state["run"] = dict(state["run"], finishing=True, stage="collecting")
            route.fulfill(json={"id": state["run"]["id"]})
        elif "selected=monitor" in request.url:
            route.fulfill(json=MONITOR)
        else:
            route.fulfill(json={"presets": {"deep": dict(seconds=3600)}, "models": [], "leader": "", "runs": [state["run"]]})

    page.route("**/api/**", stub)
    page.route("**/research**", respond)
    base = f"{os.environ.get('APP_URL', DEFAULT_APP)}/agents/{S2}?token=t&lang={lang}"
    page.goto(base)
    card = page.locator(".timeline .research")
    expect(card).to_be_visible()
    english = lang == "en"
    expect(card.locator("[role=status]")).to_have_text("Waiting for a free slot" if english else "Ждёт свободного места")
    expect(card).to_contain_text("482")
    expect(card).to_contain_text("$1.37")
    finish = card.get_by_role("button", name="Wrap up and deliver" if english else "Завершить и выдать ответ")
    expect(finish).to_have_count(1)
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/research-card-queued-{lang}.png")
    finish.click()
    expect(card.locator("[role=status]")).to_have_text("Wrapping up" if english else "Завершение")
    assert state["posts"][-1]["action"] == "finish"
    expect(finish).to_have_count(0)
    assert card.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/research-card-finishing-{lang}.png")

    # Stopped on its spending limit; the paused run can also be wrapped up.
    state["run"] = run_view(status="partial", stage="finished", reason="usd", accounting=0)
    page.goto(base)
    expect(card).to_contain_text("Spending limit reached" if english else "Достигнут лимит расходов")
    state["run"] = run_view(status="paused", stage="collecting", reason="tokens")
    page.goto(base)
    expect(card.get_by_role("button", name="Wrap up and deliver" if english else "Завершить и выдать ответ")).to_have_count(1)
    state["run"] = run_view(status="partial", stage="finished", reason="time_target")
    page.goto(base)
    expect(card).to_contain_text("Time target reached" if english else "Достигнута целевая длительность")
    state["run"] = run_view(status="partial", stage="finished", reason="finish")
    page.goto(base)
    expect(card).to_contain_text("Wrap up and deliver" if english else "Завершить и выдать ответ")

    # Delivered: the question stays, and the links nothing checked backs are marked apart from the answer.
    state["run"] = run_view(status="completed", stage="finished", delivered=True, unverified_links=[URL, "https://example.com/second"])
    # The host writes the question into the chat as a receipt when it hands the answer over; the card stands in for it.
    receipt = dict(role="user", seq=99, text="Public libraries", thinking="", tool_calls=[], tool_results=[], created_at=ago(minutes=1), origin="research:" + "a" * 32)
    MESSAGES_S2.append(receipt)
    page.goto(base)
    note = page.get_by_role("note", name="Links not backed by verified claims" if english else "Ссылки без подтверждённых утверждений")
    expect(note).to_be_visible()
    expect(note.locator("li")).to_have_count(2)
    expect(note).to_contain_text(URL)
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/research-card-unverified-{lang}.png")

    MESSAGES_S2.remove(receipt)

    # The detailed view: the spend broken down, the old-count note, and the refused draft folded away.
    state["run"] = run_view(status="partial", stage="finished", reason="usd", accounting=0, rejected_follow_ups={"time_target": 2, "overlap": 1})
    page.goto(base + "&panel=research")
    panel = page.locator(".dr-panel")
    expect(panel).to_be_visible()
    spend = panel.locator(".dr-spend")
    expect(spend).to_contain_text("482")
    for part in ("120", "300", "62"):
        expect(spend).to_contain_text(part)
    expect(spend.get_by_role("note")).to_have_count(1)
    expect(panel).to_contain_text("quote does not match 3" if english else "цитата не совпала 3")
    expect(panel).to_contain_text("odd_new_reason 1")
    expect(panel).to_contain_text("no time left 2" if english else "не хватает времени 2")
    details = panel.locator("details")
    expect(details).to_have_count(2)
    assert details.evaluate_all("els => els.every(e => !e.open)")
    expect(panel.locator("pre")).not_to_be_visible()
    details.nth(1).locator("summary").click()
    expect(panel.locator("pre")).to_contain_text("UNAUDITED DRAFT")
    assert panel.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/research-panel-{lang}.png")
    state["run"] = run_view(accounting=1)
    page.goto(base + "&panel=research")
    expect(panel.locator(".dr-spend").get_by_role("note")).to_have_count(0)


if __name__ == "__main__":
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("CHROMIUM", "/usr/local/bin/chromium"))
        for lang, width in (("ru", 390), ("en", 1440)):
            page = browser.new_page(viewport={"width": width, "height": 844}, is_mobile=width < 500, has_touch=width < 500)
            check(page, lang)
            page.close()
        browser.close()
