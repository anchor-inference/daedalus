"""A session that runs in the operator's terminal, mirrored into the app.

The terminal here is the other end of the relay's socket, held in memory, so every message is exactly
what a client sends; the app is the real API. What is checked is what the operator would see: the words,
the steps and the diff in the transcript, an approval that opens and closes wherever it is answered, one
conversation however often the link, the terminal or this server goes away, and nothing of this server's
own ever run in it.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from daedalus.config import Settings
from daedalus.extensions import remote as remote_extension
from daedalus.extensions import remote_relay
from daedalus.extensions.api import build_app
from daedalus.host.session_runner import SessionManager
from daedalus.remote.mirror import MirrorDesk, request_key
from daedalus.remote.relay import DeviceHub, RemoteDevice
from daedalus.stores.database import Database
from tests.support.models import model_config
from tests.support.waiting import until

OPERATOR = {"x-daedalus-token": "tok"}


class Terminal:
    """A client's end of one connection: it opens a mirror, sends records, and answers what the app asks."""

    def __init__(self, hub: DeviceHub, device_id: str, *, client: str = "proc-1", exec_: bool = False) -> None:
        self.hub, self.device_id, self.client, self.exec = hub, device_id, client, exec_
        self.inward: asyncio.Queue[str | None] = asyncio.Queue()
        self.told: list[dict[str, Any]] = []
        self.asked: list[tuple[str, dict[str, Any]]] = []
        self.answers: dict[str, Any] = {}
        """What the next request of a method is answered with: a result, or ``(code, message)`` to refuse."""
        self.waiting: dict[str, asyncio.Future[Any]] = {}
        self.welcome: dict[str, Any] | None = None
        self.closed: int | None = None
        self.serving: asyncio.Task[None] | None = None
        self.next_id = 0
        self.stream = ""
        self.session_id = ""
        self.sent = 0

    # the relay's socket
    async def receive(self) -> str | None:
        return await self.inward.get()

    async def send_text(self, text: str) -> None:
        message = json.loads(text)
        if message.get("method") == "device.welcome":
            self.welcome = message["params"]
        elif "method" in message and "id" in message:
            self.asked.append((message["method"], message["params"]))
            answer = self.answers.get(message["method"], {})
            body = {"error": {"code": answer[0], "message": answer[1]}} if isinstance(answer, tuple) else {"result": answer}
            self.inward.put_nowait(json.dumps({"jsonrpc": "2.0", "id": message["id"], **body}))
        elif "method" in message:
            self.told.append(message)
        elif (future := self.waiting.pop(str(message["id"]), None)) is not None:
            future.set_result(message)

    async def close(self, code: int, reason: str = "") -> None:
        self.closed = self.closed or code
        self.inward.put_nowait(None)

    # the client
    async def connect(self) -> Terminal:
        hello = {"protocol": 1, "client": self.client, "os": "linux", "capabilities": {"exec": self.exec, "mirror": True}}
        self.inward.put_nowait(json.dumps({"jsonrpc": "2.0", "method": "device.hello", "params": hello}))
        self.serving = asyncio.create_task(self.hub.serve(self, device=RemoteDevice(self.device_id, "laptop")))
        await until(lambda: self.welcome is not None)
        return self

    async def drop(self) -> None:
        self.inward.put_nowait(None)
        assert self.serving is not None
        await self.serving

    async def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self.next_id += 1
        future = self.waiting[f"c{self.next_id}"] = asyncio.get_running_loop().create_future()
        self.inward.put_nowait(json.dumps({"jsonrpc": "2.0", "id": f"c{self.next_id}", "method": method, "params": params}))
        return await asyncio.wait_for(future, 20)

    async def open(self, stream: str = "s1", *, session: str = "s-local", segments: list[str] | None = None, expect: str = "", **more: Any) -> dict[str, Any]:
        params = {"client_session": session, "stream": stream, "title": "Fix the parser", "cwd": "/home/you/project", "segments": segments or [], **more}
        if expect:
            params["session_id"] = expect
        answer = await self.request("mirror.open", params)
        if "result" in answer:
            self.session_id = answer["result"]["session_id"]
            if answer["result"].get("after") is None:
                self.sent = 0
            self.stream = stream
        return answer

    def tell(self, method: str, **params: Any) -> None:
        self.inward.put_nowait(json.dumps({"jsonrpc": "2.0", "method": method, "params": {"session_id": self.session_id, **params}}))

    async def records(self, *records: dict[str, Any], past: bool = False) -> None:
        first, self.sent = self.sent + 1, self.sent + len(records)
        self.tell("mirror.records", stream=self.stream, first=first, past=past, records=list(records))
        await until(lambda: any(m["method"] == "mirror.ack" and m["params"]["seq"] >= self.sent and m["params"]["stream"] == self.stream for m in self.told), "the records to be taken")

    async def state(self, desk: MirrorDesk, **fields: Any) -> None:
        self.tell("mirror.state", title="Fix the parser", model="m1", model_label="Model One", effort="high", **fields)
        await self.request("mirror.nothing", {})  # answered after the state, which came before it


@dataclass
class Rig:
    manager: SessionManager
    app: Any
    client: httpx.AsyncClient
    events: list[Any] = field(default_factory=list)
    published: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    @property
    def hub(self) -> DeviceHub:
        return self.app.extensions["remote_relay"]

    @property
    def desk(self) -> MirrorDesk:
        return self.app.extensions["mirrors"]

    async def pair(self, name: str = "laptop") -> tuple[str, str]:
        started = (await self.client.post("/api/cli/pair/start", json={"name": name, "hostname": name, "os": "linux"})).json()
        await self.client.post(f"/api/cli/pair/{started['user_code']}/approve", headers=OPERATOR)
        await self.app.db.execute("UPDATE cli_pairings SET polled_at = NULL")
        polled = (await self.client.post("/api/cli/pair/poll", json={"device_code": started["device_code"]})).json()
        return polled["device"]["id"], polled["token"]

    async def view(self, session_id: str) -> dict[str, Any]:
        answer = await self.client.get(f"/api/sessions/{session_id}", headers=OPERATOR)
        assert answer.status_code == 200, answer.text
        return answer.json()

    async def post(self, path: str, body: dict[str, Any] | None = None) -> httpx.Response:
        return await self.client.post(path, headers=OPERATOR, json=body or {})


async def make(settings: Settings, db: Database) -> tuple[Rig, list[asyncio.Task[None]]]:
    configured = settings.model_copy(update={"native": False, "miniapp_public_url": "https://daedalus.example.org/app/"})
    manager = SessionManager(configured, model_config(), db=db)
    await manager.start()
    app = SimpleNamespace(settings=configured, config=manager.config, db=db, manager=manager, front=None, extensions={}, guard=None, create_session=manager.create_session, extension_failures={})
    tasks = [*await remote_extension.install(app), *await remote_relay.install(app)]  # type: ignore[arg-type]
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=build_app(app, "tok")), base_url="http://test")  # type: ignore[arg-type]
    built = Rig(manager, app, client)

    async def sink(session_id: str, event: Any) -> None:
        built.events.append(event)

    manager.add_sink(sink)
    publish = manager.bus.publish

    async def heard(name: str, payload: dict[str, Any], **ids: Any) -> Any:
        built.published.append((name, payload))
        return await publish(name, payload, **ids)

    manager.bus.publish = heard  # type: ignore[method-assign]
    return built, tasks


async def unmake(rig: Rig, tasks: list[asyncio.Task[None]]) -> None:
    for task in tasks:
        task.cancel()
    await rig.hub.close_all()
    await until(lambda: not rig.hub.links, "the links to be gone")
    await rig.client.aclose()
    await rig.manager.close()


@pytest.fixture
async def rig(settings: Settings, db: Database) -> AsyncIterator[Rig]:
    built, tasks = await make(settings, db)
    yield built
    await unmake(built, tasks)


def user(ident: str, text: str, origin: str = "terminal", **more: Any) -> dict[str, Any]:
    return {"kind": "user", "id": ident, "text": text, "origin": origin, **more}


def said(ident: str, text: str, thinking: bool = False) -> dict[str, Any]:
    return {"kind": "text", "id": ident, "text": text, "thinking": thinking}


STARTED = {"kind": "turn", "state": "started"}
ENDED = {"kind": "turn", "state": "ended", "outcome": "completed"}


def mark(key: str) -> dict[str, Any]:
    return {"kind": "mark", "key": key}


def words(view: dict[str, Any]) -> list[tuple[str, str]]:
    return [(m["role"], m["text"]) for m in view["messages"] if m["text"] and m["role"] != "system"]


async def connected(rig: Rig) -> Terminal:
    device_id, _token = await rig.pair()
    terminal = await Terminal(rig.hub, device_id).connect()
    answer = await terminal.open()
    assert answer["result"]["keep"] == 0, answer
    return terminal


# -- the transcript -----------------------------------------------------------------------------------


async def test_the_history_is_uploaded_without_a_run_and_a_live_turn_is_one(rig: Rig) -> None:
    terminal = await connected(rig)
    sid = terminal.session_id
    await terminal.records(
        user("u1", "what does this do", at="2026-12-01T10:00:00Z"), said("t0", "let me see", True),
        {"kind": "tool", "id": "c1", "name": "Read", "input": {"path": "a.py"}}, {"kind": "result", "id": "c1", "output": "x = 1", "length": 5000},
        said("t1", "It sets x."), ENDED, mark("k1"),
        # Stamped to the second, as a history read back from disk is: none of the rows may swallow another.
        user("u2", "thanks", at="2026-12-01T10:00:00Z"), said("t2", "Any time."), ENDED, mark("k2"),
        past=True,
    )
    view = await rig.view(sid)
    assert words(view) == [("user", "what does this do"), ("assistant", "It sets x."), ("user", "thanks"), ("assistant", "Any time.")]
    assert view["messages"][0]["via"] == "terminal" and view["messages"][0]["created_at"].startswith("2026-12-01T10:00:00")
    result = next(m["tool_results"][0] for m in view["messages"] if m["tool_results"])
    assert result["clipped"] and result["length"] == 5000
    assert not await rig.app.db.fetchall("SELECT 1 FROM runs"), "old turns are no runs"
    assert not [name for name, _ in rig.published if name.startswith("run.")]

    await terminal.records(STARTED, user("u3", "now fix it"))
    view = await rig.view(sid)
    assert view["status"] == "running" and words(view)[-1] == ("user", "now fix it")
    terminal.tell("mirror.live", id="t3", thinking=False, offset=0, text="Ла")
    terminal.tell("mirror.live", id="t3", thinking=False, offset=1, text="адно")  # overlaps by one letter
    terminal.tell("mirror.live", id="t3", thinking=False, offset=40, text="lost")  # a piece before it went missing
    await terminal.records(said("t3", "Ладно, правлю."), {"kind": "tool", "id": "c2", "name": "Edit", "input": {"path": "a.py"}},
                           {"kind": "result", "id": "c2", "output": "ok", "diff": "@@ -1 +1 @@\n-x = 1\n+x = 2"},
                           {"kind": "tool", "id": "c3", "name": "Read", "input": {}, "parent": "c2"}, {"kind": "result", "id": "c3", "output": "inner"},
                           said("t4", "Done."), ENDED, mark("k3"))
    streamed = "".join(e.payload["delta"]["text"] for e in rig.events if str(getattr(e, "type", "")) .endswith("content_block_delta"))
    assert streamed == "Ладно, правлю.Done."
    view = await rig.view(sid)
    assert view["status"] == "idle" and words(view)[-2:] == [("assistant", "Ладно, правлю."), ("assistant", "Done.")]
    results = [r for m in view["messages"] for r in m["tool_results"]]
    assert results[-1]["diff"].endswith("+x = 2") and all(r["content"] != "inner" for r in results)
    finished = [payload for name, payload in rig.published if name == "run.finished"]
    assert len(finished) == 1 and finished[0]["summary"] == "Done." and finished[0]["operator_facing"] and not finished[0]["telegram"]
    assert view["remote"]["mirror"] == "online" and view["remote"]["connected"] and view["remote"]["cwd"] == "/home/you/project" and view["kind"] == "remote"


async def test_a_message_read_in_the_middle_of_a_turn_stands_between_the_steps(rig: Rig) -> None:
    terminal = await connected(rig)
    await terminal.records(STARTED, user("u1", "go"), said("a", "First."), mark("k1"), user("u2", "also this", "app"), said("b", "Second."), ENDED, mark("k2"))
    view = await rig.view(terminal.session_id)
    assert words(view) == [("user", "go"), ("assistant", "First."), ("user", "also this"), ("assistant", "Second.")]
    assert view["messages"][2]["client_message_ids"] == ["u2"] and view["messages"][2]["via"] is None
    assert len(await rig.app.db.fetchall("SELECT 1 FROM runs")) == 1


async def test_two_answers_in_a_row_are_two_messages(rig: Rig) -> None:
    terminal = await connected(rig)
    await terminal.records(user("u0", "before"), said("p1", "Old one."), said("p2", "Old two."), mark("k0"), past=True)
    await terminal.records(STARTED, user("u1", "go"), said("t1", "Hm.", thinking=True), said("m1", "One."), said("t2", "So.", thinking=True), said("m2", "Two."), ENDED)
    spoken = [m["text"] for m in (await rig.view(terminal.session_id))["messages"] if m["role"] == "assistant"]
    assert spoken == ["Old one.", "Old two.", "One.", "Two."]


async def test_a_failed_turn_says_why_and_an_interrupted_one_is_not_news(rig: Rig) -> None:
    terminal = await connected(rig)
    await terminal.records(STARTED, user("u1", "go"), {"kind": "turn", "state": "ended", "outcome": "failed", "error": "the key was refused"}, mark("k1"))
    view = await rig.view(terminal.session_id)
    assert view["status"] == "failed" and view["error"] == "the key was refused"
    assert view["messages"][-1]["outcome"]["detail"] == "the key was refused"
    await terminal.records(STARTED, user("u2", "again"), {"kind": "turn", "state": "ended", "outcome": "interrupted"}, mark("k2"),
                           {"kind": "notice", "level": "warning", "text": "The hook was skipped"})
    view = await rig.view(terminal.session_id)
    assert view["status"] == "idle" and view["messages"][-1]["notice"] == {"level": "warning", "text": "The hook was skipped"}


# -- coming and going -----------------------------------------------------------------------------------


async def test_a_dropped_link_goes_on_where_it_stopped_and_nothing_comes_twice(rig: Rig) -> None:
    terminal = await connected(rig)
    sid = terminal.session_id
    await terminal.records(STARTED, user("u1", "go"), said("a", "First."))
    await terminal.drop()
    view = await rig.view(sid)
    assert view["status"] == "running" and not view["remote"]["connected"], "the turn waits for the terminal to come back"
    back = await Terminal(rig.hub, terminal.device_id).connect()
    answer = await back.open("s1", expect=sid)
    assert answer["result"] == {"session_id": sid, "path": f"/app/agents/{sid}", "after": 3}
    back.sent = 1
    await back.records(user("u1", "go"), said("a", "First."), said("b", "Second."), ENDED, mark("k1"))
    assert words(await rig.view(sid)) == [("user", "go"), ("assistant", "First."), ("assistant", "Second.")]


async def test_a_terminal_gone_for_good_leaves_a_readable_conversation_that_takes_no_words(rig: Rig) -> None:
    rig.desk.grace_seconds = 0.01
    terminal = await connected(rig)
    sid = terminal.session_id
    await terminal.state(rig.desk, pending=[{"id": "p1", "kind": "approval", "tool": "Exec", "text": "rm a"}], queue=[{"id": "q1", "text": "later"}])
    await terminal.records(STARTED, user("u1", "go"), said("a", "First."))
    await terminal.drop()
    await until(lambda: not rig.manager._states[sid].running, "the turn to be closed")  # noqa: SLF001
    await until(lambda: not rig.desk.of(sid).queued, "the queue to be emptied")
    view = await rig.view(sid)
    assert view["mirror"]["state"] == "offline" and view["model"] == "Model One" and view["waiting"] == []
    assert ("assistant", "First.") in words(view)
    refused = await rig.post(f"/api/sessions/{sid}/messages", {"text": "hello?", "client_message_id": "m1"})
    assert refused.status_code == 409 and refused.json()["code"] == "mirror_offline"
    assert len(words(await rig.view(sid))) == 2, "and it is not kept for later either"


async def test_another_process_resumes_the_same_conversation_from_the_last_equal_segment(rig: Rig) -> None:
    terminal = await connected(rig)
    sid = terminal.session_id
    await terminal.records(user("u1", "one"), said("a", "1"), ENDED, mark("k1"), user("u2", "two"), said("b", "2"), ENDED, mark("k2"),
                           user("u3", "three"), said("c", "3"), ENDED, mark("k3"), past=True)
    await terminal.request("mirror.close", {"session_id": sid})
    assert not rig.desk.of(sid).online
    await terminal.drop()
    later = await Terminal(rig.hub, terminal.device_id, client="proc-2").connect()
    answer = await later.open("s2", segments=["k1", "k2", "other"])
    assert answer["result"]["session_id"] == sid and answer["result"]["keep"] == 2
    await later.records(user("u3", "three, rewound"), said("d", "3b"), ENDED, mark("other"), past=True)
    assert words(await rig.view(sid)) == [("user", "one"), ("assistant", "1"), ("user", "two"), ("assistant", "2"), ("user", "three, rewound"), ("assistant", "3b")]
    again = await later.open("s3", segments=["k1", "k2", "other"])
    assert again["result"]["keep"] == 3, "what was sent is known by its key the next time"


async def test_this_server_restarts_in_the_middle_of_a_turn(settings: Settings, db: Database) -> None:
    first, tasks = await make(settings, db)
    terminal = await connected(first)
    sid = terminal.session_id
    await terminal.records(user("u1", "one"), said("a", "1"), ENDED, mark("k1"), past=True)
    await terminal.records(STARTED, user("u2", "two"), said("b", "half of it"))
    await unmake(first, tasks)
    second, tasks = await make(settings, db)
    try:
        await second.manager.resume_unfinished()
        assert not second.manager._states.get(sid) or not second.manager._states[sid].running  # noqa: SLF001
        back = await Terminal(second.hub, terminal.device_id).connect()
        answer = await back.open("s1", segments=["k1"], expect=sid)
        assert answer["result"]["keep"] == 1
        await back.records(STARTED, user("u2", "two"), said("b", "half of it"), said("c", "and the rest"), ENDED, mark("k2"))
        assert words(await second.view(sid)) == [("user", "one"), ("assistant", "1"), ("user", "two"), ("assistant", "half of it"), ("assistant", "and the rest")]
    finally:
        await unmake(second, tasks)


async def test_a_second_terminal_takes_the_session_over_and_the_first_is_told(rig: Rig) -> None:
    terminal = await connected(rig)
    other = await Terminal(rig.hub, terminal.device_id, client="proc-2").connect()
    answer = await other.open("s2")
    assert answer["result"]["session_id"] == terminal.session_id
    closed = [m["params"] for m in terminal.told if m["method"] == "mirror.closed"]
    assert closed == [{"session_id": terminal.session_id, "reason": "replaced"}]
    terminal.tell("mirror.records", stream="s1", first=1, past=False, records=[user("u1", "from the old one")])
    await terminal.drop()
    assert words(await rig.view(terminal.session_id)) == [] and rig.desk.of(terminal.session_id).online


async def test_a_conversation_deleted_in_the_app_is_not_brought_back_by_a_reconnect(rig: Rig) -> None:
    terminal = await connected(rig)
    sid = terminal.session_id
    await terminal.records(STARTED, user("u1", "go"))
    assert (await rig.client.delete(f"/api/sessions/{sid}", headers=OPERATOR)).json()["deleted"]
    await until(lambda: any(m["method"] == "mirror.closed" for m in terminal.told))
    assert (await terminal.open("s1", expect=sid))["error"]["code"] == 1001
    assert (await terminal.open("s2"))["result"]["session_id"] != sid, "asked for anew, it is a new one"


async def test_missing_records_close_the_link_rather_than_leave_a_hole(rig: Rig) -> None:
    terminal = await connected(rig)
    terminal.tell("mirror.records", stream="s1", first=5, past=False, records=[user("u5", "where is the rest")])
    await until(lambda: terminal.closed is not None)
    assert terminal.closed == 4400 and words(await rig.view(terminal.session_id)) == []


# -- what the app asks ----------------------------------------------------------------------------------


async def test_the_apps_words_reach_the_terminal_and_settle_when_it_places_them(rig: Rig) -> None:
    terminal = await connected(rig)
    sid = terminal.session_id
    sent = await rig.post(f"/api/sessions/{sid}/messages", {"text": "hello", "client_message_id": "m1", "expected_running": False})
    assert sent.status_code == 200 and sent.json()["receipt"]["status"] == "consumed"
    assert terminal.asked[-1] == ("mirror.send", {"session_id": sid, "text": "hello", "id": "m1", "queue": False, "files": []})
    await terminal.records(STARTED, user("m1", "hello", "app"))
    queued = await rig.post(f"/api/sessions/{sid}/messages", {"text": "and then", "client_message_id": "m2", "follow_up": True})
    assert queued.json()["receipt"]["status"] == "queued" and terminal.asked[-1][1]["queue"] is True
    await terminal.state(rig.desk, queue=[{"id": "m2", "text": "and then"}])
    cards = (await rig.client.get(f"/api/sessions/{sid}/steer", headers=OPERATOR)).json()
    assert [(c["id"], c["text"]) for c in cards] == [("m2", "and then")]
    terminal.answers["mirror.withdraw"] = {"text": "and then"}
    taken = await rig.client.delete(f"/api/sessions/{sid}/steer/m2", headers=OPERATOR)
    assert taken.json()["message"]["text"] == "and then"
    assert (await rig.post(f"/api/sessions/{sid}/stop")).json() == {"stopped": True} and terminal.asked[-1][0] == "mirror.interrupt"


async def test_a_command_of_the_session_is_not_waited_for_as_a_message(rig: Rig) -> None:
    terminal = await connected(rig)
    terminal.answers["mirror.send"] = {"command": True}
    sent = await rig.post(f"/api/sessions/{terminal.session_id}/messages", {"text": "/compact", "client_message_id": "m1"})
    assert sent.json()["command"] is True and sent.json()["receipt"]["status"] == "consumed"


async def test_a_message_taken_back_at_the_keyboard_leaves_the_app_too(rig: Rig) -> None:
    terminal = await connected(rig)
    await terminal.records(STARTED, user("u1", "go"))
    await terminal.state(rig.desk, queue=[{"id": "m2", "text": "and then"}])
    await terminal.state(rig.desk, queue=[])
    await terminal.records(ENDED)
    changes = [e.payload for e in rig.events if str(getattr(e, "type", "")).endswith("steer_changed")]
    assert changes[-1]["withdrawn"] == ["m2"] and changes[-1]["queued"] == []


async def test_an_approval_is_answered_from_either_side_and_the_first_answer_wins(rig: Rig) -> None:
    terminal = await connected(rig)
    sid = terminal.session_id
    await terminal.records(STARTED, user("u1", "go"))
    request = {"id": "perm-1", "kind": "approval", "tool": "Edit", "text": "a.py", "similar": "edits in this folder", "diff": "-a\n+b"}
    await terminal.state(rig.desk, pending=[request])
    key = request_key(sid, "perm-1")
    waiting = (await rig.view(sid))["waiting"]
    assert [(w["key"], w["tool"], w["similar"], w["diff"]) for w in waiting] == [(key, "Edit", "edits in this folder", "-a\n+b")]
    pending = next(payload for name, payload in rig.published if name == "permission.pending")
    assert pending["quick"] is False and pending["risk"] == "elevated", "never answered from a lock screen"
    assert (await rig.client.get(f"/api/sessions/{sid}/policy/similar/{key}", headers=OPERATOR)).json()["similar"]["label"] == "edits in this folder"
    with pytest.raises(RuntimeError):
        await rig.manager.grant(sid, key, via="telegram")

    assert (await rig.post(f"/api/sessions/{sid}/policy/refuse", {"key": key, "feedback": "use the other file"})).status_code == 200
    assert terminal.asked[-1] == ("mirror.decide", {"session_id": sid, "id": "perm-1", "decision": "deny", "feedback": "use the other file"})
    await terminal.state(rig.desk, pending=[], answered=[{"id": "perm-1", "decision": "deny", "via": "app"}])
    resolved = [payload for name, payload in rig.published if name == "permission.resolved"]
    assert resolved == [{"request_id": key, "request_ref": f"policy:{sid}:{key}", "decision": "deny", "via": "app"}]
    late = await rig.post(f"/api/sessions/{sid}/policy/grant", {"key": key})
    assert late.status_code == 409 and late.json()["code"] == "mirror_gone"

    await terminal.state(rig.desk, pending=[{**request, "id": "perm-2"}])
    terminal.answers["mirror.decide"] = (1001, "already answered in the terminal")
    raced = await rig.post(f"/api/sessions/{sid}/policy/grant", {"key": request_key(sid, "perm-2")})
    assert raced.status_code == 409 and raced.json() == {"detail": "already answered in the terminal", "code": "mirror_gone"}
    await terminal.state(rig.desk, pending=[], answered=[{"id": "perm-2", "decision": "allow", "via": "terminal"}])
    assert [p["via"] for name, p in rig.published if name == "permission.resolved"] == ["app", "terminal"]
    assert (await rig.view(sid))["waiting"] == []


async def test_a_question_is_answered_by_its_labels(rig: Rig) -> None:
    terminal = await connected(rig)
    sid = terminal.session_id
    await terminal.records(STARTED, user("u1", "go"))
    item = {"id": "ask-1", "kind": "question", "items": [{"header": "DB", "text": "Which one?", "multi": False, "custom": True, "options": [{"label": "sqlite", "description": "a file"}]}]}
    await terminal.state(rig.desk, pending=[item])
    question = (await rig.view(sid))["pending"]["questions"][0]
    assert question["question"] == "Which one?" and question["options"][0]["label"] == "sqlite" and question["allow_custom"]
    assert (await rig.post(f"/api/sessions/{sid}/answer", {"answers": [{"selected": ["sqlite"], "custom": None}]})).status_code == 200
    assert terminal.asked[-1] == ("mirror.answer", {"session_id": sid, "id": "ask-1", "answers": [{"selected": ["sqlite"], "custom": ""}]})
    await terminal.state(rig.desk, pending=[])
    assert (await rig.view(sid))["pending"] is None


async def test_the_model_the_title_and_the_numbers_are_the_terminals(rig: Rig) -> None:
    terminal = await connected(rig)
    sid = terminal.session_id
    await terminal.state(rig.desk, usage={"input": 1200, "output": 80, "context": 900, "window": 200000, "cost_usd": 0.5}, todos=[{"text": "Parse", "status": "active"}])
    view = await rig.view(sid)
    assert (view["model"], view["context"]["tokens"], view["context"]["window"], view["usage"]["usd"]) == ("Model One", 900, 200000, 0.5)
    assert view["mirror"]["todos"] == [{"text": "Parse", "status": "active"}] and view["mirror"]["effort"] == "high" and view["workspace"] == "/home/you/project"
    row = next(row for row in (await rig.client.get("/api/sessions", headers=OPERATOR)).json()["sessions"] if row["id"] == view["id"])
    assert (row["model"], row["workspace"], row["env"], row["remote"]["mirror"]) == (view["model"], "project", "remote", "online")
    terminal.answers["mirror.models"] = {"models": [{"id": "m2", "label": "Model Two"}], "model": "m1", "effort": "high"}
    assert (await rig.client.get(f"/api/sessions/{sid}/mirror/models", headers=OPERATOR)).json()["models"][0]["label"] == "Model Two"
    await rig.post(f"/api/sessions/{sid}/model", {"model": "m2", "effort": "low"})
    assert terminal.asked[-1] == ("mirror.model", {"session_id": sid, "model": "m2", "effort": "low"})
    await rig.client.patch(f"/api/sessions/{sid}", headers=OPERATOR, json={"title": "Parser"})
    assert terminal.asked[-1][0] == "mirror.rename" and (await rig.view(sid))["title"] == "Parser"


async def test_images_go_both_ways_and_only_to_the_terminal_that_mirrors(rig: Rig) -> None:
    device_id, token = await rig.pair()
    _other, stranger = await rig.pair("desktop")
    terminal = await Terminal(rig.hub, device_id).connect()
    await terminal.open()
    sid = terminal.session_id
    up = await rig.client.post(f"/api/sessions/{sid}/upload", headers=OPERATOR, data={"text": "see", "client_message_id": "m1"}, files={"files": ("shot.png", b"\x89PNG", "image/png")})
    assert up.status_code == 200, up.text
    sent = terminal.asked[-1][1]["files"][0]
    assert sent["name"] == "shot.png" and sent["mime"] == "image/png"
    path = f"/api/cli/mirrors/{sid}/files/{sent['id']}"
    assert (await rig.client.get(path, headers={"authorization": f"Device {token}"})).content == b"\x89PNG"
    assert (await rig.client.get(path, headers={"authorization": f"Device {stranger}"})).status_code == 404
    assert (await rig.client.get(path, headers=OPERATOR)).status_code == 401
    put = await rig.client.put(f"/api/cli/mirrors/{sid}/files/img-from-terminal?name=a.png", headers={"authorization": f"Device {token}"}, content=b"\x89PNG2")
    assert put.status_code == 200
    await terminal.records(STARTED, user("u1", "and this", files=["img-from-terminal"]))
    shown = (await rig.view(sid))["messages"][-1]["attachments"][0]
    assert shown["name"] == "a.png"
    served = await rig.client.get(f"/api/sessions/{sid}/attachments/download", headers=OPERATOR, params={"path": shown["file"]})
    assert served.content == b"\x89PNG2", served.text
    refused = await rig.client.post(f"/api/sessions/{sid}/upload", headers=OPERATOR, data={"text": "x"}, files={"files": ("notes.txt", b"hi", "text/plain")})
    assert refused.status_code == 400


# -- what stays closed ----------------------------------------------------------------------------------


async def test_nothing_of_this_server_acts_in_the_session(rig: Rig) -> None:
    terminal = await connected(rig)
    sid = terminal.session_id
    for method, path in (("POST", "clear"), ("POST", "goal"), ("POST", "loop"), ("POST", "btw"), ("POST", "bypass"), ("POST", "fork"), ("POST", "revert"), ("POST", "share"),
                         ("POST", "live-shares"), ("POST", "command"), ("POST", "policy/grant-server"), ("PUT", "mcp"), ("POST", "something-added-later")):
        answer = await rig.client.request(method, f"/api/sessions/{sid}/{path}", headers=OPERATOR, json={})
        assert (answer.status_code, answer.json().get("code")) == (409, "mirror"), path
    for act in (rig.manager.submit(sid, "a schedule's words", origin="schedule"), rig.manager.compact(sid), rig.manager.answer(sid, [], via="telegram")):
        with pytest.raises(RuntimeError):
            await act
    assert (await rig.client.get(f"/api/sessions/{sid}/suggestion", headers=OPERATOR)).json() == {"text": ""}
    assert (await rig.post(f"/api/sessions/{sid}/messages", {"text": "x"})).status_code == 200
    note = await rig.post(f"/api/sessions/{sid}/notes", {"title": "n", "body": "b"})
    assert note.json().get("code") != "mirror", "notes are the app's own"


async def test_a_device_reaches_only_its_mirror_and_a_mirror_carries_no_tools(rig: Rig) -> None:
    terminal = await connected(rig)
    sid = terminal.session_id
    assert terminal.welcome == {"device_id": terminal.device_id, "contract": 2, "server_version": terminal.welcome["server_version"], "bound": []}  # type: ignore[index]
    _id, token = await rig.pair("desktop")
    device = {"authorization": f"Device {token}"}
    assert (await rig.client.get(f"/api/sessions/{sid}", headers=device)).status_code == 404
    assert (await rig.client.post(f"/api/cli/sessions/{sid}/attach", headers=device)).status_code == 404
    assert sid not in [row["id"] for row in (await rig.client.get("/api/cli/sessions", headers=device)).json()["sessions"]]
    assert (await rig.client.post(f"/api/mirrors/{sid}/messages", headers=device, json={"text": "x"})).status_code == 403
    assert rig.hub.link_of(terminal.device_id) is None, "no tool call has a link to go down"
    thief = await Terminal(rig.hub, _id).connect()
    thief.session_id, thief.stream = sid, "s1"
    thief.tell("mirror.records", stream="s1", first=1, past=True, records=[user("x", "not mine")])
    assert (await thief.request("mirror.close", {"session_id": sid}))["result"] == {}
    assert rig.desk.of(sid).online and words(await rig.view(sid)) == []


async def test_a_mirrored_session_opens_an_installation_without_a_model(rig: Rig) -> None:
    assert (await rig.client.get("/api/onboarding", headers=OPERATOR)).json()["mirrored"] is False
    await connected(rig)
    assert (await rig.client.get("/api/onboarding", headers=OPERATOR)).json()["mirrored"] is True


async def test_hello_is_public_and_says_only_what_it_is(rig: Rig) -> None:
    assert (await rig.client.get("/api/cli/hello")).json() == {"service": "daedalus", "contract": 2}
