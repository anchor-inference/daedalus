"""The note offered when the operator gives the page back reads as lines, at every width the tool takes.

The give-back popover is a `.menu`, and the menu's rule makes every button as wide as the box. Its
foot put the hint and the "Give back" button side by side; the button took the whole foot and the
hint shrank to its longest word, so it read one word per line, down past the button. This opens the
popover and refuses a hint that is narrower than half of the foot, or that takes more lines than a
sentence of its length needs, in English and Russian (whose words are longer):

- at 1024, 1280 and 1440 with the panel at its default width, and at 1920 with the panel dragged to
  its narrowest (400 px) and to 1000 px;
- on a phone (390 px), where driving is a screen of its own and the note is a sheet.

    cd miniapp && npm run build
    python3 tests/browser/serve_app.py <port> <root with app -> miniapp/dist> &
    APP_URL=http://127.0.0.1:<port>/app python3 tests/browser/check_browser_giveback.py

Exit 0 when the hint reads as lines everywhere.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from api_stub import DEFAULT_APP, expect_app  # noqa: E402
from browser_stub import BrowserStub, open_page, render_scenes, wait_frames  # noqa: E402
from check_browser_panel_fit import set_panel_width  # noqa: E402
from screenshots import S1, UNHANDLED, stub  # noqa: E402

BASE = os.environ.get("APP_URL", DEFAULT_APP)
CHROMIUM = os.environ.get("CHROMIUM", "/usr/local/bin/chromium")
ROOT = ".panel .bp"
# The sentence is about sixty characters; three lines is what a 200 px column needs for the Russian one.
MOST_LINES = 3

MEASURE = """(sel) => {
  const hint = document.querySelector(sel);
  if (!hint) return { missing: true };
  const box = hint.getBoundingClientRect();
  const holder = hint.parentElement.getBoundingClientRect();
  const lineHeight = parseFloat(getComputedStyle(hint).lineHeight);
  const range = document.createRange();
  range.selectNodeContents(hint);
  const tops = new Set(Array.from(range.getClientRects()).map((r) => Math.round(r.top)));
  return { width: Math.round(box.width), holder: Math.round(holder.width), height: Math.round(box.height),
           lineHeight, lines: tops.size, words: hint.textContent.trim().split(/\\s+/).length };
}"""


def judge(page, sel: str, label: str, say) -> None:  # type: ignore[no-untyped-def]
    m = page.evaluate(MEASURE, sel)
    if m.get("missing"):
        say(f"{label}: no hint {sel}")
        return
    print(f"{label}: {m}")
    if m["width"] < m["holder"] / 2:
        say(f"{label}: the hint is {m['width']} px wide in a {m['holder']} px foot")
    if m["lines"] > MOST_LINES:
        say(f"{label}: the hint of {m['words']} words takes {m['lines']} lines ({m['height']} px)")


def desktop(browser, scenes, lang: str, problems: list[str]) -> None:  # type: ignore[no-untyped-def]
    say = lambda text: problems.append(f"[{lang}] {text}")  # noqa: E731
    bs = BrowserStub(scenes)
    bs.add("g1", scene="shop", owner_id=S1, acting=True)
    context = browser.new_context(viewport={"width": 1440, "height": 900}, color_scheme="dark")
    context.add_init_script("try { localStorage.setItem('daedalus.browser.announced', JSON.stringify(['g1'])); } catch (e) {}")
    page = open_page(context, bs, stub, f"{BASE}/agents/{S1}?token=t&scheme=dark&lang={lang}&panel=browser")
    page.wait_for_selector(f"{ROOT} .bv[data-state='live']", timeout=15000)
    wait_frames(page, ROOT, 1)
    page.locator(f"{ROOT} .bp-control.take").click()
    page.wait_for_selector(f"{ROOT} .bv.driving", timeout=5000)

    def measure(label: str) -> None:
        page.locator(f"{ROOT} .bp-control.give").click()
        page.wait_for_selector(".bp-give .bp-give-foot .sub", timeout=5000)
        page.wait_for_timeout(200)
        judge(page, ".bp-give .bp-give-foot .sub", label, say)
        page.keyboard.press("Escape")
        page.wait_for_selector(".bp-give", state="detached", timeout=5000)

    for w, h in ((1024, 768), (1280, 800), (1440, 900)):
        page.set_viewport_size({"width": w, "height": h})
        page.wait_for_timeout(350)
        measure(f"{w}x{h}")
    page.set_viewport_size({"width": 1920, "height": 1080})
    page.wait_for_timeout(300)
    for target in (400, 1000):
        set_panel_width(page, target)
        width = round(page.locator(".panel").bounding_box()["width"])
        measure(f"1920 panel dragged to {target}, {width} wide")
    context.close()


def phone(browser, scenes, lang: str, problems: list[str]) -> None:  # type: ignore[no-untyped-def]
    say = lambda text: problems.append(f"[{lang}] phone: {text}")  # noqa: E731
    bs = BrowserStub(scenes)
    bs.add("g1", scene="shop", owner_id=S1, acting=True)
    context = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2, is_mobile=True, has_touch=True, color_scheme="dark")
    context.add_init_script("try { localStorage.setItem('daedalus.browser.announced', JSON.stringify(['g1'])); } catch (e) {}")
    page = open_page(context, bs, stub, f"{BASE}/agents/{S1}?token=t&scheme=dark&lang={lang}", wait=".browser-headbtn")
    page.locator(".browser-headbtn").tap()
    page.wait_for_selector(".panel-sheet .bp .bv[data-state='live']", timeout=10000)
    page.locator(".panel-sheet .bp-control.take").tap()
    page.wait_for_selector(".bp-drive .bv.driving", timeout=5000)
    page.locator(".bp-drive .bp-drive-give").tap()
    page.wait_for_selector(".ph-givesheet-why", timeout=5000)
    page.wait_for_timeout(300)
    judge(page, ".ph-givesheet-why", "390x844", say)
    context.close()


def main() -> int:
    problems: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM)
        scenes = render_scenes(browser)
        for lang in ("en", "ru"):
            desktop(browser, scenes, lang, problems)
            phone(browser, scenes, lang, problems)
        browser.close()
    print("problems:", problems or "none")
    return 1 if problems else 0


if __name__ == "__main__":
    expect_app(BASE)
    failed = main()
    sys.exit(failed or UNHANDLED.report())
