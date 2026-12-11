import { describe, expect, it } from "vitest";
import { alignOps, boxOps, clipOf, distributeOps, moveOps, pasteOps, readClip, removeOps, tidy, type Clip } from "./actions";
import { viewOf, type Raw, type RawDoc } from "./doc";
import { sceneOf, type Measured } from "./geometry";
import { applyOp, applyOps, arrowsOn, type CanvasOp } from "./ops";

/** Frozen all the way down: an action that wrote into the document, or into a copied element it
 *  shares with the document, throws here. */
function frozen<T>(value: T): T {
  if (value && typeof value === "object") {
    for (const inner of Object.values(value)) frozen(inner);
    Object.freeze(value);
  }
  return value;
}

const DOC: RawDoc = frozen({
  boards: { "Cart.html": { x: 0, y: 0, w: 400, h: 300 } },
  elements: {
    sec: { type: "section", x: 1000, y: 0, w: 600, h: 400, title: "Ideas" },
    in1: { type: "sticky", x: 1050, y: 50 },
    in2: { type: "sticky", x: 1300, y: 50 },
    far: { type: "sticky", x: 3000, y: 0, parent: "sec" },
    out: { type: "sticky", x: 2000, y: 1000 },
    link: { type: "arrow", from: { id: "in1", side: "right" }, to: { id: "in2", side: "left" }, bends: [[1275, 20]] },
    half: { type: "arrow", from: { id: "in1" }, to: { id: "out" }, bends: [[1500, 600]] },
    free: { type: "arrow", from: { x: 10.123, y: 500 }, to: { id: "out", side: "top" }, bends: [[100, 700]] },
    bare: { type: "arrow", from: { id: "in1" }, to: { id: "in2" } },
    note: { type: "text", x: 0, y: 900, text: "words" },
    pen: { type: "path", x: 500, y: 500, points: [[0, 0], [10, 10]] },
  },
  order: ["Cart.html", "sec", "in1", "in2", "far", "out", "link", "half", "free", "bare", "note", "pen"],
});

function scene(doc: RawDoc, measured?: Measured) {
  return sceneOf(viewOf(doc), null, measured);
}

function element(doc: RawDoc, id: string): Raw {
  return (doc.elements as Record<string, Raw>)[id];
}

/** What a batch writes into each item, by the item's id: the order of a batch is not the claim. */
function patches(ops: readonly CanvasOp[]): Record<string, Raw | undefined> {
  const out: Record<string, Raw | undefined> = {};
  for (const op of ops) {
    if (op.kind === "update") out[op.id] = op.patch;
    else if (op.kind === "board") out[op.path] = op.patch;
  }
  return out;
}

describe("moveOps", () => {
  it("moves each chosen box by the distance: an element, an artboard, a pen stroke", () => {
    expect(moveOps(DOC, scene(DOC), ["out", "Cart.html", "pen"], 10, -5)).toEqual([
      { kind: "update", id: "out", patch: { x: 2010, y: 995 } },
      { kind: "board", path: "Cart.html", patch: { x: 10, y: -5 } },
      { kind: "update", id: "pen", patch: { x: 510, y: 495 } },
    ]);
  });

  it("writes nothing for a move of no distance", () => {
    expect(moveOps(DOC, scene(DOC), ["out"], 0, 0)).toEqual([]);
  });

  it("writes a coordinate to a hundredth", () => {
    expect(tidy(10.123456)).toBe(10.12);
    expect(tidy(2 / 3)).toBe(0.67);
    expect(moveOps(DOC, scene(DOC), ["out"], 0.004, 1 / 3)).toEqual([{ kind: "update", id: "out", patch: { x: 2000, y: 1000.33 } }]);
  });

  it("lets a section carry what it holds, and the bends of an arrow between two of those", () => {
    expect(patches(moveOps(DOC, scene(DOC), ["sec"], 100, 0))).toEqual({
      sec: { x: 1100, y: 0 },
      in1: { x: 1150, y: 50 },
      in2: { x: 1400, y: 50 },
      far: { x: 3100, y: 0 },
      link: { bends: [[1375, 20]] },
    });
  });

  it("lets a section carry an artboard that starts inside it", () => {
    const doc: RawDoc = frozen({ boards: { "Cart.html": { x: 0, y: 0, w: 400, h: 300 } }, elements: { wrap: { type: "section", x: -50, y: -50, w: 600, h: 500 } } });
    expect(patches(moveOps(doc, scene(doc), ["wrap"], 0, 20))).toEqual({ wrap: { x: -50, y: -30 }, "Cart.html": { x: 0, y: 20 } });
  });

  it("lets a section carry an arrow both of whose ends go with it: loose inside it, or on what it holds", () => {
    const doc: RawDoc = frozen({
      elements: {
        sec: { type: "section", x: 0, y: 0, w: 600, h: 400 },
        card: { type: "sticky", x: 50, y: 50 },
        loose: { type: "arrow", from: { x: 100, y: 300 }, to: { x: 500, y: 350 }, bends: [[300, 380]] },
        mixed: { type: "arrow", from: { id: "card", side: "bottom" }, to: { x: 400, y: 200 } },
        leaving: { type: "arrow", from: { x: 100, y: 100 }, to: { x: 900, y: 100 }, bends: [[700, 50]] },
        outside: { type: "arrow", from: { x: 700, y: 0 }, to: { x: 800, y: 0 } },
      },
    });
    expect(patches(moveOps(doc, scene(doc), ["sec"], 10, 20))).toEqual({
      sec: { x: 10, y: 20 },
      card: { x: 60, y: 70 },
      loose: { from: { x: 110, y: 320 }, to: { x: 510, y: 370 }, bends: [[310, 400]] },
      mixed: { to: { x: 410, y: 220 } },
    });
    // A card moved alone carries no loose end: only a section holds a place on the canvas.
    expect(patches(moveOps(doc, scene(doc), ["card"], 10, 20))).toEqual({ card: { x: 60, y: 70 } });
  });

  it("leaves alone the bends of an arrow only one of whose ends moves", () => {
    expect(patches(moveOps(DOC, scene(DOC), ["in1"], 10, 0))).toEqual({ in1: { x: 1060, y: 50 } });
    expect(patches(moveOps(DOC, scene(DOC), ["in1", "out"], 10, 0))).toEqual({ in1: { x: 1060, y: 50 }, out: { x: 2010, y: 1000 }, half: { bends: [[1510, 600]] } });
  });

  it("moves the loose end and the bends of a chosen arrow, and never an end that is attached", () => {
    expect(moveOps(DOC, scene(DOC), ["free"], 5, 5)).toEqual([{ kind: "update", id: "free", patch: { from: { x: 15.12, y: 505 }, bends: [[105, 705]] } }]);
    // Attached at both ends and without a bend, a chosen arrow has nothing of its own to move.
    expect(moveOps(DOC, scene(DOC), ["bare"], 5, 5)).toEqual([]);
  });

  it("moves the bends of an arrow chosen along with both its ends once, not twice", () => {
    const ops = moveOps(DOC, scene(DOC), ["in1", "in2", "link"], 10, 10);
    expect(ops.filter((op) => op.kind === "update" && op.id === "link")).toEqual([{ kind: "update", id: "link", patch: { bends: [[1285, 30]] } }]);
    expect(ops).toHaveLength(3);
  });
});

describe("boxOps", () => {
  it("gives an artboard whole pixels within what the format takes", () => {
    expect(boxOps(DOC, "Cart.html", { x: 10.456, y: 20, w: 39.6, h: 9000.2 })).toEqual([{ kind: "board", path: "Cart.html", patch: { x: 10.46, y: 20, w: 40, h: 8000 } }]);
  });

  it("gives a text a width only, and any other box its width and height", () => {
    expect(boxOps(DOC, "note", { x: 1, y: 2, w: 300.004, h: 99 })).toEqual([{ kind: "update", id: "note", patch: { x: 1, y: 2, w: 300 } }]);
    expect(boxOps(DOC, "in1", { x: 1, y: 2, w: 3, h: 4 })).toEqual([{ kind: "update", id: "in1", patch: { x: 1, y: 2, w: 3, h: 4 } }]);
  });

  it("has no box to give an arrow, a pen stroke or what is not there", () => {
    for (const id of ["link", "pen", "gone"]) expect(boxOps(DOC, id, { x: 0, y: 0, w: 10, h: 10 })).toEqual([]);
  });
});

describe("removeOps", () => {
  it("removes the arrows attached to what goes, so none is left pointing at nothing", () => {
    const ops = removeOps(DOC, ["in1"]);
    expect(ops.map((op) => (op.kind === "remove" ? op.id : op.kind)).sort()).toEqual(["bare", "half", "in1", "link"]);
    const applied = applyOps(DOC, ops);
    expect(applied.dropped).toBe(0);
    expect(arrowsOn(applied.doc, new Set(["in1"]))).toEqual([]);
    expect(Object.keys(applied.doc.elements as object)).toContain("free");
  });

  it("removes a chosen arrow once, though it is also attached to what goes", () => {
    const ops = removeOps(DOC, ["in1", "link"]);
    expect(ops.filter((op) => op.kind === "remove" && op.id === "link")).toHaveLength(1);
    expect(applyOps(DOC, ops).dropped).toBe(0);
  });

  it("removes an artboard with its file's operation, the arrows on it too, and passes over what is not there", () => {
    const doc = frozen(applyOp(DOC, { kind: "add", id: "toBoard", element: { type: "arrow", from: { id: "out" }, to: { id: "Cart.html" } } })!);
    expect(removeOps(doc, ["Cart.html", "gone"])).toEqual([{ kind: "remove", id: "toBoard" }, { kind: "remove-board", path: "Cart.html" }]);
  });
});

describe("clipOf and readClip", () => {
  it("keep the chosen elements in stacking order, and no artboard", () => {
    expect(clipOf(DOC, ["in2", "Cart.html", "in1", "gone"])).toEqual({ kind: "daedalus-canvas", elements: [["in1", element(DOC, "in1")], ["in2", element(DOC, "in2")]] });
  });

  it("read a clip back from its text", () => {
    const clip = clipOf(DOC, ["sec", "link"]);
    expect(readClip(JSON.stringify(clip))).toEqual(clip);
  });

  it("read nothing from a text that is not a clip of the canvas", () => {
    for (const text of ["hello", "null", "42", '{"kind":"other","elements":[]}', '{"kind":"daedalus-canvas"}']) expect(readClip(text)).toBeNull();
  });

  it("read nothing from a clip whose entries are not elements, which a paste could not walk", () => {
    for (const elements of ["[1]", '["in1"]', '[["in1"]]', '[[5, {}]]', '[["in1", null]]']) expect(readClip(`{"kind":"daedalus-canvas","elements":${elements}}`)).toBeNull();
  });
});

describe("pasteOps", () => {
  const clip = clipOf(DOC, ["sec", "in1", "in2", "far", "link", "half", "free"]);
  const pasted = pasteOps(DOC, clip, { x: 40, y: 40 }, "p2");
  const copyOf = Object.fromEntries(clip.elements.map(([id], index) => [id, pasted.ids[index]]));
  const made = Object.fromEntries(pasted.ops.map((op) => (op.kind === "add" ? [op.id, op.element] : ["", {}])));

  it("adds every element under a new id, on top, in the order they were stacked", () => {
    expect(new Set(pasted.ids).size).toBe(7);
    for (const id of pasted.ids) expect(id in (DOC.elements as object)).toBe(false);
    const applied = applyOps(DOC, pasted.ops);
    expect(applied.dropped).toBe(0);
    expect((applied.doc.order as string[]).slice(-7)).toEqual(pasted.ids);
    expect(clip.elements.map(([id]) => id)).toEqual(["sec", "in1", "in2", "far", "link", "half", "free"]);
  });

  it("moves the copies by the offset and puts them on the page pasted into", () => {
    expect(made[copyOf.sec]).toEqual({ type: "section", x: 1040, y: 40, w: 600, h: 400, title: "Ideas", page: "p2" });
    expect(made[copyOf.in1]).toEqual({ type: "sticky", x: 1090, y: 90, page: "p2" });
  });

  it("joins an arrow between two copied elements to the copies, and takes its bends along", () => {
    expect(made[copyOf.link]).toEqual({ type: "arrow", from: { id: copyOf.in1, side: "right" }, to: { id: copyOf.in2, side: "left" }, bends: [[1315, 60]], page: "p2" });
  });

  it("leaves an end attached to the original when that one was not copied", () => {
    expect(made[copyOf.half]).toMatchObject({ from: { id: copyOf.in1 }, to: { id: "out" }, bends: [[1540, 640]] });
  });

  it("moves a loose end with the copy", () => {
    expect(made[copyOf.free]).toMatchObject({ from: { x: 50.12, y: 540 }, to: { id: "out", side: "top" }, bends: [[140, 740]] });
  });

  it("names the copied section as the parent of a copy, and no parent when the section stayed behind", () => {
    expect(made[copyOf.far].parent).toBe(copyOf.sec);
    const alone: Clip = { kind: "daedalus-canvas", elements: [["far", { type: "sticky", x: 0, y: 0, parent: "sec", page: "p1" }]] };
    // Pasted into a design without pages, the copy names none either.
    expect(pasteOps(DOC, alone, { x: 0, y: 0 }, null).ops[0]).toMatchObject({ kind: "add", element: { type: "sticky", x: 0, y: 0 } });
    expect(Object.keys((pasteOps(DOC, alone, { x: 0, y: 0 }, null).ops[0] as { element: Raw }).element).sort()).toEqual(["type", "x", "y"]);
  });
});

describe("alignOps and distributeOps", () => {
  const ROW: RawDoc = frozen({
    elements: {
      a: { type: "shape", x: 0, y: 0, w: 50, h: 50 },
      b: { type: "shape", x: 60, y: 7, w: 50, h: 50 },
      c: { type: "shape", x: 300, y: 0, w: 100, h: 50 },
      wild: { type: "arrow", from: { x: -500, y: 0 }, to: { x: -400, y: 300 } },
      words: { type: "text", x: 600, y: 100, text: "measured" },
    },
  });

  it("line the chosen boxes up, leaving a chosen arrow out of the reckoning and where it is", () => {
    const ops = alignOps(ROW, viewOf(ROW), scene(ROW), ["a", "b", "c", "wild"], "left");
    expect(ops).toEqual([{ kind: "update", id: "b", patch: { x: 0, y: 7 } }, { kind: "update", id: "c", patch: { x: 0, y: 0 } }]);
    const made = scene(applyOps(ROW, ops).doc);
    expect(["a", "b", "c"].map((id) => made.boxOf(id)!.x)).toEqual([0, 0, 0]);
  });

  it("align by the size a text is drawn at, which only the canvas measured", () => {
    const measured: Measured = (id) => (id === "words" ? { w: 80, h: 30 } : null);
    expect(alignOps(ROW, viewOf(ROW), scene(ROW, measured), ["a", "words"], "right")).toEqual([{ kind: "update", id: "a", patch: { x: 630, y: 0 } }]);
  });

  it("carry a section's contents with it when the section is what is aligned", () => {
    expect(patches(alignOps(DOC, viewOf(DOC), scene(DOC), ["sec", "note"], "left"))).toEqual({
      sec: { x: 0, y: 0 },
      in1: { x: 50, y: 50 },
      in2: { x: 300, y: 50 },
      far: { x: 2000, y: 0 },
      link: { bends: [[275, 20]] },
    });
  });

  it("place a section chosen together with what it holds once, the contents going with it", () => {
    const ops = alignOps(DOC, viewOf(DOC), scene(DOC), ["sec", "in1", "in2", "note"], "left");
    expect(patches(ops)).toEqual({
      sec: { x: 0, y: 0 },
      in1: { x: 50, y: 50 },
      in2: { x: 300, y: 50 },
      far: { x: 2000, y: 0 },
      link: { bends: [[275, 20]] },
    });
    // One write for each thing: two for the same card were the conflict.
    const written = ops.map((op) => (op.kind === "update" ? op.id : ""));
    expect(new Set(written).size).toBe(written.length);
  });

  it("spread three boxes out with equal gaps, moving only the one between", () => {
    expect(distributeOps(ROW, viewOf(ROW), scene(ROW), ["c", "a", "b", "wild"], "x")).toEqual([{ kind: "update", id: "b", patch: { x: 150, y: 7 } }]);
    expect(distributeOps(ROW, viewOf(ROW), scene(ROW), ["a", "b"], "x")).toEqual([]);
  });
});
