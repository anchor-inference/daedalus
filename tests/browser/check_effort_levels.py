"""Six reasoning levels wherever a level is chosen, and the level a model really gets named where it moves.

The model picker offered Off, Low, Medium, High and "Max", which was xhigh: the real max was never on
offer. Now the picker, Settings → Models (a preset's effort and the default model's), and a task's
effort list offer off, low, medium, high, xhigh and max. A level the model lacks is sent as the nearest
one it has, and the choice says so: the option's tooltip, and a note under the picker's row or the
preset's. Checked at 1920 × 1080 and on a 390 px phone, dark and light, in English and Russian:

- the picker's row holds all six, none cut short, inside the window; Max reaches the host as ``max``;
- a model that cannot stop thinking names Low as what Off is sent as, in the tooltip and under the row;
- Settings → Models: a DeepSeek preset's Medium names High in its tooltip and its row, and the default
  model's effort list names it beside Medium;
- Settings → Translation: the translator's effort list names what the suggested model is sent.

Pictures go to ``SHOTS`` when it is set.

    APP_URL=http://127.0.0.1:8193/app python3 tests/browser/check_effort_levels.py

Exit 0 when every step holds.
"""
from __future__ import annotations

import copy
import os
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_composer as composer  # noqa: E402
from api_stub import EFFORT, expect_app  # noqa: E402
from screenshots import SETTINGS, respond, stub  # noqa: E402
from screenshots import UNHANDLED as SETTINGS_UNHANDLED  # noqa: E402

BASE = composer.BASE
CHROMIUM = composer.CHROMIUM
LANG = os.environ.get("LANG_UI", "")
SHOTS = os.environ.get("SHOTS", "")

WORDS = {
    "en": {"levels": ["Off", "Low", "Medium", "High", "Extra high", "Max"], "off_note": "This model cannot stop thinking: Off is sent as Low.",
           "medium_note": "This model has no Medium: it is sent as High.", "medium_hint": "sent as High"},
    "ru": {"levels": ["Выкл", "Низкое", "Среднее", "Высокое", "Очень высокое", "Максимум"], "off_note": "Эта модель не может не рассуждать: «Выкл» отправляется как «Низкое».",
           "medium_note": "У этой модели нет уровня «Среднее»: отправляется как «Высокое».", "medium_hint": "отправляется как «Высокое»"},
}


def shot(page, name: str) -> None:  # type: ignore[no-untyped-def]
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(SHOTS) / name), full_page=False)


def picker(browser, lang: str, scheme: str, viewport: dict, problems: list[str], **context) -> None:  # type: ignore[no-untyped-def]
    phone = viewport["width"] < 1024
    where = f"[picker {lang} {scheme} {viewport['width']}]"
    say = lambda text: problems.append(f"{where} {text}")  # noqa: E731
    words = WORDS[lang]
    composer.HOST = composer.Host()
    # The session's model cannot stop thinking, as Opus 5.5 cannot, and the session is set to off.
    composer.HOST.effort_levels = {"opus": EFFORT.plan("", "claude-opus-5-5")}
    composer.HOST.thinking = False
    page = browser.new_context(viewport=viewport, color_scheme=scheme, **context).new_page()
    page.route("**/api/**", composer.stub)
    page.goto(f"{BASE}/agents/{composer.SESSION}?token=t&scheme={scheme}&lang={lang}")
    page.wait_for_selector(".composer .roundbtn.primary", timeout=15000)
    page.locator(".composer .model-select").click()
    page.wait_for_selector(".model-picker .model-effort-seg [role=radio]", timeout=5000)
    page.wait_for_timeout(600)  # a phone's sheet slides up; the picture is of where it settles
    choices = page.locator(".model-picker .model-effort-seg [role=radio]")
    if choices.all_inner_texts() != words["levels"]:
        say(f"the row offers {choices.all_inner_texts()}")
    cut = page.evaluate("""() => [...document.querySelectorAll('.model-picker .model-effort-seg [role=radio] .segmented-label')]
        .filter((label) => label.scrollWidth > label.clientWidth + 1 || label.getBoundingClientRect().width > label.parentElement.getBoundingClientRect().width + 1)
        .map((label) => label.textContent)""")
    if cut:
        say(f"cut short: {cut}")
    row = page.locator(".model-picker .model-effort-seg").bounding_box()
    width = viewport["width"]
    if not row or row["x"] < 0 or row["x"] + row["width"] > width:
        say(f"the row is outside the window: {row}")
    boxes = [choices.nth(i).bounding_box() for i in range(choices.count())]
    if phone and boxes and len({round(box["y"]) for box in boxes if box}) != 2:
        say(f"a phone does not stand the six in two rows: {boxes}")
    if choices.first.get_attribute("title") != words["off_note"]:
        say(f"Off's tooltip is {choices.first.get_attribute('title')!r}")
    note = page.locator(".model-picker .model-effort-sent")
    if not note.count() or note.inner_text() != words["off_note"] or note.get_attribute("data-sent") != "low":
        say(f"the note under the row is {note.all_inner_texts()}")
    if any(choices.nth(i).get_attribute("title") for i in range(1, 6)):
        say("a level Opus 5.5 has names another one")
    shot(page, f"picker-{lang}-{scheme}{'-phone' if phone else ''}.png")
    before = len(composer.posts("/model"))
    choices.last.click()
    if not composer.reached(page, "/model", before, f"{where} the max pick", problems):
        say("the pick did not reach the host")
    elif composer.posts("/model")[-1][2] != {"thinking": True, "reasoning_effort": "max"}:
        say(f"Max went out as {composer.posts('/model')[-1][2]}")
    page.wait_for_timeout(200)
    if page.locator(".model-picker .model-effort-sent").count():
        say("a level the model has still carries a note")
    page.context.close()


def settings_view() -> dict:
    view = copy.deepcopy(SETTINGS)
    # Settings → Translation names the effort of the model the host suggests, DeepSeek here.
    view["translation"] = {**view["translation"], "preset": "", "suggested": "deepseek-flash"}
    return view


def settings(browser, lang: str, scheme: str, viewport: dict, problems: list[str], **context) -> None:  # type: ignore[no-untyped-def]
    phone = viewport["width"] < 1024
    where = f"[settings {lang} {scheme} {viewport['width']}]"
    say = lambda text: problems.append(f"{where} {text}")  # noqa: E731
    words = WORDS[lang]
    page = browser.new_context(viewport=viewport, color_scheme=scheme, **context).new_page()

    def route(route) -> None:  # type: ignore[no-untyped-def]
        path = route.request.url.split("?", 1)[0]
        rel = path[path.index("/api/"):]
        if rel == "/api/settings" and route.request.method == "GET":
            return respond(route, settings_view())
        return stub(route)

    page.route("**/api/**", route)
    page.goto(f"{BASE}/settings/models?token=t&lang={lang}&scheme={scheme}")
    page.wait_for_selector(".prov-row", timeout=15000)
    # The default model's effort: DeepSeek Flash is the default, and its list names High beside Medium.
    default = page.locator("#default-effort")
    default.scroll_into_view_if_needed()
    default.click()
    page.wait_for_selector(".dropdown-list [role=option]", timeout=5000)
    options = page.locator(".dropdown-list [role=option]")
    if options.count() != 6:
        say(f"the default model's effort offers {options.count()} levels")
    medium = page.locator(".dropdown-list [role=option][data-value='medium']")
    if words["medium_hint"] not in medium.inner_text():
        say(f"the default model's Medium reads {medium.inner_text()!r}")
    if words["medium_hint"] in page.locator(".dropdown-list [role=option][data-value='low']").inner_text():
        say("Low, which DeepSeek has, names another level")
    shot(page, f"settings-default-effort-{lang}-{scheme}{'-phone' if phone else ''}.png")
    page.keyboard.press("Escape")
    # The preset itself: five efforts beside the thinking switch, Medium on and named as High.
    for _ in range(page.locator(".prov-row").count()):
        closed = page.locator('.prov-row[aria-expanded="false"]')
        if not closed.count():
            break
        closed.first.click()
    preset = page.locator('.pmodel[data-preset="deepseek-flash"]').first
    preset.locator(".pmodel-open").first.click()
    efforts = preset.locator(".segmented[role=group] button[data-value]")
    efforts.first.wait_for(timeout=5000)
    if efforts.all_inner_texts() != words["levels"][1:]:
        say(f"the preset offers {efforts.all_inner_texts()}")
    if preset.locator("button[data-value='medium']").get_attribute("title") != words["medium_note"]:
        say(f"Medium's tooltip is {preset.locator('button[data-value=medium]').get_attribute('title')!r}")
    if words["medium_note"] not in preset.inner_text():
        say("the preset's effort row does not say Medium is sent as High")
    cut = preset.evaluate("""(box) => [...box.querySelectorAll('.preset-efforts button')]
        .filter((button) => button.scrollWidth > button.clientWidth + 1 || button.getBoundingClientRect().right > box.getBoundingClientRect().right + 1)
        .map((button) => button.textContent)""")
    if cut:
        say(f"the preset's efforts are cut or stick out: {cut}")
    preset.locator("button[data-value='medium']").scroll_into_view_if_needed()
    shot(page, f"settings-preset-effort-{lang}-{scheme}{'-phone' if phone else ''}.png")
    widths = page.evaluate("[document.documentElement.scrollWidth, document.documentElement.clientWidth]")
    if widths[0] > widths[1]:
        say(f"the page scrolls sideways: {widths}")

    # A task's effort: the translator's list names what the suggested model gets.
    page.goto(f"{BASE}/settings/translation?token=t&lang={lang}&scheme={scheme}")
    page.wait_for_selector("#translation-effort", timeout=10000)
    page.locator("#translation-effort").scroll_into_view_if_needed()
    page.locator("#translation-effort").click()
    page.wait_for_selector(".dropdown-list [role=option]", timeout=5000)
    if page.locator(".dropdown-list [role=option]").count() != 7:
        say(f"the translator's effort offers {page.locator('.dropdown-list [role=option]').count()} choices, not the default and six levels")
    if words["medium_hint"] not in page.locator(".dropdown-list [role=option][data-value='medium']").inner_text():
        say("the translator's Medium does not name High")
    shot(page, f"settings-task-effort-{lang}-{scheme}{'-phone' if phone else ''}.png")
    page.context.close()


def main() -> int:
    problems: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM)
        for lang in ([LANG] if LANG else ["en", "ru"]):
            for scheme in ("dark", "light"):
                picker(browser, lang, scheme, {"width": 1920, "height": 1080}, problems)
                picker(browser, lang, scheme, {"width": 390, "height": 844}, problems, is_mobile=True, has_touch=True)
                settings(browser, lang, scheme, {"width": 1920, "height": 1080}, problems)
                settings(browser, lang, scheme, {"width": 390, "height": 844}, problems, is_mobile=True, has_touch=True)
        browser.close()
    print("problems:", problems or "none")
    return 1 if problems else 0


if __name__ == "__main__":
    expect_app(BASE)
    failed = main()
    sys.exit(failed or composer.UNHANDLED.report() or SETTINGS_UNHANDLED.report())
