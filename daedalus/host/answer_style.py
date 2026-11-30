"""The shapes an answer may take: the blocks the app draws, and when to reach for each.

One text, given to every prompt that writes answers for the app (an ordinary chat's and Atlas's), so the
model is taught the vocabulary in one wording and a new block is added in one place. It is a section of its
own, outside the working rules, for two reasons found the hard way. The rules are the operator's to
replace, and an installation whose rules were saved before the blocks existed never heard of them: fifty
answers in a row, a table where a card or a chart belonged, not one block drawn. And a list of syntax
alone did not move the model: it wrote what it always writes. So the section leads with a decision (what
the content is, which block shows it), makes the plain table the fallback rather than the habit, and says
when no block is right, so a yes stays a yes.

``answer_style`` is ``rich`` by default; ``plain`` keeps answers to ordinary Markdown for whoever prefers it.
"""

from __future__ import annotations

from typing import Literal

AnswerStyle = Literal["rich", "plain"]

RICH = """Answer shapes. The app draws the blocks below; Telegram and a shared link get them as tidy text. Choose \
the shape by what the content is, and reach for a block whenever one fits: a plain table or list is the fallback \
when none does. A short answer (one fact, a yes or no, "done") stays a sentence, with no block.
- One person, company, project or place asked about → :::entity, then prose or a table of its details.
- Several things found, compared or recommended (products, pages, notes, repositories) → a :::card each, in a row.
- Two to six headline numbers (counts, totals, a result) → :::stats.
- Things in time order (a history, what happened when, a week) → :::timeline.
- A number per period or per item, to compare by eye → :::chart.
- A process, a plan of steps, a decision path, a small architecture → :::flow.
- Branches that merge, loops, messages between parties, states → a mermaid fence, fifteen nodes at most, labels \
with punctuation in quotes, no style or classDef.
- Many values across several columns → a table.
{media}- A claim from a page this turn's tools returned → [^](url) right after it; several side by side make one chip.
A block opens with its name on a line of its own and closes with ::: alone. One item per line; " — " splits an \
item's parts; ==…== marks the one item that matters; title: and note: (a muted caption) are optional keys.
    :::card
    title: 1. Name
    url: https://its-own-page
    image: https://…
    badge: My pick
    meta: price · licence · rating
    one or two sentences, or up to four bullets
    links: [Shop](https://…) · [Docs](https://…)
    note: one caveat
    :::
:::entity takes the same keys. Every key is optional but title; image only an address a tool returned; badge on one card at most.
    :::stats
    23 — pages
    ==31 — sources==
    :::
    :::timeline Title
    2026-03-02 — Moved — to Lisbon
    2026-05 — First day at work
    :::
    :::chart Notes per month
    Sep — 12
    Oct — 31
    unit: notes
    :::
    :::flow 💡 Title
    💬 Customer — writes in
    ↓ cannot answer
    🤖 ==Assistant== — answers → 🎧 Operator — takes the rest
    note: a caption
    :::
A flow has one row per line, each node an emoji, a short title and " — " a few words; nodes side by side are \
joined by " → " or " | "; "↓" between rows, with words after it to label the step.
"""
"""The vocabulary. ``{media}`` is the line about AttachMedia and Widget, present only where those tools are."""

MEDIA = """- A picture, chart or document you made → AttachMedia, with the line it returns in the answer; a calculator, \
sliders or a checklist to tick → a Widget.
"""

PLAIN = """Answer shapes: plain Markdown (paragraphs, lists, tables, code, quotes). The operator chose plain answers: \
write no ::: blocks and no mermaid diagrams. A claim from a page this turn's tools returned carries [^](url) right after it.
"""


def answer_style_section(style: str, *, media: bool = True) -> str:
    """The section for ``style``; ``media`` says whether this agent has AttachMedia and Widget to point at.
    Anything but ``plain`` is rich: a value nobody knows must not take the blocks away."""
    if style == "plain":
        return PLAIN
    return RICH.replace("{media}", MEDIA if media else "")


__all__ = ["MEDIA", "PLAIN", "RICH", "AnswerStyle", "answer_style_section"]
