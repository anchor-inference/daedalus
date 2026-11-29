"""Which model compiles the wiki's drops, what each call costs, and when compiling has to wait.

The compiling model used to be whatever ``helper_preset`` gave an empty ``[atlas] compile_preset``: a
middle preset of the table by thinking, effort and context, which knows nothing of price. On the first
real import that was a metered Claude Opus, at about two cents a message and some eighty-five dollars for
the whole of Saved Messages, with nothing on the page saying so. Here the choice is made by price and
said out loud:

1. ``[atlas] compile_preset`` when the operator named one, whatever it costs (the caps still apply);
2. else the preset ``[translation]`` names, else the one ``[vision]`` names, else the next-message
   guess's: background helpers the operator already chose for being cheap;
3. else the cheapest preset of the table.

Steps 2 and 3 are the host's rule for every background role (:mod:`daedalus.host.helper_models`).

A preset reached by 2 or 3 must cost at most ``[atlas] auto_usd_per_mtok`` per million tokens by the host's
cost weight (:mod:`daedalus.host.helper_models`): a metered model by its price, a plan model by the API
price published for it (a plan spends a quota; it is not free), the operator's own hardware at nothing. A
model whose cost is not known is never chosen. With no safe preset the drops wait in the queue under "no compiling model chosen".

Every model call Atlas makes is booked in Usage under its own purpose (``atlas.compile``, ``atlas.vision``)
and also added to the :data:`METER` of the drop being compiled, so the drop's trace says which model
read it and what that cost.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

from daedalus.host import helper_models
from daedalus.host.helper_models import Choice, safe

PURPOSE_COMPILE = "atlas.compile"
PURPOSE_VISION = "atlas.vision"
PURPOSE_ENRICH = "atlas.enrich"
"""A page filed before the lookups existed, looked up and patched again: compiling, under the same caps, booked apart."""
CATEGORY = "atlas"

DEFAULT_COST_PER_DROP = 0.002
"""What a drop is guessed to cost before any has been compiled on the chosen model: a cheap model reading
about 3,000 tokens and writing 600. Replaced by the measured mean as soon as there is one."""


METER: ContextVar[list[dict[str, Any]] | None] = ContextVar("atlas_meter", default=None)
"""The model calls made for the drop being compiled in this task; None outside a drop."""

PURPOSE: ContextVar[str | None] = ContextVar("atlas_purpose", default=None)
"""The Usage purpose a call made in this task is booked under (the vision tool reads it), None outside Atlas."""


@contextmanager
def metered() -> Iterator[list[dict[str, Any]]]:
    """Collect the model calls made inside the block; each worker runs its drop in its own task, so two
    drops compiled at once never mix their calls."""
    calls: list[dict[str, Any]] = []
    token = METER.set(calls)
    try:
        yield calls
    finally:
        METER.reset(token)


@contextmanager
def booked_as(purpose: str) -> Iterator[None]:
    token = PURPOSE.set(purpose)
    try:
        yield
    finally:
        PURPOSE.reset(token)


def note_call(purpose: str, *, preset: str, model: str, input_tokens: int, output_tokens: int, cost_usd: float | None, billing: str) -> None:
    """Add one call to the drop's meter, when a drop is being compiled."""
    calls = METER.get()
    if calls is not None:
        calls.append({"purpose": purpose, "preset": preset, "model": model, "input_tokens": int(input_tokens),
                      "output_tokens": int(output_tokens), "cost_usd": cost_usd, "billing": billing})


def summed(calls: list[dict[str, Any]]) -> dict[str, Any]:
    """A drop's calls as its trace keeps them: the compiling model, the tokens and the money in all.
    ``cost_usd`` is None when some call had no price, so an unknown is never shown as free."""
    compile_calls = [c for c in calls if c["purpose"] == PURPOSE_COMPILE]
    main = compile_calls[-1] if compile_calls else calls[-1]
    costs = [c["cost_usd"] for c in calls]
    return {"preset": main["preset"], "model": main["model"], "billing": main["billing"], "calls": len(calls),
            "input_tokens": sum(c["input_tokens"] for c in calls), "output_tokens": sum(c["output_tokens"] for c in calls),
            "cost_usd": None if any(c is None for c in costs) else round(sum(costs), 6),
            "vision": next((c["model"] for c in calls if c["purpose"] == PURPOSE_VISION), None)}


RULES = Choice("", "rules", "", "", "local", 0.0, "rules")
"""With no model in the table at all: the rule compiler files each drop as one page, at no cost."""


def price_of(manager: Any, preset_id: str) -> tuple[str, float | None, str]:
    """``(billing, usd per million tokens, provider kind)`` of a preset as the live endpoint prices it."""
    return helper_models.price_of(manager.config, getattr(manager, "providers", None), preset_id)


def _choice(manager: Any, preset_id: str, chosen_by: str, effort: str) -> Choice:
    return helper_models.choice_of(manager.config, getattr(manager, "providers", None), preset_id, chosen_by, effort)


def compiler_choice(manager: Any) -> Choice | None:
    """The model that compiles drops now, or None when none may be used without the operator's word."""
    config = manager.config
    atlas = config.atlas
    effort = atlas.compile_effort
    if atlas.compile_preset and atlas.compile_preset in config.presets:
        return _choice(manager, atlas.compile_preset, "setting", effort)
    # Steps 2 and 3 are the host's rule for every background role (:mod:`daedalus.host.helper_models`), with
    # the wiki's own bound: compiling reads every message, so it may want a tighter one than the helpers.
    return helper_models.automatic(config, getattr(manager, "providers", None), bound=atlas.auto_usd_per_mtok, effort=effort)


def vision_choice(manager: Any) -> Choice | None:
    """The model that reads a dropped picture: ``[atlas] vision_preset``, else ``[vision]``'s."""
    config = manager.config
    wanted = config.atlas.vision_preset
    if wanted and wanted in config.presets and config.presets[wanted].images:
        return _choice(manager, wanted, "setting", config.atlas.vision_effort or config.vision.effort)
    found = config.vision_preset()
    if found is None:
        return None
    return _choice(manager, found[0], "vision", config.atlas.vision_effort or config.vision.effort)


def midnight_utc() -> str:
    """Where "today" starts for a daily cap: the same UTC midnight every other daily cap of the host sums from."""
    return datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0).isoformat()


__all__ = [
    "CATEGORY",
    "DEFAULT_COST_PER_DROP",
    "METER",
    "PURPOSE",
    "PURPOSE_COMPILE",
    "PURPOSE_ENRICH",
    "PURPOSE_VISION",
    "RULES",
    "Choice",
    "booked_as",
    "compiler_choice",
    "metered",
    "midnight_utc",
    "note_call",
    "price_of",
    "safe",
    "summed",
    "vision_choice",
]
