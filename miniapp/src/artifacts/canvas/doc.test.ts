import { describe, expect, it } from "vitest";
import { colorOf, defaultStyle, elementRef, newBoardPath, newId, parseDesign, parseElementRef, readCanvas, viewOf, writeCanvas, type CanvasElement, type RawDoc } from "./doc";

function byId(doc: RawDoc): Record<string, CanvasElement> {
  return Object.fromEntries(viewOf(doc).elements.map((element) => [element.id, element]));
}

describe("viewOf", () => {
  it("reads a document that says nothing as an empty canvas", () => {
    expect(viewOf({})).toEqual({ title: "", launch: { view: "canvas", file: null }, pages: [], boards: [], elements: [], order: [] });
  });

  it("makes a bad artboard harmless rather than losing the design", () => {
    const view = viewOf({ boards: { "A.html": { x: "left", y: null, w: 10, h: 90000, title: "  Cart  ", expand: "fill", is_interactive: true }, "B.html": "not an entry", "C.html": {} } });
    expect(view.boards.map((board) => board.path)).toEqual(["A.html", "C.html"]);
    expect(view.boards[0]).toEqual({ path: "A.html", x: 0, y: 0, w: 40, h: 8000, title: "Cart", page: null, fill: true, interactive: true, radius: 0 });
    expect(view.boards[1]).toMatchObject({ w: 1280, h: 800, title: "", fill: false, interactive: false });
  });

  it("leaves out an element that cannot be drawn and keeps its neighbours", () => {
    const view = viewOf({
      elements: {
        good: { type: "sticky" },
        "bad id": { type: "sticky" },
        list: ["sticky"],
        unknown: { type: "hologram" },
        oneEnd: { type: "arrow", from: { x: 0, y: 0 } },
        dot: { type: "path", points: [[1, 1]] },
        stroke: { type: "path", points: [[0, 0], [5, 5]] },
      },
    });
    expect(view.elements.map((element) => element.id)).toEqual(["good", "stroke"]);
    expect(view.order).toEqual(["good", "stroke"]);
  });

  it("gives each kind the size it is drawn at when the entry names none", () => {
    const elements = byId({ elements: { s: { type: "sticky" }, t: { type: "text", text: "hi" }, r: { type: "shape", w: 2, h: 3 }, l: { type: "shape", shape: "line", w: 120, h: 0 }, e: { type: "embed" } } });
    expect([elements.s.w, elements.s.h]).toEqual([200, 200]);
    // A text with no width of its own is as large as its words, which only the canvas can measure.
    expect([elements.t.w, elements.t.h]).toEqual([0, 0]);
    expect([elements.r.w, elements.r.h]).toEqual([8, 8]);
    // A horizontal line has no height at all, and must not be given one.
    expect([elements.l.w, elements.l.h]).toEqual([120, 0]);
    expect([elements.e.w, elements.e.h]).toEqual([480, 320]);
  });

  it("reads a style key by key and falls back to the kind's own for a bad value", () => {
    const { s } = byId({ elements: { s: { type: "sticky", style: { fill: "chartreuse", stroke: "none", color: "#abc", opacity: 7, fontSize: 2, strokeWidth: -3, align: "justify", curve: "elbow", head: "dot" } } } });
    expect(s.style).toMatchObject({ fill: "yellow", stroke: "none", color: "#abc", opacity: 1, fontSize: 6, strokeWidth: 0, align: "left", curve: "elbow", head: "dot", tail: "none" });
  });

  it("puts what names no page, or one that is not there, on the first page", () => {
    const view = viewOf({
      pages: [{ id: "p1", name: "Flow" }, { id: "p2" }, { name: "has no id" }, "not a page"],
      boards: { "A.html": { page: "p2" }, "B.html": { page: "gone" } },
      elements: { s: { type: "sticky" } },
    });
    expect(view.pages).toEqual([{ id: "p1", name: "Flow" }, { id: "p2", name: "p2" }]);
    expect(view.boards.map((board) => board.page)).toEqual(["p2", "p1"]);
    expect(view.elements[0].page).toBe("p1");
  });

  it("has no pages at all when the document lists none, whatever an entry says", () => {
    const view = viewOf({ boards: { "A.html": { page: "p2" } }, elements: { s: { type: "sticky", page: "p2" } } });
    expect(view.boards[0].page).toBeNull();
    expect(view.elements[0].page).toBeNull();
  });

  it("stacks by the order, with what the order forgot on top and what it invented dropped", () => {
    const view = viewOf({ boards: { "A.html": {}, "B.html": {} }, elements: { s: { type: "sticky" }, t: { type: "sticky" } }, order: ["t", "ghost", "A.html", "t", 7] });
    expect(view.order).toEqual(["t", "A.html", "B.html", "s"]);
    expect(view.boards.map((board) => board.path)).toEqual(["A.html", "B.html"]);
    expect(view.elements.map((element) => element.id)).toEqual(["t", "s"]);
  });

  it("does not let an element take an artboard's name", () => {
    const view = viewOf({ boards: { hero: {} }, elements: { hero: { type: "sticky" } } });
    expect(view.elements).toEqual([]);
    expect(view.order).toEqual(["hero"]);
  });

  it("launches focused only on an artboard that exists", () => {
    const boards = { "A.html": {} };
    expect(viewOf({ boards, launch: { view: "focused", file: "A.html" } }).launch).toEqual({ view: "focused", file: "A.html" });
    expect(viewOf({ boards, launch: { view: "focused", file: "Gone.html" } }).launch).toEqual({ view: "focused", file: null });
    expect(viewOf({ boards, launch: "focused" }).launch).toEqual({ view: "canvas", file: null });
  });

  it("reads an arrow's ends as attached or loose, and its bends as points", () => {
    const { a, b } = byId({
      elements: {
        a: { type: "arrow", x: 40, from: { id: "s", side: "right" }, to: { id: "t", side: "diagonal" }, bends: [[10, 20], ["x", 1], [30, 40]] },
        b: { type: "arrow", from: { x: 1, y: 2 }, to: { x: 3, y: 4, side: "top" } },
      },
    });
    expect(a.from).toEqual({ id: "s", side: "right" });
    expect(a.to).toEqual({ id: "t", side: null });
    expect(a.bends).toEqual([{ x: 10, y: 20 }, { x: 30, y: 40 }]);
    // An arrow is where its ends are: a position written on it means nothing.
    expect(a.x).toBe(0);
    expect(b.from).toEqual({ x: 1, y: 2 });
    expect(b.to).toEqual({ x: 3, y: 4 });
  });

  it("hands back the same element for an entry that is the same object, and reads a replaced one again", () => {
    const doc: RawDoc = { elements: { s: { type: "sticky", x: 1 }, t: { type: "sticky", x: 2 } } };
    const first = viewOf(doc);
    const second = viewOf({ ...doc, elements: { ...(doc.elements as object), t: { type: "sticky", x: 50 } } });
    expect(second.elements[0]).toBe(first.elements[0]);
    expect(second.elements[1]).not.toBe(first.elements[1]);
    expect(second.elements[1].x).toBe(50);
  });

  it("reads an unchanged entry again when the pages changed, since its page may have", () => {
    const doc: RawDoc = { elements: { s: { type: "sticky" } } };
    expect(viewOf(doc).elements[0].page).toBeNull();
    expect(viewOf({ ...doc, pages: [{ id: "p1" }] }).elements[0].page).toBe("p1");
  });
});

describe("readCanvas and parseDesign", () => {
  it("answer null for a text that is not a JSON object", () => {
    for (const source of ["not json", "[1, 2]", "3", "null", '"canvas"', ""]) {
      expect(readCanvas(source)).toBeNull();
      expect(parseDesign(source)).toBeNull();
    }
  });

  it("read an object as the document, and its view", () => {
    expect(readCanvas('{"v": 2, "later": true}')).toEqual({ v: 2, later: true });
    expect(parseDesign('{"title": "Shop", "boards": {"A.html": {}}}')).toMatchObject({ title: "Shop", order: ["A.html"] });
  });
});

describe("writeCanvas", () => {
  const doc: RawDoc = {
    future: { nested: [1, { a: null }] },
    order: ["A.html", "s"],
    elements: { s: { type: "sticky", x: 1, y: 2, text: 'two\nlines, "quoted"', mood: "calm", style: { fill: "red", glow: 3 } } },
    boards: { "A.html": { x: 0, y: 0, w: 400, h: 300, tint: "warm" } },
    title: "Shop",
    v: 2,
  };

  it("writes back every key it was given, the ones this app does not know among them", () => {
    expect(readCanvas(writeCanvas(doc))).toEqual(doc);
  });

  it("puts the keys in one order whatever order the document had them in", () => {
    expect(Object.keys(JSON.parse(writeCanvas(doc)))).toEqual(["v", "title", "boards", "elements", "order", "future"]);
  });

  it("keeps an artboard and an element to a line each, so a moved element changes one line", () => {
    const before = writeCanvas(doc).split("\n");
    const moved = writeCanvas({ ...doc, elements: { s: { ...(doc.elements as Record<string, object>).s, x: 77 } } }).split("\n");
    expect(before).toHaveLength(moved.length);
    const changed = before.flatMap((line, index) => (line === moved[index] ? [] : [line]));
    expect(changed).toHaveLength(1);
    expect(changed[0].startsWith('  "s": {')).toBe(true);
    expect(before.filter((line) => line.startsWith('  "A.html": {'))).toHaveLength(1);
  });

  it("writes an empty canvas as text that still parses and ends in a newline", () => {
    const text = writeCanvas({ v: 2, boards: {}, elements: {}, order: [] });
    expect(text).toBe('{\n "v": 2,\n "boards": {},\n "elements": {},\n "order": []\n}\n');
    expect(JSON.parse(text)).toEqual({ v: 2, boards: {}, elements: {}, order: [] });
  });
});

describe("newId and newBoardPath", () => {
  /** Chance made to walk the alphabet, so the test knows which ids come out. The half step keeps
   *  the product away from a whole number, where rounding could pick the letter before. */
  function walking(): () => number {
    let n = 0;
    return () => ((n++ % 36) + 0.5) / 36;
  }

  it("makes an id of e and seven letters or digits", () => {
    expect(newId(() => false, walking())).toBe("eabcdefg");
    expect(newId(() => false)).toMatch(/^e[a-z0-9]{7}$/);
  });

  it("tries again while the id is taken", () => {
    expect(newId((id) => id === "eabcdefg", walking())).toBe("ehijklmn");
  });

  it("stays inside its alphabet when chance answers one", () => {
    expect(newId(() => false, () => 1)).toBe("eaaaaaaa");
  });

  it("names a new artboard with the first number no file has", () => {
    const taken = new Set(["Frame-1.html", "Frame-2.html", "Frame-4.html"]);
    expect(newBoardPath((path) => taken.has(path))).toEqual({ path: "Frame-3.html", n: 3 });
    expect(newBoardPath(() => false)).toEqual({ path: "Frame-1.html", n: 1 });
  });
});

describe("elementRef and parseElementRef", () => {
  it("address an element in the index and read the address back", () => {
    expect(elementRef("e_1-b")).toBe("canvas.json#e_1-b");
    expect(parseElementRef(elementRef("e_1-b"))).toBe("e_1-b");
  });

  it("read nothing from an address of something else", () => {
    for (const value of ["Cart.html#e1", "canvas.json", "canvas.json#", "canvas.json#two words", "xcanvas.json#e1", `canvas.json#${"a".repeat(65)}`]) {
      expect(parseElementRef(value)).toBeNull();
    }
  });
});

describe("defaultStyle and colorOf", () => {
  it("give each kind its own look over the shared one", () => {
    expect(defaultStyle("sticky")).toMatchObject({ fill: "yellow", fontSize: 16, padding: 16, strokeWidth: 0 });
    expect(defaultStyle("text")).toMatchObject({ fill: null, fontSize: 20, padding: 0 });
    expect(defaultStyle("shape")).toMatchObject({ align: "center", valign: "middle", radius: 8 });
    expect(defaultStyle("arrow")).toMatchObject({ curve: "smooth", head: "arrow", tail: "none" });
  });

  it("hand out a style of the caller's own, so changing one does not change the next", () => {
    const one = defaultStyle("sticky");
    one.fill = "red";
    expect(defaultStyle("sticky").fill).toBe("yellow");
  });

  it("take a palette name or a hex colour and nothing else", () => {
    for (const value of ["gray", "pink", "#abc", "#abcd", "#a1b2c3", "#a1b2c3d4"]) expect(colorOf(value)).toBe(value);
    for (const value of ["#12", "#12345", "#ggg", "rebeccapurple", "rgb(0,0,0)", "", 5, null, undefined]) expect(colorOf(value)).toBeNull();
  });
});
