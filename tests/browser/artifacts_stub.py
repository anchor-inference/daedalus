"""The artifact routes for the browser checks, answered the way the written contract says they are.

Two artifacts of one chat: a page (an ``index.html`` and its stylesheet, three versions) and a design
(``canvas.json`` with four artboards on two rows, a title note and a sticky, and a second page of the
design with one more artboard; two versions). The frames are served by a door of their own on another
port of 127.0.0.1, as the host's services listener serves ``/a/<token>/<path>``: the same sandbox and
content security policy headers, the frame base from ``GET /api/artifacts/{id}/frame``, and a small
``support.js`` for any folder that has none, which speaks the bridge (``ready``, ``error``, ``tweaks``).
The token is the stub's own plain encoding, not a signature: what is under test is the app's side.

With ``whiteboard=True`` a third artifact joins them: a whiteboard whose ``board.json`` holds cards in a
group, edges, a picture asset (``_blob/<id>``, read through ``GET /api/artifacts/{id}/assets/{asset}``)
and a node that shows the pricing page live. Saving it goes through ``publish`` with the per-file
conflict rule (409 when ``board.json`` changed since the base), and ``/api/canvas-links/<old id>``
answers which whiteboard an old canvas became. ``WHITEBOARD_BOARDS``, a comma list of JSON files, adds
more whiteboards: each file is a board (``{nodes, edges}``) or ``{"title", "board", "assets": [{"id",
"name", "content_type", "base64"}]}``, so a board exported from a database copy can be looked at here.
Such files are for a scratch run and never belong in the tree.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

NOW = datetime.now(UTC)

SANDBOX = "allow-scripts allow-forms allow-popups allow-popups-to-escape-sandbox"

SUPPORT_JS = """(function () {
  function post(message) { message.dae = 1; try { parent.postMessage(message, "*"); } catch (e) {} }
  function apply(values) { for (var name in values) document.documentElement.style.setProperty(name, values[name]); }
  window.addEventListener("message", function (event) {
    var data = event.data;
    if (event.source !== parent || !data || data.dae !== 1) return;
    if (data.type === "tweaks" && data.values) apply(data.values);
  });
  window.addEventListener("error", function (event) { post({ type: "error", message: String(event.message || "error"), source: event.filename || "", line: event.lineno || null }); });
  window.addEventListener("unhandledrejection", function (event) { post({ type: "error", message: String(event.reason), source: "", line: null }); });
  var original = console.error;
  console.error = function () { post({ type: "error", message: [].map.call(arguments, String).join(" "), source: "", line: null }); return original.apply(console, arguments); };
  document.addEventListener("DOMContentLoaded", function () {
    var block = document.getElementById("tweaks"), tweaks = null;
    if (block) { try { tweaks = JSON.parse(block.textContent); } catch (e) { tweaks = null; } }
    if (tweaks) { var start = {}; for (var name in tweaks) if (tweaks[name] && tweaks[name].default != null) start[name] = String(tweaks[name].default); apply(start); }
    post({ type: "ready", title: document.title, size: { w: innerWidth, h: innerHeight }, tweaks: tweaks });
  });
})();
"""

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
    '<p style="color:#6b6b70;margin:0">Order NW-20418 is on its way.</p></div>',
)

OLD_CART = desktop("Old cart", 0, '<section><h1 style="margin:0;font-size:40px">Cart (first draft)</h1></section>' + summary("Checkout"))

DESIGN_INDEX_V1 = {
    "v": 1,
    "title": "Checkout flow",
    "launch": {"view": "canvas"},
    "boards": {
        "Cart.html": {"x": 0, "y": 0, "w": 1280, "h": 800, "title": "Cart"},
        "Shipping.html": {"x": 1360, "y": 0, "w": 1280, "h": 800, "title": "Shipping"},
    },
    "order": ["Cart.html", "Shipping.html"],
    "notes": {"t1": {"x": 0, "y": -300, "text": "Checkout, desktop", "kind": "title", "maxW": 2640}},
}

DESIGN_INDEX_V2 = {
    "v": 1,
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
    "order": ["Cart.html", "Shipping.html", "Payment.html", "Done.html", "archive/OldCart.html"],
    "notes": {
        "t1": {"x": 0, "y": -300, "text": "Checkout, desktop and phone", "kind": "title", "maxW": 2640},
        "n1": {"x": 960, "y": 920, "w": 300, "text": "Phone frames follow the same steps; Payment is interactive so the button can be tried.", "fill": "yellow"},
    },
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
"""The picture an asset node of the seeded whiteboard shows."""

BOARD = {
    "nodes": [
        {"id": "grp", "type": "group", "label": "Launch plan", "x": -40, "y": -60, "width": 760, "height": 300, "color": "5"},
        {"id": "idea", "type": "text", "text": "## Idea\nA pricing page for the team plan", "x": 0, "y": 0, "width": 280, "height": 120},
        {"id": "draft", "type": "text", "text": "**Draft** the page", "x": 400, "y": 0, "width": 280, "height": 120, "color": "4"},
        {"id": "pic", "type": "file", "file": "_blob/as7mock", "x": 0, "y": 320, "width": 320, "height": 180},
        {"id": "live", "type": "artifact", "artifact": "pg7k2m", "x": 820, "y": -60, "width": 640, "height": 420},
    ],
    "edges": [
        {"id": "e1", "fromNode": "idea", "fromSide": "right", "toNode": "draft", "toSide": "left", "label": "then"},
        {"id": "e2", "fromNode": "draft", "fromSide": "right", "toNode": "live", "toSide": "left"},
    ],
}
"""The seeded whiteboard: a group round two cards, a picture, and the pricing page live beside them."""

OLD_CANVAS = "0123456789abcdef0123456789abcdef"
"""The id an old canvas had, which ``/api/canvas-links`` maps to the seeded whiteboard."""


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
    WHITEBOARD = "wb5r3t"
    ASSET = "as7mock"

    def __init__(self, session_id: str, project_id: str = "proj-1", *, door: bool = True, whiteboard: bool = False) -> None:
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
        # Which whiteboard each old canvas became.
        self.canvas_links: dict[str, str] = {}
        self.publishes: list[dict[str, Any]] = []
        self.seed()
        if whiteboard:
            self.seed_whiteboards()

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

    def seed_whiteboards(self) -> None:
        self.create(self.WHITEBOARD, "whiteboard", "Launch board", 30)
        self.assets[self.WHITEBOARD] = {self.ASSET: ("preview.svg", "image/svg+xml", PICTURE.encode())}
        self.commit(self.WHITEBOARD, {"board.json": board_text(BOARD)}, minutes=5)
        self.canvas_links[OLD_CANVAS] = self.WHITEBOARD
        for number, path in enumerate(filter(None, os.environ.get("WHITEBOARD_BOARDS", "").split(",")), start=1):
            loaded = json.loads(open(path, encoding="utf-8").read())
            board = loaded if "nodes" in loaded else loaded.get("board", {"nodes": [], "edges": []})
            id_ = f"wbextra{number}"
            self.create(id_, "whiteboard", str(loaded.get("title") or os.path.basename(path)), 1)
            self.assets[id_] = {str(item["id"]): (str(item["name"]), str(item["content_type"]), base64.b64decode(item["base64"])) for item in loaded.get("assets", [])}
            self.commit(id_, {"board.json": board_text(board)}, minutes=1)

    def agent_writes_board(self, change) -> int:  # type: ignore[no-untyped-def]
        """The agent saving the seeded whiteboard: ``change`` takes the live board and returns the new one."""
        files = self.files_of(self.WHITEBOARD, "live") or {}
        board = json.loads(self.blobs[files["board.json"]])
        return self.commit(self.WHITEBOARD, {"board.json": board_text(change(board))}, author="agent")

    def board(self, id_: str | None = None) -> dict[str, Any]:
        files = self.files_of(id_ or self.WHITEBOARD, "live") or {}
        return json.loads(self.blobs[files["board.json"]]) if "board.json" in files else {"nodes": [], "edges": []}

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
        return {**found, "link": f"/app/artifacts/{found['id']}"}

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

    def answer(self, method: str, url: str, body: Any) -> tuple[int, Any, str] | None:
        parts = urlsplit(url)
        if parts.path.startswith("/api/canvas-links/") and method == "GET":
            old = unquote(parts.path.rsplit("/", 1)[-1])
            if old not in self.canvas_links:
                return 404, {"detail": "no whiteboard was made from that canvas"}, "application/json"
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
                return 200, {"ok": True}, "application/json"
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
            base = int(data.get("base_version", -1))
            live = self.files_of(id_, "live") or {}
            before = self.files_of(id_, base) if base else {}
            if before is None or base > found["version"]:
                return 400, {"detail": f"base_version {base} is not a version of this artifact"}, "application/json"
            changed = sorted(path for path in data.get("files", {}) if live.get(path) != before.get(path))
            if changed:
                return 409, {"error": "conflict", "live_version": found["version"], "files": changed, "detail": f"changed since your version: {', '.join(changed)}"}, "application/json"
            self.commit(id_, data.get("files", {}), author="operator", label=data.get("label"))
            return 200, {"version": self.version_view(id_, self.versions[id_][-1], True), "warnings": []}, "application/json"
        if rest[1:] == ["assets"] and method == "GET":
            return 200, {"assets": [{"id": key, "name": name, "content_type": mime, "size": len(data), "created_at": found["created_at"], "url": f"_blob/{key}"} for key, (name, mime, data) in self.assets.get(id_, {}).items()]}, "application/json"
        if len(rest) == 3 and rest[1] == "assets" and method == "GET":
            item = self.assets.get(id_, {}).get(rest[2])
            if item is None:
                return 404, {"error": "not_found", "detail": "no such asset"}, "application/json"
            return 200, item[2], item[1]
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

    def handle(self, route) -> bool:  # type: ignore[no-untyped-def]
        """Answer a Playwright route when it is an artifact route; ``False`` leaves it to the caller."""
        request = route.request
        body = None
        if request.method in ("POST", "PUT", "PATCH") and request.post_data:
            body = json.loads(request.post_data)
        answered = self.answer(request.method, request.url, body)
        if answered is None:
            return False
        status, value, mime = answered
        route.fulfill(status=status, content_type=mime, body=value if isinstance(value, (str, bytes)) else json.dumps(value))
        return True


def board_text(board: dict[str, Any]) -> str:
    """board.json as the host and the app write it: one item per line, tabs, no newline at the end."""
    def item(entry: dict[str, Any]) -> str:
        if not any(isinstance(value, (dict, list)) for value in entry.values()):
            return "\t\t" + json.dumps(entry, ensure_ascii=False, separators=(",", ":"))
        inner = ",\n".join(f"\t\t\t{json.dumps(key)}:{json.dumps(value, ensure_ascii=False, separators=(',', ':'))}" for key, value in entry.items())
        return "\t\t{\n" + inner + "\n\t\t}"
    lines = [f'\t"{key}":[\n' + ",\n".join(item(entry) for entry in board.get(key, [])) + "\n\t]" if board.get(key) else f'\t"{key}":[]' for key in ("nodes", "edges")]
    return "{\n" + ",\n".join(lines) + "\n}"


__all__ = ["ArtifactStub", "OLD_CANVAS", "SUPPORT_JS", "board_text"]
