"""Every page of settings keeps one row grammar, in a real browser.

Opens every section of Settings, the Atlas mode's own settings screen, a live link's window and the
calendar's settings sheet at 1920 and 390 px, dark, and measures each row of every card. It fails when:

  (a) two controls of one kind differ in height, or (except a button's or a segmented choice's width
      on a desktop, which is their words') in width;
  (b) the controls of one section do not end at one right edge;
  (c) the gap between a heading (or the sentence under it) and its card, the padding of a row, or the
      gap between two groups takes more than one value;
  (d) a heading and a paragraph share a line: a heading is one line, its note a short word;
  (e) a number's unit is drawn outside its field's box.

The sections came out of one shared set of rules, and the faults this guards against were all found
together: fields with a long unit sat further left than those with "$", which sat left of those with
none; a select ended where its words ended; a heading ran on into its explanation.

    cd miniapp && npm run build
    mkdir -p /tmp/app-root && ln -s "$PWD/miniapp/dist" /tmp/app-root/app
    python3 tests/browser/serve_app.py <port> /tmp/app-root &
    APP_URL=http://127.0.0.1:<port>/app python3 tests/browser/check_settings_rhythm.py

Exit 0 when every page holds.
"""
from __future__ import annotations

import collections
import functools
import json
import os
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import api_stub  # noqa: E402
from api_stub import DEFAULT_APP, expect_app  # noqa: E402
from calendar_stub import ZONE, CalendarStub  # noqa: E402
from screenshots import S1, UNHANDLED, stub  # noqa: E402

BASE = os.environ.get("APP_URL", DEFAULT_APP)
CHROMIUM = os.environ.get("CHROMIUM", "/usr/local/bin/chromium")
INDEX = json.loads((Path(__file__).resolve().parents[2] / "miniapp/src/screens/settings-index.json").read_text())
SECTIONS = [section["id"] for section in INDEX["sections"]]
ATLAS = "@atlas"

# What a row's control is, by the element directly in its lane. A list of models (a picker with its
# search, the helpers' choice) takes the row's whole width under its words and is a block, not a
# control; a stepper, a pair of time fields or a read-only value is a compound of its own and is held
# only to the shared right edge.
MEASURE = r"""
() => {
  const box = (e) => { const b = e.getBoundingClientRect(); return { x: b.left, r: b.right, t: b.top, b: b.bottom, w: b.width, h: b.height }; };
  const seen = (e) => e.offsetParent !== null && e.getBoundingClientRect().height > 0;
  const kindOf = (ctl) => {
    if (ctl.querySelector('.sel, .subagent-models, .quick-models')) return ['list', null];
    const own = [...ctl.children].filter((c) => !c.matches('.settings-reset') && seen(c));
    if (own.length !== 1) return ['compound', null];
    const c = own[0];
    if (c.matches('.settings-num')) return ['number', c];
    if (c.matches('.switch')) return ['switch', c];
    if (c.matches('.segmented')) return ['segmented', c];
    if (c.matches('.task-model, .dropdown.model-pick')) return ['model', c];
    if (c.matches('.dropdown')) return ['select', c];
    if (c.matches('input.field, textarea, .set-face, .keyproxy-key')) return ['text', c];
    if (c.matches('.btn')) return ['button', c];
    return ['other', c];
  };
  const rows = [...document.querySelectorAll('.set-card .settings-row')].filter(seen).map((row) => {
    const ctl = row.querySelector(':scope > .settings-row-ctl');
    const [kind, c] = ctl ? kindOf(ctl) : ['none', null];
    const num = c && kind === 'number' ? c : null;
    const unit = num?.querySelector('.settings-unit');
    const cs = getComputedStyle(row);
    return {
      setting: row.dataset.setting || row.closest('[data-setting]')?.dataset.setting || row.querySelector('.settings-row-title')?.textContent.slice(0, 40) || '',
      kind, ctl: c ? box(c) : null, model: kind === 'model' ? box(c.querySelector('.dropdown') || c) : null,
      pad: cs.paddingTop + '/' + cs.paddingBottom + '/' + cs.paddingLeft + '/' + cs.paddingRight,
      // How far anything in the lane reaches past the row's inner edge: a compound control squeezed
      // on a phone pushed its switch half out of the card.
      spill: ctl ? Math.max(0, ...[...ctl.querySelectorAll('*')].filter(seen).map((e) => e.getBoundingClientRect().right)) - (row.getBoundingClientRect().right - parseFloat(cs.paddingRight)) : 0,
      unit: unit && unit.textContent ? { text: unit.textContent, ...box(unit) } : null,
    };
  });
  const groups = [...document.querySelectorAll('.set-group')].filter(seen).map((g) => {
    const label = g.querySelector(':scope > .set-label');
    const help = g.querySelector(':scope > .set-help');
    const card = g.querySelector(':scope > .set-card');
    const note = label?.querySelector('.set-label-note');
    const head = label?.firstElementChild;
    const prev = g.previousElementSibling;
    return {
      title: (head?.textContent || '').slice(0, 40), label: label ? box(label) : null, help: help ? box(help) : null, card: card ? box(card) : null,
      lineH: head ? parseFloat(getComputedStyle(head).lineHeight) || 18 : 0, headH: head ? box(head).h : 0,
      note: note ? note.textContent : '', noteLines: note ? Math.round(box(note).h / (parseFloat(getComputedStyle(note).lineHeight) || 17)) : 0,
      after: prev && prev.matches('.set-group') && seen(prev) ? box(g).t - box(prev).b : null,
    };
  });
  return { rows, groups, overflow: document.documentElement.scrollWidth > innerWidth };
}
"""


def calendar_route(planner: CalendarStub, route) -> None:  # type: ignore[no-untyped-def]
    """The calendar's own routes from its stub, the rest from the installation's."""
    if not planner.fulfil(route):
        stub(route)


def distinct(values: list[float]) -> list[float]:
    """The values that differ by more than a pixel of rounding."""
    out: list[float] = []
    for value in sorted(values):
        if not out or value - out[-1] > 1.01:
            out.append(value)
    return out


def check(width: int, pages: dict[str, dict]) -> list[str]:
    faults: list[str] = []
    sizes: dict[str, dict[str, list[tuple[float, str]]]] = collections.defaultdict(lambda: collections.defaultdict(list))
    gaps: dict[str, list[tuple[float, str]]] = collections.defaultdict(list)
    for section, data in pages.items():
        rights: list[tuple[float, str]] = []
        for row in data["rows"]:
            where = f"{section}#{row['setting']}"
            gaps["row padding"].append((row["pad"], where))
            if row["spill"] > 1:
                faults.append(f"(b) {width} {where}: the control reaches {row['spill']:.0f} px past the row's edge")
            if not row["ctl"] or row["kind"] in ("list", "none", "compound", "other"):
                continue
            rights.append((row["ctl"]["r"], f"{row['kind']} {where}"))
            measured = row["model"] if row["kind"] == "model" else row["ctl"]
            sizes[row["kind"]]["height"].append((measured["h"], where))
            if width >= 600 and row["kind"] in ("button", "segmented"):
                continue
            sizes[row["kind"]]["width"].append((row["ctl"]["w"], where))
            if row["unit"]:
                unit, field = row["unit"], row["ctl"]
                if unit["x"] < field["x"] - 0.5 or unit["r"] > field["r"] + 0.5 or unit["t"] < field["t"] - 0.5 or unit["b"] > field["b"] + 0.5:
                    faults.append(f"(e) {width}: the unit {unit['text']!r} of {where} is outside its field")
        edges = distinct([r for r, _ in rights])
        if len(edges) > 1:
            faults.append(f"(b) {width} {section}: controls end at {len(edges)} right edges {edges}: " + ", ".join(f"{name} at {r:.0f}" for r, name in rights if abs(r - edges[0]) > 1.01)[:600])
        for group in data["groups"]:
            where = f"{section}/{group['title']}"
            if group["label"] and group["card"]:
                above = group["help"] or group["label"]
                gaps["heading to card"].append((round(group["card"]["t"] - above["b"]), where))
                if group["help"]:
                    gaps["heading to its sentence"].append((round(group["help"]["t"] - group["label"]["b"]), where))
                if group["headH"] > group["lineH"] * 1.5 + 1 and width >= 600:
                    faults.append(f"(d) {width} {where}: the heading runs over {group['headH']:.0f} px, more than one line")
                if group["noteLines"] > 1 or len(group["note"]) > 48:
                    faults.append(f"(d) {width} {where}: the heading carries a sentence on its line: {group['note'][:60]!r}")
            if group["after"] is not None:
                gaps["group to group"].append((round(group["after"]), where))
        if data["overflow"]:
            faults.append(f"{width} {section}: the page scrolls sideways")
    for kind, measures in sizes.items():
        for name, values in measures.items():
            found = distinct([v for v, _ in values])
            if len(found) > 1:
                common = collections.Counter(round(v) for v, _ in values).most_common(1)[0][0]
                faults.append(f"(a) {width}: {kind} {name} takes {len(found)} values {found}: " + ", ".join(f"{w} {v:.0f}" for v, w in values if abs(v - common) > 1.01)[:600])
    for name, values in gaps.items():
        found = sorted({v for v, _ in values}, key=str)
        if len(found) > 1:
            counts = collections.Counter(v for v, _ in values)
            rare = counts.most_common()[-1][0]
            faults.append(f"(c) {width}: {name} takes {len(found)} values {dict(counts)}; {rare} at " + ", ".join(w for v, w in values if v == rare)[:400])
    return faults


def main() -> int:
    expect_app(BASE)
    faults: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM, headless=True, args=["--no-sandbox"])
        for width in (1920, 390):
            context = browser.new_context(viewport={"width": width, "height": 1000}, color_scheme="dark")
            page = context.new_page()
            page.route("**/api/**", stub)
            pages: dict[str, dict] = {}
            for section in [*SECTIONS, ATLAS]:
                path = "atlas/settings" if section == ATLAS else f"settings/{section}"
                page.goto(f"{BASE}/{path}?token=t&lang=ru")
                page.wait_for_selector(".settings-col, .atlas-settings", timeout=15000)
                # A section that draws its rows from a request draws them once it answers; one with no
                # card rows at all (navigation, the desktop's own) has nothing here to hold.
                try:
                    page.wait_for_selector(".set-card .settings-row", timeout=4000)
                except Exception:  # noqa: BLE001
                    continue
                page.wait_for_timeout(300)
                pages[section] = page.evaluate(MEASURE)
            # Two windows outside Settings draw settings rows too: a live link's (its access, limits, commands,
            # files and terminals) and the calendar's settings sheet.
            api_stub.LIVE = api_stub.LiveLinks()

            def links(route) -> None:  # type: ignore[no-untyped-def]
                parts = route.request.url.split("?", 1)[0].split("/api/", 1)[1].split("/")
                body = json.loads(route.request.post_data) if route.request.post_data else None
                status, kind, answer = api_stub.LIVE.answer(route.request.method, S1, parts[3] if len(parts) > 3 else "", body)
                route.fulfill(status=status, content_type=kind, body=answer)

            page.route(f"**/api/sessions/{S1}/live-shares**", links)
            page.goto(f"{BASE}/agents/{S1}?token=t&lang=ru")
            page.get_by_role("button", name="Действия с сессией", exact=True).click()
            page.wait_for_selector(".ph-session-menu, [role='menu']", timeout=5000)
            menu = page.locator(".ph-session-menu")
            (menu.get_by_role("button", name="Поделиться…", exact=True) if menu.count() else page.get_by_role("menuitem", name="Поделиться…", exact=True)).click()
            page.locator(".live-links").get_by_role("button", name="Создать живую ссылку").click()
            page.wait_for_selector("[data-live-window] .set-card .settings-row", timeout=10000)
            page.wait_for_timeout(300)
            pages["@live-link"] = page.evaluate(MEASURE)
            context.close()
            context = browser.new_context(viewport={"width": width, "height": 1000}, color_scheme="dark", timezone_id=ZONE, locale="ru-RU")
            page = context.new_page()
            planner = CalendarStub(lang="ru", plan=False)
            page.route("**/api/**", functools.partial(calendar_route, planner))
            page.goto(f"{BASE}/calendar?token=t&lang=ru")
            page.wait_for_selector(".cal-header, .cal-app, main", timeout=15000)
            gear = page.get_by_role("button", name="Настройки календаря")
            if gear.count():
                gear.first.click()
            else:
                page.get_by_role("button", name="Меню календаря").click()
                page.get_by_role("menuitem", name="Настройки календаря").click()
            page.wait_for_selector(".cal-settings .set-card .settings-row", timeout=10000)
            page.wait_for_timeout(300)
            pages["@calendar"] = page.evaluate(MEASURE)
            assert len(pages) >= 32, f"only {len(pages)} sections drew rows at {width}"
            faults += check(width, pages)
            context.close()
        browser.close()
    for fault in faults:
        print(fault)
    if faults:
        print(f"Settings rhythm: {len(faults)} faults")
        return 1
    print("Settings rhythm: one width and height per kind of control, one right edge per section, one gap of each kind, headings on a line of their own and units inside their fields, at 1920 and 390")
    return UNHANDLED.report()


if __name__ == "__main__":
    raise SystemExit(main())
