"""Every Atlas screen and state photographed, for a person to look at.

The automated checks read the DOM; this tool only takes pictures, because the faults the operator met
in the mode (a QR that did not draw, pale text, a composer below a phone's fold, a slug where a title
belongs) were each found by eye after every check had passed. Two sets:

- ``stub``: the shared stub with its rich vault (300 pages, long Russian titles, a signed-in Telegram,
  imports by the clock), every state set on the stub in this process before the page is opened:
  empty, loading, failed, filled, sensitive, archived, unsettled, each sign-in step, each import state,
  the try-a-day result. Needs a served build:

      APP_URL=http://127.0.0.1:<port>/app python tests/browser/atlas_shots.py stub <folder>

- ``host``: a real host from this tree, filled by the end-to-end check's parts (episodes with quotes,
  link pages looked up, a journal, nudges, a brief, an import with a range), then walked by the same
  screens with the slugs the host made:

      python tests/browser/atlas_shots.py host <folder>

Each state is taken on a phone (390 x 844) and at 1920 x 1080, dark, Russian; the main ones also at
1366 x 768 and in English; the first state of each screen once in light. ``ONLY`` keeps the states whose
name contains one of its comma-separated words. Pictures are ``review-<set>-<state>-<size>-<scheme>-<lang>.png``.
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1]))

from playwright.sync_api import Browser, Page, Route, sync_playwright  # noqa: E402

CHROMIUM = os.environ.get("CHROMIUM") or None
ONLY = [w for w in os.environ.get("ONLY", "").split(",") if w]

PHONE = (390, 844)
WIDE = (1920, 1080)
LAPTOP = (1366, 768)


@dataclass
class State:
    """One picture's worth of a screen: where it is, what is set before it is opened, what is done on it."""

    name: str
    path: str
    screen: str
    main: bool = False
    before: Callable[[], Any] | None = None
    after: Callable[[], Any] | None = None
    act: Callable[[Page], Any] | None = None
    wait: str = ""
    hold: str = ""
    """A regular expression of API paths left unanswered, for a loading state."""
    fail: str = ""
    """A regular expression of API paths answered 500, for a failed state."""
    sizes: list[tuple[int, int]] = field(default_factory=lambda: [PHONE, WIDE])


TALL = int(os.environ.get("TALL", "0") or 0)
"""A window this tall instead of the usual sizes, phone and wide, dark, Russian: a settings page or a list is then
seen whole in one picture, where the usual window shows its first screen only."""


def shots_for(state: State, first: bool) -> list[tuple[tuple[int, int], str, str]]:
    if TALL:
        return [((PHONE[0], TALL), "dark", "ru"), ((WIDE[0], TALL), "dark", "ru")]
    out = [(size, "dark", "ru") for size in state.sizes]
    if state.main:
        out += [(LAPTOP, "dark", "ru"), (WIDE, "dark", "en")]
    if first:
        out.append((WIDE, "light", "ru"))
    return out


def answering(state: State, route: Callable[[Route], Any] | None) -> Callable[[Route], Any]:
    """The page's API: held or failed where the state says, the given answer otherwise."""
    def answer(r: Route) -> Any:
        rel = r.request.url.split("?", 1)[0]
        rel = rel[rel.index("/api/"):] if "/api/" in rel else rel
        if state.hold and re.search(state.hold, rel):
            return None
        if state.fail and re.search(state.fail, rel):
            return r.fulfill(status=500, content_type="application/json", body='{"detail": "The vault could not be read"}')
        if route is not None:
            return route(r)
        return r.fallback()
    return answer


def walk(browser: Browser, base: str, query: str, states: list[State], out: Path, label: str,
         route: Callable[[Route], Any] | None = None, init: str = "") -> list[str]:
    """Each state at each of its sizes; answers the names of the pictures taken."""
    out.mkdir(parents=True, exist_ok=True)
    taken: list[str] = []
    seen: set[str] = set()
    for state in states:
        first = state.screen not in seen
        seen.add(state.screen)
        if ONLY and not any(word in state.name for word in ONLY):
            continue
        for (width, height), scheme, lang in shots_for(state, first):
            phone = width < 500
            context = browser.new_context(viewport={"width": width, "height": height}, color_scheme=scheme, is_mobile=phone, has_touch=phone,
                                          locale="ru-RU" if lang == "ru" else "en-US")
            if init:
                context.add_init_script(init)
            page = context.new_page()

            page.route("**/api/**", answering(state, route))
            if state.before:
                state.before()
            try:
                joiner = "&" if "?" in state.path else "?"
                page.goto(f"{base}{state.path}{joiner}{query}lang={lang}")
                if state.wait:
                    page.wait_for_selector(state.wait, timeout=15000)
                page.wait_for_timeout(700 if state.hold else 1200)
                if state.act:
                    state.act(page)
                    page.wait_for_timeout(600)
                name = f"review-{label}-{state.name}-{width}-{scheme}-{lang}.png"
                page.screenshot(path=str(out / name))
                taken.append(name)
            except Exception as exc:  # noqa: BLE001 — one state that will not draw is itself a finding; the walk goes on
                print(f"  {state.name} {width} {scheme} {lang}: {str(exc).splitlines()[0]}")
            finally:
                if state.after:
                    state.after()
                context.close()
    return taken


def removal_card(page: Page) -> None:
    """The assistant's proposal in the conversation, scrolled into view."""
    page.locator("[data-removal]").first.scroll_into_view_if_needed()


def strike_list(page: Page) -> None:
    page.locator("[data-action='strike-list']").first.click()
    page.locator("[data-part='strike-list'] [data-slug]").nth(1).locator("input").click()
    page.locator("[data-strike]").first.scroll_into_view_if_needed()


def removal_list(page: Page) -> None:
    page.locator("[data-action='removal-list']").first.click()
    page.locator("[data-part='removal-list'] [data-slug]").nth(2).locator("input").click()
    page.locator("[data-removal]").first.scroll_into_view_if_needed()


def pick_pages(page: Page) -> None:
    page.locator("[data-action='wiki-pick']").click()
    for index in range(4):
        page.locator(".atlas-tree-row.picking").nth(index).locator("input").click()


def remove_picked(page: Page) -> None:
    pick_pages(page)
    page.locator("[data-action='wiki-remove']").click()
    page.locator(".atlas-removal-sheet [data-removal]").wait_for()
    page.locator(".atlas-removal-sheet [data-action='removal-list']").click()


def pick_sources(page: Page) -> None:
    page.locator("[data-action='sources-pick']").click()
    for index in range(3):
        page.locator(".atlas-srclist-row.picking").nth(index).locator("input").click()
    page.locator("[data-action='sources-remove']").click()
    page.locator(".atlas-removal-sheet [data-removal]").wait_for()


def stub_states() -> list[State]:
    import check_atlas_rich
    from api_stub import ATLAS

    nodes = ATLAS.nodes
    longest = max(nodes.values(), key=lambda n: len(n["title"]))["slug"]
    sensitive = next(n["slug"] for n in nodes.values() if n["sensitivity"] == "sensitive")
    archived = next(n["slug"] for n in nodes.values() if n["kind"] == "decision")
    unsettled = next(n["slug"] for n in nodes.values() if n["kind"] == "thought" and n["slug"] != archived)
    episodes = ATLAS._episodes()
    drop = next(iter(ATLAS.drops.values()))["id"] if getattr(ATLAS, "drops", None) else ""
    tg = ATLAS.telegram

    def mark(slug: str, **front: Any) -> tuple[Callable[[], None], Callable[[], None]]:
        kept = dict(nodes[slug]["frontmatter"])
        return (lambda: nodes[slug]["frontmatter"].update(front)), (lambda: (nodes[slug]["frontmatter"].clear(), nodes[slug]["frontmatter"].update(kept)))

    def flag(name: str) -> tuple[Callable[[], None], Callable[[], None]]:
        return (lambda: setattr(ATLAS, name, True)), (lambda: setattr(ATLAS, name, False))

    def signed_out() -> None:
        tg.logged_in = False
        tg.login = tg._login("idle")

    def signed_in() -> None:
        tg.logged_in = True
        tg.login = tg._login("done", method="qr")
        tg.jobs[:] = [j for j in tg.jobs if j["status"] == "done"][:2]

    def login(state: str, **extra: Any) -> Callable[[], None]:
        def set_it() -> None:
            tg.logged_in = False
            if state == "qr_waiting":
                from atlas_stub import _qr_svg

                tg.qr_started = datetime.now(UTC) + timedelta(days=1)  # never "scanned" while photographed
                tg.login = tg._login(state, method="qr", qr_svg=_qr_svg(1), expires_at=(datetime.now(UTC) + timedelta(seconds=25)).isoformat())
            else:
                tg.login = tg._login(state, **extra)
        return set_it

    def importing(status: str, at: int, total: int = 4200) -> Callable[[], None]:
        def set_it() -> None:
            signed_in()
            now = datetime.now(UTC)
            job = {"id": f"job-{status}", "chat_id": "saved", "chat_title": "Saved Messages", "source_kind": "tg_saved", "status": "running",
                   "total_estimated": total, "processed_count": at, "last_message_id": 91234 - at, "flood_wait_seconds": 0, "flood_wait_until": None,
                   "include_media": True, "max_file_mb": 25, "since_date": "2026-03-01", "total_known": True, "first_message_at": None, "last_message_at": None,
                   "stats": {}, "skipped": [], "error": "", "created_at": now.isoformat(), "updated_at": now.isoformat(),
                   "_since": now, "_base": at, "_waited": status != "flood"}
            tg.jobs.append(job)
            tg._job_view(job)
            if status == "paused":
                tg._freeze(job)
                job["status"] = "paused"
            if status == "failed":
                tg._freeze(job)
                job["status"] = "failed"
                job["error"] = "Telegram ended the session: sign in again"
        return set_it

    def try_day(page: Page) -> None:
        page.locator("[data-action='tg-try-day']").first.click()
        page.locator("[data-action='tg-dry-run']").first.click()
        page.wait_for_selector(".atlas-dry-result", timeout=10000)
        page.locator(".atlas-dry-result").first.scroll_into_view_if_needed()

    def tab(name: str) -> Callable[[Page], None]:
        def press(page: Page) -> None:
            page.locator("button, [role=tab], [role=radio]", has_text=re.compile(name, re.I)).first.click(timeout=5000)
        return press

    def capture(page: Page) -> None:
        page.keyboard.press("Control+Shift+Space")
        page.wait_for_selector(".atlas-capture-field", timeout=5000)
        page.locator(".atlas-capture-field").fill("Позвонить Марине насчёт сметы на кухню до пятницы, и спросить про плитку 30×60")

    blank_on, blank_off = flag("blank")
    rich_on, rich_off = check_atlas_rich.seeded()

    def busy_on() -> None:
        rich_on()
        ATLAS.helper_waiting = True

    def busy_off() -> None:
        rich_off()
        ATLAS.helper_waiting = False

    def to_end(page: Page) -> None:
        page.locator(".atlas-today .subagents-trigger").wait_for(timeout=10000)
        page.locator("[data-removal]").first.scroll_into_view_if_needed()
    empty_on, empty_off = flag("empty")
    arch_on, arch_off = mark(archived, archived=True)
    doubt_on, doubt_off = mark(unsettled, settled=False, doubt={"question": "Это про ремонт кухни или про дачу?"})
    return [
        State("today", "/atlas", "today", main=True, wait=".atlas-today"),
        State("today-loading", "/atlas", "today", hold=r"/api/atlas/"),
        State("today-failed", "/atlas", "today", fail=r"/api/atlas/(today|status|brief|nudges)"),
        State("today-empty", "/atlas", "today", before=blank_on, after=blank_off),
        State("today-removal", "/atlas", "today", wait="[data-removal]", act=removal_card),
        State("today-removal-list", "/atlas", "today", wait="[data-removal]", act=removal_list),
        State("today-strike-list", "/atlas", "today", wait="[data-strike]", act=strike_list),
        State("today-rich", "/atlas", "today", before=rich_on, after=rich_off, wait=".atlas-today-talk .rchart"),
        # Everything at once, as a busy day leaves the conversation: a rich answer, a removal waiting for his
        # press, a helper on his machine waiting for an approval and one that finished with its report.
        State("today-busy", "/atlas", "today", before=busy_on, after=busy_off, wait="[data-removal]", act=to_end),
        State("pages", "/atlas/memory/pages", "pages", main=True),
        State("pages-pick", "/atlas/memory/pages", "pages", act=pick_pages),
        State("pages-remove-sheet", "/atlas/memory/pages", "pages", act=remove_picked),
        State("pages-archived-list", "/atlas/memory/pages", "pages", act=lambda p: p.locator("[data-action='wiki-archived']").click()),
        State("pages-empty", "/atlas/memory/pages", "pages", before=blank_on, after=blank_off),
        State("page", "/atlas/memory/pages/tokyo-trip-2027", "page", main=True),
        State("page-sources", "/atlas/memory/pages/tokyo-trip-2027", "page", act=tab("^(sources|исходники)")),
        State("page-history", "/atlas/memory/pages/llm-wiki-pattern", "page", act=tab("^(history|история)")),
        State("page-link", "/atlas/memory/pages/llm-wiki-pattern", "page"),
        State("page-long-title", f"/atlas/memory/pages/{longest}", "page"),
        State("page-sensitive", f"/atlas/memory/pages/{sensitive}", "page"),
        State("page-archived", f"/atlas/memory/pages/{archived}", "page", before=arch_on, after=arch_off),
        State("page-unsettled", f"/atlas/memory/pages/{unsettled}", "page", before=doubt_on, after=doubt_off),
        State("page-missing", "/atlas/memory/pages/no-such-page", "page"),
        State("page-failed", "/atlas/memory/pages/tokyo-trip-2027", "page", fail=r"/api/atlas/nodes/"),
        State("kinds", "/atlas/memory/kinds", "kinds", main=True),
        State("kind", "/atlas/memory/kinds/thought", "kinds"),
        State("kind-image", "/atlas/memory/kinds/image", "kinds"),
        State("graph", "/atlas/memory/graph", "graph", main=True),
        State("graph-legend", "/atlas/memory/graph", "graph", act=lambda p: p.locator(".atlas-legend-toggle, [data-action='legend']").first.click()),
        State("graph-focus", "/atlas/memory/graph?focus=tokyo-trip-2027", "graph"),
        State("journal", "/atlas/memory/journal", "journal", main=True),
        State("journal-run", "/atlas/memory/journal", "journal", act=lambda p: p.locator(".atlas-run-head").first.click()),
        State("journal-empty", "/atlas/memory/journal", "journal", before=blank_on, after=blank_off),
        State("people", "/atlas/people", "people", main=True),
        State("person", "/atlas/people/alex-k", "people"),
        State("people-empty", "/atlas/people", "people", before=blank_on, after=blank_off),
        State("timeline", "/atlas/timeline", "timeline", main=True),
        State("episode", f"/atlas/timeline/{episodes[0]['slug']}" if episodes else "/atlas/timeline", "timeline"),
        State("timeline-empty", "/atlas/timeline", "timeline", before=blank_on, after=blank_off),
        State("incoming", "/atlas/sources/incoming", "incoming", main=True),
        State("incoming-drop", f"/atlas/sources/incoming/{drop}", "incoming"),
        State("incoming-empty", "/atlas/sources/incoming", "incoming", before=empty_on, after=empty_off),
        State("incoming-loading", "/atlas/sources/incoming", "incoming", hold=r"/api/atlas/drops"),
        State("tg-signed-out", "/atlas/sources/telegram", "telegram", main=True, before=signed_out),
        State("tg-phone", "/atlas/sources/telegram", "telegram", before=signed_out, act=tab("^(phone number|номер телефона)")),
        State("tg-qr", "/atlas/sources/telegram", "telegram", before=login("qr_waiting")),
        State("tg-code", "/atlas/sources/telegram", "telegram", before=login("code_sent", method="phone", phone_masked="+7•••••••34", code_via="app")),
        State("tg-password", "/atlas/sources/telegram", "telegram", before=login("password_required", method="qr", password_hint="кличка первой собаки")),
        State("tg-signed-in", "/atlas/sources/telegram", "telegram", main=True, before=signed_in),
        State("tg-running", "/atlas/sources/telegram", "telegram", before=importing("running", 1240)),
        State("tg-flood", "/atlas/sources/telegram", "telegram", before=importing("flood", 599)),
        State("tg-paused", "/atlas/sources/telegram", "telegram", before=importing("paused", 2300)),
        State("tg-failed", "/atlas/sources/telegram", "telegram", before=importing("failed", 870)),
        State("tg-try-day", "/atlas/sources/telegram", "telegram", before=signed_in, act=try_day),
        State("vault", "/atlas/sources/vault", "vault", main=True),
        State("sources-all", "/atlas/sources/all", "sources-all", main=True, wait=".atlas-srclist-row"),
        State("sources-all-remove", "/atlas/sources/all", "sources-all", wait=".atlas-srclist-row", act=pick_sources),
        State("settings", "/atlas/settings", "settings", main=True),
        State("app-settings", "/settings/atlas", "settings"),
        State("capture", "/atlas", "capture", act=capture),
        State("capture-chat", "/agents", "capture", act=capture),
    ]


def run_stub(out: Path) -> int:
    from api_stub import DEFAULT_APP, expect_app
    from check_quick_drop import BRIDGE, Api
    from screenshots import stub

    base = os.environ.get("APP_URL", DEFAULT_APP)
    expect_app(base)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=CHROMIUM, headless=True, args=["--no-sandbox"])
        taken = walk(browser, base, "token=t&", stub_states(), out, "stub", route=stub)
        quick = [State("quickdrop", "/quick", "quickdrop", sizes=[(680, 420)]),
                 State("quickdrop-typed", "/quick", "quickdrop", sizes=[(680, 420)], act=lambda p: p.locator(".quick-drop-field").fill(
                     "Ссылка на статью про личную вики в Obsidian, прочитать до выходных и разложить по темам"))]
        if not ONLY or any(word in "quickdrop" for word in ONLY):
            for state in quick:
                for scheme in ("dark", "light"):
                    for lang in ("ru", "en"):
                        context = browser.new_context(viewport={"width": 680, "height": 420}, color_scheme=scheme)
                        context.add_init_script(BRIDGE.replace("__PNG__", "") + "\nwindow.__mode = 'drop';")
                        page = context.new_page()
                        page.route("**/api/**", Api())
                        page.goto(f"{base}/quick?lang={lang}&scheme={scheme}")
                        page.wait_for_selector(".quick-drop-field", timeout=10000)
                        if state.act:
                            state.act(page)
                        page.wait_for_timeout(500)
                        name = f"review-stub-{state.name}-680-{scheme}-{lang}.png"
                        page.screenshot(path=str(out / name))
                        taken.append(name)
                        context.close()
        browser.close()
    print(f"atlas_shots stub: {len(taken)} pictures in {out}")
    return 0


def host_states(host: Any) -> list[State]:
    """The screens over what the real host made; the slugs are read from it, not assumed."""
    def items(path: str, **params: Any) -> list[dict[str, Any]]:
        answer = host.api.get(path, params=params).json()
        return answer.get("items") or answer.get("episodes") or answer.get("people") or [] if isinstance(answer, dict) else answer

    pages = items("/api/atlas/nodes", limit=200, sort="updated")
    link = next((p["slug"] for p in pages if p.get("kind") == "link"), pages[0]["slug"] if pages else "")
    episode = next((e["slug"] for e in items("/api/atlas/timeline")), "")
    person = next((p["slug"] for p in items("/api/atlas/people")), "")
    sensitive = next((p["slug"] for p in items("/api/atlas/nodes", limit=200, include_sensitive=1) if p.get("sensitivity") == "sensitive"), "")
    drops = items("/api/atlas/drops", limit=20)
    states = [
        State("today", "/atlas", "today", main=True),
        State("pages", "/atlas/memory/pages", "pages", main=True),
        State("page-link", f"/atlas/memory/pages/{link}", "page", main=True),
        State("kinds", "/atlas/memory/kinds", "kinds"),
        State("graph", "/atlas/memory/graph", "graph"),
        State("journal", "/atlas/memory/journal", "journal", main=True),
        State("journal-run", "/atlas/memory/journal", "journal", act=lambda p: p.locator(".atlas-run-head").first.click()),
        State("people", "/atlas/people", "people"),
        State("timeline", "/atlas/timeline", "timeline", main=True),
        State("incoming", "/atlas/sources/incoming", "incoming", main=True),
        State("telegram", "/atlas/sources/telegram", "telegram", main=True),
        State("vault", "/atlas/sources/vault", "vault"),
        State("sources-all", "/atlas/sources/all", "sources-all"),
        State("settings", "/atlas/settings", "settings"),
        # The host's own refusal for a page that is not there: the page words it, never "Atlas node not found: <slug>".
        State("page-missing", "/atlas/memory/pages/no-such-page", "page"),
    ]
    if episode:
        states.append(State("episode", f"/atlas/timeline/{episode}", "timeline"))
    if person:
        states.append(State("person", f"/atlas/people/{person}", "people"))
    if sensitive:
        states.append(State("page-sensitive", f"/atlas/memory/pages/{sensitive}", "page"))
    if drops:
        states.append(State("incoming-drop", f"/atlas/sources/incoming/{drops[0]['id']}", "incoming"))
    return states


def run_host(out: Path) -> int:
    import check_atlas_e2e

    def then(host: Any, browser: Browser) -> None:
        taken = walk(browser, f"{host.base}/app", f"token={host.token}&", host_states(host), out, "host")
        print(f"atlas_shots host: {len(taken)} pictures in {out}")

    return check_atlas_e2e.main(then=then)


if __name__ == "__main__":
    kind, folder = sys.argv[1], Path(sys.argv[2])
    sys.exit(run_stub(folder) if kind == "stub" else run_host(folder))
