// Where things are on the canvas, apart from any drawing of them: an element's box, the route an
// arrow takes between two of them (straight, smooth or in right angles, through its bends, to the
// side it is attached to), and what lies under a point. The canvas, the export's renderer and the
// tests all ask here, so an arrow is hit where it is drawn and exported where it is shown.

import type { Box, CanvasElement, DesignIndex, End, Point, Side } from "./doc";

export type { Box, Point };

export function boxCenter(box: Box): Point {
  return { x: box.x + box.w / 2, y: box.y + box.h / 2 };
}

export function unionBox(boxes: readonly Box[]): Box | null {
  if (!boxes.length) return null;
  let x1 = Infinity;
  let y1 = Infinity;
  let x2 = -Infinity;
  let y2 = -Infinity;
  for (const box of boxes) {
    x1 = Math.min(x1, box.x);
    y1 = Math.min(y1, box.y);
    x2 = Math.max(x2, box.x + box.w);
    y2 = Math.max(y2, box.y + box.h);
  }
  return { x: x1, y: y1, w: x2 - x1, h: y2 - y1 };
}

export function boxesIntersect(a: Box, b: Box): boolean {
  return a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;
}

export function boxContains(outer: Box, inner: Box): boolean {
  return inner.x >= outer.x && inner.y >= outer.y && inner.x + inner.w <= outer.x + outer.w && inner.y + inner.h <= outer.y + outer.h;
}

/** A box from two corners in any order: a marquee, a shape being drawn. */
export function boxFrom(a: Point, b: Point): Box {
  return { x: Math.min(a.x, b.x), y: Math.min(a.y, b.y), w: Math.abs(a.x - b.x), h: Math.abs(a.y - b.y) };
}

/** The middle of one side of a box, where an arrow attached to that side meets it. */
export function sideAnchor(box: Box, side: Side): Point {
  switch (side) {
    case "top": return { x: box.x + box.w / 2, y: box.y };
    case "bottom": return { x: box.x + box.w / 2, y: box.y + box.h };
    case "left": return { x: box.x, y: box.y + box.h / 2 };
    case "right": return { x: box.x + box.w, y: box.y + box.h / 2 };
  }
}

/** The side of `box` that faces `toward`, for an end whose side was not written: decided by which
 *  way the line between the two leaves the box, weighed by the box's own proportions, so a wide card
 *  above another connects bottom to top even when the two are far apart sideways. */
export function facingSide(box: Box, toward: Point): Side {
  const c = boxCenter(box);
  const dx = toward.x - c.x;
  const dy = toward.y - c.y;
  const nx = dx / Math.max(1, box.w);
  const ny = dy / Math.max(1, box.h);
  if (Math.abs(nx) >= Math.abs(ny)) return dx >= 0 ? "right" : "left";
  return dy >= 0 ? "bottom" : "top";
}

/** The side of `box` nearest to a point: where an arrow's end dropped onto an element attaches. */
export function nearestSide(box: Box, point: Point): Side {
  const distances: [Side, number][] = [
    ["top", Math.abs(point.y - box.y)],
    ["bottom", Math.abs(point.y - (box.y + box.h))],
    ["left", Math.abs(point.x - box.x)],
    ["right", Math.abs(point.x - (box.x + box.w))],
  ];
  distances.sort((a, b) => a[1] - b[1]);
  return distances[0][0];
}

const NORMAL: Record<Side, Point> = { top: { x: 0, y: -1 }, bottom: { x: 0, y: 1 }, left: { x: -1, y: 0 }, right: { x: 1, y: 0 } };

const SIDES: readonly Side[] = ["top", "right", "bottom", "left"];

/**
 * The sides two boxes are joined by when an arrow is drawn from one to the other: of the pairs whose
 * sides look at each other, the pair with the shortest way between their middles. The side nearest
 * the pointer was what a drawn arrow took before, and it left arrows going out of the back of a card
 * pressed near its far edge. A point is a box of no size: its side is not used.
 */
export function facingSides(from: Box, to: Box): [Side, Side] {
  let best: { pair: [Side, Side]; cost: number } | null = null;
  for (const a of SIDES) {
    for (const b of SIDES) {
      const start = sideAnchor(from, a);
      const end = sideAnchor(to, b);
      const dx = end.x - start.x;
      const dy = end.y - start.y;
      // A side looks at the other end when the way there leaves it outwards; one that does not costs
      // the way round the box, so it is taken only when nothing looks.
      const out = NORMAL[a].x * dx + NORMAL[a].y * dy >= 0;
      const into = NORMAL[b].x * -dx + NORMAL[b].y * -dy >= 0;
      const cost = Math.hypot(dx, dy) + (out ? 0 : from.w + from.h + 1e6) + (into ? 0 : to.w + to.h + 1e6);
      if (!best || cost < best.cost - 1e-6) best = { pair: [a, b], cost };
    }
  }
  return best ? best.pair : ["right", "left"];
}

function r(n: number): number {
  return Math.round(n * 10) / 10;
}

export type Route = {
  /** The SVG path of the line. */
  d: string;
  /** The line as short straight pieces: what a point is measured against, and the line's bounds. */
  flat: Point[];
  start: Point;
  end: Point;
  startSide: Side | null;
  endSide: Side | null;
  /** The direction the line arrives at each end from, for the head drawn there. */
  startAngle: number;
  endAngle: number;
  /** Halfway along the line, where its label sits. */
  mid: Point;
};

type Resolved = { point: Point; side: Side | null; box: Box | null };

function resolveEnd(end: End, toward: Point | null, boxOf: (id: string) => Box | null): Resolved | null {
  if (!("id" in end)) return { point: { x: end.x, y: end.y }, side: null, box: null };
  const box = boxOf(end.id);
  if (!box) return null;
  const side = end.side ?? facingSide(box, toward ?? boxCenter(box));
  return { point: sideAnchor(box, side), side, box };
}

function endCenter(end: End, boxOf: (id: string) => Box | null): Point | null {
  if (!("id" in end)) return { x: end.x, y: end.y };
  const box = boxOf(end.id);
  return box ? boxCenter(box) : null;
}

function cubicAt(a: Point, c1: Point, c2: Point, b: Point, t: number): Point {
  const u = 1 - t;
  return {
    x: u * u * u * a.x + 3 * u * u * t * c1.x + 3 * u * t * t * c2.x + t * t * t * b.x,
    y: u * u * u * a.y + 3 * u * u * t * c1.y + 3 * u * t * t * c2.y + t * t * t * b.y,
  };
}

function halfway(flat: readonly Point[]): Point {
  let total = 0;
  for (let i = 1; i < flat.length; i += 1) total += Math.hypot(flat[i].x - flat[i - 1].x, flat[i].y - flat[i - 1].y);
  let left = total / 2;
  for (let i = 1; i < flat.length; i += 1) {
    const step = Math.hypot(flat[i].x - flat[i - 1].x, flat[i].y - flat[i - 1].y);
    if (step >= left && step > 0) {
      const t = left / step;
      return { x: flat[i - 1].x + (flat[i].x - flat[i - 1].x) * t, y: flat[i - 1].y + (flat[i].y - flat[i - 1].y) * t };
    }
    left -= step;
  }
  return flat[flat.length - 1] ?? { x: 0, y: 0 };
}

function angle(from: Point, to: Point): number {
  return Math.atan2(to.y - from.y, to.x - from.x);
}

/** The corner points of a line in right angles from `a` (leaving along its side) through the bends
 *  to `b` (arriving along its side). Between two points the line runs across first and then down,
 *  or the other way when the first leaves up or down. */
function elbowPoints(a: Resolved, b: Resolved, bends: readonly Point[]): Point[] {
  const out: Point[] = [a.point];
  const stops = [...bends, b.point];
  let vertical = a.side === "top" || a.side === "bottom";
  let from = a.point;
  stops.forEach((to, index) => {
    const last = index === stops.length - 1;
    const arriveVertical = last && (b.side === "top" || b.side === "bottom");
    const arriveHorizontal = last && (b.side === "left" || b.side === "right");
    if (Math.abs(from.x - to.x) < 0.5 || Math.abs(from.y - to.y) < 0.5) {
      // Already in line: one straight piece.
    } else if ((vertical && arriveVertical) || (!vertical && arriveHorizontal)) {
      // Leaves and arrives the same way: a step in the middle.
      if (vertical) {
        const my = (from.y + to.y) / 2;
        out.push({ x: from.x, y: my }, { x: to.x, y: my });
      } else {
        const mx = (from.x + to.x) / 2;
        out.push({ x: mx, y: from.y }, { x: mx, y: to.y });
      }
    } else if (vertical) out.push({ x: from.x, y: to.y });
    else out.push({ x: to.x, y: from.y });
    out.push(to);
    // Past a bend the line leaves across the way it arrived.
    vertical = Math.abs(out[out.length - 2].x - to.x) >= 0.5;
    from = to;
  });
  return out;
}

function roundedPath(corners: readonly Point[], radius: number): string {
  if (corners.length < 3) return corners.map((point, index) => `${index ? "L" : "M"} ${r(point.x)} ${r(point.y)}`).join(" ");
  let d = `M ${r(corners[0].x)} ${r(corners[0].y)}`;
  for (let i = 1; i < corners.length - 1; i += 1) {
    const before = corners[i - 1];
    const at = corners[i];
    const after = corners[i + 1];
    const inLength = Math.hypot(at.x - before.x, at.y - before.y);
    const outLength = Math.hypot(after.x - at.x, after.y - at.y);
    const cut = Math.min(radius, inLength / 2, outLength / 2);
    if (cut < 0.5) {
      d += ` L ${r(at.x)} ${r(at.y)}`;
      continue;
    }
    const p1 = { x: at.x - ((at.x - before.x) / inLength) * cut, y: at.y - ((at.y - before.y) / inLength) * cut };
    const p2 = { x: at.x + ((after.x - at.x) / outLength) * cut, y: at.y + ((after.y - at.y) / outLength) * cut };
    d += ` L ${r(p1.x)} ${r(p1.y)} Q ${r(at.x)} ${r(at.y)} ${r(p2.x)} ${r(p2.y)}`;
  }
  const last = corners[corners.length - 1];
  return `${d} L ${r(last.x)} ${r(last.y)}`;
}

const SAMPLES = 16;

/**
 * The line an arrow draws, or null when an element it is attached to is not there (the arrow is then
 * not drawn: it has lost an end). An end with no side written takes the side that faces the first
 * bend, or the other end.
 */
export function routeArrow(arrow: Pick<CanvasElement, "from" | "to" | "bends" | "style">, boxOf: (id: string) => Box | null): Route | null {
  if (!arrow.from || !arrow.to) return null;
  const bends = arrow.bends;
  const fromToward = bends[0] ?? endCenter(arrow.to, boxOf);
  const toToward = bends[bends.length - 1] ?? endCenter(arrow.from, boxOf);
  const a = resolveEnd(arrow.from, fromToward, boxOf);
  const b = resolveEnd(arrow.to, toToward, boxOf);
  if (!a || !b) return null;
  const curve = arrow.style.curve;
  let d: string;
  let flat: Point[];
  let startAngle: number;
  let endAngle: number;
  if (curve === "elbow") {
    const corners = elbowPoints(a, b, bends);
    d = roundedPath(corners, 10);
    flat = corners;
    startAngle = angle(corners[1] ?? b.point, a.point);
    endAngle = angle(corners[corners.length - 2] ?? a.point, b.point);
  } else if (curve === "straight") {
    flat = [a.point, ...bends, b.point];
    d = flat.map((point, index) => `${index ? "L" : "M"} ${r(point.x)} ${r(point.y)}`).join(" ");
    startAngle = angle(flat[1], a.point);
    endAngle = angle(flat[flat.length - 2], b.point);
  } else {
    // A smooth line leaves an element straight out of its side; the handles grow with the distance,
    // so a long arrow bends gently and a short one does not loop. Through bends it is a spline whose
    // pieces share their tangent at each bend.
    const through = [a.point, ...bends, b.point];
    const tangents: Point[] = through.map((point, index) => {
      if (index === 0 && a.side) return NORMAL[a.side];
      if (index === through.length - 1 && b.side) return { x: -NORMAL[b.side].x, y: -NORMAL[b.side].y };
      const before = through[Math.max(0, index - 1)];
      const after = through[Math.min(through.length - 1, index + 1)];
      const length = Math.hypot(after.x - before.x, after.y - before.y) || 1;
      return { x: (after.x - before.x) / length, y: (after.y - before.y) / length };
    });
    d = `M ${r(a.point.x)} ${r(a.point.y)}`;
    flat = [a.point];
    let firstHandle = a.point;
    let lastHandle = b.point;
    for (let i = 1; i < through.length; i += 1) {
      const p0 = through[i - 1];
      const p1 = through[i];
      const distance = Math.hypot(p1.x - p0.x, p1.y - p0.y);
      const reach = Math.max(bends.length ? 0 : 40, Math.min(240, distance * 0.45));
      const c1 = { x: p0.x + tangents[i - 1].x * reach, y: p0.y + tangents[i - 1].y * reach };
      const c2 = { x: p1.x - tangents[i].x * reach, y: p1.y - tangents[i].y * reach };
      d += ` C ${r(c1.x)} ${r(c1.y)}, ${r(c2.x)} ${r(c2.y)}, ${r(p1.x)} ${r(p1.y)}`;
      for (let s = 1; s <= SAMPLES; s += 1) flat.push(cubicAt(p0, c1, c2, p1, s / SAMPLES));
      if (i === 1) firstHandle = c1;
      if (i === through.length - 1) lastHandle = c2;
    }
    startAngle = angle(Math.hypot(firstHandle.x - a.point.x, firstHandle.y - a.point.y) > 0.5 ? firstHandle : flat[1], a.point);
    endAngle = angle(Math.hypot(lastHandle.x - b.point.x, lastHandle.y - b.point.y) > 0.5 ? lastHandle : flat[flat.length - 2], b.point);
  }
  return { d, flat, start: a.point, end: b.point, startSide: a.side, endSide: b.side, startAngle, endAngle, mid: halfway(flat) };
}

/** An arrowhead's three points at `tip`, for a line arriving along `angle`. */
export function arrowHead(tip: Point, angle: number, size: number): string {
  const spread = Math.PI / 7;
  const left = { x: tip.x - size * Math.cos(angle - spread), y: tip.y - size * Math.sin(angle - spread) };
  const right = { x: tip.x - size * Math.cos(angle + spread), y: tip.y - size * Math.sin(angle + spread) };
  return `${r(left.x)},${r(left.y)} ${r(tip.x)},${r(tip.y)} ${r(right.x)},${r(right.y)}`;
}

/** A pen stroke's points as a path that runs smoothly through them. */
export function strokePath(points: readonly Point[]): string {
  if (points.length < 2) return "";
  if (points.length === 2) return `M ${r(points[0].x)} ${r(points[0].y)} L ${r(points[1].x)} ${r(points[1].y)}`;
  let d = `M ${r(points[0].x)} ${r(points[0].y)}`;
  for (let i = 1; i < points.length - 1; i += 1) {
    const mx = (points[i].x + points[i + 1].x) / 2;
    const my = (points[i].y + points[i + 1].y) / 2;
    d += ` Q ${r(points[i].x)} ${r(points[i].y)} ${r(mx)} ${r(my)}`;
  }
  const last = points[points.length - 1];
  return `${d} L ${r(last.x)} ${r(last.y)}`;
}

/** A hand-drawn stroke with the points that add nothing left out: any point nearer than `tolerance`
 *  to the line between its kept neighbours goes (Ramer–Douglas–Peucker). A stroke of a second is a
 *  few hundred pointer samples, and most of them lie on the line the hand was already drawing. */
export function simplify(points: readonly Point[], tolerance: number): Point[] {
  if (points.length < 3) return [...points];
  const keep = new Array<boolean>(points.length).fill(false);
  keep[0] = true;
  keep[points.length - 1] = true;
  const stack: [number, number][] = [[0, points.length - 1]];
  while (stack.length) {
    const [first, last] = stack.pop()!;
    let worst = 0;
    let at = -1;
    for (let i = first + 1; i < last; i += 1) {
      const distance = segmentDistance(points[i], points[first], points[last]);
      if (distance > worst) {
        worst = distance;
        at = i;
      }
    }
    if (at >= 0 && worst > tolerance) {
      keep[at] = true;
      stack.push([first, at], [at, last]);
    }
  }
  return points.filter((_, index) => keep[index]);
}

export function segmentDistance(p: Point, a: Point, b: Point): number {
  const dx = b.x - a.x;
  const dy = b.y - a.y;
  const length = dx * dx + dy * dy;
  const t = length ? Math.max(0, Math.min(1, ((p.x - a.x) * dx + (p.y - a.y) * dy) / length)) : 0;
  return Math.hypot(p.x - (a.x + dx * t), p.y - (a.y + dy * t));
}

export function lineDistance(p: Point, line: readonly Point[]): number {
  let best = Infinity;
  for (let i = 1; i < line.length; i += 1) best = Math.min(best, segmentDistance(p, line[i - 1], line[i]));
  return best;
}

function lineBox(line: readonly Point[]): Box | null {
  if (!line.length) return null;
  return unionBox(line.map((point) => ({ x: point.x, y: point.y, w: 0, h: 0 })));
}

/** How big each element is drawn, where its words decide that: a text is as large as its words and
 *  a sticky grows with them. The canvas measures and hands the sizes in; without one, a guess. */
export type Measured = (id: string) => { w: number; h: number } | null;

export type Scene = {
  view: DesignIndex;
  page: string | null;
  boxOf: (id: string) => Box | null;
  routeOf: (id: string) => Route | null;
};

/** A text's box before it has been drawn once: its width, or a guess from its words. */
function guessText(element: CanvasElement): { w: number; h: number } {
  const size = element.style.fontSize;
  const lines = element.text.split("\n");
  const longest = Math.max(1, ...lines.map((line) => line.length));
  const w = element.w || Math.min(1840, longest * size * 0.56);
  const perLine = Math.max(1, Math.floor(w / (size * 0.56)));
  const rows = lines.reduce((sum, line) => sum + Math.max(1, Math.ceil(line.length / perLine)), 0);
  return { w, h: rows * size * 1.25 };
}

/**
 * The geometry of one page of a design: the box of every artboard and element on it (an arrow's and
 * a pen stroke's are their line's bounds) and every arrow's route. `moved` overrides boxes while a
 * drag is under way, so the arrows attached to what is dragged follow it before anything is written.
 */
export function sceneOf(view: DesignIndex, page: string | null, measured: Measured = () => null, moved?: ReadonlyMap<string, Box>): Scene {
  const boards = new Map(view.boards.map((board) => [board.path, board]));
  const elements = new Map(view.elements.map((element) => [element.id, element]));
  const routes = new Map<string, Route | null>();
  const solid = (id: string): Box | null => {
    const override = moved?.get(id);
    if (override) return override;
    const board = boards.get(id);
    if (board) return { x: board.x, y: board.y, w: board.w, h: board.h };
    const element = elements.get(id);
    if (!element || element.type === "arrow") return null;
    if (element.type === "path") {
      const box = lineBox(element.points);
      return box ? { x: element.x + box.x, y: element.y + box.y, w: box.w, h: box.h } : null;
    }
    if (element.type === "text") {
      const size = measured(id) ?? guessText(element);
      return { x: element.x, y: element.y, w: element.w || size.w, h: size.h };
    }
    if (element.type === "sticky") return { x: element.x, y: element.y, w: element.w, h: Math.max(element.h, measured(id)?.h ?? 0) };
    return { x: element.x, y: element.y, w: element.w, h: element.h };
  };
  const routeOf = (id: string): Route | null => {
    if (routes.has(id)) return routes.get(id) ?? null;
    const element = elements.get(id);
    // An arrow attaches to boxes, never to another arrow: that way no route depends on a route.
    const route = element && element.type === "arrow" ? routeArrow(element, solid) : null;
    routes.set(id, route);
    return route;
  };
  const boxOf = (id: string): Box | null => {
    const element = elements.get(id);
    if (element?.type === "arrow") {
      const route = routeOf(id);
      return route ? lineBox(route.flat) : null;
    }
    return solid(id);
  };
  return { view, page, boxOf, routeOf };
}

/** The ids on the scene's page, back to front. */
export function pageItems(scene: Scene): string[] {
  const boards = new Map(scene.view.boards.map((board) => [board.path, board.page]));
  const elements = new Map(scene.view.elements.map((element) => [element.id, element.page]));
  return scene.view.order.filter((id) => (boards.has(id) ? boards.get(id) : elements.get(id)) === scene.page);
}

/**
 * The element under a point, the one drawn on top first; null over none. A line (an arrow, a pen
 * stroke, a shape that is a line) is hit within `tolerance` of it; anything else inside its box.
 * A section is hit on its frame and its title only when `sectionEdge` is set, so a press inside one
 * reaches what it holds. Artboards are not looked for here: their pages take the pointer themselves.
 */
export function hitTest(scene: Scene, point: Point, tolerance: number, options: { sectionEdge?: boolean } = {}): string | null {
  const elements = new Map(scene.view.elements.map((element) => [element.id, element]));
  const ids = pageItems(scene);
  for (let i = ids.length - 1; i >= 0; i -= 1) {
    const element = elements.get(ids[i]);
    if (!element) continue;
    if (element.type === "arrow") {
      const route = scene.routeOf(element.id);
      if (route && lineDistance(point, route.flat) <= tolerance + element.style.strokeWidth / 2) return element.id;
      continue;
    }
    const box = scene.boxOf(element.id);
    if (!box) continue;
    if (element.type === "path") {
      const moved = { x: point.x - element.x, y: point.y - element.y };
      if (lineDistance(moved, element.points) <= tolerance + element.style.strokeWidth / 2) return element.id;
      continue;
    }
    if (element.type === "shape" && element.shape === "line") {
      if (segmentDistance(point, { x: box.x, y: box.y }, { x: box.x + box.w, y: box.y + box.h }) <= tolerance + element.style.strokeWidth / 2) return element.id;
      continue;
    }
    const inside = point.x >= box.x && point.x <= box.x + box.w && point.y >= box.y && point.y <= box.y + box.h;
    if (element.type === "section" && options.sectionEdge) {
      const title = point.x >= box.x && point.x <= box.x + box.w && point.y >= box.y - 28 && point.y < box.y;
      const edge = inside && (point.x - box.x <= tolerance || box.x + box.w - point.x <= tolerance || point.y - box.y <= tolerance || box.y + box.h - point.y <= tolerance);
      if (title || edge) return element.id;
      continue;
    }
    if (inside) return element.id;
  }
  return null;
}

/** Everything of the page a marquee touches: artboards and elements whose box it crosses. A section
 *  counts only when the marquee holds it whole, or sweeping across its inside would always take it. */
export function marqueeHits(scene: Scene, marquee: Box): string[] {
  const elements = new Map(scene.view.elements.map((element) => [element.id, element]));
  return pageItems(scene).filter((id) => {
    const box = scene.boxOf(id);
    if (!box) return false;
    const element = elements.get(id);
    if (element?.type === "section") return boxContains(marquee, box);
    return boxesIntersect(marquee, { ...box, w: Math.max(box.w, 1), h: Math.max(box.h, 1) });
  });
}

/** What a section carries when it moves: the elements that name it as their parent, and those whose
 *  top-left corner lies inside it; through a section inside a section, theirs too. */
export function sectionContents(scene: Scene, sectionId: string, seen = new Set<string>()): string[] {
  const section = scene.boxOf(sectionId);
  if (!section || seen.has(sectionId)) return [];
  seen.add(sectionId);
  const out: string[] = [];
  const boards = new Set(scene.view.boards.map((board) => board.path));
  const elements = new Map(scene.view.elements.map((element) => [element.id, element]));
  for (const id of pageItems(scene)) {
    if (id === sectionId || seen.has(id)) continue;
    const element = elements.get(id);
    if (element?.type === "arrow") continue;
    const box = scene.boxOf(id);
    if (!box) continue;
    const named = element?.parent === sectionId;
    const inside = box.x >= section.x && box.x <= section.x + section.w && box.y >= section.y && box.y <= section.y + section.h;
    // A section does not carry a section that holds it.
    if (element?.type === "section" && boxContains(box, section)) continue;
    if (!named && !inside) continue;
    out.push(id);
    if (element?.type === "section") out.push(...sectionContents(scene, id, seen));
    else if (!boards.has(id)) seen.add(id);
  }
  return [...new Set(out)];
}

/** What moves when `ids` are dragged: they, and everything the sections among them carry. */
export function movingSet(scene: Scene, ids: Iterable<string>): string[] {
  const elements = new Map(scene.view.elements.map((element) => [element.id, element]));
  const out = new Set<string>();
  for (const id of ids) {
    out.add(id);
    if (elements.get(id)?.type === "section") for (const inner of sectionContents(scene, id)) out.add(inner);
  }
  return [...out];
}
