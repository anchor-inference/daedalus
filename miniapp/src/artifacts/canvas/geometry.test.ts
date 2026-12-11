import { describe, expect, it } from "vitest";
import { defaultStyle, viewOf, type Box, type Curve, type End, type Point, type RawDoc } from "./doc";
import { arrowHead, facingSide, facingSides, hitTest, marqueeHits, movingSet, nearestSide, routeArrow, sceneOf, sectionContents, sideAnchor, simplify, type Measured } from "./geometry";

const A: Box = { x: 0, y: 0, w: 100, h: 100 };
const B: Box = { x: 300, y: 0, w: 100, h: 100 };
const LOWER: Box = { x: 300, y: 100, w: 100, h: 100 };

function boxes(map: Record<string, Box>): (id: string) => Box | null {
  return (id) => map[id] ?? null;
}

function arrow(curve: Curve, from: End, to: End, bends: Point[] = []) {
  return { from, to, bends, style: { ...defaultStyle("arrow"), curve } };
}

function scene(doc: RawDoc, page: string | null = null, measured?: Measured, moved?: ReadonlyMap<string, Box>) {
  return sceneOf(viewOf(doc), page, measured, moved);
}

describe("facingSides", () => {
  const card: Box = { x: 0, y: 0, w: 200, h: 100 };

  it("joins two boxes by the sides that look at each other", () => {
    expect(facingSides(card, { x: 400, y: 0, w: 200, h: 100 })).toEqual(["right", "left"]);
    expect(facingSides(card, { x: -400, y: 0, w: 200, h: 100 })).toEqual(["left", "right"]);
    expect(facingSides(card, { x: 0, y: 300, w: 200, h: 100 })).toEqual(["bottom", "top"]);
    expect(facingSides(card, { x: 0, y: -300, w: 200, h: 100 })).toEqual(["top", "bottom"]);
  });

  it("takes the pair with the shortest way between them, a corner turned when that is shorter", () => {
    expect(facingSides(card, { x: 60, y: 400, w: 200, h: 100 })).toEqual(["bottom", "top"]);
    expect(facingSides(card, { x: 600, y: 120, w: 200, h: 100 })).toEqual(["right", "left"]);
    // Below and well aside: out of the side and into the top is shorter than down and across.
    expect(facingSides(card, { x: 260, y: 400, w: 200, h: 100 })).toEqual(["right", "top"]);
  });

  it("never leaves by a side that looks away from where it goes", () => {
    for (const to of [{ x: 900, y: 40, w: 80, h: 60 }, { x: -700, y: 500, w: 80, h: 60 }, { x: 40, y: -900, w: 80, h: 60 }]) {
      const [out, into] = facingSides(card, to);
      const start = sideAnchor(card, out);
      const end = sideAnchor(to, into);
      const outward = { top: [0, -1], bottom: [0, 1], left: [-1, 0], right: [1, 0] }[out];
      expect(outward[0] * (end.x - start.x) + outward[1] * (end.y - start.y)).toBeGreaterThanOrEqual(0);
    }
  });

  it("gives a box the side that looks at a point, which is a box of no size", () => {
    expect(facingSides(card, { x: 500, y: 50, w: 0, h: 0 })[0]).toBe("right");
    expect(facingSides({ x: 100, y: -300, w: 0, h: 0 }, card)[1]).toBe("top");
  });
});

describe("sideAnchor, facingSide and nearestSide", () => {
  it("anchor an arrow at the middle of a side", () => {
    const box = { x: 10, y: 20, w: 100, h: 40 };
    expect(sideAnchor(box, "top")).toEqual({ x: 60, y: 20 });
    expect(sideAnchor(box, "right")).toEqual({ x: 110, y: 40 });
    expect(sideAnchor(box, "bottom")).toEqual({ x: 60, y: 60 });
    expect(sideAnchor(box, "left")).toEqual({ x: 10, y: 40 });
  });

  it("face the other end by the box's own proportions, not by the bare angle", () => {
    const wide = { x: 0, y: 0, w: 400, h: 100 };
    // Further across than down, yet below the card: a wide card connects from its bottom.
    expect(facingSide(wide, { x: 500, y: 300 })).toBe("bottom");
    expect(facingSide(wide, { x: 900, y: 60 })).toBe("right");
    expect(facingSide(wide, { x: -900, y: 60 })).toBe("left");
    expect(facingSide(wide, { x: 200, y: -400 })).toBe("top");
  });

  it("attach a dropped end to the side nearest the point", () => {
    const box = { x: 0, y: 0, w: 200, h: 100 };
    expect(nearestSide(box, { x: 100, y: 8 })).toBe("top");
    expect(nearestSide(box, { x: 190, y: 50 })).toBe("right");
    expect(nearestSide(box, { x: 100, y: 95 })).toBe("bottom");
    expect(nearestSide(box, { x: 4, y: 50 })).toBe("left");
  });
});

describe("routeArrow", () => {
  it("draws a straight line between two loose points", () => {
    const route = routeArrow(arrow("straight", { x: 0, y: 0 }, { x: 100, y: 0 }), () => null)!;
    expect(route.d).toBe("M 0 0 L 100 0");
    expect(route.flat).toEqual([{ x: 0, y: 0 }, { x: 100, y: 0 }]);
    expect(route.mid).toEqual({ x: 50, y: 0 });
    expect([route.startSide, route.endSide]).toEqual([null, null]);
    // Each head points the way the line arrives at its end: right at the far end, left at the near.
    expect(route.endAngle).toBeCloseTo(0);
    expect(Math.abs(route.startAngle)).toBeCloseTo(Math.PI);
  });

  it("takes a straight line through its bends and puts the label halfway along its length", () => {
    const route = routeArrow(arrow("straight", { x: 0, y: 0 }, { x: 100, y: 100 }, [{ x: 100, y: 0 }]), () => null)!;
    expect(route.d).toBe("M 0 0 L 100 0 L 100 100");
    expect(route.mid).toEqual({ x: 100, y: 0 });
    expect(route.endAngle).toBeCloseTo(Math.PI / 2);
  });

  it("attaches an end with no side written to the side that faces the other end", () => {
    const route = routeArrow(arrow("straight", { id: "a", side: null }, { id: "b", side: null }), boxes({ a: A, b: B }))!;
    expect(route.start).toEqual({ x: 100, y: 50 });
    expect(route.end).toEqual({ x: 300, y: 50 });
    expect([route.startSide, route.endSide]).toEqual(["right", "left"]);
  });

  it("turns an unwritten side toward the first bend rather than the other end", () => {
    const route = routeArrow(arrow("straight", { id: "a", side: null }, { id: "b", side: null }, [{ x: 50, y: 400 }]), boxes({ a: A, b: B }))!;
    expect(route.startSide).toBe("bottom");
    expect(route.start).toEqual({ x: 50, y: 100 });
    expect(route.endSide).toBe("bottom");
  });

  it("keeps a written side even when it faces away", () => {
    const route = routeArrow(arrow("straight", { id: "a", side: "top" }, { id: "b", side: "right" }), boxes({ a: A, b: B }))!;
    expect(route.start).toEqual({ x: 50, y: 0 });
    expect(route.end).toEqual({ x: 400, y: 50 });
  });

  it("draws nothing for an arrow that lost the element at one end", () => {
    expect(routeArrow(arrow("smooth", { id: "a", side: null }, { id: "gone", side: null }), boxes({ a: A }))).toBeNull();
    expect(routeArrow(arrow("smooth", { id: "gone", side: "left" }, { x: 0, y: 0 }), boxes({ a: A }))).toBeNull();
  });

  it("steps an elbow in the middle between two sides that face each other", () => {
    const route = routeArrow(arrow("elbow", { id: "a", side: "right" }, { id: "b", side: "left" }), boxes({ a: A, b: LOWER }))!;
    expect(route.flat).toEqual([{ x: 100, y: 50 }, { x: 200, y: 50 }, { x: 200, y: 150 }, { x: 300, y: 150 }]);
    expect(route.d).toBe("M 100 50 L 190 50 Q 200 50 200 60 L 200 140 Q 200 150 210 150 L 300 150");
    expect(route.mid).toEqual({ x: 200, y: 100 });
    expect(route.endAngle).toBeCloseTo(0);
  });

  it("turns an elbow once between a side that leaves down and one that is entered across", () => {
    const route = routeArrow(arrow("elbow", { id: "a", side: "bottom" }, { id: "b", side: "left" }), boxes({ a: A, b: LOWER }))!;
    expect(route.flat).toEqual([{ x: 50, y: 100 }, { x: 50, y: 150 }, { x: 300, y: 150 }]);
  });

  it("runs an elbow between loose points across first and then down", () => {
    const route = routeArrow(arrow("elbow", { x: 0, y: 0 }, { x: 100, y: 80 }), () => null)!;
    expect(route.flat).toEqual([{ x: 0, y: 0 }, { x: 100, y: 0 }, { x: 100, y: 80 }]);
  });

  it("draws an elbow whose ends are already in line as one straight piece", () => {
    const route = routeArrow(arrow("elbow", { id: "a", side: "right" }, { id: "b", side: "left" }), boxes({ a: A, b: B }))!;
    expect(route.flat).toEqual([{ x: 100, y: 50 }, { x: 300, y: 50 }]);
    expect(route.d).toBe("M 100 50 L 300 50");
  });

  it("takes an elbow through its bend in right angles only", () => {
    const bend = { x: 100, y: 50 };
    const route = routeArrow(arrow("elbow", { x: 0, y: 0 }, { x: 200, y: 0 }, [bend]), () => null)!;
    expect(route.flat).toContainEqual(bend);
    for (let i = 1; i < route.flat.length; i += 1) {
      const level = route.flat[i].y === route.flat[i - 1].y;
      const upright = route.flat[i].x === route.flat[i - 1].x;
      expect(level || upright).toBe(true);
    }
  });

  it("lets a smooth line leave straight out of the side it is attached to", () => {
    const route = routeArrow(arrow("smooth", { id: "a", side: null }, { id: "b", side: null }), boxes({ a: A, b: B }))!;
    // The handles reach 45 % of the distance, straight out of each side.
    expect(route.d).toBe("M 100 50 C 190 50, 210 50, 300 50");
    expect(route.flat[0]).toEqual({ x: 100, y: 50 });
    expect(route.flat[route.flat.length - 1]).toEqual({ x: 300, y: 50 });
    expect(route.mid.x).toBeCloseTo(200);
    expect(route.mid.y).toBeCloseTo(50);
    expect(route.endAngle).toBeCloseTo(0);
  });

  it("arrives at a side head-on even when the line comes from the side", () => {
    // The target hangs far below: the line still enters its top going straight down.
    const below = { x: 400, y: 600, w: 100, h: 100 };
    const route = routeArrow(arrow("smooth", { x: 0, y: 0 }, { id: "b", side: "top" }), boxes({ b: below }))!;
    expect(route.end).toEqual({ x: 450, y: 600 });
    expect(route.endAngle).toBeCloseTo(Math.PI / 2);
  });

  it("takes a smooth line through its bend with one tangent on both sides of it", () => {
    const route = routeArrow(arrow("smooth", { x: 0, y: 0 }, { x: 200, y: 0 }, [{ x: 100, y: 100 }]), () => null)!;
    expect(route.flat).toContainEqual({ x: 100, y: 100 });
    // Both handles at the bend lie level with it: the line passes through without a corner.
    expect(route.d).toBe("M 0 0 C 45 45, 36.4 100, 100 100 C 163.6 100, 155 45, 200 0");
  });
});

describe("arrowHead", () => {
  it("opens behind the tip, evenly to both sides of the line", () => {
    const [left, tip, right] = arrowHead({ x: 50, y: 20 }, 0, 10).split(" ").map((pair) => pair.split(",").map(Number));
    expect(tip).toEqual([50, 20]);
    expect(left[0]).toBe(right[0]);
    expect(left[0]).toBeLessThan(50);
    expect(left[1] - 20).toBeCloseTo(20 - right[1]);
    expect(left[1]).not.toBe(right[1]);
  });

  it("turns with the line", () => {
    const [left, , right] = arrowHead({ x: 0, y: 0 }, Math.PI / 2, 10).split(" ").map((pair) => pair.split(",").map(Number));
    // A line arriving downward: both barbs are above the tip.
    expect(left[1]).toBeLessThan(0);
    expect(right[1]).toBeLessThan(0);
    expect(left[0]).toBeCloseTo(-right[0]);
  });
});

describe("simplify", () => {
  it("drops the points that lie on the line the hand was already drawing", () => {
    const line = [0, 10, 20, 30, 40, 50].map((x) => ({ x, y: x * 2 }));
    expect(simplify(line, 1)).toEqual([{ x: 0, y: 0 }, { x: 50, y: 100 }]);
  });

  it("keeps a corner", () => {
    const stroke = [{ x: 0, y: 0 }, { x: 50, y: 0 }, { x: 100, y: 0 }, { x: 100, y: 50 }, { x: 100, y: 100 }];
    expect(simplify(stroke, 1)).toEqual([{ x: 0, y: 0 }, { x: 100, y: 0 }, { x: 100, y: 100 }]);
  });

  it("drops a wobble smaller than the tolerance and keeps one larger", () => {
    const stroke = [{ x: 0, y: 0 }, { x: 50, y: 0.5 }, { x: 100, y: 0 }];
    expect(simplify(stroke, 1)).toEqual([stroke[0], stroke[2]]);
    expect(simplify(stroke, 0.1)).toEqual(stroke);
  });

  it("answers a stroke of two points as it is, in a list of the caller's own", () => {
    const stroke = [{ x: 0, y: 0 }, { x: 5, y: 5 }];
    const out = simplify(stroke, 10);
    expect(out).toEqual(stroke);
    expect(out).not.toBe(stroke);
  });
});

describe("sceneOf", () => {
  const doc: RawDoc = {
    boards: { "A.html": { x: 0, y: 0, w: 400, h: 300 } },
    elements: {
      s: { type: "sticky", x: 500, y: 0 },
      t: { type: "text", x: 0, y: 400, text: "hello" },
      fixed: { type: "text", x: 0, y: 600, w: 300, text: "hello" },
      pen: { type: "path", x: 100, y: 100, points: [[0, 0], [30, -10], [60, 40]] },
      a: { type: "arrow", from: { id: "A.html" }, to: { id: "s" }, style: { curve: "straight" } },
    },
  };

  it("answers the box of an artboard, of an element, and of a pen stroke from its points", () => {
    const made = scene(doc);
    expect(made.boxOf("A.html")).toEqual({ x: 0, y: 0, w: 400, h: 300 });
    expect(made.boxOf("s")).toEqual({ x: 500, y: 0, w: 200, h: 200 });
    expect(made.boxOf("pen")).toEqual({ x: 100, y: 90, w: 60, h: 50 });
    expect(made.boxOf("nothing")).toBeNull();
  });

  it("sizes a text by what the canvas measured, and guesses from its words before that", () => {
    const guessed = scene(doc).boxOf("t")!;
    expect(guessed.w).toBeGreaterThan(0);
    expect(guessed.h).toBeGreaterThan(0);
    const measured: Measured = (id) => (id === "t" || id === "fixed" ? { w: 80, h: 30 } : null);
    expect(scene(doc, null, measured).boxOf("t")).toEqual({ x: 0, y: 400, w: 80, h: 30 });
    // A text given a width keeps it; only its height is its words'.
    expect(scene(doc, null, measured).boxOf("fixed")).toEqual({ x: 0, y: 600, w: 300, h: 30 });
  });

  it("lets a sticky grow with its words but never shrink below its own height", () => {
    expect(scene(doc, null, () => ({ w: 200, h: 260 })).boxOf("s")!.h).toBe(260);
    expect(scene(doc, null, () => ({ w: 200, h: 90 })).boxOf("s")!.h).toBe(200);
  });

  it("routes an arrow between the boxes it is attached to, and bounds it by its line", () => {
    const made = scene(doc);
    const route = made.routeOf("a")!;
    expect(route.start).toEqual({ x: 400, y: 150 });
    expect(route.end).toEqual({ x: 500, y: 100 });
    expect(made.boxOf("a")).toEqual({ x: 400, y: 100, w: 100, h: 50 });
    expect(made.routeOf("s")).toBeNull();
  });

  it("moves an attached arrow with a box that is being dragged, before anything is written", () => {
    const dragged = scene(doc, null, undefined, new Map([["s", { x: 500, y: 300, w: 200, h: 200 }]]));
    expect(dragged.boxOf("s")).toEqual({ x: 500, y: 300, w: 200, h: 200 });
    expect(dragged.routeOf("a")!.end).toEqual({ x: 500, y: 400 });
  });
});

describe("hitTest", () => {
  const doc: RawDoc = {
    pages: [{ id: "p1" }, { id: "p2" }],
    elements: {
      sec: { type: "section", x: 0, y: 0, w: 400, h: 400 },
      s: { type: "sticky", x: 50, y: 50 },
      r: { type: "shape", x: 100, y: 100, w: 200, h: 200 },
      line: { type: "shape", shape: "line", x: 500, y: 0, w: 100, h: 100 },
      pen: { type: "path", x: 700, y: 0, points: [[0, 0], [100, 0]] },
      a: { type: "arrow", from: { x: 0, y: 600 }, to: { x: 200, y: 600 }, style: { curve: "straight" } },
      elsewhere: { type: "sticky", x: 2000, y: 2000, page: "p2" },
    },
    order: ["sec", "s", "r", "line", "pen", "a", "elsewhere"],
  };

  it("answers the element drawn on top", () => {
    expect(hitTest(scene(doc, "p1"), { x: 150, y: 150 }, 4)).toBe("r");
    expect(hitTest(scene({ ...doc, order: ["sec", "r", "s"] }, "p1"), { x: 150, y: 150 }, 4)).toBe("s");
    expect(hitTest(scene(doc, "p1"), { x: 60, y: 60 }, 4)).toBe("s");
  });

  it("answers null over the bare canvas", () => {
    expect(hitTest(scene(doc, "p1"), { x: 5000, y: 5000 }, 4)).toBeNull();
  });

  it("hits a line near where it is drawn, not anywhere in the box around it", () => {
    expect(hitTest(scene(doc, "p1"), { x: 550, y: 52 }, 4)).toBe("line");
    expect(hitTest(scene(doc, "p1"), { x: 590, y: 10 }, 4)).toBeNull();
  });

  it("hits an arrow and a pen stroke within the tolerance of their line", () => {
    expect(hitTest(scene(doc, "p1"), { x: 100, y: 603 }, 4)).toBe("a");
    expect(hitTest(scene(doc, "p1"), { x: 100, y: 620 }, 4)).toBeNull();
    expect(hitTest(scene(doc, "p1"), { x: 750, y: 3 }, 4)).toBe("pen");
    expect(hitTest(scene(doc, "p1"), { x: 750, y: 30 }, 4)).toBeNull();
  });

  it("takes a section by its frame and its title only, when asked to, so a press inside passes through", () => {
    const made = scene(doc, "p1");
    expect(hitTest(made, { x: 350, y: 350 }, 4)).toBe("sec");
    expect(hitTest(made, { x: 350, y: 350 }, 4, { sectionEdge: true })).toBeNull();
    expect(hitTest(made, { x: 2, y: 350 }, 4, { sectionEdge: true })).toBe("sec");
    expect(hitTest(made, { x: 200, y: -10 }, 4, { sectionEdge: true })).toBe("sec");
    // What the section holds is still hit through it.
    expect(hitTest(made, { x: 60, y: 60 }, 4, { sectionEdge: true })).toBe("s");
  });

  it("looks only at the page it was made for", () => {
    expect(hitTest(scene(doc, "p1"), { x: 2050, y: 2050 }, 4)).toBeNull();
    expect(hitTest(scene(doc, "p2"), { x: 2050, y: 2050 }, 4)).toBe("elsewhere");
    expect(hitTest(scene(doc, "p2"), { x: 150, y: 150 }, 4)).toBeNull();
  });
});

describe("marqueeHits", () => {
  const doc: RawDoc = {
    boards: { "A.html": { x: 1000, y: 0, w: 400, h: 300 } },
    elements: {
      sec: { type: "section", x: 0, y: 0, w: 400, h: 400 },
      s: { type: "sticky", x: 50, y: 50 },
      r: { type: "shape", x: 300, y: 300, w: 50, h: 50 },
      flat: { type: "shape", shape: "line", x: 0, y: 600, w: 200, h: 0 },
    },
    order: ["A.html", "sec", "s", "r", "flat"],
  };

  it("takes what the marquee crosses, artboards among it, in stacking order", () => {
    expect(marqueeHits(scene(doc), { x: 200, y: 200, w: 900, h: 120 })).toEqual(["A.html", "s", "r"]);
  });

  it("takes a section only when it holds the whole of it", () => {
    expect(marqueeHits(scene(doc), { x: 40, y: 40, w: 100, h: 100 })).toEqual(["s"]);
    expect(marqueeHits(scene(doc), { x: -10, y: -10, w: 420, h: 420 })).toEqual(["sec", "s", "r"]);
  });

  it("takes a level line, which has no height to cross", () => {
    expect(marqueeHits(scene(doc), { x: 50, y: 590, w: 20, h: 20 })).toEqual(["flat"]);
  });

  it("takes nothing from an empty stretch of canvas", () => {
    expect(marqueeHits(scene(doc), { x: 5000, y: 5000, w: 10, h: 10 })).toEqual([]);
  });
});

describe("sectionContents and movingSet", () => {
  const doc: RawDoc = {
    boards: { "B.html": { x: 300, y: 300, w: 400, h: 300 } },
    elements: {
      sec: { type: "section", x: 0, y: 0, w: 400, h: 400 },
      inside: { type: "sticky", x: 50, y: 50 },
      straddling: { type: "sticky", x: -20, y: 50 },
      named: { type: "sticky", x: 900, y: 900, parent: "sec" },
      inner: { type: "section", x: 200, y: 200, w: 100, h: 100 },
      nested: { type: "text", x: 210, y: 210, text: "in" },
      adopted: { type: "sticky", x: 2000, y: 0, parent: "inner" },
      link: { type: "arrow", from: { id: "inside" }, to: { id: "named" } },
      apart: { type: "sticky", x: 3000, y: 3000 },
    },
  };

  it("carry what starts inside the section, what names it, and the same for a section within", () => {
    expect(sectionContents(scene(doc), "sec").sort()).toEqual(["B.html", "adopted", "inner", "inside", "named", "nested"]);
  });

  it("leave behind what only overlaps the section from outside, and every arrow", () => {
    const carried = sectionContents(scene(doc), "sec");
    expect(carried).not.toContain("straddling");
    expect(carried).not.toContain("link");
    expect(carried).not.toContain("apart");
  });

  it("do not let a section carry the section that holds it", () => {
    const stacked: RawDoc = { elements: { big: { type: "section", x: 0, y: 0, w: 800, h: 800 }, small: { type: "section", x: 0, y: 0, w: 400, h: 400 } } };
    expect(sectionContents(scene(stacked), "small")).toEqual([]);
    expect(sectionContents(scene(stacked), "big")).toEqual(["small"]);
  });

  it("come to an end when two sections name each other", () => {
    const looped: RawDoc = { elements: { one: { type: "section", x: 0, y: 0, w: 100, h: 100, parent: "two" }, two: { type: "section", x: 500, y: 0, w: 100, h: 100, parent: "one" } } };
    expect(sectionContents(scene(looped), "one")).toEqual(["two"]);
  });

  it("answer nothing for a section that is not there", () => {
    expect(sectionContents(scene(doc), "gone")).toEqual([]);
  });

  it("move the chosen items and what the sections among them carry, each once", () => {
    const moving = movingSet(scene(doc), ["sec", "inside", "apart"]);
    expect([...moving].sort()).toEqual(["B.html", "adopted", "apart", "inner", "inside", "named", "nested", "sec"]);
    expect(movingSet(scene(doc), ["apart"])).toEqual(["apart"]);
  });
});
