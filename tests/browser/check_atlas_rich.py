"""Rich answers in Atlas's conversation, on a desktop and a phone: a person as a card that opens their page, pages
found as a row of cards, figures, a timeline, a bar chart and a clean-up plan, written the way the assistant's
prompt teaches. The check reads what is drawn (every block, each card's link into Memory, the page chips of the
prose) and that nothing on a 390-pixel phone runs past the screen; a card's title opens its page in place.

    APP_URL=http://127.0.0.1:<port>/app python3 tests/browser/check_atlas_rich.py

With SHOTS=<dir> it photographs the conversation at both widths, in Russian and English, dark and light.
"""
from __future__ import annotations

import os
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from api_stub import ATLAS, DEFAULT_APP, expect_app
from playwright.sync_api import Page, sync_playwright
from screenshots import UNHANDLED, stub

BASE = os.environ.get("APP_URL", DEFAULT_APP)
CHROMIUM = os.environ.get("CHROMIUM", "/usr/local/bin/chromium")
SHOTS = os.environ.get("SHOTS", "")

# The answers are the shapes the assistant's prompt asks for (daedalus/atlas/prompts.py), over the stub's pages.
TURNS = [
    ("Кто такой Алекс?", """:::entity
title: [[alex-k]]
meta: друг · советует рестораны в Токио
- Посоветовал Afuri в Сибуе — голосовой заметкой
- Связан с поездкой [[tokyo-trip-2027]]
note: с марта 2026, из Избранного
:::"""),
    ("Что у меня есть про ремонт кухни?", """Нашёл три страницы, главная первой:

:::card
title: [[project-019]]
meta: проект · обновлено вчера
Замеры, смета и подрядчик — всё по ремонту в одном месте.
:::
:::card
title: [[image-021]]
meta: изображение · 25 ноября
Чек на плитку: сумма и артикул.
:::
:::card
title: [[person-018]]
meta: человек · 20 ноября
Помогала со сметой.
:::"""),
    ("Сколько у меня всего и что было на прошлой неделе?", """:::stats
137 — страниц
212 — исходников
==9 — не разобрано==
41 — эпизод
:::

:::timeline Неделя 23–29 ноября
23 ноя — Ссылки про плитку — четыре сохранения
25 ноя — ==Выбрана плитка== — [[image-021]]
27 ноя — Смета обновлена — [[project-019]]
29 ноя — Заметка о Токио — [[tokyo-trip-2027]]
:::"""),
    ("Сколько заметок я сохранял по месяцам?", """:::chart Сохранено по месяцам
Июнь — 14
Июль — 22
Август — 9
Сентябрь — 31
Октябрь — 47
==Ноябрь — 89==
unit: шт.
note: ноябрь — импорт Избранного
:::

Рост почти вдвое каждый месяц с сентября."""),
    ("Составь план очистки: мои промпты, ссылки на фильмы, скриншоты чеков", """:::stats
71 — исходник уйдёт
8 — страниц в архив
:::

**Мои промпты** (23 исходника, 4 страницы): [[thought-000]], [[thought-010]]

**Фильмы и стримы** (31 исходник, 3 страницы): [[link-012]], [[link-022]]

**Скриншоты чеков** (17 исходников, 1 страница): [[image-021]]

Скажите «удаляй» — и я уберу всё по списку."""),
    ("Когда день рождения у Марины?", "14 марта — так записано на странице [[person-018]]."),
]


def seed() -> None:
    at = datetime.now(UTC) - timedelta(minutes=20)
    out: list[dict] = []
    seq = 1
    for question, answer in TURNS:
        for role, text in (("user", question), ("assistant", answer)):
            out.append({"role": role, "seq": seq, "text": text, "thinking": "", "tool_calls": [], "tool_results": [], "created_at": at.isoformat().replace("+00:00", "Z")})
            seq += 1
            at += timedelta(seconds=30)
    ATLAS.chat_session = RICH_SESSION
    ATLAS.chat_messages[RICH_SESSION] = out


RICH_SESSION = "a71a5a00r1c4"


def seeded() -> tuple[Callable[[], None], Callable[[], None]]:
    """The rich conversation in place of the stub's own, and the way back: for a state of ``atlas_shots``."""
    kept = ATLAS.chat_session

    def off() -> None:
        ATLAS.chat_session = kept
        ATLAS.chat_messages.pop(RICH_SESSION, None)

    return seed, off


def overflow(page: Page) -> list[str]:
    """The blocks of the answers that reach past the conversation's column, by their class."""
    return page.evaluate("""() => {
      const out = [];
      for (const answer of document.querySelectorAll('.atlas-today-talk .answer')) {
        const edge = answer.getBoundingClientRect().right + 1;
        for (const el of answer.querySelectorAll('.rcard, .rstat, .rmoment, .rbar-value, .rbar-track, .rblock-head'))
          if (el.getBoundingClientRect().right > edge) out.push(el.className);
      }
      if (document.documentElement.scrollWidth > innerWidth) out.push('page scrolls sideways');
      return out;
    }""")


def check(page: Page, phone: bool) -> None:
    talk = page.locator(".atlas-today-talk")
    talk.locator(".rchart").first.wait_for()
    assert talk.locator(".rcard-entity.rcard-inapp a.rcard-title[href='/app/atlas/memory/pages/alex-k']").count() == 1, "the person is a card that opens their page"
    titles = talk.locator(".rcards").nth(1).locator("a.rcard-title")
    assert titles.count() == 3 and all(h.startswith("/app/atlas/memory/pages/") for h in titles.evaluate_all("els => els.map(e => e.getAttribute('href'))"))
    assert talk.locator(".rstats").count() == 2 and talk.locator(".rstat.is-mark").count() == 1
    assert talk.locator(".rtimeline .rmoment").count() == 4 and talk.locator(".rmoment.is-mark").count() == 1
    widths = talk.locator(".rbar-fill").evaluate_all("els => els.map(e => e.getBoundingClientRect().width)")
    assert len(widths) == 6 and max(widths) == widths[-1] and widths[2] < widths[0] < widths[1], widths
    # A page named in the prose is a chip: a tinted background, not underlined text.
    chip = talk.locator(".answer p a[href='/app/atlas/memory/pages/image-021']").first
    assert chip.evaluate("e => getComputedStyle(e).backgroundColor") not in ("rgba(0, 0, 0, 0)", "transparent")
    # The one-line answer stays a line: no block.
    last = talk.locator(".answer").last
    assert last.locator(".rcard, .rblock").count() == 0
    bad = overflow(page)
    assert not bad, f"{'phone' if phone else 'desktop'}: {bad}"


def main() -> int:
    expect_app(BASE)
    seed()
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM, headless=True, args=["--no-sandbox"])
        for width, height, phone in ((1920, 1080, False), (390, 844, True)):
            for lang, scheme in (("ru", "dark"), ("en", "light")) if SHOTS else (("ru", "dark"),):
                context = browser.new_context(viewport={"width": width, "height": height}, color_scheme=scheme, device_scale_factor=2 if phone else 1, has_touch=phone)
                page = context.new_page()
                page.route("**/api/**", stub)
                page.goto(f"{BASE}/atlas/chat?token=t&lang={lang}")
                check(page, phone)
                if SHOTS:
                    os.makedirs(SHOTS, exist_ok=True)
                    tag = f"{'phone' if phone else 'wide'}-{lang}-{scheme}"
                    for at, sel in enumerate((".rcard-entity", ".rcards >> nth=1", ".rstats", ".rchart", ".rstats >> nth=1")):
                        page.locator(f".atlas-today-talk {sel}").first.scroll_into_view_if_needed()
                        page.wait_for_timeout(250)
                        page.screenshot(path=os.path.join(SHOTS, f"agent-rich-{tag}-{at}.png"))
                context.close()
        # A card's title opens its page in place, in the app's own router.
        context = browser.new_context(viewport={"width": 1920, "height": 1080}, color_scheme="dark")
        page = context.new_page()
        page.route("**/api/**", stub)
        page.goto(f"{BASE}/atlas/chat?token=t&lang=ru")
        page.locator(".atlas-today-talk a.rcard-title[href='/app/atlas/memory/pages/alex-k']").click()
        page.wait_for_url("**/atlas/memory/pages/alex-k**")
        assert len(context.pages) == 1, "the page opened in place, not in a new tab"
        context.close()
        browser.close()
    print("atlas rich answers: drawn")
    return UNHANDLED.report()


if __name__ == "__main__":
    sys.exit(main())
