"""The artifact routes for the browser checks, answered the way the written contract says they are.

Two artifacts of one chat: a page (an ``index.html`` and its stylesheet, three versions) and a design
(``canvas.json`` with four artboards on two rows, a title and a sticky among its elements, and a
second page of the design with one more artboard; two versions). The frames are served by a door of their own on another
port of 127.0.0.1, as the host's services listener serves ``/a/<token>/<path>``: the same sandbox and
content security policy headers, the frame base from ``GET /api/artifacts/{id}/frame``, and the host's
own ``support.js`` for any folder that has none. The token is the stub's own plain encoding, not a
signature: what is under test is the app's side.

``POST …/publish`` writes a new version in memory by the host's rule: the call is refused with the
files that changed since ``base_version`` when any of the files it writes did, and a write that
changes nothing makes no version.

With ``board=True`` a third artifact joins them: a design with no artboards at all, a board of cards
in two sections joined by labelled arrows, with a picture (``_blob/<id>``, served by the door beside
the files) and the pricing page shown live. ``/api/canvas-links/<old id>`` answers which design an
old canvas became. ``CANVAS_SAMPLES``, a comma list of JSON files or folders of them, adds more
designs: each file is ``{"title", "canvas", "assets": [{"id", "name", "content_type", "base64"}]}``,
so a board converted from a database copy can be looked at here. Such files are for a scratch run
and never belong in the tree.

A link to an artifact is kept by the host's rules: ``POST …/share`` makes one (or changes which
version an existing one shows), ``GET`` answers it or null, ``DELETE`` revokes it, and sharing
again mints a new token. The public side, ``/share/<token>/`` with its ``meta`` and ``a/<path>``,
is answered from the same memory, the shell from the app's own build.

Comment threads are kept in memory by the host's rules as far as the app can see them: a thread is
opened with its anchor and first message, a reply of the operator's reopens a resolved one, and a
message goes "to the agent" when it is asked to or names ``@agent``/``@агент``. ``delivery`` says what
that send comes to (``sent``, ``no_chat`` or ``refused``), so a check can show each answer. Every write
also records an ``artifact.comments`` event payload in ``comment_events`` for a check to replay.

``POST …/export`` answers a small real file of the format asked for (a PNG, a PDF, an SVG, an HTML
page or a zip) with the host's headers, ``Content-Disposition`` and ``X-Export-Notes``, so the app's
download path runs end to end; ``export_refusal`` makes it refuse instead, as an installation with no
browser does. The messages the app sends to a chat are recorded in ``sent`` with their
``artifact_context``, the upload's form fields among them.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import struct
import sys
import threading
import zipfile
import zlib
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

NOW = datetime.now(UTC)

SANDBOX = "allow-scripts allow-forms allow-popups allow-popups-to-escape-sandbox"

# The runtime the host ships, as the host serves it: the editor's checks choose elements and change
# them through this very file, so a stand-in would only prove the stand-in.
SUPPORT_JS = (Path(__file__).resolve().parents[2] / "daedalus" / "artifacts" / "runtime" / "support.js").read_text(encoding="utf-8")

TWEAKS = '<script type="application/json" id="tweaks">{"--accent":{"editor":"color","default":"#e8251a","label":"Accent"},"--density":{"editor":"enum","options":["compact","cozy"],"default":"cozy"}}</script>'


def head(title: str) -> str:
    return (
        f'<!doctype html><html><head><script src="./support.js"></script><meta charset="utf-8"><title>{title}</title>{TWEAKS}'
        "<style>body{margin:0;font:16px/1.5 system-ui,sans-serif;color:#1c1c1e;background:#fff}a:hover{opacity:.8}</style></head>"
    )


def desktop(title: str, step: int, body: str) -> str:
    steps = "".join(
        f'<span style="padding:6px 14px;border-radius:999px;background:{"var(--accent)" if i == step else "#f1f1f3"};color:{"#fff" if i == step else "#6b6b70"};font-size:14px">{name}</span>'
        for i, name in enumerate(["Cart", "Shipping", "Payment", "Done"])
    )
    return (
        head(title)
        + '<body><div style="width:1280px;height:800px;display:flex;flex-direction:column">'
        + '<header style="display:flex;align-items:center;gap:24px;padding:24px 48px;border-bottom:1px solid #ececef">'
        + '<strong style="font-size:22px;letter-spacing:-.01em">Northwind</strong><nav style="display:flex;gap:8px">'
        + steps
        + "</nav></header>"
        + f'<main style="flex:1;padding:48px;display:grid;grid-template-columns:1fr 360px;gap:48px">{body}</main></div></body></html>'
    )


def summary(button: str) -> str:
    return (
        '<aside style="padding:24px;border:1px solid #ececef;border-radius:16px;align-self:start">'
        '<h3 style="margin:0 0 16px">Order</h3><p style="display:flex;justify-content:space-between;margin:0 0 8px"><span>Subtotal</span><b>$128.00</b></p>'
        '<p style="display:flex;justify-content:space-between;margin:0 0 24px;color:#6b6b70"><span>Delivery</span><span>$6.00</span></p>'
        f'<button style="width:100%;padding:14px;border:0;border-radius:12px;background:var(--accent);color:#fff;font:600 16px system-ui">{button}</button></aside>'
    )


CART = desktop(
    "Cart",
    0,
    '<section><h1 style="margin:0 0 24px;font-size:40px;letter-spacing:-.02em">Your cart</h1>'
    + "".join(
        f'<div style="display:flex;gap:20px;align-items:center;padding:16px 0;border-bottom:1px solid #ececef"><div style="width:88px;height:88px;border-radius:12px;background:{colour}"></div>'
        f'<div style="flex:1"><b>{name}</b><div style="color:#6b6b70">Qty 1</div></div><b>{price}</b></div>'
        for name, price, colour in [("Linen shirt", "$64.00", "#e9dccb"), ("Canvas tote", "$38.00", "#cfd8c4"), ("Wool socks", "$26.00", "#d6cfe6")]
    )
    + "</section>"
    + summary("Continue to shipping"),
)

SHIPPING = desktop(
    "Shipping",
    1,
    '<section><h1 style="margin:0 0 24px;font-size:40px;letter-spacing:-.02em">Where should it go?</h1>'
    + "".join(
        f'<label style="display:block;margin-bottom:16px"><span style="display:block;color:#6b6b70;font-size:14px;margin-bottom:6px">{label}</span>'
        f'<input value="{value}" style="width:100%;box-sizing:border-box;padding:12px 14px;border:1px solid #d9d9de;border-radius:10px;font:16px system-ui"></label>'
        for label, value in [("Full name", "Alex Morgan"), ("Street", "12 Harbour Lane"), ("City", "Bristol"), ("Postcode", "BS1 4RW")]
    )
    + "</section>"
    + summary("Continue to payment"),
)


def phone(title: str, body: str, script: str = "") -> str:
    return (
        head(title)
        + '<body><div style="width:390px;height:844px;display:flex;flex-direction:column;background:#fafafb">'
        + '<header style="padding:56px 20px 16px;background:#fff;border-bottom:1px solid #ececef"><strong style="font-size:20px">Northwind</strong></header>'
        + f'<main style="flex:1;padding:20px">{body}</main></div>{script}</body></html>'
    )


PAYMENT = phone(
    "Payment",
    '<h1 style="margin:0 0 16px;font-size:28px">Payment</h1>'
    '<div style="padding:20px;border-radius:16px;background:linear-gradient(135deg,var(--accent),#7a1d16);color:#fff;margin-bottom:20px">'
    '<div style="opacity:.8;font-size:13px">Card</div><div style="font-size:20px;letter-spacing:.12em;margin-top:28px">•••• 4242</div></div>'
    '<button id="pay" style="width:100%;padding:16px;border:0;border-radius:14px;background:#1c1c1e;color:#fff;font:600 17px system-ui">Pay $134.00</button>',
    # The frame reports this through the bridge: the app shows it on the artboard's strip.
    '<script>document.getElementById("pay").addEventListener("click", function () {}); console.error("Payment provider key is missing");</script>',
)

DONE = phone(
    "Done",
    '<div style="text-align:center;padding-top:96px"><div style="width:96px;height:96px;margin:0 auto 24px;border-radius:50%;background:var(--accent);'
    'display:grid;place-items:center;color:#fff;font-size:48px">✓</div><h1 style="margin:0 0 8px;font-size:28px">Thank you, Alex</h1>'
    '<p style="color:#6b6b70;margin:0">Order NW-20418 is on its way.</p>'
    # Links for Play: to another artboard, and out of the artifact.
    '<p style="margin:24px 0 0"><a id="again" href="Cart.html" style="color:var(--accent)">Back to the cart</a></p>'
    '<p style="margin:8px 0 0"><a id="help" href="https://example.org/help" style="color:#6b6b70">Delivery help</a></p></div>',
)

OLD_CART = desktop("Old cart", 0, '<section><h1 style="margin:0;font-size:40px">Cart (first draft)</h1></section>' + summary("Checkout"))

DESIGN_INDEX_V1 = {
    "v": 2,
    "title": "Checkout flow",
    "launch": {"view": "canvas"},
    "boards": {
        "Cart.html": {"x": 0, "y": 0, "w": 1280, "h": 800, "title": "Cart"},
        "Shipping.html": {"x": 1360, "y": 0, "w": 1280, "h": 800, "title": "Shipping"},
    },
    "elements": {"t1": {"type": "text", "x": 0, "y": -150, "text": "Checkout, desktop", "style": {"fontSize": 56, "fontWeight": 700}}},
    "order": ["Cart.html", "Shipping.html", "t1"],
}

DESIGN_INDEX_V2 = {
    "v": 2,
    "title": "Checkout flow",
    "launch": {"view": "canvas"},
    "pages": [{"id": "p1", "name": "Checkout"}, {"id": "p2", "name": "Archive"}],
    "boards": {
        "Cart.html": {"x": 0, "y": 0, "w": 1280, "h": 800, "title": "Cart", "page": "p1"},
        "Shipping.html": {"x": 1360, "y": 0, "w": 1280, "h": 800, "title": "Shipping", "page": "p1"},
        "Payment.html": {"x": 0, "y": 920, "w": 390, "h": 844, "title": "Payment", "page": "p1", "is_interactive": True, "radius": 24},
        "Done.html": {"x": 470, "y": 920, "w": 390, "h": 844, "page": "p1", "radius": 24},
        "archive/OldCart.html": {"x": 0, "y": 0, "w": 1280, "h": 800, "title": "Old cart", "page": "p2"},
    },
    "elements": {
        "t1": {"type": "text", "page": "p1", "x": 0, "y": -150, "text": "Checkout, desktop and phone", "style": {"fontSize": 56, "fontWeight": 700}},
        "n1": {"type": "sticky", "page": "p1", "x": 960, "y": 920, "w": 300, "h": 200, "text": "Phone frames follow the same steps; Payment is interactive so the button can be tried.", "style": {"fill": "yellow"}},
    },
    "order": ["Cart.html", "Shipping.html", "Payment.html", "Done.html", "archive/OldCart.html", "t1", "n1"],
    "kept_by_every_writer": True,
}

PAGE_CSS_V1 = "body{margin:0;font:16px/1.5 system-ui,sans-serif;color:#1c1c1e}h1{font-size:44px;letter-spacing:-.02em;margin:0 0 12px}"
PAGE_CSS = PAGE_CSS_V1 + ".plans{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:16px}.plan{padding:24px;border:1px solid #e4e4e8;border-radius:16px}.plan b{font-size:32px}"


def pricing(plans: list[tuple[str, str, str]], heading: str) -> str:
    cards = "".join(f'<div class="plan"><h3>{name}</h3><b>{price}</b><p>{line}</p></div>' for name, price, line in plans)
    return (
        '<!doctype html><html><head><script src="./support.js"></script><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<title>Pricing</title><link rel="stylesheet" href="style.css"></head><body><main style="max-width:1040px;margin:0 auto;padding:56px 24px">'
        f'<h1>{heading}</h1><p style="color:#6b6b70;margin:0 0 32px">Every plan includes unlimited projects and a 14-day trial.</p><div class="plans">{cards}</div></main></body></html>'
    )


PRICING_V1 = pricing([("Starter", "$9", "For one person")], "Pricing")
PRICING_V2 = pricing([("Starter", "$9", "For one person"), ("Team", "$29", "Up to ten people")], "Simple pricing")
PRICING_V3 = pricing([("Starter", "$9", "For one person"), ("Team", "$29", "Up to ten people"), ("Studio", "$79", "Unlimited seats")], "Simple, honest pricing")


PICTURE = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 180"><rect width="320" height="180" rx="14" fill="#fdf1e2"/>'
    '<circle cx="80" cy="90" r="44" fill="#e8251a"/><rect x="150" y="56" width="130" height="18" rx="9" fill="#3a2a1c"/>'
    '<rect x="150" y="96" width="96" height="14" rx="7" fill="#8a5a2b"/></svg>'
)
"""The picture an image element of the seeded board shows."""

BOARD = {
    "v": 2,
    "title": "Launch board",
    "launch": {"view": "canvas"},
    "pages": [{"id": "p1", "name": "Page 1"}],
    "boards": {},
    "elements": {
        "head": {"type": "text", "page": "p1", "x": 0, "y": -170, "text": "Launch plan", "style": {"fontSize": 48, "fontWeight": 700}},
        "plan": {"type": "section", "page": "p1", "x": -30, "y": -30, "w": 1100, "h": 250, "title": "Plan: ready", "style": {"fill": "green", "stroke": "green"}},
        "idea": {"type": "shape", "shape": "rect", "page": "p1", "x": 0, "y": 30, "w": 280, "h": 120, "text": "## Idea\nA pricing page for the team plan", "style": {"fill": "green", "stroke": "green", "align": "left", "valign": "top"}},
        "draft": {"type": "shape", "shape": "rect", "page": "p1", "x": 380, "y": 30, "w": 280, "h": 120, "text": "**Draft** the page\n- three plans\n- one accent", "style": {"align": "left", "valign": "top"}},
        "review": {"type": "shape", "shape": "rect", "page": "p1", "x": 760, "y": 30, "w": 280, "h": 120, "text": "**Review** with the team", "style": {"fill": "blue", "stroke": "blue", "align": "left", "valign": "top"}},
        "ship": {"type": "section", "page": "p1", "x": -30, "y": 320, "w": 1100, "h": 300, "title": "Ship: needs a decision", "style": {"fill": "yellow", "stroke": "yellow"}},
        "price": {"type": "shape", "shape": "diamond", "page": "p1", "x": 20, "y": 380, "w": 240, "h": 180, "text": "Price set?", "style": {"fill": "yellow", "stroke": "yellow"}},
        "launch": {"type": "shape", "shape": "ellipse", "page": "p1", "x": 400, "y": 410, "w": 240, "h": 120, "text": "Launch", "style": {"fill": "teal", "stroke": "teal"}},
        "pic": {"type": "image", "page": "p1", "x": 740, "y": 380, "w": 320, "h": 180, "asset": "as7mock", "name": "preview.svg"},
        "note": {"type": "sticky", "page": "p1", "x": 1140, "y": 330, "w": 220, "h": 200, "text": "Ask legal about the trial wording", "style": {"fill": "pink"}},
        "live": {"type": "embed", "page": "p1", "x": 1140, "y": -30, "w": 560, "h": 320, "artifact": "pg7k2m"},
        "a1": {"type": "arrow", "page": "p1", "from": {"id": "idea", "side": "right"}, "to": {"id": "draft", "side": "left"}, "label": "then", "style": {"curve": "smooth", "head": "arrow", "tail": "none"}},
        "a2": {"type": "arrow", "page": "p1", "from": {"id": "draft", "side": "right"}, "to": {"id": "review", "side": "left"}, "style": {"curve": "smooth", "head": "arrow", "tail": "none"}},
        "a3": {"type": "arrow", "page": "p1", "from": {"id": "review", "side": "bottom"}, "to": {"id": "price", "side": "top"}, "label": "approved", "style": {"curve": "smooth", "head": "arrow", "tail": "none"}},
        "a4": {"type": "arrow", "page": "p1", "from": {"id": "price", "side": "right"}, "to": {"id": "launch", "side": "left"}, "label": "yes", "style": {"curve": "elbow", "head": "arrow", "tail": "dot"}},
        "a5": {"type": "arrow", "page": "p1", "from": {"id": "launch", "side": "right"}, "to": {"id": "pic", "side": "left"}, "style": {"curve": "straight", "head": "arrow", "tail": "none", "strokeStyle": "dashed"}},
        "pen1": {"type": "path", "page": "p1", "x": 420, "y": 560, "points": [[0, 0], [40, 18], [80, -6], [120, 16], [160, 0], [200, 12]], "style": {"stroke": "red", "strokeWidth": 3}},
    },
    "order": ["plan", "ship", "head", "idea", "draft", "review", "price", "launch", "pic", "note", "live", "a1", "a2", "a3", "a4", "a5", "pen1"],
}
"""The seeded board: a design with no artboards, cards in two sections joined by labelled arrows, a
picture, a sticky, a pen stroke, and the pricing page live beside them."""

OLD_CANVAS = "0123456789abcdef0123456789abcdef"
"""The id an old canvas had, which ``/api/canvas-links`` maps to the seeded board."""


def tiny_png() -> bytes:
    """A real 2×2 PNG, so the downloaded file is a picture a viewer opens."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    raw = b"".join(b"\x00" + bytes([232, 37, 26, 255] * 2) for _ in range(2))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 8, 6, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def tiny_pdf() -> bytes:
    """A real one-page PDF with its cross-reference table counted out."""
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>", b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 100] >>"]
    out = b"%PDF-1.4\n"
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode() + b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    return out + f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()


MENTION = re.compile(r"(?<![\w@])@(?:agent|агент)(?!\w)", re.IGNORECASE)
"""The host's rule for a message that names the agent (``comment_delivery``)."""


def stamp(minutes: float) -> str:
    return (NOW - timedelta(minutes=minutes)).isoformat()


def content_type(path: str) -> str:
    for ext, kind in ((".html", "text/html; charset=utf-8"), (".css", "text/css; charset=utf-8"), (".js", "text/javascript; charset=utf-8"), (".json", "application/json")):
        if path.endswith(ext):
            return kind
    return "application/octet-stream"


def encode(data: dict[str, Any]) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")


def decode(token: str) -> dict[str, Any] | None:
    try:
        return json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)))
    except ValueError:
        return None


class Quiet(ThreadingHTTPServer):
    """A frame the app dropped (a new version, scrolled out of view) closes its connection mid-answer;
    that is the app working, not a failure worth a traceback in the run's output."""

    def handle_error(self, request: Any, client_address: Any) -> None:  # noqa: D102
        if isinstance(sys.exc_info()[1], (BrokenPipeError, ConnectionResetError)):
            return
        super().handle_error(request, client_address)


class Door:
    """The services listener, as far as artifact frames go: ``/a/<token>/<path>`` on another origin."""

    def __init__(self, stub: ArtifactStub, app_origin: str) -> None:
        self.stub = stub
        door = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def do_GET(self) -> None:  # noqa: N802 - the name http.server calls
                parts = urlsplit(self.path).path.split("/")
                if len(parts) < 4 or parts[1] != "a":
                    return self.reply(404, "text/plain", b"nothing here")
                data = decode(parts[2])
                if data is None:
                    return self.reply(410, "text/plain", b"expired")
                path = unquote("/".join(parts[3:]))
                door.stub.door_hits.append(path)
                files = door.stub.files_of(data["id"], data["v"])
                if files is None:
                    return self.reply(404, "text/plain", b"no such artifact")
                if path in files:
                    return self.reply(200, content_type(path), door.stub.blobs[files[path]])
                if path.startswith("_blob/"):
                    asset = door.stub.assets.get(data["id"], {}).get(path.removeprefix("_blob/"))
                    if asset is not None:
                        return self.reply(200, asset[1], asset[2])
                if path == "support.js" or path.endswith("/support.js"):
                    return self.reply(200, "text/javascript; charset=utf-8", SUPPORT_JS.encode())
                return self.reply(404, "text/plain", b"not found")

            def reply(self, status: int, mime: str, body: bytes) -> None:
                self.send_response(status)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header(
                    "Content-Security-Policy",
                    f"default-src 'self'; img-src 'self' data: blob:; media-src 'self' data: blob:; font-src 'self' data: https://fonts.gstatic.com; "
                    f"style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; script-src 'self' 'unsafe-inline'; connect-src 'self'; "
                    f"frame-ancestors {app_origin}; sandbox {SANDBOX}",
                )
                self.end_headers()
                self.wfile.write(body)

        self.server = Quiet(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.origin = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class ArtifactStub:
    """Every ``/api/artifacts*`` route over artifacts held in memory, and the door their frames load from."""

    PAGE = "pg7k2m"
    DESIGN = "dz4q8n"
    BOARD = "cv5r3t"
    ASSET = "as7mock"

    def __init__(self, session_id: str, project_id: str = "proj-1", *, door: bool = True, board: bool = False) -> None:
        self.session_id = session_id
        # Without a door the host has no services address: every frame is refused with ``needs_door``.
        self.has_door = door
        self.project_id = project_id
        self.blobs: dict[str, bytes] = {}
        self.artifacts: dict[str, dict[str, Any]] = {}
        self.versions: dict[str, list[dict[str, Any]]] = {}
        self.calls: list[tuple[str, str, Any]] = []
        self.door_hits: list[str] = []
        self.door: Door | None = None
        # Uploaded pictures and files by artifact: asset id to (name, content type, bytes).
        self.assets: dict[str, dict[str, tuple[str, str, bytes]]] = {}
        # Which design each old canvas became.
        self.canvas_links: dict[str, str] = {}
        self.publishes: list[dict[str, Any]] = []
        # Comment threads by artifact, oldest first, and what a send to the agent comes to.
        self.threads: dict[str, list[dict[str, Any]]] = {}
        self.delivery = "sent"
        self.comment_events: list[dict[str, Any]] = []
        self.exports: list[dict[str, Any]] = []
        # ``(status, body)`` to refuse every rendered export with, as an installation without a browser does.
        self.export_refusal: tuple[int, dict[str, Any]] | None = None
        # What the app sent to a chat: ``(session id, body)``; an upload's form fields as a dict.
        self.sent: list[tuple[str, dict[str, Any]]] = []
        # The link in force by artifact (``{"token", "version"}``, version None follows the live one),
        # and every token ever minted, so a revoked one stays dead.
        self.shares: dict[str, dict[str, Any]] = {}
        self.minted = 0
        self.seed()
        if board:
            self.seed_boards()

    # -- the data -----------------------------------------------------------------------------

    def create(self, id_: str, type_: str, title: str, minutes: float) -> None:
        self.artifacts[id_] = {"id": id_, "type": type_, "title": title, "session_id": self.session_id, "project_id": None, "version": 0, "created_at": stamp(minutes), "updated_at": stamp(minutes)}
        self.versions[id_] = []

    def commit(self, id_: str, files: dict[str, str | None], *, author: str = "agent", label: str | None = None, minutes: float = 0) -> int:
        """A new version: the live files with ``files`` laid over them (``None`` removes one)."""
        found = self.artifacts[id_]
        live = dict(self.versions[id_][-1]["files"]) if self.versions[id_] else {}
        for path, text in files.items():
            if text is None:
                live.pop(path, None)
                continue
            data = text.encode()
            sha = hashlib.sha256(data).hexdigest()
            self.blobs[sha] = data
            live[path] = sha
        n = found["version"] + 1
        self.versions[id_].append({"n": n, "author": author, "label": label, "session_id": self.session_id if author == "agent" else None, "created_at": stamp(minutes), "files": live})
        found["version"] = n
        found["updated_at"] = stamp(minutes)
        return n

    def seed(self) -> None:
        self.create(self.PAGE, "page", "Pricing page", 180)
        self.commit(self.PAGE, {"index.html": PRICING_V1, "style.css": PAGE_CSS_V1}, minutes=170, label="First draft")
        self.commit(self.PAGE, {"index.html": PRICING_V2, "style.css": PAGE_CSS}, minutes=90)
        self.commit(self.PAGE, {"index.html": PRICING_V3}, minutes=40, author="operator", label="Studio plan")
        self.create(self.DESIGN, "design", "Checkout flow", 60)
        self.commit(self.DESIGN, {"canvas.json": json.dumps(DESIGN_INDEX_V1), "Cart.html": CART, "Shipping.html": SHIPPING}, minutes=55, label="Desktop steps")
        self.commit(self.DESIGN, {"canvas.json": json.dumps(DESIGN_INDEX_V2), "Payment.html": PAYMENT, "Done.html": DONE, "archive/OldCart.html": OLD_CART}, minutes=12, label="Phone frames")

    def seed_boards(self) -> None:
        self.create(self.BOARD, "design", "Launch board", 30)
        self.assets[self.BOARD] = {self.ASSET: ("preview.svg", "image/svg+xml", PICTURE.encode())}
        self.commit(self.BOARD, {"canvas.json": json.dumps(BOARD)}, minutes=5)
        self.canvas_links[OLD_CANVAS] = self.BOARD
        for number, path in enumerate(sample_files(os.environ.get("CANVAS_SAMPLES", "")), start=1):
            loaded = json.loads(open(path, encoding="utf-8").read())
            id_ = f"sample{number}"
            self.create(id_, "design", str(loaded.get("title") or os.path.basename(path)), 1)
            self.assets[id_] = {str(item["id"]): (str(item["name"]), str(item["content_type"]), base64.b64decode(item["base64"])) for item in loaded.get("assets") or []}
            canvas = loaded.get("canvas") or {}
            self.commit(id_, {"canvas.json": canvas if isinstance(canvas, str) else json.dumps(canvas, ensure_ascii=False)}, minutes=1)

    def agent_writes_canvas(self, change, id_: str | None = None) -> int:  # type: ignore[no-untyped-def]
        """The agent saving a design's index: ``change`` takes the live canvas and returns the new one."""
        return self.commit(id_ or self.BOARD, {"canvas.json": json.dumps(change(self.canvas(id_)), ensure_ascii=False)}, author="agent")

    def canvas(self, id_: str | None = None) -> dict[str, Any]:
        files = self.files_of(id_ or self.BOARD, "live") or {}
        return json.loads(self.blobs[files["canvas.json"]]) if "canvas.json" in files else {"v": 2, "boards": {}, "elements": {}}

    def files_of(self, id_: str, version: int | str) -> dict[str, str] | None:
        rows = self.versions.get(id_)
        if rows is None:
            return None
        if not rows:
            return {}
        if version == "live":
            return rows[-1]["files"]
        for row in rows:
            if row["n"] == int(version):
                return row["files"]
        return None

    def view(self, found: dict[str, Any]) -> dict[str, Any]:
        return {**found, "link": f"/app/artifacts/{found['id']}", "shared": found["id"] in self.shares}

    def share_view(self, id_: str) -> dict[str, Any] | None:
        link = self.shares.get(id_)
        return None if link is None else {"token": link["token"], "url_path": f"/share/{link['token']}/", "version": link["version"], "created_at": stamp(0)}

    def shared(self, token: str) -> tuple[dict[str, Any], int] | None:
        """The artifact a token opens and the version it shows; None for a token never minted or revoked."""
        for id_, link in self.shares.items():
            if link["token"] == token and id_ in self.artifacts:
                return self.artifacts[id_], int(link["version"] or self.artifacts[id_]["version"])
        return None

    def public(self, method: str, path: str) -> tuple[int, Any, str] | tuple[int, Any, str, dict[str, str]]:
        """``/share/<token>/…``: the shell, what it draws from, and the artifact's files, with no credential asked."""
        token, _, rest = path.removeprefix("/share/").partition("/")
        found = self.shared(token)
        gone = (404, "this link does not exist or has been turned off", "text/plain")
        if found is None or method not in ("GET", "HEAD"):
            return gone
        artifact, n = found
        files = self.files_of(artifact["id"], n) or {}
        if rest == "":
            shell = Path(__file__).resolve().parents[2] / "miniapp" / "dist" / "share.html"
            return 200, shell.read_text(encoding="utf-8"), "text/html", {"X-Robots-Tag": "noindex, nofollow, noarchive", "Cache-Control": "no-store"}
        if rest == "meta":
            index = json.loads(self.blobs[files["canvas.json"]]) if artifact["type"] == "design" and "canvas.json" in files else None
            return 200, {
                "title": artifact["title"], "type": artifact["type"], "version": n,
                "files": [{"path": name, "size": len(self.blobs[sha]), "content_type": content_type(name).split(";")[0]} for name, sha in sorted(files.items())],
                "assets": [{"id": key, "name": name, "content_type": mime, "url": f"_blob/{key}"} for key, (name, mime, _data) in self.assets.get(artifact["id"], {}).items()],
                "canvas": index, "base": f"/share/{token}/a/",
            }, "application/json"
        if rest.startswith("a/"):
            name = unquote(rest[2:])
            headers = {"Content-Security-Policy": f"default-src 'self' 'unsafe-inline' data: blob:; sandbox {SANDBOX}", "X-Robots-Tag": "noindex, nofollow, noarchive", "Cache-Control": "no-store"}
            if name in files:
                return 200, self.blobs[files[name]], content_type(name), headers
            if name == "support.js" or name.endswith("/support.js"):
                return 200, SUPPORT_JS, "text/javascript; charset=utf-8", headers
            if name.startswith("_blob/"):
                asset = self.assets.get(artifact["id"], {}).get(name.removeprefix("_blob/"))
                if asset is not None:
                    return 200, asset[2], asset[1], headers
        return 404, "not found", "text/plain"

    def version_view(self, id_: str, row: dict[str, Any], files: bool) -> dict[str, Any]:
        out = {key: row.get(key) for key in ("n", "author", "label", "session_id", "created_at")}
        if files:
            out["files"] = [{"path": path, "sha256": sha, "size": len(self.blobs[sha]), "content_type": content_type(path).split(";")[0]} for path, sha in sorted(row["files"].items())]
        return out

    # -- the API ------------------------------------------------------------------------------

    def start(self, app_origin: str) -> None:
        self.door = Door(self, app_origin)

    def close(self) -> None:
        if self.door:
            self.door.close()

    def answer(self, method: str, url: str, body: Any) -> tuple[int, Any, str] | tuple[int, Any, str, dict[str, str]] | None:
        parts = urlsplit(url)
        sending = re.fullmatch(r"/api/sessions/([^/]+)/(messages|upload)", parts.path)
        if sending and method == "POST":
            self.sent.append((unquote(sending.group(1)), dict(body or {})))
            return 200, {"receipt": {"status": "consumed"}}, "application/json"
        if parts.path.startswith("/share/"):
            return self.public(method, parts.path)
        if parts.path.startswith("/api/canvas-links/") and method == "GET":
            old = unquote(parts.path.rsplit("/", 1)[-1])
            if old not in self.canvas_links:
                return 404, {"detail": "no design was made from that canvas"}, "application/json"
            made = self.canvas_links[old]
            return 200, {"id": made, "link": f"/app/artifacts/{made}"}, "application/json"
        if not parts.path.startswith("/api/artifacts"):
            return None
        query = {key: values[0] for key, values in parse_qs(parts.query).items()}
        rest = [unquote(piece) for piece in parts.path[len("/api/artifacts"):].split("/") if piece]
        self.calls.append((method, parts.path, body))
        if not rest:
            if method == "GET":
                # A chat's list holds its own artifacts and its project's, as the host's does.
                rows = [found for found in self.artifacts.values() if (not query.get("session_id") or found["session_id"] == query["session_id"] or found["project_id"] == self.project_id) and (not query.get("project_id") or found["project_id"] == query["project_id"])]
                rows.sort(key=lambda found: found["updated_at"], reverse=True)
                return 200, {"artifacts": [self.view(found) for found in rows]}, "application/json"
            if method == "POST":
                data = body or {}
                made = f"new{len(self.artifacts) + 1}"
                self.create(made, str(data.get("type", "page")), str(data.get("title", "Untitled")), 0)
                if data.get("project_id"):
                    self.artifacts[made].update(session_id=None, project_id=data["project_id"])
                return 200, self.view(self.artifacts[made]), "application/json"
            return 405, {"error": "method", "detail": "Method Not Allowed"}, "application/json"
        found = self.artifacts.get(rest[0])
        if found is None:
            return 404, {"error": "not_found", "detail": "no such artifact"}, "application/json"
        id_ = found["id"]
        if len(rest) == 1:
            if method == "GET":
                rows = self.versions[id_]
                n = int(query["version"]) if "version" in query else found["version"]
                row = next((row for row in rows if row["n"] == n), None)
                version = self.version_view(id_, row, True) if row else {"n": 0, "author": None, "label": None, "session_id": None, "files": []}
                return 200, {"artifact": self.view(found), "version": version}, "application/json"
            if method == "PATCH":
                found["title"] = str((body or {}).get("title", found["title"]))
                return 200, self.view(found), "application/json"
            if method == "DELETE":
                del self.artifacts[id_]
                self.shares.pop(id_, None)
                return 200, {"ok": True}, "application/json"
        if rest[1:] == ["share"]:
            if method == "GET":
                return 200, self.share_view(id_), "application/json"
            if method == "POST":
                pinned = (body or {}).get("version")
                if pinned is not None and not any(row["n"] == pinned for row in self.versions[id_]):
                    return 400, {"error": "artifact", "detail": "a shared version is a version number from 1, or null to follow the live version"}, "application/json"
                # Changing which version a link shows keeps its address; a link made anew gets a new one.
                if id_ in self.shares:
                    self.shares[id_]["version"] = pinned
                else:
                    self.minted += 1
                    self.shares[id_] = {"token": f"shr{self.minted}{hashlib.sha256(f'{id_}{self.minted}'.encode()).hexdigest()[:28]}", "version": pinned}
                return 200, self.share_view(id_), "application/json"
            if method == "DELETE":
                return 200, {"revoked": self.shares.pop(id_, None) is not None}, "application/json"
        if rest[1:] == ["versions"] and method == "GET":
            return 200, {"versions": [self.version_view(id_, row, False) for row in reversed(self.versions[id_])]}, "application/json"
        if rest[1:] == ["frame"] and method == "GET":
            if self.door is None or not self.has_door:
                return 409, {"error": "needs_door", "detail": "this installation has no services address, so artifacts cannot be shown; set SERVICES_PUBLIC_URL"}, "application/json"
            token = encode({"id": id_, "v": query.get("version", "live")})
            version = int(query["version"]) if "version" in query else found["version"]
            return 200, {"base": f"{self.door.origin}/a/{token}/", "expires_at": int((NOW + timedelta(hours=12)).timestamp()), "version": version}, "application/json"
        if len(rest) >= 3 and rest[1] == "file" and method == "GET":
            files = self.files_of(id_, query.get("version", "live")) or {}
            path = "/".join(rest[2:])
            if path not in files:
                return 404, {"error": "not_found", "detail": "no such file"}, "application/json"
            return 200, self.blobs[files[path]].decode(), content_type(path)
        if rest[1:] == ["publish"] and method == "POST":
            data = body or {}
            self.publishes.append(data)
            patch = data.get("files") or {}
            base = int(data.get("base_version", -1))
            live = self.files_of(id_, "live") or {}
            before = self.files_of(id_, base) if base else {}
            if before is None or base > found["version"]:
                return 400, {"detail": f"base_version {base} is not a version of this artifact"}, "application/json"
            changed = sorted(path for path in patch if live.get(path) != before.get(path))
            if changed:
                return 409, {"error": "conflict", "live_version": found["version"], "files": changed, "detail": f"changed since your version: {', '.join(changed)}"}, "application/json"
            same = all(text is not None and hashlib.sha256(text.encode()).hexdigest() == live.get(path) for path, text in patch.items())
            if not same:
                self.commit(id_, patch, author="operator", label=data.get("label"))
            return 200, {"version": self.version_view(id_, self.versions[id_][-1], True), "warnings": []}, "application/json"
        if rest[1:] == ["assets"] and method == "GET":
            return 200, {"assets": [{"id": key, "name": name, "content_type": mime, "size": len(data), "created_at": found["created_at"], "url": f"_blob/{key}"} for key, (name, mime, data) in self.assets.get(id_, {}).items()]}, "application/json"
        if len(rest) == 3 and rest[1] == "assets" and method == "GET":
            item = self.assets.get(id_, {}).get(rest[2])
            if item is None:
                return 404, {"error": "not_found", "detail": "no such asset"}, "application/json"
            return 200, item[2], item[1]
        if len(rest) >= 2 and rest[1] == "comments":
            return self.comments(id_, method, rest[2:], query, body or {})
        if rest[1:] == ["export"] and method == "POST":
            return self.export(found, body or {})
        if rest[1:] == ["restore"] and method == "POST":
            n = int((body or {}).get("version", 0))
            files = self.files_of(id_, n)
            if files is None:
                return 404, {"error": "not_found", "detail": "no such version"}, "application/json"
            new = found["version"] + 1
            self.versions[id_].append({"n": new, "author": "operator", "label": f"Restored version {n}", "session_id": None, "created_at": stamp(0), "files": dict(files)})
            found["version"] = new
            found["updated_at"] = stamp(0)
            return 200, {"version": self.version_view(id_, self.versions[id_][-1], True)}, "application/json"
        return 404, {"error": "not_found", "detail": "Not Found"}, "application/json"

    # -- comments -------------------------------------------------------------------------------

    def comment_event(self, id_: str, thread: str, change: str, author: str = "operator") -> None:
        self.comment_events.append({"id": id_, "thread_id": thread, "change": change, "author": author, "scope": "chat", "scope_id": self.session_id})

    def deliver(self, id_: str, thread: dict[str, Any], message: dict[str, Any], session_id: str | None) -> dict[str, Any]:
        if self.delivery == "no_chat":
            return {"sent": False, "error": "no_chat", "detail": "this artifact has no chat to send the comment to; name one"}
        if self.delivery == "refused":
            return {"sent": False, "error": "refused", "detail": "the chat is archived"}
        message["sent_to_agent"] = True
        message["session_id"] = session_id or self.session_id
        self.comment_event(id_, thread["id"], "sent")
        return {"sent": True, "session_id": message["session_id"], "run_id": "run-1"}

    def agent_replies(self, id_: str, thread_id: str, text: str, resolve: bool = False) -> dict[str, Any]:
        """The agent answering a thread, as ArtifactCommentReply does."""
        thread = next(item for item in self.threads[id_] if item["id"] == thread_id)
        thread["messages"].append({"id": f"m{sum(len(item['messages']) for item in self.threads[id_]) + 1}", "author": "agent", "text": text, "created_at": stamp(0), "sent_to_agent": False, "session_id": self.session_id})
        if resolve:
            thread["status"] = "resolved"
        thread["updated_at"] = stamp(0)
        self.comment_event(id_, thread_id, "replied", "agent")
        return thread

    def comments(self, id_: str, method: str, rest: list[str], query: dict[str, str], data: dict[str, Any]) -> tuple[int, Any, str]:
        threads = self.threads.setdefault(id_, [])
        live = self.artifacts[id_]["version"]

        def message(text: str) -> dict[str, Any]:
            return {"id": f"m{sum(len(item['messages']) for item in threads) + 1}", "author": "operator", "text": text.strip(), "created_at": stamp(0), "sent_to_agent": False, "session_id": None}

        def send(thread: dict[str, Any], said: dict[str, Any], wanted: bool) -> tuple[int, Any, str]:
            delivery = self.deliver(id_, thread, said, data.get("session_id")) if wanted else None
            return 200, {"thread": thread, "delivery": delivery}, "application/json"

        if not rest:
            if method == "GET":
                status = query.get("status", "all")
                return 200, {"threads": [item for item in threads if status == "all" or item["status"] == status]}, "application/json"
            if method == "POST":
                text = str(data.get("text") or "")
                if not text.strip():
                    return 400, {"detail": "a comment needs some text"}, "application/json"
                anchor = dict(data.get("anchor") or {})
                unknown = set(anchor) - {"file", "address", "words", "x", "y", "version"}
                if unknown:
                    return 422, {"detail": f"unknown anchor keys {sorted(unknown)}"}, "application/json"
                if anchor.get("address"):
                    # An element of an artboard by its place in the page, or one of the canvas by its id.
                    if not re.fullmatch(r"[A-Za-z0-9_.~()!*'%-]{1,200}\.html#\d{1,4}:\d{1,2}(?:/\d{1,2}){0,8}|canvas\.json#[A-Za-z0-9_-]{1,64}", anchor["address"]):
                        return 400, {"detail": "the address is not of the form <file>#<tid>:<path> or canvas.json#<element id>"}, "application/json"
                    anchor["file"] = unquote(anchor["address"].split("#", 1)[0])
                    if not (0 <= anchor.get("x", 0) <= 1 and 0 <= anchor.get("y", 0) <= 1):
                        return 400, {"detail": "with an address, x and y are fractions of the element's box"}, "application/json"
                anchor["version"] = int(anchor.get("version", live))
                if anchor["version"] > live:
                    return 400, {"detail": "the anchor's version is one the artifact has had"}, "application/json"
                said = message(text)
                thread = {"id": f"t{len(threads) + 1}", "artifact_id": id_, "anchor": anchor, "status": "open", "created_at": stamp(0), "updated_at": stamp(0), "messages": [said]}
                threads.append(thread)
                self.comment_event(id_, thread["id"], "created")
                return send(thread, said, bool(data.get("send_to_agent")) or bool(MENTION.search(text)))
            return 405, {"detail": "Method Not Allowed"}, "application/json"
        thread = next((item for item in threads if item["id"] == rest[0]), None)
        if thread is None:
            return 404, {"detail": "no such artifact or thread"}, "application/json"
        if rest[1:] == ["messages"] and method == "POST":
            text = str(data.get("text") or "")
            said = message(text)
            thread["messages"].append(said)
            thread["status"] = "open"
            thread["updated_at"] = stamp(0)
            self.comment_event(id_, thread["id"], "replied")
            return send(thread, said, bool(data.get("send_to_agent")) or bool(MENTION.search(text)))
        if rest[1:] == ["send"] and method == "POST":
            mine = [item for item in thread["messages"] if item["author"] == "operator"]
            said = next((item for item in mine if item["id"] == data.get("message_id")), None) if data.get("message_id") else (mine[-1] if mine else None)
            if said is None:
                return 404, {"detail": "no such message of the operator's in this thread"}, "application/json"
            if said["sent_to_agent"]:
                return 409, {"detail": "that message has gone to the agent already"}, "application/json"
            return send(thread, said, True)
        if not rest[1:] and method == "PATCH":
            status = data.get("status")
            if status not in ("open", "resolved"):
                return 422, {"detail": "status is open or resolved"}, "application/json"
            thread["status"] = status
            thread["updated_at"] = stamp(0)
            self.comment_event(id_, thread["id"], "resolved" if status == "resolved" else "reopened")
            return 200, {"thread": thread}, "application/json"
        if not rest[1:] and method == "DELETE":
            threads.remove(thread)
            self.comment_event(id_, thread["id"], "deleted")
            return 200, {"ok": True}, "application/json"
        return 404, {"detail": "Not Found"}, "application/json"

    # -- export ---------------------------------------------------------------------------------

    def export(self, found: dict[str, Any], data: dict[str, Any]) -> tuple[int, Any, str] | tuple[int, Any, str, dict[str, str]]:
        self.exports.append(data)
        kind = data.get("format")
        if kind not in ("png", "pdf", "svg", "html", "zip"):
            return 422, {"detail": "format is one of png, pdf, svg, html, zip"}, "application/json"
        if self.export_refusal and kind in ("png", "pdf", "svg"):
            return self.export_refusal[0], self.export_refusal[1], "application/json"
        if data.get("whole_canvas") and kind not in ("png", "pdf", "svg"):
            return 400, {"error": "export", "detail": "the whole canvas is exported as png, pdf or svg"}, "application/json"
        if data.get("element") is not None and (kind not in ("png", "svg") or len(data.get("paths") or []) != 1 or not re.fullmatch(r"\d{1,4}(?:/\d{1,4}){0,60}", str(data["element"]))):
            return 400, {"error": "export", "detail": "one element is exported as png or svg, from one artboard"}, "application/json"
        files = self.files_of(found["id"], "live") or {}
        name = re.sub(r"[^a-z0-9]+", "-", found["title"].lower()).strip("-") or "artifact"
        version = found["version"]
        paths = data.get("paths") or []
        part = f"-{paths[0].rsplit('/', 1)[-1].removesuffix('.html').lower()}" if len(paths) == 1 else ""
        notes: list[str] = []
        several = found["type"] == "design" and not paths and not data.get("whole_canvas") and kind in ("png", "svg", "html")
        if kind == "zip" or several:
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w") as archive:
                if kind == "zip":
                    for path, sha in files.items():
                        archive.writestr(f"{name}/{path}", self.blobs[sha])
                else:
                    for path in files:
                        if path.endswith(".html"):
                            archive.writestr(path.replace(".html", f".{kind}"), tiny_png() if kind == "png" else b"<svg/>" if kind == "svg" else self.blobs[files[path]])
            payload, mime, filename = buffer.getvalue(), "application/zip", f"{name}-v{version}.zip"
        elif kind == "png":
            payload, mime, filename = tiny_png(), "image/png", f"{name}{part}-v{version}.png"
            if float(data.get("scale", 2)) > 1:
                notes.append("Cart.html was drawn at scale 1.5, the most a picture of its size can take")
        elif kind == "pdf":
            payload, mime, filename = tiny_pdf(), "application/pdf", f"{name}{part}-v{version}.pdf"
        elif kind == "svg":
            payload, mime, filename = b'<svg xmlns="http://www.w3.org/2000/svg" width="2" height="2"/>', "image/svg+xml", f"{name}{part}-v{version}.svg"
        else:
            source = next((self.blobs[sha] for path, sha in files.items() if path.endswith(".html")), b"<!doctype html>")
            payload, mime, filename = source, "text/html", f"{name}{part}-v{version}.html"
        headers = {"Content-Disposition": f'attachment; filename="{filename}"', "X-Artifact-Version": str(version), "Cache-Control": "no-store"}
        if notes:
            headers["X-Export-Notes"] = json.dumps(notes)
        return 200, payload, mime, headers

    def handle(self, route) -> bool:  # type: ignore[no-untyped-def]
        """Answer a Playwright route when it is an artifact route; ``False`` leaves it to the caller."""
        request = route.request
        body: Any = None
        if request.method in ("POST", "PUT", "PATCH") and request.post_data:
            kind = request.headers.get("content-type", "")
            if kind.startswith("multipart/form-data"):
                body = form_fields(request.post_data_buffer or b"", kind)
            else:
                try:
                    body = json.loads(request.post_data)
                except ValueError:
                    body = None
        answered = self.answer(request.method, request.url, body)
        if answered is None:
            return False
        status, value, mime = answered[:3]
        headers = answered[3] if len(answered) > 3 else None
        route.fulfill(status=status, content_type=mime, headers=headers, body=value if isinstance(value, (str, bytes)) else json.dumps(value))
        return True


def form_fields(data: bytes, content_type: str) -> dict[str, Any]:
    """The text fields of a multipart form, by name; a file field by its file name only."""
    match = re.search(r"boundary=([^;]+)", content_type)
    if not match:
        return {}
    out: dict[str, Any] = {}
    for part in data.split(b"--" + match.group(1).strip('"').encode()):
        head, _, rest = part.partition(b"\r\n\r\n")
        named = re.search(rb'name="([^"]+)"(?:; filename="([^"]*)")?', head)
        if not named:
            continue
        value = rest.rsplit(b"\r\n", 1)[0]
        out[named.group(1).decode()] = named.group(2).decode() if named.group(2) is not None else value.decode("utf-8", "replace")
    return out


def sample_files(spec: str) -> list[str]:
    """The files a ``CANVAS_SAMPLES`` list names: each entry a JSON file, or a folder whose ``*.json``
    are taken (not the ``*.canvas.json`` beside them, which are the same canvases alone)."""
    out: list[str] = []
    for entry in filter(None, spec.split(",")):
        if os.path.isdir(entry):
            out += sorted(str(found) for found in Path(entry).glob("*.json") if not found.name.endswith(".canvas.json"))
        else:
            out.append(entry)
    return out


__all__ = ["ArtifactStub", "BOARD", "OLD_CANVAS", "SUPPORT_JS", "sample_files"]
