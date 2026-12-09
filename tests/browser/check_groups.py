"""Groups of projects and chats in the left column, on a desktop and on a phone.

A group sits in its own section between the pinned block and the projects, and what it holds is drawn
there alone, never again under "Projects" or "Chats". A project or a loose chat dragged onto a group's
row joins it, with the row washed in the group's colour while the pointer is over it; dragged onto the
"Projects" label, which becomes a drop zone while a grouped item is dragged, it leaves. "Show only this
group" puts the group's card at the top, lists its items, folds the rest under them and names the group
on New chat; Esc lifts it. Ungroup returns the items to the plain lists. On a phone the group's ⋯ is in
sight in the drawer and holds the same commands, since a finger has no drag and no hover.

    cd miniapp && npm run build
    python3 tests/browser/serve_app.py 9047 /tmp/app-root &
    APP_URL=http://127.0.0.1:9047/app python3 tests/browser/check_groups.py

Exit status is the number of checks that failed.
"""
from __future__ import annotations

import sys
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import screenshots as shots  # noqa: E402
from api_stub import GROUPS, open_drawer  # noqa: E402

BASE = shots.BASE
COURIER = "5a8d1c0b6e22"
WORDS = {
    "en": {"groups": "Groups", "projects": "Projects", "drop": "Drop into Home", "out": "Projects — drop here", "newchat": "New chat in Work",
           "focus": "Show only this group", "ungroup": "Ungroup"},
    "ru": {"groups": "Группы", "projects": "Проекты", "drop": "Отпустите — в «Home»", "out": "Проекты — бросьте сюда", "newchat": "Новый чат в «Work»",
           "focus": "Показать только эту группу", "ungroup": "Разгруппировать"},
}


def drag(page, source, target, *, during=None) -> None:  # type: ignore[no-untyped-def]
    """An HTML drag with the mouse, in steps, so the rows hear dragenter and dragover as they would
    from a hand; `during` looks at the column while the pointer is still over the target."""
    a = source.bounding_box()
    page.mouse.move(a["x"] + 40, a["y"] + a["height"] / 2)
    page.mouse.down()
    page.mouse.move(a["x"] + 60, a["y"] + a["height"] / 2 + 6, steps=4)
    page.wait_for_timeout(100)
    # Measured once the drag is under way, as a hand aims at what it sees then.
    b = target.bounding_box()
    page.mouse.move(b["x"] + 60, b["y"] + b["height"] / 2, steps=12)
    page.wait_for_timeout(150)
    if during:
        during()
    page.mouse.up()
    page.wait_for_timeout(300)


def main() -> int:
    failures = 0

    def check(ok: bool, what: str) -> None:
        nonlocal failures
        print(("ok   " if ok else "FAIL ") + what)
        if not ok:
            failures += 1

    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=shots.CHROMIUM)
        for lang in ("en", "ru"):
            words = WORDS[lang]
            GROUPS.seed([shots.P1, shots.P4], [COURIER])

            # -- the desktop ----------------------------------------------------------------
            context = browser.new_context(viewport={"width": 1440, "height": 900}, color_scheme="dark")
            page = context.new_page()
            page.route("**/api/**", shots.stub)
            page.goto(f"{BASE}/agents?token=t&scheme=dark&lang={lang}")
            side = page.locator("nav.sidebar")
            work = side.locator("[data-group='gwork']")
            home = side.locator("[data-group='ghome']")
            expect(work.locator(".sb-grow")).to_be_visible(timeout=15000)

            labels = side.locator(".sb-sec").evaluate_all("els => els.map((e) => e.firstElementChild.textContent)")
            check(labels[:2] == [words["groups"], words["projects"]], f"{lang}: Groups stands above Projects ({labels})")
            check(work.locator(".sb-gbadge").inner_text() == "W", f"{lang}: the badge carries the initials")
            check(side.locator(f"[data-project='{shots.P1}']").count() == 0, f"{lang}: a grouped project is not drawn under Projects")
            check(side.locator(f"[data-session='{shots.S4}']").count() == 0, f"{lang}: a folded group draws none of its rows and no row twice")
            height = work.locator(".sb-grow").evaluate("el => Math.round(el.getBoundingClientRect().height)")
            check(height == 32, f"{lang}: the group's row is the column's 32 px row ({height})")
            work.locator(".sb-grow").click()
            items = work.locator("[data-gitem]").evaluate_all("els => els.map((e) => e.dataset.gitem)")
            check(items == [shots.P1, shots.P4], f"{lang}: open, the group lists its items in order ({items})")

            # A project dragged onto a group joins it, and the row says so while the pointer is over it.
            seen: dict[str, str] = {}

            def look_home(home=home, side=side, page=page, seen=seen, lang=lang) -> None:  # type: ignore[no-untyped-def]
                seen["class"] = home.locator(".sb-grow").get_attribute("class") or ""
                seen["words"] = home.locator(".sb-gdrop").inner_text() if home.locator(".sb-gdrop").count() else ""
                seen["zone"] = side.locator(".sb-sec-projects.sb-dropzone").count() == 1
                page.screenshot(path=str(shots.OUT / f"check-groups-drag-{lang}.png"))

            drag(page, side.locator(f"[data-project='{shots.P3}'] .sb-prow"), home.locator(".sb-grow"), during=look_home)
            check("drop" in seen.get("class", ""), f"{lang}: the group's row is ringed under the dragged project")
            check(seen.get("words") == words["drop"], f"{lang}: and says where it goes ({seen.get('words')!r})")
            check(not seen.get("zone"), f"{lang}: no drop zone on Projects for an item in no group")
            expect(home.locator(f"[data-gitem='{shots.P3}']")).to_be_visible(timeout=5000)
            check(GROUPS.find("ghome")["items"] == [COURIER, shots.P3], f"{lang}: the host holds it at the end ({GROUPS.find('ghome')['items']})")  # type: ignore[index]
            check(side.locator(f"[data-project='{shots.P3}']").count() == 1, f"{lang}: and it is no longer under Projects")

            # A loose chat dragged onto a group joins it the same way.
            drag(page, side.locator(f"[data-session='{shots.S6}']"), work.locator(".sb-grow"))
            expect(work.locator(f"[data-gitem='{shots.P2}']")).to_be_visible(timeout=5000)
            check(side.locator(".sb-day").count() == 0, f"{lang}: the chat left the Chats list")

            # Dragged onto the Projects label, which turns into a drop zone, it leaves its group.
            zone: dict[str, bool] = {}
            drag(page, home.locator(f"[data-project='{shots.P3}'] .sb-prow"), side.locator(".sb-sec-projects"),
                 during=lambda zone=zone, side=side, words=words: zone.update(on=side.locator(".sb-sec-projects.sb-dropzone").inner_text().startswith(words["out"])))
            check(zone.get("on", False), f"{lang}: the Projects label is a drop zone while a grouped item is dragged")
            expect(home.locator(f"[data-gitem='{shots.P3}']")).to_have_count(0, timeout=5000)
            check(shots.P3 not in GROUPS.find("ghome")["items"], f"{lang}: the host took it out")  # type: ignore[index]

            # Groups reorder by their row: Home dropped above Work.
            drag(page, home.locator(".sb-grow"), work.locator(".sb-grow"))
            page.wait_for_timeout(300)
            order = side.locator("[data-group]").evaluate_all("els => els.filter((e) => !e.closest('[data-pinned]')).map((e) => e.dataset.group)")
            check(order[:2] == ["ghome", "gwork"], f"{lang}: a group dropped on another's upper half goes before it ({order})")
            # A group dropped on "Pinned", which floats over the list while nothing is pinned, is pinned.
            drag(page, home.locator(".sb-grow"), side.locator(".sb-pinsec"))
            expect(side.locator("[data-pinned] [data-group='ghome']")).to_be_visible(timeout=5000)
            check(bool(GROUPS.find("ghome")["pinned_at"]), f"{lang}: the host keeps the group's pin")  # type: ignore[index]

            # One group alone: the card, its items, the rest folded, New chat in it; Esc lifts it.
            row = work.locator(".sb-grow")
            row.hover()
            row.locator(".sb-geye").click()
            card = side.locator("[data-group-card]")
            expect(card).to_be_visible(timeout=5000)
            check(side.locator("[data-focus] [data-gitem]").count() == 3, f"{lang}: the focused column lists the group's items")
            check(side.locator("[data-action='outside']").get_attribute("aria-expanded") == "false", f"{lang}: the rest is folded at the bottom")
            check(side.locator(f"[data-project='{shots.P3}']").count() == 0, f"{lang}: and nothing outside the group is drawn")
            check(side.locator(".sb-newchat .sb-nav-t").inner_text() == words["newchat"], f"{lang}: New chat names the group")
            page.screenshot(path=str(shots.OUT / f"check-groups-focus-{lang}.png"))
            side.locator("[data-focus] .sb-row").first.focus()
            page.keyboard.press("Escape")
            expect(card).to_have_count(0, timeout=5000)

            # Ungroup: the group goes, its items are back in the plain lists.
            row = work.locator(".sb-grow")
            row.hover()
            row.locator(".sb-acts button[aria-haspopup='menu']").click()
            check(page.get_by_role("menuitem", name=words["focus"], exact=True).count() == 1, f"{lang}: the group's menu offers to show it alone")
            page.get_by_role("menuitem", name=words["ungroup"]).click()
            expect(work).to_have_count(0, timeout=5000)
            check(side.locator(f"[data-project='{shots.P1}']").evaluate("el => !el.closest('[data-group]')"), f"{lang}: the ungrouped project is under Projects again")
            context.close()

            # -- the phone ------------------------------------------------------------------
            GROUPS.seed([shots.P1, shots.P4], [COURIER])
            phone = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2, color_scheme="dark", is_mobile=True, has_touch=True)
            page = phone.new_page()
            page.route("**/api/**", shots.stub)
            page.goto(f"{BASE}/agents?token=t&scheme=dark&lang={lang}")
            expect(page.locator(".ph-home")).to_be_visible(timeout=15000)
            open_drawer(page)
            drawer = page.locator(".ph-drawer-root.open")
            more = drawer.locator("[data-group='gwork'] .sb-grow .sb-acts button[aria-haspopup='menu']")
            check(more.is_visible(), f"{lang}: the group's ⋯ is in sight in the drawer")
            box = more.bounding_box()
            check(bool(box) and box["width"] >= 44 and box["height"] >= 44, f"{lang}: and is a finger's target ({box})")
            more.click()
            expect(page.get_by_role("menuitem", name=words["focus"], exact=True)).to_be_visible(timeout=5000)
            page.screenshot(path=str(shots.OUT / f"check-groups-phone-menu-{lang}.png"))
            phone.close()
        GROUPS.reset()
        browser.close()
    print(f"\n{failures} failed")
    return failures


if __name__ == "__main__":
    sys.exit(main())
