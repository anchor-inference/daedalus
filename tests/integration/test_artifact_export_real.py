"""Artifact exports and the agent's check against a real headless Chromium, loading the artifact
through the real services door on this machine's loopback.

Needs ``DAEDALUS_INTEGRATION=1`` and Playwright's headless shell (``playwright install chromium``).
Run it under a memory cap: ``systemd-run --user --scope -p MemoryMax=4G -p MemorySwapMax=0``. With
``ARTIFACT_EXPORT_SAMPLES=<folder>`` the exported files are also written there to be looked at.
"""

from __future__ import annotations

import asyncio
import io
import os
import zipfile
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from daedalus.artifacts import export as artifact_export
from daedalus.config import RuntimeConfig, Settings
from daedalus.extensions.api import build_app
from daedalus.extensions.api_page_check import QuietServer, bind_free
from daedalus.extensions.api_services_door import ServicesDoor
from daedalus.host import toolchain
from daedalus.host.session_runner import SessionManager
from daedalus.stores.artifacts import store_for
from daedalus.stores.database import Database
from daedalus.stores.notes import Scope
from tests.unit.test_projects import _app

pytestmark = [
    pytest.mark.skipif(os.environ.get("DAEDALUS_INTEGRATION") != "1", reason="set DAEDALUS_INTEGRATION=1 to run"),
    pytest.mark.skipif(toolchain.status("playwright") != "ok", reason="no Playwright with a headless Chromium here"),
]

ACCENT = (232, 37, 26)
MAIN = """<!doctype html>
<html lang="en">
<head>
<script src="./support.js"></script>
<meta charset="utf-8">
<title>Main</title>
<script type="application/json" id="tweaks">{"--accent":{"editor":"color","default":"#e8251a","label":"Accent"}}</script>
<link rel="stylesheet" href="styles/base.css">
<style>body{margin:0}</style>
</head>
<body style="width:1280px;height:800px;background:#ffffff">
  <div id="swatch" style="position:absolute;left:0;top:0;width:200px;height:200px;background:var(--accent)"></div>
  <h1 style="position:absolute;left:260px;top:40px;margin:0;font-size:48px">Board one</h1>
  <img src="_blob/__ASSET__" alt="logo" style="position:absolute;left:260px;top:140px;width:64px;height:64px">
  <div class="card" style="position:absolute;left:260px;top:240px;width:400px;height:120px">A card styled from a linked sheet</div>
  <a href="Phone.html" style="position:absolute;left:260px;top:400px">To the phone</a>
</body>
</html>
"""
PHONE = """<!doctype html>
<html lang="en">
<head>
<script src="./support.js"></script>
<meta charset="utf-8">
<title>Phone</title>
</head>
<body style="margin:0;width:390px;background:#f4f1ea">
  <p style="margin:0;padding:24px;font-size:20px">Phone board</p>
  <div style="height:1200px;background:#2a6f97"></div>
  <img src="https://example.invalid/tracker.png" alt="">
  <script>console.error("boom from the phone board"); window.open("http://127.0.0.1:9/secret");</script>
</body>
</html>
"""
CSS = ".card{background:#1d3557;color:#fff;font:600 20px/1.4 sans-serif;padding:16px;box-sizing:border-box}\n"
INDEX = """{"v":1,"title":"Shop","pages":[{"id":"p1","name":"Flows"}],
 "boards":{"Main.html":{"x":0,"y":0,"w":1280,"h":800,"title":"Landing","page":"p1"},
           "Phone.html":{"x":1360,"y":0,"w":390,"h":844,"title":"Phone","page":"p1"}},
 "order":["Main.html","Phone.html"],
 "notes":{"t1":{"x":0,"y":-160,"text":"Checkout flow","kind":"title","maxW":1750},
          "n1":{"x":1830,"y":0,"w":240,"text":"Why this layout: the phone shows the same card.","fill":"yellow"}}}
"""


def _png() -> bytes:
    from PIL import Image

    picture = Image.new("RGB", (8, 8), (40, 160, 90))
    out = io.BytesIO()
    picture.save(out, format="PNG")
    return out.getvalue()


@pytest.fixture
async def door(settings: Settings, config: RuntimeConfig, db: Database) -> AsyncIterator[SessionManager]:
    manager = SessionManager(settings, config, db=db)
    await manager.start()
    sock = bind_free(18760, 18799, "127.0.0.1", set())
    settings.api_host = "127.0.0.1"
    settings.services_door_port = int(sock.getsockname()[1])
    import uvicorn

    api = build_app(_app(settings, config, db, manager), "tok")  # type: ignore[arg-type]
    server = QuietServer(uvicorn.Config(ServicesDoor(api), log_level="warning", access_log=False, lifespan="off"))
    task = asyncio.create_task(server.serve(sockets=[sock]))
    while not server.started:
        assert not task.done(), "the door did not start"
        await asyncio.sleep(0.02)
    try:
        yield manager
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, 10)
        sock.close()
        await manager.close()


async def _design(manager: SessionManager) -> dict[str, Any]:
    chat = (await manager.create_session("Chat")).session.id
    store = store_for(manager)
    made = await store.create("design", "Shop", Scope("chat", chat))
    asset = await store.add_asset(made["id"], _png(), "logo.png")
    files = {"canvas.json": INDEX, "Main.html": MAIN.replace("__ASSET__", asset["id"]), "Phone.html": PHONE, "styles/base.css": CSS}
    await store.publish_files(made["id"], 0, {path: text.encode() for path, text in files.items()}, author="agent")
    return made


def _keep(name: str, data: bytes) -> None:
    folder = os.environ.get("ARTIFACT_EXPORT_SAMPLES")
    if folder:
        Path(folder).mkdir(parents=True, exist_ok=True)
        (Path(folder) / name).write_bytes(data)


def _pixel(data: bytes, x: int, y: int) -> tuple[int, int, int]:
    from PIL import Image

    return Image.open(io.BytesIO(data)).convert("RGB").getpixel((x, y))  # type: ignore[return-value]


def _close(found: tuple[int, int, int], wanted: tuple[int, int, int]) -> bool:
    return all(abs(a - b) <= 6 for a, b in zip(found, wanted, strict=True))


async def test_every_format_renders_what_the_door_serves(door: SessionManager) -> None:
    from PIL import Image
    from pypdf import PdfReader

    made = await _design(door)
    exporter = artifact_export.exporter_for(door)
    Request = artifact_export.Request

    board = await exporter.export(made["id"], Request("png", paths=["Main.html"], scale=2))
    _keep(board.filename, board.data)
    assert board.filename == "shop-landing-v1.png" and board.content_type == "image/png"
    assert Image.open(io.BytesIO(board.data)).size == (2560, 1600)
    assert _close(_pixel(board.data, 100, 100), ACCENT), "the tweak's default reached the swatch through the runtime"
    assert _close(_pixel(board.data, 2 * 260 + 40, 2 * 140 + 40), (40, 160, 90)), "the uploaded asset was drawn"
    assert _close(_pixel(board.data, 2 * 260 + 10, 2 * 240 + 100), (0x1D, 0x35, 0x57)), "the linked style sheet applied"

    canvas = await exporter.export(made["id"], Request("png", whole_canvas=True, scale=1))
    _keep("canvas-" + canvas.filename, canvas.data)
    width, height = Image.open(io.BytesIO(canvas.data)).size
    assert width >= 1280 + 80 + 390 + 80 + 240 and height >= 160 + 844
    assert canvas.notes == [], canvas.notes

    pdf = await exporter.export(made["id"], Request("pdf"))
    _keep(pdf.filename, pdf.data)
    reader = PdfReader(io.BytesIO(pdf.data))
    assert len(reader.pages) == 2
    box = reader.pages[0].mediabox
    assert (round(float(box.width)), round(float(box.height))) == (960, 600), "1280 by 800 CSS pixels in points"
    assert "Board one" in reader.pages[0].extract_text(), "vector text that can be selected"
    assert "Phone board" in reader.pages[1].extract_text()
    links = [annotation.get_object()["/A"] for annotation in reader.pages[0].get("/Annots") or []]
    assert links and all(link["/S"] == "/GoTo" for link in links), "the link to the phone board jumps to its page"
    assert b"/a/" not in pdf.data

    svg = await exporter.export(made["id"], Request("svg", paths=["Main.html"]))
    _keep(svg.filename, svg.data)
    text = svg.data.decode()
    assert text.startswith("<svg") and "<text" in text and "Board one" in text and "foreignObject" not in text
    assert "/a/" not in text and "data:image/png;base64," in text and 'href="Phone.html"' in text, "nothing points back at the signed address"

    single = await exporter.export(made["id"], Request("html", paths=["Main.html"]))
    _keep(single.filename, single.data)
    page = single.data.decode()
    assert "data:image/png;base64," in page and "_blob/" not in page and ".card{background:#1d3557" in page and "__daeCapture" in page

    bundle = await exporter.export(made["id"], Request("zip"))
    _keep(bundle.filename, bundle.data)
    names = zipfile.ZipFile(io.BytesIO(bundle.data)).namelist()
    assert {"shop-v1/canvas.json", "shop-v1/Main.html", "shop-v1/support.js", "shop-v1/README.txt"} <= set(names)


async def test_the_check_reports_overflow_errors_and_refused_requests(door: SessionManager) -> None:
    made = await _design(door)
    checked = await artifact_export.exporter_for(door).check(made["id"], None, screenshot=True)
    looks = {look.path: look for look in checked.looks}
    main, phone = looks["Main.html"], looks["Phone.html"]
    assert main.console == [] and main.failed == [] and main.blocked == [], (main.console, main.failed, main.blocked)
    assert main.shot is not None and main.shot.startswith(b"\x89PNG")
    assert artifact_export.overflow(checked.targets[0], main) == ""
    assert "too tall" in artifact_export.overflow(checked.targets[1], phone)
    assert any("boom from the phone board" in line for line in phone.console)
    assert any("example.invalid" in line for line in phone.blocked), phone.blocked
    assert any("127.0.0.1:9" in line for line in phone.blocked), "the popup to another local address was refused"
    _keep("check-phone.png", phone.shot or b"")


async def test_a_page_is_rendered_as_tall_as_its_content(door: SessionManager) -> None:
    from PIL import Image
    from pypdf import PdfReader

    chat = (await door.create_session("Chat")).session.id
    store = store_for(door)
    made = await store.create("page", "Отчёт", Scope("chat", chat))
    page = ('<!doctype html><html><head><script src="./support.js"></script><meta charset="utf-8"><title>Report</title></head>'
            '<body style="margin:0"><h1 style="margin:0;height:200px">Quarterly report</h1><div style="height:1800px;background:#2a6f97"></div></body></html>')
    await store.publish_files(made["id"], 0, {"index.html": page.encode()}, author="agent")
    exporter = artifact_export.exporter_for(door)

    picture = await exporter.export(made["id"], artifact_export.Request("png", scale=1))
    _keep("page-" + picture.filename, picture.data)
    assert picture.filename == "otchet-v1.png" and Image.open(io.BytesIO(picture.data)).size == (1280, 2000)
    whole = await exporter.export(made["id"], artifact_export.Request("pdf"))
    first = PdfReader(io.BytesIO(whole.data)).pages
    assert len(first) == 1 and round(float(first[0].mediabox.height)) == 1500, "one page, 2000 CSS pixels tall"
    sheets = await exporter.export(made["id"], artifact_export.Request("pdf", paper="a4"))
    _keep("page-a4-" + sheets.filename, sheets.data)
    pages = PdfReader(io.BytesIO(sheets.data)).pages
    assert len(pages) >= 2 and abs(float(pages[0].mediabox.width) - 595.3) < 1 and "Quarterly report" in pages[0].extract_text()
