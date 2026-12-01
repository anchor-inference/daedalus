"""The limits a live link sets hold where they did not: calls outside the turn proper, the weekly share with
no readings, unpriced models, the agent's own commands, the project's notes, kept files, the event stream,
the password's tries across a restart, and the learning that read a visitor's words as the operator's.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from protocore.contracts.llm import LLMObservabilityContext, LLMProviderError, LLMRequest
from protocore.contracts.types import Message, MessageRole, TextBlock

from daedalus.config import Settings
from daedalus.extensions import session_share, share_policy
from daedalus.host import share_roles, share_spend, share_tools, share_turns, user_style
from daedalus.host.events import AppEvent, visitor_keeps
from daedalus.host.inference_admission import HostInferenceAdmission
from daedalus.host.session_runner import SessionManager
from daedalus.providers.openai_compat import UsageRecord
from daedalus.stores.database import Database
from tests.support.models import DEFAULT_PRESET, FALLBACK_PRESET, VISION_PRESET, model_config
from tests.unit.test_session_share import OWNER, Rig, rig, token_of  # noqa: F401 — ``rig`` is the fixture
from tests.unit.test_share_runtime import _link, _plans

SERVICE = {"preset": VISION_PRESET, "effort": "low", "account": "", "allowed": []}
TRANSLATION = {"preset": FALLBACK_PRESET, "effort": "", "account": "", "allowed": []}


async def _visited(settings: Settings, db: Database, policy: dict[str, Any]) -> tuple[SessionManager, Any, asyncio.Future[Any]]:
    """A manager whose one session runs a visitor's turn of link ``s1`` (a held task stands for the run)."""
    manager = SessionManager(settings, model_config(), db=db)
    await manager.start()
    state = await manager.create_session("shared")
    await _link(db, state.session.id, "s1", policy)
    blocker: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
    state.task = asyncio.ensure_future(blocker)
    state.share_id = "s1"
    return manager, state, blocker


async def _in_run(session_id: str, work: Any) -> Any:
    """``work()`` inside a task marked as the session's run, as every call of a real run is."""

    async def run() -> Any:
        share_turns.enter_run(session_id)
        return await work()

    return await asyncio.ensure_future(run())


# -- calls the link did not govern or count ------------------------------------------------------


async def test_a_call_that_names_no_session_is_the_link_s_inside_its_run_and_outside_any_run_when_said(settings: Settings, db: Database) -> None:
    manager, state, blocker = await _visited(settings, db, {})
    sid = state.session.id
    try:
        assert manager.link_for_call(None) == ""
        assert await _in_run(sid, lambda: asyncio.sleep(0, manager.link_for_call(None))) == "s1"
        with share_turns.charging("s1"):
            # A visitor's message translated before their turn starts, and the title of their first message.
            assert manager.link_for_call(None) == "s1"
        with share_turns.charging(""):
            with share_turns.visiting("s1"):
                # Said to be nobody's (the held-message worker on the operator's words) wins over a stale mark.
                assert manager.link_for_call(None) == ""

        charged: list[str] = []

        async def charge(db: Any, config: Any, share: str, record: UsageRecord) -> tuple[float, float]:
            charged.append(share)
            return 0.0, 0.0

        class Inner:
            async def record(self, record: UsageRecord) -> None:
                return None

        sink = share_spend.LinkUsageSink(Inner(), manager)
        unnamed = UsageRecord(provider_id="p", model="m", purpose="action_review", raw={}, normalized={}, cost_usd=0.01, duration_ms=1, run_id=None, session_id=None)
        original = share_spend.charge
        share_spend.charge = charge  # type: ignore[assignment]
        try:
            await sink.record(unnamed)
            await _in_run(sid, lambda: sink.record(unnamed))
        finally:
            share_spend.charge = original  # type: ignore[assignment]
        assert charged == ["s1"]
    finally:
        blocker.cancel()
        await manager.close()


async def test_the_service_and_translation_roles_run_on_the_link_s_models(settings: Settings, db: Database) -> None:
    manager, state, blocker = await _visited(settings, db, {"roles": {"service": SERVICE, "translation": TRANSLATION}})
    sid = state.session.id
    asked: list[str | None] = []
    real = manager.providers.rungs_for

    def rungs_for(config: Any, preset_id: str | None = None) -> list[Any]:
        asked.append(preset_id)
        return real(config, preset_id)

    manager.providers.rungs_for = rungs_for  # type: ignore[method-assign]
    try:
        assert await manager.link_service("service") is None  # outside the run: the installation's own
        held = await _in_run(sid, lambda: manager.link_service("service"))
        assert held == {"preset": VISION_PRESET, "effort": "low", "account": ""}
        # The compaction's ladder is the service model alone, not the session's own (the operator's) model.
        rungs = await _in_run(sid, lambda: manager._compaction_rungs(state))
        assert asked[-1] == VISION_PRESET and len(rungs) == 1

        translated: list[tuple[str, str, bool]] = []

        async def small_model(prompt: str, preset: str, **kwargs: Any) -> str:
            translated.append((preset, kwargs.get("effort", ""), kwargs.get("exact", False)))
            return "hello there"

        manager.small_model = small_model  # type: ignore[method-assign]
        with share_turns.charging("s1"):
            await manager.translations.translate("привет всем", "ru", "en", session_id=sid, blocking=True)
        assert translated == [(FALLBACK_PRESET, "", True)]
        translated.clear()
        await manager.translations.translate("привет всем", "ru", "en", session_id="", blocking=True)
        assert translated and translated[0][0] != FALLBACK_PRESET or translated[0][2] is False
    finally:
        blocker.cancel()
        await manager.close()


async def test_a_page_read_and_the_action_review_of_a_visitor_s_turn_ask_the_service_model(settings: Settings, db: Database) -> None:
    from daedalus.extensions import browser
    from daedalus.host.rules_gate import RulesGate

    manager, state, blocker = await _visited(settings, db, {"roles": {"service": SERVICE}})
    asked: list[str | None] = []

    class Provider:
        async def complete_text(self, request: LLMRequest) -> Any:
            return SimpleNamespace(message=Message(role=MessageRole.assistant, content_blocks=[TextBlock(text="ALLOW fine")]))

    def rungs_for(config: Any, preset_id: str | None = None) -> list[Any]:
        asked.append(preset_id)
        return [(Provider(), "m")]

    manager.providers.rungs_for = rungs_for  # type: ignore[method-assign]
    app = SimpleNamespace(manager=manager, config=manager.config)
    try:
        await browser.page_model(app, "page", preset=DEFAULT_PRESET, effort="", purpose="browser_extract", max_tokens=10, timeout=5)  # type: ignore[arg-type]
        await _in_run(state.session.id, lambda: browser.page_model(app, "page", preset=DEFAULT_PRESET, effort="", purpose="browser_extract", max_tokens=10, timeout=5))  # type: ignore[arg-type]
        await _in_run(state.session.id, lambda: RulesGate(manager)._ask_model("review this", DEFAULT_PRESET, 5))
        assert asked == [DEFAULT_PRESET, VISION_PRESET, VISION_PRESET]
    finally:
        blocker.cancel()
        await manager.close()


async def test_describe_offers_translation_and_one_service_row_with_what_can_be_measured(settings: Settings, db: Database) -> None:
    manager = SessionManager(settings, model_config(), db=db)
    await manager.start()
    sid = (await manager.create_session("shared")).session.id
    try:
        roles = await share_roles.describe(SimpleNamespace(manager=manager), sid)  # type: ignore[arg-type]
        by_id = {role["id"]: role for role in roles}
        assert by_id["translation"]["chooser"] == by_id["service"]["chooser"] == "none"
        service = share_roles.service_presets(manager.config, by_id["main"]["current"]["preset"])
        assert by_id["service"]["current"]["preset"] == max(set(service), key=service.count)
        assert all(preset["measured"] in ("price", "unpriced", "readings", "estimate") for preset in by_id["main"]["presets"])
        # A policy for them is kept like any other role's.
        kept = share_policy.validate({"roles": {"service": {"preset": by_id["service"]["current"]["preset"], "effort": "", "account": "", "allowed": []}}}, roles, "container")
        assert "service" in kept["roles"]
    finally:
        await manager.close()


# -- the weekly share and unpriced models ---------------------------------------------------------


def test_the_weekly_window_is_the_week_by_name_or_length_never_a_month_or_a_model_s_own() -> None:
    def row(name: str, seconds: int | None) -> dict[str, Any]:
        return {"window_name": name, "window_seconds": seconds}

    assert share_spend.weekly_window([row("Fable", None), row("weekly", None)]) == "weekly"
    assert share_spend.weekly_window([row("monthly", 30 * 86400), row("weekly", None), row("5 h", None)]) == "weekly"
    assert share_spend.weekly_window([row("7d", 7 * 86400), row("5h", 5 * 3600)]) == "7d"
    assert share_spend.weekly_window([row("monthly", 30 * 86400)]) is None


async def test_a_weekly_limit_takes_a_reading_at_a_turn_s_ends_at_most_once_a_minute(settings: Settings, db: Database) -> None:
    manager, state, blocker = await _visited(settings, db, {"budget_weekly_pct": 2.0})
    await _link(db, state.session.id, "s2", {})
    reads: list[int] = []

    async def reader() -> None:
        reads.append(1)

    manager.quota_reader = reader
    try:
        manager.read_quota_for_link("s1")
        manager.read_quota_for_link("s1")
        await asyncio.sleep(0.05)
        assert reads == [1]
        manager._link_read_at -= 61
        manager.read_quota_for_link("s2")  # no weekly limit: nothing is asked
        await asyncio.sleep(0.05)
        assert reads == [1]
    finally:
        blocker.cancel()
        await manager.close()


async def test_an_unpriced_model_is_refused_under_a_money_limit_unless_allowed(db: Database) -> None:
    from protocore.contracts.types import Session

    from daedalus.stores.sqlite import SqliteSessionStore

    await SqliteSessionStore(db).create(Session(id="sess", tenant_id="t", title="x"))
    admission = HostInferenceAdmission.__new__(HostInferenceAdmission)
    admission.manager = SimpleNamespace(db=db, config=SimpleNamespace(providers={}), link_of=lambda sid: "s1" if sid == "visited" else "")  # type: ignore[assignment]
    unpriced = SimpleNamespace(kind="openai", plan_for=lambda model: False, pricing_for=lambda model: None)
    priced = SimpleNamespace(kind="openai", plan_for=lambda model: False, pricing_for=lambda model: SimpleNamespace(input=1.0, output=2.0))
    request = LLMRequest(model="m", messages=[], observability=LLMObservabilityContext(session_id="visited"))
    await _link(db, "sess", "s1", {"budget_usd": 5.0, "allow_unpriced": False})
    with pytest.raises(LLMProviderError, match="no known price"):
        await admission._refuse_spent_link(unpriced, request)
    await admission._refuse_spent_link(priced, request)
    for policy in ({"budget_usd": 5.0, "allow_unpriced": True}, {"budget_usd": 5.0}, {"allow_unpriced": False}):
        # Allowed by the operator; a link from before the field (its meaning then); no money limit at all.
        await db.execute("UPDATE session_shares SET policy = ? WHERE id = 's1'", (json.dumps(policy),))
        await admission._refuse_spent_link(unpriced, request)


# -- the agent's commands ------------------------------------------------------------------------


def test_the_shell_setting_is_offered_by_place_and_kept_only_when_it_limits() -> None:
    assert share_policy.validate({"shell": "none"}, [], "host") == {"shell": "none"}
    assert share_policy.validate({"shell": "all", "allow_unpriced": False}, [], "host") == {"allow_unpriced": False}
    with pytest.raises(share_policy.PolicyError) as refused:
        share_policy.validate({"shell": "container"}, [], "host")
    assert refused.value.field == "policy.shell"
    with pytest.raises(share_policy.PolicyError):
        share_policy.validate({"allow_unpriced": "yes"}, [], "container")
    assert share_policy.validate({"shell": "container"}, [], "container") == {"shell": "container"}
    assert share_tools.shell_of({}, "host") == "all"  # a link from before the field: as it was
    assert share_tools.shell_of({"shell": "container"}, "host") == "none"  # moved to the host since
    assert share_policy.parse("not json")["shell"] == "none"


async def test_no_commands_withholds_and_refuses_the_shell_tools_and_an_old_link_keeps_them(settings: Settings, db: Database) -> None:
    manager = SessionManager(settings, model_config(), db=db)
    await manager.start()
    try:
        state = await manager.create_session("shared")
        sid = state.session.id
        await _link(db, sid, "s1", {})
        await share_tools.refresh(manager, state)
        assert "Exec" not in manager.blocked_tools_for(state)
        await db.execute("UPDATE session_shares SET policy = ? WHERE id = 's1'", (json.dumps({"shell": "none"}),))
        await share_tools.refresh(manager, state)
        blocked = manager.blocked_tools_for(state)
        assert {"Exec", "JobOutput", "TerminalRead", "ServiceStart", "Verify"} <= blocked and "Read" not in blocked
        decision = manager.policy_gate(sid, "r").decide("Exec", {"command": "id"})
        assert decision.action == "deny" and "no commands" in decision.reason
        # A turn already running hears of a tightened link at once.
        other = await manager.create_session("other")
        await _link(db, other.session.id, "s2", {})
        await share_tools.refresh(manager, other)
        share_tools.mark_reach(manager, other.session.id, {"shell": "none"}, "host")
        assert manager.policy_gate(other.session.id, "r").decide("Exec", {"command": "id"}).action == "deny"
    finally:
        await manager.close()


# -- notes, kept files, the event stream ---------------------------------------------------------


async def test_a_visitor_reaches_the_conversation_s_notes_and_never_the_project_s(rig: Rig, tmp_path: Path) -> None:  # noqa: F811
    from daedalus.stores.notes import Scope, store_for

    root = tmp_path / "firm"
    root.mkdir()
    app, door = rig.clients()
    async with app, door:
        project = (await app.post("/api/projects", headers=OWNER, json={"name": "Firm", "folders": [{"path": str(root)}]})).json()
        member = (await rig.manager.create_session("Member", project_id=project["id"])).session.id
        notes = store_for(rig.manager)
        own = await notes.create(Scope("chat", member), title="Ours")
        theirs = await notes.create(Scope("project", project["id"]), title="The project's")
        v = f"/v/{token_of(await rig.shares.create(member))}"
        listing = (await door.get(f"{v}/api/sessions/{member}/notes")).json()
        assert listing["project_scope"] is None and listing["project"] is None and [n["id"] for n in listing["chat"]["notes"]] == [own["id"]]
        assert (await door.get(f"{v}/api/notes/{own['id']}")).status_code == 200
        assert (await door.get(f"{v}/api/notes/{theirs['id']}")).status_code == 404
        assert (await door.patch(f"{v}/api/notes/{theirs['id']}", json={"title": "x", "force": True})).status_code == 404
        assert (await door.post(f"{v}/api/sessions/{member}/notes", json={"scope": "project", "title": "x"})).status_code == 400
        # The operator still sees both.
        assert (await app.get(f"/api/sessions/{member}/notes", headers=OWNER)).json()["project_scope"] is not None


async def test_the_note_tools_of_a_shared_conversation_keep_to_its_own_notes(settings: Settings, db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    from daedalus.tools import notes as note_tools

    manager = SessionManager(settings, model_config(), db=db)
    await manager.start()
    try:
        state = await manager.create_session("chat")
        sid = state.session.id
        project = SimpleNamespace(kind="project", id="p1")

        async def scopes_for_session(db: Any, session_id: str) -> tuple[Any, Any, Any]:
            return SimpleNamespace(kind="chat", id=session_id), project, {"id": "p1"}

        monkeypatch.setattr(note_tools, "scopes_for_session", scopes_for_session)
        monkeypatch.setattr(note_tools, "services_for", lambda _: SimpleNamespace(extra={"manager": manager}))
        context = SimpleNamespace(session_id=sid)
        assert (await note_tools._scopes(context))[1] is project  # type: ignore[arg-type]
        share_tools.mark_shared(manager, sid)
        assert (await note_tools._scopes(context))[1] is None  # type: ignore[arg-type]
    finally:
        await manager.close()


async def test_a_kept_file_opens_through_the_conversation_that_names_it(rig: Rig) -> None:  # noqa: F811
    from daedalus.host import attached_files, session_attachments

    mine = await rig.session()
    other = await rig.session("other")
    stored = await rig.manager.files.add(b"%PDF-1.4 spec", name="spec.pdf", mime="application/pdf", origin="operator", scope="main", actor="operator")
    listed = f"read it\n\nAttached files (kept by handle):\n- att:{stored.id} spec.pdf (application/pdf, 13 bytes)"
    message = Message(role=MessageRole.user, content_blocks=[TextBlock(text=listed)],
                      metadata={attached_files.METADATA_KEY: [attached_files.kept_entry(stored.id, "spec.pdf", "application/pdf", 13)]})
    await rig.manager.sessions.append_transcript(mine, [message])
    # A message that only types the handle, the list's words and the entry's own JSON included, proves nothing.
    typed = Message(role=MessageRole.user, content_blocks=[TextBlock(text=f'{listed} {{"kept":"{stored.id}"}} {{"kept": "{stored.id}"}}')])
    assert session_attachments._operator(mine, 1, "t", 0, {"name": "spec.pdf", "kept": stored.id})["url"].startswith(f"/api/sessions/{mine}/kept/{stored.id}/download")
    app, door = rig.clients()
    async with app, door:
        v = f"/v/{token_of(await rig.shares.create(mine))}"
        assert (await door.get(f"{v}/api/files/{stored.id}/download")).status_code == 404
        found = await door.get(f"{v}/api/sessions/{mine}/kept/{stored.id}/download?path=spec.pdf")
        assert found.status_code == 200 and found.content == b"%PDF-1.4 spec"
        # Named in another conversation only: not this link's.
        await rig.manager.sessions.append_transcript(other, [message])
        v2 = f"/v/{token_of(await rig.shares.create(other))}"
        assert (await door.get(f"{v2}/api/sessions/{mine}/kept/{stored.id}/download")).status_code == 404
        quiet = await rig.session("quiet")
        await rig.manager.sessions.append_transcript(quiet, [typed])
        v3 = f"/v/{token_of(await rig.shares.create(quiet))}"
        assert (await door.get(f"{v3}/api/sessions/{quiet}/kept/{stored.id}/download")).status_code == 404


def test_the_visitor_s_stream_carries_the_conversation_and_nothing_the_link_hides() -> None:
    def event(kind: str, **payload: Any) -> AppEvent:
        return AppEvent(seq=1, type=kind, at="t", payload=payload, session_id="s")

    open_terminals, no_terminals = visitor_keeps("all"), visitor_keeps("none")
    assert open_terminals(event("terminal.title", title="vim")) and not no_terminals(event("terminal.title", title="vim"))
    assert not no_terminals(event("terminal.command", command="cat ~/.ssh/id"))
    for hidden in ("notify", "staff.report", "task.changed", "webhook.received", "harness.models", "device.changed", "agent.message", "project.changed"):
        assert not open_terminals(event(hidden)), hidden
    assert open_terminals(event("run.finished", run_id="r", status="completed", duration_s=1.0))
    assert open_terminals(event("notes.changed", scope="chat", scope_id="s", change="updated", by="agent"))
    assert not open_terminals(event("notes.changed", scope="project", scope_id="p", change="updated", by="agent"))


# -- the password's tries ------------------------------------------------------------------------


async def test_wrong_passwords_are_kept_with_the_link_across_a_restart(rig: Rig) -> None:  # noqa: F811
    mine = await rig.session()
    link = await rig.shares.create(mine, password="right")
    for n in range(session_share.FREE_TRIES):
        assert (await rig.shares.unlock(link["id"], f"guess{n}"))[0] == "wrong"
    restarted = session_share.SessionShares(rig.app)
    verdict, wait = await restarted.unlock(link["id"], "right")
    assert verdict == "slow" and wait > 0
    # A new password starts the count again, as before.
    await restarted.update(mine, link["id"], password="another")
    assert (await restarted.unlock(link["id"], "another"))[0] == "ok"


# -- learning from conversations -----------------------------------------------------------------


async def test_a_visitor_s_words_shape_no_style_profile_no_search_elsewhere_and_are_named_as_theirs(settings: Settings, db: Database) -> None:
    from daedalus.host import predict

    manager = SessionManager(settings, model_config(), db=db)
    await manager.start()
    try:
        sid = (await manager.create_session("shared")).session.id
        operator = Message(role=MessageRole.user, content_blocks=[TextBlock(text="the operator writes tersely")], metadata={"daedalus.origin": "operator"})
        visitor = Message(role=MessageRole.user, content_blocks=[TextBlock(text="a visitor writes verbosely")],
                          metadata={"daedalus.origin": "operator", "daedalus.visitor": {"share": "s1", "name": "Anna"}})
        await manager.sessions.append_transcript(sid, [operator, visitor])
        texts, _ = await user_style.pending(db, 0)
        assert texts == ["the operator writes tersely"]
        assert [hit["seq"] for hit in await manager.sessions.search_transcript("writes", session_id=None)] == [1]
        assert len(await manager.sessions.search_transcript("writes", session_id=sid)) == 2
        lines = await predict.conversation_lines(manager, sid)
        assert lines[0].startswith("Operator:") and lines[1].startswith("Visitor")
    finally:
        await manager.close()


async def test_a_visitor_of_a_link_that_leaves_the_helpers_alone_is_not_shown_every_preset(rig: Rig) -> None:  # noqa: F811
    mine = await rig.session()
    app, door = rig.clients()
    async with app, door:
        ours = (await app.get(f"/api/sessions/{mine}/subagent-models", headers=OWNER)).json()
        assert len(ours["options"]) > 1
        # The session's helpers run on one preset; the installation has more.
        await rig.manager.set_subagent_models(mine, "chosen", [ours["options"][0]["id"]])
        v = f"/v/{token_of(await rig.shares.create(mine))}"
        theirs = (await door.get(f"{v}/api/sessions/{mine}/subagent-models")).json()
        assert [option["id"] for option in theirs["options"]] == theirs["allowed"] == [ours["options"][0]["id"]]
        quick = (await door.get(f"{v}/api/sessions/{mine}/quick-models")).json()
        assert {option["id"] for option in quick["options"]} <= set(quick["allowed"])


def test_cli_members_and_staff_cannot_be_started_from_a_shared_conversation() -> None:
    # They are the projects' and the agents' tools, withheld while any link lives, so a visitor's turn never
    # starts one the link's policy and spend would not follow.
    assert {"Hire", "Delegate", "SpawnAgent", "Harnesses", "Team", "Assign"} <= share_tools.withheld_names({"Hire", "Delegate", "SpawnAgent", "Harnesses", "Team", "Assign", "Read"})


async def test_claude_s_weekly_window_with_no_length_prices_the_charge_and_its_model_window_does_not(db: Database) -> None:
    # Claude reports its windows with no length; the longest-by-length rule took whichever came first.
    now = datetime.now(UTC)
    plans = _plans()
    for at, used, name in ((now - timedelta(hours=2), 10.0, "weekly"), (now - timedelta(hours=1), 12.0, "weekly"), (now - timedelta(hours=1), 90.0, "Fable")):
        await db.execute("INSERT INTO quota_samples(account, window_name, sampled_at, used_percent, window_seconds, source) VALUES (?,?,?,?,?,?)",
                         ("claude", name, at.isoformat(), used, None, "keyproxy"))
    await db.execute("INSERT INTO usage_events(at, provider_id, model, purpose, session_id, input_tokens, output_tokens, account, raw) VALUES (?,?,?,?,?,?,?,?,'{}')",
                     ((now - timedelta(minutes=90)).isoformat(), "plan", "m", "stream", "other", 1500, 500, ""))
    assert await share_spend.weekly_price(db, plans, "claude", "") == pytest.approx(0.0005)


async def test_a_rounded_point_is_laid_on_the_window_s_work_and_not_on_the_minute_it_ticked_over(db: Database) -> None:
    # The provider rounds to whole points. Read from the last pair of readings that grew, the point that took
    # six hours to earn was laid on the one call of the minute it ticked over, and a visitor's next dozen
    # calls were charged fifteen points.
    now = datetime.now(UTC)
    plans = _plans()
    readings = ((now - timedelta(days=9), 99.0), (now - timedelta(hours=12), 0.0), (now - timedelta(hours=10), 1.0),
                (now - timedelta(hours=6), 2.0), (now - timedelta(minutes=31), 2.0), (now - timedelta(minutes=30), 3.0),
                (now - timedelta(minutes=20), 2.0), (now - timedelta(minutes=10), 3.0), (now - timedelta(minutes=5), 3.0))
    for at, used in readings:
        await db.execute("INSERT INTO quota_samples(account, window_name, sampled_at, used_percent, window_seconds, source) VALUES (?,?,?,?,?,?)",
                         ("claude", "weekly", at.isoformat(), used, None, "keyproxy"))
    work = ((timedelta(hours=11), 10_000_000, 9_000_000), (timedelta(hours=8), 10_000_000, 9_000_000), (timedelta(hours=3), 10_000_000, 9_000_000),
            (timedelta(minutes=30, seconds=30), 300_000, 290_000))
    for ago, taken, cached in work:
        await db.execute("INSERT INTO usage_events(at, provider_id, model, purpose, session_id, input_tokens, output_tokens, cache_read_tokens, account, raw)"
                         " VALUES (?,?,?,?,?,?,?,?,?,'{}')", ((now - ago).isoformat(), "plan", "m", "stream", "other", taken, 0, cached, "default"))
    # Three points since the window began again, over everything the account did in it; a cached read weighs a tenth.
    weighed = 3 * (1_000_000 + 900_000) + 10_000 + 29_000
    assert await share_spend.weekly_price(db, plans, "claude", "default") == pytest.approx(3 / weighed)
    # Twelve calls resending a 300 000 token history from the cache are a small part of a point, not several.
    call = {"input_tokens": 300_000, "output_tokens": 500, "cache_read_tokens": 298_000}
    assert 12 * share_spend.weighed(call) * 3 / weighed < 0.25


async def test_a_visitor_is_given_no_guess_of_the_operator_s_next_message(rig: Rig) -> None:  # noqa: F811
    mine = await rig.session()
    app, door = rig.clients()
    async with app, door:
        v = f"/v/{token_of(await rig.shares.create(mine))}"
        assert (await door.get(f"{v}/api/sessions/{mine}/suggestion")).json() == {"text": "", "skipped": "visitor"}
        assert (await app.get(f"/api/sessions/{mine}/suggestion", headers=OWNER)).json().get("skipped") != "visitor"


async def test_a_compaction_a_visitor_asks_for_is_the_link_s(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    mine = await rig.session()
    seen: list[str] = []

    async def compact(session_id: str, instructions: str = "", **_: Any) -> str:
        seen.append(rig.manager.link_for_call(None))
        return "summary"

    monkeypatch.setattr(rig.manager, "compact", compact)
    app, door = rig.clients()
    async with app, door:
        link = await rig.shares.create(mine)
        assert (await door.post(f"/v/{token_of(link)}/api/sessions/{mine}/compact", json={})).status_code == 200
        assert (await app.post(f"/api/sessions/{mine}/compact", headers=OWNER, json={})).status_code == 200
    assert seen == [link["id"], ""]
