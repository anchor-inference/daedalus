"""Google Calendar without a Google Cloud project: a secret iCal address, or a signed-in browser.

Two ways, both read through the secret iCal address, because that is the one dependable way to read
a Google calendar without an OAuth client:

- Quick: the operator pastes the address from the calendar's settings. Read-only.
- Signed in: the operator signs in once, through the app's live view of a browser of the host's own
  browser contour that belongs to this connection alone; the browser finds every calendar and its
  secret address itself (:mod:`calendar_google_web`), and the operator ticks which to keep.
  Reading then needs no session. Writing does, drives Google's own event editor, and is off unless
  the operator turns it on, because that is the part that breaks when Google changes a page.

A write is never trusted until a read shows it. Each event sent carries a marker line naming the
local event, so the next read of the feed finds it whether or not the write seemed to succeed: a
write that is not yet seen stays a pending local change, is not sent again before
:data:`RETRY_AFTER` has passed (the feed can lag behind the editor), and is never sent again once
its marker is found — which is what keeps a retry from making a second copy.

The secret addresses are sealed with the Atlas cipher and never put in a route's answer, an error or
the log. The sign-in itself is not stored here at all: its cookies live in the browser daemon's
profile of the connection's service owner, and the account keeps only that owner's id.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import re
import socket
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from icalendar import Calendar, vText

from daedalus.atlas.crypto import AtlasCipher, key_path_for
from daedalus.extensions.calendar_google_web import (
    GoogleWeb,
    SessionExpired,
    SessionUnavailable,
    StepFailed,
    WebEvent,
    event_id_of,
)
from daedalus.stores.calendar import PROVIDER_COLORS, CalendarStore, announce

GOOGLE_HOST = "calendar.google.com"
RETRY_AFTER = timedelta(minutes=30)
"""How long a write that no read has shown yet waits before it is sent again. Google's feed can
trail its editor; sent again sooner, a slow feed would turn one event into two."""
MARKER = re.compile(r"\n*\[daedalus:([0-9a-f]{32})\]\s*$")


def marker_of(event_id: str) -> str:
    return f"[daedalus:{event_id}]"


class AddressRefused(ValueError):
    """The address is not one this host will read; the message says why, never the address."""


def google_address(url: str, *, other_host: bool = False) -> str:
    """The secret iCal address as it will be read, or :class:`AddressRefused`.

    Only Google's calendar host over https unless the operator said otherwise; a private or
    loopback address is refused even then (:func:`public_host` checks the names)."""
    address = url.strip()
    if address.startswith("webcal://"):
        address = "https://" + address.removeprefix("webcal://")
    if len(address) > 2000:
        raise AddressRefused("the address is longer than any calendar address")
    parsed = urlparse(address)
    if parsed.scheme != "https" or not parsed.hostname:
        raise AddressRefused("the address must start with https:// (or webcal://)")
    if parsed.username or parsed.password:
        raise AddressRefused("the address must not carry a user name or password")
    host = parsed.hostname.lower()
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None and not literal.is_global:
        raise AddressRefused("the address points at this machine or its network")
    if host in ("localhost",) or host.endswith((".localhost", ".local", ".internal", ".lan")):
        raise AddressRefused("the address points at this machine or its network")
    if not other_host:
        if host != GOOGLE_HOST:
            raise AddressRefused(f"this is not a Google Calendar address (it is on {host}); confirm to use another host")
        if not parsed.path.startswith("/calendar/ical/") or not parsed.path.endswith(".ics"):
            raise AddressRefused("this is not a calendar's iCal address; copy the one marked “Secret address in iCal format”")
        if "/public/" in parsed.path:
            raise AddressRefused("this is the public address, which shows nothing unless the calendar is public; copy the secret one")
    return address


async def public_host(host: str) -> bool:
    """Whether every address the name resolves to is on the public internet."""
    loop = asyncio.get_running_loop()
    try:
        found = await loop.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError:
        return False
    return bool(found) and all(ipaddress.ip_address(str(item[4][0]).split("%", 1)[0]).is_global for item in found)


def _stamp(at: datetime) -> str:
    return at.astimezone(UTC).isoformat()


class GoogleCalendars:
    """Connecting Google calendars both ways, and the part of a sync that is theirs."""

    def __init__(self, store: CalendarStore, secrets_dir: Path, web_for: Callable[[str], GoogleWeb] | None = None, *, resolve: Any = None) -> None:
        self.store = store
        self.cipher = AtlasCipher(key_path_for(secrets_dir))
        self.web_for = web_for
        """The signed-in browser of one service owner id; ``None`` on an installation with no browser."""
        self.resolve = resolve or public_host

    @property
    def db(self) -> Any:
        return self.store.db

    # -- the quick way ---------------------------------------------------------------------------

    async def quick(self, sync: Any, name: str, url: str, *, color: str = "", other_host: bool = False) -> dict[str, Any]:
        """Subscribe to a secret iCal address and read it at once; the answer counts the events.
        A first read that fails removes the subscription again, so a mistyped address leaves nothing
        behind but the message."""
        address = google_address(url, other_host=other_host)
        host = urlparse(address).hostname or ""
        if not await self.resolve(host):
            raise AddressRefused(f"{host} does not resolve to a public address")
        account = await self.store.subscribe_sealed(name or "Google Calendar", self.cipher.seal_text(address), host, color or PROVIDER_COLORS["google"])
        try:
            await sync.sync(account["id"])
        except Exception:
            await self.store.disconnect(account["id"])
            raise
        events = await self.db.fetchone("SELECT count(*) AS n FROM calendar_events WHERE account_id=?", (account["id"],))
        return {"account": await self._view(account["id"]), "events": events["n"] if events else 0}

    def address(self, credentials: dict[str, Any]) -> str:
        """The feed address of a subscription, unsealed when it was stored sealed."""
        if credentials.get("sealed_url"):
            return self.cipher.unseal_text(credentials["sealed_url"])
        return str(credentials["url"])

    # -- the signed-in way -----------------------------------------------------------------------

    async def _credentials(self, account_id: str) -> tuple[Any, dict[str, Any]]:
        row = await self.store.account(account_id)
        if row is None or row["provider"] != "google_session":
            raise KeyError(account_id)
        return row, json.loads(row["credentials_json"] or "{}")

    async def _save(self, account_id: str, credentials: dict[str, Any]) -> None:
        await self.db.execute("UPDATE calendar_accounts SET credentials_json=? WHERE id=?", (json.dumps(credentials), account_id))

    def _web(self, owner_id: str) -> GoogleWeb:
        if self.web_for is None:
            raise SessionUnavailable("this installation has no browser to sign in to Google with; connect with the secret iCal address instead")
        return self.web_for(owner_id)

    def _browser(self, credentials: dict[str, Any]) -> GoogleWeb:
        owner = str(credentials.get("browser") or "")
        if not owner:
            raise SessionExpired("the connection has no browser of its own")
        return self._web(owner)

    async def _expired(self, account_id: str) -> None:
        await self.db.execute(
            "UPDATE calendar_accounts SET status='reauth_required', sync_error='Google asks to sign in again' WHERE id=?", (account_id,),
        )
        announce(self.db, {"change": "account"})

    async def _view(self, account_id: str) -> dict[str, Any]:
        return next(item for item in await self.store.accounts() if item["id"] == account_id)

    async def begin_sign_in(self) -> tuple[str, str]:
        """A new browser of its own for a new connection, opened on Google Calendar: ``(owner id,
        group)``. The operator signs in through the group's live view; nothing is stored until then."""
        owner = "gcal-" + uuid.uuid4().hex[:24]
        return owner, await self._web(owner).open_sign_in()

    async def signed_in(self, owner: str) -> bool:
        return await self._web(owner).signed_in()

    async def finish_sign_in(self, owner: str, name: str = "") -> dict[str, Any]:
        account_id = await self.store.add_session_account(name or "Google Calendar", {"browser": owner, "feeds": {}, "writes": False})
        await self.discover(account_id)
        return await self._view(account_id)

    async def abandon(self, owner: str) -> None:
        """A sign-in given up on: its browser closes and its profile goes, with whatever it held."""
        await self._web(owner).forget()

    async def begin_reauth(self, account_id: str) -> tuple[str, str]:
        """The connection's own browser opened again on Google Calendar for the operator to sign in."""
        _, credentials = await self._credentials(account_id)
        owner = str(credentials.get("browser") or "")
        if not owner:
            raise KeyError(account_id)
        return owner, await self._web(owner).open_sign_in()

    async def finish_reauth(self, account_id: str) -> dict[str, Any]:
        await self.db.execute("UPDATE calendar_accounts SET status='ok', sync_error='', failures=0, next_sync_at=NULL WHERE id=?", (account_id,))
        announce(self.db, {"change": "account"})
        return await self._view(account_id)

    async def forget(self, account_id: str) -> None:
        """Before the account goes: its browser closes and its profile, with the sign-in, is deleted."""
        row = await self.store.account(account_id)
        if row is None or row["provider"] != "google_session":
            return
        owner = str(json.loads(row["credentials_json"] or "{}").get("browser") or "")
        if owner and self.web_for is not None:
            await self._web(owner).forget()

    async def discover(self, account_id: str) -> list[dict[str, Any]]:
        """Every calendar the session sees, ticked when it is kept here."""
        _, credentials = await self._credentials(account_id)
        try:
            found = await self._browser(credentials).calendars()
        except SessionExpired:
            await self._expired(account_id)
            raise
        credentials["discovered"] = [{"id": item.id, "name": item.name[:200], "color": item.color, "writable": item.writable, "primary": item.primary} for item in found]
        await self._save(account_id, credentials)
        return await self.choices(account_id)

    async def choices(self, account_id: str) -> list[dict[str, Any]]:
        _, credentials = await self._credentials(account_id)
        kept = {row["remote_calendar_id"]: row for row in await self.db.fetchall("SELECT * FROM calendars WHERE account_id=?", (account_id,))}
        return [
            {"remote_calendar_id": item["id"], "name": item["name"], "color": item["color"], "writable": bool(item["writable"]), "primary": bool(item["primary"]),
             "selected": item["id"] in kept, "calendar_id": kept[item["id"]]["id"] if item["id"] in kept else None}
            for item in credentials.get("discovered") or []
        ]

    async def select(self, account_id: str, remote_ids: Sequence[str]) -> list[dict[str, Any]]:
        """Keep exactly these calendars. A new one's secret address is read from its settings page
        now, so the choice fails here, visibly, and not later in a background sync; one dropped
        goes with its events."""
        _, credentials = await self._credentials(account_id)
        discovered = {item["id"]: item for item in credentials.get("discovered") or []}
        wanted = list(dict.fromkeys(remote_ids))
        unknown = [item for item in wanted if item not in discovered]
        if unknown:
            raise ValueError("these calendars are not in the account: " + ", ".join(unknown))
        feeds: dict[str, str] = dict(credentials.get("feeds") or {})
        for remote_id in wanted:
            if remote_id in feeds:
                continue
            try:
                address = await self._browser(credentials).secret_address(remote_id)
            except SessionExpired:
                await self._expired(account_id)
                raise
            feeds[remote_id] = self.cipher.seal_text(google_address(address))
        credentials["feeds"] = {key: value for key, value in feeds.items() if key in wanted}
        await self._save(account_id, credentials)
        writes = bool(credentials.get("writes"))
        await self.store.keep_session_calendars(account_id, [
            {"remote_calendar_id": remote_id, "name": discovered[remote_id]["name"], "color": discovered[remote_id]["color"], "writable": writes and bool(discovered[remote_id]["writable"])}
            for remote_id in wanted
        ])
        return await self.choices(account_id)

    async def set_writes(self, account_id: str, on: bool) -> dict[str, Any]:
        _, credentials = await self._credentials(account_id)
        credentials["writes"] = bool(on)
        await self._save(account_id, credentials)
        discovered = {item["id"]: item for item in credentials.get("discovered") or []}
        for row in await self.db.fetchall("SELECT id, remote_calendar_id FROM calendars WHERE account_id=?", (account_id,)):
            allowed = on and bool(discovered.get(row["remote_calendar_id"], {}).get("writable", False))
            await self.db.execute("UPDATE calendars SET writable=? WHERE id=?", (int(allowed), row["id"]))
        announce(self.db, {"change": "calendars"})
        return await self._view(account_id)

    async def check(self, account_id: str) -> dict[str, Any]:
        """The operator's "check the connection": every step of the session, the first that broke."""
        _, credentials = await self._credentials(account_id)
        result = (await self._browser(credentials).self_test()).view()
        if any(step["step"] == "signed_in" and not step["ok"] for step in result["steps"]):
            await self._expired(account_id)
        return result

    # -- syncing ---------------------------------------------------------------------------------

    async def sync(self, sync: Any, client: httpx.AsyncClient, account: Any) -> tuple[int, str]:
        """Read every kept calendar, then send pending writes when they are allowed. Returns the
        number of changes and a problem worth showing (empty when none): a write that failed does
        not fail the read, which is what the operator uses every minute."""
        account_id = account["id"]
        credentials = json.loads(account["credentials_json"] or "{}")
        cursors = json.loads(account["cursor"] or "{}")
        calendars = await self.db.fetchall("SELECT * FROM calendars WHERE account_id=? ORDER BY position, created_at", (account_id,))
        changed = 0
        pending = dict(credentials.get("pending") or {})
        for calendar in calendars:
            changed += await self._read(sync, client, account_id, calendar, credentials, cursors, pending, fresh=False)
        problem = ""
        if credentials.get("writes") and account["status"] != "reauth_required":
            try:
                changed += await self._push(sync, client, account_id, credentials, calendars, cursors, pending)
            except SessionExpired:
                await self._expired(account_id)
                problem = "Google asks to sign in again; pending changes are kept"
            except StepFailed as exc:
                problem = f"writing to Google failed at the step “{exc.step}”; pending changes are kept"
        credentials["pending"] = pending
        await self._save(account_id, credentials)
        await self.db.execute("UPDATE calendar_accounts SET cursor=? WHERE id=?", (json.dumps(cursors), account_id))
        return changed, problem

    async def _read(self, sync: Any, client: httpx.AsyncClient, account_id: str, calendar: Any, credentials: dict[str, Any],
                    cursors: dict[str, Any], pending: dict[str, Any], *, fresh: bool) -> int:
        """One calendar's feed: confirm the writes it shows, then store what it holds."""
        sealed = (credentials.get("feeds") or {}).get(calendar["remote_calendar_id"])
        if not sealed:
            return 0
        remote = calendar["remote_calendar_id"]
        body, cursor = await sync._fetch_feed(client, self.cipher.unseal_text(sealed), {} if fresh else dict(cursors.get(remote) or {}))
        if body is None:
            return 0
        groups: dict[str, list[Any]] = {}
        markers: dict[str, str] = {}
        for child in Calendar.from_ical(body).walk():
            if child.name != "VEVENT" or not child.get("UID"):
                continue
            uid = str(child["UID"])
            text = str(child.get("DESCRIPTION") or "")
            found = MARKER.search(text)
            if found:
                markers[found.group(1)] = uid
                child["DESCRIPTION"] = vText(text[: found.start()])
            groups.setdefault(uid, []).append(child)
        scoped = {uid: f"{remote}|{uid}" for uid in groups}
        # A write this feed shows is acknowledged before the feed is stored, so the event is matched
        # to its row by the remote id and not taken for a new event that arrived from Google.
        for event_id, uid in markers.items():
            row = await self.db.fetchone("SELECT * FROM calendar_events WHERE id=? AND account_id=?", (event_id, account_id))
            if row is not None and row["dirty"] in ("create", "update") and row["remote_id"] != scoped[uid]:
                await sync._acknowledge(row, scoped[uid], "")
                pending.pop(event_id, None)
        for row in await self.db.fetchall("SELECT * FROM calendar_events WHERE account_id=? AND calendar_id=? AND dirty='delete'", (account_id, calendar["id"])):
            if row["id"] in pending and row["remote_id"] and row["remote_id"].split("|", 1)[1] not in groups:
                await self.db.execute("DELETE FROM calendar_events WHERE id=? AND version=?", (row["id"], row["version"]))
                pending.pop(row["id"], None)
        changed = 0
        for uid, components in groups.items():
            if await sync._apply_resource(account_id, scoped[uid], "", components, calendar_id=calendar["id"]):
                changed += 1
        changed += await sync._forget_unseen(account_id, set(scoped.values()), calendar_id=calendar["id"])
        cursors[remote] = cursor
        return changed

    async def _push(self, sync: Any, client: httpx.AsyncClient, account_id: str, credentials: dict[str, Any], calendars: Sequence[Any],
                    cursors: dict[str, Any], pending: dict[str, Any]) -> int:
        by_id = {row["id"]: row for row in calendars}
        rows = await self.db.fetchall(
            "SELECT * FROM calendar_events WHERE account_id=? AND dirty!='' AND conflict='' ORDER BY updated_at", (account_id,),
        )
        # Google's editor is driven for one plain event at a time; a repeating series or one changed
        # occurrence of it has no way through it. Those stayed pending with nothing to say why (and a
        # series would have gone out as a single event), so they are held back by name instead: the
        # account lists them and the event says it, and they wait for a way that can write them.
        held = [row["id"] for row in rows if row["recurrence"] or row["series_id"]]
        credentials["held"] = held
        rows = [row for row in rows if not (row["recurrence"] or row["series_id"])]
        if not rows:
            return 0
        web = self._browser(credentials)
        touched: set[str] = set()
        moment = datetime.now(UTC)
        for row in rows:
            calendar = by_id.get(row["calendar_id"])
            if calendar is None or not calendar["writable"]:
                continue
            attempt = pending.get(row["id"])
            if attempt and datetime.fromisoformat(attempt["at"]) > moment - RETRY_AFTER:
                continue  # Sent already; waiting for a read to show it.
            remote = calendar["remote_calendar_id"]
            event = WebEvent(
                title=row["title"], start_at=row["start_at"], end_at=row["end_at"], all_day=bool(row["all_day"]), timezone=row["timezone"],
                description=row["description"], location=row["location"], marker=marker_of(row["id"]),
            )
            uid = row["remote_id"].split("|", 1)[1] if row["remote_id"] else ""
            if row["dirty"] == "delete":
                if not uid:
                    await self.db.execute("DELETE FROM calendar_events WHERE id=? AND version=?", (row["id"], row["version"]))
                    continue
                await web.delete(remote, event_id_of(uid))
            elif uid:
                await web.update(remote, event_id_of(uid), event)
            else:
                await web.create(remote, event)
            pending[row["id"]] = {"op": row["dirty"], "at": _stamp(moment)}
            touched.add(calendar["id"])
        changed = 0
        # Read back at once, past the conditional request: a write counts only once the feed shows it.
        for calendar_id in touched:
            changed += await self._read(sync, client, account_id, by_id[calendar_id], credentials, cursors, pending, fresh=True)
        return changed


__all__ = ["AddressRefused", "GoogleCalendars", "SessionExpired", "SessionUnavailable", "google_address", "marker_of", "public_host"]
