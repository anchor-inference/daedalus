"""Which model a background call goes to when its own setting is left empty, chosen by price.

The background roles (the next-message guess, autopilot's judge, translation and its second route, the
action review, the prompt-injection checks, the browser's page reading, memory's synthesis, the picture
reader, the wiki's compiler) each have a preset setting, and most installations leave most of them empty.
An empty one used to mean "a middle preset of the table" by thinking, effort and context window, which
knows nothing of price: on a real table that was a metered Claude Opus, and Atlas spent real money on it
before its compiler learned to choose by price. This module is that rule, for every role:

1. the role's own setting, when the operator named a preset, whatever it costs;
2. else a neighbour the operator named for being a cheap helper — ``[translation]``'s model, then
   ``[vision]``'s, then the next-message guess's — when it is safe;
3. else the cheapest safe preset of the table.

Safe means it may be spent on without asking: a prepaid plan or a CLI login, a model on the operator's
own hardware, or a metered model whose dearer price (input or output) per million tokens is known and at
most ``[assist] auto_usd_per_mtok``. A metered model with no known price is never safe, since nothing
bounds it. With nothing safe a role has no model, and each role then does what it already did with no
model configured: it is skipped, or it degrades, and Settings says why.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from daedalus.config import REASONING_EFFORTS, login_route
from daedalus.providers.pricing import matching_key, pricing_table

LOCAL_KINDS = ("llamacpp", "vllm")
"""Endpoints on the operator's own machines: a call costs electricity, not money."""

LOCAL_PENALTY = 0.5
"""What a local model counts as costing when ranked: free, but often slow or switched off, so a plan or a
cheap metered model is preferred over it."""


@dataclass(frozen=True, slots=True)
class Choice:
    """A model a background role calls, as Settings names it."""

    preset: str
    label: str
    model: str
    provider: str
    billing: str
    """``subscription`` (a prepaid plan or a CLI login), ``local`` (the operator's hardware) or ``metered``."""
    usd_per_mtok: float | None
    """The dearer of the input and output price per million tokens; None when unknown, 0 when free."""
    chosen_by: str
    """``setting`` (the role's own), ``translation``, ``vision``, ``guess`` (a named neighbour), ``cheapest``,
    or a role's own word for a source outside this rule (``session`` for vision's fallback, ``recommended``)."""
    effort: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def price_of(config: Any, providers: Any, preset_id: str) -> tuple[str, float | None, str]:
    """``(billing, usd per million tokens, provider kind)`` of a preset.

    With ``providers`` (the live registry) the endpoint prices it, the catalogue it fetched included; without
    one the configuration alone does, which knows the built-in table and the operator's own prices but not a
    fetched catalogue, so it can only call a model unpriced that the registry would price, never the reverse."""
    preset = config.presets.get(preset_id)
    if preset is None:
        return "metered", None, ""
    provider_config = config.providers.get(preset.provider)
    kind = provider_config.kind if provider_config is not None else ""
    if kind in LOCAL_KINDS:
        return "local", 0.0, kind
    endpoint = None
    if providers is not None:
        try:
            endpoint = providers.get(preset.provider).endpoint
        except Exception:  # noqa: BLE001 — a provider with no live adapter is priced from the config alone
            endpoint = None
    if endpoint is not None:
        if endpoint.plan_for(preset.model):
            return "subscription", 0.0, kind
        price = endpoint.pricing_for(preset.model)
    elif provider_config is None:
        return "metered", None, kind
    else:
        if provider_config.billing == "subscription" or login_route(provider_config.base_url):
            return "subscription", 0.0, kind
        table = pricing_table(kind, {key: entry for key, entry in provider_config.pricing.items() if isinstance(entry, dict)})
        key = matching_key(table, preset.model)
        price = table[key] if key is not None else None
        if price is not None and price.plan:
            return "subscription", 0.0, kind
    if price is None or price.input is None or price.output is None:
        return "metered", None, kind
    return "metered", max(price.input, price.output), kind


def choice_of(config: Any, providers: Any, preset_id: str, chosen_by: str, effort: str = "") -> Choice:
    preset = config.presets[preset_id]
    billing, usd, _kind = price_of(config, providers, preset_id)
    return Choice(preset_id, preset.display(preset_id), preset.model, preset.provider, billing, usd, chosen_by, effort)


def safe(choice: Choice, bound: float) -> bool:
    """Whether a model may be spent on without the operator having named it for this role."""
    if choice.billing in ("subscription", "local"):
        return True
    return choice.usd_per_mtok is not None and choice.usd_per_mtok <= bound


def neighbours(config: Any) -> tuple[tuple[str, str], ...]:
    """The presets the operator named for other cheap helpers, in the order an empty role tries them."""
    return (("translation", config.translation.preset), ("vision", config.vision.preset), ("guess", config.assist.predict_preset))


def automatic(config: Any, providers: Any = None, *, bound: float | None = None, images: bool = False, effort: str = "",
              avoid_provider: str = "") -> Choice | None:
    """What an empty role resolves to: a safe named neighbour, else the cheapest safe preset; None when
    nothing in the table is safe.

    ``images`` keeps to presets that take pictures. ``avoid_provider`` keeps off one route, for a second
    attempt that is useless on the route that has just failed to answer. Among equally cheap presets the
    weaker one by thinking, effort and window goes first — a background call is routing and short text, and a
    plan's strongest model spends the allowance the operator's own work needs — then the table's order."""
    limit = config.assist.auto_usd_per_mtok if bound is None else bound
    presets = config.presets

    def fits(pid: str) -> bool:
        preset = presets.get(pid)
        return preset is not None and bool(preset.model) and (preset.images or not images) and preset.provider != avoid_provider

    for source, wanted in neighbours(config):
        if wanted and fits(wanted):
            found = choice_of(config, providers, wanted, source, effort)
            if safe(found, limit):
                return found
    rank = {name: index for index, name in enumerate(REASONING_EFFORTS)}
    ranked: list[tuple[float, tuple[int, int, int, int], int, Choice]] = []
    for index, pid in enumerate(presets):
        if not fits(pid):
            continue
        found = choice_of(config, providers, pid, "cheapest", effort)
        if safe(found, limit):
            preset = presets[pid]
            strength = (int(preset.thinking), rank.get(preset.reasoning_effort, 0), preset.context_window, preset.max_output_tokens)
            ranked.append(((found.usd_per_mtok or 0.0) + (LOCAL_PENALTY if found.billing == "local" else 0.0), strength, index, found))
    return min(ranked, key=lambda r: r[:3])[3] if ranked else None


def helper_preset(config: Any, providers: Any = None, wanted: str = "", *, images: bool = False) -> str:
    """The preset a background call goes to: ``wanted`` when it names one, else :func:`automatic`'s; ""
    when nothing safe is configured, which the caller treats as having no model."""
    if wanted and wanted in config.presets:
        return wanted
    found = automatic(config, providers, images=images)
    return found.preset if found is not None else ""


def resolved(config: Any, providers: Any, wanted: str, *, images: bool = False) -> dict[str, Any]:
    """One background role as Settings shows it: ``{"preset", "label", "chosen_by", "billing", "usd_per_mtok"}``,
    ``chosen_by`` being ``setting`` for the role's own choice and ``none`` when nothing safe exists."""
    if wanted and wanted in config.presets:
        return _view(choice_of(config, providers, wanted, "setting"))
    found = automatic(config, providers, images=images)
    return _view(found) if found is not None else {"preset": "", "label": "", "chosen_by": "none", "billing": "", "usd_per_mtok": None}


def _view(choice: Choice) -> dict[str, Any]:
    return {"preset": choice.preset, "label": choice.label, "chosen_by": choice.chosen_by, "billing": choice.billing, "usd_per_mtok": choice.usd_per_mtok}


__all__ = ["LOCAL_KINDS", "Choice", "automatic", "choice_of", "helper_preset", "neighbours", "price_of", "resolved", "safe"]
