"""Artifact exports without a browser: the single-file HTML, the hand-off zip, the whole-canvas page,
the SVG made to stand alone, the download names, and the route and tools that carry an export, with
the headless Chromium replaced by a fake that records what it was asked to load."""

from __future__ import annotations

import io
import json
import re
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import unquote

import pytest
from protocore.contracts.tools import ToolContext

from daedalus.artifacts import bundle, render, serving
from daedalus.artifacts import export as artifact_export
from daedalus.artifacts.bundle import ExportError
from daedalus.config import RuntimeConfig, Settings
from daedalus.host.session_runner import SessionManager
from daedalus.stores.artifacts import store_for
from daedalus.stores.database import Database
from daedalus.stores.notes import Scope
from daedalus.tools import artifacts as artifact_tools
from tests.unit.test_artifacts import FakeFS, _clients
from tests.unit.test_projects import HEADERS

RUNTIME = b"/*runtime*/ window.__daeCapture = 1;"


def _reader(files: dict[str, bytes], assets: dict[str, bytes] | None = None) -> tuple[Any, Any]:
    types = {".css": "text/css", ".js": "text/javascript", ".png": "image/png", ".woff2": "font/woff2", ".html": "text/html", ".json": "application/json"}

    async def fetch(path: str) -> tuple[bytes, str] | None:
        if path not in files:
            return None
        return files[path], types.get(Path(path).suffix, "application/octet-stream")

    async def asset(asset_id: str) -> tuple[bytes, str] | None:
        found = (assets or {}).get(asset_id)
        return (found, "image/png") if found is not None else None

    return fetch, asset


def _data(found: str) -> bytes:
    import base64

    return base64.b64decode(found.split(",", 1)[1])


# -- the single file --------------------------------------------------------------------------------


async def test_the_single_file_carries_every_relative_file_and_asset_and_names_what_it_could_not() -> None:
    board = """<!doctype html>
<html><head>
<script src="../support.js"></script>
<link rel="stylesheet" href="../styles/site.css" media="screen">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="icon" href="../icon.png">
<script src="lib/chart.js" defer></script>
<script src="https://cdn.example/x.js"></script>
<style>.hero{background:url("../_blob/a1")}</style>
</head><body style="background-image:url('../_blob/a1')">
<img src="../_blob/a1" srcset="../img/one.png 1x, ../img/missing.png 2x" alt="">
<img src="gone.png" alt="">
<img src="/rooted.png" alt="">
<a href="Other.html">next</a>
<script>const markup = '<img src="../img/one.png">';</script>
</body></html>"""
    files = {
        "screens/Main.html": board.encode(),
        "styles/site.css": b'@import "parts/base.css";\n@font-face{font-family:X;src:url(fonts/x.woff2)}',
        "styles/parts/base.css": b"body{background:url('../../img/one.png')}",
        "styles/fonts/x.woff2": b"WOFF2",
        "screens/lib/chart.js": b"if (a </script> b) {}",
        "img/one.png": b"\x89PNG one",
        "icon.png": b"\x89PNG icon",
    }
    fetch, asset = _reader(files, {"a1": b"\x89PNG asset"})
    out, notes = await bundle.single_file("screens/Main.html", files["screens/Main.html"], fetch, asset, RUNTIME)
    text = out.decode()

    assert "/*runtime*/" in text and "../support.js" not in text, "the runtime is inside, from a folder up"
    assert '<style media="screen">' in text and "@font-face" in text and "styles/site.css" not in text
    assert "base.css" not in text and "body{background:url(\"data:image/png;base64," in text, "an import is folded in, its url() resolved from its own folder"
    woff = re.search(r'url\("(data:font/woff2;base64,[^"]+)"\)', text)
    assert woff and _data(woff.group(1)) == b"WOFF2", "a font resolved from the sheet's folder, not the page's"
    assert '<script defer>if (a <\\/script> b) {}</script>' in text, "a closing tag inside a script cannot end it"
    assert 'src="https://cdn.example/x.js"' in text and 'href="https://fonts.googleapis.com"' in text, "other sites stay as written"
    assert "_blob/" not in text.replace("../_blob/a1 ", "") and text.count("data:image/png;base64,") >= 5
    assert 'href="data:image/png;base64,' in text, "the icon"
    assert "../img/missing.png 2x" in text and 'src="gone.png"' in text and 'src="/rooted.png"' in text
    assert '<a href="Other.html">' in text, "a link to another board is not a file to inline"
    assert """const markup = '<img src="../img/one.png">';""" in text, "a script's text is not markup"
    assert any("../img/missing.png" in note for note in notes) and any("gone.png" in note for note in notes)
    assert any("server's root" in note for note in notes)


async def test_a_page_without_the_runtime_gets_it_after_its_doctype() -> None:
    page = b"<!-- made by hand -->\n<!DOCTYPE html><p style='color:var(--accent)'>x</p><script>fetch('data.json')</script>"
    fetch, asset = _reader({"index.html": page})
    out, notes = await bundle.single_file("index.html", page, fetch, asset, b"let s = '</script>';")
    assert out.startswith(b"<!-- made by hand -->\n<!DOCTYPE html><script>let s = '<\\/script>';</script><p")
    assert any("fetches a file at run time" in note for note in notes)


# -- the zip --------------------------------------------------------------------------------------------


def test_the_handoff_zip_has_the_source_the_assets_the_runtime_where_loaded_and_a_readme() -> None:
    artifact = {"id": "abc123", "type": "design", "title": "Оформление заказа"}
    files = {
        "canvas.json": b"{}",
        "Main.html": b'<script src="./support.js"></script>',
        "screens/Cart.html": b"<script src='../support.js'></script><script src=\"./support.js\"></script>",
        "screens/Plain.html": b"<p>no runtime</p>",
    }
    data = bundle.handoff_zip(artifact, 4, files, [{"id": "a1", "name": "logo.png", "content_type": "image/png", "data": b"\x89PNG"}], RUNTIME)
    archive = zipfile.ZipFile(io.BytesIO(data))
    names = set(archive.namelist())
    folder = "oformlenie-zakaza-v4"
    assert names == {f"{folder}/{path}" for path in [*files, "support.js", "screens/support.js", "_blob/a1", "README.txt"]}
    assert archive.read(f"{folder}/screens/support.js") == RUNTIME and archive.read(f"{folder}/_blob/a1") == b"\x89PNG"
    readme = archive.read(f"{folder}/README.txt").decode()
    assert readme.startswith("Оформление заказа\n") and "version 4 of abc123" in readme and "canvas.json is the index" in readme
    assert "_blob/a1  logo.png  (image/png)" in readme and "python3 -m http.server" in readme


# -- the whole canvas -----------------------------------------------------------------------------------


def test_the_canvas_page_places_each_board_its_name_and_the_notes_where_the_index_says() -> None:
    index = {
        "pages": [{"id": "p1", "name": "Flows"}, {"id": "p2", "name": "Other"}],
        "boards": {
            "Main.html": {"x": 0, "y": 0, "w": 1280, "h": 800, "title": "Landing <1>", "page": "p1"},
            "screens/Phone one.html": {"x": 1360, "y": 0, "w": 390, "h": 844, "radius": 24},
            "Elsewhere.html": {"x": 0, "y": 0, "w": 400, "h": 400, "page": "p2"},
            "Unwritten.html": {"x": 0, "y": 2000, "w": 400, "h": 400, "page": "p1"},
        },
        "order": ["screens/Phone one.html", "Main.html"],
        "notes": {"t1": {"x": 0, "y": -300, "text": "Flows & more", "kind": "title", "maxW": 1840},
                  "n1": {"x": 1830, "y": 0, "w": 240, "text": "Why", "fill": "teal"}},
    }
    base = "http://127.0.0.1:8766/a/TOKEN/"
    laid = bundle.composition(index, base, "p1", {"Main.html", "screens/Phone one.html", "Elsewhere.html"})
    page = laid.html
    assert laid.boards == 2 and "Elsewhere" not in page and "Unwritten" not in page, "other pages and boards without a file stay out"
    # The title note is the top-left corner, 80 px in from the edges of the picture.
    assert '<div class="title" style="left:80px;top:80px;max-width:1840px;">Flows &amp; more</div>' in page
    assert 'class="strip" style="left:80px;top:348px;width:1280px">Landing &lt;1&gt;</div>' in page
    phone = re.search(r'<iframe [^>]*data-name="screens/Phone one.html"[^>]*>', page)
    assert phone and f'src="{base}screens/Phone%20one.html?dae-capture"' in phone.group(0)
    assert f'sandbox="{serving.SANDBOX}"' in phone.group(0) and "left:1440px;top:380px;width:390px;height:844px;border-radius:24px" in phone.group(0)
    assert page.index('data-name="screens/Phone one.html"') < page.index('data-name="Main.html"'), "back to front, in order"
    assert "background:#c9ece8" in page and "__daeComposed" in page and '{ dae: 1, type: "capture" }' in page
    assert laid.width == 1830 + 240 + 2 * 80 and laid.height >= 300 + 844 + 2 * 80
    assert bundle.canvas_pages({"boards": {}}) == [{"id": "", "name": ""}]
    with pytest.raises(ExportError, match="nothing on it"):
        bundle.composition(index, base, "p2", set())


def test_targets_follow_the_order_and_refuse_what_is_not_there() -> None:
    index = {"boards": {"A.html": {"x": 0, "y": 0, "w": 100, "h": 50}, "B.html": {"x": 0, "y": 0, "w": 390, "h": 844, "title": "Phone"}}, "order": ["B.html"]}
    found = bundle.targets("design", index, {"A.html", "B.html"}, None)
    assert [(t.path, t.width, t.height, t.title, t.fixed) for t in found] == [("B.html", 390, 844, "Phone", True), ("A.html", 100, 50, "A", True)]
    with pytest.raises(ExportError, match="not an artboard"):
        bundle.targets("design", index, {"A.html"}, ["C.html"])
    with pytest.raises(ExportError, match="no such file"):
        bundle.targets("design", index, {"A.html"}, ["B.html"])
    with pytest.raises(ExportError, match="no canvas.json"):
        bundle.targets("design", None, set(), None)
    assert [(t.path, t.fixed) for t in bundle.targets("page", None, {"index.html"}, None)] == [("index.html", False)]
    with pytest.raises(ExportError, match="not an HTML file"):
        bundle.targets("page", None, {"data.json"}, ["data.json"])


async def test_an_svg_stops_pointing_at_the_signed_address() -> None:
    base = "http://127.0.0.1:8766/a/SIGNED.TOKEN/"
    svg = (f'<svg><!-- Generated by dom-to-svg from {base}Main.html?dae-capture --><image xlink:href="{base}_blob/a1"/>'
           f'<a href="{base}Phone.html"><text>go</text></a><image href="{base}img/x.png"/><image href="{base}gone.png"/></svg>')
    fetch, asset = _reader({"img/x.png": b"\x89PNG x", "Phone.html": b"<p>"}, {"a1": b"\x89PNG a"})
    text, notes = await bundle.localise_svg(svg, base, fetch, asset)
    assert "SIGNED" not in text and "Generated by" not in text
    assert 'xlink:href="data:image/png;base64,' in text and 'href="Phone.html"' in text and 'href="gone.png"' in text
    assert notes == ["gone.png is not in this version; its reference in the SVG is left relative"]


# -- names, scale and where the browser is --------------------------------------------------------------


def test_download_names_are_ascii_with_the_real_name_beside_them() -> None:
    assert bundle.download_name("Квартальный отчёт", 3, "pdf") == ("kvartalnyy-otchet-v3.pdf", "Квартальный отчёт v3.pdf")
    assert bundle.download_name('Shop "new"/flows', 12, "png", "Landing page") == ("shop-new-flows-landing-page-v12.png", "Shop new flows Landing page v12.png")
    assert bundle.download_name("???", 1, "zip") == ("artifact-v1.zip", "artifact v1.zip")
    header = bundle.content_disposition("kvartalnyy-otchet-v3.pdf", "Квартальный отчёт v3.pdf")
    assert header.startswith('attachment; filename="kvartalnyy-otchet-v3.pdf"; filename*=UTF-8\'\'')
    assert unquote(header.split("UTF-8''", 1)[1]) == "Квартальный отчёт v3.pdf" and header.isascii()
    assert bundle.content_disposition("a-v1.zip", "a-v1.zip") == 'attachment; filename="a-v1.zip"'
    assert json.loads(bundle.notes_header(["ä note"])) == ["ä note"] and bundle.notes_header(["ä"]).isascii()


def test_scale_fits_chromium_and_the_door_is_reached_on_loopback(monkeypatch: pytest.MonkeyPatch) -> None:
    assert render.fit_scale(1280, 800, 2) == 2
    assert render.fit_scale(12000, 3000, 2) == 1.33
    assert render.fit_scale(8000, 8000, 1) == 1 and render.fit_scale(8000, 8000, 2) == 1.0
    door = SimpleNamespace(services_door_port=8766, api_host="0.0.0.0")
    assert render.door_origin(door) == "http://127.0.0.1:8766"
    assert render.door_origin(SimpleNamespace(services_door_port=9000, api_host="::1")) == "http://[::1]:9000"
    assert "door is switched off" in render.availability(SimpleNamespace(services_door_port=0, api_host=""))
    monkeypatch.setattr(render.toolchain, "status", lambda _: "Playwright not installed")
    monkeypatch.setattr(render, "native_mode", lambda: True)
    assert "Settings → Components" in render.availability(door) and "html and zip exports still work" in render.availability(door)
    monkeypatch.setattr(render, "native_mode", lambda: False)
    assert ":browser tag" in render.availability(door)


# -- the route and the tools, the browser a fake --------------------------------------------------------


def _pdf(link: str | None = None) -> bytes:
    from pypdf import PdfWriter
    from pypdf.annotations import Link

    writer = PdfWriter()
    writer.add_blank_page(width=960, height=600)
    if link:
        writer.add_annotation(0, Link(rect=(0, 0, 100, 20), url=link))
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


class FakeRenderer:
    """Stands where the headless Chromium does: answers each call with bytes that say what it was
    asked, and records the addresses, which must be under the signed prefix it was allowed."""

    calls: list[tuple[str, str]] = []
    served: dict[str, str] = {}

    def __init__(self) -> None:
        self.allow: list[str] = []

    async def __aenter__(self) -> FakeRenderer:
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    def serve(self, url: str, html: str) -> None:
        FakeRenderer.served[url] = html

    def _record(self, kind: str, url: str) -> None:
        assert url.startswith(tuple(self.allow)) or url in FakeRenderer.served, url
        FakeRenderer.calls.append((kind, url))

    async def png(self, url: str, path: str, width: int, height: int, scale: float, *, full_page: bool) -> tuple[bytes, render.Look]:
        self._record("png", url)
        return f"PNG {path} {width}x{height}@{scale:g} {full_page}".encode(), render.Look(path, width, height)

    async def pdf(self, url: str, path: str, width: int, height: int, *, fixed: bool, paper: str | None) -> tuple[bytes, render.Look]:
        self._record("pdf", url)
        other = "Phone.html" if path == "Main.html" else "Main.html"
        return _pdf(self.allow[0] + other), render.Look(path, width, height)

    async def svg(self, url: str, path: str, width: int, height: int, *, fixed: bool) -> tuple[bytes, render.Look]:
        self._record("svg", url)
        return f'<svg><!-- Generated by dom-to-svg from {url} --><text>{path}</text></svg>'.encode(), render.Look(path, width, height)

    async def composed(self, url: str, width: int, height: int, scale: float) -> tuple[bytes, render.Look]:
        self._record("canvas", url)
        return f"CANVAS {width}x{height}@{scale:g}".encode(), render.Look("canvas", width, height, notes=["not ready when the canvas was taken: Phone.html"])

    async def look(self, url: str, path: str, width: int, height: int, *, shot: bool = False, full_page: bool = False, scale: float = 1.0) -> render.Look:
        self._record("look", url)
        found = render.Look(path, width, height, report={"runtime": True, "scroll_w": width, "scroll_h": height + (300 if path == "Phone.html" else 0)})
        if path == "Phone.html":
            found.console.append("boom")
            found.blocked.append(f"refused by the renderer: http://127.0.0.1:9/secret from {self.allow[0]}x")
        found.shot = b"\x89PNG shot" if shot else None
        return found


async def _design(manager: SessionManager, session: str) -> dict[str, Any]:
    store = store_for(manager)
    made = await store.create("design", "Shop", Scope("chat", session))
    index = {"v": 2, "boards": {"Main.html": {"x": 0, "y": 0, "w": 1280, "h": 800, "title": "Landing"},
                        "Phone.html": {"x": 1360, "y": 0, "w": 390, "h": 844}}, "order": ["Main.html", "Phone.html"]}
    main = '<!doctype html><html><head><script src="./support.js"></script></head><body><img src="_blob/ASSET"><a href="Phone.html">p</a></body></html>'
    asset = await store.add_asset(made["id"], b"\x89PNG", "logo.png")
    await store.publish_files(made["id"], 0, {"canvas.json": json.dumps(index).encode(), "Main.html": main.replace("ASSET", asset["id"]).encode(),
                                              "Phone.html": b'<!doctype html><script src="./support.js"></script><p>phone</p>'}, author="agent")
    return made


@pytest.fixture
async def manager(settings: Settings, config: RuntimeConfig, db: Database) -> Any:
    manager = SessionManager(settings, config, db=db)
    await manager.start()
    yield manager
    await manager.close()


@pytest.fixture
def fake_browser(manager: SessionManager, monkeypatch: pytest.MonkeyPatch) -> type[FakeRenderer]:
    FakeRenderer.calls, FakeRenderer.served = [], {}
    manager.service_hooks[artifact_export.HOOK] = artifact_export.Exporter(manager, renderer=FakeRenderer)
    monkeypatch.setattr(render, "availability", lambda _: "ok")
    return FakeRenderer


async def test_the_export_route_answers_each_format_as_a_named_download(
    settings: Settings, config: RuntimeConfig, db: Database, manager: SessionManager, fake_browser: type[FakeRenderer], monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pypdf import PdfReader

    chat = (await manager.create_session("Chat")).session.id
    made = await _design(manager, chat)
    aid = made["id"]
    app_client, door_client = _clients(settings, config, db, manager)
    async with app_client, door_client:
        url = f"/api/artifacts/{aid}/export"
        assert (await app_client.post(url, json={"format": "png"})).status_code == 401

        one = await app_client.post(url, headers=HEADERS, json={"format": "png", "paths": ["Main.html"], "scale": 1})
        assert one.status_code == 200, one.text
        assert one.content == b"PNG Main.html 1280x800@1 False" and one.headers["content-type"] == "image/png"
        assert one.headers["content-disposition"] == 'attachment; filename="shop-landing-v1.png"; filename*=UTF-8\'\'Shop%20Landing%20v1.png'
        assert one.headers["x-artifact-version"] == "1" and one.headers["cache-control"] == "no-store"
        kind, address = fake_browser.calls[-1]
        assert kind == "png" and address.startswith("http://127.0.0.1:8766/a/") and address.endswith("/Main.html?dae-capture")
        token = address.split("/")[4]
        pinned = await serving.signer_for(manager).verify(token)
        assert pinned is not None and pinned.version == 1 and pinned.artifact_id == aid, "the render reads one pinned version"

        both = await app_client.post(url, headers=HEADERS, json={"format": "png"})
        assert both.headers["content-type"] == "application/zip" and 'filename="shop-v1.zip"' in both.headers["content-disposition"]
        assert zipfile.ZipFile(io.BytesIO(both.content)).namelist() == ["Main.png", "Phone.png"]

        pdf = await app_client.post(url, headers=HEADERS, json={"format": "pdf"})
        reader = PdfReader(io.BytesIO(pdf.content))
        assert pdf.headers["content-type"] == "application/pdf" and len(reader.pages) == 2
        jumps = [annotation.get_object()["/A"] for page in reader.pages for annotation in page.get("/Annots") or []]
        assert [jump["/S"] for jump in jumps] == ["/GoTo", "/GoTo"] and b"/a/" not in pdf.content, "links between boards jump to their page"

        svg = await app_client.post(url, headers=HEADERS, json={"format": "svg", "paths": ["Phone.html"]})
        assert svg.text == "<svg><text>Phone.html</text></svg>" and "sandbox" in svg.headers["content-security-policy"]

        canvas = await app_client.post(url, headers=HEADERS, json={"format": "png", "whole_canvas": True, "scale": 2})
        assert canvas.content.startswith(b"CANVAS ") and json.loads(canvas.headers["x-export-notes"]) == ["not ready when the canvas was taken: Phone.html"]
        composed_at = fake_browser.calls[-1][1]
        assert composed_at == "http://127.0.0.1:8766/__export/canvas-0.html" and 'data-name="Phone.html"' in fake_browser.served[composed_at]

        # html and zip need no browser at all, and say so by working where it is missing.
        monkeypatch.setattr(render, "availability", lambda _: "this installation has no headless Chromium, which pictures are rendered in")
        refused = await app_client.post(url, headers=HEADERS, json={"format": "png"})
        assert refused.status_code == 503 and refused.json()["error"] == "no_browser" and "no headless Chromium" in refused.json()["detail"]
        single = await app_client.post(url, headers=HEADERS, json={"format": "html", "paths": ["Main.html"]})
        assert single.status_code == 200 and b"data:image/png;base64," in single.content and b"__daeCapture" in single.content
        assert "sandbox" in single.headers["content-security-policy"], "inert if opened on the app's origin"
        bundled = await app_client.post(url, headers=HEADERS, json={"format": "zip"})
        assert "shop-v1/canvas.json" in zipfile.ZipFile(io.BytesIO(bundled.content)).namelist()

        bad = await app_client.post(url, headers=HEADERS, json={"format": "png", "paths": ["Nope.html"]})
        assert bad.status_code == 400 and bad.json()["error"] == "export" and "Nope.html" in bad.json()["detail"]
        assert (await app_client.post(url, headers=HEADERS, json={"format": "gif"})).status_code == 422
        assert (await app_client.post(url, headers=HEADERS, json={"format": "png", "scale": 3})).status_code == 422
        assert (await app_client.post(url, headers=HEADERS, json={"format": "zip", "version": 7})).status_code == 404
        assert (await app_client.post("/api/artifacts/nope/export", headers=HEADERS, json={"format": "zip"})).status_code == 404
        empty = await store_for(manager).create("page", "Empty", Scope("chat", chat))
        nothing = await app_client.post(f"/api/artifacts/{empty['id']}/export", headers=HEADERS, json={"format": "zip"})
        assert nothing.status_code == 400 and "no files yet" in nothing.json()["detail"]


async def test_the_agent_exports_into_its_workspace_and_checks_every_board(
    manager: SessionManager, fake_browser: type[FakeRenderer], monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    chat = (await manager.create_session("Chat")).session.id
    made = await _design(manager, chat)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    services = SimpleNamespace(
        max_tool_output_chars=60_000, extra={"manager": manager}, workspace_dir=workspace,
        resolve=lambda path, write=False: workspace / path, fs=FakeFS(), is_protected=lambda _: False, session_id=chat,
    )
    monkeypatch.setattr("daedalus.tools._common.services_for", lambda _: services)
    monkeypatch.setattr(artifact_tools, "services_for", lambda _: services)
    context = ToolContext(tenant_id="operator", run_id="run", session_id=chat, metadata={"tool_call_id": "call-1"})

    async def call(tool: Any, **arguments: Any) -> Any:
        return await tool().invoke(context, arguments)

    exported = await call(artifact_tools.artifact_export_tool, id=made["id"], format="pdf")
    assert not exported.is_error, exported.content
    assert "to exports/shop-v1.pdf" in exported.content and (workspace / "exports" / "shop-v1.pdf").read_bytes().startswith(b"%PDF")
    named = await call(artifact_tools.artifact_export_tool, id=made["id"], format="zip", to="out/hand-off.zip")
    assert not named.is_error and zipfile.is_zipfile(workspace / "out" / "hand-off.zip")
    assert (await call(artifact_tools.artifact_export_tool, id=made["id"], format="png", scale=4)).is_error

    checked = await call(artifact_tools.artifact_check, id=made["id"], screenshot=True)
    assert not checked.is_error, checked.content
    text = checked.content
    assert "- Main.html (1280x800), screenshot .artifact-check/" in text and "Main.html (1280x800), screenshot" in text and ": fine" in text
    assert "Phone.html (390x844)" in text and "content spills out of the frame: 300 px too tall (1144 for 844)" in text
    assert "console: boom" in text and "refused: refused by the renderer: http://127.0.0.1:9/secret" in text
    assert "/a/" not in text, "the signed address is never shown"
    assert (workspace / ".artifact-check" / made["id"] / "Phone.png").read_bytes() == b"\x89PNG shot"

    monkeypatch.setattr(render, "availability", lambda _: "this installation has no headless Chromium")
    missing = await call(artifact_tools.artifact_check, id=made["id"])
    assert missing.is_error and "no headless Chromium" in missing.content
    stranger = (await manager.create_session("Stranger")).session.id
    foreign = await store_for(manager).create("page", "Not yours", Scope("chat", stranger))
    assert (await call(artifact_tools.artifact_export_tool, id=foreign["id"], format="zip")).is_error


def test_the_runtime_answers_a_capture_and_the_vendored_svg_bundle_says_where_it_came_from() -> None:
    script = serving.runtime().decode()
    for word in ('"capture"', 'type: "captured"', "window.__daeCapture", "document.fonts", "window.daeReady", "dae-capture", "[data-dae-chrome]"):
        assert word in script, word
    vendor = render.VENDOR.read_text(encoding="utf-8")
    assert vendor.startswith("// dom-to-svg 0.12.2 (MIT)") and "window.__daeDomToSvg" in vendor
    licences = (render.VENDOR.parent / "dom-to-svg.LICENSE.txt").read_text(encoding="utf-8")
    assert all(f"==== {name} " in licences for name in ("dom-to-svg", "postcss", "gradient-parser", "source-map-js"))
