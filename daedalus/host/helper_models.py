"""Which model a background call goes to when its own setting is left empty, chosen by what it costs.

The background roles (the next-message guess, the goal's judge, translation and its second route, the
action review, the prompt-injection checks, the browser's page reading, memory's synthesis, the picture
reader, the wiki's compiler) each have a preset setting, and most installations leave most of them empty.
An empty one used to mean "a middle preset of the table" by thinking, effort and context window, which
knows nothing of cost: on one table that was a metered Claude Opus, and Atlas spent real money on it; on
the operator's it was Fable on a plan, which costs no money per call but spends a weekly quota that is the
scarcest thing he has, on throwaway calls. This module is one rule for every role:

1. the role's own setting, when the operator named a preset, whatever it costs;
2. else a neighbour the operator named for a cheap helper — ``[translation]``'s model, then ``[vision]``'s,
   then the next-message guess's — when its cost is under the bound;
3. else the cheapest capable preset under the bound.

Cost is a weight in dollars per million tokens (the dearer of input and output) for every kind of model:
a metered model by its price; a plan model by the API price published for the same model, as the measure
of the quota it burns (a plan is not free, and a Fable- or Opus-tier call is the dearest thing on it); a
model on the operator's own hardware at zero. A model whose cost is not known, plan or metered, is never
chosen, and neither is one over ``[assist] auto_usd_per_mtok``. With nothing under the bound a role has no
model, and it does what it already did with none configured: it is skipped, or it degrades, and Settings
says why.
"""


from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from daedalus.config import REASONING_EFFORTS, login_route, native_vendor
from daedalus.providers.pricing import BUILTIN, ModelPricing, matching_key, pricing_table

LOCAL_KINDS = ("llamacpp", "vllm")
"""Endpoints on the operator's own machines: a call costs electricity, not money."""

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
    """Money per million tokens, the dearer of input and output: None when unknown, 0 for a plan or local
    model, whose calls are not billed per token (what Atlas's dollar caps count)."""
    chosen_by: str
    """``setting`` (the role's own), ``translation``, ``vision``, ``guess`` (a named neighbour), ``cheapest``,
    or a role's own word for a source outside this rule (``session`` for vision's fallback, ``recommended``)."""
    effort: str = ""
    weight: float | None = None
    """What a call costs for choosing between models, per million tokens: the price for a metered model, the
    published API price of the same model for a plan one (the quota it burns), 0 for local; None unknown."""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def price_of(config: Any, providers: Any, preset_id: str) -> tuple[str, float | None, str]:
    """``(billing, usd per million tokens, provider kind)`` of a preset: what a call is billed in money.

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


def published_price(config: Any, providers: Any, model: str) -> float | None:
    """The API price anyone publishes for ``model``, the dearer of input and output per million tokens: the
    operator's own price entries on any endpoint first, then the catalogue the registry fetched, then the
    built-in table. A plan model is weighed by it; a vendor prefix (``anthropic/…``) is not part of the name."""
    name = model.rsplit("/", 1)[-1]
    tables: list[dict[str, ModelPricing]] = []
    for provider_config in config.providers.values():
        if provider_config.billing == "subscription" or login_route(provider_config.base_url) or provider_config.kind in LOCAL_KINDS:
            # A plan's own entries say what it bills, which is nothing; the list price is on a metered endpoint.
            continue
        entries = {key: entry for key, entry in provider_config.pricing.items() if isinstance(entry, dict)}
        if entries:
            tables.append({key.rsplit("/", 1)[-1]: price for key, price in pricing_table("", entries).items()})
    fetched = getattr(providers, "_fetched", None) if providers is not None else None
    if isinstance(fetched, dict):
        tables.extend({key.rsplit("/", 1)[-1]: price for key, price in table.items()} for table in fetched.values())
    tables.extend(BUILTIN.values())
    for table in tables:
        key = matching_key(table, name)
        price = table[key] if key is not None else None
        # Zero is a plan's or a free tier's entry, not a list price: the next table is asked.
        if price is not None and price.input is not None and price.output is not None and not price.plan and max(price.input, price.output) > 0:
            return max(price.input, price.output)
    return None


def choice_of(config: Any, providers: Any, preset_id: str, chosen_by: str, effort: str = "") -> Choice:
    preset = config.presets[preset_id]
    billing, usd, _kind = price_of(config, providers, preset_id)
    weight = published_price(config, providers, preset.model) if billing == "subscription" else usd
    return Choice(preset_id, preset.display(preset_id), preset.model, preset.provider, billing, usd, chosen_by, effort, weight)


def safe(choice: Choice, bound: float) -> bool:
    """Whether a model may be spent on without the operator having named it for this role: its cost weight
    is known and at most ``bound``. A plan model is weighed like any other; it spends a quota."""
    return choice.weight is not None and choice.weight <= bound


def neighbours(config: Any) -> tuple[tuple[str, str], ...]:
    """The presets the operator named for other cheap helpers, in the order an empty role tries them."""
    return (("translation", config.translation.preset), ("vision", config.vision.preset), ("guess", config.assist.predict_preset))


def automatic(config: Any, providers: Any = None, *, bound: float | None = None, images: bool = False, effort: str = "",
              avoid_provider: str = "") -> Choice | None:
    """What an empty role resolves to: a named neighbour under the bound, else the cheapest capable preset
    under it; None when nothing in the table is.

    ``images`` keeps to presets that take pictures. ``avoid_provider`` keeps off one route, for a second
    attempt that is useless on the route that has just failed to answer. Among equally cheap presets the
    weaker one by thinking, effort and window goes first — a background call is routing and short text — then
    the table's order."""
    limit = config.assist.auto_usd_per_mtok if bound is None else bound
    presets = config.presets

    def fits(pid: str) -> bool:
        preset = presets.get(pid)
        # Never a native model: its client takes whole turns, so a background call sent there only fails.
        return preset is not None and bool(preset.model) and (preset.images or not images) and preset.provider != avoid_provider and not native_vendor(preset.provider)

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
            ranked.append((found.weight or 0.0, strength, index, found))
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
    return {"preset": choice.preset, "label": choice.label, "chosen_by": choice.chosen_by, "billing": choice.billing, "usd_per_mtok": choice.weight}


__all__ = ["LOCAL_KINDS", "Choice", "automatic", "choice_of", "helper_preset", "neighbours", "price_of", "published_price", "resolved", "safe"]
