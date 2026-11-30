"""The assistant and its screens on a real host: an empty vault's first screen on a phone, the six places by
name, Today's composer at the bottom of the phone's screen, a question asked and answered with a cited page, a
memory note of the ordinary chats found and said to come from there, Save making a drop, People and Timeline
drawing what the host holds, an old address landing on Sources, and no name of the assistant's tools anywhere
on any of its screens."""

from __future__ import annotations

import re
import tempfile
from collections.abc import Callable
from pathlib import Path
from urllib.parse import quote

from playwright.sync_api import Browser, Page, expect
from protocore.contracts.memory import MemoryScope

from daedalus.atlas.model import EpisodeItem
from daedalus.config import ATLAS_TOOLS
from tests.browser import offline
from tests.browser.atlas_e2e_parts.base import CURRENT, Host, open_app, page_by_title, send_drop, settled_card, shot

PHONE = {"viewport": {"width": 390, "height": 844}, "color_scheme": "dark", "is_mobile": True, "has_touch": True}
SCREENS = ("/atlas", "/atlas/memory/pages", "/atlas/memory/kinds", "/atlas/memory/journal", "/atlas/people", "/atlas/timeline",
           "/atlas/sources/incoming", "/atlas/sources/telegram", "/atlas/sources/vault", "/atlas/settings")

NAMED = """names => {
  const all = document.body.innerText + ' ' + [...document.querySelectorAll('*')].flatMap(e => [...e.attributes].map(a => a.value)).join(' ');
  return names.filter(n => new RegExp('\\\\b' + n + '\\\\b').test(all));
}"""
"""The tool names a page shows, in its text or any attribute. ``Timeline`` and ``Profile`` are English words a
screen may use (the Timeline place is called that in English), so they are held to the attributes and the steps."""

WORDS = {"Timeline", "Profile"}


def tool_names(page: Page) -> list[str]:
    compound = [n for n in ATLAS_TOOLS if n not in WORDS]
    found = page.evaluate(NAMED, compound)
    steps = page.locator(".act .verb").all_inner_texts()
    return found + [n for n in WORDS for s in steps if n in s]


def first_screen(host: Host, browser: Browser, word: Callable[[str, str], str]) -> None:
    """A host over an empty vault, on a phone: who the assistant is, three starters, the composer, no empty panel."""
    with tempfile.TemporaryDirectory(prefix="atlas-e2e-empty-") as scratch:
        # The machine's encoder, as the first host has it: without it the host would fetch one, and the check is offline.
        offline.seed_encoder(Path(scratch) / "state")
        blank = Host(Path(scratch), host.model, host.clip_port, host.telegram)
        CURRENT[:] = [blank]
        try:
            with blank:
                context = browser.new_context(**PHONE)
                page = context.new_page()
                open_app(page, blank, "/atlas")
                page.wait_for_selector(".atlas-hero.first [data-starter]", timeout=30000)
                expect(page.locator(".atlas-hero.first [data-starter]")).to_have_count(3)
                expect(page.locator(".atlas-hero.first")).to_contain_text(word("Tell me about yourself", "Расскажите о себе"))
                assert page.locator(".atlas-daycard, .atlas-today-day, .chat-empty").count() == 0, "an empty vault draws an empty panel"
                field = page.locator(".atlas-today .composer-field").bounding_box()
                assert field and field["y"] + field["height"] <= 844, f"the composer is below the phone's screen: {field}"
                shot(page, "assistant-first")
                context.close()
        finally:
            CURRENT[:] = [host]
            # The blank host booked its calls through the run's one scripted model, which it pointed at its own
            # database; closed now, it made every later part's compile call fail with "database is not open".
            host.model.db = host.app.db


def run(host: Host, browser: Browser, word: Callable[[str, str], str]) -> None:
    first_screen(host, browser, word)
    # A note the ordinary chats learned, which only MemoryLookup can bring into the conversation.
    host.call(lambda app: app.manager.memory_entries.remember(MemoryScope.global_, "", "Оператор пьёт чай улун без сахара MARK-memory", kind="preference",
                                                             metadata={"topics": []}, origin="operator"))
    cited = page_by_title(host, "MARK-first")
    host.model.archivist[:] = [
        {"tool": "WikiSearch", "args": {"query": "личная вики"}},
        {"tool": "MemoryLookup", "args": {"query": "чай улун"}},
        {"text": f"По вашим страницам: [[{cited['slug']}]]. Из памяти чатов: вы пьёте улун без сахара."},
    ]
    context = browser.new_context(**PHONE)
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    open_app(page, host, "/atlas")
    field = page.locator(".atlas-today .composer-field")
    field.wait_for()
    box = field.bounding_box()
    assert box and 700 <= box["y"] and box["y"] + box["height"] <= 844, f"the composer is not at the bottom of the phone's screen: {box}"
    send = page.locator(".atlas-today .composer .roundbtn.primary").bounding_box()
    assert send and send["x"] + send["width"] <= 390 - 8 and send["y"] + send["height"] <= 844, f"the send button leaves its field: {send}"
    assert page.evaluate("() => document.documentElement.scrollWidth <= 390 && document.documentElement.scrollHeight <= innerHeight + 1")
    # The six places, named, in the drawer the phone opens.
    page.locator(".ph-menu:visible").first.click()
    page.wait_for_selector(".ph-drawer-root.open .atlas-nav .sb-nav-t")
    names = page.locator(".ph-drawer-root.open .atlas-nav .sb-nav-t").all_inner_texts()
    expected = [word("Today", "Сегодня"), word("Memory", "Память"), word("People", "Люди"), word("Timeline", "Хроника"), word("Sources", "Источники"), word("Settings", "Настройки")]
    assert names[:6] == expected, names
    page.keyboard.press("Escape")
    open_app(page, host, "/atlas")
    field = page.locator(".atlas-today .composer-field")
    field.fill(word("What do you know about my wiki and my tea?", "Что ты знаешь о моей вики и о чае?"))
    # On a phone Enter is a new line; the round button sends, and it says it asks.
    ask = page.locator(".atlas-today .composer .roundbtn.primary")
    assert ask.get_attribute("aria-label") == word("Ask", "Спросить"), ask.get_attribute("aria-label")
    ask.click()
    talk = page.locator(".atlas-today-talk")
    try:
        expect(talk).to_contain_text("Из памяти чатов", timeout=40000)
    except AssertionError:
        raise AssertionError(f"no answer from the assistant; the conversation reads: {talk.inner_text()[-800:]!r}") from None
    link = talk.locator(f"a[href='/app/atlas/memory/pages/{quote(cited['slug'], safe='')}']").first
    expect(link).to_be_visible()
    # Written as [[slug]] by the model, the link reads as the page's title.
    assert link.inner_text().strip() == cited["title"], (link.inner_text(), cited["title"])
    # The day's card is a line in the flow: the conversation starts under it, nothing of it covered.
    covered = page.evaluate("""() => { const c = document.querySelector('.atlas-daycard'); if (!c) return '';
      const b = c.getBoundingClientRect(), list = document.querySelector('.atlas-today .chat-body').getBoundingClientRect();
      const line = c.querySelector('.atlas-daycard-line');
      if (list.top + 1 < b.bottom) return 'the conversation starts under the card';
      if (line && line.getBoundingClientRect().right > b.right) return 'the line of the card runs past it';
      return ''; }""")
    assert not covered, covered
    assert page.locator(".pagehead .atlas-model-chip").count() == 0, "the phone's header names the model a second time"
    # The lookup reached the note and said where it came from; the step says it in words.
    answered = ["\n".join(str(getattr(b, "content", "")) for m in r.messages for b in m.content_blocks) for r in host.model.seen]
    assert any("MARK-memory" in text and "[memory:" in text for text in answered), "MemoryLookup did not bring the chats' note into the turn"
    # The turn's steps fold under one line, and two look-ups in a row under their family's sentence; opened,
    # each says in words what it did.
    # The question's own turn is the last one: an earlier part's turn folds its steps under the same words.
    folded = talk.get_by_text(re.compile(word(r"\d+ steps?", r"\d+ шаг"))).last
    if folded.count():
        folded.click()
    for group in talk.locator(".group").all():
        # A group opens itself while it runs and stays open; a press on an open one would close it.
        if group.locator(".act:not(.head)").count() == 0:
            group.locator(".act.head").first.click()
    said = word("Looked in your chats' memory", "Посмотрел в памяти чатов")
    try:
        expect(talk).to_contain_text(said)
    except AssertionError:
        raise AssertionError(f"no step says {said!r}; the conversation reads: {talk.inner_text()[-900:]!r}") from None
    assert tool_names(page) == [], tool_names(page)
    after = host.call(lambda app: app.db.fetchone("SELECT COUNT(*) AS n FROM atlas_nodes WHERE body_md LIKE '%MARK-memory%'"))
    assert after["n"] == 0, "the memory note was copied into the wiki unasked"
    card = page.locator(".atlas-daycard").bounding_box()
    assert card is None or (card["x"] >= 15 and card["x"] + card["width"] <= 375), f"the day's card leaves the phone's gutters: {card}"
    shot(page, "assistant-answer")
    link.click()
    page.wait_for_selector(".atlas-article")
    # Save: the same composer keeps a note as a drop, which the pipeline files.
    open_app(page, host, "/atlas")
    field = page.locator(".atlas-today .composer-field")
    field.fill("Купить улун в субботу MARK-saved")
    page.locator("[data-action='composer-save']").click()
    open_app(page, host, "/atlas/sources/incoming")
    settled_card(page, "MARK-saved")
    # People: a person filed from a drop is a row with its relation; Timeline draws a sealed week.
    open_app(page, host, "/atlas/sources/incoming")
    page.wait_for_selector(".atlas-composer-field")
    send_drop(page, "Марина Волкова, архитектор, делает нам кухню MARK-person")
    settled_card(page, "MARK-person")
    person = page_by_title(host, "MARK-person")
    host.call(lambda app: app.extensions["atlas"].store.reshape_node(person["slug"], "set_kind", actor="operator", reason="a person", kind="person"))
    raws = host.call(lambda app: app.db.fetchall("SELECT id, extracted_text, created_at FROM atlas_raw_items WHERE extracted_text LIKE '%MARK-person%'"))
    raw = raws[0]
    excerpt = " ".join(str(raw["extracted_text"]).split()[:4])
    day = str(raw["created_at"])[:10]
    host.call(lambda app: app.extensions["atlas"].store.seal_episode(title="Кухня и Марина", level="week", period_from=day, period_to=day,
                                                                       summary_md="Неделя, когда Марина взялась за кухню.", items=[EpisodeItem(raw_id=raw["id"], quote=excerpt)],
                                                                       actor="operator"))
    open_app(page, host, "/atlas/people")
    expect(page.locator(".atlas-person-row", has_text="MARK-person")).to_be_visible(timeout=15000)
    open_app(page, host, "/atlas/timeline")
    page.wait_for_selector(".atlas-month, .atlas-episode-row", timeout=15000)
    expect(page.locator(".atlas-timeline")).to_contain_text("Марина взялась за кухню")
    # An old address of the mode lands on Sources, Incoming.
    open_app(page, host, "/atlas/drop")
    page.wait_for_url("**/app/atlas/sources/incoming**")
    # No screen of the mode names a tool of the assistant.
    for path in SCREENS:
        open_app(page, host, path)
        page.wait_for_selector(".atlas-page, .atlas-today, .atlas-graph", timeout=15000)
        page.wait_for_timeout(600)
        assert tool_names(page) == [], f"{path} names {tool_names(page)}"
        width = page.evaluate("() => document.documentElement.scrollWidth")
        assert width <= 390, f"{path} is {width}px wide on a phone"
    assert not errors, errors[:3]
    context.close()


__all__ = ["run"]
