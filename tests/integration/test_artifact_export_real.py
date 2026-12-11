"""Artifact exports and the agent's check against a real headless Chromium, loading the artifact
through the real services door on this machine's loopback.

Needs ``DAEDALUS_INTEGRATION=1`` and Playwright's headless shell (``playwright install chromium``).
Run it under a memory cap: ``systemd-run --user --scope -p MemoryMax=4G -p MemorySwapMax=0``. With
``ARTIFACT_EXPORT_SAMPLES=<folder>`` the exported files are also written there to be looked at.

The whole canvas is drawn by the app's build, which these tests do not have: they bring a stand-in
for its canvas renderer, a page and one script that keep the renderer's side of the contract
(``window.__DAE_RENDER__`` in, frames and ``window.__daeComposed`` out) and nothing more.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import os
import re
import zipfile
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

import pytest

from daedalus.artifacts import export as artifact_export
from daedalus.artifacts import render
from daedalus.artifacts.bundle import ExportError
from daedalus.config import RuntimeConfig, Settings
from daedalus.extensions.api import build_app
from daedalus.extensions.api_page_check import QuietServer, bind_free
from daedalus.extensions.api_services_door import ServicesDoor
from daedalus.host import toolchain
from daedalus.host.session_runner import SessionManager
from daedalus.stores.artifacts import store_for
from daedalus.stores.database import Database
from daedalus.stores.notes import Scope
from tests.unit.test_artifact_export import canvas_json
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
INDEX: dict[str, Any] = {
    "title": "Shop", "pages": [{"id": "p1", "name": "Flows"}, {"id": "p2", "name": "Wide"}, {"id": "p3", "name": "Probe"}],
    "boards": {"Main.html": {"x": 0, "y": 0, "w": 1280, "h": 800, "title": "Landing", "page": "p1"},
               "Phone.html": {"x": 1360, "y": 0, "w": 390, "h": 844, "title": "Phone", "page": "p1", "radius": 24}},
    "order": ["Main.html", "Phone.html"],
    "elements": {
        "t1": {"type": "text", "page": "p1", "x": 0, "y": -160, "w": 600, "text": "Checkout flow"},
        "s1": {"type": "sticky", "page": "p1", "x": 1830, "y": 0, "w": 240, "h": 160, "text": "Why </script><b>this</b> layout"},
        "probe": {"type": "sticky", "page": "p3", "x": 0, "y": 0, "w": 240, "h": 160, "text": "reaches out"},
        "far1": {"type": "sticky", "page": "p2", "x": 0, "y": 0, "w": 200, "h": 200, "text": "left edge"},
        "far2": {"type": "sticky", "page": "p2", "x": 9000, "y": 0, "w": 200, "h": 200, "text": "right edge"},
    },
}
PAD = 40
"""The room the stand-in leaves around what it draws."""
STICKY = (245, 217, 10)
DARK, LIGHT = (16, 18, 20), (242, 242, 240)
RENDER_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>canvas</title>
<script defer src="/app/assets/render.js"></script>
</head>
<body></body>
</html>
"""
RENDER_JS = r"""(() => {
  const data = window.__DAE_RENDER__;
  const canvas = data.canvas;
  const first = canvas.pages && canvas.pages.length ? canvas.pages[0].id : "";
  const shown = (id, item) => (!data.page || (item.page || first) === data.page) && (!data.only || data.only.includes(id));
  const boards = Object.entries(canvas.boards || {}).filter(([path, board]) => data.files.includes(path) && shown(path, board));
  const elements = Object.entries(canvas.elements || {}).filter(([id, element]) => shown(id, element));
  const boxes = boards.map(([, board]) => board).concat(elements.map(([, element]) => element));
  const left = Math.min(...boxes.map((box) => box.x)) - PAD;
  const top = Math.min(...boxes.map((box) => box.y)) - PAD;
  const width = Math.max(...boxes.map((box) => box.x + box.w)) + PAD - left;
  const height = Math.max(...boxes.map((box) => box.y + (box.h || 60))) + PAD - top;
  const place = (node, box) => `position:absolute;left:${box.x - left}px;top:${box.y - top}px;width:${box.w}px;height:${box.h || 60}px;`;
  document.documentElement.style.background = data.theme === "dark" ? "#101214" : "#f2f2f0";
  document.body.style.cssText = `margin:0;position:relative;overflow:hidden;width:${width}px;height:${height}px;font:16px sans-serif`;
  const probes = [];
  for (const [id, element] of elements) {
    const drawn = document.body.appendChild(document.createElement("div"));
    drawn.textContent = element.text || "";
    drawn.style.cssText = place(drawn, element) + "background:#f5d90a;color:#111111";
    if (id !== "probe") continue;
    probes.push(fetch("http://127.0.0.1:9/secret").then(() => { drawn.textContent = "REACHED"; }, () => {}));
    probes.push(fetch("/app/..%2f..%2foutside.txt").then((answer) => answer.text()).then((text) => { drawn.textContent = text; }, () => {}));
  }
  const waiting = new Set();
  const unready = [];
  const frames = boards.map(([path, board], number) => {
    const holder = document.body.appendChild(document.createElement("div"));
    holder.id = `dae-board-${number}`;
    holder.style.cssText = place(holder, board) + "background:#ffffff";
    const frame = holder.appendChild(document.createElement("iframe"));
    frame.setAttribute("sandbox", "allow-scripts allow-forms allow-popups allow-popups-to-escape-sandbox");
    frame.setAttribute("scrolling", "no");
    frame.style.cssText = "display:block;border:0;width:100%;height:100%";
    frame.dataset.path = path;
    frame.addEventListener("load", () => frame.contentWindow.postMessage({ dae: 1, type: "capture" }, "*"));
    frame.src = data.base + encodeURI(path) + "?dae-capture";
    waiting.add(frame);
    return { path, x: board.x - left, y: board.y - top, w: board.w, h: board.h, id: holder.id };
  });
  let done = false;
  const finish = () => {
    if (done) return;
    done = true;
    const missing = unready.concat(Array.from(waiting, (frame) => frame.dataset.path));
    Promise.all(probes).then(() => { window.__daeComposed = { total: frames.length, missing, width, height, boards: frames }; });
  };
  addEventListener("message", (event) => {
    const frame = Array.from(waiting).find((each) => each.contentWindow === event.source);
    if (!frame || !event.data || event.data.dae !== 1 || event.data.type !== "captured") return;
    if (!event.data.ready) unready.push(frame.dataset.path);
    waiting.delete(frame);
    if (!waiting.size) finish();
  });
  if (!waiting.size) finish();
  setTimeout(finish, 25000);
})();
""".replace("PAD", str(PAD))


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
    files = {"Main.html": MAIN.replace("__ASSET__", asset["id"]), "Phone.html": PHONE, "styles/base.css": CSS}
    await store.publish_files(made["id"], 0, {"canvas.json": canvas_json(INDEX), **{path: text.encode() for path, text in files.items()}}, author="agent")
    return made


class Watched(render.Renderer):
    """The real renderer, keeping what every load saw, refused requests included."""

    looks: list[render.Look] = []

    @contextlib.asynccontextmanager
    async def _loaded(self, *arguments: Any, **options: Any) -> AsyncIterator[tuple[Any, render.Look]]:
        async with super()._loaded(*arguments, **options) as (page, look):
            Watched.looks.append(look)
            yield page, look


@pytest.fixture
def canvas(door: SessionManager, tmp_path: Path) -> artifact_export.Exporter:
    """An exporter whose app build is the stand-in, with a file beside the build that no request
    for a file of the build may reach."""
    dist = tmp_path / "repo" / "miniapp" / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "render.html").write_text(RENDER_HTML, encoding="utf-8")
    (dist / "assets" / "render.js").write_text(RENDER_JS, encoding="utf-8")
    (tmp_path / "repo" / "outside.txt").write_text("OUTSIDE THE BUILD", encoding="utf-8")
    Watched.looks = []
    exporter = artifact_export.Exporter(door, renderer=Watched, dist=dist)
    door.service_hooks[artifact_export.HOOK] = exporter
    return exporter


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

    # One element of the artboard, by its place among the body's children: the card.
    card = await exporter.export(made["id"], Request("png", paths=["Main.html"], scale=2, element="3"))
    _keep(card.filename, card.data)
    assert card.filename == "shop-landing-element-v1.png" and Image.open(io.BytesIO(card.data)).size == (800, 240)
    assert _close(_pixel(card.data, 4, 4), (0x1D, 0x35, 0x57)) and _close(_pixel(card.data, 795, 235), (0x1D, 0x35, 0x57)), "the card and nothing around it"
    drawn = await exporter.export(made["id"], Request("svg", paths=["Main.html"], element="3"))
    _keep(drawn.filename, drawn.data)
    cut = drawn.data.decode()
    assert 'viewBox="260 240 400 120"' in cut and "A card styled" in cut and "/a/" not in cut, cut[:300]
    with pytest.raises(render.RenderFailed, match="no element at 9/9"):
        await exporter.export(made["id"], Request("png", paths=["Main.html"], element="9/9"))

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


FLOWS = (1830 + 240 + 2 * PAD, 160 + 844 + 2 * PAD)
"""The stand-in's size for the first page: from the title's left edge to the notes' right one, and
from the title's top to the phone's bottom, with its room around."""


async def test_the_whole_canvas_is_a_picture_of_what_the_app_build_draws(door: SessionManager, canvas: artifact_export.Exporter) -> None:
    from PIL import Image

    made = await _design(door)
    Request = artifact_export.Request

    page = await canvas.export(made["id"], Request("png", whole_canvas=True, page="p1", scale=1))
    _keep("canvas-" + page.filename, page.data)
    assert page.filename == "shop-v1.png" and page.notes == [], page.notes
    assert Image.open(io.BytesIO(page.data)).size == FLOWS, "the size the page reported, not the window it was loaded in"
    assert _close(_pixel(page.data, PAD + 100, PAD + 160 + 100), ACCENT), "the artboard ran in its frame, runtime and tweaks included"
    assert _close(_pixel(page.data, PAD + 1830 + 230, PAD + 160 + 150), STICKY), "an element the build drew"
    assert _close(_pixel(page.data, 5, 5), DARK), "dark unless asked otherwise"

    chosen = await canvas.export(made["id"], Request("png", scale=2, select=["s1"], theme="light"))
    _keep("selection-" + chosen.filename, chosen.data)
    assert chosen.filename == "shop-selection-v1.png" and chosen.notes == []
    assert Image.open(io.BytesIO(chosen.data)).size == (2 * (240 + 2 * PAD), 2 * (160 + 2 * PAD)), "only the selection, cut to its box"
    assert _close(_pixel(chosen.data, 5, 5), LIGHT) and _close(_pixel(chosen.data, 2 * PAD + 400, 2 * PAD + 250), STICKY)

    wide = await canvas.export(made["id"], Request("png", whole_canvas=True, page="p2", scale=2))
    across, down = Image.open(io.BytesIO(wide.data)).size
    assert wide.notes == ["the canvas was drawn at scale 1.72, the most a picture of its size can take"], wide.notes
    assert abs(across - (9200 + 2 * PAD) * 1.72) <= 1 and abs(down - (200 + 2 * PAD) * 1.72) <= 1, "loaded again at the scale that fits"

    both = await canvas.export(made["id"], Request("png", whole_canvas=True, scale=1))
    assert both.filename == "shop-v1.zip" and zipfile.ZipFile(io.BytesIO(both.data)).namelist() == ["Flows.png", "Wide.png", "Probe.png"]


async def test_the_whole_canvas_as_pdf_and_svg_keeps_its_text_and_no_signed_address(door: SessionManager, canvas: artifact_export.Exporter) -> None:
    from pypdf import PdfReader

    made = await _design(door)
    Request = artifact_export.Request

    pdf = await canvas.export(made["id"], Request("pdf", whole_canvas=True, page="p1"))
    _keep("canvas-" + pdf.filename, pdf.data)
    reader = PdfReader(io.BytesIO(pdf.data))
    assert len(reader.pages) == 1 and pdf.notes == [], pdf.notes
    box = reader.pages[0].mediabox
    assert abs(float(box.width) - FLOWS[0] * 0.75) < 1 and abs(float(box.height) - FLOWS[1] * 0.75) < 1, "one page of the canvas's size, in points"
    words = reader.pages[0].extract_text()
    assert "Checkout flow" in words and "Why </script><b>this</b> layout" in words, "an element's text, selectable, markup in it only words"
    assert "Board one" in words, "the artboard in its frame is vector too"
    assert b"/a/" not in pdf.data and not [note for sheet in reader.pages for note in sheet.get("/Annots") or []], "the artboard's link held the signed address"

    svg = await canvas.export(made["id"], Request("svg", whole_canvas=True, page="p1"))
    _keep("canvas-" + svg.filename, svg.data)
    text = svg.data.decode()
    assert svg.content_type == "image/svg+xml" and svg.notes == [], svg.notes
    assert text.startswith("<svg") and "Checkout flow" in text and "foreignObject" not in text
    holder = re.search(r'<g\b[^>]*\sid="dae-board-0"[^>]*>', text)
    nested = re.search(rf'<svg [^>]*x="{PAD}" y="{PAD + 160}" width="1280" height="800" viewBox="0 0 1280 800">', text)
    assert holder and nested and holder.end() <= nested.start(), "the artboard's own SVG, inside the group of its frame"
    assert "Board one" in text and "Phone board" in text and 'id="b0-' in text and 'id="b1-' in text, "each artboard's ids kept apart"
    assert re.search(rf'<clipPath id="b1-frame"><rect x="{PAD + 1360}" y="{PAD + 160}" width="390" height="844" rx="24"/>', text), "the phone's round corners"
    assert "/a/" not in text and "data:image/png;base64," in text and 'href="Phone.html"' in text, "nothing points back at the signed address"
    assert len(ElementTree.fromstring(text).findall(".//{http://www.w3.org/2000/svg}svg")) == 2, "still one well-formed document, an artboard an element of it"

    part = await canvas.export(made["id"], Request("svg", select=["Phone.html", "t1"]))
    assert part.filename == "shop-selection-v1.svg" and "Phone board" in part.data.decode() and "Board one" not in part.data.decode()


async def test_the_canvas_renderer_reaches_only_its_build_and_this_render(door: SessionManager, canvas: artifact_export.Exporter) -> None:
    made = await _design(door)
    drawn = await canvas.export(made["id"], artifact_export.Request("svg", whole_canvas=True, page="p3"))
    text = drawn.data.decode()
    assert "reaches out" in text and "REACHED" not in text and "OUTSIDE THE BUILD" not in text
    refused = [line for look in Watched.looks for line in look.blocked]
    assert any("127.0.0.1:9/secret" in line for line in refused), "another local service"
    assert any("outside.txt" in line for line in refused), "a file beside the build, asked for through an escaped path"
    assert drawn.notes == ["the app's build has no ../../outside.txt, which the canvas renderer asked for"], drawn.notes

    unbuilt = artifact_export.Exporter(door, renderer=Watched, dist=canvas.dist / "nowhere")
    with pytest.raises(ExportError, match="no canvas renderer"):
        await unbuilt.export(made["id"], artifact_export.Request("png", whole_canvas=True))


BUILD = Path(__file__).resolve().parents[2] / "miniapp" / "dist"


@pytest.mark.skipif(not (BUILD / "render.html").is_file(), reason="the app is not built here (npm run build in miniapp/)")
async def test_the_apps_own_build_draws_the_canvas(door: SessionManager) -> None:
    """The renderer the app's build really ships, not the stand-in: a page of artboards and elements
    comes out as a picture with the artboard's own pixels where the index puts it, in either theme,
    and as a PDF and an SVG that keep the words and carry no signed address. With
    ``CANVAS_SAMPLES=<folder>`` every ``{title, canvas, assets}`` file there is exported too, and
    ``ARTIFACT_EXPORT_SAMPLES`` keeps what was made to be looked at."""
    import base64
    import json

    from PIL import Image
    from pypdf import PdfReader

    made = await _design(door)
    exporter = artifact_export.Exporter(door, dist=BUILD)
    door.service_hooks[artifact_export.HOOK] = exporter
    page = await exporter.export(made["id"], artifact_export.Request("png", whole_canvas=True, page="p1", scale=1))
    _keep("build-page.png", page.data)
    picture = Image.open(io.BytesIO(page.data)).convert("RGB")
    # The artboards are 1750 wide and 844 tall with a sticky beside them and a heading above.
    assert picture.width > 2070 and picture.height > 844 + 160, picture.size
    # The landing's accent square is somewhere in the picture, 200 pixels of it in a row: the artboard
    # was drawn from its own page, at its own size.
    reds = [x for x in range(picture.width) for y in (picture.height // 2,) if _close(picture.getpixel((x, y)), ACCENT)]  # type: ignore[arg-type]
    rows = [y for y in range(picture.height) if any(_close(picture.getpixel((x, y)), ACCENT) for x in range(0, picture.width, 50))]  # type: ignore[arg-type]
    assert len(rows) >= 198 or len(reds) >= 198, (len(rows), len(reds), page.notes)
    assert not any("not ready" in note or "did not" in note for note in page.notes), page.notes
    light = await exporter.export(made["id"], artifact_export.Request("png", whole_canvas=True, page="p1", scale=1, theme="light"))
    _keep("build-page-light.png", light.data)
    corner, pale = picture.getpixel((4, 4)), Image.open(io.BytesIO(light.data)).convert("RGB").getpixel((4, 4))
    assert sum(pale) > sum(corner) + 300, (corner, pale)  # type: ignore[arg-type]
    pdf = await exporter.export(made["id"], artifact_export.Request("pdf", whole_canvas=True, page="p1"))
    _keep("build-page.pdf", pdf.data)
    reader = PdfReader(io.BytesIO(pdf.data))
    words = reader.pages[0].extract_text()
    assert len(reader.pages) == 1 and "Checkout flow" in words and "Board one" in words, words[:400]
    assert b"/a/" not in pdf.data or not re.search(rb"/a/[A-Za-z0-9_-]{20,}", pdf.data), "a signed address is in the PDF"
    svg = await exporter.export(made["id"], artifact_export.Request("svg", whole_canvas=True, page="p1"))
    _keep("build-page.svg", svg.data)
    assert b"Checkout flow" in svg.data and not re.search(rb"/a/[A-Za-z0-9_-]{20,}", svg.data), "the SVG lost its words or kept a signed address"
    chosen = await exporter.export(made["id"], artifact_export.Request("png", scale=1, select=["s1"]))
    _keep("build-selection.png", chosen.data)
    small = Image.open(io.BytesIO(chosen.data))
    assert 240 <= small.width <= 240 + 200 and 160 <= small.height <= 160 + 200, small.size

    folder = os.environ.get("CANVAS_SAMPLES")
    if not folder:
        return
    store = store_for(door)
    chat = (await door.create_session("Samples")).session.id
    for sample in sorted(Path(folder).glob("*.json")):
        if sample.name.endswith(".canvas.json"):
            continue
        loaded = json.loads(sample.read_text(encoding="utf-8"))
        index = loaded["canvas"]
        board = await store.create("design", str(loaded.get("title") or sample.stem)[:80], Scope("chat", chat))
        renamed: dict[str, str] = {}
        for asset in loaded.get("assets") or []:
            kept = await store.add_asset(board["id"], base64.b64decode(asset["base64"]), str(asset["name"]))
            renamed[str(asset["id"])] = kept["id"]
        text = json.dumps(index, ensure_ascii=False)
        for old, new in renamed.items():
            text = text.replace(old, new)
        stored = json.dumps(json.loads(text), ensure_ascii=False).encode()
        await store.publish_files(board["id"], 0, {"canvas.json": stored}, author="agent")
        for kind, theme in (("png", "dark"), ("png", "light"), ("pdf", "dark")):
            out = await exporter.export(board["id"], artifact_export.Request(kind, whole_canvas=True, scale=1, theme=theme))
            assert len(out.data) > 2000, (sample.name, kind, out.notes)
            _keep(f"sample-{sample.stem}-{theme}.{kind}", out.data)
