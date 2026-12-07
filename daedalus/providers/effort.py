"""Which reasoning level a model is really sent, for each level the operator can choose.

The operator chooses one of six levels everywhere a level is chosen: off, low, medium, high, xhigh and
max. The vendors do not share that ladder. Claude Opus 4.6 has no xhigh, DeepSeek and Kimi K3 know only
low, high and max, Grok 4.7 stops at xhigh, the Codex models start at low and cannot be told not to
think, and Opus 5.5 cannot stop thinking at all. A level the model's API does not have is refused with a
400 by some of them and quietly read as something else by others.

One rule covers every gap: **a level the model lacks is sent as the nearest level it has, the higher of
two equally near, and the app names the level that is sent.** A level is never sent as off: only "off"
may turn thinking off, and a model that cannot stop thinking is sent its lowest level for it. Mapping
rather than greying out, because a session keeps its level when it moves to another model and a task's
level is chosen before its model is known; a level that went dead on some models would leave stored
choices meaning nothing. The rule is the one DeepSeek, GLM and Grok apply themselves to the values they
do not list, so nothing a model was sent before changes where a vendor already did this.

The ladders are what the vendors document (Anthropic's effort table, docs.grok.com, the Kimi and Z.ai
thinking guides, DeepSeek's thinking mode, Gemini's OpenAI compatibility page) and what the Codex and
Grok CLIs list in their model catalogues. A model none of them names keeps the old behaviour: its level
is sent as chosen and off sends nothing, since an unknown server may refuse a word it does not know.

The key proxy's Claude and Codex translations clamp the level again on their side
(``deploy/keyproxy/claude.py``, ``deploy/keyproxy/proxy.py``), so a caller that is not this host is
not refused either; ``tests/unit/test_effort_levels.py`` holds the two Claude tables to each other.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

LEVELS: tuple[str, ...] = ("off", "low", "medium", "high", "xhigh", "max")
"""The levels the operator chooses from, in order."""

ON = "on"
"""What a level is sent as on a model that thinks or not and takes no level: thinking on, no word for how much."""

_RANK = {level: index for index, level in enumerate(LEVELS)}

FULL = LEVELS
EFFORTS_ONLY = LEVELS[1:]
"""Every level but off: a model that always thinks."""


@dataclass(frozen=True)
class Ladder:
    """The levels one model has, and how its API is told not to think.

    ``levels`` is a subset of :data:`LEVELS`, or ``("off", "on")`` / ``("on",)`` for a model that takes
    no level at all. ``off_word`` is how "off" goes on the wire where the model has it: ``none`` as the
    effort (OpenAI's and DeepSeek's word, which the key proxy's Claude route reads as its own off), or
    ``thinking`` for the ``thinking: {"type": "disabled"}`` object Kimi K2 and GLM take instead.
    """

    levels: tuple[str, ...]
    off_word: str = "none"
    family: str = ""
    """What the tooltip names the model by when it explains a mapped level."""


def _ladder(levels: Sequence[str], off_word: str = "none", family: str = "") -> Ladder:
    return Ladder(tuple(levels), off_word, family)


# Prefixes of the model id with the provider's own prefix taken off (``anthropic/``, ``z-ai/``), lower
# case; the first that matches wins, so a longer id comes before the shorter one it starts with.
CLAUDE: tuple[tuple[str, Ladder], ...] = (
    # Thinking cannot be disabled on these: `disabled` and a budget are a 400 at every effort.
    ("claude-opus-5-5", _ladder(EFFORTS_ONLY, family="claude")),
    ("claude-fable-", _ladder(EFFORTS_ONLY, family="claude")),
    ("claude-mythos-", _ladder(EFFORTS_ONLY, family="claude")),
    # Off is `between_tools` on Sonnet 5.5, `disabled` on the rest; the key proxy says which.
    ("claude-sonnet-5-5", _ladder(FULL, family="claude")),
    ("claude-opus-5", _ladder(FULL, family="claude")),
    ("claude-sonnet-5", _ladder(FULL, family="claude")),
    ("claude-haiku-5", _ladder(FULL, family="claude")),
    ("claude-opus-4-8", _ladder(FULL, family="claude")),
    ("claude-opus-4-7", _ladder(FULL, family="claude")),
    # xhigh arrived with Opus 4.7.
    ("claude-opus-4-6", _ladder(("off", "low", "medium", "high", "max"), family="claude")),
    ("claude-sonnet-4-6", _ladder(("off", "low", "medium", "high", "max"), family="claude")),
    # Effort on Opus 4.5 stops at high; the older models take a thinking budget, one per level.
    ("claude-opus-4-5", _ladder(("off", "low", "medium", "high"), family="claude")),
    ("claude-", _ladder(FULL, family="claude")),
)

MODELS: tuple[tuple[str, Ladder], ...] = (
    *CLAUDE,
    # DeepSeek V4: `none`, `low`, `high`, `max`; medium and xhigh it reads as high itself.
    ("deepseek", _ladder(("off", "low", "high", "max"), family="deepseek")),
    # Kimi K3 and the Kimi Code models always think and take low, high and max; K2.7 Code thinks with no
    # level; K2.6 takes the thinking object and no level.
    ("kimi-k3", _ladder(("low", "high", "max"), family="kimi")),
    ("k3", _ladder(("low", "high", "max"), family="kimi")),
    ("kimi-for-coding", _ladder(("low", "high", "max"), family="kimi")),
    ("kimi-k2.7-code", _ladder((ON,), family="kimi")),
    ("kimi-k2", _ladder(("off", ON), off_word="thinking", family="kimi")),
    # GLM 5.3 and 5.4 always think and take low, high and max; 5.2 stops with `none` and reads low and
    # medium as high; the earlier ones take the thinking object alone.
    ("glm-5.4", _ladder(("low", "high", "max"), family="glm")),
    ("glm-5.3", _ladder(("low", "high", "max"), family="glm")),
    ("glm-5.2", _ladder(("off", "high", "max"), family="glm")),
    ("glm-", _ladder(("off", ON), off_word="thinking", family="glm")),
    # Grok: 4.6 and 4.7 low to xhigh, 4.5 to high, none of them stops; 4.3 alone takes `none`.
    ("grok-4.7", _ladder(("low", "medium", "high", "xhigh"), family="grok")),
    ("grok-4.6", _ladder(("low", "medium", "high", "xhigh"), family="grok")),
    ("grok-4.5", _ladder(("low", "medium", "high"), family="grok")),
    ("grok-4.3", _ladder(("off", "low", "medium"), family="grok")),
    # The Codex catalogue: every GPT-6 and GPT-5.6 model low to max (ultra is a Codex mode, not a level),
    # GPT-5.5 low to xhigh; none of them is offered `none`, and GPT-6.1 Sol and the Astras refuse it.
    ("gpt-6", _ladder(EFFORTS_ONLY, family="gpt")),
    ("gpt-5.6", _ladder(EFFORTS_ONLY, family="gpt")),
    ("gpt-5.5", _ladder(("low", "medium", "high", "xhigh"), family="gpt")),
    # Gemini 3 and 4 cannot stop thinking; xhigh only on Gemini 4 Neon and Hydrogen; 2.5 takes `none`.
    ("gemini-4-neon", _ladder(("low", "medium", "high", "xhigh"), family="gemini")),
    ("gemini-4-hydrogen", _ladder(("low", "medium", "high", "xhigh"), family="gemini")),
    ("gemini-4", _ladder(("low", "medium", "high"), family="gemini")),
    ("gemini-3", _ladder(("low", "medium", "high"), family="gemini")),
    ("gemini-2.5", _ladder(("off", "low", "medium", "high"), family="gemini")),
)

BONSAI = _ladder(("off", "low", "medium", "xhigh"), family="bonsai")
"""llama.cpp: the levels the Bonsai chat template takes (``high`` raises in it); off is ``enable_thinking``."""

TEMPLATE_SWITCH = _ladder(("off", ON), family="template")
"""vLLM: the chat template's ``enable_thinking`` and nothing more."""

DEEPSEEK_ROUTE = _ladder(("off", "low", "high", "max"), family="deepseek")
"""What a DeepSeek-shaped endpoint (DeepSeek, OpenCode Go) is sent for a model the tables do not name:
OpenCode passes DeepSeek's fields through, so its other models get DeepSeek's words."""

DEEPSEEK_SHAPED_KINDS = ("deepseek", "opencode")


def model_key(model: str) -> str:
    """The id the tables are read by: the routing prefix (``anthropic/``, ``z-ai/``) and a ``:free`` tag off.

    OpenRouter writes a Claude version with a dot (``claude-sonnet-4.6``) where Anthropic writes a dash;
    the other families write their dots the same everywhere."""
    key = model.strip().lower().rsplit("/", 1)[-1].split(":", 1)[0]
    return key.replace(".", "-") if key.startswith("claude-") else key


def ladder_for(kind: str, model: str) -> Ladder | None:
    """The ladder of ``model`` served by an endpoint of ``kind``; ``None`` for a model nothing here knows.

    The server decides first where it is the one reading the level (a local llama.cpp or vLLM, whatever
    model it loaded), the model's own family everywhere else.
    """
    if kind == "llamacpp":
        return BONSAI
    if kind == "vllm":
        return TEMPLATE_SWITCH
    key = model_key(model)
    for prefix, ladder in MODELS:
        if key.startswith(prefix):
            return ladder
    return DEEPSEEK_ROUTE if kind in DEEPSEEK_SHAPED_KINDS else None


def nearest(level: str, levels: Sequence[str]) -> str:
    """``level`` if the model has it, else the nearest level it has, the higher of two equally near.

    A level other than off is never answered with off; a model that takes no level answers ``on``."""
    if level in levels:
        return level
    if level != "off" and ON in levels:
        return ON
    graded = [have for have in levels if have in _RANK and have != "off"]
    if not graded:
        return ON if ON in levels else level
    want = _RANK.get(level, _RANK["medium"])
    return min(graded, key=lambda have: (abs(_RANK[have] - want), -_RANK[have]))


def sent_as(kind: str, model: str, level: str) -> str:
    """What ``level`` goes out as for ``model``: a level of :data:`LEVELS`, or :data:`ON`."""
    ladder = ladder_for(kind, model)
    return level if ladder is None else nearest(level, ladder.levels)


def plan(kind: str, model: str) -> dict[str, str]:
    """Every level the operator can choose and what it is sent as, for the app to name the ones that move.

    Empty for a model nothing here knows: the app then names no mapping, which is the truth, since the
    level goes out as chosen."""
    ladder = ladder_for(kind, model)
    if ladder is None:
        return {}
    return {level: nearest(level, ladder.levels) for level in LEVELS}


__all__ = ["BONSAI", "CLAUDE", "DEEPSEEK_ROUTE", "DEEPSEEK_SHAPED_KINDS", "EFFORTS_ONLY", "FULL", "LEVELS", "MODELS", "ON", "TEMPLATE_SWITCH", "Ladder", "ladder_for", "model_key", "nearest", "plan", "sent_as"]
