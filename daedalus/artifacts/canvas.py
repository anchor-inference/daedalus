"""A design's canvas: ``canvas.json`` version 2, checked, written one item per line, and changed item by item.

The canvas holds two kinds of thing. **Artboards** (``boards``, keyed by their HTML file) are pages
the agent writes and the editor splices. **Elements** (``elements``, keyed by a short id) are what the
app draws itself: text, stickies, shapes with markdown inside, titled sections, arrows between any
two of them or an artboard, pen strokes, pictures from the artifact's assets and live views of other
artifacts. ``order`` lists both, back to front; anything it leaves out is drawn on top.

Every key this module does not know is kept, on the document, an artboard, an element and a style
alike: the app and later writers add their own, and a writer that dropped them would undo someone.

Both writers change the canvas by operations on items (add, update, delete, move, reorder, a board's
box, a page). The artifact's conflict rule is per file, and the canvas is one file, so two writers
would refuse each other on every save; :func:`merge` applies a writer's operations to the live canvas
and refuses them, naming the items, only when an item they touch changed between the writer's base
and the live canvas. That is the rule the old whiteboard had, kept because the operator drags things
while the agent writes.

Version 1 had ``notes`` (a title line or a sticky) instead of elements; :func:`upgrade` turns them
into elements, and :func:`from_board` turns an old whiteboard's JSON Canvas board into elements. Both
exist for the migration that rewrote every stored canvas; a writer today only ever sees version 2.
"""

from __future__ import annotations

import json
import math
import re
import uuid
from collections.abc import Iterable, Mapping
from typing import Any

from daedalus.artifacts.canvas_layout import LayoutError, box_size, layout, text_height

INDEX = "canvas.json"
VERSION = 2
ELEMENT_TYPES = ("text", "sticky", "shape", "section", "arrow", "path", "image", "embed")
BOXED = ("sticky", "shape", "section", "image", "embed")
"""Element types that need a width and a height. A text sizes itself, a path is its points, an arrow
its two ends."""
SHAPES = ("rect", "ellipse", "diamond", "triangle", "line")
PALETTE = ("gray", "yellow", "red", "orange", "green", "teal", "blue", "purple", "pink")
NO_COLOUR = ("none", "transparent")
SIDES = ("top", "right", "bottom", "left")
CURVES = ("straight", "smooth", "elbow")
ENDS = ("none", "arrow", "dot")
ALIGN = ("left", "center", "right")
VALIGN = ("top", "middle", "bottom")
STROKE_STYLES = ("solid", "dashed", "dotted")
LAUNCH_VIEWS = ("canvas", "focused")
BOARD_SIZE = (40, 8000)
HEX_COLOUR = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
ELEMENT_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
"""The ids the comment address ``canvas.json#<id>`` can name."""
ARTIFACT_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
PAGE_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

MAX_BYTES = 4_000_000
"""A canvas past this is refused. Real ones are tens of kilobytes; the cap is for a runaway writer."""
MAX_ITEMS = 5000
MAX_TEXT = 100_000
"""Characters in one element. Text that long is a document, and belongs in an artifact of its own."""
MAX_POINTS = 20_000
MAX_BENDS = 100
MAX_COORDINATE = 10_000_000
"""Coordinates beyond this are a broken file, not a big canvas."""
MAX_SIZE = 1_000_000
GAP = 120
"""Room between what is on the canvas and something put beside it without a place."""
BOARD_GAP = 80
"""Between artboards in a row, as the design guide lays them out."""
STICKY_SIZE = (200, 200)
EMBED_SIZE = (1280, 800)
"""An embedded artifact's frame when the writer gave no size: a desktop page at its own size."""
TITLE_STYLE = {"fontSize": 64, "fontWeight": 700}
"""A version-1 title note: one big bold line over a row of artboards."""
DEFAULT_PAGE = {"id": "p1", "name": "Page 1"}
TEXT_EXCERPT = 300

BOARD_FIELDS = ("x", "y", "w", "h", "title", "page", "expand", "is_interactive", "radius")


class CanvasError(ValueError):
    """A canvas or an operation that cannot be accepted, in words the writer can act on."""


class Stale(Exception):
    """Items an edit touches changed between the writer's base and the live canvas."""

    def __init__(self, ids: list[str]) -> None:
        super().__init__(f"changed since your version: {', '.join(ids)}")
        self.ids = ids


def empty(title: str = "") -> dict[str, Any]:
    return {"v": VERSION, "title": title, "launch": {"view": "canvas"}, "pages": [dict(DEFAULT_PAGE)], "boards": {}, "elements": {}, "order": []}


# -- checking -------------------------------------------------------------------------------------------

def _number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


def _coordinate(value: Any, what: str) -> None:
    if not _number(value) or abs(value) > MAX_COORDINATE:
        raise CanvasError(f"{what} is a number")


def _size(value: Any, what: str) -> None:
    if not _number(value) or not 0 < value <= MAX_SIZE:
        raise CanvasError(f"{what} is a number above 0")


def _text(value: Any, what: str, limit: int = MAX_TEXT) -> None:
    if not isinstance(value, str):
        raise CanvasError(f"{what} is text")
    if len(value) > limit:
        raise CanvasError(f"{what} is longer than {limit} characters")


def _point(value: Any, what: str) -> None:
    if not isinstance(value, list | tuple) or len(value) != 2:
        raise CanvasError(f"{what} is a point [x, y]")
    for number in value:
        _coordinate(number, what)


def _colour(value: Any, what: str) -> None:
    if not isinstance(value, str) or not (value in PALETTE or value in NO_COLOUR or HEX_COLOUR.match(value)):
        raise CanvasError(f"{what} is a palette name ({', '.join(PALETTE)}), none, or a hex colour #rrggbb")


def _range(value: Any, what: str, low: float, high: float) -> None:
    if not _number(value) or not low <= value <= high:
        raise CanvasError(f"{what} is a number from {low:g} to {high:g}")


def _choice(value: Any, what: str, choices: tuple[str, ...]) -> None:
    if value not in choices:
        raise CanvasError(f"{what} is one of {', '.join(choices)}")


def check_style(style: Any, where: str) -> None:
    """The style keys this module knows, checked; any other passes untouched."""
    if not isinstance(style, dict):
        raise CanvasError(f"{where}: style is an object")
    for key, value in style.items():
        what = f"{where}: style.{key}"
        if key in ("fill", "stroke", "color"):
            _colour(value, what)
        elif key == "strokeWidth":
            _range(value, what, 0, 100)
        elif key in ("radius", "padding"):
            _range(value, what, 0, 10_000)
        elif key == "fontSize":
            _range(value, what, 1, 2000)
        elif key == "opacity":
            _range(value, what, 0, 1)
        elif key == "fontWeight":
            if value not in ("normal", "bold"):
                _range(value, what, 100, 1000)
        elif key == "fontFamily":
            _text(value, what, 200)
        elif key == "align":
            _choice(value, what, ALIGN)
        elif key == "valign":
            _choice(value, what, VALIGN)
        elif key == "strokeStyle":
            _choice(value, what, STROKE_STYLES)
        elif key == "curve":
            _choice(value, what, CURVES)
        elif key in ("head", "tail"):
            _choice(value, what, ENDS)


def _endpoint(value: Any, what: str) -> None:
    if not isinstance(value, dict):
        raise CanvasError(f"{what} is {{\"id\": an element id or an artboard file, \"side\"?}} or a point {{\"x\", \"y\"}}")
    if "id" in value:
        if not isinstance(value["id"], str) or not value["id"]:
            raise CanvasError(f"{what}.id names an element or an artboard")
        if value.get("side") is not None:
            _choice(value["side"], f"{what}.side", SIDES)
    else:
        _coordinate(value.get("x"), f"{what}.x")
        _coordinate(value.get("y"), f"{what}.y")


def check_element(element_id: Any, element: Any) -> None:
    """One element on its own, or :class:`CanvasError` naming it and what is wrong. What it points at
    (an arrow's ends, a parent, a page) is checked with the whole canvas, by :func:`check`."""
    if not isinstance(element_id, str) or not ELEMENT_ID.match(element_id):
        raise CanvasError(f"element id {element_id!r}: ids are 1 to 64 letters, digits, _ or -")
    where = f"element {element_id}"
    if not isinstance(element, dict):
        raise CanvasError(f"{where} is an object")
    kind = element.get("type")
    if kind not in ELEMENT_TYPES:
        raise CanvasError(f"{where}: type is one of {', '.join(ELEMENT_TYPES)}")
    if "page" in element and (not isinstance(element["page"], str) or not element["page"]):
        raise CanvasError(f"{where}: page is the id of a page")
    if "parent" in element and (not isinstance(element["parent"], str) or not element["parent"]):
        raise CanvasError(f"{where}: parent is the id of a section")
    if "style" in element:
        check_style(element["style"], where)
    if kind == "arrow":
        for end in ("from", "to"):
            _endpoint(element.get(end), f"{where}: {end}")
        bends = element.get("bends", [])
        if not isinstance(bends, list) or len(bends) > MAX_BENDS:
            raise CanvasError(f"{where}: bends is a list of at most {MAX_BENDS} points [x, y]")
        for point in bends:
            _point(point, f"{where}: a bend")
        if "label" in element:
            _text(element["label"], f"{where}: label", 1000)
        return
    _coordinate(element.get("x"), f"{where}: x")
    _coordinate(element.get("y"), f"{where}: y")
    for key in ("w", "h"):
        if key in element or kind in BOXED:
            if kind == "sticky" and key not in element:
                continue
            _size(element.get(key), f"{where}: {key}")
    if kind in ("text", "sticky", "shape") and "text" in element:
        _text(element["text"], f"{where}: text")
    if kind == "shape":
        _choice(element.get("shape"), f"{where}: shape", SHAPES)
    elif kind == "section" and "title" in element:
        _text(element["title"], f"{where}: title", 1000)
    elif kind == "path":
        points = element.get("points")
        if not isinstance(points, list) or not points or len(points) > MAX_POINTS:
            raise CanvasError(f"{where}: points is a list of 1 to {MAX_POINTS} points [x, y], relative to x, y")
        for point in points:
            _point(point, f"{where}: a point")
    elif kind == "image":
        if not isinstance(element.get("asset"), str) or not ARTIFACT_ID.match(element["asset"]):
            raise CanvasError(f"{where}: asset is the id of one of the artifact's assets (ArtifactUpload gives it)")
    elif kind == "embed":
        if not isinstance(element.get("artifact"), str) or not ARTIFACT_ID.match(element["artifact"]):
            raise CanvasError(f"{where}: artifact is the id of the artifact it shows")


def check_board(name: Any, board: Any) -> None:
    where = f"boards[{name!r}]"
    if not isinstance(name, str) or not name.lower().endswith(".html"):
        raise CanvasError(f"{where}: an artboard is an .html file of the artifact")
    if not isinstance(board, dict):
        raise CanvasError(f"{where} is an object")
    for key in ("x", "y"):
        _coordinate(board.get(key), f"{where}: {key}")
    low, high = BOARD_SIZE
    for key in ("w", "h"):
        if not _number(board.get(key)) or not low <= board[key] <= high:
            raise CanvasError(f"{where}: {key} is {low} to {high} CSS pixels")
    if "is_interactive" in board and not isinstance(board["is_interactive"], bool):
        raise CanvasError(f"{where}: is_interactive is true or false")
    if "title" in board and not isinstance(board["title"], str):
        raise CanvasError(f"{where}: title is text")
    if "page" in board and (not isinstance(board["page"], str) or not board["page"]):
        raise CanvasError(f"{where}: page is the id of a page")
    if "radius" in board:
        _range(board["radius"], f"{where}: radius", 0, 10_000)


def check(doc: Any) -> dict[str, Any]:
    """A whole canvas, checked: every artboard and element valid, each arrow between things that
    exist, every page and parent named exists, ``order`` naming only what is there, each once. Returns
    the same object; nothing is rewritten."""
    if not isinstance(doc, dict):
        raise CanvasError(f"{INDEX} is a JSON object")
    if doc.get("v") != VERSION:
        raise CanvasError(f"{INDEX}: v is {VERSION} (artboards in boards, everything else in elements; the design guide shows the format)")
    if "title" in doc and not isinstance(doc["title"], str):
        raise CanvasError(f"{INDEX}: title is text")
    boards = doc.get("boards", {})
    elements = doc.get("elements", {})
    if not isinstance(boards, dict):
        raise CanvasError(f"{INDEX}: boards is an object keyed by the artboard's file path")
    if not isinstance(elements, dict):
        raise CanvasError(f"{INDEX}: elements is an object keyed by the element's id")
    if len(boards) + len(elements) > MAX_ITEMS:
        raise CanvasError(f"{INDEX}: a canvas holds at most {MAX_ITEMS} artboards and elements")
    for name, board in boards.items():
        check_board(name, board)
    for element_id, element in elements.items():
        check_element(element_id, element)
    pages = doc.get("pages", [])
    if not isinstance(pages, list):
        raise CanvasError(f"{INDEX}: pages is a list of {{id, name}}")
    page_ids: list[str] = []
    for page in pages:
        if not isinstance(page, dict) or not isinstance(page.get("id"), str) or not PAGE_ID.match(page["id"]):
            raise CanvasError(f"{INDEX}: pages is a list of {{id, name}}, each id 1 to 64 letters, digits, _ or -")
        if "name" in page and not isinstance(page["name"], str):
            raise CanvasError(f"{INDEX}: page {page['id']}: name is text")
        if page["id"] in page_ids:
            raise CanvasError(f"{INDEX}: page id {page['id']} is used twice")
        page_ids.append(page["id"])
    if page_ids:
        for what, items in (("artboard", boards), ("element", elements)):
            for key, item in items.items():
                if "page" in item and item["page"] not in page_ids:
                    raise CanvasError(f"{what} {key}: page {item['page']} is not in pages ({', '.join(page_ids)})")
    for element_id, element in elements.items():
        if element["type"] == "arrow":
            for end in ("from", "to"):
                target = element[end].get("id")
                if target is None:
                    continue
                if target in boards:
                    continue
                if target not in elements:
                    raise CanvasError(f"element {element_id}: {end} points at {target}, which is neither an element nor an artboard of this canvas")
                if elements[target]["type"] == "arrow":
                    raise CanvasError(f"element {element_id}: {end} points at {target}, which is an arrow; an arrow joins elements or artboards")
        parent = element.get("parent")
        if parent is not None and (parent == element_id or elements.get(parent, {}).get("type") != "section"):
            raise CanvasError(f"element {element_id}: parent {parent} is not a section of this canvas")
    order = doc.get("order", [])
    if not isinstance(order, list):
        raise CanvasError(f"{INDEX}: order is a list of artboard files and element ids, back to front")
    seen: set[str] = set()
    for name in order:
        if not isinstance(name, str) or (name not in boards and name not in elements):
            raise CanvasError(f"{INDEX}: order names {name!r}, which is neither an artboard nor an element of this canvas")
        if name in seen:
            raise CanvasError(f"{INDEX}: order names {name} twice")
        seen.add(name)
    launch = doc.get("launch", {})
    if not isinstance(launch, dict) or launch.get("view", "canvas") not in LAUNCH_VIEWS:
        raise CanvasError(f"{INDEX}: launch.view is canvas or focused")
    if launch.get("view") == "focused" and launch.get("file") not in boards:
        raise CanvasError(f"{INDEX}: launch.file names the artboard a focused launch opens")
    if len(encode(doc)) > MAX_BYTES:
        raise CanvasError(f"{INDEX} exceeds {MAX_BYTES // 1_000_000} MB")
    return doc


def load(data: bytes | str) -> dict[str, Any]:
    """``canvas.json`` read, a version-1 file upgraded on the way, and checked."""
    text = data.decode("utf-8") if isinstance(data, bytes) else data
    if len(text.encode()) > MAX_BYTES:
        raise CanvasError(f"{INDEX} exceeds {MAX_BYTES // 1_000_000} MB")
    try:
        loaded = json.loads(text)
    except ValueError as exc:
        raise CanvasError(f"{INDEX} is not JSON: {exc.msg} at line {exc.lineno}") from None
    if isinstance(loaded, dict) and loaded.get("v", 1) == 1:
        loaded = upgrade(loaded)
    return check(loaded)


def parse(data: bytes | str) -> dict[str, Any]:
    """``canvas.json`` as a write puts it: version 2 only, checked."""
    text = data.decode("utf-8") if isinstance(data, bytes) else data
    if len(text.encode()) > MAX_BYTES:
        raise CanvasError(f"{INDEX} exceeds {MAX_BYTES // 1_000_000} MB")
    try:
        loaded = json.loads(text)
    except ValueError as exc:
        raise CanvasError(f"{INDEX} is not JSON: {exc.msg} at line {exc.lineno}") from None
    return check(loaded)


# -- writing ----------------------------------------------------------------------------------------------

_LONE_SURROGATE = re.compile(r"[\ud800-\udfff]")


def _plain(value: Any) -> Any:
    """Numbers as JavaScript prints them: a whole float without its ``.0``, and nothing a JSON reader
    would choke on."""
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        return int(value) if value.is_integer() else value
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(item) for item in value]
    return value


def compact(value: Any) -> str:
    """``JSON.stringify(value)``: no spaces, characters as they are, a lone surrogate escaped (Python
    would otherwise write a string no encoder can save)."""
    text = json.dumps(_plain(value), ensure_ascii=False, separators=(",", ":"))
    return _LONE_SURROGATE.sub(lambda match: f"\\u{ord(match.group()):04x}", text)


def write(doc: dict[str, Any]) -> str:
    """The canvas with one artboard or element per line: the agent reads ``canvas.json`` with line
    numbers and sees one item per line, and two versions differ only on the lines of the items that
    changed."""
    parts = []
    for key, value in doc.items():
        if key in ("boards", "elements") and isinstance(value, dict) and value:
            inner = ",\n".join(f"  {compact(name)}:{compact(item)}" for name, item in value.items())
            parts.append(f" {compact(key)}:{{\n{inner}\n }}")
        else:
            parts.append(f" {compact(key)}:{compact(value)}")
    return "{\n" + ",\n".join(parts) + "\n}\n"


def encode(doc: dict[str, Any]) -> bytes:
    return write(doc).encode("utf-8")


# -- reading for people -----------------------------------------------------------------------------------

def drawing_order(doc: dict[str, Any]) -> list[str]:
    """Every artboard and element, back to front: ``order`` first, then what it leaves out, which is
    drawn on top in key order (artboards, then elements)."""
    listed = [name for name in doc.get("order", []) if name in doc.get("boards", {}) or name in doc.get("elements", {})]
    named = set(listed)
    rest = [name for name in (*doc.get("boards", {}), *doc.get("elements", {})) if name not in named]
    return listed + rest


def _items(doc: dict[str, Any]) -> dict[str, str]:
    found = {name: compact(board) for name, board in doc.get("boards", {}).items()}
    found.update({element_id: compact(element) for element_id, element in doc.get("elements", {}).items()})
    return found


PAGES = "@pages"
"""The id :func:`changed_ids` and the page operation use for the list of pages."""


def changed_ids(before: dict[str, Any], after: dict[str, Any]) -> set[str]:
    """Artboards and elements added, removed or different between two canvases; a change of drawing
    order counts for the items that moved in it, and a change of the pages as :data:`PAGES`."""
    old, new = _items(before), _items(after)
    ids = {key for key in old.keys() | new.keys() if old.get(key) != new.get(key)}
    old_order = [name for name in drawing_order(before) if name in new]
    new_order = [name for name in drawing_order(after) if name in old]
    if old_order != new_order:
        ids.update(a for a, b in zip(old_order, new_order, strict=False) if a != b)
    if compact(before.get("pages", [])) != compact(after.get("pages", [])):
        ids.add(PAGES)
    return ids


def _excerpt(text: str) -> str:
    text = " ".join(text.split()) if "\n" not in text else text
    return text if len(text) <= TEXT_EXCERPT else text[: TEXT_EXCERPT - 1] + "…"


def _box(item: dict[str, Any]) -> tuple[float, float, float, float] | None:
    if not _number(item.get("x")) or not _number(item.get("y")):
        return None
    width = item.get("w") if _number(item.get("w")) else (STICKY_SIZE[0] if item.get("type") == "sticky" else 0)
    height = item.get("h") if _number(item.get("h")) else (STICKY_SIZE[1] if item.get("type") == "sticky" else 0)
    return float(item["x"]), float(item["y"]), float(width), float(height)


def _page_of(doc: dict[str, Any], item: dict[str, Any]) -> str | None:
    pages = doc.get("pages") or []
    return item.get("page") or (pages[0]["id"] if pages else None)


def children(doc: dict[str, Any], section_id: str) -> list[str]:
    """What a section carries when it moves: the elements and artboards of its page whose top-left
    corner lies inside it, and those naming it as their ``parent``; never an arrow, which follows its
    ends."""
    elements = doc.get("elements", {})
    section = elements[section_id]
    box = _box(section)
    page = _page_of(doc, section)
    held = []
    for name, item in (*doc.get("boards", {}).items(), *elements.items()):
        if name == section_id or item.get("type") == "arrow":
            continue
        if item.get("parent") == section_id:
            held.append(name)
            continue
        corner = _box(item)
        if box is None or corner is None or _page_of(doc, item) != page:
            continue
        if box[0] <= corner[0] <= box[0] + box[2] and box[1] <= corner[1] <= box[1] + box[3]:
            held.append(name)
    return held


def _end(end: dict[str, Any]) -> str:
    if "id" in end:
        return str(end["id"]) + (f".{end['side']}" if end.get("side") else "")
    return f"({end.get('x'):g},{end.get('y'):g})" if _number(end.get("x")) and _number(end.get("y")) else "?"


def _style_words(style: dict[str, Any] | None) -> str:
    if not style:
        return ""
    shown = [f"{key} {value}" for key, value in style.items() if key in ("fill", "stroke", "color", "fontSize", "fontWeight", "strokeStyle", "curve")]
    return f" [{', '.join(shown)}]" if shown else ""


def summary(doc: dict[str, Any], *, assets: dict[str, str] | None = None, titles: dict[str, str] | None = None) -> str:
    """The canvas as the model needs it to plan an edit: the pages, every artboard with its box, and
    every element with its id, kind, place, size, style and words, back to front; which section holds
    what; each arrow as ``from.side -> to.side``. ``assets`` names the artifact's assets by id,
    ``titles`` the artifacts its embeds show."""
    pages = doc.get("pages") or []
    many = len(pages) > 1
    lines = []
    if many:
        lines.append("pages: " + ", ".join(f"{page['id']} {json.dumps(page.get('name') or '', ensure_ascii=False)}" for page in pages))
    boards, elements = doc.get("boards", {}), doc.get("elements", {})
    if not boards and not elements:
        return "\n".join([*lines, "the canvas is empty"])
    lines.append("back to front (artboards are HTML files; elements are drawn by the app):")
    for name in drawing_order(doc):
        item = boards.get(name) if name in boards else elements[name]
        where = f" page {item['page']}" if many and item.get("page") else ""
        if name in boards:
            head = f"  {name} artboard{where} at {item['x']:g},{item['y']:g} size {item['w']:g}x{item['h']:g}"
            if item.get("title"):
                head += f" {json.dumps(item['title'], ensure_ascii=False)}"
            if item.get("is_interactive"):
                head += " interactive"
            lines.append(head)
            continue
        kind = item["type"]
        if kind == "arrow":
            head = f"  {name} arrow{where} {_end(item['from'])} -> {_end(item['to'])}"
            if item.get("bends"):
                head += f" via {len(item['bends'])} bend(s)"
            if item.get("label"):
                head += f" {json.dumps(item['label'], ensure_ascii=False)}"
            lines.append(head + _style_words(item.get("style")))
            continue
        label = f"shape {item.get('shape')}" if kind == "shape" else kind
        head = f"  {name} {label}{where} at {item['x']:g},{item['y']:g}"
        if _number(item.get("w")) and _number(item.get("h")):
            head += f" size {item['w']:g}x{item['h']:g}"
        elif _number(item.get("w")):
            head += f" width {item['w']:g}"
        head += _style_words(item.get("style"))
        if kind in ("text", "sticky", "shape") and item.get("text"):
            head += f": {json.dumps(_excerpt(str(item['text'])), ensure_ascii=False)}"
        elif kind == "section":
            held = children(doc, name)
            head += f" {json.dumps(item.get('title') or '', ensure_ascii=False)}; holds {', '.join(held) or 'nothing'}"
        elif kind == "path":
            head += f", {len(item.get('points') or [])} points"
        elif kind == "image":
            asset = str(item.get("asset"))
            named = (assets or {}).get(asset)
            head += f": asset {asset}" + (f" ({named})" if named else " (not an asset of this artifact)" if assets is not None else "")
        elif kind == "embed":
            title = (titles or {}).get(str(item.get("artifact")))
            head += f": shows artifact {item.get('artifact')}" + (f" {json.dumps(title, ensure_ascii=False)}" if title else " (not in this chat or its project)")
        lines.append(head)
    return "\n".join(lines)


def artifact_ids(doc: dict[str, Any]) -> list[str]:
    """The artifacts the canvas's embeds show, in drawing order, each once."""
    elements = doc.get("elements", {})
    return list(dict.fromkeys(str(elements[name]["artifact"]) for name in drawing_order(doc) if elements.get(name, {}).get("type") == "embed"))


# -- operations -------------------------------------------------------------------------------------------

def _copy(doc: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = json.loads(json.dumps(doc))
    result.setdefault("boards", {})
    result.setdefault("elements", {})
    result.setdefault("order", [])
    return result


def new_id(taken: Iterable[str]) -> str:
    used = set(taken)
    while True:
        candidate = "e" + uuid.uuid4().hex[:7]
        if candidate not in used:
            return candidate


def _merge_fields(item: dict[str, Any], changes: Mapping[str, Any], *, style: bool) -> dict[str, Any]:
    """``changes`` onto ``item``: a field given replaces the one there, ``None`` removes it; ``style``
    is merged key by key the same way, so changing a fill keeps the stroke."""
    merged = dict(item)
    for key, value in changes.items():
        if key == "id":
            continue
        if style and key == "style" and isinstance(value, dict):
            current = dict(merged.get("style") or {})
            for name, setting in value.items():
                if setting is None:
                    current.pop(name, None)
                else:
                    current[name] = setting
            if current:
                merged["style"] = current
            else:
                merged.pop("style", None)
        elif value is None:
            merged.pop(key, None)
        else:
            merged[key] = value
    return merged


def _shift(item: dict[str, Any], dx: float, dy: float) -> None:
    if item.get("type") != "arrow":
        item["x"] = item["x"] + dx
        item["y"] = item["y"] + dy
        return
    if item.get("bends"):
        item["bends"] = [[x + dx, y + dy] for x, y in item["bends"]]
    for end in ("from", "to"):
        if "id" not in item[end]:
            item[end] = {**item[end], "x": item[end]["x"] + dx, "y": item[end]["y"] + dy}


def _move(doc: dict[str, Any], names: list[str], dx: float, dy: float) -> set[str]:
    """Move ``names`` by ``dx, dy``; a section takes what it holds along, an arrow whose two ends both
    move takes its bends along. Returns everything that moved."""
    boards, elements = doc["boards"], doc["elements"]
    moving: list[str] = []
    queue = list(names)
    while queue:
        name = queue.pop(0)
        if name in moving:
            continue
        moving.append(name)
        if elements.get(name, {}).get("type") == "section":
            queue.extend(children(doc, name))
    moved = set(moving)
    for name in moving:
        _shift(boards[name] if name in boards else elements[name], dx, dy)
    for element_id, element in elements.items():
        if element["type"] != "arrow" or element_id in moved:
            continue
        ends = [element[end].get("id") for end in ("from", "to")]
        if all(end in moved for end in ends if end is not None) and any(end is not None for end in ends) and element.get("bends"):
            element["bends"] = [[x + dx, y + dy] for x, y in element["bends"]]
            moved.add(element_id)
    return moved


def _reorder(doc: dict[str, Any], name: str, to: str) -> None:
    order = drawing_order(doc)
    index = order.index(name)
    order.pop(index)
    if to == "front":
        order.append(name)
    elif to == "back":
        order.insert(0, name)
    elif to == "forward":
        order.insert(min(index + 1, len(order)), name)
    else:
        order.insert(max(index - 1, 0), name)
    doc["order"] = order


def _delete(doc: dict[str, Any], name: str) -> set[str]:
    """Remove an element or an artboard's box with every arrow on it; what named a deleted section as
    its parent stays, without the parent. Returns everything it changed."""
    boards, elements = doc["boards"], doc["elements"]
    touched = {name}
    if name in boards:
        boards.pop(name)
        launch = doc.get("launch")
        if isinstance(launch, dict) and launch.get("file") == name:
            doc["launch"] = {"view": "canvas"}
    else:
        elements.pop(name)
    for element_id in list(elements):
        element = elements[element_id]
        if element["type"] == "arrow" and name in (element["from"].get("id"), element["to"].get("id")):
            elements.pop(element_id)
            touched.add(element_id)
        elif element.get("parent") == name:
            element.pop("parent")
            touched.add(element_id)
    doc["order"] = [item for item in doc["order"] if item in elements or item in boards]
    return touched


def _target(doc: dict[str, Any], name: Any, what: str, *, boards: bool = True) -> str:
    if not isinstance(name, str) or not (name in doc["elements"] or (boards and name in doc["boards"])):
        raise CanvasError(f"{what}: no {'element or artboard' if boards else 'element'} {name} on this canvas")
    return name


def apply_ops(doc: dict[str, Any], ops: Iterable[Any]) -> tuple[dict[str, Any], set[str]]:
    """Apply operations to a copy of ``doc``; returns it checked, with every id the operations touched
    (an arrow deleted with its end among them, the contents a section carried).

    - ``{"op": "add", "id", "element"}``: a new element, drawn on top (a section at the back, under
      what it frames).
    - ``{"op": "update", "id", "changes"}``: fields replaced, ``None`` removing one; ``style`` merged
      key by key. On an artboard it changes the box (``x, y, w, h, title, page`` …).
    - ``{"op": "delete", "id"}``: an element or an artboard's box, with every arrow on it; deleting a
      section leaves what it holds.
    - ``{"op": "move", "id", "dx", "dy"}`` or ``{"op": "move", "id", "x", "y"}``: a section carries
      what it holds. ``{"op": "move", "ids", "dx", "dy"}`` moves several, each once.
    - ``{"op": "reorder", "id", "to": "front" | "back" | "forward" | "backward"}``.
    - ``{"op": "board", "file", "box"}``: an artboard's box, made or merged.
    - ``{"op": "page", "id", "name"}``: a page, made or renamed.
    """
    doc = _copy(doc)
    boards, elements = doc["boards"], doc["elements"]
    touched: set[str] = set()
    for op in ops:
        if not isinstance(op, dict):
            raise CanvasError("every operation is an object")
        name = op.get("op")
        if name == "add":
            element_id = op.get("id")
            if not isinstance(element_id, str) or not ELEMENT_ID.match(element_id):
                raise CanvasError(f"element id {element_id!r}: ids are 1 to 64 letters, digits, _ or -")
            if element_id in elements:
                raise CanvasError(f"the id {element_id} is already an element of this canvas; update it, or pick a new id")
            element = dict(op.get("element") or {})
            check_element(element_id, element)
            elements[element_id] = element
            doc["order"] = [item for item in drawing_order(doc) if item != element_id]
            if element["type"] == "section":
                doc["order"].insert(0, element_id)
            else:
                doc["order"].append(element_id)
            touched.add(element_id)
        elif name == "update":
            target = _target(doc, op.get("id"), "update")
            changes = op.get("changes")
            if not isinstance(changes, dict):
                raise CanvasError(f"update {target}: changes is an object")
            if target in boards:
                boards[target] = _merge_fields(boards[target], changes, style=False)
                check_board(target, boards[target])
            else:
                if "type" in changes and changes["type"] != elements[target]["type"]:
                    raise CanvasError(f"update {target}: an element keeps its type; delete it and add a new one")
                elements[target] = _merge_fields(elements[target], changes, style=True)
                check_element(target, elements[target])
            touched.add(target)
        elif name == "delete":
            touched |= _delete(doc, _target(doc, op.get("id"), "delete"))
        elif name == "move" and "ids" in op:
            names = op["ids"]
            if not isinstance(names, list) or not names:
                raise CanvasError("move: ids is a list of elements and artboards")
            dx, dy = op.get("dx", 0), op.get("dy", 0)
            if not _number(dx) or not _number(dy):
                raise CanvasError("moving several items at once takes dx and dy as numbers")
            touched |= _move(doc, [_target(doc, each, "move") for each in names], dx, dy)
        elif name == "move":
            target = _target(doc, op.get("id"), "move")
            item = boards.get(target) or elements[target]
            if "dx" in op or "dy" in op:
                dx, dy = op.get("dx", 0), op.get("dy", 0)
            elif item.get("type") == "arrow":
                raise CanvasError(f"move {target}: an arrow moves by dx, dy; it has no place of its own")
            else:
                dx, dy = op.get("x", item["x"]), op.get("y", item["y"])
                if _number(dx) and _number(dy):
                    dx, dy = dx - item["x"], dy - item["y"]
            if not _number(dx) or not _number(dy):
                raise CanvasError(f"move {target}: give dx and dy, or x and y, as numbers")
            touched |= _move(doc, [target], dx, dy)
        elif name == "reorder":
            target = _target(doc, op.get("id"), "reorder")
            to = op.get("to")
            if to not in ("front", "back", "forward", "backward"):
                raise CanvasError(f"reorder {target}: to is front, back, forward or backward")
            _reorder(doc, target, to)
            touched.add(target)
        elif name == "board":
            file, box = op.get("file"), op.get("box")
            if not isinstance(box, dict):
                raise CanvasError(f"board {file}: box is an object")
            fresh = file not in boards
            merged = _merge_fields(boards.get(file, {}), box, style=False)
            check_board(file, merged)
            boards[file] = merged
            if fresh:
                doc["order"] = [*drawing_order(doc)]
            touched.add(str(file))
        elif name == "page":
            page_id, page_name = op.get("id"), op.get("name")
            if not isinstance(page_id, str) or not PAGE_ID.match(page_id) or not isinstance(page_name, str):
                raise CanvasError("a page is {id, name}: an id of letters, digits, _ or -, and its name")
            pages = list(doc.get("pages") or [])
            for index, page in enumerate(pages):
                if page.get("id") == page_id:
                    pages[index] = {**page, "name": page_name}
                    break
            else:
                pages.append({"id": page_id, "name": page_name})
            doc["pages"] = pages
            touched.add(PAGES)
        else:
            raise CanvasError("an operation is add, update, delete, move, reorder, board or page")
    return check(doc), touched


def referenced(ops: Iterable[Any]) -> set[str]:
    """Every id the operations name: the items they change and the ends of the arrows they put. One
    the other writer deleted is a conflict about that item, not a broken canvas."""
    names: set[str] = set()
    for op in ops:
        if not isinstance(op, dict):
            continue
        if op.get("op") in ("update", "delete", "move", "reorder") and isinstance(op.get("id"), str):
            names.add(op["id"])
        if op.get("op") == "move" and isinstance(op.get("ids"), list):
            names.update(str(each) for each in op["ids"])
        found = op.get("element") if op.get("op") == "add" else op.get("changes") if op.get("op") == "update" else None
        if isinstance(found, dict):
            for end in ("from", "to"):
                if isinstance(found.get(end), dict) and isinstance(found[end].get("id"), str):
                    names.add(found[end]["id"])
            if isinstance(found.get("parent"), str):
                names.add(found["parent"])
    return names


def merge(base: dict[str, Any], live: dict[str, Any], ops: list[Any]) -> tuple[dict[str, Any], set[str]]:
    """``ops``, written against ``base``, applied to ``live``. :class:`Stale` when an item they touch,
    or one an arrow they put hangs on, changed between the two: those are the writer's to look at
    again. Anything else the other writer did is kept."""
    try:
        doc, touched = apply_ops(live, ops)
    except CanvasError:
        if base is live:
            raise
        present = {*live.get("boards", {}), *live.get("elements", {})}
        gone = sorted(name for name in referenced(ops) - present if name in base.get("boards", {}) or name in base.get("elements", {}))
        if gone:
            raise Stale(gone) from None
        raise
    if base is not live:
        stale = sorted(touched & changed_ids(base, live))
        if stale:
            raise Stale(stale)
    return doc, touched


# -- what the agent's tools say, as operations ------------------------------------------------------------

def _bounds(doc: dict[str, Any], page: str | None) -> tuple[float, float, float, float] | None:
    """Left, top, right and bottom of everything on ``page`` that has a place."""
    boxes = []
    for item in (*doc.get("boards", {}).values(), *doc.get("elements", {}).values()):
        if page is not None and _page_of(doc, item) != page:
            continue
        box = _box(item)
        if box is not None:
            boxes.append(box)
    if not boxes:
        return None
    return min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[0] + b[2] for b in boxes), max(b[1] + b[3] for b in boxes)


def _end_spec(value: Any) -> Any:
    """An arrow end as the agent may write it: a bare id stands for ``{"id": id}``."""
    return {"id": value} if isinstance(value, str) else value


def element_ops(current: dict[str, Any], specs: list[Any], *, direction: str = "right") -> list[dict[str, Any]]:
    """``add`` operations for the elements the agent gave. Missing types are guessed (an entry with
    ``from`` and ``to`` is an arrow, anything else a rectangle); a sticky without a size is 200 by 200,
    an embed 1280 by 800; and the boxes without a place are laid out as a graph of the arrows between
    them, to the right of everything already on their page."""
    taken = {*current.get("elements", {})}
    pages = current.get("pages") or []
    first_page = pages[0]["id"] if pages else None
    made: list[tuple[str, dict[str, Any]]] = []
    for spec in specs:
        if not isinstance(spec, dict):
            raise CanvasError("every element to add is an object")
        element = {key: value for key, value in spec.items() if key != "id"}
        element_id = spec.get("id") if spec.get("id") is not None else new_id(taken | {name for name, _ in made})
        if not isinstance(element_id, str) or not ELEMENT_ID.match(element_id):
            raise CanvasError(f"element id {element_id!r}: ids are 1 to 64 letters, digits, _ or -")
        if element_id in taken or any(name == element_id for name, _ in made):
            raise CanvasError(f"the id {element_id} is already an element of this canvas; update it, or pick a new id")
        if "type" not in element:
            element["type"] = "arrow" if "from" in element or "to" in element else "shape"
        if element["type"] == "shape":
            element.setdefault("shape", "rect")
        if element["type"] == "arrow":
            element["from"], element["to"] = _end_spec(element.get("from")), _end_spec(element.get("to"))
        if element["type"] == "sticky":
            element.setdefault("w", STICKY_SIZE[0])
            element.setdefault("h", STICKY_SIZE[1])
        if element["type"] == "embed" and "w" not in element and "h" not in element:
            element["w"], element["h"] = EMBED_SIZE
        if first_page and "page" not in element:
            element["page"] = first_page
        made.append((element_id, element))
    unplaced = [(name, element) for name, element in made if element["type"] not in ("arrow", "path") and ("x" not in element or "y" not in element)]
    if unplaced:
        ids = {name for name, _ in unplaced}
        arrows = [element for _, element in made if element["type"] == "arrow" and element["from"].get("id") in ids and element["to"].get("id") in ids]
        pairs = [(arrow["from"]["id"], arrow["to"]["id"]) for arrow in arrows]
        page = unplaced[0][1].get("page", first_page)
        bounds = _bounds(current, page)
        origin = (0, 0) if bounds is None else (round(bounds[2] + GAP), round(bounds[1]))
        nodes = []
        for name, element in unplaced:
            node: dict[str, Any] = {"id": name, "text": element.get("text") or element.get("title") or ""}
            if element.get("w"):
                node["w"] = element["w"]
            if element.get("h"):
                node["h"] = element["h"]
            nodes.append(node)
        try:
            boxes, sides = layout(nodes, pairs, direction, origin=origin)
        except LayoutError as exc:
            raise CanvasError(str(exc)) from None
        for name, element in unplaced:
            x, y, width, height = boxes[name]
            element.setdefault("x", x)
            element.setdefault("y", y)
            if element["type"] != "text":
                element.setdefault("w", width)
                element.setdefault("h", height)
            else:
                element.setdefault("w", width)
        for arrow, (from_side, to_side) in zip(arrows, sides, strict=True):
            arrow["from"].setdefault("side", from_side)
            arrow["to"].setdefault("side", to_side)
    for _name, element in made:
        if element["type"] == "shape" and not ("w" in element and "h" in element):
            width, height = box_size(str(element.get("text") or ""))
            element.setdefault("w", width)
            element.setdefault("h", height)
    return [{"op": "add", "id": name, "element": element} for name, element in made]


def board_ops(current: dict[str, Any], specs: list[Any]) -> list[dict[str, Any]]:
    """``board`` operations for the artboard boxes the agent gave (``{file, x?, y?, w?, h?, title?, page?,
    expand?, is_interactive?, radius?}``; ``html`` is the tool's, not the canvas's). A new artboard
    without a place goes right of the last artboard of its page, 80 px on; one without a size is
    1280 by 800."""
    boards = dict(current.get("boards", {}))
    pages = current.get("pages") or []
    ops = []
    for spec in specs:
        if not isinstance(spec, dict) or not isinstance(spec.get("file"), str):
            raise CanvasError("every artboard is an object with its file, e.g. {\"file\": \"Cart.html\", \"w\": 390, \"h\": 844}")
        file = spec["file"]
        box = {key: value for key, value in spec.items() if key not in ("file", "html")}
        if file not in boards:
            if pages and "page" not in box:
                box["page"] = pages[0]["id"]
            box.setdefault("w", 1280)
            box.setdefault("h", 800)
            if "x" not in box or "y" not in box:
                row = [board for board in boards.values() if _page_of(current, board) == box.get("page") or not pages]
                if row:
                    right = max(board["x"] + board["w"] for board in row)
                    top = min(board["y"] for board in row)
                    box.setdefault("x", right + BOARD_GAP)
                    box.setdefault("y", top)
                else:
                    box.setdefault("x", 0)
                    box.setdefault("y", 0)
            boards[file] = box
        ops.append({"op": "board", "file": file, "box": box})
    return ops


def edit_ops(
    current: dict[str, Any], *, add: list[Any] | None = None, update: list[Any] | None = None, delete: list[Any] | None = None,
    move: list[Any] | None = None, reorder: list[Any] | None = None, boards: list[Any] | None = None, pages: list[Any] | None = None,
    direction: str = "right",
) -> list[dict[str, Any]]:
    """The operations ``CanvasEdit`` asks for, against the canvas it was read from, in this order:
    pages, deletions, artboard boxes, updates, additions (which may hang arrows on anything above),
    moves, reorders."""
    ops: list[dict[str, Any]] = []
    for page in pages or []:
        if not isinstance(page, dict):
            raise CanvasError("every page is {id, name}")
        ops.append({"op": "page", "id": page.get("id"), "name": page.get("name")})
    ops += [{"op": "delete", "id": str(name)} for name in delete or []]
    ops += board_ops(current, boards or [])
    for spec in update or []:
        if not isinstance(spec, dict) or not isinstance(spec.get("id"), str):
            raise CanvasError("every update is an object with the id of the element or the artboard file it changes")
        changes = {key: value for key, value in spec.items() if key != "id"}
        for end in ("from", "to"):
            if end in changes:
                changes[end] = _end_spec(changes[end])
        ops.append({"op": "update", "id": spec["id"], "changes": changes})
    ops += element_ops(current, list(add or []), direction=direction)
    for spec in move or []:
        if not isinstance(spec, dict):
            raise CanvasError("every move is {id, dx, dy}, {id, x, y} or {ids, dx, dy}")
        offsets = {key: spec[key] for key in ("dx", "dy", "x", "y") if key in spec}
        # Several ids move as one operation, so a section's contents named beside it move once.
        ops.append({"op": "move", "ids": spec["ids"], **offsets} if "ids" in spec else {"op": "move", "id": spec.get("id"), **offsets})
    for spec in reorder or []:
        if not isinstance(spec, dict):
            raise CanvasError("every reorder is {id, to: front|back|forward|backward}")
        ops.append({"op": "reorder", "id": spec.get("id"), "to": spec.get("to")})
    return ops


# -- conversions ------------------------------------------------------------------------------------------

def normalized(doc: dict[str, Any]) -> dict[str, Any]:
    """Pages listed (one, ``p1``, when there were none) and every artboard and element on one: the shape
    the migration and the tools write, so the app never guesses which page an item is on."""
    pages = doc.get("pages") or [dict(DEFAULT_PAGE)]
    doc["pages"] = pages
    first = pages[0]["id"]
    for item in (*doc.get("boards", {}).values(), *doc.get("elements", {}).values()):
        item.setdefault("page", first)
    return doc


def upgrade(old: dict[str, Any]) -> dict[str, Any]:
    """A version-1 canvas as version 2: each note becomes an element (a title note a big bold text, any
    other a sticky with its fill), ``order`` unchanged, every other key kept."""
    notes = old.get("notes") if isinstance(old.get("notes"), dict) else {}
    doc: dict[str, Any] = {"v": VERSION}
    for key, value in old.items():
        if key not in ("v", "notes"):
            doc[key] = value
    doc.setdefault("boards", {})
    elements: dict[str, Any] = {}
    taken = set(doc.get("boards", {}))
    for note_id, note in notes.items():
        if not isinstance(note, dict):
            continue
        element_id = _fresh(str(note_id), taken)
        taken.add(element_id)
        kept = {key: value for key, value in note.items() if key not in ("kind", "maxW", "fill", "w", "h", "text", "x", "y")}
        text = str(note.get("text") or "")
        x, y = note.get("x", 0), note.get("y", 0)
        if note.get("kind") == "title":
            element: dict[str, Any] = {"type": "text", **kept, "x": x, "y": y, "text": text}
            if _number(note.get("maxW")):
                element["w"] = note["maxW"]
            element["style"] = {**TITLE_STYLE, **(kept.get("style") or {})}
        else:
            width = note["w"] if _number(note.get("w")) and note["w"] > 0 else 240
            height = note["h"] if _number(note.get("h")) and note["h"] > 0 else max(STICKY_SIZE[1] * 0.6, text_height(text, width))
            element = {"type": "sticky", **kept, "x": x, "y": y, "w": width, "h": height, "text": text}
            style = dict(kept.get("style") or {})
            style.setdefault("fill", note.get("fill") if note.get("fill") in PALETTE else "yellow")
            element["style"] = style
        elements[element_id] = element
    doc["elements"] = elements
    doc.setdefault("order", [])
    doc["order"] = [name for name in doc["order"] if name in doc["boards"]]
    return normalized(doc)


_UNSAFE_ID = re.compile(r"[^A-Za-z0-9_-]+")


def _fresh(wanted: str, taken: set[str]) -> str:
    """``wanted`` as an element id: kept when it already is one and is free, else its letters and
    digits, else a new one, with a number added until it is free."""
    base = _UNSAFE_ID.sub("-", wanted).strip("-")[:56] or "e"
    candidate = base if ELEMENT_ID.match(base) else "e"
    suffix = 2
    while candidate in taken:
        candidate = f"{base}-{suffix}"
        suffix += 1
    return candidate


OBSIDIAN_PRESETS = {"1": "red", "2": "orange", "3": "yellow", "4": "green", "5": "teal", "6": "purple"}
"""JSON Canvas's six colour presets, as the palette names they are."""
HEX6 = re.compile(r"^#[0-9a-fA-F]{6}$")
KNOWN_NODE_KEYS = {"id", "type", "text", "file", "subpath", "url", "label", "artifact", "x", "y", "width", "height", "color", "daedalus"}
KNOWN_EDGE_KEYS = {"id", "fromNode", "toNode", "fromSide", "toSide", "fromEnd", "toEnd", "label", "color"}
SHAPE_HINTS = {"ellipse": "ellipse", "diamond": "diamond", "triangle": "triangle", "line": "line"}
"""The shape an Excalidraw conversion remembered in ``daedalus.shape``; anything else is a rectangle."""


def _board_colour(value: Any) -> str | None:
    if isinstance(value, str) and value in OBSIDIAN_PRESETS:
        return OBSIDIAN_PRESETS[value]
    if isinstance(value, str) and HEX_COLOUR.match(value):
        return value
    return None


def _whole(value: Any, default: float = 0) -> float:
    return value if _number(value) else default


def from_board(board: dict[str, Any], *, title: str = "", assets: Mapping[str, tuple[str, str]] | None = None) -> dict[str, Any]:
    """An old whiteboard's JSON Canvas board as a version-2 canvas.

    - a text card is a rectangle holding its markdown, in its colour (fill and stroke), at its size;
      one the Excalidraw conversion marked as an ellipse or a diamond keeps that shape, and one it
      marked as plain text becomes a text element in that colour;
    - a group is a section with its label;
    - a file card naming a picture among the artifact's ``assets`` (``{id: (name, content type)}``) is
      an image; any other file is a rectangle holding a link to it (an asset) or its path (a file of a
      workspace);
    - a link card is a rectangle holding the link;
    - an artifact card is an embed;
    - an edge is an arrow with its sides, ends, label and colour.

    Drawing order is the board's: nodes in their order, then the edges above them. An id that cannot be
    an element id is given one that can, and the arrows follow it.
    """
    nodes = [node for node in board.get("nodes", []) if isinstance(node, dict)]
    edges = [edge for edge in board.get("edges", []) if isinstance(edge, dict)]
    doc = empty(title)
    elements: dict[str, Any] = doc["elements"]
    ids: dict[str, str] = {}
    taken: set[str] = set()
    for node in nodes:
        node_id = str(node.get("id") or "")
        element_id = _fresh(node_id, taken)
        taken.add(element_id)
        ids[node_id] = element_id
    for node in nodes:
        element_id = ids[str(node.get("id") or "")]
        kind = node.get("type")
        colour = _board_colour(node.get("color"))
        extra = dict(node.get("daedalus") or {}) if isinstance(node.get("daedalus"), dict) else {}
        hint = extra.pop("shape", None)
        extra.pop("frame", None)
        element: dict[str, Any] = {key: value for key, value in node.items() if key not in KNOWN_NODE_KEYS}
        if extra:
            element["daedalus"] = extra
        element.update({"x": _whole(node.get("x")), "y": _whole(node.get("y"))})
        width = _whole(node.get("width"), 250) or 250
        height = _whole(node.get("height"), 60) or 60
        style: dict[str, Any] = {}
        if kind == "group":
            element = {"type": "section", **element, "w": width, "h": height, "title": str(node.get("label") or "")}
            if colour:
                style = {"fill": colour, "stroke": colour}
            if node.get("background"):
                element["background"] = node["background"]
        elif kind == "text" and hint == "text":
            element = {"type": "text", **element, "w": width, "h": height, "text": str(node.get("text") or "")}
            if colour:
                style = {"color": colour}
        elif kind == "artifact" and isinstance(node.get("artifact"), str) and ARTIFACT_ID.match(node["artifact"]):
            element = {"type": "embed", **element, "w": width, "h": height, "artifact": node["artifact"]}
        elif kind == "file" and str(node.get("file") or "").startswith("_blob/") and str(node["file"])[6:] in (assets or {}):
            asset = str(node["file"])[6:]
            name, content_type = (assets or {})[asset]
            if content_type.startswith("image/"):
                element = {"type": "image", **element, "w": width, "h": height, "asset": asset}
                if name:
                    element["name"] = name
            else:
                element = {"type": "shape", "shape": "rect", **element, "w": width, "h": height, "text": f"[{_link_words(name or asset)}](_blob/{asset})"}
                style = {"align": "left", "valign": "top"}
        else:
            if kind == "file":
                text = f"`{node.get('file') or ''}{node.get('subpath') or ''}`"
            elif kind == "link":
                url = str(node.get("url") or "")
                text = f"[{_link_words(url)}]({url})" if url else ""
            else:
                text = str(node.get("text") or "")
            shape = SHAPE_HINTS.get(str(hint), "rect")
            element = {"type": "shape", "shape": shape, **element, "w": width, "h": height, "text": text}
            if shape == "rect":
                # A JSON Canvas card is a page of markdown read from its top-left corner; a shape's
                # words sit in its middle by default.
                style = {"align": "left", "valign": "top"}
            if colour:
                style = {"fill": colour, "stroke": colour, **style}
        if style:
            element["style"] = style
        element["page"] = DEFAULT_PAGE["id"]
        elements[element_id] = element
    for edge in edges:
        source, target = ids.get(str(edge.get("fromNode"))), ids.get(str(edge.get("toNode")))
        if source is None or target is None:
            continue
        element_id = _fresh(str(edge.get("id") or f"{source}-{target}"), taken)
        taken.add(element_id)
        start: dict[str, Any] = {"id": source}
        end: dict[str, Any] = {"id": target}
        if edge.get("fromSide") in SIDES:
            start["side"] = edge["fromSide"]
        if edge.get("toSide") in SIDES:
            end["side"] = edge["toSide"]
        arrow: dict[str, Any] = {"type": "arrow", **{key: value for key, value in edge.items() if key not in KNOWN_EDGE_KEYS}, "page": DEFAULT_PAGE["id"], "from": start, "to": end}
        if isinstance(edge.get("label"), str) and edge["label"]:
            arrow["label"] = edge["label"]
        style = {"curve": "smooth", "head": "none" if edge.get("toEnd") == "none" else "arrow", "tail": "arrow" if edge.get("fromEnd") == "arrow" else "none"}
        colour = _board_colour(edge.get("color"))
        if colour:
            style = {"stroke": colour, **style}
        arrow["style"] = style
        elements[element_id] = arrow
    doc["order"] = list(elements)
    return doc


def _link_words(text: str) -> str:
    """Words safe inside a markdown link's brackets."""
    return text.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")


__all__ = [
    "INDEX",
    "CanvasError",
    "Stale",
    "apply_ops",
    "artifact_ids",
    "changed_ids",
    "check",
    "compact",
    "drawing_order",
    "edit_ops",
    "empty",
    "encode",
    "from_board",
    "load",
    "merge",
    "parse",
    "summary",
    "upgrade",
    "write",
]
