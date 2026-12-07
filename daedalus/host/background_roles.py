"""Every background role and the model it runs on now, with why: what Settings → Models for tasks lists.

A role whose own preset is empty is resolved by the price rule (:mod:`daedalus.host.helper_models`), and a
model chosen for the operator must never be silent: this is the one place that says, for each role, which
preset that came to and on whose word. It reads the same functions the roles call, so the list cannot
name a model the role would not use.
"""

from __future__ import annotations

from typing import Any

from daedalus.host import helper_models, translation
from daedalus.host.model_health import same_model
from daedalus.memory.synthesis import choose_model


def _fixed(chosen_by: str, preset: str = "", config: Any = None, providers: Any = None) -> dict[str, Any]:
    """A role whose answer is not the price rule's: the chat's own model, switched off, or a role's own list."""
    if preset and config is not None and preset in config.presets:
        found = helper_models.choice_of(config, providers, preset, chosen_by)
        return {"preset": preset, "label": found.label, "chosen_by": chosen_by, "billing": found.billing, "usd_per_mtok": found.weight}
    return {"preset": "", "label": "", "chosen_by": chosen_by, "billing": "", "usd_per_mtok": None}


def describe(config: Any, providers: Any = None, *, ready: Any = None, health: Any = None) -> list[dict[str, Any]]:
    """``[{"id", "setting", **resolved}]`` in the order Settings lists them; ``setting`` is the configuration
    path of the role's own preset, so the row can link to where it is chosen.

    ``chosen_by`` is ``setting``, ``translation`` / ``vision`` / ``guess`` (a neighbour the operator named),
    ``cheapest``, ``none`` (nothing safe: the role is skipped or degrades), ``same_model`` (the translator's
    model on another route), ``same_route`` (no second route: the translator is asked again), ``recommended`` (memory's own recommended cheap model), ``chat`` (the
    conversation's own model, which the operator chose for it) or ``off``."""
    rows: list[dict[str, Any]] = []
    middle = config.middle_preset() or ""
    guess_or_middle = config.assist.predict_preset if config.assist.predict_preset in config.presets else middle
    first_seeing = next((pid for pid, preset in config.presets.items() if preset.images), "")
    older_memory = next((pid for pid in (config.memory.classify_preset, config.compaction.preset, middle) if pid and pid in config.presets), "")
    # What each empty role took before the cost rule, so the card can say what it would have been.
    before = {"guess": guess_or_middle, "autopilot": guess_or_middle, "translation": guess_or_middle, "review": middle,
              "injection": middle, "page_reading": middle, "injection_monitor": middle, "vision": first_seeing,
              "memory_synthesis": older_memory}

    def add(role: str, setting: str, resolved: dict[str, Any]) -> None:
        rows.append({"id": role, "setting": setting, **resolved, "before": "" if resolved.get("chosen_by") == "setting" else before.get(role, "")})

    add("guess", "assist.predict_preset", helper_models.resolved(config, providers, config.assist.predict_preset))
    judge = config.autopilot.preset if config.autopilot.preset in config.presets else ""
    judged = helper_models.resolved(config, providers, judge or config.assist.predict_preset)
    if not judge and judged["chosen_by"] == "setting":
        judged = {**judged, "chosen_by": "guess"}  # empty: the guess's own model, which the operator named for the guess
    add("autopilot", "autopilot.preset", judged)
    translator = helper_models.resolved(config, providers, config.translation.preset)
    add("translation", "translation.preset", translator)
    if translator["preset"]:
        named = config.translation.fallback_preset
        if named and named in config.presets:
            second = _fixed("setting", named, config, providers)
        else:
            chosen = translation.automatic_fallback(config, translator["preset"], ready=ready, health=health, providers=providers)
            first, other = config.presets[translator["preset"]], config.presets[chosen]
            if chosen == translator["preset"]:
                how = "same_route"  # nothing else may be asked: the translator is asked again
            elif same_model(other.model, first.model):
                how = "same_model"
            else:
                found = helper_models.automatic(config, providers, avoid_provider=first.provider)
                how = found.chosen_by if found is not None and found.preset == chosen else "cheapest"
            second = _fixed(how, chosen, config, providers)
        add("translation_fallback", "translation.fallback_preset", second)
    add("review", "action_rules.review_preset", helper_models.resolved(config, providers, config.action_rules.review_preset))
    add("injection", "action_rules.injection_preset", helper_models.resolved(config, providers, config.action_rules.injection_preset))
    add("page_reading", "browser.extract_preset", helper_models.resolved(config, providers, config.browser.extract_preset))
    add("injection_monitor", "browser.injection_monitor_preset", helper_models.resolved(config, providers, config.browser.injection_monitor_preset))
    add("vision", "vision.preset", helper_models.resolved(config, providers, config.vision.preset if config.vision.preset in config.presets and config.presets[config.vision.preset].images else "", images=True))
    classifier = config.memory.classify_preset
    add("memory_classify", "memory.classify_preset", _fixed("setting", classifier, config, providers) if classifier in config.presets else _fixed("off"))
    memory = choose_model(config)
    how = "setting" if config.memory.synthesis_preset == memory.preset and memory.preset else "recommended" if not memory.reason or memory.reason == "fallback" else "cheapest" if memory.preset else "none"
    add("memory_synthesis", "memory.synthesis_preset", _fixed(how, memory.preset, config, providers) if memory.preset else _fixed("none"))
    # Tidying a transcript is listed only while it is on: off, it reaches no model at all.
    if config.asr.cleanup:
        add("voice_cleanup", "asr.cleanup_preset", helper_models.resolved(config, providers, config.asr.cleanup_preset))
    meeting = config.assist.meeting_preset
    add("meeting_notes", "assist.meeting_preset", _fixed("setting", meeting, config, providers) if meeting in config.presets else _fixed("chat"))
    compaction = config.compaction.preset
    add("compaction", "compaction.preset", _fixed("setting", compaction, config, providers) if compaction in config.presets else _fixed("chat"))
    add("title", "", _fixed("chat"))
    # The helpers' models are the operator's own lists, not chosen here: shown so the card names every model
    # a background call can reach. A quick agent runs on the first of its list; a subagent on its leader's model.
    quick = [pid for pid in config.subagents.quick_models if pid in config.presets]
    add("quick", "subagents.quick_models", _fixed("setting", quick[0], config, providers) if quick else _fixed("unlisted"))
    named = [pid for pid in config.subagents.models.presets if pid in config.presets]
    add("subagents", "subagents.models", _fixed("setting", named[0], config, providers) if named and config.subagents.models.mode == "chosen" else _fixed("chat"))
    return rows


__all__ = ["describe"]
