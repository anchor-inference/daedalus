"""Artifact exports without a browser: the single-file HTML, the hand-off zip, what the app's canvas
renderer is handed and how its SVG takes the artboards in, the SVG made to stand alone, the download
names, and the route and tools that carry an export, with the headless Chromium replaced by a fake
that records what it was asked to load."""

from __future__ import annotations

import dataclasses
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


def canvas_json(index: dict[str, Any]) -> bytes:
    """``canvas.json`` as it is stored: the index stamped with the schema's version."""
    return json.dumps({"v": 2, **index}).encode()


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


CANVAS: dict[str, Any] = {
    "pages": [{"id": "p1", "name": "Flows"}, {"id": "p2", "name": "Other"}, {"id": "p3", "name": "Blank"}],
    "boards": {
        "Main.html": {"x": 0, "y": 0, "w": 1280, "h": 800, "page": "p1"},
        "Unwritten.html": {"x": 0, "y": 2000, "w": 400, "h": 400, "page": "p1"},
        "Elsewhere.html": {"x": 0, "y": 0, "w": 400, "h": 400, "page": "p2"},
        "Loose.html": {"x": 1360, "y": 0, "w": 390, "h": 844},
    },
    "elements": {
        "e1": {"type": "text", "page": "p1", "x": 0, "y": -300, "text": "Flows"},
        "e2": {"type": "sticky", "x": 1830, "y": 0, "text": "names no page"},
        "e3": {"type": "hologram", "page": "p2"},
        "broken": "not an element",
    },
}
WRITTEN = {"Main.html", "Elsewhere.html", "Loose.html"}


def test_a_page_of_the_canvas_is_its_written_artboards_and_its_elements() -> None:
    assert bundle.canvas_items(CANVAS, "p1", WRITTEN) == ["Main.html", "Loose.html", "e1", "e2"], "what names no page is on the first"
    assert bundle.canvas_items(CANVAS, "p2", WRITTEN) == ["Elsewhere.html", "e3"], "a kind of element nobody here knows is still on the page"
    assert bundle.canvas_items(CANVAS, "p3", WRITTEN) == []
    assert bundle.canvas_items({"boards": CANVAS["boards"], "elements": CANVAS["elements"]}, "", WRITTEN) == ["Main.html", "Elsewhere.html", "Loose.html", "e1", "e2", "e3"]
    assert bundle.canvas_pages({"boards": {}}) == [{"id": "", "name": ""}]
    flows, other = {"id": "p1", "name": "Flows"}, {"id": "p2", "name": "Other"}

    assert bundle.canvas_sheets(CANVAS, WRITTEN, None, None) == ([(flows, None), (other, None)], ["the canvas page 'Blank' is empty and was left out"])
    assert bundle.canvas_sheets(CANVAS, WRITTEN, "p2", None) == ([(other, None)], [])
    with pytest.raises(ExportError, match="that page of the canvas has nothing on it to export"):
        bundle.canvas_sheets(CANVAS, WRITTEN, "p3", None)
    with pytest.raises(ExportError, match="that page of the canvas has nothing on it to export"):
        bundle.canvas_sheets({"boards": {"Main.html": CANVAS["boards"]["Main.html"]}}, set(), None, None)
    with pytest.raises(ExportError, match="every page of the canvas is empty"):
        bundle.canvas_sheets({"pages": CANVAS["pages"], "boards": {}}, set(), None, None)
    with pytest.raises(ExportError, match="no page 'nope'"):
        bundle.canvas_sheets(CANVAS, WRITTEN, "nope", None)
    assert bundle.canvas_sheets({"elements": {"only": {"type": "text"}}}, set(), None, None) == ([({"id": "", "name": ""}, None)], []), "notes alone are a canvas"

    chosen, notes = bundle.canvas_sheets(CANVAS, WRITTEN, None, ["e3", "Main.html", "Unwritten.html", "ghost"])
    assert chosen == [(flows, ["Main.html"]), (other, ["e3"])], "a selection is drawn on the pages its things are on"
    assert notes == ["not on the canvas, so not in the picture: Unwritten.html, ghost"]
    with pytest.raises(ExportError, match="nothing of the selection is on that page of the canvas: e3"):
        bundle.canvas_sheets(CANVAS, WRITTEN, "p1", ["e3"])


def _handed(page: str) -> dict[str, Any]:
    found = re.search(r"<script>window\.__DAE_RENDER__ = (.*?);</script>", page, re.S)
    assert found, page[:300]
    return json.loads(found.group(1))  # type: ignore[no-any-return]


def test_the_renderer_is_handed_the_canvas_before_its_own_script_and_no_text_ends_that_script() -> None:
    template = '<!doctype html><html><head><meta charset="utf-8"><SCRIPT type="module" src="/app/assets/render.js"></SCRIPT></head><body></body></html>'
    payload = {"canvas": {"elements": {"e": {"type": "text", "text": "</script><script>alert(1)</script> <b> ёж \u2028"}}}, "only": None, "base": "http://127.0.0.1:8766/a/T/"}
    page = bundle.render_page(template, payload)
    assert page.index("<script>window.__DAE_RENDER__ = ") < page.index("<SCRIPT"), "set before the renderer's code runs"
    handed = page[page.index("<script>"):page.index("<SCRIPT")]
    assert handed.count("<") == 2 and handed.isascii() and "\\u003c/script>" in handed, "only the tags of the one script"
    assert _handed(page) == payload and page.replace(handed, "") == template
    bare = bundle.render_page("<!-- built --><!DOCTYPE html><body></body>", {"page": ""})
    assert bare == '<!-- built --><!DOCTYPE html><script>window.__DAE_RENDER__ = {"page":""};</script><body></body>'


def test_the_canvas_svg_takes_each_artboard_into_the_group_of_its_frame() -> None:
    space = 'xmlns="http://www.w3.org/2000/svg"'
    outer = (f'<svg {space}><g id="page"><g data-tag="div" id="dae-board-0" data-z-index="auto"><rect/><g data-tag="iframe"/></g>'
             '<g data-tag="div" id="dae-board-1"/><text>after</text></g></svg>')
    drawn = (f'<svg {space} xmlns:xlink="http://www.w3.org/1999/xlink" width="100" height="50" viewBox="0 0 100 50"><mask id="mask-for-div1"/>'
             '<g data-id="left" id="div1" aria-owns="a1 text2" mask="url(#mask-for-div1)" style="fill:url(&quot;#paint&quot;)"><use xlink:href="#div1"/><a href="#top">'
             '<text>id="kept" url(#kept) href="#kept"</text></a></g></svg>')
    boards = [
        bundle.Nested("Main.html", "dae-board-0", 80, 240.5, 100, 50, (100, 50), 0, drawn),
        bundle.Nested("Phone.html", "dae-board-1", 400, 80, 195, 422, (390, 844), 24, drawn),
        bundle.Nested("Lost.html", "dae-board-9", 0, 0, 10, 10, (10, 10), 0, drawn),
        bundle.Nested("Blank.html", "dae-board-2", 0, 0, 10, 10, (10, 10), 0, "the page did not draw"),
    ]
    text, notes = bundle.nest_svg(outer, boards)
    first = (f'<svg {space} xmlns:xlink="http://www.w3.org/1999/xlink" x="80" y="240.5" width="100" height="50" viewBox="0 0 100 50"><mask id="b0-mask-for-div1"/>'
             '<g data-id="left" id="b0-div1" aria-owns="b0-a1 b0-text2" mask="url(#b0-mask-for-div1)" style="fill:url(&quot;#b0-paint&quot;)"><use xlink:href="#b0-div1"/><a href="#b0-top">'
             '<text>id="kept" url(#kept) href="#kept"</text></a></g></svg>')
    assert f'<rect/><g data-tag="iframe"/>{first}</g><g data-tag="div" id="dae-board-1">' in text, "last in its frame's group, its ids its own, its words untouched"
    assert '<g data-tag="div" id="dae-board-1"><clipPath id="b1-frame"><rect x="400" y="80" width="195" height="422" rx="24"/></clipPath><g clip-path="url(#b1-frame)"><svg ' in text
    assert 'x="400" y="80" width="195" height="422" viewBox="0 0 390 844"><mask id="b1-mask-for-div1"/>' in text, "scaled into its frame by its own size"
    assert text.endswith('viewBox="0 0 10 10"><mask id="b2-mask-for-div1"/>' + first.split('<mask id="b0-mask-for-div1"/>')[1].replace("b0-", "b2-") + "</svg>"), "no group: over everything"
    assert notes == ["Lost.html had no place of its own in the canvas's SVG and is drawn over everything else", "Blank.html was not drawn as SVG and is missing from the canvas"]
    assert bundle.nest_svg(outer, []) == (outer, [])

    base = "http://127.0.0.1:8766/a/SIGNED.TOKEN/"
    assert "SIGNED" not in bundle.without_address(f'<a href="{base}x"/><image href="/a/SIGNED.TOKEN/y"/>', base)


def test_the_build_answers_only_files_inside_it(tmp_path: Path) -> None:
    dist = tmp_path / "repo" / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "assets" / "app one.js").write_text("1")
    (tmp_path / "repo" / "secret.txt").write_text("no")
    (dist / "way-out.txt").symlink_to(tmp_path / "repo" / "secret.txt")
    assert render.mounted_file(dist, "assets/app%20one.js?v=3#x") == dist / "assets" / "app one.js"
    for escape in ("../secret.txt", "assets/../../secret.txt", "..%2fsecret.txt", "%2e%2e/secret.txt", "assets/..%2F..%2Fsecret.txt",
                   str(tmp_path / "repo" / "secret.txt"), "way-out.txt", "assets", "", "?x", "missing.js", "assets/app%00.js"):
        assert render.mounted_file(dist, escape) is None, escape
    assert render.mounted_file(tmp_path / "unbuilt", "render.html") is None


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


RENDER_HTML = '<!doctype html><html><head><script type="module" src="/app/assets/render.js"></script></head><body></body></html>'


class FakeRenderer:
    """Stands where the headless Chromium does: answers each call with bytes that say what it was
    asked, and records the addresses, which must be under the signed prefix it was allowed."""

    calls: list[tuple[str, str]] = []
    served: dict[str, str] = {}
    mounts: list[tuple[str, Path]] = []
    started = 0

    def __init__(self) -> None:
        self.allow: list[str] = []

    async def __aenter__(self) -> FakeRenderer:
        FakeRenderer.started += 1
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    def serve(self, url: str, html: str) -> None:
        FakeRenderer.served[url] = html

    def mount(self, prefix: str, root: Path) -> None:
        FakeRenderer.mounts.append((prefix, root))

    def _record(self, kind: str, url: str) -> None:
        assert url.startswith(tuple(self.allow)) or url in FakeRenderer.served, url
        FakeRenderer.calls.append((kind, url))

    async def png(self, url: str, path: str, width: int, height: int, scale: float, *, full_page: bool, element: str | None = None) -> tuple[bytes, render.Look]:
        self._record("png", url)
        cut = f" cut to {element}" if element is not None else ""
        return f"PNG {path} {width}x{height}@{scale:g} {full_page}{cut}".encode(), render.Look(path, width, height)

    async def pdf(self, url: str, path: str, width: int, height: int, *, fixed: bool, paper: str | None) -> tuple[bytes, render.Look]:
        self._record("pdf", url)
        other = "Phone.html" if path == "Main.html" else "Main.html"
        return _pdf(self.allow[0] + other), render.Look(path, width, height)

    async def svg(self, url: str, path: str, width: int, height: int, *, fixed: bool, element: str | None = None) -> tuple[bytes, render.Look]:
        self._record("svg", url)
        cut = f"<desc>{element}</desc>" if element is not None else ""
        return f'<svg><!-- Generated by dom-to-svg from {url} -->{cut}<text>{path}</text></svg>'.encode(), render.Look(path, width, height)

    def _framed(self, url: str) -> list[dict[str, Any]]:
        """The frames the real page would report: one for each artboard it was handed to draw."""
        handed = _handed(FakeRenderer.served[url])
        only = handed["only"]
        return [{"path": path, "x": 80 + board["x"], "y": 80, "w": board["w"], "h": board["h"], "id": f"dae-board-{number}"}
                for number, (path, board) in enumerate(handed["canvas"]["boards"].items()) if only is None or path in only]

    async def canvas_png(self, url: str, label: str, scale: float) -> tuple[bytes, render.Look]:
        self._record("canvas png", url)
        return f"CANVAS {label}@{scale:g}".encode(), render.Look(label, 2230, 1004, notes=[f"not ready when {label} was taken: Phone.html"])

    async def canvas_pdf(self, url: str, label: str) -> tuple[bytes, render.Look]:
        self._record("canvas pdf", url)
        return _pdf(self.allow[0] + "Phone.html"), render.Look(label, 2230, 1004)

    async def canvas_svg(self, url: str, label: str) -> tuple[bytes, render.Look]:
        self._record("canvas svg", url)
        frames = self._framed(url)
        groups = "".join(f'<g data-tag="div" id="{frame["id"]}"><g data-tag="iframe"/></g>' for frame in frames)
        drawn = (f'<svg xmlns="http://www.w3.org/2000/svg"><!-- Generated by dom-to-svg from {url} --><image href="{self.allow[0]}_blob/gone"/>'
                 f'<a href="{self.allow[0]}Phone.html?dae-capture"><text>Why</text></a>{groups}</svg>')
        return drawn.encode(), render.Look(label, 2230, 1004, report={"total": len(frames), "missing": [], "width": 2230, "height": 1004, "boards": frames})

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
    index = {"boards": {"Main.html": {"x": 0, "y": 0, "w": 1280, "h": 800, "title": "Landing"},
                        "Phone.html": {"x": 1360, "y": 0, "w": 390, "h": 844}}, "order": ["Main.html", "Phone.html", "n1"],
             "elements": {"n1": {"type": "sticky", "x": 1830, "y": 0, "w": 240, "h": 160, "text": "Why </script> ёж"}}}
    main = '<!doctype html><html><head><script src="./support.js"></script></head><body><img src="_blob/ASSET"><a href="Phone.html">p</a></body></html>'
    asset = await store.add_asset(made["id"], b"\x89PNG", "logo.png")
    await store.publish_files(made["id"], 0, {"canvas.json": canvas_json(index), "Main.html": main.replace("ASSET", asset["id"]).encode(),
                                              "Phone.html": b'<!doctype html><script src="./support.js"></script><p>phone</p>'}, author="agent")
    return made


@pytest.fixture
async def manager(settings: Settings, config: RuntimeConfig, db: Database) -> Any:
    manager = SessionManager(settings, config, db=db)
    await manager.start()
    yield manager
    await manager.close()


@pytest.fixture
def fake_browser(manager: SessionManager, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> type[FakeRenderer]:
    FakeRenderer.calls, FakeRenderer.served, FakeRenderer.mounts, FakeRenderer.started = [], {}, [], 0
    dist = tmp_path / "build"
    dist.mkdir()
    (dist / "render.html").write_text(RENDER_HTML, encoding="utf-8")
    manager.service_hooks[artifact_export.HOOK] = artifact_export.Exporter(manager, renderer=FakeRenderer, dist=dist)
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

        # One element of one artboard: the file's picture cut to it, named after the artboard.
        part = await app_client.post(url, headers=HEADERS, json={"format": "png", "paths": ["Main.html"], "scale": 1, "element": "0/2"})
        assert part.status_code == 200 and part.content == b"PNG Main.html 1280x800@1 False cut to 0/2", part.text
        assert 'filename="shop-landing-element-v1.png"' in part.headers["content-disposition"]
        drawn = await app_client.post(url, headers=HEADERS, json={"format": "svg", "paths": ["Phone.html"], "element": "1"})
        assert drawn.text == "<svg><desc>1</desc><text>Phone.html</text></svg>"
        for wrong, words in (
            ({"format": "pdf", "paths": ["Main.html"], "element": "0"}, "png or svg"),
            ({"format": "png", "element": "0"}, "that file alone in paths"),
            ({"format": "png", "paths": ["Main.html", "Phone.html"], "element": "0"}, "that file alone in paths"),
            ({"format": "png", "paths": ["Main.html"], "select": ["n1"], "element": "0"}, "that file alone in paths"),
            ({"format": "png", "paths": ["Main.html"], "element": "body > div"}, "child indices"),
        ):
            answer = await app_client.post(url, headers=HEADERS, json=wrong)
            assert answer.status_code == 400 and words in answer.json()["detail"], (wrong, answer.text)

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


async def test_the_whole_canvas_is_handed_to_the_app_build_as_stored_and_leaves_no_signed_address(
    settings: Settings, config: RuntimeConfig, db: Database, manager: SessionManager, fake_browser: type[FakeRenderer], tmp_path: Path,
) -> None:
    from pypdf import PdfReader

    chat = (await manager.create_session("Chat")).session.id
    made = await _design(manager, chat)
    aid = made["id"]
    stored = json.loads((await store_for(manager).read(aid, "canvas.json", 1))[0])
    render_at = "http://127.0.0.1:8766/app/render.html"
    app_client, door_client = _clients(settings, config, db, manager)
    async with app_client, door_client:
        url = f"/api/artifacts/{aid}/export"
        canvas = await app_client.post(url, headers=HEADERS, json={"format": "png", "whole_canvas": True, "scale": 2})
        assert canvas.status_code == 200, canvas.text
        assert canvas.content == b"CANVAS the canvas@2" and json.loads(canvas.headers["x-export-notes"]) == ["not ready when the canvas was taken: Phone.html"]
        assert 'filename="shop-v1.png"' in canvas.headers["content-disposition"]
        assert fake_browser.calls[-1] == ("canvas png", render_at) and fake_browser.mounts[-1] == ("http://127.0.0.1:8766/app/", tmp_path / "build")
        page = fake_browser.served[render_at]
        handed = _handed(page)
        assert set(handed) == {"canvas", "base", "files", "page", "only", "theme"}
        assert handed["canvas"] == stored and "elements" in handed["canvas"], "the file as stored, with what no check here knows"
        assert handed["files"] == ["Main.html", "Phone.html", "canvas.json"] and handed["page"] == "" and handed["only"] is None and handed["theme"] == "dark"
        base = handed["base"]
        assert re.fullmatch(r"http://127\.0\.0\.1:8766/a/[\w.-]+/", base)
        pinned = await serving.signer_for(manager).verify(base.split("/")[4])
        assert pinned is not None and pinned.version == 1 and pinned.app_origin == "http://127.0.0.1:8766", "the door lets its own origin frame the artboards"
        assert page.count("</script>") == 2 and page.index("__DAE_RENDER__") < page.index('<script type="module"'), "the note's </script> ended nothing"

        chosen = await app_client.post(url, headers=HEADERS, json={"format": "png", "select": ["Phone.html", "n1", "n1"], "theme": "light", "scale": 1})
        assert chosen.content.startswith(b"CANVAS the selection@1") and 'filename="shop-selection-v1.png"' in chosen.headers["content-disposition"]
        handed = _handed(fake_browser.served[render_at])
        assert handed["only"] == ["Phone.html", "n1"] and handed["theme"] == "light", "a selection is the canvas of it, asked for or not"

        pdf = await app_client.post(url, headers=HEADERS, json={"format": "pdf", "whole_canvas": True})
        reader = PdfReader(io.BytesIO(pdf.content))
        assert pdf.headers["content-type"] == "application/pdf" and 'filename="shop-v1.pdf"' in pdf.headers["content-disposition"] and len(reader.pages) == 1
        assert not list(reader.pages[0].get("/Annots") or []) and b"/a/" not in pdf.content, "a link the artboard held went with its signed address"

        svg = await app_client.post(url, headers=HEADERS, json={"format": "svg", "whole_canvas": True})
        assert svg.status_code == 200 and svg.headers["content-type"].startswith("image/svg+xml") and "sandbox" in svg.headers["content-security-policy"]
        text = svg.text
        assert "/a/" not in text and base.split("/")[4] not in text and "Generated by" not in text
        assert 'href="_blob/gone"' in text and '<a href="Phone.html">' in text
        assert ('<g data-tag="div" id="dae-board-0"><g data-tag="iframe"/><svg x="80" y="80" width="1280" height="800" '
                'viewBox="0 0 1280 800"><text>Main.html</text></svg></g>') in text
        assert 'x="1440" y="80" width="390" height="844" viewBox="0 0 390 844"><text>Phone.html</text></svg></g></svg>' in text
        assert [(kind, address.rsplit("/", 1)[1]) for kind, address in fake_browser.calls[-3:]] == [
            ("canvas svg", "render.html"), ("svg", "Main.html?dae-capture"), ("svg", "Phone.html?dae-capture"),
        ], "each artboard drawn on its own, as its own export is"
        assert json.loads(svg.headers["x-export-notes"]) == ["_blob/gone is not in this version; its reference in the SVG is left relative"]

        refused = await app_client.post(url, headers=HEADERS, json={"format": "html", "whole_canvas": True})
        assert refused.status_code == 400 and "the whole canvas is exported as png, pdf or svg" in refused.json()["detail"]
        assert (await app_client.post(url, headers=HEADERS, json={"format": "png", "select": ["x" * 261]})).status_code == 422
        assert (await app_client.post(url, headers=HEADERS, json={"format": "png", "select": ["x"] * 201})).status_code == 422
        assert (await app_client.post(url, headers=HEADERS, json={"format": "png", "whole_canvas": True, "theme": "sepia"})).status_code == 422
        nowhere = await app_client.post(url, headers=HEADERS, json={"format": "png", "select": ["ghost"]})
        assert nowhere.status_code == 400 and "nothing of the selection is on the canvas: ghost" in nowhere.json()["detail"]

        page_only = await store_for(manager).create("page", "Report", Scope("chat", chat))
        await store_for(manager).publish_files(page_only["id"], 0, {"index.html": b"<!doctype html><p>x</p>"}, author="agent")
        flat = await app_client.post(f"/api/artifacts/{page_only['id']}/export", headers=HEADERS, json={"format": "png", "whole_canvas": True})
        assert flat.status_code == 400 and "only a design has a canvas" in flat.json()["detail"]


async def test_an_empty_page_and_a_build_without_the_renderer_are_refused_before_any_browser_starts(
    manager: SessionManager, fake_browser: type[FakeRenderer], tmp_path: Path,
) -> None:
    chat = (await manager.create_session("Chat")).session.id
    store = store_for(manager)
    made = await store.create("design", "Two pages", Scope("chat", chat))
    index = {"pages": [{"id": "p1", "name": "Flows"}, {"id": "p2", "name": "Later"}],
             "boards": {"Main.html": {"x": 0, "y": 0, "w": 400, "h": 300, "page": "p1"}, "Unwritten.html": {"x": 0, "y": 0, "w": 400, "h": 300, "page": "p2"}}}
    await store.publish_files(made["id"], 0, {"canvas.json": canvas_json(index), "Main.html": b"<!doctype html><p>one</p>"}, author="agent")
    exporter = artifact_export.exporter_for(manager)
    Request = artifact_export.Request

    with pytest.raises(ExportError, match="that page of the canvas has nothing on it to export"):
        await exporter.export(made["id"], Request("png", whole_canvas=True, page="p2"))
    with pytest.raises(ExportError, match="theme is dark or light"):
        await exporter.export(made["id"], Request("png", whole_canvas=True, theme="sepia"))
    unbuilt = artifact_export.Exporter(manager, renderer=FakeRenderer, dist=tmp_path / "no build")
    with pytest.raises(ExportError, match=r"the app's build has no canvas renderer \(render\.html\)"):
        await unbuilt.export(made["id"], Request("svg", whole_canvas=True))
    assert fake_browser.started == 0 and fake_browser.calls == []

    whole = await exporter.export(made["id"], Request("png", whole_canvas=True, scale=1))
    assert whole.data == b"CANVAS the canvas page 'Flows'@1" and whole.filename == "two-pages-flows-v1.png"
    assert whole.notes == ["the canvas page 'Later' is empty and was left out", "not ready when the canvas page 'Flows' was taken: Phone.html"]
    assert artifact_export.Exporter(manager).dist == Path(manager.settings.bot_repo_dir) / "miniapp" / "dist", "the installation's own build unless told otherwise"


def test_a_request_written_before_selections_still_means_what_it_meant() -> None:
    Request = artifact_export.Request
    assert [each.name for each in dataclasses.fields(Request)] == ["format", "version", "paths", "scale", "paper", "whole_canvas", "page", "select", "theme", "element"]
    old = Request("png", 3, ["Main.html"], 1.0, "a4", True)
    assert (old.whole_canvas, old.page, old.select, old.theme) == (True, None, None, "dark")
    assert Request("zip") == Request("zip", None, None, 2.0, None, False, None, None, "dark")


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
