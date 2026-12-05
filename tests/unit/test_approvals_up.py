"""Every request a helper makes reaches the conversation the operator looks at, and is answered there.

A helper's request is kept where it was made and answered there, which is right for the grant and was
wrong for the operator: the leader's screen drew its card from the leader's own transcript, so a
subagent's refusal, a quick agent's ask for the operator's Chrome or its hand-over was announced with
nowhere to answer it. The leader's detail now lists every open request of it and of everything under
it, with who owns it (where the answer goes) and who asked; these tests run the real host with a
scripted model and answer each request the way the leader's screen does.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import tempfile
from collections.abc import AsyncIterator, Iterable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from protocore.contracts.llm import LLMRequest
from protocore.contracts.tools import ToolContext

from daedalus.browser.model import Owner
from daedalus.browser.service import Browsers
from daedalus.config import PolicyRuleConfig, Settings
from daedalus.extensions import subagents as subagents_module
from daedalus.extensions.api import build_app
from daedalus.extensions.subagents import Subagents
from daedalus.host import escalation
from daedalus.host.events import AppEvent, EventFilter
from daedalus.host.session_runner import SessionManager
from daedalus.stores.database import Database
from daedalus.tools.browser import _caller
from tests.support.fake_browserd import Element, FakeBrowserd
from tests.support.models import model_config
from tests.unit.test_browser_service import wait_until
from tests.unit.test_quick_agent_operator_wait import _app, _async, _close, _runtime, service_agent
from tests.unit.test_session_runner import ScriptedProvider

REFUSED = {"tool": "Exec", "args": {"command": "echo approved-once"}}
TOKEN = {"x-daedalus-token": "tok"}


class Scripts(ScriptedProvider):
    """The scripted model, answering a session named in ``of`` from a list of its own; the rest share ``script``.

    Every session of the rig calls the one model, and a helper's report wakes the session above it. That
    turn took the steps written for the helper: the middle of three, woken by the bottom's report, made
    the retried call itself, was refused it, and took the bottom's last line, so the bottom's retry never
    came and the test waited out its 30 seconds."""

    def __init__(self) -> None:
        super().__init__([])
        self.of: dict[str, list[dict[str, Any]]] = {}

    def next_step(self, request: LLMRequest) -> dict[str, Any]:
        session = request.observability.session_id if request.observability is not None else None
        steps = self.of.get(session or "", self.script)
        return steps.pop(0) if steps else {"text": "nothing left"}


class Host:
    """A real manager with the subagents extension installed, its API, and the escalated events it sent."""

    def __init__(self, manager: SessionManager, subs: Subagents, client: httpx.AsyncClient, tasks: list[asyncio.Task[None]]) -> None:
        self.manager = manager
        self.subs = subs
        self.client = client
        self.tasks = tasks
        self.up: list[AppEvent] = []

    async def waiting(self, session_id: str) -> list[dict[str, Any]]:
        """What the leader's screen is told waits on the operator: a fresh read of its detail."""
        response = await self.client.get(f"/api/sessions/{session_id}?tail=1", headers=TOKEN)
        assert response.status_code == 200, response.text
        return list(response.json()["waiting"])

    async def answer(self, request: dict[str, Any], how: str) -> httpx.Response:
        """Answer a request as the leader's screen does: at the session that owns it."""
        owner = request["owner"]["session_id"]
        response = await self.client.post(f"/api/sessions/{owner}/policy/{how}", json={"key": request["key"]}, headers=TOKEN)
        assert response.status_code == 200, response.text
        return response

    def ups(self, root: str) -> list[dict[str, Any]]:
        return [e.payload for e in self.up if e.session_id == root]


@pytest.fixture
async def host(settings: Settings, db: Database) -> AsyncIterator[tuple[Host, Scripts]]:
    provider = Scripts()
    manager = SessionManager(settings, model_config(), db=db)
    await manager.start()
    manager.providers.rungs_for = lambda config, preset_id=None: [(provider, "scripted-model")]  # type: ignore[method-assign]
    # An operator rule makes a harmless command a question, so an allowed retry runs and touches nothing.
    manager.config.policy.rules = [PolicyRuleConfig(id="ask.echo", tool="Exec", pattern="approved-once", action="ask")]
    app = SimpleNamespace(settings=settings, config=manager.config, db=db, manager=manager, front=None, extensions={}, guard=None, create_session=manager.create_session)
    tasks = await subagents_module.install(app)  # type: ignore[arg-type]
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=build_app(app, "tok")), base_url="http://test")  # type: ignore[arg-type]
    made = Host(manager, app.extensions["subagents"], client, tasks)

    async def seen(event: AppEvent) -> None:
        made.up.append(event)

    tasks.append(manager.bus.on(EventFilter(types=("approvals.changed",)), seen, name="test-approvals-up"))
    try:
        yield made, provider
    finally:
        await client.aclose()
        for task in tasks:
            task.cancel()
        await manager.close()


async def _settled(manager: SessionManager, session_id: str) -> None:
    async def idle() -> bool:
        state = await manager.get_state(session_id)
        return state is None or (not state.running and state.pending is None)

    await wait_until(idle, True, timeout=30)


async def _until_waiting(host: Host, root: str, n: int) -> list[dict[str, Any]]:
    async def listed() -> int:
        return len(await host.waiting(root))

    await wait_until(listed, n, timeout=30)
    return await host.waiting(root)


async def _ran(db: Database, session_id: str) -> bool:
    """Whether the session's last call of the refused command went through.

    Read from the timing log, which outlives the helper: one that finishes is deleted, and its
    transcript with it, as soon as its report is out, so a wait on the transcript could miss the
    result between two looks."""
    rows = await db.fetchall("SELECT ok FROM tool_calls WHERE session_id = ? AND name = 'Exec' ORDER BY seq", (session_id,))
    return bool(rows) and rows[-1]["ok"] == 1


async def _reports(manager: SessionManager, leader_id: str, name: str) -> list[str]:
    """The reports a helper sent the session above it, in order."""
    return ["".join(getattr(b, "text", "") or "" for b in m.content_blocks)
            for m in await manager.transcript(leader_id) if m.metadata.get("daedalus.origin") == f"subagent:{name}"]


async def test_a_subagents_refused_call_is_listed_on_its_leader_and_allowed_from_there(host: tuple[Host, Scripts], db: Database) -> None:
    rig, provider = host
    manager = rig.manager
    leader = await manager.create_session("Quarterly report")
    lid = leader.session.id
    provider.of[lid] = []
    provider.script[:] = [REFUSED, {"text": "waiting for the operator"}]
    started = await rig.subs.spawn(leader_id=lid, task="publish the report", name="publisher", wait=False)
    cid = started["session_id"]
    waiting = await _until_waiting(rig, lid, 1)
    request = waiting[0]
    assert request["owner"] == {"session_id": cid, "name": "publisher", "kind": "subagent"}
    assert request["asker"] == request["owner"] and request["type"] == "policy" and request["tool"] == "Exec"
    assert "approved-once" in request["text"] and request["key"] and request["at"]
    # The leader's screen heard of it at once, by an event of its own; the helper's names the helper.
    await wait_until(lambda: _async(any(p["change"] == "pending" and p["owner_session_id"] == cid for p in rig.ups(lid))), True)
    # Ended on a request only the operator answers, the helper is not done: removing it lost the request.
    await _settled(manager, cid)
    await _settled(manager, lid)
    assert await manager.get_state(cid) is not None
    # The leader's list says it waits on the operator while only its helper does.
    row = next(r for r in await manager.list_sessions() if r["id"] == lid)
    assert row["status"] == "waiting" and row["helpers_waiting"] == 1
    provider.script[:] = [REFUSED, {"text": "published"}]
    await rig.answer(request, "grant")
    # The grant woke the helper, not the leader, and its retry went through once.
    await wait_until(lambda: _ran(db, cid), True, timeout=30)
    assert await rig.waiting(lid) == []
    await wait_until(lambda: _async(any(p["change"] == "resolved" for p in rig.ups(lid))), True)


async def test_a_subagents_request_refused_from_the_leaders_screen_closes_everywhere(host: tuple[Host, Scripts], db: Database) -> None:
    rig, provider = host
    manager = rig.manager
    leader = await manager.create_session("lead")
    lid = leader.session.id
    provider.of[lid] = []
    provider.script[:] = [REFUSED, {"text": "waiting"}]
    cid = (await rig.subs.spawn(leader_id=lid, task="publish", name="pub", wait=False))["session_id"]
    request = (await _until_waiting(rig, lid, 1))[0]
    await rig.answer(request, "refuse")
    assert await rig.waiting(lid) == []
    rows = await db.fetchall("SELECT session_id, payload_json FROM app_events WHERE type = 'permission.resolved'")
    resolved = [(r["session_id"], json.loads(r["payload_json"])) for r in rows]
    assert any(sid == cid and p["request_id"] == request["key"] and p["decision"] == "deny" for sid, p in resolved)


async def test_a_helpers_request_is_announced_as_its_leaders_conversation(host: tuple[Host, Scripts], db: Database) -> None:
    rig, provider = host
    manager = rig.manager
    leader = await manager.create_session("Quarterly report")
    lid = leader.session.id
    provider.of[lid] = []
    provider.script[:] = [REFUSED, {"text": "waiting"}]
    cid = (await rig.subs.spawn(leader_id=lid, task="publish", name="publisher", wait=False))["session_id"]
    await _until_waiting(rig, lid, 1)
    row = await db.fetchone("SELECT session_id, payload_json FROM app_events WHERE type = 'permission.pending' ORDER BY seq DESC LIMIT 1")
    payload = json.loads(row["payload_json"])
    # Still the helper's request (its buttons answer the helper), told as the leader's conversation.
    assert row["session_id"] == cid and payload["request_ref"].startswith(f"policy:{cid}:")
    assert payload["title"] == "Quarterly report · publisher" and payload["root_session_id"] == lid
    assert payload["asker"] == {"session_id": cid, "name": "publisher", "kind": "subagent"}


async def test_a_child_of_a_child_reaches_the_top(host: tuple[Host, Scripts], db: Database) -> None:
    rig, provider = host
    manager = rig.manager
    leader = await manager.create_session("lead")
    lid = leader.session.id
    # Kept, as a subagent of a subagent is made by hand (the extension lets a subagent start none): the
    # bottom's first report wakes it, and a finished helper is deleted, the chain with it.
    middle = await manager.create_session("[sub] planner", metadata={"subagent_of": lid, "subagent_name": "planner", "unattended": True, "subagent_keep": True})
    bottom = await manager.create_session("[sub] runner", metadata={"subagent_of": middle.session.id, "subagent_name": "runner", "unattended": True})
    bid = bottom.session.id
    assert await escalation.root_of(manager, bid) == lid
    provider.of[bid] = [REFUSED, {"text": "waiting"}]
    await manager.submit(bid, "run it", as_answer=False, origin=f"subagent-task:{middle.session.id}")
    request = (await _until_waiting(rig, lid, 1))[0]
    assert request["owner"] == {"session_id": bid, "name": "runner", "kind": "subagent"}
    # The middle one lists it too, being above it; the top is where the operator is.
    assert [r["key"] for r in await rig.waiting(middle.session.id)] == [request["key"]]
    await wait_until(lambda: _async(any(p["owner_session_id"] == bid for p in rig.ups(lid))), True)
    await _settled(manager, bid)
    provider.of[bid] += [REFUSED, {"text": "ran"}]
    await rig.answer(request, "grant")
    await wait_until(lambda: _ran(db, bid), True, timeout=30)
    assert await rig.waiting(lid) == []
    # The middle one heard first that its helper waits on the operator, then what the retried run did.

    async def reported() -> int:
        return len(await _reports(manager, middle.session.id, "runner"))

    await wait_until(reported, 2, timeout=30)
    first, last = await _reports(manager, middle.session.id, "runner")
    assert "waits for the operator's answer" in first and last.endswith("ran"), (first, last)


async def test_an_allow_given_while_the_helpers_run_settles_resumes_it(host: tuple[Host, Scripts], db: Database) -> None:
    """The run is over, its snapshot is still being taken, and the operator presses Allow.

    The helper's report went out behind the snapshot and read the request as it was by then, answered:
    the helper was reported finished and deleted, and the run the Allow started died on the deleted
    session ("FOREIGN KEY constraint failed"), so the grant was lost. The snapshot is held here until the
    Allow has closed the request, which is the order a slow snapshot or a quick operator gives."""
    rig, provider = host
    manager = rig.manager
    leader = await manager.create_session("lead")
    lid = leader.session.id
    provider.of[lid] = []
    provider.script[:] = [REFUSED, {"text": "waiting"}]
    held = asyncio.Event()
    holding: list[str] = []
    checkpoint = manager.checkpoint

    async def slow(state: Any, *, kind: str, **rest: Any) -> str | None:
        if kind == "after" and state.metadata.get("subagent_of") == lid and not holding:
            holding.append(state.session.id)
            await held.wait()
        return await checkpoint(state, kind=kind, **rest)

    manager.checkpoint = slow  # type: ignore[method-assign]
    cid = (await rig.subs.spawn(leader_id=lid, task="publish", name="pub", wait=False))["session_id"]
    request = (await _until_waiting(rig, lid, 1))[0]
    await wait_until(lambda: _async(holding == [cid]), True)
    provider.script[:] = [REFUSED, {"text": "published"}]
    # The Allow starts the next run, which waits for the snapshot, so it is answered beside it.
    answering = asyncio.create_task(rig.answer(request, "grant"))
    await wait_until(lambda: _async(not (manager.live_state(cid).metadata.get("policy_pending"))), True)  # type: ignore[union-attr]
    held.set()
    await asyncio.wait_for(answering, 30)
    await wait_until(lambda: _ran(db, cid), True, timeout=30)

    async def reported() -> int:
        return len(await _reports(manager, lid, "pub"))

    await wait_until(reported, 2, timeout=30)
    first, last = await _reports(manager, lid, "pub")
    assert "waits for the operator's answer" in first and "published" in last, (first, last)


async def test_an_allow_given_during_the_helpers_last_model_call_resumes_it(host: tuple[Host, Scripts], db: Database) -> None:
    """The request is on the screen at once, and the helper is still writing its last words: Allow.

    The grant closed the request and steered "repeat the call" into a run that was no longer reading;
    the run ended with nothing open, so the helper was reported finished and deleted while the Allow
    waited in its queue, and the allowed call never ran. Input waiting for a helper means it is not done."""
    rig, provider = host
    manager = rig.manager
    leader = await manager.create_session("lead")
    lid = leader.session.id
    provider.of[lid] = []
    provider.script[:] = [REFUSED, {"text": "waiting"}]
    writing = asyncio.Event()
    held = asyncio.Event()
    stream = provider.stream_with_tools

    async def last_words_held(request: LLMRequest) -> AsyncIterator[Any]:
        if provider.script[:1] == [{"text": "waiting"}]:
            writing.set()
            await held.wait()
        async for delta in stream(request):
            yield delta

    provider.stream_with_tools = last_words_held  # type: ignore[method-assign]
    cid = (await rig.subs.spawn(leader_id=lid, task="publish", name="pub", wait=False))["session_id"]
    request = (await _until_waiting(rig, lid, 1))[0]
    await asyncio.wait_for(writing.wait(), 30)
    provider.script[:] = [{"text": "waiting"}, REFUSED, {"text": "published"}]
    await rig.answer(request, "grant")
    held.set()
    await wait_until(lambda: _ran(db, cid), True, timeout=30)

    async def reported() -> int:
        return len(await _reports(manager, lid, "pub"))

    # One report, from the run the Allow started: the run it cut short had not finished the work.
    await wait_until(reported, 1, timeout=30)
    assert "published" in (await _reports(manager, lid, "pub"))[0]


async def test_a_subagents_standing_grant_stays_the_subagents(host: tuple[Host, Scripts]) -> None:
    rig, provider = host
    manager = rig.manager
    leader = await manager.create_session("lead")
    lid = leader.session.id
    provider.of[lid] = []
    provider.script[:] = [REFUSED, {"text": "waiting"}]
    cid = (await rig.subs.spawn(leader_id=lid, task="publish", name="pub", wait=False))["session_id"]
    request = (await _until_waiting(rig, lid, 1))[0]
    assert request.get("similar"), request
    await _settled(manager, cid)
    provider.script[:] = [REFUSED, {"text": "done"}]
    await rig.answer(request, "grant-similar")
    # Given on the helper's request, it widens the helper alone: the leader and its other helpers ask as before.
    assert (await manager.get_state(cid)).metadata.get("policy_similar")  # type: ignore[union-attr]
    assert not (await manager.get_state(lid)).metadata.get("policy_similar")  # type: ignore[union-attr]
    assert await rig.waiting(lid) == []


# -- a quick agent: what it waits for in the browser, on its leader's screen -----------------------


@pytest.fixture
def base() -> Iterable[Path]:
    path = Path(tempfile.mkdtemp(prefix="bd-"))
    yield path
    shutil.rmtree(path, ignore_errors=True)


@pytest.fixture
async def shop(base: Path) -> AsyncIterator[FakeBrowserd]:
    fake = await FakeBrowserd(base / "b").start()
    fake.page("https://shop.test/", title="Shop", heading="Shop", elements={"e1": Element("e1", "button", "Pay", goes_to="https://shop.test/paid")})
    yield fake
    await fake.stop()


async def test_a_quick_agents_chrome_ask_is_listed_on_its_leader_with_who_asked_and_until_when(settings: Settings, db: Database, base: Path, shop: FakeBrowserd, monkeypatch: pytest.MonkeyPatch) -> None:
    app, tasks = await _app(settings, db, base, _runtime())
    try:
        manager: SessionManager = app.manager
        service: Browsers = app.extensions["browser"]
        leader = await manager.create_session("lead")
        lid = leader.session.id
        helper = await manager.create_session("[quick] pay the bill", metadata={"subagent_of": lid, "quick_agent": {"call": "c1"}, "subagent_task": "pay the bill at the bank"})
        cid = helper.session.id
        monkeypatch.setattr(service, "user_offered", lambda: True)
        monkeypatch.setattr(service, "user_connection", lambda: (True, "Work", ""))

        async def switch(session_id: str, env: str, *, consent: bool) -> dict[str, Any]:
            return {}

        monkeypatch.setattr(service, "switch_conversation", switch)

        async def wake(owner: Owner, text: str, *, only_if_running: bool = False) -> None:
            return None

        service.wake = wake
        tool = manager.tools.get("BrowserAskOperatorChrome")
        assert tool is not None
        call = asyncio.create_task(tool.invoke(ToolContext(tenant_id="t", run_id="r", session_id=cid), {"reason": "the bank is signed in there"}))
        await wait_until(lambda: _async(bool(service.operator_waits_of(cid))), True)
        waiting = await escalation.waiting(manager, lid)
        assert len(waiting) == 1
        request = waiting[0]
        # On the leader's card, where its yes switches the leader's conversation; asked by the helper.
        assert request["type"] == "chrome" and request["owner"]["session_id"] == lid
        assert request["asker"] == {"session_id": cid, "name": "pay the bill at the bank", "kind": "quick"}
        assert request["chrome"] == {"name": "Work", "reason": "the bank is signed in there"} and request["until"]
        await manager.grant(lid, request["key"], via="app")
        result = await asyncio.wait_for(call, 5)
        assert not result.is_error
        assert await escalation.waiting(manager, lid) == []
    finally:
        await _close(app, tasks)


async def test_a_quick_agents_hand_over_is_listed_on_its_leader(settings: Settings, db: Database, base: Path, shop: FakeBrowserd) -> None:
    app, tasks = await _app(settings, db, base, _runtime())
    try:
        manager: SessionManager = app.manager
        service: Browsers = app.extensions["browser"]
        leader = await manager.create_session("lead")
        lid = leader.session.id
        helper = await manager.create_session("[quick] t", metadata={"subagent_of": lid, "quick_agent": {"call": "c1"}, "subagent_task": "pay"})
        cid = helper.session.id
        caller = _caller(ToolContext(tenant_id="t", run_id="r", session_id=cid))
        assert caller is not None and caller.waits is not None
        agent = service_agent(app)
        await service.open(caller.owner, url="https://shop.test/", actor=f"agent:{cid}")
        call = asyncio.create_task(agent.handoff(caller, reason="captcha", what="solve the CAPTCHA on shop.test"))
        await wait_until(lambda: _async(bool(service.operator_waits_of(cid))), True)
        waiting = await escalation.waiting(manager, lid)
        assert len(waiting) == 1
        request = waiting[0]
        assert request["type"] == "browser" and request["tool"] == "captcha" and request["group_id"]
        assert request["owner"]["session_id"] == lid and request["asker"]["session_id"] == cid and request["until"]
        await service.control(request["group_id"], "agent", note="done")
        await asyncio.wait_for(call, 10)
        assert await escalation.waiting(manager, lid) == []
    finally:
        await _close(app, tasks)
