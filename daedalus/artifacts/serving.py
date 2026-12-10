"""Serving an artifact: its signed address on the services door, and the walls around what it runs.

An artifact is HTML the agent wrote, so it never runs on the app's origin, where it would hold the
operator's session. It is served only by the services door (``api_services_door``), under
``/a/<token>/<path>``, and every answer carries a CSP ``sandbox`` without ``allow-same-origin``: the
page has an opaque origin, no cookie and no storage of anyone else's. The app's iframe carries the
same sandbox, so either wall holds without the other.

The token is an HMAC over the artifact, the version it shows (a number, or ``live`` for whatever is
current when each file is fetched), an expiry and the app's origin, the one page allowed to frame it.
Every file of the artifact sits under the token's prefix, so relative links between artboards, the
runtime and the uploaded assets just work, and the policy can name that prefix rather than the whole
door, which also serves other artifacts, canvas frames and shared services. The key is its own
(``artifact_frame_key``) and signs nothing else.

What a page may load besides its own files is Google Fonts, for a design needs real type, and
``data:``/``blob:`` pictures, media and fonts. Nothing else reaches the network: no other site, no
fetch beyond its own prefix.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from daedalus.stores.database import Database

KEY = "artifact_frame_key"
ADDRESS_HOURS = 12
PREFIX = "/a/"
RUNTIME = Path(__file__).parent / "runtime" / "support.js"
RUNTIME_NAME = "support.js"
GOOGLE_STYLES = "https://fonts.googleapis.com"
GOOGLE_FONTS = "https://fonts.gstatic.com"
SANDBOX = "allow-scripts allow-forms allow-popups allow-popups-to-escape-sandbox"
"""The iframe's sandbox, repeated in the policy. Popups escape it so a link the operator opens from a
page is an ordinary tab, not a crippled one; scripts and forms run, the origin stays opaque."""


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


@dataclass(frozen=True, slots=True)
class Address:
    artifact_id: str
    version: int | None
    """None is ``live``: each file is read from whatever version is current when it is fetched."""
    expires: int
    app_origin: str

    def payload(self) -> bytes:
        return json.dumps([self.artifact_id, "live" if self.version is None else self.version, self.expires, self.app_origin], separators=(",", ":")).encode()


class Signer:
    """Signs and checks artifact addresses with a key kept in the database."""

    def __init__(self, db: Database) -> None:
        self.db = db
        self._key: bytes | None = None

    async def key(self) -> bytes:
        if self._key is None:
            stored = await self.db.kv_get(KEY)
            if not stored:
                stored = b64(secrets.token_bytes(32))
                await self.db.kv_set(KEY, stored)
            self._key = unb64(str(stored))
        return self._key

    async def sign(self, address: Address) -> str:
        payload = address.payload()
        return f"{b64(payload)}.{b64(hmac.new(await self.key(), payload, hashlib.sha256).digest())}"

    async def verify(self, token: str, now: float | None = None) -> Address | None:
        encoded, _, mac_text = token.partition(".")
        try:
            payload, mac = unb64(encoded), unb64(mac_text)
        except (ValueError, TypeError):
            return None
        if not hmac.compare_digest(hmac.new(await self.key(), payload, hashlib.sha256).digest(), mac):
            return None
        try:
            artifact_id, version, expires, app_origin = json.loads(payload)
        except (ValueError, TypeError):
            return None
        if int(expires) < (time.time() if now is None else now):
            return None
        return Address(str(artifact_id), None if version == "live" else int(version), int(expires), str(app_origin))


HOOK = "artifact_signer"


def signer_for(manager: Any) -> Signer:
    found = manager.service_hooks.get(HOOK)
    if isinstance(found, Signer):
        return found
    signer = Signer(manager.db)
    manager.service_hooks[HOOK] = signer
    return signer


def policy(app_origin: str, own: str) -> str:
    """The content security policy of every answer under an artifact's address.

    ``own`` is the address prefix (``http://door/a/<token>/``), not ``'self'``: the door's origin
    serves every other artifact and every shared service too. Inline script and style are allowed,
    because an artboard is one self-contained file; ``eval`` is not, nothing here needs it.
    """
    return "; ".join([
        f"sandbox {SANDBOX}",
        "default-src 'none'",
        f"script-src {own} 'unsafe-inline'",
        f"style-src {own} 'unsafe-inline' {GOOGLE_STYLES}",
        f"font-src {own} data: blob: {GOOGLE_FONTS}",
        f"img-src {own} data: blob:",
        f"media-src {own} data: blob:",
        f"connect-src {own}",
        f"form-action {own}",
        f"base-uri {own}",
        "object-src 'none'",
        "frame-src 'none'",
        "worker-src 'none'",
        f"frame-ancestors {app_origin}",
    ])


def runtime() -> bytes:
    return RUNTIME.read_bytes()


def place_first(document: bytes, tag: bytes) -> bytes:
    """``tag`` as the first thing of the document after its doctype: past a byte order mark, white
    space and comments, since anything before the doctype throws the page into quirks mode."""
    lowered = document[:65536].lower()
    at = 3 if lowered.startswith(b"\xef\xbb\xbf") else 0
    lead = at
    while True:
        while at < len(lowered) and lowered[at:at + 1].isspace():
            at += 1
        if not lowered.startswith(b"<!--", at):
            break
        close = lowered.find(b"-->", at + 4)
        if close < 0:
            break
        at = close + 3
    if lowered.startswith(b"<!doctype", at):
        end = document.find(b">", at)
        if end >= 0:
            return document[: end + 1] + tag + document[end + 1:]
    return document[:lead] + tag + document[lead:]


def inject(html: bytes, token: str) -> bytes:
    """A page that does not load the runtime itself gets it first (:func:`place_first`), so the
    viewer still hears that it is ready and what it threw. A page that names ``support.js`` anywhere
    is left exactly as written: an artboard's source offsets are what the editor's element addresses
    count from."""
    if b"support.js" in html:
        return html
    return place_first(html, f'<script src="{PREFIX}{token}/{RUNTIME_NAME}"></script>'.encode())


__all__ = ["ADDRESS_HOURS", "PREFIX", "RUNTIME_NAME", "SANDBOX", "Address", "Signer", "inject", "place_first", "policy", "runtime", "signer_for"]
