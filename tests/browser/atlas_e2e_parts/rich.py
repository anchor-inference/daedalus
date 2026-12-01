"""Rich answers on a real host: the assistant's run is taught the answer shapes, and what it writes in them is drawn.

The scripted model answers a question with a person's card that names a page of the vault as ``[[slug]]``,
figures and a bar chart; the check reads, in the real browser on the real host, that the request carried the
shared vocabulary and the assistant's own uses of it, that the card opens the page in Memory, the figures and
the bars are drawn, and nothing runs past a phone's screen. The same answer shows a picture the vault keeps by its
raw id and a formula: the picture is read through Atlas's raw route and drawn, a press opens it full size, and the
formula is typeset by the math chunk. Settings → Chat's Plain, saved through the real
route, takes the blocks out of the next run's prompt and puts them back when Rich is chosen again.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from urllib.parse import quote

from playwright.sync_api import Browser, expect

from daedalus.atlas.prompts import ASSISTANT_SHAPES
from daedalus.config import ATLAS_TOOLS
from daedalus.host.answer_style import PLAIN, answer_style_section
from tests.browser.atlas_e2e_parts.base import Host, ok, open_app, page_by_title

PHONE = {"viewport": {"width": 390, "height": 844}, "color_scheme": "dark", "is_mobile": True, "has_touch": True}


def system_of(request: object) -> str:
    return "\n".join(str(getattr(block, "text", getattr(block, "content", ""))) for message in getattr(request, "messages", [])
                     if str(getattr(message, "role", "")).endswith("system") for block in message.content_blocks)


def answer_style(host: Host, style: str) -> None:
    current = ok(host.api.get("/api/settings"))
    ok(host.api.put("/api/settings", json={"answer_style": style, "base_revision": current["revision"]}))
    assert ok(host.api.get("/api/settings"))["answer_style"] == style


def run(host: Host, browser: Browser, word: Callable[[str, str], str]) -> None:
    page_ref = page_by_title(host, "MARK-first")
    slug = page_ref["slug"]
    # A picture whose file is still in the vault: the removal part before this one may have deleted some.
    pictures = [item for item in ok(host.api.get("/api/atlas/raw", params={"mime": "image"}))["items"]
                if host.api.get(f"/api/atlas/raw/{item['id']}", params={"variant": "thumb"}).status_code == 200]
    assert pictures, "the vault holds no picture to show"
    raw_id = pictures[0]["id"]
    host.model.archivist[:] = [
        {"tool": "WikiSearch", "args": {"query": "личная вики"}},
        {"text": f":::entity\ntitle: [[{slug}]]\nmeta: страница · из Избранного\nГлавное о личной вики.\n:::\n\n"
                 ":::stats\n12 — страниц\n==3 — исходника==\n:::\n\n:::chart По месяцам\nОкт — 4\nНоя — 9\n:::\n\n"
                 f"![Чек]({'raw:' + raw_id})\n\nРост за месяц $\\frac{{9}}{{4}} \\approx 2{{,}}25$, а не $5 и $10."},
    ]
    context = browser.new_context(**PHONE)
    page = context.new_page()
    open_app(page, host, "/atlas")
    field = page.locator(".atlas-today .composer-field")
    field.fill(word("What do I have about my wiki?", "Что у меня есть про вики?"))
    page.locator(".atlas-today .composer .roundbtn.primary").click()
    talk = page.locator(".atlas-today-talk")
    expect(talk.locator(".rchart .rbar-fill")).to_have_count(2, timeout=40000)
    seen = system_of(host.model.seen[-1])
    assert ":::stats" in seen and ASSISTANT_SHAPES.strip()[:60] in seen, "the assistant's run was not taught the answer shapes"
    assert answer_style_section("rich", tools=ATLAS_TOOLS).strip()[:200] in seen, "the vocabulary is not the shared one"
    card = talk.locator(f".rcard-inapp a.rcard-title[href='/app/atlas/memory/pages/{quote(slug, safe='')}']")
    expect(card).to_have_count(1)
    assert card.inner_text().strip() == page_ref["title"], (card.inner_text(), page_ref["title"])
    expect(talk.locator(".rstat")).to_have_count(2)
    picture = talk.locator(f"button.ans-img[data-img='raw'][data-target='{raw_id}']")
    try:
        expect(picture).to_have_class(re.compile(r"\bready\b"), timeout=15000)
    except AssertionError:
        raise AssertionError(f"the kept picture {pictures[0]} was not drawn: {picture.evaluate('b => b.outerHTML')}") from None
    assert picture.locator("img").evaluate("img => img.naturalWidth") > 0, "the kept picture was not drawn"
    expect(talk.locator(".math .katex")).to_have_count(1, timeout=15000)
    assert page.evaluate("() => document.documentElement.scrollWidth <= innerWidth"), "a rich answer runs past the phone's screen"
    picture.click()
    expect(page.locator(".media-viewer img")).to_have_count(1, timeout=10000)
    page.keyboard.press("Escape")
    expect(page.locator(".media-viewer")).to_have_count(0)
    card.click()
    page.wait_for_url(f"**/atlas/memory/pages/{quote(slug, safe='')}**")
    context.close()

    # Plain, chosen in Settings, reaches the next run; Rich comes back the same way.
    answer_style(host, "plain")
    host.model.archivist[:] = [{"text": word("Plain.", "Просто.")}]
    context = browser.new_context(**PHONE)
    page = context.new_page()
    open_app(page, host, "/atlas")
    page.locator(".atlas-today .composer-field").fill(word("And now?", "А теперь?"))
    page.locator(".atlas-today .composer .roundbtn.primary").click()
    # The conversation's own answer: a helper's report under it is drawn by the same renderer and comes later in the page.
    expect(page.locator(".atlas-today-talk .answer:not(.subagent-report-text)").last).to_contain_text(word("Plain.", "Просто."), timeout=40000)
    seen = system_of(host.model.seen[-1])
    assert PLAIN.strip() in seen and ":::stats" not in seen, "Plain did not reach the assistant's prompt"
    context.close()
    answer_style(host, "rich")
