"""Laying out a graph of canvas elements: the agent says what is connected, this says where it goes.

A model asked for coordinates places boxes on top of each other and draws arrows through them, so an
element the agent adds without a place is laid out here from the arrows between the new elements. Nodes go in layers along the flow (a node one
step after another goes one layer further), cycles are broken at the edge that closes them, and within
a layer nodes are ordered by where their neighbours sit, which keeps most edges from crossing. Every
edge leaves the side facing the next layer and enters the opposite one.

Box sizes are an estimate from the words, because the server has no fonts: generous on purpose,
since a box a little too big wastes a few pixels and one too small hides the end of its text.
"""

from __future__ import annotations

import math
from typing import Any


class LayoutError(ValueError):
    """A graph that cannot be laid out, in words the agent can act on."""

MAX_NODES = 300
MAX_EDGES = 600
CHAR_WIDTH = 8.4
"""An average glyph of the canvas body text, Latin and Cyrillic alike, rounded up."""
LINE_HEIGHT = 24
MIN_WIDTH, MAX_WIDTH = 180, 360
MIN_HEIGHT = 60
PADDING_X, PADDING_Y = 32, 28
LAYER_GAP = 120
SIBLING_GAP = 56


def box_size(text: str) -> tuple[int, int]:
    """Width and height for a box holding ``text``: as narrow as its longest line allows, wrapped
    at :data:`MAX_WIDTH`, and tall enough for the lines that makes."""
    lines = text.split("\n") or [""]
    longest = max((len(line) for line in lines), default=0)
    width = min(MAX_WIDTH, max(MIN_WIDTH, math.ceil(longest * CHAR_WIDTH + PADDING_X)))
    per_line = max(1, int((width - PADDING_X) / CHAR_WIDTH))
    rows = sum(max(1, math.ceil(len(line) / per_line)) for line in lines)
    height = max(MIN_HEIGHT, rows * LINE_HEIGHT + PADDING_Y)
    return width, height


def text_height(text: str, width: float) -> int:
    """The height ``text`` takes wrapped at ``width``, with the same padding as :func:`box_size`."""
    per_line = max(1, int((width - PADDING_X) / CHAR_WIDTH))
    rows = sum(max(1, math.ceil(len(line) / per_line)) for line in text.split("\n"))
    return max(MIN_HEIGHT, rows * LINE_HEIGHT + PADDING_Y)


def _layers(order: list[str], edges: list[tuple[str, str]]) -> dict[str, int]:
    """Longest-path layers over the graph with the edges that close a cycle left out."""
    outgoing: dict[str, list[str]] = {node: [] for node in order}
    for source, target in edges:
        outgoing[source].append(target)
    state: dict[str, int] = {}
    forward: list[tuple[str, str]] = []

    def visit(node: str) -> None:
        # Iterative depth-first search: a long chain must not reach Python's recursion limit.
        stack = [(node, iter(outgoing[node]))]
        state[node] = 1
        while stack:
            current, children = stack[-1]
            child = next(children, None)
            if child is None:
                state[current] = 2
                stack.pop()
                continue
            if state.get(child) == 1:
                continue  # closes a cycle: drawn, but it does not push its target a layer further
            forward.append((current, child))
            if child not in state:
                state[child] = 1
                stack.append((child, iter(outgoing[child])))

    for node in order:
        if node not in state:
            visit(node)
    layer = dict.fromkeys(order, 0)
    changed = True
    while changed:
        changed = False
        for source, target in forward:
            if layer[target] < layer[source] + 1:
                layer[target] = layer[source] + 1
                changed = True
    return layer


def _ordered(order: list[str], layer: dict[str, int], edges: list[tuple[str, str]]) -> list[list[str]]:
    rows: list[list[str]] = [[] for _ in range(max(layer.values(), default=0) + 1)]
    for node in order:
        rows[layer[node]].append(node)
    neighbours: dict[str, list[str]] = {node: [] for node in order}
    for source, target in edges:
        neighbours[source].append(target)
        neighbours[target].append(source)
    for _ in range(2):
        for index in range(1, len(rows)):
            place = {node: position for position, node in enumerate(rows[index - 1])}
            rows[index].sort(key=lambda node: (sum(place[n] for n in neighbours[node] if n in place) / max(1, sum(1 for n in neighbours[node] if n in place))) if any(n in place for n in neighbours[node]) else math.inf)
    return rows


Box = tuple[int, int, int, int]


def layout(nodes: list[dict[str, Any]], edges: list[tuple[str, str]], direction: str = "right", *, origin: tuple[int, int] = (0, 0)) -> tuple[dict[str, Box], list[tuple[str, str]]]:
    """Boxes (``x, y, w, h``) for ``nodes`` (``{id, text?, w?, h?}``: a size given is kept, a missing
    one estimated from the words), laid out from ``origin`` along ``direction`` (``right`` or
    ``down``), and for each of ``edges`` (pairs of node ids) the sides it leaves and enters by."""
    if direction not in ("right", "down"):
        raise LayoutError("direction is right or down")
    if len(nodes) > MAX_NODES or len(edges) > MAX_EDGES:
        raise LayoutError(f"a layout takes at most {MAX_NODES} elements and {MAX_EDGES} arrows")
    specs: dict[str, dict[str, Any]] = {}
    for node in nodes:
        specs[str(node["id"])] = node
    for source, target in edges:
        if source not in specs or target not in specs:
            raise LayoutError(f"arrow {source} -> {target} needs two elements of this layout")
    order = list(specs)
    rows = _ordered(order, _layers(order, edges), edges)
    sizes: dict[str, tuple[int, int]] = {}
    for node_id in order:
        spec = specs[node_id]
        width, height = box_size(str(spec.get("text") or ""))
        sizes[node_id] = (round(spec["w"]) if spec.get("w") else width, round(spec["h"]) if spec.get("h") else height)
    placed: dict[str, Box] = {}
    along = origin[0] if direction == "right" else origin[1]
    breadths = [sum((sizes[n][1] if direction == "right" else sizes[n][0]) for n in row) + SIBLING_GAP * (len(row) - 1) for row in rows]
    widest = max(breadths, default=0)
    for row, breadth in zip(rows, breadths, strict=True):
        across = (origin[1] if direction == "right" else origin[0]) + (widest - breadth) // 2
        depth = max(((sizes[n][0] if direction == "right" else sizes[n][1]) for n in row), default=0)
        for node_id in row:
            width, height = sizes[node_id]
            x, y = (along + (depth - width) // 2, across) if direction == "right" else (across, along + (depth - height) // 2)
            placed[node_id] = (x, y, width, height)
            across += (height if direction == "right" else width) + SIBLING_GAP
        along += depth + LAYER_GAP
    forward_side, back_side = ("right", "left") if direction == "right" else ("bottom", "top")
    layer_of = {node_id: index for index, row in enumerate(rows) for node_id in row}
    sides = []
    for source, target in edges:
        if layer_of[target] == layer_of[source]:
            # Two boxes of one layer sit side by side across the flow: the arrow runs across too.
            pair = ("bottom", "top") if direction == "right" else ("right", "left")
            axis = 1 if direction == "right" else 0
            if placed[target][axis] < placed[source][axis]:
                pair = (pair[1], pair[0])
        else:
            pair = (back_side, forward_side) if layer_of[target] < layer_of[source] else (forward_side, back_side)
        sides.append(pair)
    return {node_id: placed[node_id] for node_id in order}, sides


__all__ = ["LayoutError", "box_size", "layout", "text_height"]
