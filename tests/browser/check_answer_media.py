"""Pictures and formulas in an answer, drawn, on a desktop and a phone.

The agent's answer shows a picture from the web (through the host's card-picture route, never fetched by the
browser), one whose address the host refuses (it becomes a link), a picture Atlas keeps (raw:<id>), a document
Atlas keeps (a tile, since it has no thumbnail), a picture among the conversation's files, a formula inside a
sentence and one of its own. The check reads what is drawn: the three pictures loaded and sized, the link, the
tile, the formulas typeset by the math chunk, the viewer opening on a press, and no sideways scroll.

    APP_URL=http://127.0.0.1:<port>/app python3 tests/browser/check_answer_media.py

With SHOTS=<dir> it photographs the answer in both sizes, Russian, dark.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from playwright.sync_api import Page, expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from api_stub import expect_app, preview_png  # noqa: E402
from check_composer import BASE, CHROMIUM, HOST, SESSION, UNHANDLED, message, stub  # noqa: E402

SHOTS = os.environ.get("SHOTS", "")
RAW_PICTURE = "0123456789abcdef01234567"
RAW_DOCUMENT = "76543210fedcba9876543210"

ANSWER = {
    "en": f"""The bridge you asked about, as the page shows it:

![Old bridge at dusk](https://img.example/bridge.jpg?size=large)

The second picture is gone from its site: ![Night view](https://img.example/broken.jpg)

From your notes, the receipt and the contract:

![Receipt from the hardware shop](raw:{RAW_PICTURE})

![Contract, signed copy](raw:{RAW_DOCUMENT})

The chart I drew: ![Spending by month](out/spend.png)

The span follows $L = \\frac{{v^2}}{{g}} \\sin 2\\theta$, and it costs $5 and $10 to cross. In full:

$$
\\int_0^{{\\pi/2}} \\sin 2\\theta \\, d\\theta = 1
$$
""",
    "ru": f"""Мост, о котором ты спрашивал, как его показывает страница:

![Старый мост на закате](https://img.example/bridge.jpg?size=large)

Второй картинки на сайте больше нет: ![Ночной вид](https://img.example/broken.jpg)

Из твоих заметок — чек и договор:

![Чек из строительного магазина](raw:{RAW_PICTURE})

![Договор, подписанная копия](raw:{RAW_DOCUMENT})

График, который я нарисовал: ![Расходы по месяцам](out/spend.png)

Пролёт считается по $L = \\frac{{v^2}}{{g}} \\sin 2\\theta$, а проход стоит $5 и $10. Целиком:

$$
\\int_0^{{\\pi/2}} \\sin 2\\theta \\, d\\theta = 1
$$
""",
}

DIRECT: list[str] = []
ASKED: list[str] = []


def outside(route) -> None:  # type: ignore[no-untyped-def]
    """A picture the browser asked a site for itself: a fault, answered with nothing."""
    DIRECT.append(route.request.url)
    return route.fulfill(status=404, body="")


def routes(route) -> None:  # type: ignore[no-untyped-def]
    """The two routes the pictures come by that the shared stub does not answer: Atlas's raw files and the
    session's files. Everything else is the stub's."""
    url = route.request.url
    path = url.split("?", 1)[0]
    rel = path[path.index("/api/"):]
    if rel.startswith("/api/atlas/raw/"):
        ASKED.append(url[url.index("/api/"):])
        if RAW_PICTURE in rel:
            return route.fulfill(status=200, content_type="image/png", body=preview_png("receipt", 300, 420))
        # A document has no thumbnail; the host says so with a 404, as the real route does.
        return route.fulfill(status=404, content_type="application/json", body='{"detail": "no thumbnail for this kind of file"}')
    if rel == f"/api/sessions/{SESSION}/download":
        ASKED.append(url[url.index("/api/"):])
        return route.fulfill(status=200, content_type="image/png", body=preview_png("spend", 640, 360))
    return stub(route)


def open_chat(page: Page, lang: str) -> None:
    HOST.messages = [message(501, "user", "Show me"), message(502, "assistant", ANSWER[lang], run_id="r1")]
    page.route("**/api/**", routes)
    page.route("https://img.example/**", outside)
    page.goto(f"{BASE}/agents/{SESSION}?token=t&lang={lang}&scheme=dark")
    expect(page.locator(".answer").last).to_be_visible(timeout=15000)


def check(page: Page, name: str, problems: list[str]) -> None:
    def fail(what: str) -> None:
        problems.append(f"{name}: {what}")

    answer = page.locator(".answer").last
    page.wait_for_function("() => document.querySelectorAll('.answer button.ans-img.ready').length >= 3", timeout=10000)
    ready = page.evaluate("""() => [...document.querySelectorAll('.answer button.ans-img.ready img')]
        .map(i => ({ w: i.naturalWidth, shown: i.getBoundingClientRect().width, high: i.getBoundingClientRect().height }))""")
    if len(ready) != 3 or any(r["w"] == 0 for r in ready):
        fail(f"pictures drawn: {ready} (want three: the web one, the kept receipt, the conversation's chart)")
    column = answer.bounding_box()["width"]
    if any(r["shown"] > column + 1 or r["high"] > 361 for r in ready):
        fail(f"a picture is wider than the answer ({column}px) or taller than 360px: {ready}")
    if answer.locator("a.note-remote[href='https://img.example/broken.jpg']").count() != 1:
        fail("the picture the host refused is not a link to its address")
    if answer.locator("button.ans-img.ans-file[data-img='raw']").count() != 1:
        fail("the kept document is not a tile")
    if not any(f"/api/atlas/raw/{RAW_PICTURE}?variant=thumb" in a for a in ASKED):
        fail(f"the kept picture was not read through the raw route's thumbnail: {ASKED}")
    if not any("download?path=out%2Fspend.png" in a for a in ASKED):
        fail(f"the conversation's picture was not read through the session's file route: {ASKED}")
    page.wait_for_function("() => document.querySelectorAll('.answer .katex').length >= 2", timeout=10000)
    if answer.locator(".math-display .katex-display").count() != 1:
        fail("the formula of its own is not typeset as a display")
    if answer.locator(".math").count() != 2:
        fail(f"{answer.locator('.math').count()} formulas, not 2: a price became one")
    overflow = page.evaluate("() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
    if overflow > 0:
        fail(f"the page scrolls sideways by {overflow}px")
    if SHOTS:
        page.wait_for_timeout(300)
        answer.screenshot(path=f"{SHOTS}/{name}-answer.png")
    answer.locator("button.ans-img[data-img='web']").click()
    viewer = page.locator(".media-viewer")
    expect(viewer).to_be_visible(timeout=5000)
    expect(viewer.locator("img")).to_have_count(1)
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/{name}-viewer.png")
    page.keyboard.press("Escape")
    expect(viewer).to_have_count(0)
    answer.locator("button.ans-img[data-img='file']").click()
    expect(page.locator(".media-viewer")).to_be_visible(timeout=5000)
    page.keyboard.press("Escape")


def run() -> int:
    expect_app(BASE)
    problems: list[str] = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        for lang in ("ru", "en"):
            for device, width, height in (("desktop", 1920, 1080), ("phone", 390, 844)):
                name = f"agent-left2-answers-media-{device}-{lang}"
                phone = device == "phone"
                context = browser.new_context(viewport={"width": width, "height": height}, is_mobile=phone, has_touch=phone, color_scheme="dark", device_scale_factor=2 if SHOTS else 1)
                page = context.new_page()
                ASKED.clear()
                open_chat(page, lang)
                check(page, name, problems)
                context.close()
        browser.close()
    if DIRECT:
        problems.append(f"the browser fetched {len(DIRECT)} picture(s) from the site itself, not through the host: {DIRECT[0]}")
    for line in problems:
        print("FAIL", line)
    print("answer media:", "ok" if not problems else f"{len(problems)} problems")
    return 1 if problems or UNHANDLED.report() else 0


if __name__ == "__main__":
    raise SystemExit(run())
