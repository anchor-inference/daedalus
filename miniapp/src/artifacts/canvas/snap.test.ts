import { describe, expect, it } from "vitest";
import type { Box } from "./doc";
import { alignBoxes, distributeBoxes, lockAxis, resizeBox, snapMove, snapResize, snapToGrid, type Placed } from "./snap";

function box(x: number, y: number, w: number, h: number): Box {
  return { x, y, w, h };
}

describe("snapMove", () => {
  const neighbour = box(100, 0, 80, 80);

  it("leaves a box alone when nothing is near", () => {
    expect(snapMove(box(500, 500, 50, 50), [neighbour], 5)).toEqual({ dx: 0, dy: 0, guides: [], spacing: [] });
    expect(snapMove(box(106, 200, 50, 50), [neighbour], 5)).toMatchObject({ dx: 0, dy: 0, guides: [] });
    expect(snapMove(box(0, 0, 50, 50), [], 5)).toEqual({ dx: 0, dy: 0, guides: [], spacing: [] });
  });

  it("pulls an edge onto a neighbour's edge and draws the guide across both", () => {
    const snap = snapMove(box(103, 200, 50, 50), [neighbour], 5);
    expect([snap.dx, snap.dy]).toEqual([-3, 0]);
    expect(snap.guides).toEqual([{ axis: "x", at: 100, from: 0, to: 250 }]);
  });

  it("pulls a middle onto a neighbour's middle", () => {
    const snap = snapMove(box(118, 200, 40, 40), [neighbour], 5);
    expect(snap.dx).toBe(2);
    expect(snap.guides).toEqual([{ axis: "x", at: 140, from: 0, to: 240 }]);
  });

  it("takes the nearest of the lines within reach", () => {
    const snap = snapMove(box(296, 200, 50, 50), [box(300, 0, 10, 10), box(295, 500, 10, 10)], 5);
    expect(snap.dx).toBe(-1);
  });

  it("settles each axis on its own", () => {
    const snap = snapMove(box(103, 77, 50, 50), [neighbour], 5);
    expect([snap.dx, snap.dy]).toEqual([-3, 3]);
    expect(snap.guides).toEqual([{ axis: "x", at: 100, from: 0, to: 130 }, { axis: "y", at: 80, from: 100, to: 180 }]);
  });

  it("draws one guide through every box that shares the line", () => {
    const snap = snapMove(box(102, 200, 50, 50), [neighbour, box(100, 900, 30, 30)], 5);
    expect(snap.guides).toEqual([{ axis: "x", at: 100, from: 0, to: 930 }]);
  });

  const first = box(0, 0, 50, 50);
  const second = box(80, 0, 50, 50);

  it("continues a row past its last box by the gap the row already has", () => {
    const snap = snapMove(box(162, 10, 50, 50), [first, second], 5);
    expect([snap.dx, snap.dy]).toEqual([-2, 0]);
    expect(snap.spacing).toEqual([{ axis: "x", gap: 30, gaps: [{ from: 50, to: 80, at: 30 }, { from: 130, to: 160, at: 30 }] }]);
  });

  it("continues a row before its first box by the same gap", () => {
    const snap = snapMove(box(-83, 10, 50, 50), [first, second], 5);
    expect(snap.dx).toBe(3);
    expect(snap.spacing).toEqual([{ axis: "x", gap: 30, gaps: [{ from: -30, to: 0, at: 30 }, { from: 50, to: 80, at: 30 }] }]);
  });

  it("centres a box in the room between two others", () => {
    const snap = snapMove(box(103, 10, 50, 50), [first, box(200, 0, 50, 50)], 5);
    expect(snap.dx).toBe(-3);
    expect(snap.spacing).toEqual([{ axis: "x", gap: 50, gaps: [{ from: 50, to: 100, at: 30 }, { from: 150, to: 200, at: 30 }] }]);
  });

  it("finds equal gaps down a column as well as along a row", () => {
    const snap = snapMove(box(10, 162, 50, 50), [first, box(0, 80, 50, 50)], 5);
    expect([snap.dx, snap.dy]).toEqual([0, -2]);
    expect(snap.spacing).toEqual([{ axis: "y", gap: 30, gaps: [{ from: 50, to: 80, at: 30 }, { from: 130, to: 160, at: 30 }] }]);
  });

  it("prefers an edge to an equal gap unless the gap is the nearer", () => {
    // The row's next equal place is at 160; a box elsewhere has an edge at 163.
    const others = [first, second, box(163, 300, 50, 50)];
    const tied = snapMove(box(161.5, 10, 50, 50), others, 5);
    expect(tied.dx).toBe(1.5);
    expect(tied.spacing).toEqual([]);
    const gapNearer = snapMove(box(161, 10, 50, 50), others, 5);
    expect(gapNearer.dx).toBe(-1);
    expect(gapNearer.spacing).toHaveLength(1);
    const edgeNearer = snapMove(box(162, 10, 50, 50), others, 5);
    expect(edgeNearer.dx).toBe(1);
    expect(edgeNearer.guides).toContainEqual({ axis: "x", at: 163, from: 10, to: 350 });
    expect(edgeNearer.spacing).toEqual([]);
  });
});

describe("resizeBox", () => {
  const origin = box(0, 0, 100, 50);

  it("moves the edges of the handle and holds the others", () => {
    expect(resizeBox(origin, "se", 10, 20, 20)).toEqual(box(0, 0, 110, 70));
    expect(resizeBox(origin, "nw", 10, 10, 20)).toEqual(box(10, 10, 90, 40));
    expect(resizeBox(origin, "ne", 10, -10, 20)).toEqual(box(0, -10, 110, 60));
    expect(resizeBox(origin, "sw", -10, 10, 20)).toEqual(box(-10, 0, 110, 60));
  });

  it("changes one axis only from an edge handle, whatever the pointer does on the other", () => {
    expect(resizeBox(origin, "e", 10, 400, 20)).toEqual(box(0, 0, 110, 50));
    expect(resizeBox(origin, "n", 400, -20, 20)).toEqual(box(0, -20, 100, 70));
  });

  it("stops at the minimum with the opposite edge still where it was", () => {
    expect(resizeBox(origin, "w", 200, 0, 20)).toEqual(box(80, 0, 20, 50));
    expect(resizeBox(origin, "nw", 500, 500, 20)).toEqual(box(80, 30, 20, 20));
    expect(resizeBox(origin, "se", -500, -500, 20)).toEqual(box(0, 0, 20, 20));
  });

  it("keeps the proportions from a corner, anchored at the opposite corner", () => {
    expect(resizeBox(origin, "se", 50, 0, 20, true)).toEqual(box(0, 0, 150, 75));
    expect(resizeBox(origin, "se", 0, 25, 20, true)).toEqual(box(0, 0, 150, 75));
    expect(resizeBox(origin, "nw", -50, 0, 20, true)).toEqual(box(-50, -25, 150, 75));
  });

  it("keeps the proportions from an edge, growing evenly to both sides of it", () => {
    expect(resizeBox(origin, "e", 50, 0, 20, true)).toEqual(box(0, -12.5, 150, 75));
    expect(resizeBox(origin, "s", 0, 50, 20, true)).toEqual(box(-50, 0, 200, 100));
  });

  it("keeps the proportions at the minimum too: the short side stops there", () => {
    expect(resizeBox(origin, "se", -95, -40, 20, true)).toEqual(box(0, 0, 40, 20));
    expect(resizeBox(box(0, 0, 50, 100), "se", -45, -90, 20, true)).toEqual(box(0, 0, 20, 40));
  });
});

describe("snapResize", () => {
  const neighbour = box(100, 200, 50, 50);

  it("holds the dragged edge to a neighbour's line and draws the guide", () => {
    expect(snapResize(box(0, 0, 97, 50), "e", [neighbour], 5, 20)).toEqual({ box: box(0, 0, 100, 50), guides: [{ axis: "x", at: 100, from: 0, to: 250 }] });
  });

  it("moves a west edge without moving the east one", () => {
    const snapped = snapResize(box(103, 0, 97, 50), "w", [neighbour], 5, 20).box;
    expect(snapped).toEqual(box(100, 0, 100, 50));
    expect(snapped.x + snapped.w).toBe(200);
  });

  it("snaps both edges of a corner handle", () => {
    const snapped = snapResize(box(0, 0, 97, 197), "se", [neighbour], 5, 20);
    expect(snapped.box).toEqual(box(0, 0, 100, 200));
    expect(snapped.guides.map((guide) => guide.axis)).toEqual(["x", "y"]);
  });

  it("does not snap an edge the handle does not move", () => {
    expect(snapResize(box(0, 0, 97, 50), "s", [neighbour], 5, 20)).toEqual({ box: box(0, 0, 97, 50), guides: [] });
  });

  it("refuses a snap that would take the box under its minimum", () => {
    expect(snapResize(box(0, 0, 22, 50), "e", [box(18, 200, 50, 50)], 5, 20)).toEqual({ box: box(0, 0, 22, 50), guides: [] });
  });
});

describe("snapToGrid and lockAxis", () => {
  it("round to the nearest line of the grid, and leave a value alone without a grid", () => {
    expect(snapToGrid(11, 8)).toBe(8);
    expect(snapToGrid(13, 8)).toBe(16);
    expect(snapToGrid(-13, 8)).toBe(-16);
    expect(snapToGrid(13.4, 0)).toBe(13.4);
  });

  it("hold a drag to the axis it has gone further along", () => {
    expect(lockAxis(10, -3)).toEqual({ dx: 10, dy: 0 });
    expect(lockAxis(2, -9)).toEqual({ dx: 0, dy: -9 });
  });
});

describe("alignBoxes", () => {
  const items: Placed[] = [{ id: "a", box: box(0, 0, 100, 50) }, { id: "b", box: box(200, 100, 50, 50) }, { id: "c", box: box(120, 300, 80, 20) }];

  it("lines the boxes up on an edge of the box around them all, answering only what moves", () => {
    expect(alignBoxes(items, "left")).toEqual([{ id: "b", x: 0, y: 100 }, { id: "c", x: 0, y: 300 }]);
    expect(alignBoxes(items, "right")).toEqual([{ id: "a", x: 150, y: 0 }, { id: "c", x: 170, y: 300 }]);
    expect(alignBoxes(items, "top")).toEqual([{ id: "b", x: 200, y: 0 }, { id: "c", x: 120, y: 0 }]);
    expect(alignBoxes(items, "bottom")).toEqual([{ id: "a", x: 0, y: 270 }, { id: "b", x: 200, y: 270 }]);
  });

  it("lines the boxes up on the middle of the box around them all", () => {
    expect(alignBoxes(items, "center")).toEqual([{ id: "a", x: 75, y: 0 }, { id: "b", x: 100, y: 100 }, { id: "c", x: 85, y: 300 }]);
    expect(alignBoxes(items, "middle")).toEqual([{ id: "a", x: 0, y: 135 }, { id: "b", x: 200, y: 135 }, { id: "c", x: 120, y: 150 }]);
  });

  it("has nothing to align a single box with", () => {
    expect(alignBoxes(items.slice(0, 1), "left")).toEqual([]);
  });
});

describe("distributeBoxes", () => {
  it("makes the gaps equal and leaves the first and the last where they are", () => {
    const items: Placed[] = [{ id: "c", box: box(300, 0, 100, 50) }, { id: "a", box: box(0, 0, 50, 50) }, { id: "b", box: box(60, 7, 50, 50) }];
    expect(distributeBoxes(items, "x")).toEqual([{ id: "b", x: 150, y: 7 }]);
  });

  it("spreads down a column the same way", () => {
    const items: Placed[] = [{ id: "a", box: box(0, 0, 50, 50) }, { id: "b", box: box(0, 60, 50, 50) }, { id: "c", box: box(0, 110, 50, 50) }, { id: "d", box: box(0, 350, 50, 50) }];
    // 400 of height, 200 of it boxes: three gaps of 200 / 3.
    const placed = distributeBoxes(items, "y");
    expect(placed.map((place) => place.id)).toEqual(["b", "c"]);
    expect(placed[0].y).toBeCloseTo(50 + 200 / 3);
    expect(placed[1].y).toBeCloseTo(100 + 400 / 3);
  });

  it("needs three boxes: two have only the gap they have", () => {
    expect(distributeBoxes([{ id: "a", box: box(0, 0, 50, 50) }, { id: "b", box: box(60, 0, 50, 50) }], "x")).toEqual([]);
  });
});
