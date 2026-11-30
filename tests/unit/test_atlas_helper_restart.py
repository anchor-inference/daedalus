"""An Atlas helper survives a restart of the host: a running one finishes and reports, a finished one's held report
goes once.

The assistant hands work to helpers (ordinary subagents) and waits for their reports. Both endings that a restart
can cut were read in code and never run: a helper still working when the host went down, and one that finished
while its report could not reach the assistant. These take a real host down and bring a second one up on the
same database.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from daedalus.config import RuntimeConfig, Settings
from daedalus.extensions.subagents import HELD_KEY, REPORT_KEY, Subagents
from daedalus.host.session_runner import SessionManager
from daedalus.stores.database import Database
from tests.support.models import model_config
from tests.support.waiting import until_await
from tests.unit.test_session_runner import ScriptedProvider
from tests.unit.test_subagent_budget_stop import Gate, _say

HELPER = {"atlas_helper": {"where": "container", "task": "собрать расписание поездов"}}


async def _host(settings: Settings, db: Database, provider: ScriptedProvider | None = None) -> tuple[SessionManager, Subagents, Any]:
    manager = SessionManager(settings, model_config() if provider is not None else RuntimeConfig(), db=db)
    await manager.start()
    if provider is not None:
        manager.providers.rungs_for = lambda config, preset_id=None: [(provider, "scripted-model")]  # type: ignore[method-assign]
    app = SimpleNamespace(settings=settings, config=manager.config, db=db, manager=manager, front=None, extensions={})
    subs = Subagents(app)
    app.extensions["subagents"] = subs
    manager.on_finished(subs.on_run_finished)
    return manager, subs, app


async def test_a_report_held_when_the_host_went_down_reaches_the_assistant_once_after_it(settings: Settings, db: Database) -> None:
    manager, subs, _app = await _host(settings, db)
    leader = await manager.create_session("Atlas", metadata={"atlas": True})
    gate = Gate(manager, paid={leader.session.id})
    child = await subs.spawn(leader_id=leader.session.id, task="собрать расписание", name="trains", keep=True, metadata=dict(HELPER))
    cid = child["session_id"]
    gate.close()
    await _say(manager, cid, "Расписание собрано: trains.md")
    await subs.on_run_finished(cid, "run-1", "completed")
    assert (await manager.get_state(cid)).metadata[HELD_KEY], "the report waits on the helper"  # type: ignore[union-attr]
    gate.open()
    await manager.close()

    again, subs2, _ = await _host(settings, db)
    try:
        gate2 = Gate(again, paid=set())
        await subs2.budget_tick()
        await subs2.budget_tick()
        reports = gate2.to(leader.session.id)
        assert len(reports) == 1 and "Расписание собрано" in reports[0], reports
        state = await again.get_state(cid)
        assert state is not None and not state.metadata.get(HELD_KEY), "the helper is kept, its report no longer held"
        assert state.metadata[REPORT_KEY].get("delivered") is True
    finally:
        await again.close()


async def test_a_helper_working_when_the_host_went_down_goes_on_after_it_and_reports(settings: Settings, db: Database) -> None:
    first = ScriptedProvider([{"tool": "Exec", "args": {"command": "sleep 5"}}, {"text": "never reached"}])
    manager, subs, _app = await _host(settings, db, first)
    leader = await manager.create_session("Atlas", metadata={"atlas": True})
    child = await subs.spawn(leader_id=leader.session.id, task="собрать расписание", name="trains", keep=True, metadata=dict(HELPER))
    cid = child["session_id"]
    await until_await(manager.events.unfinished_snapshots, "the helper's turn was saved mid-tool")
    await manager.close()

    second = ScriptedProvider([{"text": "Расписание собрано после перезапуска"}])
    again, _subs2, _ = await _host(settings, db, second)
    try:
        gate2 = Gate(again, paid=set())
        resumed = await again.resume_unfinished()
        assert resumed, "the helper's interrupted run is resumed by the host itself"

        async def reported() -> bool:
            return any("после перезапуска" in text for text in gate2.to(leader.session.id))

        await until_await(reported, "the resumed helper's report reached the assistant", timeout=30)
        assert len(gate2.to(leader.session.id)) == 1
        state = await again.get_state(cid)
        assert state is not None and state.metadata.get("atlas_helper"), "the helper stays, with its place"
    finally:
        await again.close()
