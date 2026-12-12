"""Remote access to the whole app: the remote door, the password with the code, and the remote sessions."""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from starlette.responses import PlainTextResponse

from daedalus.config import RuntimeConfig, Settings
from daedalus.extensions.api import SESSION_COOKIE, build_app
from daedalus.extensions.api_proxy import without_cookies
from daedalus.extensions.api_remote_access import EXTENSION_KEY, RemoteDoor
from daedalus.security import app_password, operator_secrets
from daedalus.security.two_factor import code_at, step_of
from daedalus.stores import pairing
from daedalus.stores.database import Database
from daedalus.stores.remote_access import COOKIE, RemoteAccess

TOKEN = "tok"
H = {"X-Daedalus-Token": TOKEN}
PASSWORD = "correct horse battery"


def _app(settings: Settings, db: Database) -> SimpleNamespace:
    settings.native = True
    settings.owner_user_id = 42
    return SimpleNamespace(settings=settings, config=RuntimeConfig(), db=db, manager=SimpleNamespace(), front=None, extensions={}, guard=None)


class Pair:
    """The window's client on the API's own port, and a phone's through the remote door."""

    def __init__(self, app: SimpleNamespace) -> None:
        self.app = app
        api = self.api = build_app(app, TOKEN)  # type: ignore[arg-type]
        self.remote = app.extensions[EXTENSION_KEY]
        # The launcher would say this; a provider is chosen and the app front is known to it.
        self.remote.view = {"app": False, "app_reach": "", "provider": "tailscale"}
        self.local = httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="http://127.0.0.1:8765")
        door = RemoteDoor(api, lambda: self.remote.store)
        self.phone = httpx.AsyncClient(transport=httpx.ASGITransport(app=door), base_url="https://home.example.ts.net:8443",
                                       headers={"X-Forwarded-For": "203.0.113.7", "User-Agent": "Mozilla/5.0 (Phone; Test)"})

    def stranger(self, address: str = "198.51.100.9") -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=self.phone._transport, base_url=str(self.phone.base_url), headers={"X-Forwarded-For": address})  # noqa: SLF001

    async def close(self) -> None:
        await self.local.aclose()
        await self.phone.aclose()


@pytest.fixture
async def pair(settings: Settings, db: Database) -> Any:
    found = Pair(_app(settings, db))
    yield found
    await found.close()


def _code(secret: str, ahead: int = 0) -> str:
    return code_at(secret, step_of(time.time()) + ahead)


def _wrong(secret: str) -> str:
    good = {code_at(secret, step_of(time.time()) + k) for k in (-1, 0, 1, 2)}
    return next(c for c in ("000000", "111111", "222222", "333333") if c not in good)


async def _ready(pair: Pair) -> tuple[str, list[str]]:
    """The password set, two-factor enrolled and remote access on, all from the window."""
    assert (await pair.local.post("/api/remote-access/password", json={"password": PASSWORD}, headers=H)).status_code == 200
    setup = (await pair.local.post("/api/auth/totp/setup", headers=H)).json()
    done = await pair.local.post("/api/auth/totp/enable", json={"code": _code(setup["secret"])}, headers=H)
    assert done.status_code == 200, done.text
    on = await pair.local.put("/api/remote-access", json={"enabled": True}, headers=H)
    assert on.status_code == 200, on.text
    assert on.json()["enabled"] and on.json()["local"]
    return setup["secret"], done.json()["recovery_codes"]


async def _sign_in(pair: Pair, code: str) -> httpx.Response:
    return await pair.phone.post("/api/remote-access/login", json={"password": PASSWORD, "code": code})


async def test_the_door_shows_nothing_while_remote_access_is_off(pair: Pair) -> None:
    for path in ("/app/", "/api/auth/config", "/api/remote-access/login", "/"):
        answer = await pair.phone.get(path)
        assert answer.status_code == 404 and answer.text == "remote access is off"


async def test_switching_on_needs_the_password_two_factor_and_a_provider(pair: Pair) -> None:
    refused = await pair.local.put("/api/remote-access", json={"enabled": True}, headers=H)
    assert refused.status_code == 409 and "password" in refused.json()["detail"]
    short = await pair.local.post("/api/remote-access/password", json={"password": "short"}, headers=H)
    assert short.status_code == 400 and "10 characters" in short.json()["detail"]
    assert (await pair.local.post("/api/remote-access/password", json={"password": PASSWORD}, headers=H)).status_code == 200
    refused = await pair.local.put("/api/remote-access", json={"enabled": True}, headers=H)
    assert refused.status_code == 409 and "two-factor" in refused.json()["detail"]
    setup = (await pair.local.post("/api/auth/totp/setup", headers=H)).json()
    await pair.local.post("/api/auth/totp/enable", json={"code": _code(setup["secret"])}, headers=H)
    pair.remote.view = {"app": False, "provider": ""}
    refused = await pair.local.put("/api/remote-access", json={"enabled": True}, headers=H)
    assert refused.status_code == 409 and "public address" in refused.json()["detail"]
    pair.remote.view = {"app": False, "provider": "cloudflare"}
    refused = await pair.local.put("/api/remote-access", json={"enabled": True, "reach": "tailnet"}, headers=H)
    assert refused.status_code == 409 and "Tailscale" in refused.json()["detail"]
    on = await pair.local.put("/api/remote-access", json={"enabled": True, "reach": "public"}, headers=H)
    assert on.status_code == 200 and on.json()["sees_traffic"] and on.json()["reach"] == "public"


async def test_the_password_and_the_code_sign_a_phone_in(pair: Pair, db: Database) -> None:
    secret, _ = await _ready(pair)
    config = (await pair.phone.get("/api/auth/config")).json()
    assert config["remote"] is True
    assert (await pair.phone.get("/api/remote-access")).status_code == 401
    wrong = await pair.phone.post("/api/remote-access/login", json={"password": "not the password", "code": _code(secret, 1)})
    assert wrong.status_code == 400 and wrong.json()["detail"] == "the password or the code is not right"
    wrong = await _sign_in(pair, _wrong(secret))
    assert wrong.status_code == 400 and wrong.json()["detail"] == "the password or the code is not right"
    signed = await _sign_in(pair, _code(secret, 1))
    assert signed.status_code == 200, signed.text
    header = signed.headers["set-cookie"]
    assert header.startswith(COOKIE + "=") and "Secure" in header and "HttpOnly" in header and "samesite=strict" in header.lower()
    me = (await pair.phone.get("/api/auth/me")).json()
    assert me["via"] == "remote"
    state = (await pair.phone.get("/api/remote-access")).json()
    assert state["local"] is False
    [session] = state["sessions"]
    assert session["current"] and session["address"] == "203.0.113.7" and "Phone" in session["user_agent"]
    # The database keeps the token's digest, never the token.
    token = pair.phone.cookies.get(COOKIE)
    row = await db.fetchone("SELECT token_hash FROM remote_sessions")
    assert token and row is not None and token not in row["token_hash"]
    # The window sees it too, as someone else's.
    [seen] = (await pair.local.get("/api/remote-access", headers=H)).json()["sessions"]
    assert seen["id"] == session["id"] and not seen["current"]


async def test_no_other_credential_counts_through_the_door(pair: Pair, db: Database) -> None:
    await _ready(pair)
    stranger = pair.stranger()
    assert (await stranger.get("/api/remote-access", headers=H)).status_code == 401
    assert (await stranger.get("/api/auth/me", headers={"Authorization": f"tma {TOKEN}"})).status_code == 401
    # The window's own cookie, as the launcher's link hands it out, is good on its port and nowhere else.
    paired = await pair.local.get("/api/auth/pair", params={"code": await pairing.mint(db, for_window=True)})
    window = paired.cookies.get(SESSION_COOKIE)
    assert window
    assert (await pair.local.get("/api/auth/me", headers={"Cookie": f"{SESSION_COOKIE}={window}"})).status_code == 200
    assert (await stranger.get("/api/auth/me", headers={"Cookie": f"{SESSION_COOKIE}={window}"})).status_code == 401
    await stranger.aclose()


async def test_what_changes_the_way_in_stays_on_this_computer(pair: Pair) -> None:
    secret, _ = await _ready(pair)
    assert (await _sign_in(pair, _code(secret, 1))).status_code == 200
    for method, path, body in (
        ("PUT", "/api/remote-access", {"enabled": False}),
        ("POST", "/api/remote-access/password", {"password": "another long password"}),
        ("POST", "/api/auth/totp/disable", {"code": "123456"}),
        ("POST", "/api/auth/totp/setup", None),
        ("PUT", "/api/public-address", {"enabled": False}),
        ("POST", "/api/reveal", {"path": "."}),
        ("POST", "/api/computer/grant", {}),
        ("POST", "/api/auth/sessions/revoke", None),
        ("GET", "/api/auth/pair?code=x", None),
    ):
        answer = await pair.phone.request(method, path, json=body)
        assert answer.status_code == 403 and answer.json()["local_only"], (method, path, answer.text)
    # Pages others wrote live on the services door's origin, not this one.
    for path in ("/s/app/", "/a/x", "/v/x", "/share/x"):
        assert (await pair.phone.get(path)).status_code == 404
    # Reading the settings and ending sessions works from the phone.
    assert (await pair.phone.get("/api/remote-access")).status_code == 200
    assert (await pair.phone.delete("/api/remote-access/sessions")).status_code == 200
    assert (await pair.phone.get("/api/remote-access")).status_code == 401


async def test_switching_off_ends_every_remote_session(pair: Pair) -> None:
    secret, codes = await _ready(pair)
    assert (await _sign_in(pair, _code(secret, 1))).status_code == 200
    assert (await pair.local.put("/api/remote-access", json={"enabled": False}, headers=H)).status_code == 200
    assert (await pair.phone.get("/api/auth/me")).status_code == 404
    assert (await pair.local.put("/api/remote-access", json={"enabled": True}, headers=H)).status_code == 200
    assert (await pair.phone.get("/api/auth/me")).status_code == 401
    # A new password ends them too.
    assert (await _sign_in(pair, codes[0])).status_code == 200
    assert (await pair.phone.get("/api/auth/me")).status_code == 200
    assert (await pair.local.post("/api/remote-access/password", json={"password": "another long password"}, headers=H)).status_code == 200
    assert (await pair.phone.get("/api/auth/me")).status_code == 401


async def test_turning_two_factor_off_turns_remote_access_off(pair: Pair) -> None:
    secret, _ = await _ready(pair)
    off = await pair.local.post("/api/auth/totp/disable", json={"code": _code(secret, 1)}, headers=H)
    assert off.status_code == 200, off.text
    assert not (await pair.local.get("/api/remote-access", headers=H)).json()["enabled"]
    assert (await pair.phone.get("/app/")).status_code == 404


async def test_wrong_passwords_are_counted_per_visitor(pair: Pair) -> None:
    secret, _ = await _ready(pair)
    guesser = pair.stranger("198.51.100.20")
    for _ in range(5):
        assert (await guesser.post("/api/remote-access/login", json={"password": "guess guess guess", "code": "123456"})).status_code == 400
    blocked = await guesser.post("/api/remote-access/login", json={"password": PASSWORD, "code": _code(secret, 1)})
    assert blocked.status_code == 429 and int(blocked.headers["retry-after"]) > 0
    # Somebody guessing elsewhere does not lock the operator out.
    assert (await _sign_in(pair, _code(secret, 1))).status_code == 200
    await guesser.aclose()


async def test_the_sign_in_is_only_for_the_door(pair: Pair) -> None:
    await _ready(pair)
    assert (await pair.local.post("/api/remote-access/login", json={"password": PASSWORD, "code": "123456"})).status_code == 404


async def test_a_session_ends_when_idle_or_old(settings: Settings, db: Database) -> None:
    now = [datetime(2026, 12, 12, 10, tzinfo=UTC)]
    store = RemoteAccess(db, lambda: operator_secrets.load_key(settings.secrets_dir / operator_secrets.KEY_FILE), clock=lambda: now[0])
    await store.set_password(PASSWORD)
    assert await store.password_matches(PASSWORD) and not await store.password_matches(PASSWORD + "!")
    await store.change(enabled=True, ttl_hours=12, idle_hours=2)
    token = await store.open_session(user_agent="ua", address="203.0.113.7")
    now[0] += timedelta(hours=1, minutes=59)
    assert await store.session(token) is not None  # and the idle clock starts again
    now[0] += timedelta(hours=1, minutes=59)
    assert await store.session(token) is not None
    now[0] += timedelta(hours=2, minutes=1)
    assert await store.session(token) is None
    assert await store.session(token) is None  # ended for good
    token = await store.open_session(user_agent="ua", address="203.0.113.7")
    for _ in range(6):
        now[0] += timedelta(hours=1, minutes=50)
        assert await store.session(token) is not None
    now[0] += timedelta(hours=1, minutes=5)
    assert await store.session(token) is None  # twelve hours since it opened, however busy
    with pytest.raises(ValueError, match="between"):
        await store.change(ttl_hours=0.5)


def test_the_password_digest_is_scrypt_and_salted() -> None:
    first, second = app_password.digest(PASSWORD), app_password.digest(PASSWORD)
    assert first.startswith("scrypt$32768$8$1$") and first != second
    assert app_password.matches(PASSWORD, first) and not app_password.matches(PASSWORD[:-1], first)
    assert not app_password.matches(PASSWORD, "scrypt$broken")
    with pytest.raises(app_password.PasswordError):
        app_password.digest("x" * 9)


def test_no_service_ever_hears_the_remote_cookie() -> None:
    assert without_cookies(f"a=1; {COOKIE}=secret; b=2", ()) == "a=1; b=2"


async def test_the_launcher_is_kept_where_the_switch_is(settings: Settings, db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    from daedalus.extensions.api_remote_access import Remote
    from daedalus.host import launcher_bridge

    changes: list[dict[str, Any]] = []

    async def tunnel(_launcher: Any, change: dict[str, Any] | None = None) -> dict[str, Any]:
        changes.append(change or {})
        return {}

    monkeypatch.setattr(launcher_bridge, "read", lambda _state: launcher_bridge.Launcher(port=1, token="t", pid=0))
    monkeypatch.setattr(launcher_bridge, "tunnel", tunnel)
    remote = Remote(_app(settings, db))  # type: ignore[arg-type]
    await remote.follow({"provider": "tailscale"})
    assert changes == []  # a launcher that knows no app front is told nothing
    await remote.follow({"app": False, "provider": "tailscale"})
    assert changes == []  # off and off
    await remote.store.change(enabled=True)
    await remote.follow({"app": False, "provider": "tailscale"})
    await remote.follow({"app": False, "provider": "tailscale"})
    assert changes == [{"app": True, "app_reach": "tailnet"}]  # asked once, not every tick
    await remote.follow({"app": True, "app_reach": "tailnet", "provider": "tailscale"})
    await remote.store.change(enabled=False)
    await remote.follow({"app": True, "app_reach": "tailnet", "provider": "tailscale"})
    assert changes[-1] == {"app": False, "app_reach": "tailnet"}


async def test_a_phone_is_never_handed_the_windows_cookie(pair: Pair) -> None:
    secret, _ = await _ready(pair)
    assert (await _sign_in(pair, _code(secret, 1))).status_code == 200
    for path in ("/api/media/access", "/api/pages/_signin"):
        answer = await pair.phone.post(path)
        assert answer.status_code == 200 and SESSION_COOKIE not in answer.headers.get("set-cookie", ""), path


async def test_the_home_network_alone_needs_no_public_address(pair: Pair) -> None:
    assert (await pair.local.post("/api/remote-access/password", json={"password": PASSWORD}, headers=H)).status_code == 200
    setup = (await pair.local.post("/api/auth/totp/setup", headers=H)).json()
    await pair.local.post("/api/auth/totp/enable", json={"code": _code(setup["secret"])}, headers=H)
    pair.remote.view = {"app": False, "provider": ""}
    refused = await pair.local.put("/api/remote-access", json={"enabled": True, "tunnel": False, "lan": False}, headers=H)
    assert refused.status_code == 409 and "at least one" in refused.json()["detail"]
    on = await pair.local.put("/api/remote-access", json={"enabled": True, "tunnel": False, "lan": True}, headers=H)
    assert on.status_code == 200, on.text
    assert on.json()["lan"] and not on.json()["tunnel"] and on.json()["state"] == "off"
    # The tunnel's door stays shut while only the home network is chosen.
    assert (await pair.phone.get("/app/")).status_code == 404


async def test_on_the_home_network_the_visitor_is_the_peer(pair: Pair) -> None:
    secret, _ = await _ready(pair)
    await pair.remote.store.change(lan=True)
    seen: list[str] = []

    async def peek(scope: Any, receive: Any, send: Any) -> None:
        from starlette.requests import Request

        from daedalus.extensions.api_remote_access import visitor_address

        request = Request(scope)
        seen.append(visitor_address(request) + "|" + request.headers.get("x-forwarded-for", "-"))
        await PlainTextResponse("ok")(scope, receive, send)

    door = RemoteDoor(peek, lambda: pair.remote.store, lan=True)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=door, client=("192.0.2.44", 5000)), base_url="https://192.0.2.10:8763") as c:
        assert (await c.get("/app/", headers={"X-Forwarded-For": "203.0.113.99"})).status_code == 200
    assert seen == ["192.0.2.44|-"]  # a forwarded address on the home network is somebody's say-so, and dropped
    await pair.remote.store.change(lan=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=door), base_url="https://192.0.2.10:8763") as c:
        assert (await c.get("/app/")).status_code == 404
    del secret


def test_the_home_networks_certificate_names_the_address_and_is_kept(tmp_path: Path) -> None:
    from cryptography import x509

    from daedalus.security import lan_certificate

    cert, key, first = lan_certificate.ensure(tmp_path, "192.0.2.10")
    assert key.stat().st_mode & 0o077 == 0
    names = x509.load_pem_x509_certificate(cert.read_bytes()).extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert [str(a) for a in names.get_values_for_type(x509.IPAddress)] == ["192.0.2.10"]
    assert lan_certificate.ensure(tmp_path, "192.0.2.10")[2] == first
    moved = lan_certificate.ensure(tmp_path, "192.0.2.11")[2]
    assert moved != first and len(moved.split(":")) == 32


async def test_the_home_networks_door_speaks_https(pair: Pair, monkeypatch: pytest.MonkeyPatch) -> None:
    import socket

    from daedalus.extensions import api_remote_access
    from daedalus.extensions.api import server_config

    await _ready(pair)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    pair.app.settings.remote_lan_port = port
    # Loopback stands in for the home network: the tests may not reach anything else.
    monkeypatch.setattr(api_remote_access, "lan_address", lambda: "127.0.0.1")
    door = api_remote_access.LanDoor(pair.app.settings, lambda d, **tls: server_config(d, lifespan="off", **tls), pair.api, lambda: pair.remote.store)
    pair.remote.lan = door
    on = await pair.local.put("/api/remote-access", json={"lan": True}, headers=H)
    assert on.status_code == 200 and on.json()["lan_state"] == "up", on.text
    assert on.json()["lan_address"] == f"https://127.0.0.1:{port}" and on.json()["lan_fingerprint"] and on.json()["lan_qr"]
    for _ in range(50):
        try:
            async with httpx.AsyncClient(verify=False) as c:  # noqa: S501 — the certificate is this computer's own, as on the phone
                answer = await c.get(f"https://127.0.0.1:{port}/api/auth/config")
            break
        except httpx.ConnectError:
            await asyncio.sleep(0.1)
    assert answer.status_code == 200 and answer.json()["remote"] is True
    off = await pair.local.put("/api/remote-access", json={"lan": False}, headers=H)
    assert off.json()["lan_state"] == "off" and door.server is None


async def test_a_tailscale_sign_in_the_app_waits_for_is_offered(pair: Pair) -> None:
    await _ready(pair)
    pair.remote.view = {"app": True, "app_reach": "tailnet", "app_state": "starting", "provider": "tailscale", "state": "off", "sign_in": "https://login.tailscale.com/a/x"}
    assert (await pair.local.get("/api/remote-access", headers=H)).json()["sign_in"] == "https://login.tailscale.com/a/x"
    pair.remote.view = {**pair.remote.view, "app_state": "up", "app_address": "https://node.example.ts.net:8443"}
    state = (await pair.local.get("/api/remote-access", headers=H)).json()
    assert state["sign_in"] == "" and state["address"] == "https://node.example.ts.net:8443" and state["qr"]


def test_the_home_networks_door_moves_off_a_port_another_program_holds() -> None:
    import socket

    from daedalus.extensions.api_remote_access import open_lan_socket

    # Another program listens on loopback only: a wildcard bind beside it may succeed on Windows, and the
    # phone would then reach whichever the system picks, so the door goes to the next port instead.
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen(1)
        held = other.getsockname()[1]
        door = open_lan_socket(held)
        try:
            assert door.getsockname()[1] != held
        finally:
            door.close()
