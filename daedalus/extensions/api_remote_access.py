"""Remote access to the whole app on a native installation: the remote door, its sign-in, and its settings.

The window on this computer reaches the API on its own port. A browser elsewhere — the operator's phone —
reaches it through the tunnel's app front (``tunneld``), which forwards to a listener of its own here,
the remote door, and to nothing else. Like the services door it is a listener rather than a check of a
header, because a listener cannot be argued with: everything that arrives on it is from outside,
whatever its peer or its headers say, and :data:`SCOPE_KEY` (which no client can set) says so to every
route behind it.

What the door changes for a request:

* While remote access is off it answers nothing at all: a tunnel left pointing at it, or any program on
  this machine that finds the port, sees a 404 and no app.
* The one credential behind it is the remote session's cookie (:data:`remote_access.COOKIE`), made by
  the app password and a TOTP code together. Every other credential is taken off the request before
  the API sees it: the launcher's token, the side panel's and a terminal client's, Telegram's
  ``initData``, and the window's own session cookie. A stolen launcher token or a window's cookie is
  therefore worth nothing through the tunnel.
* What changes how the operator is reached from outside stays on this computer: the password, two-factor,
  the tunnel and this switch, the grant that lets the agent drive the desktop, and showing a folder in the
  file manager of a desk nobody is sitting at. A remote session can still end sessions, its own included.
* ``/s/``, ``/a/``, ``/v/`` and ``/share/`` are pages other people or the agent wrote, and they live on the
  services door's origin. On this origin they would run beside the operator's cookie.

The same door also stands on the home network when the operator asks for it (:class:`LanDoor`): on every
interface, over https with a certificate this computer made (:mod:`daedalus.security.lan_certificate`).
There no app front stands in between, so the visitor is the socket's peer and a forwarded address is
dropped rather than believed.
"""

from __future__ import annotations

import asyncio
import logging
import socket
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

import uvicorn
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from starlette.responses import PlainTextResponse
from starlette.websockets import WebSocketClose

from daedalus.extensions.api_page_check import QuietServer, bind_free
from daedalus.extensions.api_services_door import _serve, lan_address
from daedalus.host import launcher_bridge
from daedalus.host.pages import PageError
from daedalus.host.reveal import THROUGH_HEADER
from daedalus.security import app_password, lan_certificate, operator_secrets
from daedalus.security.two_factor import Attempts, qr_rows
from daedalus.stores.remote_access import COOKIE, RemoteAccess

if TYPE_CHECKING:
    from starlette.types import ASGIApp, Receive, Scope, Send

    from daedalus.app import Application
    from daedalus.config import Settings
    from daedalus.extensions.api_two_factor import Gate

logger = logging.getLogger(__name__)

SCOPE_KEY = "daedalus.remote_access"
LAN_KEY = "daedalus.remote_lan"
FORWARDING = frozenset({b"x-forwarded-for", b"x-forwarded-proto", b"x-forwarded-host", b"forwarded", b"x-real-ip"})
EXTENSION_KEY = "remote_access"
FOREIGN_PREFIXES = ("/s/", "/a/", "/v/", "/share/")
LOCAL_ONLY: tuple[tuple[str, str], ...] = (
    ("PUT", "/api/remote-access"),
    ("POST", "/api/remote-access/password"),
    ("*", "/api/auth/totp/setup"),
    ("*", "/api/auth/totp/enable"),
    ("*", "/api/auth/totp/disable"),
    ("*", "/api/auth/totp/recovery"),
    ("*", "/api/auth/totp/verify"),
    ("*", "/api/auth/telegram"),
    ("*", "/api/auth/pair"),
    ("*", "/api/auth/sessions/revoke"),
    ("PUT", "/api/public-address"),
    ("*", "/api/reveal"),
    ("POST", "/api/computer/grant"),
    ("POST", "/api/computer/permissions"),
    ("POST", "/api/computer/resume"),
)
"""Routes the door refuses with 403. The first factors of the window (Telegram's widget, a pairing link,
the second step after them) are here too: they hand out the window's cookie, which this door ignores, so
through it they could only ever be a way to guess."""
CALLER_HEADERS = frozenset({b"authorization", b"x-daedalus-token"})
"""The launcher's token, Telegram's ``tma``, the side panel's ``Panel`` and a terminal client's bearer all
travel in these two."""
LOCAL_COOKIES = ("daedalus_session", "daedalus_second_factor")
SEES_TRAFFIC = frozenset({"cloudflare", "ngrok"})
"""Providers whose edge ends TLS and forwards the plaintext: they can read every answer and the cookie."""
PER_ADDRESS_TRIES = 5
PER_ADDRESS_WINDOW = 300.0
ADDRESSES_KEPT = 1024


class SettingsBody(BaseModel):
    enabled: bool | None = None
    tunnel: bool | None = None
    reach: str | None = Field(default=None, max_length=16)
    lan: bool | None = None
    ttl_hours: float | None = None
    idle_hours: float | None = None


class PasswordBody(BaseModel):
    password: str = Field(min_length=1, max_length=app_password.MAX_LENGTH)


class LoginBody(BaseModel):
    password: str = Field(min_length=1, max_length=app_password.MAX_LENGTH)
    code: str = Field(min_length=1, max_length=64)


def _local_only(method: str, path: str) -> bool:
    path = path.rstrip("/") or "/"
    return any(path == route and want in ("*", method) for want, route in LOCAL_ONLY)


def _cookie_header_without(value: bytes, names: tuple[str, ...]) -> bytes:
    kept = [part for part in (p.strip() for p in value.decode("latin-1").split(";")) if part and part.split("=", 1)[0].strip() not in names]
    return "; ".join(kept).encode("latin-1")


class RemoteDoor:
    """The whole application of the remote door's listener. ``store`` is asked on every request, so turning
    remote access off closes the door at once, for sockets about to open as well. ``lan`` is the door on the
    home network, open by its own switch, where nothing forwards and so nothing forwarded is believed."""

    def __init__(self, api: ASGIApp, store: Callable[[], RemoteAccess], *, lan: bool = False) -> None:
        self.api = api
        self.store = store
        self.lan = lan

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.api(scope, receive, send)  # lifespan; the API server runs it, this never sees one
            return
        path = scope.get("path", "")
        refusal: Any = None
        choice = await self.store().choice()
        if not choice.enabled or not (choice.lan if self.lan else choice.tunnel):
            refusal = PlainTextResponse("remote access is off", status_code=404)
        elif path.startswith(FOREIGN_PREFIXES):
            refusal = PlainTextResponse("nothing here", status_code=404)
        elif scope["type"] == "http" and _local_only(scope["method"], path):
            refusal = JSONResponse({"detail": "this changes only from the computer itself", "local_only": True}, status_code=403)
        elif path == "/robots.txt":
            refusal = PlainTextResponse("User-agent: *\nDisallow: /\n")
        if refusal is not None:
            if scope["type"] == "websocket":
                await WebSocketClose(code=1008)(scope, receive, send)
            else:
                await refusal(scope, receive, send)
            return
        headers = []
        for name, value in scope.get("headers") or []:
            if name in CALLER_HEADERS or name == THROUGH_HEADER.encode() or (self.lan and name in FORWARDING):
                continue
            if name == b"cookie":
                value = _cookie_header_without(value, LOCAL_COOKIES)
            headers.append((name, value))
        # Whatever reached this port came from outside, the app front's word for it or not: a program on
        # this machine that found the port is not the operator at the desk either.
        headers.append((THROUGH_HEADER.encode(), b"1"))
        inner = dict(scope)
        inner["headers"] = headers
        inner[SCOPE_KEY] = True
        if self.lan:
            inner[LAN_KEY] = True
        await self.api(inner, receive, send)


def came_remotely(request: Request) -> bool:
    return bool(request.scope.get(SCOPE_KEY))


def visitor_address(request: Request) -> str:
    """The visitor as the app front names them: one address in ``X-Forwarded-For``, which the front writes
    over whatever the visitor sent. Only read here, and only for the limits and the list of sessions."""
    peer = request.client.host if request.client else ""
    if request.scope.get(LAN_KEY):
        return peer[:64]
    named = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
    return named[:64] or peer


class AddressAttempts:
    """Wrong passwords, per visitor. Not the installation-wide count the TOTP codes have: a stranger on the
    internet who cannot get past the password must not be able to lock the operator out by trying."""

    def __init__(self) -> None:
        self._by: OrderedDict[str, Attempts] = OrderedDict()

    def of(self, address: str) -> Attempts:
        found = self._by.pop(address, None) or Attempts(limit=PER_ADDRESS_TRIES, window=PER_ADDRESS_WINDOW)
        self._by[address] = found
        while len(self._by) > ADDRESSES_KEPT:
            self._by.popitem(last=False)
        return found


LAN_PORT_TRIES = 20


def open_lan_socket(first: int) -> socket.socket:
    """A listener on every interface at ``first``, or the next free port after it, or one the system hands out.

    The launcher moves the configured port off one another program holds at start, but the switch can be
    turned on hours later, after something else took it. The door's address is shown with its QR code
    every time, so a port that moved costs the phone one scan, while a door that does not open costs the
    whole feature. A port something already answers on loopback is skipped even when the wildcard bind
    would succeed: Windows can let a wildcard listener share a port with another program's loopback one,
    and the phone would then reach whichever of the two the system picks."""
    for port in [*range(first, first + LAN_PORT_TRIES), 0]:
        if port and _answers_on_loopback(port):
            continue
        try:
            return bind_free(port, port, "0.0.0.0", set())  # noqa: S104 — the home network is what was asked for
        except PageError:
            continue
    raise OSError(f"no free port from {first} and the system gave none")


def _answers_on_loopback(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.3):
            return True
    except OSError:
        return False


class LanDoor:
    """The remote door on the home network: opened while its switch is on, closed when it goes off.

    On every interface rather than the one address the machine has on its Wi-Fi: a laptop moves between
    networks, and a listener bound to yesterday's address answers nobody. What it answers is the remote
    door, signed in by the password and the code like the tunnel's, and refused while the switch is off.
    """

    def __init__(self, settings: Settings, make: Callable[..., uvicorn.Config], api: ASGIApp, store: Callable[[], RemoteAccess]) -> None:
        self.settings = settings
        self.make = make
        self.api = api
        self.store = store
        self.server: QuietServer | None = None
        self.address = ""
        self.bound = 0
        """The port the door listens on now, which is the configured one unless something else held it."""
        self.fingerprint = ""
        self.failure = ""

    def base(self) -> str:
        return f"https://{self.address}:{self.bound}" if self.server is not None and self.address else ""

    def port(self) -> int:
        return int(self.settings.remote_lan_port)

    async def sync(self) -> None:
        choice = await self.store().choice()
        wanted = choice.enabled and choice.lan and bool(self.settings.native and self.port())
        if not wanted:
            self.close()
            self.failure = ""
            return
        address = await asyncio.to_thread(lan_address)
        if self.server is not None and address == self.address:
            return
        self.close()
        if not address:
            self.failure = "this computer is on no home network right now"
            return
        try:
            cert, key, self.fingerprint = await asyncio.to_thread(lan_certificate.ensure, self.settings.secrets_dir, address)
            sock = await asyncio.to_thread(open_lan_socket, self.port())
        except (OSError, ValueError) as exc:
            self.failure = f"the home network's door could not open: {exc}"
            logger.warning("%s", self.failure)
            return
        self.bound = sock.getsockname()[1]
        if self.bound != self.port():
            logger.info("the home network's door listens on %s: port %s is held by another program", self.bound, self.port())
        self.server = QuietServer(self.make(RemoteDoor(self.api, self.store, lan=True), ssl_certfile=str(cert), ssl_keyfile=str(key)))
        self.address, self.failure = address, ""
        asyncio.create_task(_serve(self.server, sock), name="remote-lan-door")  # noqa: RUF006 — close() ends it, and it holds no result

    def close(self) -> None:
        """Told to end, not cancelled: a cancelled server keeps serving the connections it holds, and a
        phone's open terminal would outlive the switch."""
        if self.server is not None:
            self.server.should_exit = True
            self.server.force_exit = True
            self.server = None
        self.address = ""


class Remote:
    """The extension's state: the store, the launcher's last word on the app front, and the home network's door."""

    def __init__(self, app: Application) -> None:
        self.app = app
        self._store: RemoteAccess | None = None
        self.view: dict[str, Any] = {}
        self.asked: tuple[bool, str] | None = None
        self.lan: LanDoor | None = None
        """Set when the API server starts, which is what knows how to build a listener."""

    @property
    def store(self) -> RemoteAccess:
        # Made on first use, as the two-factor store is: the routes are built before a stand-in application
        # (many tests' own, with no database) has everything a request will find on it.
        if self._store is None:
            settings = self.app.settings
            self._store = RemoteAccess(self.app.db, lambda: operator_secrets.load_key(settings.secrets_dir / operator_secrets.KEY_FILE))
        return self._store

    async def changed(self) -> None:
        """After any change of the choice: the home network's door opens or closes now, the launcher hears on its tick."""
        self.asked = None
        if self.lan is not None:
            await self.lan.sync()

    async def who(self, request: Request) -> dict[str, Any] | None:
        session = await self.store.session(request.cookies.get(COOKIE))
        if session is None:
            return None
        return {"user_id": self.app.settings.owner_user_id, "via": "remote", "remote_session": session.id}

    async def follow(self, view: dict[str, Any]) -> None:
        """Keep the launcher's app front where the switch is. Called with every view of the tunnel the host
        reads, so a launcher that restarted, or a change that failed once, is put right within a tick."""
        self.view = view
        if "app" not in view:
            return  # a launcher from before the app front: nothing to tell it
        choice = await self.store.choice()
        on = choice.enabled and choice.tunnel
        wanted = (on, choice.reach)
        current = (bool(view.get("app")), str(view.get("app_reach") or ""))
        if current == wanted or (not on and not current[0]):
            self.asked = None
            return
        if self.asked == wanted:
            return  # asked already and refused: say it once, not every five seconds
        self.asked = wanted
        launcher = await asyncio.to_thread(launcher_bridge.read, Path(self.app.settings.state_dir))
        if launcher is None:
            return
        try:
            await launcher_bridge.tunnel(launcher, {"app": on, "app_reach": choice.reach})
        except (launcher_bridge.LauncherUnavailable, launcher_bridge.TunnelRefused) as exc:
            logger.warning("the launcher did not take the app front's change: %s", exc)


def open_remote_door(settings: Settings, config: uvicorn.Config) -> tuple[QuietServer, asyncio.Task[None]] | None:
    """Serve the remote door on its port, natively and on loopback only; None when there is no port to have."""
    port = settings.remote_door_port
    if not settings.native or not port:
        return None
    try:
        sock = bind_free(port, port, "127.0.0.1", set())
    except PageError:
        logger.warning("the remote door cannot listen on %s; the app cannot be reached from outside", port)
        settings.remote_door_port = 0
        return None
    server = QuietServer(config)
    return server, asyncio.create_task(_serve(server, sock), name="remote-door")


def register(
    api: FastAPI,
    app: Application,
    auth: Callable[..., Any],
    *,
    gate: Gate,
    over_https: Callable[[Request], bool],
) -> Remote:
    remote = Remote(app)
    extensions = getattr(app, "extensions", None)
    if extensions is not None:  # a stand-in application in a test may have none; nothing reads it there
        extensions[EXTENSION_KEY] = remote
    wrong_passwords = AddressAttempts()

    def tunnel() -> Any:
        from daedalus.extensions.tunnel_address import EXTENSION_KEY as TUNNEL_KEY  # Lazy: it imports this module

        return (getattr(app, "extensions", None) or {}).get(TUNNEL_KEY)

    async def view(request: Request) -> dict[str, Any]:
        choice = await remote.store.choice()
        follower = tunnel()
        launcher = remote.view
        if follower is not None and not came_remotely(request):
            try:
                launcher = await follower.refresh()
            except Exception:  # noqa: BLE001 — a launcher that is away is a state to show, not a failed page
                logger.info("could not read the launcher's view of the tunnel", exc_info=True)
        provider = str(launcher.get("provider") or "")
        through = choice.enabled and choice.tunnel
        sign_in = str(launcher.get("sign_in") or "")
        state = str(launcher.get("app_state") or "off") if through else "off"
        address = str(launcher.get("app_address") or "") if state in ("up", "reconnecting") else ""
        current = ""
        if came_remotely(request):
            session = await remote.store.session(request.cookies.get(COOKIE))
            current = session.id if session is not None else ""
        return {
            "available": bool(app.settings.native and app.settings.remote_door_port and "app" in launcher),
            "local": not came_remotely(request),
            "enabled": choice.enabled, "tunnel": choice.tunnel, "reach": choice.reach, "lan": choice.lan,
            "ttl_hours": choice.ttl_hours, "idle_hours": choice.idle_hours,
            "password_set": choice.password_set, "totp_enabled": await gate.store.enabled(),
            "provider": provider, "sees_traffic": provider in SEES_TRAFFIC,
            "state": state, "address": address, "code": str(launcher.get("app_code") or "") if through else "",
            "detail": str(launcher.get("app_detail") or "") if through else "",
            "qr": qr_rows(address) if address else [],
            # Tailscale's sign-in is the one node's, and the router's section is not drawn while agent links
            # are off: the app's address waiting for it has to offer the link here.
            "sign_in": sign_in if through and state == "starting" and sign_in.startswith("https://") else "",
            **lan_view(choice),
            "sessions": [s.as_dict(current=current) for s in await remote.store.sessions()],
        }

    def lan_view(choice: Any) -> dict[str, Any]:
        door = remote.lan
        base = door.base() if door is not None and choice.enabled and choice.lan else ""
        failed = door.failure if door is not None and choice.enabled and choice.lan else ""
        return {
            "lan_state": "up" if base else "failed" if failed else "off", "lan_address": base, "lan_qr": qr_rows(base) if base else [],
            "lan_fingerprint": door.fingerprint if base and door is not None else "", "lan_detail": failed,
        }

    def from_here(request: Request) -> None:
        # The door refuses these routes already; saying it again here keeps them refused if a route is
        # ever reached some other way.
        if came_remotely(request):
            raise HTTPException(403, "this changes only from the computer itself")

    @api.get("/api/remote-access")
    async def remote_state(request: Request, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        return await view(request)

    @api.put("/api/remote-access")
    async def remote_change(body: SettingsBody, request: Request, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        from_here(request)
        if not app.settings.native:
            raise HTTPException(404, "a server is reached at its own address")
        choice = await remote.store.choice()
        reach = body.reach or choice.reach
        enabled = choice.enabled if body.enabled is None else body.enabled
        through = choice.tunnel if body.tunnel is None else body.tunnel
        lan = choice.lan if body.lan is None else body.lan
        provider = str(remote.view.get("provider") or "")
        if enabled:
            if not choice.password_set:
                raise HTTPException(409, "set the app password first")
            if not await gate.store.enabled():
                raise HTTPException(409, "turn on two-factor sign-in first")
            if not through and not lan:
                raise HTTPException(409, "choose at least one way in: the public address or the home network")
            if through and not provider:
                raise HTTPException(409, "choose how the public address is made first, or use the home network alone")
            if through and reach == "tailnet" and provider != "tailscale":
                raise HTTPException(409, "only Tailscale can keep the app inside your own devices; choose the public address instead")
        try:
            await remote.store.change(enabled=body.enabled, tunnel=body.tunnel, reach=body.reach, lan=body.lan, ttl_hours=body.ttl_hours, idle_hours=body.idle_hours)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        await remote.changed()
        follower = tunnel()
        if follower is not None:
            try:
                await remote.follow(await follower.refresh())
            except Exception:  # noqa: BLE001 — stored; the next tick tells the launcher
                logger.info("the launcher will hear of the change on the next tick", exc_info=True)
        return await view(request)

    @api.post("/api/remote-access/password")
    async def remote_password(body: PasswordBody, request: Request, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        from_here(request)
        try:
            app_password.check_shape(body.password)
        except app_password.PasswordError as exc:
            raise HTTPException(400, str(exc)) from exc
        await remote.store.set_password(body.password)
        return await view(request)

    @api.post("/api/remote-access/login")
    async def remote_login(body: LoginBody, request: Request, response: JSONResponse) -> dict[str, Any]:
        """The password and the code together, in one step: a pending state between them would be one more
        thing to hold for a stranger. A wrong password is counted for its visitor; a wrong code, which only
        someone with the password reaches, for the whole installation, as the window's codes are."""
        if not came_remotely(request):
            raise HTTPException(404, "this sign-in is for a browser away from this computer")
        address = visitor_address(request)
        attempts = wrong_passwords.of(address)
        wait = attempts.wait()
        if wait:
            raise HTTPException(429, f"too many wrong tries; try again in {wait} seconds", headers={"Retry-After": str(wait)})
        gate.throttle()
        if not await remote.store.password_matches(body.password):
            attempts.failed()
            raise HTTPException(400, "the password or the code is not right")
        if not await gate.store.enabled():
            raise HTTPException(409, "two-factor sign-in is off on the computer; remote access needs it")
        try:
            await gate.checked(body.code)
        except HTTPException as exc:
            if exc.status_code == 400:
                raise HTTPException(400, "the password or the code is not right") from None
            raise
        attempts.clear()
        user_agent = request.headers.get("user-agent", "")
        token = await remote.store.open_session(user_agent=user_agent, address=address)
        choice = await remote.store.choice()
        response.set_cookie(COOKIE, token, max_age=int(choice.ttl_hours * 3600), httponly=True, secure=True, samesite="strict", path="/")
        await announce(app, address, user_agent)
        return {"ok": True}

    @api.post("/api/remote-access/logout")
    async def remote_logout(request: Request, response: JSONResponse) -> dict[str, Any]:
        session = await remote.store.session(request.cookies.get(COOKIE)) if came_remotely(request) else None
        if session is not None:
            await remote.store.end(session.id)
        response.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="strict")
        return {"ok": True}

    @api.delete("/api/remote-access/sessions/{session_id}")
    async def remote_end(session_id: str, request: Request, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        await remote.store.end(session_id)
        return await view(request)

    @api.delete("/api/remote-access/sessions")
    async def remote_end_all(request: Request, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        await remote.store.end_all()
        return await view(request)

    return remote


async def announce(app: Application, address: str, user_agent: str) -> None:
    """Every sign-in from outside reaches the operator: one they did not make is the thing to see at once."""
    from daedalus.extensions.notifications import Draft  # Lazy: notifications import the transport

    service = app.extensions.get("notifications")
    if service is None:
        return
    device = user_agent.split(")")[0].split("(")[-1][:80] if "(" in user_agent else user_agent[:80]
    try:
        await service.post(Draft(
            "system", "Remote sign-in to Daedalus", f"From {address or 'an unknown address'}" + (f", {device}" if device else "")
            + ". If it was not you, end it in Settings → Public address and change the app password.",
            kind="remote_access", level="urgent", tone="warning", link="/app/settings", source="remote_access",
        ))
    except Exception:  # noqa: BLE001 — the sign-in stands; the notice is what failed
        logger.exception("could not post the remote sign-in notice")


__all__ = ["EXTENSION_KEY", "SCOPE_KEY", "Remote", "RemoteDoor", "came_remotely", "open_remote_door", "register"]
