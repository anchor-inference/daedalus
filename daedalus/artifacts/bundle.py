"""The parts of an export that need no browser: which files an export covers, the single-file HTML,
the hand-off zip, the page that lays a design's artboards out as the canvas does, and the names a
download is saved under.

Everything here works on bytes the caller already read from the store, so the same code serves the
app's download and the agent's tool, and the tests need neither a database nor a browser.
"""

from __future__ import annotations

import base64
import html
import io
import json
import math
import posixpath
import re
import unicodedata
import zipfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote, unquote

from daedalus.artifacts.serving import RUNTIME_NAME, SANDBOX, place_first

PAGE_SIZE = (1280, 800)
"""The window a page artifact is rendered in: a laptop's, the width the viewer most often has."""
SINGLE_FILE_MAX_BYTES = 96 * 1024 * 1024
"""Past this a single HTML file stops being something a browser opens comfortably or a chat carries."""
CSS_DEPTH = 6
"""How deep ``@import`` is followed; a cycle stops at the first repeat anyway."""
BLOB = "_blob/"

Fetch = Callable[[str], Awaitable[tuple[bytes, str] | None]]
"""Reads a file of the version by its path: its bytes and content type, or None."""
Asset = Callable[[str], Awaitable[tuple[bytes, str] | None]]
"""Reads an uploaded asset by its id."""


class ExportError(ValueError):
    """A request the export cannot answer; the message says why in words the operator can act on."""


@dataclass(frozen=True, slots=True)
class Target:
    """One thing rendered: an artboard at its frame, or a page in the viewer's window."""

    path: str
    width: int
    height: int
    title: str
    fixed: bool
    """An artboard is exactly its frame; a page grows down as far as its content goes."""


def board_order(index: dict[str, Any]) -> list[str]:
    """The design's artboards, in ``order`` (the order the prototype plays) and then the rest as the
    index lists them."""
    boards = index.get("boards") or {}
    ordered = [name for name in index.get("order") or [] if name in boards]
    return ordered + [name for name in boards if name not in ordered]


def targets(kind: str, index: dict[str, Any] | None, files: set[str], paths: list[str] | None) -> list[Target]:
    """What an export or a check renders. A design renders the artboards asked for, or all of them
    in order; a page renders the HTML files asked for, or ``index.html``. A whiteboard is drawn by the
    app, not by a page of its own, so there is nothing at the door to render yet."""
    if kind == "whiteboard":
        raise ExportError("a whiteboard is exported as zip (board.json, the JSON Canvas file Obsidian opens, with its assets); pictures and pages of a board are not made yet")
    if kind == "design":
        if index is None:
            raise ExportError("the design has no canvas.json yet, so there are no artboards to export")
        boards = index.get("boards") or {}
        names = list(paths) if paths else board_order(index)
        if not names:
            raise ExportError("canvas.json names no artboards yet")
        found = []
        for name in names:
            board = boards.get(name)
            if board is None:
                raise ExportError(f"{name} is not an artboard of canvas.json")
            if name not in files:
                raise ExportError(f"canvas.json names {name}, but the version has no such file")
            title = str(board.get("title") or name.rsplit("/", 1)[-1].removesuffix(".html"))
            found.append(Target(name, int(board["w"]), int(board["h"]), title, True))
        return found
    names = list(paths) if paths else ["index.html"]
    found = []
    for name in names:
        if name not in files:
            raise ExportError(f"the version has no {name}" + ("; a page starts at index.html" if name == "index.html" else ""))
        if not name.lower().endswith((".html", ".htm")):
            raise ExportError(f"{name} is not an HTML file; export a page's HTML files")
        found.append(Target(name, PAGE_SIZE[0], PAGE_SIZE[1], name.removesuffix(".html"), False))
    return found


# -- names ------------------------------------------------------------------------------------------

_CYRILLIC = dict(zip(
    "абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
    ["a", "b", "v", "g", "d", "e", "e", "zh", "z", "i", "y", "k", "l", "m", "n", "o", "p", "r", "s", "t", "u", "f", "kh", "ts", "ch", "sh",
     "shch", "", "y", "", "e", "yu", "ya"], strict=True,
))


def _ascii(text: str) -> str:
    """A Russian title spelled in Latin letters rather than dropped: ``Отчёт`` downloads as
    ``otchet``, not as a bare ``artifact``."""
    spelled = "".join(_CYRILLIC.get(char, char) for char in text.lower())
    folded = unicodedata.normalize("NFKD", spelled).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", folded).strip("-")


def _readable(text: str) -> str:
    """The name as the operator wrote it, minus what no file system takes."""
    return re.sub(r"\s+", " ", re.sub(r'[\x00-\x1f\x7f/\\:*?"<>|]+', " ", text)).strip(" .")


def download_name(title: str, version: int, ext: str, part: str = "") -> tuple[str, str]:
    """The file name a download is saved under: an ASCII one every client takes, and the UTF-8 one a
    modern browser prefers. ``part`` names the artboard or page when the file holds only one."""
    plain = "-".join(bit for bit in (_ascii(title)[:60].strip("-") or "artifact", _ascii(part)[:40].strip("-"), f"v{version}") if bit)
    readable = " ".join(bit for bit in (_readable(title)[:120] or "artifact", _readable(part)[:60], f"v{version}") if bit)
    return f"{plain}.{ext}", f"{readable}.{ext}"


def content_disposition(plain: str, readable: str) -> str:
    """``attachment`` with both names (RFC 6266 and RFC 5987): the quoted one is pure ASCII, so no
    client chokes on it, and ``filename*`` carries the real one where it differs."""
    safe = plain.replace("\\", "_").replace('"', "_")
    value = f'attachment; filename="{safe}"'
    if readable != plain:
        value += f"; filename*=UTF-8''{quote(readable, safe='')}"
    return value


# -- one self-contained HTML file -------------------------------------------------------------------


@dataclass(slots=True)
class _Inliner:
    fetch: Fetch
    asset: Asset
    runtime: bytes
    notes: list[str] = field(default_factory=list)
    _cache: dict[str, tuple[bytes, str] | None] = field(default_factory=dict)

    def note(self, text: str) -> None:
        if text not in self.notes and len(self.notes) < 40:
            self.notes.append(text)

    async def read(self, path: str) -> tuple[bytes, str] | None:
        if path not in self._cache:
            if path.startswith(BLOB):
                found = await self.asset(path.removeprefix(BLOB))
            else:
                found = await self.fetch(path)
                if found is None and path.rsplit("/", 1)[-1] == RUNTIME_NAME:
                    found = self.runtime, "text/javascript"
            self._cache[path] = found
        return self._cache[path]

    async def resolve(self, owner: str, ref: str) -> tuple[str, bytes, str] | None:
        """``ref`` as written in ``owner``, read: its path in the artifact, bytes and type. None leaves
        the reference as it was: another site, a data address, an anchor, or a file that is missing,
        which is noted."""
        ref = html.unescape(ref.strip())
        if not ref or ref.startswith(("#", "data:", "blob:", "mailto:", "tel:", "javascript:", "about:")) or re.match(r"^[a-z][a-z0-9+.-]*:|^//", ref, re.I):
            return None
        bare = unquote(re.split(r"[?#]", ref, maxsplit=1)[0])
        if not bare:
            return None
        if bare.startswith("/"):
            self.note(f"{owner}: {ref} starts at the server's root, which a single file has no copy of; it is left as written")
            return None
        path = posixpath.normpath(posixpath.join(posixpath.dirname(owner), bare))
        if path.startswith("../") or path == "..":
            self.note(f"{owner}: {ref} points outside the artifact; it is left as written")
            return None
        found = await self.read(path)
        if found is None:
            self.note(f"{owner}: {ref} is not in this version; it is left as written")
            return None
        return path, found[0], found[1]

    async def data_url(self, owner: str, ref: str) -> str | None:
        found = await self.resolve(owner, ref)
        if found is None:
            return None
        path, data, content_type = found
        if content_type == "text/css":
            data = (await self.css(path, data.decode("utf-8", "replace"), 0, frozenset({path}))).encode()
        return f"data:{content_type};base64,{base64.b64encode(data).decode()}"

    async def css(self, owner: str, text: str, depth: int, seen: frozenset[str]) -> str:
        """A style sheet with its imports folded in and every ``url()`` turned into data, each
        resolved from the sheet's own folder, as the browser resolves them."""

        async def imported(match: re.Match[str]) -> str:
            ref = match.group("ref")
            found = await self.resolve(owner, ref) if depth < CSS_DEPTH else None
            if found is None or found[0] in seen:
                return match.group(0)
            path, data, _ = found
            body = await self.css(path, data.decode("utf-8", "replace"), depth + 1, seen | {path})
            media = match.group("media").strip()
            return f"@media {media} {{\n{body}\n}}\n" if media else f"{body}\n"

        text = await _sub(_CSS_IMPORT, imported, text)

        async def url(match: re.Match[str]) -> str:
            inlined = await self.data_url(owner, match.group("ref"))
            return f'url("{inlined}")' if inlined else match.group(0)

        return await _sub(_CSS_URL, url, text)

    async def document(self, path: str, text: str) -> str:
        async def script(match: re.Match[str]) -> str:
            attributes = match.group("attrs")
            ref = _attribute(attributes, "src")
            found = await self.resolve(path, ref) if ref is not None else None
            if found is None:
                return match.group(0)
            body = found[1].decode("utf-8", "replace")
            return f"<script{_without(attributes, 'src')}>{_closed(body, _SCRIPT_CLOSE)}</script>"

        async def link(match: re.Match[str]) -> str:
            attributes = match.group("attrs")
            ref = _attribute(attributes, "href")
            if ref is None:
                return match.group(0)
            rel = (_attribute(attributes, "rel") or "").lower().split()
            if "stylesheet" in rel:
                found = await self.resolve(path, ref)
                if found is None:
                    return match.group(0)
                media = _attribute(attributes, "media")
                sheet = await self.css(found[0], found[1].decode("utf-8", "replace"), 0, frozenset({found[0]}))
                media_text = f' media="{html.escape(media)}"' if media else ""
                return f"<style{media_text}>{_closed(sheet, _STYLE_CLOSE)}</style>"
            if rel and not set(rel) & {"icon", "apple-touch-icon", "preload", "manifest"}:
                return match.group(0)
            inlined = await self.data_url(path, ref)
            return match.group(0) if inlined is None else _replace_attribute(match.group(0), "href", inlined)

        async def style_block(match: re.Match[str]) -> str:
            return f"{match.group('open')}{await self.css(path, match.group('body'), 0, frozenset({path}))}</style>"

        async def source(match: re.Match[str]) -> str:
            tag = match.group(0)
            for name in ("src", "poster"):
                ref = _attribute(tag, name)
                if ref is not None:
                    inlined = await self.data_url(path, ref)
                    if inlined:
                        tag = _replace_attribute(tag, name, inlined)
            candidates = _attribute(tag, "srcset")
            if candidates:
                parts = []
                for candidate in candidates.split(","):
                    bits = candidate.strip().split(None, 1)
                    if not bits:
                        continue
                    inlined = await self.data_url(path, bits[0])
                    parts.append(" ".join([inlined or bits[0], *bits[1:]]))
                tag = _replace_attribute(tag, "srcset", ", ".join(parts))
            if match.group("name").lower() == "image":
                for name in ("href", "xlink:href"):
                    ref = _attribute(tag, name)
                    if ref is not None:
                        inlined = await self.data_url(path, ref)
                        if inlined:
                            tag = _replace_attribute(tag, name, inlined)
            style = _attribute(tag, "style")
            if style and "url(" in style:
                tag = _replace_attribute(tag, "style", await self.css(path, style, 0, frozenset({path})))
            return tag

        text = await _sub(_SCRIPT, script, text)
        text = await _sub(_LINK, link, text)
        text = await _sub(_STYLE, style_block, text)
        return await _sub(_TAG, source, text, skip=_RAW)


_SCRIPT = re.compile(r"<script\b(?P<attrs>[^>]*)>\s*</script\s*>", re.I)
_LINK = re.compile(r"<link\b(?P<attrs>[^>]*)/?>", re.I)
_STYLE = re.compile(r"(?P<open><style\b[^>]*>)(?P<body>.*?)</style\s*>", re.I | re.S)
_TAG = re.compile(r"<(?P<name>img|source|video|audio|track|input|image|[a-z][a-z0-9-]*)\b[^>]*>", re.I)
_RAW = re.compile(r"<(script|style)\b[^>]*>.*?</\1\s*>", re.I | re.S)
"""Spans the tag pass leaves alone: a script's or a style's text is not markup, and a ``<div>`` in a
string of a script must not be rewritten."""
_SCRIPT_CLOSE = re.compile(r"</script", re.I)
_STYLE_CLOSE = re.compile(r"</style", re.I)
_CSS_URL = re.compile(r"""url\(\s*(?P<q>["']|&quot;)?(?P<ref>[^"')]*?)(?P=q)?\s*\)""", re.I)
_CSS_IMPORT = re.compile(r"""@import\s+(?:url\(\s*)?["']?(?P<ref>[^"')\s;]+)["']?\s*\)?(?P<media>[^;]*);""", re.I)


def _closed(text: str, closing: re.Pattern[str]) -> str:
    """Text put between ``<script>`` or ``<style>`` tags, with every closing tag of that element in it
    broken (``<\\/script``), so a string in the script cannot end the element early. In a script the
    backslash is an escape that changes nothing; in a style sheet the sequence never means anything."""
    return closing.sub(lambda match: "<\\/" + match.group(0)[2:], text)


def _attribute(tag: str, name: str) -> str | None:
    found = re.search(rf"""(?:^|\s){re.escape(name)}\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+))""", tag, re.I)
    if found is None:
        return None
    return next(group for group in found.groups() if group is not None)


def _replace_attribute(tag: str, name: str, value: str) -> str:
    pattern = re.compile(rf"""((?:^|\s){re.escape(name)}\s*=\s*)(?:"[^"]*"|'[^']*'|[^\s"'>]+)""", re.I)
    escaped = value.replace("&", "&amp;").replace('"', "&quot;")
    return pattern.sub(lambda match: f'{match.group(1)}"{escaped}"', tag, count=1)


def _without(attributes: str, name: str) -> str:
    return re.sub(rf"""\s{re.escape(name)}\s*=\s*(?:"[^"]*"|'[^']*'|[^\s"'>]+)""", "", attributes, count=1, flags=re.I)


async def _sub(pattern: re.Pattern[str], replace: Callable[[re.Match[str]], Awaitable[str]], text: str, *, skip: re.Pattern[str] | None = None) -> str:
    """``re.sub`` with an async replacement, leaving the spans ``skip`` matches as they are."""
    if skip is not None:
        out, at = [], 0
        for raw in skip.finditer(text):
            out.append(await _sub(pattern, replace, text[at:raw.start()]))
            out.append(raw.group(0))
            at = raw.end()
        out.append(await _sub(pattern, replace, text[at:]))
        return "".join(out)
    out, at = [], 0
    for match in pattern.finditer(text):
        out.append(text[at:match.start()])
        out.append(await replace(match))
        at = match.end()
    out.append(text[at:])
    return "".join(out)


async def single_file(path: str, data: bytes, fetch: Fetch, asset: Asset, runtime: bytes) -> tuple[bytes, list[str]]:
    """One HTML file that opens offline in any browser: every script, style sheet, picture, font and
    uploaded asset it reaches through a relative address is inside it, the runtime included.

    A page that never names ``support.js`` gets the runtime inlined first, as the door would have
    served it: without it the tweaks' defaults are never applied and every ``var(--accent)`` falls
    back to nothing. What cannot come along stays as written and is listed in the notes: links to
    other artboards, a file the version does not have, an address at the server's root. Scripts that
    load more at run time (``fetch("data.json")``) still ask for it and find nothing offline."""
    inliner = _Inliner(fetch, asset, runtime)
    text = await inliner.document(path, data.decode("utf-8", "replace"))
    out = text.encode("utf-8")
    if b"support.js" not in data:
        out = place_first(out, f"<script>{_closed(runtime.decode('utf-8'), _SCRIPT_CLOSE)}</script>".encode())
    if re.search(r"""\bfetch\(\s*["'](?![a-z]+:|/)""", text):
        inliner.note(f"{path}: a script fetches a file at run time, which an offline copy cannot answer")
    if len(out) > SINGLE_FILE_MAX_BYTES:
        raise ExportError(f"the single file would be {len(out) >> 20} MiB, past {SINGLE_FILE_MAX_BYTES >> 20} MiB; export a zip instead")
    return out, inliner.notes


async def localise_svg(text: str, base: str, fetch: Fetch, asset: Asset) -> tuple[str, list[str]]:
    """An SVG drawn by dom-to-svg, made to stand on its own. dom-to-svg writes every picture and
    link as the absolute address the page was loaded from, which is the signed door address: it
    works for a quarter of an hour on this machine only and is a credential while it does. Each such
    reference becomes the file itself as data (a picture, a font), or a relative path (a link to
    another artboard), and the comment naming the address goes."""
    notes: list[str] = []
    text = re.sub(r"<!--\s*Generated by dom-to-svg from .*?-->", "", text, flags=re.S)
    pattern = re.compile(re.escape(base) + r"""(?P<path>[^"'\s)?#&]*)(?P<rest>[?#][^"'\s)&]*)?""")

    async def local(match: re.Match[str]) -> str:
        path = unquote(match.group("path"))
        found = await (asset(path.removeprefix(BLOB)) if path.startswith(BLOB) else fetch(path)) if path else None
        if found is None or found[1] == "text/html" or path.rsplit("/", 1)[-1] == RUNTIME_NAME:
            if found is None and path:
                notes.append(f"{path} is not in this version; its reference in the SVG is left relative")
            return html.escape(path) or "./"
        return f"data:{found[1]};base64,{base64.b64encode(found[0]).decode()}"

    return await _sub(pattern, local, text), notes


# -- the hand-off zip -------------------------------------------------------------------------------


def _runtime_paths(files: dict[str, bytes]) -> set[str]:
    """Where the version's HTML expects ``support.js``: one copy goes into the zip at each, so the
    files open from disk as they do at the door."""
    found = set()
    for path, data in files.items():
        if not path.lower().endswith((".html", ".htm")):
            continue
        for match in re.finditer(rb"""<script\b[^>]*\bsrc\s*=\s*["']?([^"'\s>]*support\.js)""", data, re.I):
            ref = match.group(1).decode("utf-8", "replace")
            if ref.startswith("/") or re.match(r"^[a-z]+:", ref, re.I):
                continue
            resolved = posixpath.normpath(posixpath.join(posixpath.dirname(path), ref))
            if not resolved.startswith("..") and resolved not in files:
                found.add(resolved)
    return found


def handoff_zip(artifact: dict[str, Any], version: int, files: dict[str, bytes], assets: list[dict[str, Any]], runtime: bytes) -> bytes:
    """The version's files as they are stored, its uploaded assets at the ``_blob/<id>`` paths the
    files name them by, the runtime wherever an HTML file loads it, and a README that says what the
    bundle is. ``assets`` carry ``id``, ``name``, ``content_type`` and ``data``."""
    folder = download_name(artifact["title"], version, "zip")[0].removesuffix(".zip")
    runtime_at = sorted(_runtime_paths(files))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as bundle:
        for path in sorted(files):
            bundle.writestr(f"{folder}/{path}", files[path])
        for path in runtime_at:
            bundle.writestr(f"{folder}/{path}", runtime)
        for asset in assets:
            bundle.writestr(f"{folder}/{BLOB}{asset['id']}", asset["data"])
        bundle.writestr(f"{folder}/README.txt", _readme(artifact, version, sorted(files), assets, runtime_at))
    return buffer.getvalue()


def _readme(artifact: dict[str, Any], version: int, paths: list[str], assets: list[dict[str, Any]], runtime_at: list[str]) -> str:
    kind = artifact["type"]
    lines = [
        f"{artifact['title']}",
        "",
        f"A {kind} artifact exported from Daedalus: version {version} of {artifact['id']}, exported "
        f"{datetime.now(UTC).strftime('%Y-%m-%d %H:%M UTC')}. These are its source files exactly as stored.",
        "",
    ]
    if kind == "design":
        lines += [
            "canvas.json is the index of the design: every artboard is one HTML file, drawn at the size",
            "(w, h) and the place (x, y) canvas.json gives it, in CSS pixels. \"order\" is the order a",
            "prototype plays in. Open any artboard in a browser to see it on its own.",
        ]
    elif kind == "whiteboard":
        lines += [
            "board.json is the board in the JSON Canvas format (jsoncanvas.org): rename it to a .canvas file and",
            "Obsidian opens it. Pictures and files on the board are the _blob/ files beside it.",
        ]
    else:
        lines += ["index.html is the page. Open it in a browser."]
    lines += [
        "",
        "A page that fetches its own files (data.json and the like) needs to be served rather than opened",
        "from disk, because browsers refuse such requests from a file: run `python3 -m http.server` in this",
        "folder and open http://127.0.0.1:8000/.",
    ]
    if runtime_at:
        lines += [
            "",
            "support.js is the small runtime Daedalus serves beside every artifact: it applies the tweaks'",
            "default values (the CSS custom properties a design declares in its tweaks block) and reports",
            f"errors to the app. A copy sits where the HTML loads it: {', '.join(runtime_at)}.",
        ]
    if assets:
        lines += ["", "Uploaded pictures and fonts, kept under _blob/ by the id the files use:"]
        lines += [f"  _blob/{asset['id']}  {asset['name']}  ({asset['content_type']})" for asset in assets]
    lines += ["", f"{len(paths)} files:"] + [f"  {path}" for path in paths]
    return "\n".join(lines) + "\n"


# -- the whole canvas -------------------------------------------------------------------------------

STRIP = 32
"""Room above a board for its name, as the canvas draws it."""
MARGIN = 80
NOTE_FILLS = {
    "gray": "#e7e7e4", "yellow": "#fdf0a6", "red": "#fbd3cf", "orange": "#fde0bd", "green": "#d4efcf",
    "teal": "#c9ece8", "blue": "#d3e3fb", "purple": "#e3d8f8", "pink": "#f9d6e8",
}
TITLE_FONT = 44
NOTE_FONT = 15


@dataclass(frozen=True, slots=True)
class Composition:
    html: str
    width: int
    height: int
    boards: int


def canvas_pages(index: dict[str, Any]) -> list[dict[str, str]]:
    """The design's pages, or one page standing for all of it when it declares none."""
    pages = [page for page in index.get("pages") or [] if isinstance(page, dict) and isinstance(page.get("id"), str)]
    return [{"id": str(page["id"]), "name": str(page.get("name") or page["id"])} for page in pages] or [{"id": "", "name": ""}]


def _on_page(item: dict[str, Any], page: str, first: str) -> bool:
    """A board or note sits on the page it names; one that names none, or a page that does not exist,
    sits on the first, which is where the canvas shows it too."""
    return page == "" or str(item.get("page") or first) == page


def _note_box(note: dict[str, Any]) -> tuple[float, float]:
    """A note's width and height as drawn, estimated: the canvas lays a note's text out itself, and
    the composition must be sized before any layout runs. A note that comes out taller grows the
    page, which the full-page screenshot takes in anyway."""
    text = str(note.get("text") or "")
    if note.get("kind") == "title":
        width = float(note.get("maxW") or max(200, len(text) * TITLE_FONT * 0.6))
        lines = max(1, math.ceil(len(text) * TITLE_FONT * 0.6 / max(width, 1)))
        return width, lines * TITLE_FONT * 1.15
    width = float(note.get("w") or 240)
    per_line = max(1, int((width - 32) / (NOTE_FONT * 0.55)))
    lines = sum(max(1, math.ceil(len(part) / per_line)) for part in text.split("\n"))
    return width, lines * NOTE_FONT * 1.45 + 32


def composition(index: dict[str, Any], base: str, page: str, paths: set[str]) -> Composition:
    """A page that lays one canvas page out as the app draws it: each artboard an iframe of its own
    file at its x and y, at its size, under a strip with its name, and the notes and titles where
    the index puts them. ``base`` is the signed door address the frames load from; ``paths`` the
    version's files, so a board without one is left out rather than drawn as an error page.

    When every frame has loaded, the page asks each to get ready for a capture (fonts, pictures,
    the page's own ``daeReady``) and, once all have answered or the wait ran out, sets
    ``window.__daeComposed`` for the renderer."""
    first = canvas_pages(index)[0]["id"]
    boards = [(name, index["boards"][name]) for name in board_order(index) if name in paths and _on_page(index["boards"][name], page, first)]
    notes = [(key, note) for key, note in (index.get("notes") or {}).items() if isinstance(note, dict) and _on_page(note, page, first)]
    if not boards and not notes:
        raise ExportError("that page of the canvas has nothing on it to export")
    boxes = [(float(b["x"]), float(b["y"]) - STRIP, float(b["x"]) + float(b["w"]), float(b["y"]) + float(b["h"])) for _, b in boards]
    for _, note in notes:
        width, height = _note_box(note)
        boxes.append((float(note["x"]), float(note["y"]), float(note["x"]) + width, float(note["y"]) + height))
    left, top = min(box[0] for box in boxes), min(box[1] for box in boxes)
    right, bottom = max(box[2] for box in boxes), max(box[3] for box in boxes)
    dx, dy = MARGIN - left, MARGIN - top
    width, height = math.ceil(right - left + 2 * MARGIN), math.ceil(bottom - top + 2 * MARGIN)

    parts = []
    # Back to front, as ``order`` stacks them: a later board covers an earlier one where they overlap.
    for name, board in boards:
        x, y, w, h = float(board["x"]) + dx, float(board["y"]) + dy, int(board["w"]), int(board["h"])
        label = html.escape(str(board.get("title") or name.rsplit("/", 1)[-1].removesuffix(".html")))
        radius = float(board.get("radius") or 0)
        parts.append(f'<div class="strip" style="left:{x:g}px;top:{y - STRIP:g}px;width:{w}px">{label}</div>')
        parts.append(
            f'<iframe sandbox="{SANDBOX}" referrerpolicy="no-referrer" scrolling="no" data-name="{html.escape(name)}" '
            f'src="{html.escape(base + quote(name) + "?dae-capture")}" '
            f'style="left:{x:g}px;top:{y:g}px;width:{w}px;height:{h}px;border-radius:{radius:g}px"></iframe>'
        )
    for _, note in notes:
        x, y = float(note["x"]) + dx, float(note["y"]) + dy
        text = html.escape(str(note.get("text") or ""))
        if note.get("kind") == "title":
            limit = f"max-width:{float(note['maxW']):g}px;" if note.get("maxW") else ""
            parts.append(f'<div class="title" style="left:{x:g}px;top:{y:g}px;{limit}">{text}</div>')
        else:
            fill = NOTE_FILLS.get(str(note.get("fill") or "yellow"), NOTE_FILLS["yellow"])
            parts.append(f'<div class="note" style="left:{x:g}px;top:{y:g}px;width:{float(note.get("w") or 240):g}px;background:{fill}">{text}</div>')
    return Composition(_COMPOSITION.replace("__WIDTH__", str(width)).replace("__HEIGHT__", str(height)).replace("__BODY__", "\n".join(parts)),
                       width, height, len(boards))


_COMPOSITION = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>canvas</title>
<style>
html,body{margin:0;padding:0;background:#ededeb}
body{position:relative;width:__WIDTH__px;height:__HEIGHT__px;font-family:system-ui,-apple-system,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif}
body>*{position:absolute;box-sizing:border-box}
iframe{border:0;display:block;background:#fff;box-shadow:0 1px 3px rgba(0,0,0,.12),0 0 0 1px rgba(0,0,0,.06);overflow:hidden}
.strip{height:24px;font-size:13px;line-height:24px;color:#6b6b68;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.title{font-size:44px;line-height:1.15;font-weight:700;color:#1d1d1b;letter-spacing:-.01em;white-space:pre-wrap}
.note{padding:16px;font-size:15px;line-height:1.45;color:#2b2b28;border-radius:6px;box-shadow:0 1px 2px rgba(0,0,0,.1);white-space:pre-wrap;overflow-wrap:anywhere}
</style>
</head>
<body>
__BODY__
<script>
(() => {
  const frames = Array.from(document.querySelectorAll("iframe"));
  const waiting = new Set(frames);
  const missing = [];
  let done = false;
  const finish = () => {
    if (done) return;
    done = true;
    window.__daeComposed = { total: frames.length, missing: missing.concat(Array.from(waiting, (frame) => frame.dataset.name)) };
  };
  addEventListener("message", (event) => {
    const frame = frames.find((each) => each.contentWindow === event.source);
    const data = event.data;
    if (!frame || !data || data.dae !== 1 || data.type !== "captured") return;
    if (!data.ready) missing.push(frame.dataset.name);
    waiting.delete(frame);
    if (!waiting.size) finish();
  });
  for (const frame of frames) {
    frame.addEventListener("load", () => frame.contentWindow.postMessage({ dae: 1, type: "capture" }, "*"));
  }
  if (!frames.length) finish();
  setTimeout(finish, 25000);
})();
</script>
</body>
</html>
"""


def notes_header(notes: list[str]) -> str:
    """The notes of an export as one header value: JSON in ASCII, short enough for any proxy."""
    text = json.dumps(notes[:10], ensure_ascii=True)
    return text if len(text) <= 3000 else json.dumps([notes[0][:500], f"and {len(notes) - 1} more"], ensure_ascii=True)


__all__ = [
    "PAGE_SIZE", "Composition", "ExportError", "Target", "board_order", "canvas_pages", "composition", "content_disposition",
    "download_name", "handoff_zip", "localise_svg", "notes_header", "single_file", "targets",
]
