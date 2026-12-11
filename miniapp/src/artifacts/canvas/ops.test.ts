import { describe, expect, it } from "vitest";
import { viewOf, type Raw, type RawDoc } from "./doc";
import { applyOp, applyOps, arrowsOn, filesOf, fullOrder, invertOp, invertOps, type CanvasOp } from "./ops";

/** Frozen all the way down: an operation that changed the document it was given, rather than
 *  answering a new one, throws here instead of quietly spoiling the copy Undo and the merge read. */
function frozen<T>(value: T): T {
  if (value && typeof value === "object") {
    for (const inner of Object.values(value)) frozen(inner);
    Object.freeze(value);
  }
  return value;
}

const DOC: RawDoc = frozen({
  v: 2,
  title: "Shop",
  later: { kept: true },
  pages: [{ id: "p1", name: "Flow" }, { id: "p2", name: "Ideas" }, { id: "p3", name: "Parked" }],
  boards: { "Cart.html": { x: 0, y: 0, w: 400, h: 300, title: "Cart", tint: "warm" }, "Pay.html": { x: 500, y: 0, w: 400, h: 300 } },
  elements: {
    s: { type: "sticky", x: 10, y: 20, text: "hi", mood: "calm", style: { fill: "red", glow: 3 } },
    t: { type: "text", x: 0, y: 400, text: "words" },
    a: { type: "arrow", from: { id: "s", side: null }, to: { id: "Pay.html", side: "left" } },
  },
  order: ["Cart.html", "Pay.html", "s", "t", "a"],
});

function element(doc: RawDoc, id: string): Raw {
  return (doc.elements as Record<string, Raw>)[id];
}

function board(doc: RawDoc, path: string): Raw {
  return (doc.boards as Record<string, Raw>)[path];
}

describe("applyOp on elements", () => {
  it("adds an element on top, or at the place it names", () => {
    const sticky = { type: "sticky", x: 1, y: 2 };
    const top = applyOp(DOC, { kind: "add", id: "n", element: sticky })!;
    expect(element(top, "n")).toEqual(sticky);
    expect(top.order).toEqual(["Cart.html", "Pay.html", "s", "t", "a", "n"]);
    expect(applyOp(DOC, { kind: "add", id: "n", element: sticky, index: 2 })!.order).toEqual(["Cart.html", "Pay.html", "n", "s", "t", "a"]);
  });

  it("has nothing to add under an id an element or an artboard already has", () => {
    expect(applyOp(DOC, { kind: "add", id: "s", element: { type: "sticky" } })).toBeNull();
    expect(applyOp(DOC, { kind: "add", id: "Cart.html", element: { type: "sticky" } })).toBeNull();
  });

  it("sets the keys an update names, removes the ones it nulls, and keeps the rest", () => {
    const next = applyOp(DOC, { kind: "update", id: "s", patch: { x: 99, text: null, pinned: true } })!;
    expect(element(next, "s")).toEqual({ type: "sticky", x: 99, y: 20, pinned: true, mood: "calm", style: { fill: "red", glow: 3 } });
    expect(next.later).toEqual({ kept: true });
  });

  it("merges a style key by key, and drops the style once nothing is left in it", () => {
    expect(element(applyOp(DOC, { kind: "update", id: "s", style: { fill: "blue", stroke: "gray" } })!, "s").style).toEqual({ fill: "blue", stroke: "gray", glow: 3 });
    expect("style" in element(applyOp(DOC, { kind: "update", id: "s", style: { fill: null, glow: null } })!, "s")).toBe(false);
  });

  it("answers a new element for a change of style alone, leaving the document it was given as it was", () => {
    // The view remembers what it read from an entry by the entry itself: a style written into the
    // old object would never be drawn, and Undo would read the new colour as the old one.
    const before = viewOf(DOC).elements.find((item) => item.id === "s")!;
    const next = applyOp(DOC, { kind: "update", id: "s", style: { fill: "blue" } })!;
    expect(element(DOC, "s").style).toEqual({ fill: "red", glow: 3 });
    expect(element(next, "s")).not.toBe(element(DOC, "s"));
    expect(before.style.fill).toBe("red");
    expect(viewOf(next).elements.find((item) => item.id === "s")!.style.fill).toBe("blue");
  });

  it("removes an element from the index and from the order", () => {
    const next = applyOp(DOC, { kind: "remove", id: "t" })!;
    expect(Object.keys(next.elements as object)).toEqual(["s", "a"]);
    expect(next.order).toEqual(["Cart.html", "Pay.html", "s", "a"]);
  });

  it("has nothing to do to an element that is not there", () => {
    expect(applyOp(DOC, { kind: "update", id: "gone", patch: { x: 1 } })).toBeNull();
    expect(applyOp(DOC, { kind: "remove", id: "gone" })).toBeNull();
    // An artboard is not an element: an element's operation does not reach it.
    expect(applyOp(DOC, { kind: "remove", id: "Cart.html" })).toBeNull();
  });
});

describe("applyOp on artboards", () => {
  it("changes the keys of an artboard's entry and keeps the others", () => {
    const next = applyOp(DOC, { kind: "board", path: "Cart.html", patch: { x: 40, title: null } })!;
    expect(board(next, "Cart.html")).toEqual({ x: 40, y: 0, w: 400, h: 300, tint: "warm" });
    expect(applyOp(DOC, { kind: "board", path: "Gone.html", patch: { x: 1 } })).toBeNull();
  });

  it("adds an artboard at its place in the order, once", () => {
    const next = applyOp(DOC, { kind: "add-board", path: "New.html", board: { x: 0, y: 900, w: 300, h: 200 }, html: "<p>new</p>", index: 1 })!;
    expect(board(next, "New.html")).toEqual({ x: 0, y: 900, w: 300, h: 200 });
    expect(next.order).toEqual(["Cart.html", "New.html", "Pay.html", "s", "t", "a"]);
    expect(applyOp(DOC, { kind: "add-board", path: "Cart.html", board: {}, html: "" })).toBeNull();
  });

  it("takes back the removal of the artboard the canvas opens on with the launch it had", () => {
    const focused = frozen({ ...DOC, launch: { view: "focused", file: "Cart.html", zoom: "fit" } });
    const remove: CanvasOp = { kind: "remove-board", path: "Cart.html" };
    const back = invertOp(focused, remove);
    const again = applyOps(applyOp(focused, remove)!, back).doc;
    expect(again.launch).toEqual({ view: "focused", file: "Cart.html", zoom: "fit" });
    expect(Object.keys(again.boards as object).sort()).toEqual(["Cart.html", "Pay.html"]);
    // An artboard the canvas did not open on comes back without touching the launch.
    expect(invertOp(focused, { kind: "remove-board", path: "Pay.html" })[0]).not.toHaveProperty("launch");
  });

  it("removes an artboard, and a focused launch that named it goes back to the canvas", () => {
    const focused = frozen({ ...DOC, launch: { view: "focused", file: "Cart.html" } });
    const next = applyOp(focused, { kind: "remove-board", path: "Cart.html" })!;
    expect(Object.keys(next.boards as object)).toEqual(["Pay.html"]);
    expect(next.order).toEqual(["Pay.html", "s", "t", "a"]);
    expect(next.launch).toEqual({ view: "canvas" });
    expect(applyOp(focused, { kind: "remove-board", path: "Pay.html" })!.launch).toEqual({ view: "focused", file: "Cart.html" });
    expect(applyOp(DOC, { kind: "remove-board", path: "Gone.html" })).toBeNull();
  });
});

describe("applyOp on the order and the pages", () => {
  it("restacks to the front, to the back, and one step either way", () => {
    expect(applyOp(DOC, { kind: "stack", ids: ["s"], to: "front" })!.order).toEqual(["Cart.html", "Pay.html", "t", "a", "s"]);
    expect(applyOp(DOC, { kind: "stack", ids: ["t"], to: "back" })!.order).toEqual(["t", "Cart.html", "Pay.html", "s", "a"]);
    expect(applyOp(DOC, { kind: "stack", ids: ["s"], to: "forward" })!.order).toEqual(["Cart.html", "Pay.html", "t", "s", "a"]);
    expect(applyOp(DOC, { kind: "stack", ids: ["s"], to: "backward" })!.order).toEqual(["Cart.html", "s", "Pay.html", "t", "a"]);
  });

  it("steps several chosen items together, in the order they had among themselves", () => {
    expect(applyOp(DOC, { kind: "stack", ids: ["t", "s"], to: "forward" })!.order).toEqual(["Cart.html", "Pay.html", "a", "s", "t"]);
    expect(applyOp(DOC, { kind: "stack", ids: ["t", "Pay.html"], to: "front" })!.order).toEqual(["Cart.html", "s", "a", "Pay.html", "t"]);
  });

  it("has nothing to restack when the items are where they were asked to go, or are not there", () => {
    expect(applyOp(DOC, { kind: "stack", ids: ["a"], to: "front" })).toBeNull();
    expect(applyOp(DOC, { kind: "stack", ids: ["a"], to: "forward" })).toBeNull();
    expect(applyOp(DOC, { kind: "stack", ids: ["Cart.html"], to: "backward" })).toBeNull();
    expect(applyOp(DOC, { kind: "stack", ids: ["gone"], to: "back" })).toBeNull();
  });

  it("arranges the items an order names among themselves and leaves the others above them", () => {
    expect(applyOp(DOC, { kind: "arrange", order: ["a", "gone", "s"] })!.order).toEqual(["a", "s", "Cart.html", "Pay.html", "t"]);
    expect(applyOp(DOC, { kind: "arrange", order: ["Cart.html", "Pay.html", "s", "t", "a"] })).toBeNull();
  });

  it("adds a page, renames one it has, and has nothing to do for the name it already bears", () => {
    expect(applyOp(DOC, { kind: "page", id: "p4", name: "New" })!.pages).toEqual([...(DOC.pages as Raw[]), { id: "p4", name: "New" }]);
    expect((applyOp(DOC, { kind: "page", id: "p2", name: "Sketches" })!.pages as Raw[])[1]).toEqual({ id: "p2", name: "Sketches" });
    expect(applyOp(DOC, { kind: "page", id: "p2", name: "Ideas" })).toBeNull();
  });

  it("removes a page it has", () => {
    expect(applyOp(DOC, { kind: "remove-page", id: "p2" })!.pages).toEqual([{ id: "p1", name: "Flow" }, { id: "p3", name: "Parked" }]);
    expect(applyOp(DOC, { kind: "remove-page", id: "gone" })).toBeNull();
  });
});

describe("applyOps", () => {
  it("makes what can be made and counts the rest", () => {
    const applied = applyOps(DOC, [
      { kind: "update", id: "s", patch: { x: 5 } },
      { kind: "remove", id: "gone" },
      { kind: "add", id: "s", element: { type: "sticky" } },
      { kind: "remove", id: "t" },
    ]);
    expect(applied.done.map((op) => op.kind)).toEqual(["update", "remove"]);
    expect(applied.dropped).toBe(2);
    expect(element(applied.doc, "s").x).toBe(5);
    expect(element(applied.doc, "t")).toBeUndefined();
  });
});

describe("invertOp", () => {
  const cases: [string, CanvasOp][] = [
    ["an element added on top", { kind: "add", id: "n", element: { type: "sticky", x: 1 } }],
    ["an element added at the back", { kind: "add", id: "n", element: { type: "sticky", x: 1 }, index: 0 }],
    ["keys changed, added and removed", { kind: "update", id: "s", patch: { x: 99, pinned: true, mood: null } }],
    ["a style changed", { kind: "update", id: "s", style: { fill: "blue", stroke: "gray", glow: null } }],
    ["a style given to an element that had none", { kind: "update", id: "t", style: { color: "red" } }],
    ["a style emptied", { kind: "update", id: "s", style: { fill: null, glow: null } }],
    ["keys and style at once", { kind: "update", id: "s", patch: { text: "bye" }, style: { fill: "green" } }],
    ["an element removed from the middle of the order", { kind: "remove", id: "s" }],
    ["an artboard's box changed", { kind: "board", path: "Cart.html", patch: { x: 70, w: 900, title: null, note: "wide" } }],
    ["an artboard added", { kind: "add-board", path: "New.html", board: { x: 0, y: 900 }, html: "<p>new</p>", index: 0 }],
    ["an artboard removed", { kind: "remove-board", path: "Cart.html" }],
    ["items brought to the front", { kind: "stack", ids: ["Cart.html", "s"], to: "front" }],
    ["an item sent to the back", { kind: "stack", ids: ["a"], to: "back" }],
    ["an item stepped forward", { kind: "stack", ids: ["s"], to: "forward" }],
    ["an item stepped backward", { kind: "stack", ids: ["t"], to: "backward" }],
    ["the order rearranged", { kind: "arrange", order: ["a", "t", "s", "Pay.html", "Cart.html"] }],
    ["a page added", { kind: "page", id: "p4", name: "New" }],
    ["a page renamed", { kind: "page", id: "p2", name: "Sketches" }],
    ["the last page removed", { kind: "remove-page", id: "p3" }],
    ["the first page removed", { kind: "remove-page", id: "p1" }],
  ];

  it.each(cases)("takes back %s, leaving the document as it was", (_name, op) => {
    const after = applyOp(DOC, op);
    expect(after).not.toBeNull();
    expect(after).not.toEqual(DOC);
    const back = applyOps(after!, invertOp(DOC, op));
    expect(back.dropped).toBe(0);
    expect(back.doc).toEqual(DOC);
  });

  it("puts a removed page back where it was, which decides the page an unplaced element lands on", () => {
    const after = applyOp(DOC, { kind: "remove-page", id: "p1" })!;
    const back = applyOps(after, invertOp(DOC, { kind: "remove-page", id: "p1" })).doc;
    expect((back.pages as Raw[]).map((page) => page.id)).toEqual(["p1", "p2", "p3"]);
    expect(viewOf(back).elements[0].page).toBe("p1");
  });

  it("answers nothing for an operation that would do nothing", () => {
    const idle: CanvasOp[] = [
      { kind: "add", id: "s", element: { type: "sticky" } },
      { kind: "update", id: "gone", patch: { x: 1 } },
      { kind: "remove", id: "gone" },
      { kind: "board", path: "Gone.html", patch: { x: 1 } },
      { kind: "add-board", path: "Cart.html", board: {}, html: "" },
      { kind: "remove-board", path: "Gone.html" },
      { kind: "remove-page", id: "gone" },
    ];
    for (const op of idle) expect(invertOp(DOC, op)).toEqual([]);
  });
});

describe("invertOps", () => {
  it("takes a batch back in reverse, each operation read from the document it was made on", () => {
    const ops: CanvasOp[] = [
      { kind: "add", id: "n", element: { type: "sticky", x: 1 } },
      { kind: "update", id: "n", patch: { x: 50 } },
      { kind: "update", id: "s", patch: { x: 11 } },
      { kind: "update", id: "s", patch: { x: 12 } },
      { kind: "remove", id: "t" },
      { kind: "remove", id: "gone" },
      { kind: "stack", ids: ["Cart.html"], to: "front" },
      { kind: "remove-board", path: "Pay.html" },
    ];
    const after = applyOps(DOC, ops).doc;
    const back = applyOps(after, invertOps(DOC, ops));
    expect(back.dropped).toBe(0);
    expect(back.doc).toEqual(DOC);
  });

  it("keeps an element another editor added since: the order taken back leaves it on top", () => {
    const op: CanvasOp = { kind: "stack", ids: ["s"], to: "front" };
    const undo = invertOps(DOC, [op]);
    const theirs = applyOp(applyOp(DOC, op)!, { kind: "add", id: "theirs", element: { type: "sticky" } })!;
    expect(applyOps(theirs, undo).doc.order).toEqual(["Cart.html", "Pay.html", "s", "t", "a", "theirs"]);
  });
});

describe("filesOf", () => {
  const added: CanvasOp = { kind: "add-board", path: "New.html", board: {}, html: "<p>new</p>" };
  const removed: CanvasOp = { kind: "remove-board", path: "New.html" };

  it("writes a new artboard's page and removes the page of one taken off", () => {
    expect(filesOf([added, { kind: "update", id: "s", patch: { x: 1 } }])).toEqual({ "New.html": "<p>new</p>" });
    expect(filesOf([removed])).toEqual({ "New.html": null });
  });

  it("writes nothing for an artboard added and removed again in one batch", () => {
    expect(filesOf([added, removed])).toEqual({});
  });

  it("leaves the host's file alone when a removed artboard comes back without a text of its own", () => {
    expect(filesOf([removed, { ...added, html: "" }])).toEqual({});
  });

  it("writes the page of an artboard that takes the file name of one removed in the same batch", () => {
    // A new artboard is named by the first number free, which is the removed one's as often as
    // not: without its page written, the blank frame would show the removed artboard's page.
    expect(filesOf([removed, { ...added, html: "<p>blank</p>" }])).toEqual({ "New.html": "<p>blank</p>" });
    expect(filesOf([removed, { ...added, html: "<p>blank</p>" }, removed])).toEqual({ "New.html": null });
  });

  it("never writes the index as an artboard's page", () => {
    expect(filesOf([{ kind: "add-board", path: "canvas.json", board: {}, html: "<p>not an index</p>" }])).toEqual({});
  });
});

describe("arrowsOn and fullOrder", () => {
  it("find the arrows attached to an element or an artboard, but not an arrow that is going itself", () => {
    expect(arrowsOn(DOC, new Set(["s"]))).toEqual(["a"]);
    expect(arrowsOn(DOC, new Set(["Pay.html"]))).toEqual(["a"]);
    expect(arrowsOn(DOC, new Set(["t"]))).toEqual([]);
    expect(arrowsOn(DOC, new Set(["s", "a"]))).toEqual([]);
  });

  it("complete the order as the view reads it: listed first, then artboards, then elements", () => {
    expect(fullOrder({ ...DOC, order: ["t", "gone", 3, "t"] })).toEqual(["t", "Cart.html", "Pay.html", "s", "a"]);
    expect(fullOrder({ ...DOC, order: undefined })).toEqual(viewOf({ ...DOC, order: undefined }).order);
  });
});
