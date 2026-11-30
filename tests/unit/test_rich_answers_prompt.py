"""The answer shapes: one vocabulary, in every prompt that writes for the app, whatever the working rules say.

The syntax moved from a skill into the working rules once, because the model rarely loaded the skill. The
rules are the operator's to replace, though, and an installation whose rules had been saved before that
move never heard of a block: fifty ordinary answers in a row without one, and Atlas's assistant, whose
prompt never carried them, wrote paragraphs and tables. These tests hold the next move: the vocabulary is
its own section, present with any rules, shared word for word by the ordinary prompt and Atlas's, rich by
default and plain only when chosen; its examples come out as tidy text in Telegram.
"""

from __future__ import annotations

import re
from pathlib import Path

from daedalus.atlas import prompts as atlas_prompts
from daedalus.config import RuntimeConfig
from daedalus.host import prompts
from daedalus.host.answer_style import MEDIA, PLAIN, RICH, answer_style_section
from daedalus.stores.database import Database
from daedalus.transport.telegram.render import flatten_evidence
from tests.support.models import model_config
from tests.unit.test_tool_surface import _manager, _system

ROOT = Path(__file__).resolve().parents[2]


def _example(opener: str) -> str:
    """One indented example block of the vocabulary, as the model would write it."""
    text = answer_style_section("rich")
    lines = text[text.index(f"    {opener}"):].split("\n")
    return "\n".join(line.removeprefix("    ") for line in lines[: lines.index("    :::") + 1])


def test_every_kind_of_block_is_taught_once_with_the_content_it_is_for() -> None:
    rich = answer_style_section("rich")
    for syntax in (":::card", ":::entity", ":::flow", ":::stats", ":::timeline", ":::chart", "mermaid", "[^](url)", "Widget", "AttachMedia", "a table"):
        assert syntax in rich, syntax
    # A decision, not a list of syntax: each block is named after the content that calls for it.
    assert re.search(r"→ :::stats", rich) and re.search(r"→ :::timeline", rich) and re.search(r"→ :::chart", rich)
    assert "fallback" in rich and "stays a sentence" in rich
    # Not in the working rules any more: a saved copy of the rules would carry an old copy of it.
    assert ":::card" not in prompts.DEFAULT_RULES and ":::flow" not in prompts.DEFAULT_RULES
    assert not (ROOT / "skills" / "rich-answers").exists()


def test_plain_is_chosen_never_assumed() -> None:
    assert answer_style_section("plain") == PLAIN and ":::" not in PLAIN.replace("no ::: blocks", "")
    assert answer_style_section("") == answer_style_section("rich") == answer_style_section("something new")
    assert RuntimeConfig().answer_style == "rich"
    assert MEDIA not in answer_style_section("rich", media=False)


def test_atlas_carries_the_same_vocabulary_and_its_own_uses_of_it() -> None:
    sections = atlas_prompts.assistant_sections(language="")
    joined = "".join(sections)
    assert answer_style_section("rich", media=False) in sections
    # Its uses point at pages as [[slug]], which the app opens in Memory, and name the shapes it needs most.
    for shape in (":::entity with title: [[slug]]", ":::card per page", ":::timeline", ":::stats", ":::chart", "no block"):
        assert shape in atlas_prompts.ASSISTANT_SHAPES, shape
    # Atlas has no AttachMedia or Widget: it is not told to use them.
    assert "Widget" not in joined and "AttachMedia" not in joined
    plain = "".join(atlas_prompts.assistant_sections(language="", style="plain"))
    assert PLAIN in plain and atlas_prompts.ASSISTANT_SHAPES not in plain and ":::entity" not in plain
    # The cached prefix stays the same bytes from turn to turn.
    assert atlas_prompts.assistant_sections(language="") == sections


async def test_an_ordinary_chat_is_taught_the_shapes_even_with_rules_of_its_own(settings: object, db: Database) -> None:
    config = model_config()
    config.prompt.rules = "Working rules:\n- Answer briefly.\n"
    manager = await _manager(settings, db, config)  # type: ignore[arg-type]
    try:
        state = await manager.create_session("chat")
        system = _system(await manager._build_engine(state, "run-rules"))
        assert "Answer briefly." in system and ":::stats" in system and ":::card" in system
        manager.config.answer_style = "plain"
        plain = _system(await manager._build_engine(state, "run-plain"))
        assert PLAIN.strip() in plain and ":::stats" not in plain
    finally:
        await manager.close()


def test_the_examples_read_as_text_in_telegram() -> None:
    card = flatten_evidence(_example(":::card"))
    assert ":::" not in card and "title:" not in card and "meta:" not in card
    assert card.startswith("**[1. Name](https://its-own-page)** · *My pick*")
    flow = flatten_evidence(_example(":::flow"))
    assert ":::" not in flow and "note:" not in flow
    assert flow.splitlines() == [
        "**💡 Title**",
        "💬 Customer — writes in",
        "↓ cannot answer",
        "🤖 **Assistant** — answers → 🎧 Operator — takes the rest",
        "*a caption*",
    ]
    assert flatten_evidence(_example(":::stats")).strip() == "**23** pages · **31** sources"
    assert flatten_evidence(_example(":::timeline")).strip().splitlines() == [
        "**Title**", "- **2026-03-02** — Moved — to Lisbon", "- **2026-05** — First day at work"]
    assert flatten_evidence(_example(":::chart")).strip().splitlines() == [
        "**Notes per month**", "Sep █████ 12 notes", "Oct ████████████ 31 notes"]


def test_the_vocabulary_stays_small_enough_for_every_request() -> None:
    # About 670 tokens of a Qwen tokenizer (the block it replaced in the rules was about 420); it sits near
    # the head of every request of every session, so growing it is a decision.
    assert len(RICH) <= 2_700, len(RICH)
    assert len(atlas_prompts.ASSISTANT_SHAPES) <= 1_200, len(atlas_prompts.ASSISTANT_SHAPES)
