"""At start, what still runs on a native vendor's direct route at the key proxy is moved to its client.

The proxy refuses a native vendor's direct route, so a chat left on ``claude.*`` would fail on its
next message, and a helper on one would fail every time it is asked.
"""

from __future__ import annotations

from typing import Any

from daedalus.config import ModelPresetConfig, ProviderConfig, Settings, keyproxy_base
from daedalus.host.session_runner import SessionManager
from daedalus.native.runner import direct_route_vendor
from daedalus.stores.database import Database
from tests.support.models import model_config


def test_only_the_proxys_subscription_routes_are_direct_routes() -> None:
    base = keyproxy_base()
    assert direct_route_vendor(f"{base}/claude/v1") == "claude"
    assert direct_route_vendor(f"{base}/codex/v1") == "codex"
    assert direct_route_vendor(f"{base}/claudette/v1") == ""
    assert direct_route_vendor(f"{base}/deepseek") == ""
    assert direct_route_vendor("https://example.invalid/claude/v1") == ""


async def manager_with_direct_presets(settings: Settings, db: Database) -> tuple[SessionManager, list[Any]]:
    config = model_config()
    default = config.model.preset
    config.providers["claude"] = ProviderConfig(kind="openai_compat", base_url=f"{keyproxy_base()}/claude/v1")
    config.providers["codex"] = ProviderConfig(kind="openai_compat", base_url=f"{keyproxy_base()}/codex/v1")
    config.presets["claude.claude-opus-5-5"] = ModelPresetConfig(provider="claude", model="claude-opus-5-5")
    config.presets["codex.gpt-6-luna"] = ModelPresetConfig(provider="codex", model="gpt-6-luna", label="Luna")
    config.model.chain = ["claude.claude-opus-5-5", default]
    config.action_rules.review_preset = "codex.gpt-6-luna"
    manager = SessionManager(settings, config, db=db)
    saved: list[Any] = []

    async def save(new: Any) -> None:
        saved.append(new)
        manager.config = new

    manager.native.save_config = save
    return manager, saved


async def test_chats_and_helpers_on_a_direct_route_move_to_the_native_client(settings: Settings, db: Database) -> None:
    manager, saved = await manager_with_direct_presets(settings, db)
    default = manager.config.model.preset
    for session_id, preset, vision in (("s1", "claude.claude-opus-5-5", None), ("s2", "codex.gpt-6-luna", "claude.claude-opus-5-5"), ("s3", default, None)):
        await db.execute("INSERT INTO live_control (session_id, preset, vision_preset, updated_at) VALUES (?, ?, ?, '')", (session_id, preset, vision))

    moved = await manager.native.take_over_direct_chats()

    assert moved == {"claude.claude-opus-5-5": "native-claude.claude-opus-5-5", "codex.gpt-6-luna": "native-codex.gpt-6-luna"}
    config = manager.config
    assert config.providers["native-claude"].kind == "native" and config.providers["native-codex"].kind == "native"
    assert config.presets["native-claude.claude-opus-5-5"].model == "claude-opus-5-5"
    assert config.presets["native-codex.gpt-6-luna"].label == "GPT-6 Luna (Codex)"
    # A helper cannot run on a client's agent loop: it goes to the default model, and the chain loses the route.
    assert config.action_rules.review_preset == default
    assert config.model.chain == [default]
    rows = {row["session_id"]: (row["preset"], row["vision_preset"]) for row in await db.fetchall("SELECT session_id, preset, vision_preset FROM live_control")}
    assert rows == {"s1": ("native-claude.claude-opus-5-5", None), "s2": ("native-codex.gpt-6-luna", None), "s3": (default, None)}
    # The direct-route presets stay, for the operator who puts a vendor back on that route.
    assert "claude.claude-opus-5-5" in config.presets

    # A second start finds nothing left to move and writes nothing.
    assert await manager.native.take_over_direct_chats() == {}
    assert len(saved) == 1


async def test_a_vendor_put_back_on_the_direct_route_is_left_alone(settings: Settings, db: Database) -> None:
    manager, saved = await manager_with_direct_presets(settings, db)
    await db.execute("INSERT INTO native_modes (vendor, mode, acknowledged_at, updated_at) VALUES ('claude', 'direct', 'x', 'x')")
    await db.execute("INSERT INTO live_control (session_id, preset, updated_at) VALUES ('s1', 'claude.claude-opus-5-5', '')")

    moved = await manager.native.take_over_direct_chats()

    # No chat is on Codex's route, but the review helper was, and Codex is still native.
    assert moved == {}
    assert manager.config.action_rules.review_preset == manager.config.model.preset
    row = await db.fetchone("SELECT preset FROM live_control WHERE session_id = 's1'")
    assert row["preset"] == "claude.claude-opus-5-5"
    assert "claude.claude-opus-5-5" in manager.config.model.chain
