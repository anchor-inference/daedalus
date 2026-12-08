"""What a live link leaves of the session's files, to the agent and to the visitor's own Files tab, and the
other things a link's holder could still reach past what the link says: the host's terminals' events with
terminals kept to the container, a voice note's transcription outside the link's spend.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from daedalus.config import Settings
from daedalus.extensions import share_policy
from daedalus.host import share_tools
from daedalus.host.events import AppEvent, visitor_keeps
from daedalus.host.session_runner import SessionManager
from daedalus.stores.database import Database
from tests.support.models import model_config
from tests.unit.test_session_share import Rig, rig, token_of  # noqa: F401 — ``rig`` is the fixture
from tests.unit.test_share_runtime import _link


def test_the_files_setting_is_kept_only_when_it_limits_and_a_broken_policy_reads_as_none() -> None:
    assert share_policy.validate({"files": "read"}, [], "host") == {"files": "read"}
    assert share_policy.validate({"files": "none"}, [], "container") == {"files": "none"}
    assert share_policy.validate({"files": "all"}, [], "host") == {}
    with pytest.raises(share_policy.PolicyError) as refused:
        share_policy.validate({"files": "write"}, [], "host")
    assert refused.value.field == "policy.files"
    # A link from before the field keeps every file tool, as it did; a policy that does not parse has none.
    assert share_policy.files({}) == "all" and share_tools.files_of({}) == "all"
    assert share_policy.files(share_policy.parse("not json")) == "none"
    assert share_policy.limits({"files": "read"}, 0, 0)["files"] == "read"


async def test_read_only_files_withhold_and_refuse_the_writing_tools_and_none_the_reading_ones(settings: Settings, db: Database) -> None:
    manager = SessionManager(settings, model_config(), db=db)
    await manager.start()
    try:
        state = await manager.create_session("shared")
        sid = state.session.id
        await _link(db, sid, "s1", {"shell": "none"})
        await share_tools.refresh(manager, state)
        blocked = manager.blocked_tools_for(state)
        # A link from before the setting, commands off: every file tool stays, as it did.
        assert not ({"Write", "Edit", "Read", "AppendFile"} & blocked)

        await db.execute("UPDATE session_shares SET policy = ? WHERE id = 's1'", (json.dumps({"shell": "none", "files": "read"}),))
        await share_tools.refresh(manager, state)
        blocked = manager.blocked_tools_for(state)
        assert {"Write", "Edit", "AppendFile", "FinalizeFile", "Exec"} <= blocked
        assert not ({"Read", "Find", "Search", "DocView", "ImageView"} & blocked)
        decision = manager.policy_gate(sid, "r").decide("Write", {"path": "a.txt", "content": "x"})
        assert decision.action == "deny" and decision.rule == share_tools.RULE
        assert "changes no files" in (decision.told or "")

        await db.execute("UPDATE session_shares SET policy = ? WHERE id = 's1'", (json.dumps({"files": "none"}),))
        await share_tools.refresh(manager, state)
        blocked = manager.blocked_tools_for(state)
        assert {"Read", "Find", "Search", "DocView", "ImageView", "Write", "Edit"} <= blocked
        assert "Exec" not in blocked  # commands are the other setting's
        told = manager.policy_gate(sid, "r").decide("Read", {"path": "a.txt"}).told or ""
        assert "neither reads nor changes" in told

        # A turn already running hears of a tightened link at once, and the strictest link wins.
        other = await manager.create_session("other")
        await _link(db, other.session.id, "s2", {})
        await _link(db, other.session.id, "s3", {"files": "read"})
        await share_tools.refresh(manager, other)
        assert "Write" in manager.blocked_tools_for(other) and "Read" not in manager.blocked_tools_for(other)
        share_tools.mark_reach(manager, other.session.id, {"files": "none"}, "container")
        assert manager.policy_gate(other.session.id, "r").decide("Read", {"path": "a"}).action == "deny"
    finally:
        await manager.close()


async def test_the_visitor_s_files_tab_obeys_the_link_s_files_setting(rig: Rig) -> None:  # noqa: F811
    sid = await rig.session()
    app, door = rig.clients()
    async with app, door:
        made = {}
        for reach in ("all", "read", "none"):
            body = {"expires_hours": 1, "policy": {"files": reach}}
            made[reach] = (await app.post(f"/api/sessions/{sid}/live-shares", headers={"x-daedalus-token": "tok"}, json=body)).json()
        assert made["read"]["policy"] == {"files": "read"} and made["all"]["policy"] == {}
        options = (await app.get(f"/api/sessions/{sid}/live-shares/options", headers={"x-daedalus-token": "tok"})).json()
        assert options["files"] == ["all", "read", "none"]

        def upload(v: str):  # noqa: ANN202
            return door.post(f"{v}/api/sessions/{sid}/files/upload", files={"files": ("a.txt", b"x")}, data={"path": ""})

        for reach, listing, sent in (("all", True, True), ("read", True, False), ("none", False, False)):
            v = f"/v/{token_of(made[reach])}"
            listed = await door.get(f"{v}/api/sessions/{sid}/files")
            assert (listed.status_code != 403) is listing, (reach, listed.status_code)
            uploaded = await upload(v)
            assert (uploaded.status_code != 403) is sent, (reach, uploaded.status_code)
            if not listing:
                assert (await door.get(f"{v}/api/sessions/{sid}/download", params={"path": "a.txt"})).status_code == 403
                assert (await door.get(f"{v}/api/sessions/{sid}/files/search", params={"q": "a"})).status_code == 403
            # The tab's other changes to the folder are its hands exactly as an upload is, under either address.
            for route, body in (("mkdir", {"path": f"made-{reach}"}), ("create", {"path": f"made-{reach}.txt"}),
                                ("rename", {"from": "nope", "to": "x"}), ("copy", {"from": "nope", "to": "x"}),
                                ("delete", {"paths": ["nope"]}), ("restore", {"ids": ["0" * 32]})):
                for prefix in ("", "/folders/f-anything"):
                    changed = await door.post(f"{v}/api/sessions/{sid}{prefix}/files/{route}", json=body)
                    assert "not a route this link opens" not in changed.text, (route, prefix)
                    refused = changed.status_code == 403 and "does not open the conversation's files" in changed.text
                    assert refused is not sent, (reach, prefix, route, changed.status_code, changed.text)
            if sent:
                assert (await door.post(f"{v}/api/sessions/{sid}/files/mkdir", json={"path": "made"})).json() == {"path": "made"}
            # The visitor's page is told, so it draws the tab the link leaves.
            assert (await door.get(f"{v}/api/share")).json()["limits"]["files"] == reach


def test_terminals_kept_to_the_container_carry_no_host_terminal_s_events_to_the_visitor() -> None:
    def event(kind: str, terminal: str, **payload: Any) -> AppEvent:
        return AppEvent(seq=1, type=kind, at="t", payload=payload, session_id="s", terminal_id=terminal)

    keep = visitor_keeps("container", {"boxed"})
    assert keep(event("terminal.title", "boxed", title="build"))
    assert not keep(event("terminal.title", "host-1", title="vim ~/.ssh/config"))
    assert not keep(event("terminal.command", "host-1", command="cat ~/.ssh/id"))
    assert not keep(event("terminal.cwd", "host-1", cwd="/somewhere/private"))
    # One made after the stream opened: a container terminal joins, a host one never does.
    assert keep(event("terminal.created", "boxed-2", env="container", owner_kind="session", owner_id="s", title="", cwd="", profile="shell", sandbox=True))
    assert keep(event("terminal.cwd", "boxed-2", cwd="/workspace"))
    assert not keep(event("terminal.created", "host-2", env="host", owner_kind="session", owner_id="s", title="", cwd="", profile="shell", sandbox=False))
    assert not keep(event("terminal.cwd", "host-2", cwd="/somewhere"))
    assert keep(event("session.status", "", status="idle"))


async def test_a_visitor_s_voice_note_is_heard_by_what_the_link_can_count(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    from daedalus.extensions import api as api_module
    from daedalus.speech.service import CLOUD, Transcriber

    chain = [Transcriber(CLOUD)]
    heard: list[bool] = []

    async def transcribe(speech: Any, config: Any, manager: Any, path: Any, *, local_only: bool = False) -> str:
        heard.append(local_only)
        return "hello"

    monkeypatch.setattr(api_module, "note_transcribers", lambda speech, config: list(chain))
    monkeypatch.setattr(api_module, "recogniser_available", lambda speech, config: True)
    monkeypatch.setattr(api_module, "transcribe_recording", transcribe)
    rig.app.speech = None
    sid = await rig.session()
    app, door = rig.clients()
    owner = {"x-daedalus-token": "tok"}
    async with app, door:
        strict = (await app.post(f"/api/sessions/{sid}/live-shares", headers=owner, json={"policy": {"budget_usd": 5, "allow_unpriced": False}})).json()
        old = (await app.post(f"/api/sessions/{sid}/live-shares", headers=owner, json={"policy": {"budget_usd": 5}})).json()
        note = {"audio": ("note.webm", b"\x1a\x45\xdf\xa3")}
        # Only the endpoint, whose price nobody knows: a link that counts dollars refuses the note.
        refused = await door.post(f"/v/{token_of(strict)}/api/sessions/{sid}/transcribe", files=note)
        assert refused.status_code == 403 and refused.json()["detail"]["code"] == "unpriced"
        assert heard == []
        # A local model beside it: heard there, for nothing.
        chain.append(Transcriber("local", "small"))
        assert (await door.post(f"/v/{token_of(strict)}/api/sessions/{sid}/transcribe", files=note)).status_code == 200
        # A link from before the setting lets it run as it did, and so does the operator's own composer.
        assert (await door.post(f"/v/{token_of(old)}/api/sessions/{sid}/transcribe", files=note)).status_code == 200
        assert (await app.post(f"/api/sessions/{sid}/transcribe", headers=owner, files=note)).status_code == 200
        assert heard == [True, False, False]
        # A spent link hears nothing more, and sends no message with files either.
        await rig.app.db.execute("UPDATE session_shares SET spent_usd = 6 WHERE id = ?", (strict["id"],))
        assert (await door.post(f"/v/{token_of(strict)}/api/sessions/{sid}/transcribe", files=note)).status_code == 402
        assert (await door.post(f"/v/{token_of(strict)}/api/sessions/{sid}/upload", data={"text": "hi"})).status_code == 402


async def test_the_visitor_s_account_chip_offers_only_the_accounts_the_link_allows(rig: Rig) -> None:  # noqa: F811
    from daedalus.config import ModelPresetConfig, ProviderConfig, keyproxy_base

    config = rig.manager.config
    config.providers["plan"] = ProviderConfig(name="Plan", base_url=keyproxy_base() + "/claude/v1")
    config.presets["on-plan"] = ModelPresetConfig(provider="plan", model="m")
    accounts = rig.manager.subscription_accounts
    work, home, spare = [await accounts.add("claude", name) for name in ("Work", "Home", "Spare")]
    sid = await rig.session()
    app, door = rig.clients()
    async with app, door:
        made = (await app.post(f"/api/sessions/{sid}/live-shares", headers={"x-daedalus-token": "tok"}, json={})).json()
        # Written as the window writes it for "this model, on Work or Home": the value runs on Work.
        policy = {"roles": {"main": {"preset": "on-plan", "effort": "", "account": work.id, "allowed": [
            {"preset": "on-plan", "accounts": [work.id, home.id], "efforts": []}]}}}
        await rig.app.db.execute("UPDATE session_shares SET policy = ? WHERE id = ?", (json.dumps(policy), made["id"]))
        answer = (await door.get(f"/v/{token_of(made)}/api/subscription-accounts", params={"usage": "false"})).json()
        [row] = answer["upstreams"]
        assert row["upstream"] == "claude" and row["follow"] is False
        assert [account["id"] for account in row["accounts"]] == [work.id, home.id]
        assert spare.id not in json.dumps(answer) and "email" not in json.dumps(answer)
        # The operator's own listing is untouched by any of this.
        assert (await app.get("/api/subscription-accounts", headers={"x-daedalus-token": "tok"})).status_code != 404


async def test_calls_side_by_side_cannot_all_cross_the_limit_together(db: Database) -> None:
    from types import SimpleNamespace

    from protocore.contracts.llm import LLMObservabilityContext, LLMProviderError, LLMRequest
    from protocore.contracts.types import Message, MessageRole, Session, TextBlock

    from daedalus.host import share_spend
    from daedalus.host.inference_admission import HostInferenceAdmission
    from daedalus.stores.sqlite import SqliteSessionStore

    await SqliteSessionStore(db).create(Session(id="sess", tenant_id="t", title="x"))
    await _link(db, "sess", "s9", {"budget_usd": 1.0}, spent_usd=0.9)
    admission = HostInferenceAdmission.__new__(HostInferenceAdmission)
    admission.manager = SimpleNamespace(db=db, config=SimpleNamespace(providers={}), link_of=lambda sid: "s9")  # type: ignore[assignment]
    # $3 in and $15 out per million tokens, as a dear metered model is priced; 8 192 output tokens at most.
    endpoint = SimpleNamespace(id="metered", kind="openai", plan_for=lambda model: False, pricing_for=lambda model: SimpleNamespace(input=3.0, output=15.0))
    request = LLMRequest(model="m", messages=[Message(role=MessageRole.user, content_blocks=[TextBlock(text="x" * 4000)])], max_tokens=8192,
                         observability=LLMObservabilityContext(session_id="leader"))
    usd, _ = await share_spend.bound(db, admission.manager.config, endpoint, request)
    assert 0.12 < usd < 0.13  # 8 192 × $15/M = $0.123, plus about a thousand tokens of input
    admitted = refused = 0
    for _helper in range(5):
        # The leader and four helpers ask at once, $0.10 short of the limit; nothing has been counted yet.
        try:
            await admission._refuse_spent_link(endpoint, request)
            admitted += 1
        except LLMProviderError as exc:
            assert "under way" in str(exc)
            refused += 1
    # Before, all five went: up to 5 × $0.123 = $0.62 past a $0.10 remainder. Now one goes, and the link can
    # pass its limit by at most that one call's bound.
    assert (admitted, refused) == (1, 4)
    share_spend.release(admission.manager, "s9")
    await admission._refuse_spent_link(endpoint, request)
    share_spend.release(admission.manager, "s9")
    assert share_spend.held(admission.manager, "s9") == (0.0, 0.0)


async def test_the_password_form_learns_of_a_running_wait_before_another_try(rig: Rig) -> None:  # noqa: F811
    from daedalus.extensions import session_share

    mine = await rig.session()
    link = await rig.shares.create(mine, password="right")
    _app, door = rig.clients()
    async with door:
        v = f"/v/{token_of(link)}"
        assert (await door.get(f"{v}/api/share/unlock")).json() == {"retry_after": 0}
        for n in range(session_share.FREE_TRIES):
            await door.post(f"{v}/api/share/unlock", json={"password": f"guess{n}"})
        # As a reopened page (or a page after the host restarted) asks it: the wait is told, no try is spent.
        rig.app.extensions[session_share.EXTENSION_KEY] = session_share.SessionShares(rig.app)
        waited = (await door.get(f"{v}/api/share/unlock")).json()["retry_after"]
        assert waited > 0
        assert (await door.get(f"{v}/api/share/unlock")).json()["retry_after"] <= waited
        # Nothing else opens for the asking.
        assert (await door.get(f"{v}/api/sessions/{mine}")).status_code == 401
