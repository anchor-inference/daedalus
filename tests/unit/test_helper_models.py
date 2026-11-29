"""Every background role left empty is chosen by price, never silently on an expensive or unpriced model.

An empty helper preset used to mean the table's middle preset by thinking, effort and window. On a table of
the operator's shape that is a metered Claude Opus: the next-message guess, autopilot's judge, the
translator and its second route, the action review, the injection checks, the browser's page reading,
memory's synthesis and the picture reader all ran on whatever that ranking gave, whatever it cost. Atlas
learned to choose by price first; these tests pin the same rule for every other role, and that a role with
nothing safe has no model rather than falling through to the default one."""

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


def table(**sections: Any) -> tuple[RuntimeConfig, Providers]:
    """A table of the operator's shape: two metered Opus-class models (the strongest and the middle by the
    old ranking), a cheap metered flash model, an unpriced metered model and a local one."""
    config = RuntimeConfig.model_validate({
        "providers": {
            "anthropic": {"base_url": "https://api.example.invalid/v1"},
            # Priced in the configuration too, so the roles that read the configuration alone (memory's
            # synthesis, the picture reader) price it as the live registry does.
            "deepseek": {"kind": "deepseek", "base_url": "https://api.example.invalid/ds", "pricing": {"deepseek-flash": {"input": 0.14, "output": 0.28}}},
            "mystery": {"base_url": "https://mystery.example.invalid/v1"},
            "home": {"kind": "vllm", "base_url": "http://127.0.0.1:9000/v1"},
        },
        "presets": {
            "anthropic.opus": {"provider": "anthropic", "model": "claude-opus-5-5", "thinking": True, "reasoning_effort": "high", "context_window": 1_000_000},
            "anthropic.sonnet": {"provider": "anthropic", "model": "claude-sonnet-5-5", "thinking": True, "reasoning_effort": "medium", "context_window": 1_000_000},
            "deepseek.flash": {"provider": "deepseek", "model": "deepseek-flash", "images": True},
            "mystery.model": {"provider": "mystery", "model": "unpriced-model", "thinking": True, "reasoning_effort": "high", "context_window": 500_000},
            "home.qwen": {"provider": "home", "model": "qwen"},
        },
        **sections,
    })
    endpoints = {"anthropic": Endpoint(price=(5.0, 25.0)), "deepseek": Endpoint(price=(0.14, 0.28)), "mystery": Endpoint(), "home": Endpoint()}
    return config, Providers(endpoints)


def test_the_old_ranking_picked_a_metered_opus_class_model_for_every_empty_role() -> None:
    config, _ = table()
    assert config.middle_preset() in ("anthropic.sonnet", "mystery.model"), "the fault this rule replaces: strength, not price"


def test_an_empty_role_takes_the_cheapest_safe_model_and_never_an_expensive_or_unpriced_one() -> None:
    config, providers = table()
    found = helper_models.automatic(config, providers)
    assert found is not None and (found.preset, found.chosen_by, found.billing) == ("deepseek.flash", "cheapest", "metered")
    # The flash model gone, the local one is what is left that is safe; the Opus, the Sonnet and the unpriced model never are.
    del config.presets["deepseek.flash"]
    found = helper_models.automatic(config, providers)
    assert found is not None and (found.preset, found.billing) == ("home.qwen", "local")
    del config.presets["home.qwen"]
    assert helper_models.automatic(config, providers) is None
    assert helper_models.helper_preset(config, providers) == ""


def test_a_neighbour_the_operator_named_comes_first_only_when_safe() -> None:
    config, providers = table(translation={"preset": "home.qwen"})
    found = helper_models.automatic(config, providers)
    assert found is not None and (found.preset, found.chosen_by) == ("home.qwen", "translation")
    config, providers = table(translation={"preset": "anthropic.opus"}, vision={"preset": "deepseek.flash"})
    found = helper_models.automatic(config, providers)
    assert found is not None and (found.preset, found.chosen_by) == ("deepseek.flash", "vision"), "a dear neighbour is passed over"


def test_the_bound_is_the_operators_and_a_plan_is_always_safe() -> None:
    config, providers = table(assist={"auto_usd_per_mtok": 0.2})
    found = helper_models.automatic(config, providers)
    assert found is not None and found.preset == "home.qwen", "$0.28 is over a twenty-cent bound"
    providers.endpoints["anthropic"].plan = True
    found = helper_models.automatic(config, providers)
    # Both Claude models are on a plan now; the weaker of the two goes first, sparing the strong one's allowance.
    assert found is not None and (found.preset, found.billing) == ("anthropic.sonnet", "subscription")


def test_a_role_named_in_settings_is_used_whatever_it_costs() -> None:
    config, providers = table(action_rules={"review_preset": "anthropic.opus"})
    assert helper_models.helper_preset(config, providers, config.action_rules.review_preset) == "anthropic.opus"
    view = {row["id"]: row for row in background_roles.describe(config, providers)}
    assert view["review"]["preset"] == "anthropic.opus" and view["review"]["chosen_by"] == "setting"


def test_every_background_role_says_what_it_resolves_to_and_why() -> None:
    config, providers = table()
    view = {row["id"]: row for row in background_roles.describe(config, providers)}
    for role in ("guess", "autopilot", "translation", "injection", "page_reading", "injection_monitor"):
        assert (view[role]["preset"], view[role]["chosen_by"]) == ("deepseek.flash", "cheapest"), role
    assert view["vision"]["preset"] == "deepseek.flash"
    assert view["memory_classify"]["chosen_by"] == "off" and view["compaction"]["chosen_by"] == "chat" and view["title"]["chosen_by"] == "chat"
    assert view["memory_synthesis"]["preset"] == "deepseek.flash"
    assert all(row["preset"] not in ("anthropic.opus", "anthropic.sonnet", "mystery.model") for row in view.values())
    for pid in ("deepseek.flash", "home.qwen"):
        del config.presets[pid]
    view = {row["id"]: row for row in background_roles.describe(config, providers)}
    assert (view["guess"]["preset"], view["guess"]["chosen_by"]) == ("", "none")
    assert "translation_fallback" not in view, "no translator, no second route to name"


def test_each_role_resolves_through_the_rule() -> None:
    config, providers = table()
    manager = SimpleNamespace(config=config, providers=providers)
    assert predict.helper_preset(manager) == "deepseek.flash"
    assert predict.helper_preset(manager, config.autopilot.preset) == "deepseek.flash"
    assert translation.translator_preset(config, providers) == "deepseek.flash"
    assert config.vision_preset() is not None and config.vision_preset()[0] == "deepseek.flash"  # type: ignore[index]
    assert synthesis.choose_model(config).preset == "deepseek.flash"
    # The translator's second route stays off its provider: with nothing else safe there it asks the same one again.
    assert translation.automatic_fallback(config, "deepseek.flash", providers=providers) == "home.qwen"
    del config.presets["home.qwen"]
    assert translation.automatic_fallback(config, "deepseek.flash", providers=providers) == "deepseek.flash"


async def test_a_role_with_nothing_safe_has_no_model_instead_of_the_default_one() -> None:
    config, providers = table(model={"preset": "anthropic.opus"})
    for pid in ("deepseek.flash", "home.qwen"):
        del config.presets[pid]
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
