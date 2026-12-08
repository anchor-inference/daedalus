"""Six levels are offered everywhere, and every route is sent its model's real equivalent of each.

The app's top level used to be labelled "Max" and sent as ``xhigh``, and ``max`` was never offered: the
host's list of efforts stopped at xhigh. Now off, low, medium, high, xhigh and max are each a level, and
a model that lacks one is sent the nearest it has, the higher of two equally near, with off never
reached from a level (:mod:`daedalus.providers.effort`). These tests read the request body each route
puts on the wire for each level, against fakes: the host's adapter, and the key proxy's Claude and Codex
translations behind it.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
from protocore.contracts.types import Message, MessageRole, TextBlock
from protocore.runtime.query import build_llm_request

from daedalus.config import RuntimeConfig, keyproxy_base
from daedalus.providers import effort
from daedalus.providers.openai_compat import OpenAICompatibleProvider, ProviderEndpoint
from daedalus.stores import database as database_module
from daedalus.stores.database import Database

KEYPROXY = Path(__file__).resolve().parents[2] / "deploy" / "keyproxy"
if str(KEYPROXY) not in sys.path:
    sys.path.insert(0, str(KEYPROXY))


def _load(name: str, alias: str) -> Any:
    spec = importlib.util.spec_from_file_location(alias, KEYPROXY / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # A dataclass in the loaded module looks itself up in sys.modules while the decorator runs; a
    # module that is executed but not registered makes that lookup fail before a single test runs.
    sys.modules[alias] = module
    spec.loader.exec_module(module)
    return module


claude_mod = _load("claude", "keyproxy_claude_effort")
subs_mod = _load("subscriptions", "keyproxy_subscriptions_effort")

LEVELS = ("off", "low", "medium", "high", "xhigh", "max")


async def _body(kind: str, base_url: str, model: str, level: str) -> dict[str, Any]:
    """The body the adapter writes for one run at ``level``, its request built by the core as a run's is."""
    provider = OpenAICompatibleProvider(
        ProviderEndpoint(id="p", kind=kind, base_url=base_url),
        client=httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(500))),
    )
    thinking = level != "off"
    request = build_llm_request(model=model, messages=[Message(role=MessageRole.user, content_blocks=[TextBlock(text="hi")])],
                                max_tokens=4000, thinking_enabled=thinking, reasoning_effort=level if thinking else "medium")
    return await provider._build_body(request, stream=False)


async def _sent(kind: str, base_url: str, model: str, field: str = "reasoning_effort") -> dict[str, Any]:
    out = {}
    for level in LEVELS:
        body = await _body(kind, base_url, model, level)
        out[level] = body.get(field)
    return out


def test_the_nearest_level_is_the_higher_of_two_equally_near_and_never_off() -> None:
    assert effort.nearest("medium", ("off", "low", "high", "max")) == "high"
    assert effort.nearest("xhigh", ("off", "low", "medium", "high", "max")) == "max"
    assert effort.nearest("max", ("low", "medium", "high", "xhigh")) == "xhigh"
    assert effort.nearest("off", ("low", "medium", "high", "xhigh", "max")) == "low"
    # Low on a model whose next level up is far is still sent thinking, never as off.
    assert effort.nearest("low", ("off", "high", "max")) == "high"
    assert effort.nearest("high", ("off", effort.ON)) == effort.ON


async def test_the_claude_route_sends_every_level_and_the_proxy_writes_it_in_each_models_words() -> None:
    claude = keyproxy_base() + "/claude/v1"
    # Opus 5.5 cannot stop thinking: off is its lowest effort, said as low.
    assert await _sent("openai_compat", claude, "claude-opus-5-5") == {"off": "low", "low": "low", "medium": "medium", "high": "high", "xhigh": "xhigh", "max": "max"}
    assert await _sent("openai_compat", claude, "claude-sonnet-5-5") == {"off": "none", "low": "low", "medium": "medium", "high": "high", "xhigh": "xhigh", "max": "max"}
    # Opus 4.6 has no xhigh; the nearer-higher of high and max is max.
    assert await _sent("openai_compat", claude, "claude-opus-4-6") == {"off": "none", "low": "low", "medium": "medium", "high": "high", "xhigh": "max", "max": "max"}
    for model, expected in (
        ("claude-opus-5-5", {"low": "low", "medium": "medium", "high": "high", "xhigh": "xhigh", "max": "max"}),
        ("claude-haiku-5-5", {"low": "low", "medium": "medium", "high": "high", "xhigh": "xhigh", "max": "max"}),
        ("claude-opus-4-7", {"low": "low", "medium": "medium", "high": "high", "xhigh": "xhigh", "max": "max"}),
        ("claude-sonnet-4-6", {"low": "low", "medium": "medium", "high": "high", "xhigh": "max", "max": "max"}),
        ("claude-opus-4-5", {"low": "low", "medium": "medium", "high": "high", "xhigh": "high", "max": "high"}),
    ):
        written = {}
        for level in expected:
            out, _ = claude_mod.chat_to_messages({"model": model, "reasoning_effort": level, "max_tokens": 64000, "messages": [{"role": "user", "content": "hi"}]})
            written[level] = out["output_config"]["effort"]
        assert written == expected, model
    # Haiku 4.5 takes a budget and no effort; max is a budget of its own above xhigh's, no longer the same request.
    budgets = {}
    for level in ("low", "medium", "high", "xhigh", "max"):
        out, _ = claude_mod.chat_to_messages({"model": "claude-haiku-4-5", "reasoning_effort": level, "max_tokens": 64000, "messages": [{"role": "user", "content": "hi"}]})
        assert "output_config" not in out
        budgets[level] = out["thinking"]["budget_tokens"]
    assert budgets == {"low": 2048, "medium": 8192, "high": 16384, "xhigh": 31999, "max": 63999}


def test_the_host_and_the_proxy_agree_on_which_claude_levels_exist() -> None:
    """The proxy clamps for callers other than the bot; the two tables must not drift apart."""
    for model in ("claude-opus-5-5", "claude-fable-5-2", "claude-mythos-5-1", "claude-sonnet-5-5", "claude-opus-5", "claude-sonnet-5",
                  "claude-haiku-5-5", "claude-opus-4-8", "claude-opus-4-7", "claude-opus-4-6", "claude-sonnet-4-6", "claude-opus-4-5"):
        ladder = effort.ladder_for("openai_compat", model)
        assert ladder is not None
        assert tuple(level for level in ladder.levels if level != "off") == claude_mod.effort_levels(model), model
    # A budget model's every level is a budget of its own, so the host offers all five there.
    for model in ("claude-haiku-4-5", "claude-sonnet-4-5"):
        assert claude_mod.effort_levels(model) == ()
        assert effort.ladder_for("openai_compat", model).levels == effort.FULL  # type: ignore[union-attr]


async def test_the_codex_route_starts_at_low_and_the_proxy_keeps_to_the_catalogue() -> None:
    codex = keyproxy_base() + "/codex/v1"
    # No Codex model is offered `none`: off is the lowest level, low.
    assert await _sent("openai_compat", codex, "gpt-6.1-sol") == {"off": "low", "low": "low", "medium": "medium", "high": "high", "xhigh": "xhigh", "max": "max"}
    assert await _sent("openai_compat", codex, "gpt-5.5") == {"off": "low", "low": "low", "medium": "medium", "high": "high", "xhigh": "xhigh", "max": "xhigh"}
    for asked, offered, expected in (
        ("max", ["low", "medium", "high", "xhigh", "max", "ultra"], "max"),
        ("max", ["low", "medium", "high", "xhigh"], "xhigh"),
        ("medium", ["low", "high"], "high"),
        ("low", ["none", "high"], "high"),
        ("high", None, "high"),
    ):
        sent = subs_mod.chat_to_responses({"model": "m", "reasoning_effort": asked, "messages": [{"role": "user", "content": "hi"}]})
        subs_mod.fit_codex_effort(sent, offered)
        assert sent["reasoning"]["effort"] == expected, (asked, offered)


async def test_grok_kimi_glm_and_openai_get_the_levels_their_docs_list() -> None:
    grok = keyproxy_base() + "/grok/v1"
    assert await _sent("openai_compat", grok, "grok-4.7") == {"off": "low", "low": "low", "medium": "medium", "high": "high", "xhigh": "xhigh", "max": "xhigh"}
    assert await _sent("openai_compat", grok, "grok-4.5") == {"off": "low", "low": "low", "medium": "medium", "high": "high", "xhigh": "high", "max": "high"}
    assert await _sent("openai_compat", "https://api.x.ai/v1", "grok-4.3") == {"off": "none", "low": "low", "medium": "medium", "high": "medium", "xhigh": "medium", "max": "medium"}
    kimi = keyproxy_base() + "/kimi_coding/v1"
    assert await _sent("openai_compat", kimi, "kimi-k3") == {"off": "low", "low": "low", "medium": "high", "high": "high", "xhigh": "max", "max": "max"}
    # Kimi K2 and the older GLM take the thinking object and no level.
    moonshot = keyproxy_base() + "/moonshot/v1"
    for level in LEVELS:
        body = await _body("openai_compat", moonshot, "kimi-k2.6", level)
        assert "reasoning_effort" not in body
        assert body.get("thinking") == ({"type": "disabled"} if level == "off" else None)
    zai = keyproxy_base() + "/zai_coding/v1"
    assert await _sent("openai_compat", zai, "glm-5.4") == {"off": "low", "low": "low", "medium": "high", "high": "high", "xhigh": "max", "max": "max"}
    assert await _sent("openai_compat", zai, "glm-5.2") == {"off": "none", "low": "high", "medium": "high", "high": "high", "xhigh": "max", "max": "max"}
    openai = keyproxy_base() + "/openai/v1"
    assert await _sent("openai_compat", openai, "gpt-6.2-sol") == {"off": "low", "low": "low", "medium": "medium", "high": "high", "xhigh": "xhigh", "max": "max"}


async def test_deepseek_openrouter_and_local_servers_in_their_own_dialects() -> None:
    assert await _sent("deepseek", "https://api.deepseek.com", "deepseek-flash") == {"off": None, "low": "low", "medium": "high", "high": "high", "xhigh": "max", "max": "max"}
    assert await _sent("deepseek", "https://api.deepseek.com", "deepseek-flash", "thinking") == {
        "off": {"type": "disabled"}, **{level: {"type": "enabled"} for level in LEVELS[1:]}}
    # OpenRouter takes every level, max included, and turns a Claude level into a budget on its side.
    assert await _sent("openrouter", "https://openrouter.ai/api/v1", "deepseek/deepseek-v4.1-flash", "reasoning") == {
        "off": {"enabled": False}, "low": {"effort": "low"}, "medium": {"effort": "high"}, "high": {"effort": "high"}, "xhigh": {"effort": "max"}, "max": {"effort": "max"}}
    assert await _sent("openrouter", "https://openrouter.ai/api/v1", "anthropic/claude-sonnet-4.6", "reasoning") == {
        "off": {"enabled": False}, "low": {"effort": "low"}, "medium": {"effort": "medium"}, "high": {"effort": "high"}, "xhigh": {"effort": "max"}, "max": {"effort": "max"}}
    # Bonsai's template: low, medium and xhigh; high and max go to xhigh.
    assert await _sent("llamacpp", "http://127.0.0.1:9/v1", "bonsai") == {"off": None, "low": "low", "medium": "medium", "high": "xhigh", "xhigh": "xhigh", "max": "xhigh"}
    # vLLM's template switch: thinking on or off, and no level said at all.
    for level in LEVELS:
        body = await _body("vllm", "http://127.0.0.1:9/v1", "qwen3", level)
        assert body["chat_template_kwargs"] == {"enable_thinking": level != "off"} and "reasoning_effort" not in body


async def test_a_model_nothing_knows_is_sent_the_level_as_chosen_and_nothing_for_off() -> None:
    assert await _sent("openai_compat", "http://127.0.0.1:9/v1", "some-local-model") == {"off": None, "low": "low", "medium": "medium", "high": "high", "xhigh": "xhigh", "max": "max"}
    assert effort.plan("openai_compat", "some-local-model") == {}


def test_the_plan_names_what_each_level_is_sent_as() -> None:
    assert effort.plan("openai_compat", "claude-opus-5-5") == {"off": "low", "low": "low", "medium": "medium", "high": "high", "xhigh": "xhigh", "max": "max"}
    assert effort.plan("vllm", "anything") == {"off": "off", "low": "on", "medium": "on", "high": "on", "xhigh": "on", "max": "on"}
    assert effort.plan("openrouter", "anthropic/claude-sonnet-4.6")["xhigh"] == "max"


def _config_with_xhigh() -> dict[str, Any]:
    return {
        "presets": {"a": {"provider": "claude", "model": "claude-opus-5-5", "reasoning_effort": "xhigh"},
                    "b": {"provider": "claude", "model": "claude-sonnet-5-5", "reasoning_effort": "high"}},
        "heartbeat": {"effort": "xhigh"},
        "memory": {"synthesis_effort": "xhigh"},
        "translation": {"effort": "none"},
        "seeded": ["claude-subscription"],
    }


def test_the_top_level_stored_as_xhigh_becomes_max_once(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    import tomli_w

    path.write_bytes(tomli_w.dumps(_config_with_xhigh()).encode())
    config = RuntimeConfig.load(path)
    assert config.presets["a"].reasoning_effort == "max" and config.presets["b"].reasoning_effort == "high"
    assert config.heartbeat.effort == "max" and config.memory.synthesis_effort == "max" and config.translation.effort == "none"
    # Chosen after the change, xhigh is the level below the top and stays what it is.
    config.presets["b"].reasoning_effort = "xhigh"
    config.save(path)
    assert RuntimeConfig.load(path).presets["b"].reasoning_effort == "xhigh"


def test_a_new_settings_file_is_never_lifted(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    config = RuntimeConfig.load(path)
    assert "effort-top-is-max" in config.seeded


async def test_the_database_lifts_sessions_daedalus_members_and_orchestrators_but_not_a_cli_member(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "state.sqlite"
    lift = next(i for i, step in enumerate(database_module.MIGRATIONS) if isinstance(step, str) and "SET reasoning_effort = 'max'" in step)
    monkeypatch.setattr(database_module, "MIGRATIONS", database_module.MIGRATIONS[:lift])
    db = Database(path)
    await db.open()
    # Closed whatever happens: a connection left open after a failed insert keeps its thread, and the
    # run sits there instead of reporting the failure.
    try:
        for sid, level in (("s1", "xhigh"), ("s2", "high"), ("s3", None)):
            await db.execute("INSERT INTO live_control(session_id, reasoning_effort, updated_at) VALUES (?, ?, '2026-12-01')", (sid, level))
        await db.execute("INSERT INTO projects(id, name, created_at, settings) VALUES ('p1', 'one', '2026-12-01', ?)", (json.dumps({"orchestrator": {"effort": "xhigh", "model": "m"}}),))
        await db.execute("INSERT INTO projects(id, name, created_at, settings) VALUES ('p2', 'two', '2026-12-01', ?)", (json.dumps({"orchestrator": {"effort": "low"}}),))
        staff_columns = {row["name"]: row for row in await db.fetchall("PRAGMA table_info(staff)")}
        for member, harness in (("m1", "daedalus"), ("m2", "claude")):
            values = {"id": member, "project_id": "p1", "name": member, "harness": harness, "effort": "xhigh", "created_by": "operator"}
            for name, column in staff_columns.items():
                if name not in values and column["notnull"] and column["dflt_value"] is None:
                    values[name] = "2026-12-01"
            await db.execute(f"INSERT INTO staff({', '.join(values)}) VALUES ({', '.join('?' for _ in values)})", tuple(values.values()))
    finally:
        await db.close()

    monkeypatch.undo()
    db = Database(path)
    await db.open()
    try:
        efforts = {row["session_id"]: row["reasoning_effort"] for row in await db.fetchall("SELECT session_id, reasoning_effort FROM live_control")}
        staff = {row["id"]: row["effort"] for row in await db.fetchall("SELECT id, effort FROM staff")}
        settings = {row["id"]: json.loads(row["settings"]) for row in await db.fetchall("SELECT id, settings FROM projects")}
    finally:
        await db.close()
    assert efforts == {"s1": "max", "s2": "high", "s3": None}
    assert staff == {"m1": "max", "m2": "xhigh"}, "a CLI's xhigh is the CLI's own word"
    assert settings["p1"]["orchestrator"] == {"effort": "max", "model": "m"} and settings["p2"]["orchestrator"]["effort"] == "low"
