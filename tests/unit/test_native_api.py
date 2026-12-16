"""Native mode over HTTP: the clients' status, the client-or-direct choice, the relay's door, and the
key proxy's closed route.

The status is asked of the clients' own commands and never of their login folders; the tool routes
answer only the relay that holds the chat's token; and a vendor that runs natively has no direct
route at the key proxy, which then leaves its login alone.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import yaml
from aiohttp.test_utils import TestClient, TestServer

from daedalus.config import PolicyRuleConfig, Settings
from daedalus.extensions import api_native
from daedalus.extensions.api import build_app
from daedalus.host.session_runner import SessionManager
from daedalus.native.contract import NativeApproval, TextDelta, TurnEnded
from daedalus.native.runner import INSTALL_PATTERNS
from daedalus.stores.database import Database
from daedalus.tools.shell import CLIENT_LOGIN_FOLDERS
from tests.unit.test_native_runner import native_manager, settled, until

KEYPROXY_DIR = Path(__file__).resolve().parents[2] / "deploy" / "keyproxy"
if str(KEYPROXY_DIR) not in sys.path:
    sys.path.insert(0, str(KEYPROXY_DIR))


def _load(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, KEYPROXY_DIR / f"{name}.py")
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    sys.modules[name] = module
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


proxy = _load("proxy")

OPERATOR = {"x-daedalus-token": "tok"}
AGY_MODELS = "Fetching available models...\nmodel-one-high\tModel One (High)\nmodel-one-low\tModel One (Low)\n"


class Clients:
    """The three clients as their own commands answer, and every command the status ran."""

    def __init__(self, *, installed: tuple[str, ...] = ("claude", "codex", "agy"), signed_in: bool = True) -> None:
        self.installed = installed
        self.signed_in = signed_in
        self.ran: list[list[str]] = []

    def executable(self, vendor: str, settings: Any) -> str | None:
        return f"/clients/{vendor}" if vendor in self.installed else None

    async def probe(self, argv: list[str]) -> tuple[int, str]:
        self.ran.append(argv)
        vendor, command = argv[0].rsplit("/", 1)[1], argv[1:]
        if command == ["--version"]:
            return 0, {"claude": "2.1.345 (Claude Code)\n", "codex": "codex-cli 0.167.0\n", "agy": "1.5.25\n"}[vendor]
        if (vendor, command) == ("claude", ["auth", "status"]):
            return 0, json.dumps({"loggedIn": self.signed_in, "email": "someone@example.com"})
        if (vendor, command) == ("codex", ["login", "status"]):
            return (0, "Logged in using ChatGPT\n") if self.signed_in else (1, "Not logged in\n")
        if (vendor, command) == ("agy", ["models"]):
            return (0, AGY_MODELS) if self.signed_in else (1, "Sign in first\n")
        raise AssertionError(f"the status ran a command it has no business running: {argv}")


def client_of(settings: Settings, db: Database, manager: SessionManager, monkeypatch: pytest.MonkeyPatch, clients: Clients | None = None) -> httpx.AsyncClient:
    clients = clients or Clients()
    monkeypatch.setattr(api_native, "executable", clients.executable)
    monkeypatch.setattr(api_native, "run_probe", clients.probe)
    saved: list[Any] = []

    async def save_config(config: Any) -> None:
        saved.append(config)
        app.config = config
        manager.reload_config(config)

    app = SimpleNamespace(settings=settings, config=manager.config, db=db, manager=manager, front=None, extensions={}, guard=None,
                          create_session=manager.create_session, save_config=save_config, saved=saved)
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=build_app(app, "tok")), base_url="http://test")  # type: ignore[arg-type]
    client.app = app  # type: ignore[attr-defined]
    return client


# -- the status -----------------------------------------------------------------------------------


async def test_the_status_is_what_the_clients_say_of_themselves_and_reads_no_login(
    settings: Settings, db: Database, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    # A home whose login files cannot be opened: a status that tried would fail on them.
    home = tmp_path / "home"
    for folder, name in ((".claude", ".credentials.json"), (".codex", "auth.json"), (".gemini/antigravity-cli", "credentials.json")):
        (home / folder).mkdir(parents=True)
        (home / folder / name).write_text("{}")
        (home / folder / name).chmod(0)
    monkeypatch.setenv("HOME", str(home))
    opened: list[str] = []
    real_open = Path.open

    def watched(self: Path, *args: Any, **kwargs: Any) -> Any:
        opened.append(str(self))
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", watched)
    manager, _ = await native_manager(settings, db, [])
    clients = Clients()
    try:
        async with client_of(settings, db, manager, monkeypatch, clients) as client:
            assert (await client.get("/api/native/status")).status_code == 401
            answer = await client.get("/api/native/status", headers=OPERATOR)
            assert answer.status_code == 200, answer.text
            vendors = answer.json()["vendors"]
            assert set(vendors) == {"claude", "codex", "agy"}
            assert vendors["claude"]["installed"] is True and vendors["claude"]["version"] == "2.1.345" and vendors["claude"]["logged_in"] is True
            assert vendors["codex"]["version"] == "0.167.0" and vendors["codex"]["logged_in"] is True and vendors["codex"]["login_hint"] == ""
            assert vendors["agy"]["version"] == "1.5.25" and vendors["agy"]["logged_in"] is True
            # The operator's presets until a client has run and reported its own list, the seed where there are none.
            assert [m["id"] for m in vendors["claude"]["models"]] == ["model-a", "model-b"] and "high" in vendors["claude"]["models"][0]["efforts"]
            # Never the ids ``agy models`` prints: a session is offered other ones, without the level.
            assert [m["id"] for m in vendors["agy"]["models"]][:3] == ["gemini-4-hydrogen", "gemini-4-carbon", "gemini-4-neon"] and vendors["agy"]["models"][0]["efforts"] == ["low", "medium", "high"]
            # A client's own empty list of efforts is kept: the model takes none, not the vendor's guess.
            manager.native.models["agy"] = [{"id": "model-one", "label": "Model One", "efforts": []}, {"id": "model-two", "label": "Model Two", "efforts": ["low", "high"]}]
            again = (await client.get("/api/native/status", headers=OPERATOR)).json()["vendors"]
            assert again["agy"]["models"] == [{"id": "model-one", "label": "Model One", "efforts": []}, {"id": "model-two", "label": "Model Two", "efforts": ["low", "high"]}]
            assert vendors["claude"]["mode"] == "native" and vendors["claude"]["direct_allowed"] is True
            assert vendors["agy"]["mode"] == "native" and vendors["agy"]["direct_allowed"] is False
            # The account the client named in its answer goes no further than the one field read from it.
            assert "someone@example.com" not in answer.text
            # A second look within the minute starts no process; asking for a fresh one does.
            ran = len(clients.ran)
            await client.get("/api/native/status", headers=OPERATOR)
            assert len(clients.ran) == ran
            await client.get("/api/native/status?refresh=true", headers=OPERATOR)
            assert len(clients.ran) == 2 * ran
        assert sorted(tuple(argv[1:]) for argv in clients.ran[:ran]) == sorted([("--version",)] * 3 + [("auth", "status"), ("login", "status"), ("models",)])
        assert not [path for path in opened if str(home) in path]
    finally:
        await manager.close()


async def test_a_client_that_is_missing_or_signed_out_says_how_to_put_that_right(settings: Settings, db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    manager, _ = await native_manager(settings, db, [])
    clients = Clients(installed=("claude", "codex"), signed_in=False)
    try:
        async with client_of(settings, db, manager, monkeypatch, clients) as client:
            vendors = (await client.get("/api/native/status", headers=OPERATOR)).json()["vendors"]
            assert vendors["agy"] == {**vendors["agy"], "installed": False, "version": "", "logged_in": False}
            assert "install" in vendors["agy"]["login_hint"] and vendors["agy"]["models"]
            assert vendors["claude"]["installed"] is True and vendors["claude"]["logged_in"] is False and vendors["claude"]["login_hint"] == "claude auth login"
            assert vendors["codex"]["logged_in"] is False and vendors["codex"]["login_hint"] == "codex login"
        assert not [argv for argv in clients.ran if "agy" in argv[0]]
    finally:
        await manager.close()


async def test_a_client_that_will_not_answer_is_unknown_until_its_first_turn() -> None:
    async def silent(argv: list[str]) -> tuple[int, str]:
        return -1, ""

    read = await api_native.read_client("codex", "/clients/codex", silent)
    assert read["installed"] is True and read["logged_in"] is None and read["version"] == "" and read["login_hint"] == "codex login"
    assert api_native.parse_version("codex-cli 0.167.0-beta.2\n") == "0.167.0-beta.2" and api_native.parse_version("nothing") == ""


# -- the choice -----------------------------------------------------------------------------------


async def test_the_direct_route_takes_an_acknowledged_risk_and_antigravity_has_none(settings: Settings, db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    manager, _ = await native_manager(settings, db, [])
    try:
        async with client_of(settings, db, manager, monkeypatch) as client:
            put = lambda body: client.put("/api/native/mode", json=body, headers=OPERATOR)  # noqa: E731
            assert (await client.put("/api/native/mode", json={"vendor": "claude", "mode": "native"})).status_code == 401
            refused = await put({"vendor": "claude", "mode": "direct"})
            assert refused.status_code == 400 and "acknowledge_risk" in refused.json()["detail"]
            assert (await put({"vendor": "claude", "mode": "direct", "acknowledge_risk": False})).status_code == 400
            assert (await put({"vendor": "agy", "mode": "direct", "acknowledge_risk": True})).status_code == 400
            assert (await put({"vendor": "agy", "mode": "native"})).status_code == 400
            assert (await put({"vendor": "grok", "mode": "native"})).status_code == 400
            assert (await put({"vendor": "claude", "mode": "sideways"})).status_code == 422
            assert await manager.native.mode("claude") == "native"

            done = await put({"vendor": "claude", "mode": "direct", "acknowledge_risk": True})
            assert done.status_code == 200 and done.json() == {"vendor": "claude", "mode": "direct", "stopped_sessions": []}
            row = await db.fetchone("SELECT mode, acknowledged_at FROM native_modes WHERE vendor = 'claude'")
            assert row["mode"] == "direct" and row["acknowledged_at"]
            vendors = (await client.get("/api/native/status", headers=OPERATOR)).json()["vendors"]
            assert vendors["claude"]["mode"] == "direct" and vendors["codex"]["mode"] == "native"

            assert (await put({"vendor": "claude", "mode": "native"})).status_code == 200
            row = await db.fetchone("SELECT mode, acknowledged_at FROM native_modes WHERE vendor = 'claude'")
            assert row["mode"] == "native" and row["acknowledged_at"] is None
    finally:
        await manager.close()


async def test_switching_to_the_direct_route_stops_the_vendors_native_sessions(settings: Settings, db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    held = NativeApproval("p1", "exec", "Bash", "wait", detail={"command": "echo hold-the-turn"})
    manager, opened = await native_manager(settings, db, [[[TextDelta("b", "Working"), held, TurnEnded()]], [[TextDelta("b", "Hi."), TurnEnded()]]])
    try:
        manager.config.policy.rules = [PolicyRuleConfig(id="ask.hold", tool="Exec", pattern="hold-the-turn", action="ask")]
        running = await manager.create_session("running")
        await manager.submit(running.session.id, "start")
        await until(lambda: bool(running.metadata.get("policy_pending")), "the approval card")
        idle = await manager.create_session("idle")
        await manager.submit(idle.session.id, "hello")
        await settled(manager, idle.session.id)
        assert set(manager.native.clients) == {running.session.id, idle.session.id}
        async with client_of(settings, db, manager, monkeypatch) as client:
            done = await client.put("/api/native/mode", json={"vendor": "claude", "mode": "direct", "acknowledge_risk": True}, headers=OPERATOR)
            assert sorted(done.json()["stopped_sessions"]) == sorted([running.session.id, idle.session.id])
        await settled(manager, running.session.id)
        assert manager.native.clients == {} and manager.native.tokens == {}
        assert ("cancel", None) in opened[0].calls and ("close", None) in opened[0].calls and ("close", None) in opened[1].calls
        run = await db.fetchone("SELECT status FROM runs WHERE session_id = ? ORDER BY created_at DESC LIMIT 1", (running.session.id,))
        assert run["status"] == "cancelled"
    finally:
        await manager.close()


async def test_a_chat_put_on_a_model_the_client_offers_writes_its_preset(settings: Settings, db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    """The picker offers what a client reports, as ``native-<vendor>.<model>``; no configuration lists those ahead of time."""
    manager, opened = await native_manager(settings, db, [[[TextDelta("b", "Hi."), TurnEnded()]]])
    try:
        del manager.config.providers["native-codex"]
        manager.config.presets = {key: preset for key, preset in manager.config.presets.items() if preset.provider != "native-codex"}
        state = await manager.create_session("native")
        session_id = state.session.id
        # With nobody to save the configuration the id is as unknown as any other.
        with pytest.raises(ValueError, match="no such model preset"):
            await manager.set_model(session_id, preset="native-codex.gpt-6-luna")
        async with client_of(settings, db, manager, monkeypatch) as client:
            manager.native.save_config = client.app.save_config  # type: ignore[attr-defined]
            manager.native.models["codex"] = [{"id": "model-new", "label": "Model New"}]
            await manager.set_model(session_id, preset="native-codex.model-new")
            config = client.app.saved[-1]  # type: ignore[attr-defined]
            assert config.providers["native-codex"].kind == "native" and config.providers["native-codex"].billing == "subscription"
            preset = config.presets["native-codex.model-new"]
            assert (preset.provider, preset.model, preset.label) == ("native-codex", "model-new", "Model New (Codex)")
            # One that is a preset already is only chosen, and a name that is no native model is refused as ever.
            await manager.set_model(session_id, preset="native-claude.model-b")
            assert len(client.app.saved) == 1  # type: ignore[attr-defined]
            for unknown in ("native-grok.model", "native-codex", "deepseek.nothing"):
                with pytest.raises(ValueError, match="no such model preset"):
                    await manager.set_model(session_id, preset=unknown)
        await manager.set_model(session_id, preset="native-codex.model-new")
        await manager.submit(session_id, "hello")
        await settled(manager, session_id)
        assert opened[0].vendor == "codex" and opened[0].started is not None and opened[0].started.model == "model-new"
    finally:
        await manager.close()


# -- the relay's door -----------------------------------------------------------------------------


async def test_the_tool_routes_answer_only_the_chats_own_relay(settings: Settings, db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    manager, opened = await native_manager(settings, db, [[[TextDelta("b", "Hi."), TurnEnded()]], [[TextDelta("b", "Hi."), TurnEnded()]]])
    try:
        state = await manager.create_session("native")
        other = await manager.create_session("other")
        for chat in (state, other):
            await manager.submit(chat.session.id, "hello")
            await settled(manager, chat.session.id)
        session_id = state.session.id
        started = opened[0].started
        assert started is not None and started.env["DAEDALUS_NATIVE_SESSION"] == session_id and started.env["DAEDALUS_NATIVE_URL"].startswith("http://")
        token = {"x-native-token": started.env["DAEDALUS_NATIVE_TOKEN"]}
        async with client_of(settings, db, manager, monkeypatch) as client:
            listing = f"/api/native/sessions/{session_id}/tools/list"
            assert (await client.post(listing)).status_code == 401
            assert (await client.post(listing, headers={"x-native-token": "wrong"})).status_code == 401
            # Neither the operator's token nor another chat's opens it, and a chat with no client is no different.
            assert (await client.post(listing, headers=OPERATOR)).status_code == 401
            assert (await client.post(listing, headers={"x-native-token": manager.native.tokens[other.session.id]})).status_code == 401
            assert (await client.post("/api/native/sessions/nobody/tools/list", headers=token)).status_code == 401

            listed = await client.post(listing, headers=token)
            assert listed.status_code == 200
            tools = {tool["name"]: tool for tool in listed.json()["tools"]}
            assert "NotesList" in tools and "Exec" not in tools and set(tools["NoteWrite"]) == {"name", "description", "input_schema"}
            assert tools["NoteWrite"]["input_schema"]["type"] == "object"

            calling = f"/api/native/sessions/{session_id}/tools/call"
            assert (await client.post(calling, json={"call_id": "c1", "name": "NotesList", "arguments": {}})).status_code == 401
            written = await client.post(calling, json={"call_id": "c1", "name": "NoteWrite", "arguments": {"title": "over http", "body": "x"}}, headers=token)
            assert written.status_code == 200 and written.json()["is_error"] is False
            answer = (await client.post(calling, json={"call_id": "c2", "name": "NotesList", "arguments": {}}, headers=token)).json()
            assert answer["is_error"] is False and "over http" in answer["content"][0]["text"] and answer["content"][0]["type"] == "text"
            unknown = (await client.post(calling, json={"call_id": "c3", "name": "Exec", "arguments": {"command": "id"}}, headers=token)).json()
            assert unknown["is_error"] is True

            # The token is the client's: it stops opening anything when the client is closed.
            await manager.native.close(session_id)
            assert (await client.post(listing, headers=token)).status_code == 401
    finally:
        await manager.close()


async def test_a_call_over_the_relay_holds_while_its_approval_is_pending(settings: Settings, db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    manager, opened = await native_manager(settings, db, [[[TextDelta("b", "Hi."), TurnEnded()]]])
    try:
        state = await manager.create_session("native")
        session_id = state.session.id
        await manager.submit(session_id, "hello")
        await settled(manager, session_id)
        manager.config.policy.rules = [PolicyRuleConfig(id="ask.notes", tool="NoteWrite", pattern="held-note", action="ask")]
        token = {"x-native-token": manager.native.tokens[session_id]}
        async with client_of(settings, db, manager, monkeypatch) as client:
            call = asyncio.create_task(client.post(
                f"/api/native/sessions/{session_id}/tools/call", headers=token,
                json={"call_id": "c1", "name": "NoteWrite", "arguments": {"title": "held-note", "body": "x"}},
            ))
            await until(lambda: bool(state.metadata.get("policy_pending")), "the approval card")
            await asyncio.sleep(0.05)
            assert not call.done()
            await manager.grant(session_id, next(iter(state.metadata["policy_pending"])), via="app")
            answer = await asyncio.wait_for(call, 10)
            assert answer.status_code == 200 and answer.json()["is_error"] is False
    finally:
        await manager.close()


# -- the key proxy --------------------------------------------------------------------------------


class Untouchable:
    """A login the proxy must not so much as look at while its vendor runs natively."""

    path = Path("/nonexistent/login.json")

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"the key proxy touched a native vendor's login ({name})")


def proxy_database(path: Path, *, table: bool = True, direct: tuple[str, ...] = ()) -> None:
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE kv (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("CREATE TABLE usage_events (at TEXT, cost_usd REAL)")
    if table:
        conn.execute("CREATE TABLE native_modes (vendor TEXT PRIMARY KEY, mode TEXT NOT NULL, acknowledged_at TEXT, updated_at TEXT NOT NULL)")
        for vendor in direct:
            conn.execute("INSERT INTO native_modes VALUES (?, 'direct', 'now', 'now')", (vendor,))
    conn.commit()
    conn.close()


async def proxy_client(monkeypatch: pytest.MonkeyPatch, database: Path, seen: list[httpx.Request]) -> TestClient:
    def upstream(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(404)

    monkeypatch.setattr(proxy, "BUDGET_DB", database)
    monkeypatch.setattr(proxy, "_native_cache", (0.0, frozenset()))
    app = proxy.make_app()
    await app["client"].aclose()
    app["client"] = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    return TestClient(TestServer(app))


async def test_the_key_proxy_refuses_the_direct_route_of_a_vendor_that_runs_natively(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    database = tmp_path / "daedalus.sqlite"
    proxy_database(database)
    assert proxy.native_vendors.__doc__ and not proxy._native_cache[1]
    monkeypatch.setattr(proxy, "CLAUDE_AUTH", Untouchable())
    monkeypatch.setattr(proxy, "CODEX_AUTH", Untouchable())
    real_login = proxy.login_auth
    monkeypatch.setattr(proxy, "login_auth", lambda upstream, account="": Untouchable() if upstream in ("claude", "codex") else real_login(upstream, account))
    seen: list[httpx.Request] = []
    async with await proxy_client(monkeypatch, database, seen) as client:
        for route in ("/claude/v1/chat/completions", "/codex/v1/chat/completions", "/claude/v1/messages", "/codex/v1/models"):
            answer = await client.post(route, json={"model": "m", "messages": [{"role": "user", "content": "hi"}]})
            body = await answer.json()
            assert answer.status == 409 and body["error"]["type"] == "runs_natively" and "runs natively" in body["error"]["message"], route
        assert (await client.get("/claude/v1/models")).status == 409
        # Its quota is not asked for either: asking signs a request with the login.
        usage = await (await client.get("/subscriptions/usage")).json()
        assert usage["claude"] == {"provider": "claude", "logged_in": False, "native": True}
        assert usage["codex"] == {"provider": "codex", "logged_in": False, "native": True}
    assert not [request for request in seen if "anthropic" in str(request.url) or "chatgpt" in str(request.url) or "openai" in str(request.url)]


async def test_the_key_proxy_serves_a_vendor_the_operator_moved_to_the_direct_route(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    database = tmp_path / "daedalus.sqlite"
    proxy_database(database, direct=("claude",))
    seen: list[httpx.Request] = []
    async with await proxy_client(monkeypatch, database, seen):
        assert proxy.native_vendors() == frozenset({"codex"})
    # An agent older than native mode, and a proxy with no agent's database at all: every route as it was.
    older = tmp_path / "older.sqlite"
    proxy_database(older, table=False)
    for path in (older, tmp_path / "absent.sqlite"):
        monkeypatch.setattr(proxy, "BUDGET_DB", path)
        monkeypatch.setattr(proxy, "_native_cache", (0.0, frozenset()))
        assert proxy.native_vendors() == frozenset()


async def test_the_operators_choice_is_what_the_key_proxy_reads(settings: Settings, db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    manager, _ = await native_manager(settings, db, [])
    try:
        monkeypatch.setattr(proxy, "BUDGET_DB", settings.db_path)
        fresh = lambda: monkeypatch.setattr(proxy, "_native_cache", (0.0, frozenset()))  # noqa: E731
        fresh()
        assert proxy.native_vendors() == frozenset({"claude", "codex"})
        async with client_of(settings, db, manager, monkeypatch) as client:
            await client.put("/api/native/mode", json={"vendor": "codex", "mode": "direct", "acknowledge_risk": True}, headers=OPERATOR)
            # Within the proxy's few seconds of memory the old answer stands; after them the new one does.
            assert proxy.native_vendors() == frozenset({"claude", "codex"})
            fresh()
            assert proxy.native_vendors() == frozenset({"claude"})
            await client.put("/api/native/mode", json={"vendor": "codex", "mode": "native"}, headers=OPERATOR)
            fresh()
            assert proxy.native_vendors() == frozenset({"claude", "codex"})
    finally:
        await manager.close()


# -- the stack ------------------------------------------------------------------------------------


def test_the_stack_mounts_the_logins_for_the_clients_and_the_clients_read_only() -> None:
    compose = yaml.safe_load((Path(__file__).resolve().parents[2] / "deploy" / "compose.yaml").read_text())
    mounts = {}
    for volume in compose["services"]["daedalus"]["volumes"]:
        # From the right: a source may hold a colon of its own (``${NAME:-default}``).
        head, _, last = volume.rpartition(":")
        mode = [last] if last in ("ro", "rw") else []
        source, _, target = head.rpartition(":") if mode else (head, ":", last)
        mounts[target] = (source, mode)
    home = "${DAEDALUS_HARNESS_HOME:-~}"
    # A client refreshes its own token, so its login folder is writable; each is one the sandbox covers.
    # It is mounted at the server's own path (the clients' settings name files by absolute path), which
    # the host is told as DAEDALUS_NATIVE_HOME.
    server_home = "${DAEDALUS_HARNESS_HOME:-${HOME}}"
    volumes = compose["services"]["daedalus"]["volumes"]
    for folder in CLIENT_LOGIN_FOLDERS:
        assert f"{server_home}/{folder}:{server_home}/{folder}" in volumes
    assert compose["services"]["daedalus"]["environment"]["DAEDALUS_NATIVE_HOME"] == server_home
    installs = {target: source for target, (source, mode) in mounts.items() if target.startswith("/opt/native/") and mode == ["ro"]}
    assert installs == {"/opt/native/claude": f"{home}/.local/share/claude", "/opt/native/node": f"{home}/.nvm/versions/node", "/opt/native/bin": f"{home}/.local/bin"}
    assert compose["services"]["daedalus"]["environment"]["DAEDALUS_CLIENTS_DIR"] == "/opt/native"
    # The place the lookup globs under is the place the stack mounts them at.
    assert str(Settings.model_fields["daedalus_clients_dir"].default) == "/opt/native"
    assert {pattern.split("/")[0] for patterns in INSTALL_PATTERNS.values() for pattern in patterns[1::2]} == {"claude", "node", "bin"}
