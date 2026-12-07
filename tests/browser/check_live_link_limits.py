"""A live link's limits in a real browser: the operator's window and the visitor's side of it.

The operator opens the share dialog, then the live link's window: wide on a desktop (1100 px at 1920 and
at 1366), a full-screen sheet on a phone at 390 with 16 px gutters and nothing scrolling sideways. A link
is made with a password, every role locked but the conversation's, which is opened to all of one provider
with one effort narrowed, a money and a weekly limit and no terminals, and the POST body must equal what
the host's routes take. The same link is then edited: a short password is refused by the host and the
refusal shows at the password, and a new label and limit go out as a PATCH. The visitor's page meets a
password screen (a wrong password, too many tries with the wait counted down, the right one), then a
locked model that opens no menu, what is left of the budget, and a send refused with 402.

    cd miniapp && npm run build
    mkdir -p /tmp/app-root && ln -s "$PWD/miniapp/dist" /tmp/app-root/app
    python3 tests/browser/serve_app.py 48231 /tmp/app-root &
    APP_URL=http://127.0.0.1:48231/app python3 tests/browser/check_live_link_limits.py

``SHOTS=dir`` keeps pictures of the window and the password screen. Exit 0 when every step holds.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

from playwright.sync_api import Page, expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import api_stub  # noqa: E402
from api_stub import DEFAULT_APP, VisitDoor, expect_app, folders, live_options  # noqa: E402
from screenshots import UNHANDLED  # noqa: E402  the record the installation below writes its misses to
from screenshots import stub as installation  # noqa: E402  the same invented installation the pictures are taken of

BASE = os.environ.get("APP_URL", DEFAULT_APP)
ORIGIN = BASE.rsplit("/app", 1)[0]
CHROMIUM = os.environ.get("CHROMIUM", "/usr/local/bin/chromium")
SHOTS = os.environ.get("SHOTS", "")
SESSION = "sess-live"
TOKEN = "k" * 43
PASSWORD = "plum-river-42"

WORDS = {
    "en": {"actions": "Session actions", "share": "Share…", "create": "Create live link", "set": "From a set", "high": "High", "low": "Low", "medium": "Medium", "save": "Save", "change": "Change",
           "agent": "The agent may start subagents on", "set4": "From a set (4)", "account": "Account", "accounts": "Accounts",
           "wrong": "That password is not right.", "spent": "The limit the owner set for this link is reached."},
    "ru": {"actions": "Действия с сессией", "share": "Поделиться…", "create": "Создать живую ссылку", "set": "Из набора", "high": "Высокое", "low": "Низкое", "medium": "Среднее", "save": "Сохранить", "change": "Сменить",
           "agent": "Агент может запускать субагентов на", "set4": "Из набора (4)", "account": "Аккаунт", "accounts": "Аккаунты",
           "wrong": "Пароль неверный.", "spent": "Лимит, который владелец задал для этой ссылки, исчерпан."},
}


def message(seq: int, role: str, text: str) -> dict:
    return {"role": role, "summary": False, "internal": False, "origin": "operator" if role == "user" else "", "seq": seq, "compaction": None, "headline": "", "text": text, "thinking": "",
            "tool_calls": [], "tool_results": [], "created_at": f"2026-11-28T12:00:{seq:02d}+00:00", "model": "", "provider": "", "fallback": None}


def detail() -> dict:
    return {
        "id": SESSION, "title": "Меню пекарни на зиму", "status": "idle", "error": "", "run_id": None, "workspace": "/workspace", "workspace_name": "ws", "workspace_own": True,
        "workspace_sessions": [], "pending": None, "model": "Claude Opus 5", "provider": "claude",
        "project": {"id": "p", "name": "Bakery", "folders": folders("/workspace"), "settings": {}},
        "configured_model": "claude-opus-5", "effective_model": "claude-opus-5", "fallback": None, "thinking": True, "reasoning_effort": "high", "yagni": False, "brief": "",
        "tools_off": [], "loop": None, "services": [], "subagents": [], "usage": {}, "context": None,
        "messages": [message(1, "user", "Составь меню на зиму."), message(2, "assistant", "Вот черновик: хлеб, кофе, штрудель.")],
    }


DOOR: VisitDoor | None = None
SENDS: list[int] = []


def stub(route) -> None:  # type: ignore[no-untyped-def]
    req = route.request
    rel = req.url.split("?", 1)[0]
    rel = rel[rel.index("/api/"):]

    def answer(body: object, status: int = 200) -> None:
        route.fulfill(status=status, content_type="application/json", body=json.dumps(body))

    if DOOR is not None and f"/v/{TOKEN}/" in req.url:
        sent = json.loads(req.post_data) if req.post_data else None
        opened = DOOR.answer(req.method, rel, sent)
        if opened is not None:
            if opened[0] == 402:
                SENDS.append(402)
            return answer(opened[1], opened[0])
    if rel.endswith("/stream"):
        return route.fulfill(status=200, content_type="text/event-stream", body="event: hello\ndata: {}\n\n")
    if rel == f"/api/sessions/{SESSION}/messages" and req.method == "POST":
        SENDS.append(200)
        return answer({"run_id": "r2", "receipt": {"status": "queued"}})
    if req.method == "GET" and rel == f"/api/sessions/{SESSION}":
        return answer(detail())
    if rel.startswith(f"/api/sessions/{SESSION}/live-shares"):
        parts = rel.split("/")
        status, _kind, body = api_stub.LIVE.answer(req.method, SESSION, parts[5] if len(parts) > 5 else "", json.loads(req.post_data) if req.post_data else None)
        return route.fulfill(status=status, content_type="application/json", body=body)
    if req.method == "GET" and rel.startswith(f"/api/sessions/{SESSION}/") and rel.split("/")[-1] in ("tasks", "terminals", "attachments", "canvases", "notes"):
        return answer([] if rel.endswith(("canvases", "notes")) else {"attachments": []} if rel.endswith("attachments") else [])
    return installation(route)


def shot(page: Page, name: str, at: str = "") -> None:
    """A picture; ``at`` names a section of the window to scroll to first (its top otherwise stays where the steps left it)."""
    if not SHOTS:
        return
    if at:
        page.evaluate("(s) => { const el = document.querySelector(`[data-live-window] [data-section='${s}']`); const box = el && (el.closest('.live-win-body') && getComputedStyle(el.closest('.live-win-body')).overflowY === 'auto' ? el.closest('.live-win-body') : el.closest('.sheet-body')); if (el && box) box.scrollTop = el.offsetTop - (box === el.closest('.live-win-body') ? 0 : 0) - 8; }", at)
    page.wait_for_timeout(450)
    Path(SHOTS).mkdir(parents=True, exist_ok=True)
    page.screenshot(path=f"{SHOTS}/{name}.png")


def press(locator) -> None:  # type: ignore[no-untyped-def]
    """A click on a control of the window brought to the middle first: on a phone the decision's foot is
    pinned over the bottom of the screen, and a control scrolled just into view sits under it."""
    locator.evaluate("el => el.scrollIntoView({block: 'center'})")
    try:
        locator.click(timeout=3000)
    except Exception:
        if SHOTS:
            locator.page.screenshot(path=f"{SHOTS}/debug-press.png")
        raise


def open_window(page: Page, words: dict[str, str]) -> None:
    page.get_by_role("button", name=words["actions"], exact=True).click()
    page.wait_for_selector(".ph-session-menu, [role='menu']", timeout=5000)
    sheet = page.locator(".ph-session-menu")
    if sheet.count():
        sheet.get_by_role("button", name=words["share"], exact=True).click()
    else:
        page.get_by_role("menuitem", name=words["share"], exact=True).click()
    page.locator(".live-links").get_by_role("button", name=words["create"]).click()
    page.wait_for_selector("[data-live-window] .live-role", timeout=10000)


def check_layout(page: Page, width: int, problems: list[str]) -> None:
    box = page.locator(".sheet.live-sheet").bounding_box()
    assert box, "the window is not drawn"
    want = 390 if width < 1024 else 1100
    if abs(box["width"] - want) > 1:
        problems.append(f"{width}: the window is {box['width']:.0f} px wide, not {want}")
    scroll = page.evaluate("() => Math.max(document.documentElement.scrollWidth - innerWidth, ...[...document.querySelectorAll('.live-sheet .sheet-body, .live-win-body, .live-win')].map(e => e.scrollWidth - e.clientWidth))")
    if scroll > 0:
        problems.append(f"{width}: something scrolls sideways by {scroll} px")
    if width < 1024:
        for selector in (".live-sec-title", ".live-role", ".live-pw", ".live-win-listhead"):
            edge = page.locator(selector).first.bounding_box()
            if edge and (edge["x"] < 16 - 0.5 or edge["x"] + edge["width"] > width - 16 + 0.5):
                problems.append(f"{width}: {selector} leaves the 16 px gutters ({edge['x']:.0f}..{edge['x'] + edge['width']:.0f})")


def expected_create(words: dict[str, str]) -> dict:
    """The POST the window must build for the link the check fills in, in the shape the host's routes take.

    The conversation stays on its own model with Low and Medium added to its High (the value's own effort,
    which stays in) and all of Codex beside it. The subagents keep the session's present list but for
    DeepSeek, with GPT-6 Codex narrowed to High and Opus held to one account (the last one pressed: a helper's
    model takes one); the quick agent keeps its list, where the value's own
    preset adds nothing to the value and so is not written."""
    options = live_options()
    roles = {role["id"]: {key: role["current"][key] for key in ("preset", "effort", "account")} | {"allowed": []} for role in options["roles"]}
    codex = [p["id"] for p in options["roles"][0]["presets"] if p["provider"] == "codex"]
    roles["main"]["allowed"] = [{"preset": "claude-opus-5", "accounts": ["acc-100"], "efforts": ["high", "low", "medium"]}] + [
        {"preset": pid, "accounts": [], "efforts": ["high"] if pid == "gpt-6-codex" else []} for pid in codex]
    roles["subagents"]["allowed"] = [{"preset": "claude-sonnet-5", "accounts": ["acc-100"], "efforts": []}, {"preset": "claude-opus-5", "accounts": ["acc-team"], "efforts": []},
                                     {"preset": "gpt-6-codex", "accounts": [], "efforts": ["high"]}]
    roles["quick"]["allowed"] = [{"preset": "gem-3-flash", "accounts": [], "efforts": []}]
    # The new policy fields, written every time: no commands for the agent and the files read only (both
    # chosen below; a container session starts at all) and unpriced models refused under the money limit
    # (the default of a new link).
    return {"expires_hours": 24, "label": "Анна — меню", "password": PASSWORD,
            "policy": {"roles": roles, "budget_usd": 5, "budget_weekly_pct": 3, "terminals": "none", "shell": "none", "files": "read", "allow_unpriced": False}}


def operator(browser, lang: str, width: int, height: int, scheme: str, problems: list[str], full: bool) -> None:  # type: ignore[no-untyped-def]
    words = WORDS[lang]
    api_stub.LIVE = api_stub.LiveLinks()
    context = browser.new_context(viewport={"width": width, "height": height})
    page = context.new_page()
    page.route("**/api/**", stub)
    page.goto(f"{BASE}/agents/{SESSION}?token=t&scheme={scheme}&lang={lang}")
    page.wait_for_selector(".composer", timeout=15000)
    open_window(page, words)
    check_layout(page, width, problems)
    window = page.locator("[data-live-window]")
    if not full:
        shot(page, f"window-new-{width}-{scheme}-{lang}")
        context.close()
        return
    window.locator("#live-label").fill("Анна — меню")
    window.locator("#live-password").fill(PASSWORD)
    main = window.locator(".live-role[data-role='main']")
    press(main.get_by_role("radio", name=words["set"]))
    press(main.locator(".live-allowed-prov[data-prov='codex']"))
    main.locator(".live-allowed-provall input").evaluate("el => el.scrollIntoView({block: 'center'})")
    main.locator(".live-allowed-provall input").check()
    # The whole word: "Extra high" and "Очень высокое" hold "High" and "Высокое" too.
    press(main.locator(".live-allowed-row[data-preset='gpt-6-codex'] .live-chipbtn", has_text=re.compile(f"^{words['high']}$")))
    # The conversation's own model is a member of the set like any other: its High is the value's and stays
    # pressed, and Low and Medium join it.
    press(main.locator(".live-allowed-prov[data-prov='claude']"))
    own = main.locator(".live-allowed-row[data-preset='claude-opus-5']")
    expect(own.locator(".live-allowed-main input")).to_be_disabled()
    expect(own.locator(".live-chipbtn.own", has_text=re.compile(f"^{words['high']}$"))).to_be_disabled()
    expect(own.locator(".live-chipbtn.own", has_text=re.compile(f"^{words['high']}$"))).to_have_attribute("aria-pressed", "true")
    press(own.locator(".live-chipbtn", has_text=words["low"]))
    press(own.locator(".live-chipbtn", has_text=words["medium"]))
    expect(main.get_by_role("radio", name=words["set4"])).to_be_checked()
    # The subagents' set is the agent's to choose from, and says so; it opens with the session's list.
    helpers = window.locator(".live-role[data-role='subagents']")
    expect(helpers.locator(".live-role-choice-label")).to_have_text(words["agent"])
    expect(helpers.locator(".live-allowed-row[data-preset='claude-sonnet-5'] .live-allowed-main input")).to_be_checked()
    press(helpers.locator(".live-allowed-prov[data-prov='openrouter']"))
    press(helpers.locator(".live-allowed-row[data-preset='or-deepseek-v4'] .live-allowed-main input"))
    press(helpers.locator(".live-allowed-prov[data-prov='codex']"))
    press(helpers.locator(".live-allowed-row[data-preset='gpt-6-codex'] .live-chipbtn", has_text=re.compile(f"^{words['high']}$")))
    # A helper's model runs on one account, as the agent never chooses one: a single choice, "Any" first, and
    # the value's own preset offers none (it runs on the value's account). The conversation keeps several.
    press(helpers.locator(".live-allowed-prov[data-prov='claude']"))
    opus = helpers.locator(".live-allowed-row[data-preset='claude-opus-5']")
    accounts = opus.get_by_role("radiogroup", name=words["account"])
    expect(accounts.get_by_role("radio").first).to_have_attribute("aria-checked", "true")
    press(accounts.get_by_role("radio", name="$200", exact=True))
    press(accounts.get_by_role("radio", name="$200 команда", exact=True))
    checked = accounts.locator("[role=radio][aria-checked=true]").all_inner_texts()
    if checked != ["$200 команда"]:
        problems.append(f"a helper's model holds several accounts: {checked}")
    if helpers.locator(".live-allowed-row[data-preset='claude-sonnet-5'] .live-chips[aria-label]").filter(has_text="$100").count():
        problems.append("the value's own preset of a helper role offers accounts")
    if main.locator(".live-allowed-row[data-preset='claude-opus-5']").get_by_role("group", name=words["accounts"]).count() != 1:
        problems.append("the conversation's own model lost its several accounts")
    if window.locator(".live-role[data-role='vision'] .live-allowed").count():
        problems.append("the role nobody chooses in offers a set")
    window.locator("#live-limit-usd").fill("5")
    window.locator("#live-limit-pct").fill("3")
    # Beside each limit, whether it can count the chosen models: every metered model here has a price, and
    # the subscription's share is read from its windows.
    expect(window.locator("[data-limit='usd'] [data-measure='all']")).to_have_count(1)
    expect(window.locator("[data-limit='pct'] [data-measure='readings']")).to_have_count(1)
    if window.locator("[data-allow-unpriced]").count():
        problems.append("the unpriced box is offered with no unpriced model chosen")
    choose(window, "terminals", "none")
    # A container session's agent keeps its commands and its files unless the operator takes them away, and
    # nothing warns.
    expect(window.locator("[data-live-row='shell']")).to_have_attribute("data-value", "all")
    expect(window.locator("[data-live-row='files']")).to_have_attribute("data-value", "all")
    if window.locator("[data-shell-host]").count():
        problems.append("a container session's window warns that commands run on the operator's computer")
    choose(window, "shell", "none")
    choose(window, "files", "read")
    summary = window.locator("[data-live-summary]").inner_text()
    if not summary.strip():
        problems.append("the summary strip is empty")
    page.locator(".live-win-body, .live-sheet .sheet-body").evaluate_all("els => els.forEach(e => { e.scrollTop = 0; })")
    shot(page, f"window-filled-{width}-{scheme}-{lang}")
    shot(page, f"window-filled-models-{width}-{scheme}-{lang}", at="models")
    shot(page, f"window-filled-limits-{width}-{scheme}-{lang}", at="limits")
    if SHOTS:
        page.locator(".live-role[data-role='subagents']").evaluate("el => el.scrollIntoView({block: 'start'})")
        shot(page, f"window-filled-helpers-{width}-{scheme}-{lang}")
    window.locator(".live-save").click()
    deadline = time.monotonic() + 5
    while not api_stub.LIVE.writes and time.monotonic() < deadline:
        page.wait_for_timeout(50)
    if not api_stub.LIVE.writes:
        problems.append("no POST was sent")
        context.close()
        return
    method, _link, body = api_stub.LIVE.writes[0]
    want = expected_create(words)
    if method != "POST" or body != want:
        problems.append(f"the POST body differs from the shape the host takes:\n  sent {json.dumps(body, ensure_ascii=False)}\n  want {json.dumps(want, ensure_ascii=False)}")
    # The new link is chosen in the list, and its settings open for editing.
    expect(window.locator(".live-win-row.on")).to_have_count(1)
    expect(window.locator(".live-pw[data-password='set']")).to_be_visible()
    press(window.locator(".live-pw-change"))
    window.locator("#live-password").fill("abc")
    window.locator(".live-save").click()
    expect(window.locator(".live-pw .field-error")).to_be_visible()
    window.locator("#live-password").fill("")
    press(window.get_by_role("button", name="Keep the current one" if lang == "en" else "Оставить текущий"))
    window.locator("#live-label").fill("Анна — зимнее меню")
    window.locator("#live-limit-usd").fill("7,5")
    window.locator(".live-save").click()
    deadline = time.monotonic() + 5
    while len([w for w in api_stub.LIVE.writes if w[0] == "PATCH"]) < 2 and time.monotonic() < deadline:
        page.wait_for_timeout(50)
    patches = [w for w in api_stub.LIVE.writes if w[0] == "PATCH"]
    if len(patches) < 2:
        problems.append(f"the edit sent {len(patches)} PATCH(es), wanted the refused one and the saved one")
    else:
        refused, saved = patches[0][2], patches[1][2]
        if refused.get("password") != "abc":
            problems.append(f"the refused PATCH did not carry the short password: {refused}")
        if saved.get("label") != "Анна — зимнее меню" or saved.get("policy", {}).get("budget_usd") != 7.5 or "password" in saved or "clear_password" in saved:
            problems.append(f"the saved PATCH is not the edit: {saved}")
    page.locator(".live-win-body, .live-sheet .sheet-body").evaluate_all("els => els.forEach(e => { e.scrollTop = 0; })")
    shot(page, f"window-edit-{width}-{scheme}-{lang}")
    shot(page, f"window-edit-limits-{width}-{scheme}-{lang}", at="limits")
    context.close()


def choose(window, row: str, value: str) -> None:  # type: ignore[no-untyped-def]
    """One choice of a settings row of the window (commands, files, terminals), pressed by its value."""
    found = window.locator(f"[data-live-row='{row}']")
    found.evaluate("el => el.scrollIntoView({block: 'center'})")
    labels = {"terminals": {"all": ("All", "Все"), "container": ("In the container", "В контейнере"), "none": ("None", "Нет")},
              "shell": {"all": ("On", "Включены"), "container": ("In the container", "В контейнере"), "none": ("Off", "Выключены")},
              "files": {"all": ("Change", "Менять"), "read": ("Read", "Читать"), "none": ("None", "Нет")}}[row][value]
    found.get_by_role("radio", name=labels[1] if found.page.evaluate("document.documentElement.lang") == "ru" else labels[0], exact=True).click()
    expect(found).to_have_attribute("data-value", value)


def host_session(browser, lang: str, width: int, height: int, problems: list[str]) -> None:  # type: ignore[no-untyped-def]
    """A conversation in a host folder: the window says in plain words that the agent's commands run on the
    operator's computer, starts with them off, offers no "only in the container", and a model with no price
    in the chosen set is named beside the money limit with the box that lets it run."""
    words = WORDS[lang]
    api_stub.LIVE = api_stub.LiveLinks()
    api_stub.LIVE.place = "host"
    context = browser.new_context(viewport={"width": width, "height": height})
    page = context.new_page()
    page.route("**/api/**", stub)
    page.goto(f"{BASE}/agents/{SESSION}?token=t&scheme=dark&lang={lang}")
    page.wait_for_selector(".composer", timeout=15000)
    open_window(page, words)
    window = page.locator("[data-live-window]")
    expect(window.locator("[data-shell-host]")).to_be_visible()
    expect(window.locator("[data-live-row='shell']")).to_have_attribute("data-value", "none")
    # The operator's own files: a new link reads them and changes none, said in the row's sentence.
    expect(window.locator("[data-live-row='files']")).to_have_attribute("data-value", "read")
    if window.locator("[data-live-row='shell'] [role=radio]").count() != 2:
        problems.append("a host session is offered commands only in a container")
    main = window.locator(".live-role[data-role='main']")
    press(main.get_by_role("radio", name=words["set"]))
    press(main.locator(".live-allowed-prov[data-prov='yandex']"))
    press(main.locator(".live-allowed-row[data-preset='ya-gpt-6-pro'] .live-allowed-main input"))
    window.locator("#live-limit-usd").fill("2")
    measure = window.locator("[data-limit='usd'] [data-measure='unpriced']")
    expect(measure).to_contain_text("yandex/yandexgpt-6-pro")
    allow = window.locator("[data-allow-unpriced] input")
    expect(allow).not_to_be_checked()
    # A visitor's voice note is the same question as an unpriced model: heard by a local model only, and said so.
    voice = {"en": "voice note is heard only by a local model", "ru": "только локальная модель"}[lang]
    expect(measure).to_contain_text(voice)
    page.locator("[data-live-window] [data-section='terminals']").evaluate("el => el.scrollIntoView({block: 'start'})")
    shot(page, f"gaps-window-shell-host-{width}-dark-{lang}")
    page.locator("[data-live-window] [data-section='limits']").evaluate("el => el.scrollIntoView({block: 'start'})")
    shot(page, f"gaps-window-limits-unpriced-{width}-dark-{lang}")
    page.locator("[data-live-window] .live-role[data-role='translation']").evaluate("el => el.scrollIntoView({block: 'start'})")
    shot(page, f"gaps-window-service-roles-{width}-dark-{lang}")
    allow.check()
    expect(measure).to_contain_text({"en": "is not counted", "ru": "не учитывается"}[lang])
    window.locator(".live-save").click()
    deadline = time.monotonic() + 5
    while not api_stub.LIVE.writes and time.monotonic() < deadline:
        page.wait_for_timeout(50)
    body = api_stub.LIVE.writes[0][2] if api_stub.LIVE.writes else {}
    policy = body.get("policy") or {}
    if (policy.get("shell"), policy.get("files"), policy.get("allow_unpriced"), policy.get("budget_usd")) != ("none", "read", True, 2):
        problems.append(f"the host session's POST does not carry no commands and unpriced allowed: {json.dumps(policy, ensure_ascii=False)[:400]}")
    for role in ("translation", "service"):
        kept = (policy.get("roles") or {}).get(role)
        if not kept or kept.get("allowed"):
            problems.append(f"the {role} role is not written locked to its value: {kept}")
    context.close()


def old_link(browser, lang: str, width: int, height: int, problems: list[str]) -> None:  # type: ignore[no-untyped-def]
    """A link saved before unpriced models could be refused, under a money limit: the list marks it, its
    window says that such models run uncounted, and one press saves it refusing them."""
    words = WORDS[lang]
    api_stub.LIVE = api_stub.LiveLinks()
    roles = {role["id"]: {key: role["current"][key] for key in ("preset", "effort", "account")} | {"allowed": []} for role in live_options()["roles"]}
    api_stub.LIVE.links[SESSION] = [{"id": "shr_old", "url": f"{api_stub.LiveLinks.BASE}/v/{'k' * 43}/", "created_at": "2026-11-20T10:00:00+00:00", "expires_at": None,
                                     "revoked_at": None, "active": True, "last_seen_at": None, "connections": 0, "visitors": [], "label": "Старая ссылка",
                                     "has_password": True, "policy": {"roles": roles, "budget_usd": 3, "terminals": "none"}, "spent": {"usd": 0.4, "weekly_pct": 0}}]
    context = browser.new_context(viewport={"width": width, "height": height})
    page = context.new_page()
    page.route("**/api/**", stub)
    page.goto(f"{BASE}/agents/{SESSION}?token=t&scheme=dark&lang={lang}")
    page.wait_for_selector(".composer", timeout=15000)
    page.get_by_role("button", name=words["actions"], exact=True).click()
    page.wait_for_selector(".ph-session-menu, [role='menu']", timeout=5000)
    sheet = page.locator(".ph-session-menu")
    (sheet.get_by_role("button", name=words["share"], exact=True) if sheet.count() else page.get_by_role("menuitem", name=words["share"], exact=True)).click()
    page.locator(".live-links .live-open-settings").first.click()
    window = page.locator("[data-live-window]")
    expect(window.locator(".live-win-row[data-link='shr_old'] [data-unpriced-old]")).to_have_count(1, timeout=10000)
    warning = window.locator(".live-unpriced-old")
    expect(warning).to_be_visible()
    warning.evaluate("el => el.scrollIntoView({block: 'center'})")
    shot(page, f"window-unpriced-old-{width}-dark-{lang}")
    press(warning.locator(".live-unpriced-fix"))
    deadline = time.monotonic() + 5
    while not api_stub.LIVE.writes and time.monotonic() < deadline:
        page.wait_for_timeout(50)
    sent = api_stub.LIVE.writes[0][2] if api_stub.LIVE.writes else {}
    if (api_stub.LIVE.writes[0][0] if api_stub.LIVE.writes else "") != "PATCH" or (sent.get("policy") or {}).get("allow_unpriced") is not False:
        problems.append(f"the one press did not save the old link refusing unpriced models: {json.dumps(sent, ensure_ascii=False)[:300]}")
    expect(window.locator(".live-unpriced-old")).to_have_count(0, timeout=5000)
    expect(window.locator("[data-unpriced-old]")).to_have_count(0)
    context.close()


def visitor(browser, lang: str, width: int, height: int, problems: list[str]) -> None:  # type: ignore[no-untyped-def]
    global DOOR
    words = WORDS[lang]
    limits = {"roles": {"main": {"preset": "claude-opus-5", "effort": "high", "account": "", "allowed": []}},
              "budget": {"usd": {"limit": 5, "spent": 1.2}, "weekly_pct": None}, "terminals": "none"}
    DOOR = VisitDoor(SESSION, "Меню пекарни на зиму", password=PASSWORD, limits=limits, tries=3, retry_after=3)
    SENDS.clear()
    context = browser.new_context(viewport={"width": width, "height": height})
    page = context.new_page()
    page.route("**/api/**", stub)
    page.goto(f"{ORIGIN}/v/{TOKEN}/?lang={lang}&scheme=dark")
    form = page.locator("[data-unlock]")
    expect(form).to_be_visible(timeout=15000)
    if page.evaluate("document.documentElement.scrollWidth - innerWidth") > 0:
        problems.append(f"{width}: the password screen scrolls sideways")
    if "Меню" in page.content():
        problems.append("the password screen shows the conversation's title before unlocking")
    shot(page, f"visitor-lock-{width}-{lang}")
    field = page.locator("#visit-password")
    field.fill("nope")
    page.locator(".visit-lock-open").click()
    expect(page.locator("#visit-lock-problem")).to_have_text(words["wrong"])
    field.fill("still-wrong")
    page.locator(".visit-lock-open").click()
    page.wait_for_timeout(200)
    field.fill("third-wrong")
    page.locator(".visit-lock-open").click()
    expect(page.locator(".visit-lock-open")).to_be_disabled()
    expect(page.locator(".visit-lock-open")).to_contain_text("3" if lang == "en" else "3")
    shot(page, f"visitor-lock-slow-{width}-{lang}")
    expect(page.locator(".visit-lock-open")).to_be_enabled(timeout=6000)
    field.fill(PASSWORD)
    page.locator(".visit-lock-open").click()
    expect(page.locator(".visit-bar")).to_be_visible(timeout=10000)
    # The model is locked: shown, with no menu behind it.
    expect(page.locator(".composer .model-select.locked")).to_be_visible(timeout=10000)
    expect(page.locator(".composer button.model-select")).to_have_count(0)
    expect(page.locator("[data-budget-left]")).to_contain_text("$3.80")
    if page.locator(".visit.no-terminals").count() != 1:
        problems.append("the visitor's page does not know terminals are off")
    DOOR.spent = True
    page.locator(".composer .composer-field").fill("Ещё один вопрос")
    page.locator(".composer .roundbtn.primary").click()
    expect(page.locator(".visit-spent")).to_contain_text(words["spent"], timeout=5000)
    if 402 not in SENDS:
        problems.append("the send was never refused with 402")
    shot(page, f"visitor-spent-{width}-{lang}")
    context.close()
    DOOR = None


def run() -> int:
    expect_app(BASE)
    problems: list[str] = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=CHROMIUM, headless=True, args=["--no-sandbox"])
        operator(browser, "ru", 1920, 1080, "dark", problems, full=True)
        operator(browser, "en", 1920, 1080, "dark", problems, full=True)
        operator(browser, "ru", 1366, 768, "dark", problems, full=True)
        operator(browser, "ru", 390, 844, "dark", problems, full=True)
        operator(browser, "ru", 1920, 1080, "light", problems, full=True)
        host_session(browser, "ru", 1920, 1080, problems)
        host_session(browser, "ru", 390, 844, problems)
        old_link(browser, "ru", 1920, 1080, problems)
        old_link(browser, "en", 390, 844, problems)
        visitor(browser, "ru", 1920, 1080, problems)
        visitor(browser, "ru", 390, 844, problems)
        browser.close()
    for problem in problems:
        print(f"FAIL {problem}")
    missed = UNHANDLED.report()
    if problems or missed:
        return 1
    print("live link limits: ok")
    return 0


if __name__ == "__main__":
    sys.exit(run())
