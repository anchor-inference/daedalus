"""A whiteboard's board: a JSON Canvas 1.0 document, checked, written as Obsidian writes it, and changed
item by item.

A whiteboard artifact keeps its board as one file, ``board.json``, in the format Obsidian opens
(jsoncanvas.org): ``nodes`` and ``edges``, each item an object with an ``id``, array order being
drawing order. Every key this module does not know is kept, on the document, a node and an edge alike,
because a file that went through Obsidian and back must not lose what a plugin wrote there.

One node type is ours: ``artifact``, a live view of another artifact of the same chat or project
(``{"type": "artifact", "artifact": "<id>"}``), which is what a page the agent wrote looks like on a
board. Obsidian draws a node type it does not know as nothing and keeps it, so the file still opens
there. A ``file`` node whose path starts with ``_blob/`` names an asset of the whiteboard (a picture,
an attachment); any other path is a file of a workspace and shown as a name only.

The writer reproduces Obsidian's own layout (tabs, one plain item per line, no spaces after colons,
integers without a decimal point, no newline at the end): exported into a vault under git, the file
then changes only on the lines that really changed, and the agent reading ``board.json`` with line
numbers sees one item per line.

Both writers change a board by operations on items (``put`` and ``delete`` by id). The artifact's
conflict rule is per file, and a board is one file, so two writers would refuse each other on every
save; :func:`merge` brings back what the old canvas did with a clock on every item: a writer whose
base is behind still lands when none of the items it touches changed between its base and the live
board, and is refused, naming those items, when one did.
"""

from __future__ import annotations

import json
import math
import re
import uuid
from collections.abc import Iterable
from typing import Any

from daedalus.artifacts.whiteboard_layout import LayoutError, card_size, layout

BOARD = "board.json"
NODE_TYPES = ("text", "file", "link", "group", "artifact")
SIDES = ("top", "right", "bottom", "left")
ENDS = ("none", "arrow")
BACKGROUND_STYLES = ("cover", "ratio", "repeat")
PRESET_COLORS = ("1", "2", "3", "4", "5", "6")
"""Obsidian's presets: red, orange, yellow, green, cyan, purple. Each app picks its own shade."""
HEX_COLOR = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
ARTIFACT_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
ASSET_PREFIX = "_blob/"

MAX_BYTES = 4_000_000
"""A board past this is refused. Real boards are kilobytes; the cap is for an import."""
MAX_ITEMS = 5000
MAX_TEXT = 100_000
"""Characters in one card. A card that long is a document, and belongs in an artifact of its own."""
MAX_ID = 128
MAX_COORDINATE = 10_000_000
"""Coordinates beyond this are a broken file, not a big board."""
GAP = 120
"""Room between what is on the board and a card or a laid-out graph put beside it."""
EMBED_SIZE = (1280, 800)
"""An embedded artifact's frame when the writer gave no size: a desktop page at its own size."""
TEXT_EXCERPT = 600
NODE_KEYS = ("type", "text", "file", "subpath", "url", "label", "artifact", "background", "backgroundStyle", "x", "y", "width", "height", "color")
EDGE_KEYS = {"from": "fromNode", "to": "toNode", "fromSide": "fromSide", "toSide": "toSide", "fromEnd": "fromEnd", "toEnd": "toEnd", "label": "label", "color": "color"}


class WhiteboardError(ValueError):
    """A board or an operation that cannot be accepted, in words the writer can act on."""


class Stale(Exception):
    """Items an edit touches changed between the writer's base and the live board."""

    def __init__(self, ids: list[str]) -> None:
        super().__init__(f"changed since your version: {', '.join(ids)}")
        self.ids = ids


def empty() -> dict[str, Any]:
    return {"nodes": [], "edges": []}


def _integer(value: Any, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise WhiteboardError(f"{what} must be a number")
    number = round(value)
    if abs(number) > MAX_COORDINATE:
        raise WhiteboardError(f"{what} is out of range")
    return number


def _text(value: Any, what: str, *, limit: int = MAX_TEXT, required: bool = True) -> str | None:
    if value is None and not required:
        return None
    if not isinstance(value, str):
        raise WhiteboardError(f"{what} must be text")
    if len(value) > limit:
        raise WhiteboardError(f"{what} is longer than {limit} characters")
    return value


def _color(value: Any, what: str) -> None:
    if value is None:
        return
    if not isinstance(value, str) or not (value in PRESET_COLORS or HEX_COLOR.match(value)):
        raise WhiteboardError(f"{what}: a colour is a preset \"1\" to \"6\" or #rrggbb")


def _identifier(item: dict[str, Any], what: str) -> str:
    value = item.get("id")
    if not isinstance(value, str) or not value or len(value) > MAX_ID or value != value.strip():
        raise WhiteboardError(f"{what} needs an id of 1 to {MAX_ID} characters")
    return value


def check_node(node: Any) -> dict[str, Any]:
    """The node with its numbers made whole, or :class:`WhiteboardError`. Unknown keys pass untouched."""
    if not isinstance(node, dict):
        raise WhiteboardError("a node is an object")
    node_id = _identifier(node, "a node")
    kind = node.get("type")
    if kind not in NODE_TYPES:
        raise WhiteboardError(f"node {node_id}: type is one of {', '.join(NODE_TYPES)}")
    checked = dict(node)
    for key in ("x", "y", "width", "height"):
        checked[key] = _integer(node.get(key), f"node {node_id}: {key}")
    if checked["width"] < 1 or checked["height"] < 1:
        raise WhiteboardError(f"node {node_id}: width and height must be at least 1")
    _color(node.get("color"), f"node {node_id}")
    if kind == "text":
        _text(node.get("text", ""), f"node {node_id}: text")
        checked.setdefault("text", "")
    elif kind == "file":
        path = _text(node.get("file"), f"node {node_id}: file", limit=1024)
        if not path:
            raise WhiteboardError(f"node {node_id}: a file node names a file")
        _text(node.get("subpath"), f"node {node_id}: subpath", limit=1024, required=False)
    elif kind == "link":
        _text(node.get("url"), f"node {node_id}: url", limit=4096)
    elif kind == "artifact":
        if not isinstance(node.get("artifact"), str) or not ARTIFACT_ID.match(node["artifact"]):
            raise WhiteboardError(f"node {node_id}: an artifact node names the artifact it shows by its id")
    else:
        _text(node.get("label"), f"node {node_id}: label", limit=1000, required=False)
        _text(node.get("background"), f"node {node_id}: background", limit=1024, required=False)
        style = node.get("backgroundStyle")
        if style is not None and style not in BACKGROUND_STYLES:
            raise WhiteboardError(f"node {node_id}: backgroundStyle is one of {', '.join(BACKGROUND_STYLES)}")
    extra = node.get("daedalus")
    if extra is not None and not isinstance(extra, dict):
        raise WhiteboardError(f"node {node_id}: daedalus is an object")
    return checked


def check_edge(edge: Any) -> dict[str, Any]:
    if not isinstance(edge, dict):
        raise WhiteboardError("an edge is an object")
    edge_id = _identifier(edge, "an edge")
    for key in ("fromNode", "toNode"):
        if not isinstance(edge.get(key), str) or not edge[key]:
            raise WhiteboardError(f"edge {edge_id}: {key} names a node")
    for key in ("fromSide", "toSide"):
        if edge.get(key) is not None and edge[key] not in SIDES:
            raise WhiteboardError(f"edge {edge_id}: {key} is one of {', '.join(SIDES)}")
    for key in ("fromEnd", "toEnd"):
        if edge.get(key) is not None and edge[key] not in ENDS:
            raise WhiteboardError(f"edge {edge_id}: {key} is none or arrow")
    _color(edge.get("color"), f"edge {edge_id}")
    _text(edge.get("label"), f"edge {edge_id}: label", limit=1000, required=False)
    return dict(edge)


def check(doc: Any) -> dict[str, Any]:
    """A whole board, checked: every item valid, ids unique across nodes and edges, every edge between
    two nodes that exist, and the written size within :data:`MAX_BYTES`."""
    if not isinstance(doc, dict):
        raise WhiteboardError("a board is a JSON object with nodes and edges")
    nodes, edges = doc.get("nodes", []), doc.get("edges", [])
    if not isinstance(nodes, list) or not isinstance(edges, list):
        raise WhiteboardError("nodes and edges are arrays")
    if len(nodes) + len(edges) > MAX_ITEMS:
        raise WhiteboardError(f"a board holds at most {MAX_ITEMS} nodes and edges")
    checked_nodes = [check_node(node) for node in nodes]
    checked_edges = [check_edge(edge) for edge in edges]
    seen: set[str] = set()
    for item in (*checked_nodes, *checked_edges):
        if item["id"] in seen:
            raise WhiteboardError(f"the id {item['id']} is used twice")
        seen.add(item["id"])
    node_ids = {node["id"] for node in checked_nodes}
    for edge in checked_edges:
        missing = [end for end in (edge["fromNode"], edge["toNode"]) if end not in node_ids]
        if missing:
            raise WhiteboardError(f"edge {edge['id']} points at {', '.join(missing)}, which is not a node of this board")
    # The two arrays lead, as Obsidian writes them; other top-level keys follow in their own order.
    result = {"nodes": checked_nodes, "edges": checked_edges, **{key: value for key, value in doc.items() if key not in ("nodes", "edges")}}
    if len(write(result).encode()) > MAX_BYTES:
        raise WhiteboardError(f"the board exceeds {MAX_BYTES // 1_000_000} MB")
    return result


def parse(data: bytes | str) -> dict[str, Any]:
    """``board.json`` read and checked. Obsidian writes an empty file for a new canvas, which is an
    empty board here too."""
    text = data.decode("utf-8") if isinstance(data, bytes) else data
    if len(text.encode()) > MAX_BYTES:
        raise WhiteboardError(f"{BOARD} exceeds {MAX_BYTES // 1_000_000} MB")
    if not text.strip():
        return empty()
    try:
        loaded = json.loads(text)
    except ValueError as exc:
        raise WhiteboardError(f"{BOARD} is not JSON: {exc.msg} at line {exc.lineno}") from None
    return check(loaded)


# -- writing ------------------------------------------------------------------------------------------

_LONE_SURROGATE = re.compile(r"[\ud800-\udfff]")


def _plain(value: Any) -> Any:
    """Numbers as JavaScript prints them: a whole float without its ``.0``, and nothing a JSON
    reader would choke on."""
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        return int(value) if value.is_integer() else value
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_plain(item) for item in value]
    return value


def compact(value: Any) -> str:
    """``JSON.stringify(value)``: no spaces, characters as they are, a lone surrogate escaped (Python
    would otherwise write a string no encoder can save)."""
    text = json.dumps(_plain(value), ensure_ascii=False, separators=(",", ":"))
    return _LONE_SURROGATE.sub(lambda match: f"\\u{ord(match.group()):04x}", text)


def _item(item: dict[str, Any]) -> str:
    if not any(isinstance(value, dict | list) for value in item.values()):
        return "\t\t" + compact(item)
    inner = ",\n".join(f"\t\t\t{compact(key)}:{compact(value)}" for key, value in item.items())
    return "\t\t{\n" + inner + "\n\t\t}"


def write(doc: dict[str, Any]) -> str:
    """The board in Obsidian's layout. No newline at the end: Obsidian writes none, and a file that
    gained one on every save would show a change nobody made."""
    parts = []
    for key, value in doc.items():
        if key in ("nodes", "edges") and isinstance(value, list):
            if not value:
                parts.append(f"\t{compact(key)}:[]")
            else:
                parts.append(f"\t{compact(key)}:[\n" + ",\n".join(_item(item) for item in value) + "\n\t]")
        else:
            parts.append(f"\t{compact(key)}:{compact(value)}")
    return "{\n" + ",\n".join(parts) + "\n}"


def encode(doc: dict[str, Any]) -> bytes:
    return write(doc).encode("utf-8")


# -- reading for people ---------------------------------------------------------------------------------

def category(item: dict[str, Any]) -> str:
    """What a reader calls an item: a card, a group, a link, a file, an artifact, or an edge."""
    if "fromNode" in item:
        return "edge"
    return {"text": "card", "group": "group", "link": "link", "file": "file", "artifact": "artifact"}.get(str(item.get("type")), "card")


def _items(doc: dict[str, Any]) -> dict[str, str]:
    return {item["id"]: compact(item) for item in (*doc.get("nodes", []), *doc.get("edges", [])) if isinstance(item, dict) and isinstance(item.get("id"), str)}


def changed_ids(before: dict[str, Any], after: dict[str, Any]) -> set[str]:
    """Ids added, removed or different between two boards; a change of drawing order counts for the
    items that moved in it."""
    old, new = _items(before), _items(after)
    ids = {key for key in old.keys() | new.keys() if old.get(key) != new.get(key)}
    for kind in ("nodes", "edges"):
        old_order = [item.get("id") for item in before.get(kind, []) if item.get("id") in new]
        new_order = [item.get("id") for item in after.get(kind, []) if item.get("id") in old]
        if old_order != new_order:
            ids.update(str(a) for a, b in zip(old_order, new_order, strict=False) if a != b)
    return ids


def counts(doc: dict[str, Any]) -> tuple[int, int]:
    return len(doc.get("nodes", [])), len(doc.get("edges", []))


def _excerpt(text: str) -> str:
    return text if len(text) <= TEXT_EXCERPT else text[: TEXT_EXCERPT - 1] + "…"


def _inside(group: dict[str, Any], node: dict[str, Any]) -> bool:
    return (node is not group and group["x"] <= node["x"] and group["y"] <= node["y"]
            and node["x"] + node["width"] <= group["x"] + group["width"] and node["y"] + node["height"] <= group["y"] + group["height"])


def summary(doc: dict[str, Any], *, assets: dict[str, str] | None = None, titles: dict[str, str] | None = None) -> str:
    """The board as the model needs it to plan an edit: every node with its id, kind, place, size,
    colour and words; which group holds which nodes; every edge as ``from.side -> to.side``. ``assets``
    names the whiteboard's assets by id, ``titles`` the artifacts its artifact nodes show."""
    nodes = doc.get("nodes", [])
    lines = ["nodes (drawing order, last on top):"] if nodes else ["the board is empty"]
    for node in nodes:
        head = f"  {node['id']} {node['type']} at {node['x']},{node['y']} size {node['width']}x{node['height']}"
        if node.get("color"):
            head += f" color {node['color']}"
        shape = (node.get("daedalus") or {}).get("shape")
        if shape:
            head += f" (was {shape})"
        if node["type"] == "text":
            head += f": {json.dumps(_excerpt(str(node.get('text', ''))), ensure_ascii=False)}"
        elif node["type"] == "file":
            path = str(node.get("file") or "")
            name = (assets or {}).get(path.removeprefix(ASSET_PREFIX)) if path.startswith(ASSET_PREFIX) else None
            head += f": {path}{node.get('subpath') or ''}" + (f" ({name})" if name else "")
        elif node["type"] == "link":
            head += f": {node.get('url')}"
        elif node["type"] == "artifact":
            title = (titles or {}).get(str(node.get("artifact")))
            head += f": shows artifact {node.get('artifact')}" + (f" {json.dumps(title, ensure_ascii=False)}" if title else " (not in this chat or its project)")
        else:
            members = [other["id"] for other in nodes if other["type"] != "group" and _inside(node, other)]
            head += f" label {json.dumps(node.get('label') or '', ensure_ascii=False)}; holds {', '.join(members) or 'nothing'}"
        lines.append(head)
    edges = doc.get("edges", [])
    if edges:
        lines.append("edges:")
    for edge in edges:
        line = f"  {edge['id']} {edge['fromNode']}.{edge.get('fromSide') or 'auto'} -> {edge['toNode']}.{edge.get('toSide') or 'auto'}"
        if edge.get("fromEnd") == "arrow" or edge.get("toEnd") == "none":
            line += f" ends {edge.get('fromEnd') or 'none'}/{edge.get('toEnd') or 'arrow'}"
        if edge.get("color"):
            line += f" color {edge['color']}"
        if edge.get("label"):
            line += f" {json.dumps(edge['label'], ensure_ascii=False)}"
        lines.append(line)
    return "\n".join(lines)


# -- operations -----------------------------------------------------------------------------------------

def _place(items: list[dict[str, Any]], item: dict[str, Any], at: str | None) -> None:
    index = next((i for i, existing in enumerate(items) if existing.get("id") == item["id"]), None)
    if index is not None and at is None:
        items[index] = item
        return
    if index is not None:
        items.pop(index)
    if at == "back":
        items.insert(0, item)
    else:
        items.append(item)


def apply_ops(doc: dict[str, Any], ops: Iterable[Any]) -> tuple[dict[str, Any], set[str]]:
    """Apply ``put`` and ``delete`` operations to a copy of ``doc``; returns it checked, with the ids
    the operations touched (a deleted node's edges among them).

    ``{"op": "put", "kind": "node" | "edge", "item": {...}, "at": "front" | "back"}`` inserts or
    replaces the item with that id; ``at`` moves it to the top or the bottom of the drawing order.
    ``{"op": "delete", "id": ...}`` removes a node with every edge on it, or an edge. Deleting a group
    leaves what lies inside it: a group is a frame drawn around cards, not their owner.
    """
    nodes = [dict(node) for node in doc.get("nodes", [])]
    edges = [dict(edge) for edge in doc.get("edges", [])]
    touched: set[str] = set()
    for op in ops:
        if not isinstance(op, dict):
            raise WhiteboardError("every operation is an object")
        name = op.get("op")
        if name == "put":
            kind, item, at = op.get("kind"), op.get("item"), op.get("at")
            if kind not in ("node", "edge"):
                raise WhiteboardError("put needs kind node or edge")
            if at is not None and at not in ("front", "back"):
                raise WhiteboardError("at is front or back")
            checked = check_node(item) if kind == "node" else check_edge(item)
            other = edges if kind == "node" else nodes
            if any(existing.get("id") == checked["id"] for existing in other):
                raise WhiteboardError(f"the id {checked['id']} already names {'an edge' if kind == 'node' else 'a node'}")
            _place(nodes if kind == "node" else edges, checked, at)
            touched.add(checked["id"])
        elif name == "delete":
            target = op.get("id")
            if not isinstance(target, str):
                raise WhiteboardError("delete needs the id of a node or an edge")
            if any(node.get("id") == target for node in nodes):
                nodes = [node for node in nodes if node.get("id") != target]
                attached = {edge["id"] for edge in edges if target in (edge.get("fromNode"), edge.get("toNode"))}
                edges = [edge for edge in edges if edge.get("id") not in attached]
                touched.update(attached)
            elif any(edge.get("id") == target for edge in edges):
                edges = [edge for edge in edges if edge.get("id") != target]
            else:
                raise WhiteboardError(f"no node or edge {target} on this board")
            touched.add(target)
        else:
            raise WhiteboardError("an operation is put or delete")
    extra = {key: value for key, value in doc.items() if key not in ("nodes", "edges")}
    return check({"nodes": nodes, "edges": edges, **extra}), touched


def referenced(ops: Iterable[Any]) -> set[str]:
    """The node ids the edges an operation puts depend on: an edge put onto a node the other writer
    deleted is a conflict about that node, not a broken board."""
    ends: set[str] = set()
    for op in ops:
        if isinstance(op, dict) and op.get("op") == "put" and op.get("kind") == "edge" and isinstance(op.get("item"), dict):
            ends.update(str(op["item"].get(key)) for key in ("fromNode", "toNode") if op["item"].get(key))
    return ends


def merge(base: dict[str, Any], live: dict[str, Any], ops: list[Any]) -> tuple[dict[str, Any], set[str]]:
    """``ops``, written against ``base``, applied to ``live``. :class:`Stale` when an item they touch,
    or a node an edge they put hangs on, changed between the two: those are the writer's to look at
    again. Anything else the other writer did is kept."""
    try:
        doc, touched = apply_ops(live, ops)
    except WhiteboardError:
        if base is live:
            raise
        gone = sorted(referenced(ops) - {node["id"] for node in live.get("nodes", [])})
        if gone:
            raise Stale(gone) from None
        raise
    if base is not live:
        stale = sorted(touched & changed_ids(base, live))
        if stale:
            raise Stale(stale)
    return doc, touched


# -- what the agent's tools say, as operations --------------------------------------------------------

def free_spot(nodes: list[dict[str, Any]]) -> tuple[int, int]:
    """Where a new card goes when the writer gave no place: right of everything, level with the top."""
    if not nodes:
        return 0, 0
    right = max(node["x"] + node["width"] for node in nodes)
    top = min(node["y"] for node in nodes)
    return right + GAP, top


def node_ops(current: dict[str, Any], specs: list[Any]) -> list[dict[str, Any]]:
    """Each entry merged onto the node it names, or made into a new one; a card given new words and no
    size grows to fit them, so the agent never has to compute one."""
    by_id = {node["id"]: node for node in current.get("nodes", [])}
    placed = list(current.get("nodes", []))
    ops = []
    for spec in specs:
        if not isinstance(spec, dict):
            raise WhiteboardError("every entry of nodes is an object")
        node_id = str(spec.get("id") or uuid.uuid4().hex[:16])
        old = by_id.get(node_id)
        node: dict[str, Any] = dict(old) if old else {"id": node_id, "type": spec.get("type") or ("artifact" if spec.get("artifact") else "text")}
        for key in NODE_KEYS:
            if key in spec:
                if spec[key] is None:
                    node.pop(key, None)
                else:
                    node[key] = spec[key]
        if node.get("type") == "text":
            node.setdefault("text", "")
        sized = "width" in spec or "height" in spec
        if node.get("type") == "artifact":
            if old is None and not sized:
                node["width"], node["height"] = EMBED_SIZE
        elif not sized and (old is None or "text" in spec or "label" in spec):
            words = str(node.get("text") or node.get("url") or node.get("file") or node.get("label") or "")
            width, height = card_size(words)
            if node["type"] == "group":
                width, height = max(width, 400), max(height, 300)
            if old is None:
                node["width"], node["height"] = width, height
            else:
                node["height"] = max(node["height"], height) if node["type"] == "text" else node["height"]
        if old is None and ("x" not in spec or "y" not in spec):
            x, y = free_spot(placed)
            node.setdefault("x", x)
            node.setdefault("y", y)
        placed.append(node)
        ops.append({"op": "put", "kind": "node", "item": node, **({"at": "back"} if old is None and node["type"] == "group" else {})})
    return ops


def edge_ops(current: dict[str, Any], specs: list[Any], taken: set[str]) -> list[dict[str, Any]]:
    by_id = {edge["id"]: edge for edge in current.get("edges", [])}
    ops = []
    for spec in specs:
        if not isinstance(spec, dict):
            raise WhiteboardError("every entry of edges is an object")
        old = by_id.get(str(spec.get("id") or ""))
        edge: dict[str, Any] = dict(old) if old else {}
        for key, field in EDGE_KEYS.items():
            if key in spec:
                if spec[key] is None:
                    edge.pop(field, None)
                else:
                    edge[field] = spec[key]
        if not edge.get("fromNode") or not edge.get("toNode"):
            raise WhiteboardError("an edge needs from and to: the ids of two nodes")
        if old is None:
            edge_id = str(spec.get("id") or f"{edge['fromNode']}-{edge['toNode']}")
            suffix = 2
            while edge_id in taken:
                edge_id, suffix = f"{edge['fromNode']}-{edge['toNode']}-{suffix}", suffix + 1
            edge = {"id": edge_id, **edge}
        taken.add(edge["id"])
        ops.append({"op": "put", "kind": "edge", "item": edge})
    return ops


def edit_ops(
    current: dict[str, Any], *, nodes: list[Any] | None = None, edges: list[Any] | None = None, delete_ids: list[Any] | None = None,
    layout_graph: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """The operations ``WhiteboardEdit`` asks for, against the board it was read from: deletions
    first, then the nodes it merges or adds, a laid-out graph beside everything, then the edges (which
    may join the new nodes)."""
    ops: list[dict[str, Any]] = [{"op": "delete", "id": str(item_id)} for item_id in delete_ids or []]
    ops += node_ops(current, nodes or [])
    taken = {item["id"] for item in (*current.get("nodes", []), *current.get("edges", []))}
    taken.update(op["item"]["id"] for op in ops if op["op"] == "put")
    if layout_graph:
        if not isinstance(layout_graph, dict):
            raise WhiteboardError("layout_graph is {nodes, edges, direction}")
        existing = current.get("nodes", [])
        right = max((node["x"] + node["width"] for node in existing), default=-GAP)
        top = min((node["y"] for node in existing), default=0)
        cards, lines = laid_out(layout_graph.get("nodes") or [], layout_graph.get("edges") or [], str(layout_graph.get("direction") or "right"), origin=(right + GAP, top))
        clash = [card["id"] for card in cards if card["id"] in taken]
        if clash:
            raise WhiteboardError(f"layout node ids already on the board: {', '.join(clash)}; pick new ids")
        ops += [{"op": "put", "kind": "node", "item": card} for card in cards]
        taken.update(card["id"] for card in cards)
        for line in lines:
            if line["id"] in taken:
                line["id"] = f"{line['id']}-{uuid.uuid4().hex[:6]}"
            taken.add(line["id"])
        ops += [{"op": "put", "kind": "edge", "item": line} for line in lines]
    ops += edge_ops(current, edges or [], taken)
    return ops


def laid_out(nodes: list[Any], edges: list[Any], direction: str = "right", *, origin: tuple[int, int] = (0, 0)) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Cards and edges placed by :func:`~daedalus.artifacts.whiteboard_layout.layout`, its refusals in
    this module's words."""
    try:
        return layout(nodes, edges, direction, origin=origin)
    except LayoutError as exc:
        raise WhiteboardError(str(exc)) from None


def artifact_ids(doc: dict[str, Any]) -> list[str]:
    """The artifacts the board's artifact nodes show, in drawing order, each once."""
    return list(dict.fromkeys(str(node["artifact"]) for node in doc.get("nodes", []) if node.get("type") == "artifact" and node.get("artifact")))


__all__ = [
    "ASSET_PREFIX",
    "BOARD",
    "NODE_TYPES",
    "Stale",
    "WhiteboardError",
    "apply_ops",
    "artifact_ids",
    "category",
    "changed_ids",
    "check",
    "check_edge",
    "check_node",
    "compact",
    "counts",
    "edit_ops",
    "empty",
    "encode",
    "laid_out",
    "merge",
    "parse",
    "summary",
    "write",
]
