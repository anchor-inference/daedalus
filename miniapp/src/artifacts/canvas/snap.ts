// Snapping: what a box being dragged or resized lines up with. Its edges and its middle are held to
// the edges and middles of the boxes around it when they come within a few pixels, and to the place
// that leaves the same gap as two of its neighbours already have between them. The answer is the
// nudge that makes it so and the guides to draw for it. Pure arithmetic: the canvas hands in boxes
// and a distance, and draws what comes back.

import type { Box } from "./doc";

/** A guide line. `axis: "x"` is a vertical line at x = `at`, drawn from y = `from` to y = `to`. */
export type Guide = { axis: "x" | "y"; at: number; from: number; to: number };

/** Equal gaps found along one axis: each gap is drawn with its size. `axis: "x"` gaps lie side by
 *  side; a gap runs from `from` to `to` along the axis, drawn at `at` across it. */
export type Spacing = { axis: "x" | "y"; gap: number; gaps: { from: number; to: number; at: number }[] };

export type Snap = { dx: number; dy: number; guides: Guide[]; spacing: Spacing[] };

export const NO_SNAP: Snap = { dx: 0, dy: 0, guides: [], spacing: [] };

type Axis = "x" | "y";

function lo(box: Box, axis: Axis): number { return axis === "x" ? box.x : box.y; }
function size(box: Box, axis: Axis): number { return axis === "x" ? box.w : box.h; }
function hi(box: Box, axis: Axis): number { return lo(box, axis) + size(box, axis); }
function mid(box: Box, axis: Axis): number { return lo(box, axis) + size(box, axis) / 2; }
function other(axis: Axis): Axis { return axis === "x" ? "y" : "x"; }

function overlaps(a: Box, b: Box, axis: Axis): boolean {
  return lo(a, axis) < hi(b, axis) && lo(b, axis) < hi(a, axis);
}

function shifted(box: Box, dx: number, dy: number): Box {
  return { x: box.x + dx, y: box.y + dy, w: box.w, h: box.h };
}

/** The nudge along one axis that brings one of `lines` of the moving box onto a line of another
 *  box, the smallest there is within `threshold`; null when none is that near. */
function edgeDelta(lines: readonly number[], others: readonly Box[], axis: Axis, threshold: number): number | null {
  let best: number | null = null;
  for (const box of others) {
    for (const target of [lo(box, axis), mid(box, axis), hi(box, axis)]) {
      for (const line of lines) {
        const delta = target - line;
        if (Math.abs(delta) <= threshold && (best === null || Math.abs(delta) < Math.abs(best))) best = delta;
      }
    }
  }
  return best;
}

const EPSILON = 0.01;

/** The guides for the lines of `box` that lie on a line of another box: one guide to a line, spanning
 *  the moving box and every box that shares it. */
function guidesFor(box: Box, lines: readonly number[], others: readonly Box[], axis: Axis): Guide[] {
  const across = other(axis);
  const out: Guide[] = [];
  for (const line of lines) {
    let from = lo(box, across);
    let to = hi(box, across);
    let found = false;
    for (const candidate of others) {
      if (![lo(candidate, axis), mid(candidate, axis), hi(candidate, axis)].some((target) => Math.abs(target - line) < EPSILON)) continue;
      found = true;
      from = Math.min(from, lo(candidate, across));
      to = Math.max(to, hi(candidate, across));
    }
    if (found && !out.some((guide) => Math.abs(guide.at - line) < EPSILON)) out.push({ axis, at: line, from, to });
  }
  return out;
}

type GapFit = { delta: number; spacing: Spacing };

/**
 * Where the moving box would leave equal gaps along `axis` with the boxes in its row (those that
 * overlap it across the axis): past the last of two neighbours by the gap between them, before the
 * first by the same, or in the middle between two. The nearest such place within `threshold`.
 */
function gapFit(box: Box, others: readonly Box[], axis: Axis, threshold: number): GapFit | null {
  const across = other(axis);
  const row = others.filter((candidate) => overlaps(candidate, box, across)).sort((a, b) => lo(a, axis) - lo(b, axis));
  const at = (boxes: Box[]) => {
    const from = Math.max(...boxes.map((item) => lo(item, across)));
    const to = Math.min(...boxes.map((item) => hi(item, across)));
    return to > from ? (from + to) / 2 : mid(box, across);
  };
  let best: GapFit | null = null;
  const offer = (delta: number, gap: number, gaps: [number, number][], among: Box[]) => {
    if (gap <= 0 || Math.abs(delta) > threshold || (best && Math.abs(best.delta) <= Math.abs(delta))) return;
    const line = at(among);
    best = { delta, spacing: { axis, gap, gaps: gaps.map(([from, to]) => ({ from, to, at: line })) } };
  };
  for (let i = 0; i + 1 < row.length; i += 1) {
    const a = row[i];
    const b = row[i + 1];
    const gap = lo(b, axis) - hi(a, axis);
    if (gap <= 0) continue;
    // After b, the same gap away.
    const after = hi(b, axis) + gap;
    offer(after - lo(box, axis), gap, [[hi(a, axis), lo(b, axis)], [hi(b, axis), after]], [a, b, box]);
    // Before a.
    const before = lo(a, axis) - gap;
    offer(before - hi(box, axis), gap, [[before, lo(a, axis)], [hi(a, axis), lo(b, axis)]], [a, b, box]);
    // Between the two, when it fits.
    const room = gap - size(box, axis);
    if (room > 0) {
      const start = hi(a, axis) + room / 2;
      offer(start - lo(box, axis), room / 2, [[hi(a, axis), start], [start + size(box, axis), lo(b, axis)]], [a, b, box]);
    }
  }
  return best;
}

/**
 * The nudge that lines a box being moved up with the boxes around it. An edge or a middle that meets
 * another's wins over an equal gap unless the gap is the nearer of the two; each axis is settled on
 * its own. `threshold` is in the boxes' units, so the caller divides its pixels by the zoom.
 */
export function snapMove(box: Box, others: readonly Box[], threshold: number): Snap {
  const result: Snap = { dx: 0, dy: 0, guides: [], spacing: [] };
  const fits: Partial<Record<Axis, GapFit | null>> = {};
  for (const axis of ["x", "y"] as const) {
    const edge = edgeDelta([lo(box, axis), mid(box, axis), hi(box, axis)], others, axis, threshold);
    const gap = gapFit(box, others, axis, threshold);
    const useGap = gap !== null && (edge === null || Math.abs(gap.delta) < Math.abs(edge));
    const delta = useGap ? gap.delta : edge ?? 0;
    if (axis === "x") result.dx = delta;
    else result.dy = delta;
    fits[axis] = useGap ? gap : null;
  }
  const placed = shifted(box, result.dx, result.dy);
  for (const axis of ["x", "y"] as const) {
    result.guides.push(...guidesFor(placed, [lo(placed, axis), mid(placed, axis), hi(placed, axis)], others, axis));
    // The gaps are found again for the box where it came to rest: the other axis's nudge may have
    // moved the line they are drawn on.
    const fit = fits[axis] ? gapFit(placed, others, axis, EPSILON) : null;
    if (fit) result.spacing.push(fit.spacing);
  }
  return result;
}

export type Handle = "n" | "s" | "e" | "w" | "ne" | "nw" | "se" | "sw";

/** The box a handle drag makes of `origin`: the dragged edges follow the pointer, the others stay;
 *  no side shrinks below `min`. With `ratio` the box keeps its proportions, measured from the
 *  corner or edge opposite the handle. */
export function resizeBox(origin: Box, handle: Handle, dx: number, dy: number, min: number, ratio = false): Box {
  let { x, y, w, h } = origin;
  const west = handle.includes("w");
  const east = handle.includes("e");
  const north = handle.includes("n");
  const south = handle.includes("s");
  if (east) w = origin.w + dx;
  if (west) w = origin.w - dx;
  if (south) h = origin.h + dy;
  if (north) h = origin.h - dy;
  if (ratio && origin.w > 0 && origin.h > 0) {
    const aspect = origin.w / origin.h;
    if ((east || west) && (north || south)) {
      // A corner: the side that moved further, as a share of its length, decides.
      if (Math.abs(w / origin.w - 1) >= Math.abs(h / origin.h - 1)) h = w / aspect;
      else w = h * aspect;
    } else if (east || west) h = w / aspect;
    else w = h * aspect;
  }
  w = Math.max(min, w);
  h = Math.max(min, h);
  if (ratio && origin.w > 0 && origin.h > 0) {
    const aspect = origin.w / origin.h;
    if (w / aspect < min) w = min * aspect;
    h = w / aspect;
  }
  if (west) x = origin.x + origin.w - w;
  else if (!east) x = origin.x + (origin.w - w) / 2;
  if (north) y = origin.y + origin.h - h;
  else if (!south) y = origin.y + (origin.h - h) / 2;
  // An edge handle of a free resize leaves the other axis where it was.
  if (!ratio) {
    if (!east && !west) { x = origin.x; w = origin.w; }
    if (!north && !south) { y = origin.y; h = origin.h; }
  }
  return { x, y, w, h };
}

/** A box being resized, with the edges its handle moves held to the lines of the boxes around it. */
export function snapResize(box: Box, handle: Handle, others: readonly Box[], threshold: number, min: number): { box: Box; guides: Guide[] } {
  let { x, y, w, h } = box;
  const dx = handle.includes("e") ? edgeDelta([x + w], others, "x", threshold) : handle.includes("w") ? edgeDelta([x], others, "x", threshold) : null;
  const dy = handle.includes("s") ? edgeDelta([y + h], others, "y", threshold) : handle.includes("n") ? edgeDelta([y], others, "y", threshold) : null;
  if (dx !== null) {
    if (handle.includes("e") && w + dx >= min) w += dx;
    else if (handle.includes("w") && w - dx >= min) { x += dx; w -= dx; }
  }
  if (dy !== null) {
    if (handle.includes("s") && h + dy >= min) h += dy;
    else if (handle.includes("n") && h - dy >= min) { y += dy; h -= dy; }
  }
  const placed = { x, y, w, h };
  const guides = [
    ...guidesFor(placed, handle.includes("e") ? [x + w] : handle.includes("w") ? [x] : [], others, "x"),
    ...guidesFor(placed, handle.includes("s") ? [y + h] : handle.includes("n") ? [y] : [], others, "y"),
  ];
  return { box: placed, guides };
}

/** The nearest line of a grid of `step`. */
export function snapToGrid(value: number, step: number): number {
  return step > 0 ? Math.round(value / step) * step : value;
}

/** A drag held to one axis: the one it has gone further along. */
export function lockAxis(dx: number, dy: number): { dx: number; dy: number } {
  return Math.abs(dx) >= Math.abs(dy) ? { dx, dy: 0 } : { dx: 0, dy };
}

// -- aligning and distributing ----------------------------------------------------------------------

export type Alignment = "left" | "center" | "right" | "top" | "middle" | "bottom";
export type Placed = { id: string; box: Box };

/** Where each box goes when the chosen ones are aligned: to the edge (or the middle) of the box
 *  around them all. Only what moves is answered. */
export function alignBoxes(items: readonly Placed[], how: Alignment): { id: string; x: number; y: number }[] {
  if (items.length < 2) return [];
  const x1 = Math.min(...items.map((item) => item.box.x));
  const x2 = Math.max(...items.map((item) => item.box.x + item.box.w));
  const y1 = Math.min(...items.map((item) => item.box.y));
  const y2 = Math.max(...items.map((item) => item.box.y + item.box.h));
  const out: { id: string; x: number; y: number }[] = [];
  for (const { id, box } of items) {
    let { x, y } = box;
    if (how === "left") x = x1;
    else if (how === "right") x = x2 - box.w;
    else if (how === "center") x = (x1 + x2) / 2 - box.w / 2;
    else if (how === "top") y = y1;
    else if (how === "bottom") y = y2 - box.h;
    else y = (y1 + y2) / 2 - box.h / 2;
    if (Math.abs(x - box.x) > EPSILON || Math.abs(y - box.y) > EPSILON) out.push({ id, x, y });
  }
  return out;
}

/** Where each box goes when three or more are spread out along an axis: the first and the last stay
 *  and the gaps between the rest are made equal. */
export function distributeBoxes(items: readonly Placed[], axis: Axis): { id: string; x: number; y: number }[] {
  if (items.length < 3) return [];
  const sorted = [...items].sort((a, b) => lo(a.box, axis) - lo(b.box, axis));
  const first = sorted[0].box;
  const last = sorted[sorted.length - 1].box;
  const taken = sorted.reduce((sum, item) => sum + size(item.box, axis), 0);
  const gap = (hi(last, axis) - lo(first, axis) - taken) / (sorted.length - 1);
  const out: { id: string; x: number; y: number }[] = [];
  let at = lo(first, axis);
  for (const { id, box } of sorted) {
    const x = axis === "x" ? at : box.x;
    const y = axis === "y" ? at : box.y;
    if (Math.abs(x - box.x) > EPSILON || Math.abs(y - box.y) > EPSILON) out.push({ id, x, y });
    at += size(box, axis) + gap;
  }
  return out;
}
