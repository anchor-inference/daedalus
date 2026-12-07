"""Every background role left empty is chosen by what it costs, plan models included, never above the bound.

An empty helper preset used to mean the table's middle preset by thinking, effort and window. On one table
that was a metered Claude Opus, which cost money; on the operator's it was Fable on a plan, which costs no
money per call but spends the weekly quota that is the scarcest thing he has. These tests pin one rule for
every role: a plan model is weighed by the API price published for it, a local one at nothing; a neighbour
named for a cheap helper first when it is under the bound, else the cheapest capable model under it; never
an unpriced one; and a role with nothing under the bound has no model rather than the default one."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from daedalus.config import RuntimeConfig
from daedalus.host import background_roles, helper_models, predict, translation
from daedalus.host.rules_gate import RulesGate
from daedalus.memory import synthesis
from daedalus.providers.pricing import ModelPricing


class Endpoint:
    def __init__(self, *, plan: bool = False, price: tuple[float, float] | None = None) -> None:
        self.plan = plan
        self.price = price

    def plan_for(self, model: str) -> bool:
        return self.plan

    def pricing_for(self, model: str) -> ModelPricing | None:
        return ModelPricing(input=self.price[0], output=self.price[1]) if self.price else None


class Providers:
    def __init__(self, endpoints: dict[str, Endpoint]) -> None:
        self.endpoints = endpoints

    def get(self, provider_id: str) -> Any:
        return SimpleNamespace(endpoint=self.endpoints[provider_id])

    def available(self) -> list[str]:
        return list(self.endpoints)


def table(*, local: bool = False, **sections: Any) -> tuple[RuntimeConfig, Providers]:
    """A table of the operator's shape: Fable and Opus on a plan (Opus priced by its API list price, Fable
    priced nowhere), a metered Opus, a cheap metered flash model, a cheap plan model, an unpriced metered model,
    and with ``local`` a model on the operator's own machine."""
    presets: dict[str, Any] = {
        "claude.fable": {"provider": "claude", "model": "claude-fable-5-2", "thinking": True, "reasoning_effort": "high", "context_window": 1_000_000, "images": True},
        "claude.opus": {"provider": "claude", "model": "claude-opus-5-5", "thinking": True, "reasoning_effort": "high", "context_window": 1_000_000, "images": True},
        "anthropic.opus": {"provider": "anthropic", "model": "claude-opus-5-5", "thinking": True, "reasoning_effort": "high", "context_window": 1_000_000},
        "deepseek.flash": {"provider": "deepseek", "model": "deepseek-flash", "images": True},
        "mystery.model": {"provider": "mystery", "model": "unpriced-model", "thinking": True, "reasoning_effort": "high", "context_window": 500_000},
    }
    if local:
        presets["home.qwen"] = {"provider": "home", "model": "qwen"}
    config = RuntimeConfig.model_validate({
        "providers": {
            "claude": {"base_url": "https://plan.example.invalid/v1", "billing": "subscription"},
            # The API price of Opus, written on the metered endpoint: what the plan's Opus is weighed by.
            "anthropic": {"base_url": "https://api.example.invalid/v1", "pricing": {"claude-opus-5-5": {"input": 5.0, "output": 25.0}}},
            # Priced in the configuration too, so the roles that read the configuration alone (memory's
            # synthesis, the picture reader) price it as the live registry does.
            "deepseek": {"kind": "deepseek", "base_url": "https://api.example.invalid/ds", "pricing": {"deepseek-flash": {"input": 0.14, "output": 0.28}}},
            "mystery": {"base_url": "https://mystery.example.invalid/v1"},
            "home": {"kind": "vllm", "base_url": "http://127.0.0.1:9000/v1"},
        },
        "presets": presets,
        **sections,
    })
    endpoints = {"claude": Endpoint(plan=True), "anthropic": Endpoint(price=(5.0, 25.0)), "deepseek": Endpoint(price=(0.14, 0.28)), "mystery": Endpoint(), "home": Endpoint()}
    return config, Providers(endpoints)


EXPENSIVE = ("claude.fable", "claude.opus", "anthropic.opus", "mystery.model")


def test_the_old_ranking_picked_a_top_tier_model_for_every_empty_role() -> None:
    config, _ = table()
    assert config.middle_preset() in EXPENSIVE, "the fault this rule replaces: strength, not cost"


def test_a_fable_tier_plan_model_is_never_picked_while_anything_cheaper_and_capable_exists() -> None:
    config, providers = table()
    found = helper_models.automatic(config, providers)
    assert found is not None and (found.preset, found.chosen_by) == ("deepseek.flash", "cheapest")
    opus = helper_models.choice_of(config, providers, "claude.opus", "x")
    fable = helper_models.choice_of(config, providers, "claude.fable", "x")
    assert (opus.billing, opus.usd_per_mtok, opus.weight) == ("subscription", 0.0, 25.0), "a plan bills no money but burns quota at the API price"
    assert fable.weight is None, "priced nowhere: never chosen for the operator"
    # A picture role takes the cheapest model that takes images: still the flash model, not the plan's.
    assert helper_models.automatic(config, providers, images=True).preset == "deepseek.flash"  # type: ignore[union-attr]
    # A local model costs nothing and comes first.
    config, providers = table(local=True)
    assert helper_models.automatic(config, providers).preset == "home.qwen"  # type: ignore[union-attr]


def test_with_only_expensive_models_the_role_is_skipped_with_the_reason() -> None:
    config, providers = table()
    del config.presets["deepseek.flash"]
    assert helper_models.automatic(config, providers) is None
    assert helper_models.helper_preset(config, providers) == ""
    view = {row["id"]: row for row in background_roles.describe(config, providers)}
    for role in ("guess", "autopilot", "translation", "review", "injection", "page_reading", "injection_monitor", "vision"):
        assert (view[role]["preset"], view[role]["chosen_by"]) == ("", "none"), role
    assert view["guess"]["before"] in EXPENSIVE, "the card says what it would have been"


def test_a_neighbour_the_operator_named_comes_first_only_under_the_bound() -> None:
    config, providers = table(local=True, translation={"preset": "deepseek.flash"})
    found = helper_models.automatic(config, providers)
    assert found is not None and (found.preset, found.chosen_by) == ("deepseek.flash", "translation"), "named and under the bound: before a cheaper local one"
    config, providers = table(translation={"preset": "claude.opus"}, vision={"preset": "deepseek.flash"})
    found = helper_models.automatic(config, providers)
    assert found is not None and (found.preset, found.chosen_by) == ("deepseek.flash", "vision"), "a plan Opus named for translation is over the bound"


def test_the_bound_is_the_operators() -> None:
    config, providers = table(assist={"auto_usd_per_mtok": 0.2})
    assert helper_models.automatic(config, providers) is None, "$0.28 is over a twenty-cent bound"
    config, providers = table(assist={"auto_usd_per_mtok": 30})
    assert helper_models.automatic(config, providers).preset == "deepseek.flash"  # type: ignore[union-attr]  # still the cheapest


def test_a_role_named_in_settings_is_used_whatever_it_costs() -> None:
    config, providers = table(action_rules={"review_preset": "claude.fable"})
    assert helper_models.helper_preset(config, providers, config.action_rules.review_preset) == "claude.fable"
    view = {row["id"]: row for row in background_roles.describe(config, providers)}
    assert (view["review"]["preset"], view["review"]["chosen_by"], view["review"]["before"]) == ("claude.fable", "setting", "")


def test_every_background_role_says_what_it_resolves_to_what_it_was_and_why() -> None:
    config, providers = table()
    view = {row["id"]: row for row in background_roles.describe(config, providers)}
    for role in ("guess", "autopilot", "translation", "review", "injection", "page_reading", "injection_monitor", "vision"):
        assert (view[role]["preset"], view[role]["chosen_by"]) == ("deepseek.flash", "cheapest"), role
        assert view[role]["before"] in EXPENSIVE, role
    assert view["memory_classify"]["chosen_by"] == "off" and view["compaction"]["chosen_by"] == "chat" and view["title"]["chosen_by"] == "chat"
    assert view["memory_synthesis"]["preset"] == "deepseek.flash"
    assert view["quick"]["chosen_by"] == "unlisted" and view["subagents"]["chosen_by"] == "chat"
    assert view["meeting_notes"]["chosen_by"] == "chat" and "voice_cleanup" not in view, "tidying is listed only while it is on"
    config.asr.cleanup = True
    view = {row["id"]: row for row in background_roles.describe(config, providers)}
    assert (view["voice_cleanup"]["preset"], view["voice_cleanup"]["chosen_by"]) == ("deepseek.flash", "cheapest")
    assert not any(row["preset"] in EXPENSIVE for row in view.values()), "no top-tier model reached unnamed"


def test_each_role_resolves_through_the_rule() -> None:
    config, providers = table(local=True)
    del config.presets["home.qwen"]
    manager = SimpleNamespace(config=config, providers=providers)
    assert predict.helper_preset(manager) == "deepseek.flash"
    assert predict.helper_preset(manager, config.autopilot.preset) == "deepseek.flash"
    assert translation.translator_preset(config, providers) == "deepseek.flash"
    assert config.vision_preset() is not None and config.vision_preset()[0] == "deepseek.flash"  # type: ignore[index]
    assert synthesis.choose_model(config).preset == "deepseek.flash"
    # The translator's second route stays off its provider: with nothing else under the bound it asks the same one again.
    assert translation.automatic_fallback(config, "deepseek.flash", providers=providers) == "deepseek.flash"
    config, providers = table(local=True)
    assert translation.automatic_fallback(config, "deepseek.flash", providers=providers) == "home.qwen"


async def test_a_role_with_nothing_safe_has_no_model_instead_of_the_default_one() -> None:
    config, providers = table(model={"preset": "claude.fable"})
    del config.presets["deepseek.flash"]
    asked: list[Any] = []
    manager = SimpleNamespace(config=config, providers=SimpleNamespace(get=providers.get, rungs_for=lambda *a: asked.append(a) or [(None, "")]),
                              link_service=None)
    gate = RulesGate.__new__(RulesGate)
    gate.manager = manager  # type: ignore[attr-defined]
    with pytest.raises(RuntimeError, match="safe"):
        await gate._ask_model("prompt", "", 5.0)
    assert asked == [], "an empty preset reached rungs_for as the default model, the operator's Opus"
    assert translation.translator_preset(config, providers) == ""
    assert synthesis.choose_model(config).preset == ""
