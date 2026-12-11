"""The design canvas: version 2's checks, writer and item operations, the merge that lets two writers share one
file, the conversions from version 1 and from an old whiteboard's board, the agent's tools, the element
addresses comments pin to, the migrations that brought every old canvas and whiteboard here, and the link
that still takes an old canvas address to the artifact it became."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from protocore.contracts.tools import ToolContext

from daedalus.artifacts import addresses, canvas, comment_delivery, view_context
from daedalus.artifacts import types as artifact_types
from daedalus.config import RuntimeConfig, Settings, _migrate_canvas_to_artifacts
from daedalus.host.session_runner import SessionManager
from daedalus.stores import canvas_migration
from daedalus.stores import database as schema
from daedalus.stores.artifacts import ArtifactError, digest, store_for
from daedalus.stores.database import Database
from daedalus.stores.notes import Scope
from daedalus.tools import artifacts as artifact_tools
from tests.unit.test_projects import HEADERS, _app


def _doc(**elements: Any) -> dict[str, Any]:
    return {"v": 2, "title": "T", "pages": [{"id": "p1", "name": "Page 1"}], "boards": {"Main.html": {"x": 0, "y": 0, "w": 400, "h": 300, "page": "p1"}},
            "elements": elements, "order": []}


def _shape(x: float = 0, y: float = 0, text: str = "", **extra: Any) -> dict[str, Any]:
    return {"type": "shape", "shape": "rect", "x": x, "y": y, "w": 200, "h": 80, "text": text, "page": "p1", **extra}


DOC = _doc(
    sec={"type": "section", "x": -40, "y": -40, "w": 1000, "h": 500, "title": "Flow", "page": "p1"},
    a=_shape(500, 0, "A"),
    b=_shape(800, 0, "B", style={"fill": "teal", "stroke": "#2dd4bf"}),
    ab={"type": "arrow", "from": {"id": "a", "side": "right"}, "to": {"id": "b"}, "bends": [[700, 40]], "label": "next", "page": "p1"},
    far=_shape(3000, 3000, "far away"),
)


# -- the format -----------------------------------------------------------------------------------------


def test_the_canvas_keeps_what_it_does_not_know_and_writes_one_item_per_line() -> None:
    doc = {**DOC, "theme": "dark", "elements": {**DOC["elements"], "a": {**DOC["elements"]["a"], "plugin": {"k": 1}, "style": {"glow": 3}}}}
    checked = canvas.check(json.loads(json.dumps(doc)))
    assert checked["theme"] == "dark" and checked["elements"]["a"]["plugin"] == {"k": 1} and checked["elements"]["a"]["style"] == {"glow": 3}
    text = canvas.write(checked)
    lines = text.split("\n")
    assert lines[0] == "{" and ' "v":2,' in lines and any(line.startswith('  "a":{"type":"shape"') for line in lines)
    assert sum(1 for line in lines if line.startswith('  "')) == len(doc["elements"]) + len(doc["boards"]), "one artboard or element per line"
    assert canvas.parse(text.encode()) == checked
    assert canvas.write({"v": 2, "x": 1.0}) == '{\n "v":2,\n "x":1\n}\n', "whole numbers lose their .0, as JavaScript writes them"


@pytest.mark.parametrize(("doc", "words"), [
    ({"boards": {}}, "v is 2"),
    (_doc(a={"type": "blob", "x": 0, "y": 0}), "type is one of"),
    (_doc(**{"bad id": _shape()}), "ids are 1 to 64"),
    (_doc(a={**_shape(), "shape": "star"}), "shape is one of rect"),
    (_doc(a={**_shape(), "w": 0}), "w is a number above 0"),
    (_doc(a={"type": "sticky", "x": 0, "y": 0, "style": {"fill": "neon"}}), "palette name"),
    (_doc(a={**_shape(), "style": {"strokeWidth": 500}}), "strokeWidth is a number from 0 to 100"),
    (_doc(a={**_shape(), "style": {"align": "justify"}}), "align is one of"),
    (_doc(e={"type": "arrow", "from": {"id": "ghost"}, "to": {"x": 0, "y": 0}}), "ghost, which is neither"),
    (_doc(a=_shape(), e={"type": "arrow", "from": {"id": "a"}, "to": {"id": "f"}}, f={"type": "arrow", "from": {"id": "a"}, "to": {"x": 1, "y": 1}}), "which is an arrow"),
    (_doc(a={"type": "arrow", "from": {"id": "Main.html", "side": "middle"}, "to": {"x": 0, "y": 0}}), "side is one of"),
    (_doc(a={**_shape(), "page": "p9"}), "page p9 is not in pages"),
    (_doc(a={**_shape(), "parent": "a"}), "is not a section"),
    (_doc(a={"type": "path", "x": 0, "y": 0, "points": []}), "points is a list"),
    (_doc(a={"type": "image", "x": 0, "y": 0, "w": 9, "h": 9}), "ArtifactUpload"),
    ({**_doc(a=_shape()), "order": ["a", "a"]}, "order names a twice"),
    ({**_doc(), "order": ["Ghost.html"]}, "neither an artboard nor an element"),
])
def test_a_canvas_the_app_cannot_draw_is_refused_in_words(doc: dict[str, Any], words: str) -> None:
    with pytest.raises(canvas.CanvasError, match=words):
        canvas.check(doc)
    with pytest.raises(artifact_types.TypeRuleError, match=words):
        artifact_types.check("design", {canvas.INDEX}, {canvas.INDEX: json.dumps(doc).encode()})


def test_a_sticky_sizes_itself_and_a_canvas_without_pages_takes_any_page() -> None:
    doc = {"v": 2, "elements": {"s": {"type": "sticky", "x": 0, "y": 0, "text": "why", "page": "anything"}}}
    assert canvas.check(doc) is doc
    assert artifact_types.check("design", {canvas.INDEX}, {canvas.INDEX: canvas.encode(doc)}) == []


# -- the operations -------------------------------------------------------------------------------------


def test_add_update_delete_and_reorder_keep_the_canvas_whole() -> None:
    doc, touched = canvas.apply_ops(DOC, [
        {"op": "add", "id": "c", "element": _shape(0, 400, "C")},
        {"op": "add", "id": "frame", "element": {"type": "section", "x": -100, "y": -100, "w": 50, "h": 50, "page": "p1"}},
        {"op": "update", "id": "b", "changes": {"text": "B2", "style": {"fill": "red", "stroke": None, "radius": 8}}},
        {"op": "update", "id": "Main.html", "changes": {"title": "Landing", "x": 10}},
        {"op": "reorder", "id": "far", "to": "back"},
    ])
    assert doc["elements"]["b"]["style"] == {"fill": "red", "radius": 8} and doc["elements"]["b"]["text"] == "B2", "style merges key by key"
    assert doc["boards"]["Main.html"]["title"] == "Landing" and doc["boards"]["Main.html"]["x"] == 10
    order = canvas.drawing_order(doc)
    assert order[0] == "far" and order[1] == "frame" and order[-1] == "c", "a new section goes to the back, a new element on top"
    assert touched == {"c", "frame", "b", "Main.html", "far"}
    with pytest.raises(canvas.CanvasError, match="keeps its type"):
        canvas.apply_ops(DOC, [{"op": "update", "id": "a", "changes": {"type": "sticky"}}])
    with pytest.raises(canvas.CanvasError, match="already an element"):
        canvas.apply_ops(DOC, [{"op": "add", "id": "a", "element": _shape()}])
    with pytest.raises(canvas.CanvasError, match="no element or artboard ghost"):
        canvas.apply_ops(DOC, [{"op": "delete", "id": "ghost"}])

    child = {**DOC, "elements": {**DOC["elements"], "kid": _shape(2000, 0, parent="sec")}, "launch": {"view": "focused", "file": "Main.html"}}
    gone, touched = canvas.apply_ops(child, [{"op": "delete", "id": "a"}, {"op": "delete", "id": "sec"}, {"op": "delete", "id": "Main.html"}])
    assert "ab" not in gone["elements"], "an arrow goes with the element it hangs on"
    assert "parent" not in gone["elements"]["kid"] and "b" in gone["elements"], "a section's contents stay"
    assert gone["boards"] == {} and gone["launch"] == {"view": "canvas"}
    assert touched == {"a", "ab", "sec", "kid", "Main.html"}


def test_a_section_carries_what_it_holds_and_the_arrows_between_them() -> None:
    doc, touched = canvas.apply_ops(DOC, [{"op": "move", "id": "sec", "dx": 100, "dy": 50}])
    elements = doc["elements"]
    assert (elements["sec"]["x"], elements["a"]["x"], elements["b"]["x"], doc["boards"]["Main.html"]["x"]) == (60, 600, 900, 100)
    assert elements["ab"]["bends"] == [[800, 90]] and elements["far"]["x"] == 3000
    assert touched == {"sec", "a", "b", "Main.html", "ab"}
    placed, _ = canvas.apply_ops(DOC, [{"op": "move", "id": "far", "x": 0, "y": 900}])
    assert (placed["elements"]["far"]["x"], placed["elements"]["far"]["y"]) == (0, 900)
    both, touched = canvas.apply_ops(DOC, [{"op": "move", "ids": ["sec", "a"], "dx": 10, "dy": 0}])
    assert both["elements"]["a"]["x"] == 510, "named beside its section, an element still moves once"
    free = {**DOC, "elements": {**DOC["elements"], "loose": {"type": "arrow", "from": {"x": 0, "y": 0}, "to": {"id": "far"}, "bends": [[5, 5]]}}}
    moved, _ = canvas.apply_ops(free, [{"op": "move", "id": "loose", "dx": 1, "dy": 2}])
    assert moved["elements"]["loose"]["from"] == {"x": 1, "y": 2} and moved["elements"]["loose"]["bends"] == [[6, 7]]
    with pytest.raises(canvas.CanvasError, match="moves by dx, dy"):
        canvas.apply_ops(DOC, [{"op": "move", "id": "ab", "x": 1, "y": 1}])


def test_a_stale_writer_lands_beside_other_changes_and_is_refused_on_its_own_items() -> None:
    live, _ = canvas.apply_ops(DOC, [{"op": "move", "id": "b", "dx": 300, "dy": 0}])
    merged, _ = canvas.merge(DOC, live, [{"op": "update", "id": "a", "changes": {"text": "renamed"}}])
    assert merged["elements"]["b"]["x"] == 1100 and merged["elements"]["a"]["text"] == "renamed", "the other writer's move is kept"
    with pytest.raises(canvas.Stale) as refused:
        canvas.merge(DOC, live, [{"op": "update", "id": "b", "changes": {"text": "mine"}}])
    assert refused.value.ids == ["b"]
    gone, _ = canvas.apply_ops(DOC, [{"op": "delete", "id": "far"}])
    with pytest.raises(canvas.Stale) as refused:
        canvas.merge(DOC, gone, [{"op": "add", "id": "to-far", "element": {"type": "arrow", "from": {"id": "a"}, "to": {"id": "far"}}}])
    assert refused.value.ids == ["far"], "an arrow onto an element the other writer deleted is a conflict about that element"
    with pytest.raises(canvas.CanvasError):
        canvas.merge(DOC, DOC, [{"op": "delete", "id": "nothing"}])
    paged, _ = canvas.apply_ops(DOC, [{"op": "page", "id": "p2", "name": "Mobile"}])
    with pytest.raises(canvas.Stale) as refused:
        canvas.merge(DOC, paged, [{"op": "page", "id": "p2", "name": "Phones"}])
    assert refused.value.ids == [canvas.PAGES]


def test_the_agent_adds_without_coordinates_and_the_diagram_is_laid_out_beside_the_canvas() -> None:
    ops = canvas.edit_ops(DOC, add=[
        {"id": "start", "text": "**Start**"}, {"id": "end", "type": "sticky", "text": "Done"},
        {"from": "start", "to": "end", "label": "then"}, {"type": "embed", "artifact": "pg1", "x": 0, "y": 2000},
    ], update=[{"id": "a", "style": {"fill": "yellow"}}], delete=["far"], boards=[{"file": "Two.html", "html": "<p>x</p>"}],
       pages=[{"id": "p2", "name": "Mobile"}])
    doc, _ = canvas.apply_ops(DOC, ops)
    elements = doc["elements"]
    start, end = elements["start"], elements["end"]
    assert start["type"] == "shape" and start["shape"] == "rect" and start["page"] == "p1"
    assert start["x"] == 3200 + canvas.GAP and end["x"] > start["x"] + start["w"], "laid out right of everything there was, then along the flow"
    assert (end["w"], end["h"]) == canvas.STICKY_SIZE
    arrow = next(element for element in elements.values() if element["type"] == "arrow" and element.get("label") == "then")
    assert arrow["from"] == {"id": "start", "side": "right"} and arrow["to"] == {"id": "end", "side": "left"}
    embed = next(element for element in elements.values() if element["type"] == "embed")
    assert (embed["w"], embed["h"]) == canvas.EMBED_SIZE
    assert elements["a"]["style"] == {"fill": "yellow"} and "far" not in elements
    assert doc["boards"]["Two.html"] == {"page": "p1", "w": 1280, "h": 800, "x": 480, "y": 0}, "a new artboard goes 80 px right of the row"
    assert [page["id"] for page in doc["pages"]] == ["p1", "p2"]
    with pytest.raises(canvas.CanvasError, match="direction"):
        canvas.edit_ops(DOC, add=[{"id": "x"}], direction="sideways")


def test_the_summary_names_ids_places_sections_arrows_assets_and_embeds() -> None:
    doc = {**DOC, "elements": {**DOC["elements"], "pic": {"type": "image", "x": 0, "y": 600, "w": 300, "h": 200, "asset": "as1"},
                               "live": {"type": "embed", "x": 0, "y": 900, "w": 1280, "h": 800, "artifact": "zz9"}}}
    text = canvas.summary(doc, assets={"as1": "preview.svg"}, titles={})
    assert "Main.html artboard at 0,0 size 400x300" in text and 'sec section at -40,-40 size 1000x500 "Flow"; holds Main.html, a, b' in text
    assert 'ab arrow a.right -> b via 1 bend(s) "next"' in text and 'b shape rect at 800,0 size 200x80 [fill teal, stroke #2dd4bf]: "B"' in text
    assert "asset as1 (preview.svg)" in text and "shows artifact zz9 (not in this chat or its project)" in text
    assert canvas.summary(canvas.empty()) == "the canvas is empty"


# -- the conversions ------------------------------------------------------------------------------------


BOARD = {
    "nodes": [
        {"id": "g", "type": "group", "label": "Checkout", "x": -40, "y": -40, "width": 900, "height": 400, "color": "4"},
        {"id": "cart", "type": "text", "text": "**Cart**\nthree items", "x": 0, "y": 0, "width": 250, "height": 120, "color": "#16a085", "plugin": 1},
        {"id": "pay", "type": "text", "text": "Pay?", "x": 400, "y": 0, "width": 200, "height": 200, "daedalus": {"shape": "diamond", "seed": 7}},
        {"id": "head", "type": "text", "text": "Title line", "x": 0, "y": -200, "width": 600, "height": 60, "color": "3", "daedalus": {"shape": "text"}},
        {"id": "pic", "type": "file", "file": "_blob/img1", "x": 0, "y": 500, "width": 300, "height": 200},
        {"id": "scene", "type": "file", "file": "_blob/scn1", "x": 400, "y": 500, "width": 400, "height": 80},
        {"id": "doc", "type": "file", "file": "notes/plan.md", "subpath": "#Goals", "x": 900, "y": 500, "width": 300, "height": 80},
        {"id": "site", "type": "link", "url": "https://example.com/a[1]", "x": 900, "y": 0, "width": 300, "height": 80},
        {"id": "page", "type": "artifact", "artifact": "pg1", "x": 0, "y": 900, "width": 1280, "height": 800},
        {"id": "имя карточки", "type": "text", "text": "Cyrillic id", "x": 1300, "y": 0, "width": 200, "height": 60},
    ],
    "edges": [
        {"id": "cart-pay", "fromNode": "cart", "fromSide": "right", "toNode": "pay", "toSide": "left", "label": "next", "color": "1"},
        {"id": "back", "fromNode": "pay", "toNode": "cart", "fromEnd": "arrow", "toEnd": "none"},
        {"id": "x", "fromNode": "имя карточки", "toNode": "cart"},
        {"id": "broken", "fromNode": "ghost", "toNode": "cart"},
    ],
}
ASSETS = {"img1": ("preview.svg", "image/svg+xml"), "scn1": ("Scene.excalidraw", "application/json")}


def test_a_whiteboard_board_becomes_elements_with_its_groups_edges_pictures_links_and_embeds() -> None:
    doc = canvas.check(canvas.from_board(BOARD, title="Plan", assets=ASSETS))
    elements = doc["elements"]
    assert doc["title"] == "Plan" and doc["pages"] == [canvas.DEFAULT_PAGE] and doc["boards"] == {}
    assert elements["g"] == {"type": "section", "x": -40, "y": -40, "w": 900, "h": 400, "title": "Checkout", "style": {"fill": "green", "stroke": "green"}, "page": "p1"}
    assert elements["cart"] == {"type": "shape", "shape": "rect", "plugin": 1, "x": 0, "y": 0, "w": 250, "h": 120, "text": "**Cart**\nthree items",
                                "style": {"fill": "#16a085", "stroke": "#16a085", "align": "left", "valign": "top"}, "page": "p1"}
    assert elements["pay"]["shape"] == "diamond" and elements["pay"]["daedalus"] == {"seed": 7} and "style" not in elements["pay"]
    assert elements["head"]["type"] == "text" and elements["head"]["style"] == {"color": "yellow"}
    assert elements["pic"]["type"] == "image" and elements["pic"]["asset"] == "img1" and elements["pic"]["name"] == "preview.svg"
    assert elements["scene"]["type"] == "shape" and elements["scene"]["text"] == "[Scene.excalidraw](_blob/scn1)", "a file that is no picture is a link to it"
    assert elements["doc"]["text"] == "`notes/plan.md#Goals`"
    assert elements["site"]["text"] == "[https://example.com/a\\[1\\]](https://example.com/a[1])"
    assert elements["page"] == {"type": "embed", "x": 0, "y": 900, "w": 1280, "h": 800, "artifact": "pg1", "page": "p1"}
    renamed = next(key for key, element in elements.items() if element.get("text") == "Cyrillic id")
    assert canvas.ELEMENT_ID.match(renamed) and elements["x"]["from"] == {"id": renamed}, "an arrow follows an id that had to change"
    assert elements["cart-pay"] == {"type": "arrow", "page": "p1", "from": {"id": "cart", "side": "right"}, "to": {"id": "pay", "side": "left"}, "label": "next",
                                    "style": {"stroke": "red", "curve": "smooth", "head": "arrow", "tail": "none"}}
    assert elements["back"]["style"] == {"curve": "smooth", "head": "none", "tail": "arrow"}
    assert "broken" not in elements, "an edge to a node the board lacks is dropped"
    assert canvas.drawing_order(doc)[:2] == ["g", "cart"] and canvas.drawing_order(doc)[-1] == "x", "nodes in their order, the arrows above them"
    assert canvas.from_board({}, title="Empty")["elements"] == {}


def test_a_version_1_canvas_becomes_version_2_with_its_notes_as_elements() -> None:
    old = {"title": "Flows", "launch": {"view": "canvas"}, "boards": {"Main.html": {"x": 0, "y": 0, "w": 1280, "h": 800}},
           "order": ["Main.html"], "custom": True,
           "notes": {"t1": {"x": 0, "y": -300, "text": "Flows", "kind": "title", "maxW": 1840},
                     "n1": {"x": 1400, "y": 0, "w": 240, "text": "Why this layout", "fill": "teal", "mine": 1},
                     "n 2": {"x": 1400, "y": 400, "text": "No fill"}}}
    doc = canvas.check(canvas.upgrade(json.loads(json.dumps(old))))
    assert doc["v"] == 2 and "notes" not in doc and doc["custom"] is True and doc["order"] == ["Main.html"]
    assert doc["pages"] == [canvas.DEFAULT_PAGE] and doc["boards"]["Main.html"]["page"] == "p1"
    assert doc["elements"]["t1"] == {"type": "text", "x": 0, "y": -300, "text": "Flows", "w": 1840, "style": {"fontSize": 64, "fontWeight": 700}, "page": "p1"}
    sticky = doc["elements"]["n1"]
    assert sticky["type"] == "sticky" and sticky["w"] == 240 and sticky["style"] == {"fill": "teal"} and sticky["mine"] == 1 and sticky["h"] >= 120
    assert doc["elements"]["n-2"]["style"] == {"fill": "yellow"}
    assert canvas.load(json.dumps(old).encode()) == doc, "a version-1 file read today is read as version 2"


# -- the agent's tools ----------------------------------------------------------------------------------


@pytest.fixture
async def manager(settings: Settings, config: RuntimeConfig, db: Database) -> Any:
    manager = SessionManager(settings, config, db=db)
    await manager.start()
    yield manager
    await manager.close()


async def test_the_agent_draws_a_design_and_edits_its_canvas_beside_the_operator(manager: SessionManager, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    chat = (await manager.create_session("Plan")).session.id
    services = SimpleNamespace(max_tool_output_chars=60_000, extra={"manager": manager}, workspace_dir=tmp_path, resolve=lambda path: tmp_path / path,
                               is_protected=lambda _: False, session_id=chat)
    monkeypatch.setattr("daedalus.tools._common.services_for", lambda _: services)
    monkeypatch.setattr(artifact_tools, "services_for", lambda _: services)
    context = ToolContext(tenant_id="operator", run_id="run", session_id=chat, metadata={"tool_call_id": "call-1"})

    async def call(tool: Any, **arguments: Any) -> Any:
        return await tool().invoke(context, arguments)

    made = await call(artifact_tools.artifact_create, type="design", title="Checkout flow",
                      elements=[{"id": "cart", "text": "**Cart**"}, {"id": "pay", "text": "Pay"}, {"id": "e1", "from": "cart", "to": "pay", "label": "next"}],
                      boards=[{"file": "Cart.html", "w": 390, "h": 844, "title": "Cart", "html": '<!doctype html><html><head><script src="./support.js"></script></head><body><p>Cart</p></body></html>'}])
    assert not made.is_error, made.content
    design = made.metadata["artifact_id"]
    assert made.metadata["version"] == 1 and "1 artboard(s) and 3 element(s)" in made.content and "# Design artifacts" in made.content
    assert (await call(artifact_tools.artifact_create, type="page", title="x", elements=[{"id": "a"}])).is_error
    broken = await call(artifact_tools.artifact_create, type="design", title="x", elements=[{"id": "a", "type": "blob"}])
    assert broken.is_error and "type is one of" in broken.content
    store = store_for(manager)
    first = canvas.parse((await store.read(design, canvas.INDEX))[0])
    assert first["elements"]["e1"]["from"] == {"id": "cart", "side": "right"} and (await store.read(design, "Cart.html")) is not None
    assert first["title"] == "Checkout flow"

    read = await call(artifact_tools.artifact_read, id=design)
    assert "pass base_version=1" in read.content and "Cart.html artboard at 0,0 size 390x844" in read.content and 'e1 arrow cart.right -> pay.left "next"' in read.content

    # The operator drags the payment box; the agent, still on version 1, recolours the cart and lands.
    moved, _ = canvas.apply_ops(first, [{"op": "move", "id": "pay", "x": 900, "y": 0}])
    await store.publish_files(design, 1, {canvas.INDEX: canvas.encode(moved)}, author="operator")
    edited = await call(artifact_tools.canvas_edit, id=design, base_version=1, update=[{"id": "cart", "style": {"fill": "green"}}],
                        add=[{"id": "done", "type": "sticky", "text": "Done"}, {"from": "pay", "to": "done"}])
    assert not edited.is_error and "now version 3" in edited.content and "operator's newer changes" in edited.content, edited.content
    now = canvas.parse((await store.read(design, canvas.INDEX))[0])
    assert now["elements"]["pay"]["x"] == 900 and now["elements"]["cart"]["style"]["fill"] == "green" and "done" in now["elements"]
    assert (await store.version(design))["author"] == "agent"

    # An element both changed is the agent's to look at again, and nothing of the call is saved.
    stale = await call(artifact_tools.canvas_edit, id=design, base_version=1, update=[{"id": "pay", "text": "Pay now"}])
    assert stale.is_error and "changed pay after version 1" in stale.content
    assert (await store.require(design))["version"] == 3

    page = await store.create("page", "Menu", Scope("chat", chat), author="agent")
    shown = await call(artifact_tools.canvas_edit, id=design, base_version=3, add=[{"id": "menu", "type": "embed", "artifact": page["id"], "x": 0, "y": 1200}], title="Checkout")
    assert not shown.is_error and (await store.require(design))["title"] == "Checkout"
    assert canvas.parse((await store.read(design, canvas.INDEX))[0])["title"] == "Checkout"
    assert f"shows artifact {page['id']} \"Menu\"" in (await call(artifact_tools.artifact_read, id=design)).content
    assert (await call(artifact_tools.canvas_edit, id=page["id"], base_version=0, add=[{"id": "x"}])).is_error
    assert (await call(artifact_tools.canvas_edit, id=design, base_version=4, add=[{"type": "embed", "artifact": "nowhere123"}])).is_error
    itself = await call(artifact_tools.canvas_edit, id=design, base_version=4, add=[{"type": "embed", "artifact": design}])
    assert itself.is_error and "cannot show itself" in itself.content
    picture = await call(artifact_tools.canvas_edit, id=design, base_version=4, add=[{"type": "image", "asset": "nope", "x": 0, "y": 0, "w": 9, "h": 9}])
    assert picture.is_error and "ArtifactUpload" in picture.content
    assert (await call(artifact_tools.canvas_edit, id=design, base_version=4)).is_error, "an edit that names nothing is refused"
    nothing = await call(artifact_tools.canvas_edit, id=design, base_version=4, update=[{"id": "cart", "style": {"fill": "green"}}])
    assert "nothing changed" in nothing.content

    # The operator rewrote the artboard since version 4: the agent's new HTML for it is refused by name.
    await store.publish_files(design, 4, {"Cart.html": b"<p>operator's</p>"}, author="operator")
    clash = await call(artifact_tools.canvas_edit, id=design, base_version=4, boards=[{"file": "Cart.html", "html": "<p>agent's</p>"}])
    assert clash.is_error and "Cart.html" in clash.content
    dropped = await call(artifact_tools.canvas_edit, id=design, base_version=5, delete=["Cart.html"])
    assert not dropped.is_error, dropped.content
    assert await store.read(design, "Cart.html") is None and "Cart.html" not in canvas.parse((await store.read(design, canvas.INDEX))[0])["boards"]
    with pytest.raises(ArtifactError, match="canvas.json"):
        await store.publish_files(design, 6, {canvas.INDEX: b'{"v":2,"elements":{"x":{"type":"shape"}}}'}, author="agent")

    shared = await call(artifact_tools.artifact_share, id=design, action="create")
    assert not shared.is_error and "/share/" in shared.content and shared.metadata["shared"] is True
    again = await call(artifact_tools.artifact_share, id=design, action="get")
    assert again.metadata["url"] == shared.metadata["url"]
    assert "turned off" in (await call(artifact_tools.artifact_share, id=design, action="revoke")).content
    assert "is not shared" in (await call(artifact_tools.artifact_share, id=design, action="get")).content
    assert (await call(artifact_tools.artifact_share, id=design, action="publish")).is_error


# -- addresses ------------------------------------------------------------------------------------------


async def test_a_comment_pinned_to_a_canvas_element_knows_whether_the_element_is_still_there(manager: SessionManager) -> None:
    assert addresses.parse("canvas.json#e3") == addresses.ElementAddress("e3")
    assert addresses.parse("canvas.json#") is None and addresses.parse("canvas.json#a.b") is None and addresses.parse("other.json#e3") is None
    assert view_context.check({"artifact_id": "abc", "version": 1, "mode": "canvas", "dirty": False, "edits": 0, "selected": ["canvas.json#e3", "Main.html#0:0"]})["selected"]
    chat = (await manager.create_session("Chat")).session.id
    store = store_for(manager)
    made = await store.create("design", "D", Scope("chat", chat))
    doc = _doc(note={"type": "sticky", "x": 0, "y": 0, "text": "Why   this\nlayout", "page": "p1"})
    await store.publish_files(made["id"], 0, {canvas.INDEX: canvas.encode(doc), "Main.html": b"<p>x</p>"}, author="agent")
    anchor = {"address": "canvas.json#note", "file": "canvas.json", "version": 1}
    assert await comment_delivery.element_of(manager, made["id"], anchor) == addresses.Found("sticky", "Why this layout")
    without, _ = canvas.apply_ops(doc, [{"op": "delete", "id": "note"}])
    await store.publish_files(made["id"], 1, {canvas.INDEX: canvas.encode(without)}, author="operator")
    found = await comment_delivery.element_of(manager, made["id"], anchor)
    assert found == addresses.Found("sticky", "Why this layout", exists=False)
    thread = {"id": "t1", "anchor": anchor, "messages": [{"id": "m1", "author": "operator", "text": "bigger", "created_at": "x"}]}
    assert "element: <sticky> «Why this layout» (deleted since)" in comment_delivery.compose({**made, "version": 2}, thread, thread["messages"][0], found)
    assert await comment_delivery.element_of(manager, made["id"], {**anchor, "address": "canvas.json#ghost"}) is None


# -- the migrations -------------------------------------------------------------------------------------

OLD_CANVAS_SQL = """
CREATE TABLE canvases (
    id TEXT PRIMARY KEY, title TEXT NOT NULL,
    session_id TEXT REFERENCES sessions(id) ON DELETE CASCADE, project_id TEXT REFERENCES projects(id) ON DELETE CASCADE,
    owner_session_id TEXT REFERENCES sessions(id) ON DELETE SET NULL, doc_json TEXT NOT NULL, clock_json TEXT NOT NULL DEFAULT '{}',
    version INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL DEFAULT 'operator' CHECK (updated_by IN ('operator', 'agent')), share_token TEXT NOT NULL DEFAULT '',
    preview_svg TEXT NOT NULL DEFAULT '', node_count INTEGER NOT NULL DEFAULT 0, edge_count INTEGER NOT NULL DEFAULT 0,
    CHECK ((session_id IS NULL) <> (project_id IS NULL))
);
CREATE TABLE canvas_revisions (
    canvas_id TEXT NOT NULL REFERENCES canvases(id) ON DELETE CASCADE, version INTEGER NOT NULL, title TEXT NOT NULL, doc_json TEXT NOT NULL,
    saved_at TEXT NOT NULL, started_at TEXT, source TEXT NOT NULL CHECK (source IN ('operator', 'agent')),
    kind TEXT NOT NULL CHECK (kind IN ('create', 'edit', 'restore', 'import')), restored_from INTEGER,
    summary_json TEXT NOT NULL DEFAULT '{}', preview_svg TEXT NOT NULL DEFAULT '', PRIMARY KEY (canvas_id, version)
);
CREATE TABLE canvas_files (
    id TEXT NOT NULL, canvas_id TEXT NOT NULL REFERENCES canvases(id) ON DELETE CASCADE, name TEXT NOT NULL, mime TEXT NOT NULL,
    size INTEGER NOT NULL, data BLOB NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY (canvas_id, id)
);
CREATE TABLE canvas_frames (
    canvas_id TEXT NOT NULL REFERENCES canvases(id) ON DELETE CASCADE, node_id TEXT NOT NULL, root TEXT NOT NULL, entry TEXT NOT NULL,
    generation INTEGER NOT NULL DEFAULT 1, secret TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    PRIMARY KEY (canvas_id, node_id)
);
CREATE TABLE canvas_snapshots (
    canvas_id TEXT NOT NULL REFERENCES canvases(id) ON DELETE CASCADE, node_id TEXT NOT NULL, html TEXT NOT NULL, width INTEGER NOT NULL,
    height INTEGER NOT NULL, captured_at TEXT NOT NULL, PRIMARY KEY (canvas_id, node_id)
);
CREATE TABLE canvas_origins (canvas_id TEXT NOT NULL, origin TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY (canvas_id, origin));
"""
"""The canvas tables as the last build that had them made them."""


def _card(node_id: str, x: int = 0, y: int = 0) -> dict[str, Any]:
    return {"id": node_id, "type": "text", "text": node_id, "x": x, "y": y, "width": 200, "height": 80}


def _frame(node_id: str, path: str, y: int) -> dict[str, Any]:
    return {"id": node_id, "type": "file", "file": path, "x": 0, "y": y, "width": 1280, "height": 800, "daedalus": {"frame": {"device": "desktop", "rev": 2}, "shape": "text"}}


def _old_database(path: Path, site: Path) -> dict[str, Any]:
    """A database two migrations short of now, holding canvases of every kind the old store made."""
    with sqlite3.connect(path) as conn:
        conn.executescript(OLD_CANVAS_SQL)
        conn.execute("INSERT INTO projects(id,name,created_at,settings) VALUES ('home','Home','2026-01-01','{}')")
        conn.execute("INSERT INTO sessions(id,tenant_id,title,created_at,last_message_at,metadata,project_id,kind) VALUES ('chat','t','Chat','2026-01-01','2026-01-01','{}','home','chat')")
        picture = b"<svg xmlns='http://www.w3.org/2000/svg'/>"
        first = {"nodes": [_card("a"), {"id": "pic", "type": "file", "file": "files/f1/preview.svg", "x": 0, "y": 200, "width": 300, "height": 200}], "edges": []}
        second = {**first, "nodes": [*first["nodes"], _card("b", 300)], "edges": [{"id": "a-b", "fromNode": "a", "toNode": "b"}]}
        current = {**second, "nodes": [*second["nodes"], _frame("snap", "site/old.html", 500), _frame("disk", "site/index.html", 1400), _frame("lost", "gone/x.html", 2300)]}
        conn.execute(
            "INSERT INTO canvases(id,title,session_id,project_id,owner_session_id,doc_json,version,created_at,updated_at,updated_by,share_token)"
            " VALUES ('c1','Plan',NULL,'home','chat',?,7,'2026-02-01T10:00:00+00:00','2026-02-03T10:00:00+00:00','agent','public-token')",
            (json.dumps(current),),
        )
        revisions = [(1, first, "create", "agent", None), (3, second, "edit", "operator", None), (5, first, "restore", "operator", 1)]
        for version, doc, kind, source, restored in revisions:
            conn.execute("INSERT INTO canvas_revisions(canvas_id,version,title,doc_json,saved_at,source,kind,restored_from) VALUES ('c1',?,?,?,?,?,?,?)",
                         (version, "Plan", json.dumps(doc), f"2026-02-0{version // 2 + 1}T09:00:00+00:00", source, kind, restored))
        conn.execute("INSERT INTO canvas_files(id,canvas_id,name,mime,size,data,created_at) VALUES ('f1','c1','preview.svg','image/svg+xml',?,?,'2026-02-01')", (len(picture), picture))
        conn.execute("INSERT INTO canvas_files(id,canvas_id,name,mime,size,data,created_at) VALUES ('f2','c1','unused.json','application/json',2,?,'2026-02-01')", (b"{}",))
        conn.execute("INSERT INTO canvas_snapshots(canvas_id,node_id,html,width,height,captured_at) VALUES ('c1','snap','<p>still copy</p>',1280,800,'2026-02-02')")
        conn.execute("INSERT INTO canvas_frames(canvas_id,node_id,root,entry,created_at,updated_at) VALUES ('c1','disk',?,'index.html','x','x')", (str(site),))
        conn.execute("INSERT INTO canvas_frames(canvas_id,node_id,root,entry,created_at,updated_at) VALUES ('c1','lost','/nowhere/at/all','x.html','x','x')")
        conn.execute("INSERT INTO canvas_origins(canvas_id,origin,created_at) VALUES ('*','https://cdn.example','x')")
        conn.execute("INSERT INTO canvases(id,title,session_id,project_id,owner_session_id,doc_json,version,created_at,updated_at)"
                     " VALUES ('c2','Empty','chat',NULL,'chat','{\"nodes\":[],\"edges\":[]}',1,'2026-03-01','2026-03-01')")
        conn.execute("INSERT INTO kv(key,value) VALUES ('canvas_frame_key','\"secret\"')")
        conn.execute("INSERT INTO notes(id,session_id,title,body,created_at,updated_at) VALUES ('n1','chat','Links','see [plan](/app/canvas/c1) and /app/canvas/c1','x','x')")
    return {"picture": picture}


async def _open_at(path: Path, monkeypatch: pytest.MonkeyPatch, step: Any) -> None:
    """Open a database migrated up to, and not including, the migration whose Python step is ``step``.
    Found by its step rather than counted from the end, which every later migration would shift."""
    migrations = schema.MIGRATIONS
    index = next(i for i, migration in enumerate(migrations) if getattr(migration, "step", None) is step)
    monkeypatch.setattr(schema, "MIGRATIONS", migrations[:index])
    db = Database(path)
    await db.open()
    await db.close()
    monkeypatch.setattr(schema, "MIGRATIONS", migrations)


async def test_the_migration_turns_every_canvas_into_a_design_and_drops_the_tables(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "old.sqlite"
    site = tmp_path / "workspace" / "site"
    (site / "img").mkdir(parents=True)
    (site / "index.html").write_text("<h1>menu</h1>")
    (site / "img" / "a.png").write_bytes(b"\x89PNG")
    (site / ".secret").write_text("never")
    (site / "имя.txt").write_text("a name an artifact cannot hold")
    await _open_at(path, monkeypatch, canvas_migration.canvases_to_designs)
    made = _old_database(path, site)

    db = Database(path)
    await db.open()
    try:
        assert (await db.fetchone("SELECT version FROM schema_version"))["version"] == len(schema.MIGRATIONS)
        tables = {row["name"] for row in await db.fetchall("SELECT name FROM sqlite_master WHERE type='table'")}
        assert not tables & set(canvas_migration.CANVAS_TABLES) and "artifact_shares" in tables
        assert await db.fetchone("SELECT 1 FROM kv WHERE key='canvas_frame_key'") is None
        links = {row["canvas_id"]: row["artifact_id"] for row in await db.fetchall("SELECT * FROM artifact_canvas_links")}
        assert set(links) == {"c1", "c2"}
        store = store_for(SimpleNamespace(service_hooks={}, db=db))
        plan = await store.require(links["c1"])
        assert (plan["type"], plan["title"], plan["project_id"], plan["session_id"]) == ("design", "Plan", "home", None)
        assert (plan["created_at"], plan["updated_at"]) == ("2026-02-01T10:00:00+00:00", "2026-02-03T10:00:00+00:00")
        versions = await store.versions(plan["id"])
        assert [(v["n"], v["author"], v["label"]) for v in versions] == [(4, "agent", None), (3, "operator", "restored version 1"), (2, "operator", None), (1, "agent", None)]
        assert versions[-1]["session_id"] == "chat" and versions[-2]["session_id"] is None

        assets = await store.assets(plan["id"])
        assert [(asset["name"], asset["content_type"]) for asset in assets] == [("preview.svg", "image/svg+xml")], "an attachment no board names is dropped"
        assert (await store.asset(plan["id"], assets[0]["id"]))[0] == made["picture"]
        doc = canvas.parse((await store.read(plan["id"], canvas.INDEX))[0])
        elements = doc["elements"]
        assert elements["pic"]["type"] == "image" and elements["pic"]["asset"] == assets[0]["id"]
        first = canvas.parse((await store.read(plan["id"], canvas.INDEX, 1))[0])
        assert first["elements"]["pic"]["asset"] == assets[0]["id"], "the history names the asset too"

        assert elements["snap"]["type"] == "embed" and "daedalus" not in elements["snap"]
        still = await store.require(elements["snap"]["artifact"])
        assert (still["type"], still["title"], still["project_id"]) == ("page", "old.html", "home")
        assert (await store.read(still["id"], "index.html"))[0] == b"<p>still copy</p>"
        disk = await store.require(elements["disk"]["artifact"])
        assert sorted(f["path"] for f in (await store.version(disk["id"]))["files"]) == ["img/a.png", "index.html"]
        assert elements["lost"]["type"] == "shape" and elements["lost"]["text"] == "`gone/x.html`"

        empty = await store.require(links["c2"])
        assert empty["session_id"] == "chat" and empty["version"] == 1
        note = await db.fetchone("SELECT body FROM notes WHERE id='n1'")
        assert note["body"] == f"see [plan](/app/artifacts/{plan['id']}) and /app/artifacts/{plan['id']}"
        assert [tuple(row) for row in await db.fetchall("PRAGMA integrity_check")] == [("ok",)]
        assert await db.fetchall("PRAGMA foreign_key_check") == []
        counts = {name: (await db.fetchone(f"SELECT count(*) AS n FROM {name}"))["n"] for name in ("artifacts", "artifact_versions", "artifact_blobs", "artifact_assets")}
        # Both steps again, by hand, on the database they have already seen: nothing to convert, nothing moves.
        await canvas_migration.canvases_to_designs(db.conn)
        await canvas_migration.boards_to_canvases(db.conn)
        assert {name: (await db.fetchone(f"SELECT count(*) AS n FROM {name}"))["n"] for name in counts} == counts
    finally:
        await db.close()


def _whiteboards_at_197(path: Path) -> dict[str, Any]:
    """What migration 197 left once: whiteboard artifacts with board.json versions and their assets, and a
    design still on canvas.json version 1."""
    def blob(conn: sqlite3.Connection, data: bytes) -> dict[str, Any]:
        sha = digest(data)
        conn.execute("INSERT OR IGNORE INTO artifact_blobs(sha256,data,size) VALUES(?,?,?)", (sha, data, len(data)))
        return {"sha256": sha, "size": len(data), "content_type": "application/json"}

    first = {"nodes": BOARD["nodes"][:2], "edges": []}
    with sqlite3.connect(path) as conn:
        conn.execute("INSERT INTO projects(id,name,created_at,settings) VALUES ('home','Home','2026-01-01','{}')")
        conn.execute("INSERT INTO sessions(id,tenant_id,title,created_at,last_message_at,metadata,project_id,kind) VALUES ('chat','t','Chat','2026-01-01','2026-01-01','{}','home','chat')")
        conn.execute("INSERT INTO artifacts(id,type,title,session_id,version,created_at,updated_at) VALUES ('wb1','whiteboard','Plan','chat',2,'2026-12-01','2026-12-02')")
        conn.execute("INSERT INTO artifacts(id,type,title,session_id,version,created_at,updated_at,deleted_at) VALUES ('wb2','whiteboard','Bin','chat',1,'2026-12-01','2026-12-02','2026-12-03')")
        conn.execute("INSERT INTO artifacts(id,type,title,session_id,version,created_at,updated_at) VALUES ('ds1','design','Old design','chat',1,'2026-12-01','2026-12-02')")
        picture = blob(conn, b"<svg xmlns='http://www.w3.org/2000/svg'/>")
        conn.execute("INSERT INTO artifact_assets(id,artifact_id,sha256,content_type,name,created_at) VALUES ('img1','wb1',?,'image/svg+xml','preview.svg','x')", (picture["sha256"],))
        versions = [("wb1", 1, {"board.json": blob(conn, json.dumps(first).encode())}),
                    ("wb1", 2, {"board.json": blob(conn, json.dumps(BOARD).encode()), "notes.md": blob(conn, b"kept")}),
                    ("wb2", 1, {"board.json": blob(conn, b"")}),
                    ("ds1", 1, {"canvas.json": blob(conn, json.dumps({"boards": {}, "notes": {"t": {"x": 0, "y": 0, "text": "Hi", "kind": "title"}}}).encode())})]
        for artifact_id, n, files in versions:
            conn.execute("INSERT INTO artifact_versions(artifact_id,n,files_json,author,created_at) VALUES (?,?,?,'agent','x')",
                         (artifact_id, n, json.dumps(files, sort_keys=True, separators=(",", ":"))))
    return {"old_board": versions[1][2]["board.json"]["sha256"]}


async def test_the_migration_turns_every_whiteboard_into_a_design_version_by_version(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "at197.sqlite"
    await _open_at(path, monkeypatch, canvas_migration.boards_to_canvases)
    left = _whiteboards_at_197(path)
    db = Database(path)
    await db.open()
    try:
        store = store_for(SimpleNamespace(service_hooks={}, db=db))
        rows = {row["id"]: row["type"] for row in await db.fetchall("SELECT id,type FROM artifacts")}
        assert rows == {"wb1": "design", "wb2": "design", "ds1": "design"}
        versions = await store.versions("wb1")
        assert [v["n"] for v in versions] == [2, 1], "the history stays whole"
        assert sorted(f["path"] for f in (await store.version("wb1", 2))["files"]) == ["canvas.json", "notes.md"]
        latest = canvas.parse((await store.read("wb1", canvas.INDEX, 2))[0])
        assert latest["title"] == "Plan" and latest["elements"]["pic"]["type"] == "image" and latest["elements"]["cart-pay"]["type"] == "arrow"
        assert set(canvas.parse((await store.read("wb1", canvas.INDEX, 1))[0])["elements"]) == {"g", "cart"}
        binned = await db.fetchone("SELECT files_json FROM artifact_versions WHERE artifact_id='wb2'")
        assert set(json.loads(binned["files_json"])) == {"canvas.json"}, "a whiteboard in the trash is converted too"
        upgraded = canvas.parse((await store.read("ds1", canvas.INDEX))[0])
        assert upgraded["elements"]["t"]["type"] == "text"
        assert await db.fetchone("SELECT 1 FROM artifact_blobs WHERE sha256=?", (left["old_board"],)) is None, "a board's bytes nothing names go"
        assert [tuple(row) for row in await db.fetchall("PRAGMA integrity_check")] == [("ok",)]
        assert await db.fetchall("PRAGMA foreign_key_check") == []
        before = [tuple(row) for row in await db.fetchall("SELECT artifact_id,n,files_json FROM artifact_versions ORDER BY artifact_id,n")]
        await canvas_migration.boards_to_canvases(db.conn)
        assert [tuple(row) for row in await db.fetchall("SELECT artifact_id,n,files_json FROM artifact_versions ORDER BY artifact_id,n")] == before
    finally:
        await db.close()


async def test_a_database_made_from_scratch_has_no_canvas_tables(db: Database) -> None:
    tables = {row["name"] for row in await db.fetchall("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "artifact_canvas_links" in tables and not tables & {*canvas_migration.CANVAS_TABLES, "diagrams", "diagram_revisions"}
    assert "whiteboard" not in artifact_types.TYPES


def test_the_navigation_puts_artifacts_where_the_canvas_was() -> None:
    raw = {"navigation": {"more": ["calendar", "canvas", "artifacts", "inbox"], "pinned": ["diagrams"], "hidden": ["canvas", "usage"], "icons": {"canvas": "pen"}}}
    assert _migrate_canvas_to_artifacts(raw)
    assert raw["navigation"] == {"more": ["calendar", "artifacts", "inbox"], "pinned": ["artifacts"], "hidden": ["usage"], "icons": {"artifacts": "pen"}}
    assert not _migrate_canvas_to_artifacts(raw)


# -- the routes -----------------------------------------------------------------------------------------


async def test_an_old_canvas_address_finds_its_artifact_and_assets_are_read_from_the_app(settings: Settings, config: RuntimeConfig, db: Database, manager: SessionManager) -> None:
    from daedalus.extensions.api import build_app

    chat = (await manager.create_session("Chat")).session.id
    store = store_for(manager)
    made = await store.create("design", "Board", Scope("chat", chat))
    asset = await store.add_asset(made["id"], b"<svg xmlns='http://www.w3.org/2000/svg'><script>x</script></svg>", "pic.svg")
    await db.execute("INSERT INTO artifact_canvas_links(canvas_id, artifact_id) VALUES ('0123abcd', ?)", (made["id"],))
    api = build_app(_app(settings, config, db, manager), "tok")  # type: ignore[arg-type]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="http://app.test") as client:
        assert (await client.get("/api/canvas-links/0123abcd")).status_code == 401
        found = await client.get("/api/canvas-links/0123abcd", headers=HEADERS)
        assert found.json() == {"id": made["id"], "link": f"/app/artifacts/{made['id']}"}
        assert (await client.get("/api/canvas-links/ffff", headers=HEADERS)).status_code == 404
        listed = (await client.get(f"/api/artifacts/{made['id']}/assets", headers=HEADERS)).json()["assets"]
        assert [(item["id"], item["name"], item["url"]) for item in listed] == [(asset["id"], "pic.svg", f"_blob/{asset['id']}")]
        raw = await client.get(f"/api/artifacts/{made['id']}/assets/{asset['id']}", headers=HEADERS)
        assert raw.status_code == 200 and "sandbox" in raw.headers["content-security-policy"], "an SVG read on the app's origin runs nothing"
        assert (await client.get(f"/api/artifacts/{made['id']}/assets/nope", headers=HEADERS)).status_code == 404
        await store.delete(made["id"])
        assert (await client.get("/api/canvas-links/0123abcd", headers=HEADERS)).status_code == 404, "a deleted artifact is not where an old link lands"
