"""Which model compiles the wiki's drops, what each call costs, and when compiling has to wait.

The compiling model used to be whatever ``helper_preset`` gave an empty ``[atlas] compile_preset``: a
middle preset of the table by thinking, effort and context, which knows nothing of price. On the first
real import that was a metered Claude Opus, at about two cents a message and some eighty-five dollars for
the whole of Saved Messages, with nothing on the page saying so. Here the choice is made by price and
said out loud:

1. ``[atlas] compile_preset`` when the operator named one, whatever it costs (the caps still apply);
2. else the preset ``[translation]`` names, else the one ``[vision]`` names: background helpers the
   operator already chose for being cheap;
3. else the cheapest preset of the table.

A preset reached by 2 or 3 must be safe to spend on without being asked: a prepaid plan, a model on the
operator's own hardware, or a metered model whose dearer price (input or output) is at most
``[atlas] auto_usd_per_mtok`` per million tokens. A metered model with no known price is not safe, since
nothing bounds it. With no safe preset the drops wait in the queue under "no compiling model chosen".

Every model call Atlas makes is booked in Usage under its own purpose (``atlas.compile``, ``atlas.vision``)
and also added to the :data:`METER` of the drop being compiled, so the drop's trace says which model
read it and what that cost.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any

PURPOSE_COMPILE = "atlas.compile"
PURPOSE_VISION = "atlas.vision"
PURPOSE_ENRICH = "atlas.enrich"
"""A page filed before the lookups existed, looked up and patched again: compiling, under the same caps, booked apart."""
CATEGORY = "atlas"

LOCAL_KINDS = ("llamacpp", "vllm")
"""Endpoints on the operator's own machines: a call costs electricity, not money."""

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


@dataclass(frozen=True, slots=True)
class Choice:
    """A model Atlas calls, as the page names it."""

    preset: str
    label: str
    model: str
    provider: str
    billing: str
    """``subscription`` (a prepaid plan or a CLI login), ``local`` (the operator's hardware) or ``metered``."""
    usd_per_mtok: float | None
    """The dearer of the input and output price per million tokens; None when unknown, 0 when free."""
    chosen_by: str
    """``setting`` (named in ``[atlas]``), ``translation``, ``vision``, ``cheapest``, or ``session`` for vision's fallback."""
    effort: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


RULES = Choice("", "rules", "", "", "local", 0.0, "rules")
"""With no model in the table at all: the rule compiler files each drop as one page, at no cost."""


def price_of(manager: Any, preset_id: str) -> tuple[str, float | None, str]:
    """``(billing, usd per million tokens, provider kind)`` of a preset as the live endpoint prices it."""
    config = manager.config
    preset = config.presets.get(preset_id)
    if preset is None:
        return "metered", None, ""
    provider_config = config.providers.get(preset.provider)
    kind = provider_config.kind if provider_config is not None else ""
    if kind in LOCAL_KINDS:
        return "local", 0.0, kind
    endpoint = None
    providers = getattr(manager, "providers", None)
    if providers is not None:
        try:
            endpoint = providers.get(preset.provider).endpoint
        except Exception:  # noqa: BLE001 — a provider with no live adapter is priced from the config alone
            endpoint = None
    if endpoint is not None:
        if endpoint.plan_for(preset.model):
            return "subscription", 0.0, kind
        price = endpoint.pricing_for(preset.model)
    else:
        if provider_config is not None and provider_config.billing == "subscription":
            return "subscription", 0.0, kind
        price = None
    if price is None or price.input is None or price.output is None:
        return "metered", None, kind
    return "metered", max(price.input, price.output), kind


def _choice(manager: Any, preset_id: str, chosen_by: str, effort: str) -> Choice:
    preset = manager.config.presets[preset_id]
    billing, usd, _kind = price_of(manager, preset_id)
    return Choice(preset_id, preset.display(preset_id), preset.model, preset.provider, billing, usd, chosen_by, effort)


def safe(choice: Choice, bound: float) -> bool:
    """Whether a model may be spent on without the operator having named it."""
    if choice.billing in ("subscription", "local"):
        return True
    return choice.usd_per_mtok is not None and choice.usd_per_mtok <= bound


def compiler_choice(manager: Any) -> Choice | None:
    """The model that compiles drops now, or None when none may be used without the operator's word."""
    config = manager.config
    atlas = config.atlas
    effort = atlas.compile_effort
    if atlas.compile_preset and atlas.compile_preset in config.presets:
        return _choice(manager, atlas.compile_preset, "setting", effort)
    bound = atlas.auto_usd_per_mtok
    for source, wanted in (("translation", config.translation.preset), ("vision", config.vision.preset)):
        if wanted and wanted in config.presets:
            found = _choice(manager, wanted, source, effort)
            if safe(found, bound):
                return found
    ranked: list[tuple[float, int, Choice]] = []
    for index, preset_id in enumerate(config.presets):
        if not config.presets[preset_id].model:
            continue
        found = _choice(manager, preset_id, "cheapest", effort)
        if safe(found, bound):
            # A local model is free but often slow or switched off; a plan or a cheap metered model is
            # preferred over it, and among those the cheaper first, the table's order breaking ties.
            ranked.append(((found.usd_per_mtok or 0.0) + (0.5 if found.billing == "local" else 0.0), index, found))
    return min(ranked, key=lambda r: (r[0], r[1]))[2] if ranked else None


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
