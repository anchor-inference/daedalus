"""Remote access to the whole app: the operator's choice, the app password, and the remote sessions.

A remote session is a browser that signed in from outside this computer with the app password and a
TOTP code. It is kept here, on the server side, and not only in a signed cookie as the local ones are:
the operator asked to see each one and end it, an idle one has to end on its own, and turning remote
access off has to end every one of them at once without signing out the window on this computer.

The token is 256 random bits and only its SHA-256 is stored. The password digest is sealed under the
operator secrets' key (:class:`daedalus.security.two_factor.TwoFactor` does the same with its secret),
in a folder the agent's own tools can neither read nor write, so the database alone carries nothing
to guess against.
"""

from __future__ import annotations

import asyncio
import hashlib
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from daedalus.security import app_password

COOKIE = "__Host-daedalus_remote"
"""``__Host-``: the browser takes it only with Secure, Path=/ and no Domain, so neither a sibling name nor
plain http can plant or widen it. Every proxy in this installation drops it on the way to a service
(``daedalus.extensions.api_proxy``): cookies ignore ports, and on Tailscale the app and the shared
services are one name on two ports."""
REACHES = ("tailnet", "public")
TTL_RANGE = (1.0, 168.0)
IDLE_RANGE = (0.25, 24.0)
DEFAULT_TTL_HOURS = 12.0
DEFAULT_IDLE_HOURS = 2.0
TOUCH_SECONDS = 60
"""How stale ``last_seen_at`` may get before a request writes it again: idle time is measured in hours,
and a write per request would put every poll of the app on the database's lock."""
KEPT_DAYS = 30
"""Ended and expired sessions stay listed this long for the operator to read, then go."""
SEAL_CONTEXT = b"daedalus app password"


def _now() -> datetime:
    return datetime.now(UTC)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("ascii", "replace")).hexdigest()


@dataclass(slots=True)
class Choice:
    enabled: bool
    """The one switch: off, no way in from outside is open, whatever the two below say."""
    tunnel: bool
    """Through the tunnel's app front, as ``reach`` says."""
    reach: str
    lan: bool
    """On this computer's home network, over https with a certificate of its own."""
    ttl_hours: float
    idle_hours: float
    password_set: bool


@dataclass(slots=True)
class Session:
    id: str
    created_at: str
    last_seen_at: str
    expires_at: str
    user_agent: str
    address: str

    def as_dict(self, *, current: str = "") -> dict[str, Any]:
        return {"id": self.id, "created_at": self.created_at, "last_seen_at": self.last_seen_at, "expires_at": self.expires_at,
                "user_agent": self.user_agent, "address": self.address, "current": self.id == current}


class RemoteAccess:
    """The store. ``key`` reads the sealing key when it is first needed, as :class:`TwoFactor` does."""

    def __init__(self, db: Any, key: Callable[[], bytes], *, clock: Callable[[], datetime] = _now) -> None:
        self.db = db
        self.key = key
        self.clock = clock
        self._aead: AESGCM | None = None
        self._choice: Choice | None = None
        """Read on every request through the door, so held here; every change goes through this object."""

    def _cipher(self) -> AESGCM:
        if self._aead is None:
            self._aead = AESGCM(self.key())
        return self._aead

    async def _ensure(self) -> None:
        await self.db.execute(
            "INSERT INTO remote_access(id, enabled, reach, ttl_hours, idle_hours, updated_at) VALUES (1, 0, 'tailnet', ?, ?, ?) ON CONFLICT(id) DO NOTHING",
            (DEFAULT_TTL_HOURS, DEFAULT_IDLE_HOURS, self.clock().isoformat()),
        )

    async def choice(self) -> Choice:
        if self._choice is None:
            await self._ensure()
            row = await self.db.fetchone("SELECT enabled, tunnel, reach, lan, ttl_hours, idle_hours, password_sealed FROM remote_access WHERE id = 1")
            self._choice = Choice(enabled=bool(row["enabled"]), tunnel=bool(row["tunnel"]), reach=str(row["reach"]), lan=bool(row["lan"]), ttl_hours=float(row["ttl_hours"]),
                                  idle_hours=float(row["idle_hours"]), password_set=row["password_sealed"] is not None)
        return self._choice

    async def change(
        self, *, enabled: bool | None = None, tunnel: bool | None = None, reach: str | None = None, lan: bool | None = None,
        ttl_hours: float | None = None, idle_hours: float | None = None,
    ) -> Choice:
        """Store what was given; the caller has checked that switching on is allowed. Switching off ends every session."""
        current = await self.choice()
        if reach is not None and reach not in REACHES:
            raise ValueError(f"reach is one of {', '.join(REACHES)}")
        if ttl_hours is not None and not TTL_RANGE[0] <= ttl_hours <= TTL_RANGE[1]:
            raise ValueError(f"a session lasts between {TTL_RANGE[0]:g} and {TTL_RANGE[1]:g} hours")
        if idle_hours is not None and not IDLE_RANGE[0] <= idle_hours <= IDLE_RANGE[1]:
            raise ValueError(f"an idle session ends after between {IDLE_RANGE[0]:g} and {IDLE_RANGE[1]:g} hours")
        new = Choice(
            enabled=current.enabled if enabled is None else enabled, tunnel=current.tunnel if tunnel is None else tunnel,
            reach=reach or current.reach, lan=current.lan if lan is None else lan,
            ttl_hours=current.ttl_hours if ttl_hours is None else ttl_hours, idle_hours=current.idle_hours if idle_hours is None else idle_hours,
            password_set=current.password_set,
        )
        await self.db.execute(
            "UPDATE remote_access SET enabled = ?, tunnel = ?, reach = ?, lan = ?, ttl_hours = ?, idle_hours = ?, updated_at = ? WHERE id = 1",
            (int(new.enabled), int(new.tunnel), new.reach, int(new.lan), new.ttl_hours, new.idle_hours, self.clock().isoformat()),
        )
        self._choice = new
        if current.enabled and not new.enabled:
            await self.end_all()
        return new

    async def set_password(self, password: str) -> None:
        """A new password; every remote session ends, because whoever knew the old one may hold one."""
        await self.choice()
        digest = await asyncio.to_thread(app_password.digest, password)
        nonce = secrets.token_bytes(12)
        sealed = nonce + self._cipher().encrypt(nonce, digest.encode("ascii"), SEAL_CONTEXT)
        await self.db.execute("UPDATE remote_access SET password_sealed = ?, password_set_at = ?, updated_at = ? WHERE id = 1",
                              (sealed, self.clock().isoformat(), self.clock().isoformat()))
        self._choice = None
        await self.end_all()

    async def password_matches(self, password: str) -> bool:
        row = await self.db.fetchone("SELECT password_sealed FROM remote_access WHERE id = 1")
        if row is None or row["password_sealed"] is None:
            return False
        sealed = bytes(row["password_sealed"])
        try:
            stored = self._cipher().decrypt(sealed[:12], sealed[12:], SEAL_CONTEXT).decode("ascii")
        except Exception:  # noqa: BLE001 — a key file replaced since the password was set; the operator sets it again
            return False
        return await asyncio.to_thread(app_password.matches, password, stored)

    async def open_session(self, *, user_agent: str, address: str) -> str:
        """A new session's token, for the cookie. Its lifetime is the choice's at this moment."""
        choice = await self.choice()
        token = secrets.token_urlsafe(32)
        now = self.clock()
        await self.db.execute(
            "INSERT INTO remote_sessions(id, token_hash, created_at, last_seen_at, expires_at, user_agent, address) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (secrets.token_urlsafe(9), _hash(token), now.isoformat(), now.isoformat(), (now + timedelta(hours=choice.ttl_hours)).isoformat(),
             user_agent[:300], address[:64]),
        )
        await self.db.execute("DELETE FROM remote_sessions WHERE (ended_at IS NOT NULL AND ended_at < ?) OR expires_at < ?",
                              ((now - timedelta(days=KEPT_DAYS)).isoformat(),) * 2)
        return token

    async def session(self, token: str | None) -> Session | None:
        """The live session a token belongs to, its idle clock moved on; None when it is unknown, ended,
        expired or idle too long. Only while remote access is on: off, no session is anyone's."""
        if not token or len(token) > 128:
            return None
        choice = await self.choice()
        if not choice.enabled:
            return None
        row = await self.db.fetchone("SELECT * FROM remote_sessions WHERE token_hash = ? AND ended_at IS NULL", (_hash(token),))
        if row is None:
            return None
        now = self.clock()
        seen = datetime.fromisoformat(row["last_seen_at"])
        if datetime.fromisoformat(row["expires_at"]) <= now or seen + timedelta(hours=choice.idle_hours) <= now:
            await self.db.execute("UPDATE remote_sessions SET ended_at = ? WHERE id = ? AND ended_at IS NULL", (now.isoformat(), row["id"]))
            return None
        if (now - seen).total_seconds() >= TOUCH_SECONDS:
            await self.db.execute("UPDATE remote_sessions SET last_seen_at = ? WHERE id = ?", (now.isoformat(), row["id"]))
            seen = now
        return Session(id=row["id"], created_at=row["created_at"], last_seen_at=seen.isoformat(), expires_at=row["expires_at"],
                       user_agent=row["user_agent"], address=row["address"])

    async def sessions(self) -> list[Session]:
        """The sessions still alive, newest first. One gone idle is left out here and ended on its next request."""
        choice = await self.choice()
        now = self.clock()
        rows = await self.db.fetchall(
            "SELECT * FROM remote_sessions WHERE ended_at IS NULL AND expires_at > ? AND last_seen_at > ? ORDER BY created_at DESC",
            (now.isoformat(), (now - timedelta(hours=choice.idle_hours)).isoformat()),
        )
        return [Session(id=r["id"], created_at=r["created_at"], last_seen_at=r["last_seen_at"], expires_at=r["expires_at"],
                        user_agent=r["user_agent"], address=r["address"]) for r in rows]

    async def end(self, session_id: str) -> None:
        await self.db.execute("UPDATE remote_sessions SET ended_at = ? WHERE id = ? AND ended_at IS NULL", (self.clock().isoformat(), session_id))

    async def end_all(self) -> None:
        await self.db.execute("UPDATE remote_sessions SET ended_at = ? WHERE ended_at IS NULL", (self.clock().isoformat(),))


__all__ = ["COOKIE", "DEFAULT_IDLE_HOURS", "DEFAULT_TTL_HOURS", "IDLE_RANGE", "REACHES", "TTL_RANGE", "Choice", "RemoteAccess", "Session"]
