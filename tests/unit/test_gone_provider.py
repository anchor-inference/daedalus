"""A provider removed while its presets stay: what the host does with the models left behind.

The operator keeps the presets he wrote when an endpoint leaves (the Antigravity route did, and its
presets stayed in his file). They must not be chosen for him, and a session left on one must say which
model and which provider it is, rather than that every preset is broken. The migration that removed that
route's own data is proved here too: its readings go, the record of what it answered stays.
"""

from __future__ import annotations

import json

import pytest

from daedalus.config import ModelPresetConfig, Settings
from daedalus.host import helper_models
from daedalus.host.session_runner import SessionManager
from daedalus.stores.database import Database, _drop_antigravity
from tests.support.models import model_config

RETIRED = "retired.deepseek-flash"


def _config():  # type: ignore[no-untyped-def]
    config = model_config()
    config.model.auto_fallback = False
    # The cheapest model there is, on an endpoint that is no longer configured.
    config.presets[RETIRED] = ModelPresetConfig(provider="retired", model="deepseek-flash", label="Old flash")
    return config


def test_no_automatic_choice_takes_a_preset_whose_provider_is_gone() -> None:
    config = _config()
    found = helper_models.automatic(config)
    assert found is not None and found.preset != RETIRED
    billing, usd, _kind = helper_models.price_of(config, None, RETIRED)
    assert (billing, usd) == ("metered", None), "unpriced, so never safe to spend on unasked"


async def test_a_session_on_a_preset_whose_provider_is_gone_is_refused_by_name(settings: Settings, db: Database) -> None:
    manager = SessionManager(settings, _config(), db=db)
    await manager.start()
    state = await manager.create_session("left on a retired endpoint")
    await manager.set_model(state.session.id, preset=RETIRED)
    with pytest.raises(RuntimeError, match=r"no usable model: 'Old flash' runs on the provider 'retired', which is not configured"):
        await manager.submit(state.session.id, "hello")
    await manager.close()


async def test_the_removal_drops_the_routes_readings_and_keeps_the_rest(db: Database) -> None:
    for account in ("antigravity", "antigravity@second", "codex"):
        await db.execute(
            "INSERT INTO quota_samples(account, window_name, sampled_at, used_percent, source) VALUES (?, '5h', '2026-12-01T00:00:00+00:00', 10, 'keyproxy')",
            (account,),
        )
    await db.kv_set("context_windows", {"listed": {"antigravity": {"gemini-x": {"tokens": 1}}, "codex": {"gpt": {"tokens": 2}}}, "refused": {"antigravity": {"gemini-x": 5}}})
    await db.kv_set("model_health", {
        "broken": [{"provider": "antigravity", "model": "gemini-x"}, {"provider": "codex", "model": "gpt"}],
        "checks": {"antigravity.gemini-x": {"state": "ok"}, "codex.gpt": {"state": "ok"}},
        "checked_at": "2026-12-01",
    })
    for _ in range(2):  # the second pass finds nothing left to do
        async with db.transaction() as conn:
            await _drop_antigravity(conn)
    rows = await db.fetchall("SELECT account FROM quota_samples ORDER BY account")
    assert [row["account"] for row in rows] == ["codex"]
    assert await db.kv_get("context_windows", {}) == {"listed": {"codex": {"gpt": {"tokens": 2}}}, "refused": {}}
    health = await db.kv_get("model_health", {})
    assert health["broken"] == [{"provider": "codex", "model": "gpt"}]
    assert health["checks"] == {"codex.gpt": {"state": "ok"}} and health["checked_at"] == "2026-12-01"
    assert "antigravity" not in json.dumps([await db.kv_get("context_windows", {}), health])
