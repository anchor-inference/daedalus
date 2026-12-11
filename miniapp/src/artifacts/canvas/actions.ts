// What the operator does on the canvas, as the operations it comes to: a drag, a resize, a removal,
// a copy, an alignment. Each is worked out from the document and the page's geometry alone, so the
// canvas only has to say what was done to which items, and a test can ask the same without a pointer.

import { newId, type Box, type DesignIndex, type Point, type Raw, type RawDoc } from "./doc";
import { movingSet, type Scene } from "./geometry";
import { arrowsOn, fullOrder, type CanvasOp } from "./ops";
import { alignBoxes, distributeBoxes, type Alignment } from "./snap";

function record(value: unknown): Raw {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as Raw) : {};
}

/** A coordinate as it is written: to a hundredth, so a snap to a neighbour's fractional edge is kept
 *  and a drag does not write fifteen digits. */
export function tidy(n: number): number {
  return Math.round(n * 100) / 100;
}

function isBoard(doc: RawDoc, id: string): boolean {
  return id in record(doc.boards);
}

function shiftedEnd(end: unknown, dx: number, dy: number): Raw | null {
  const entry = record(end);
  if (typeof entry.id === "string") return null;
  if (typeof entry.x !== "number" || typeof entry.y !== "number") return null;
  return { ...entry, x: tidy(entry.x + dx), y: tidy(entry.y + dy) };
}

function shiftedBends(value: unknown, dx: number, dy: number): unknown[] | null {
  if (!Array.isArray(value) || !value.length) return null;
  return value.map((point) => (Array.isArray(point) && typeof point[0] === "number" && typeof point[1] === "number" ? [tidy(point[0] + dx), tidy(point[1] + dy)] : point));
}

/**
 * The operations of a move of `ids` by a distance: every box among them, and what the sections among
 * them carry, goes by it. An arrow chosen itself takes its loose ends and its bends along; an arrow
 * that was not chosen but is attached at both ends to things that move keeps its shape by taking its
 * bends along too. An end attached to something follows that thing without anything being written.
 */
export function moveOps(doc: RawDoc, scene: Scene, ids: readonly string[], dx: number, dy: number): CanvasOp[] {
  if (!dx && !dy) return [];
  const moving = new Set(movingSet(scene, ids));
  const elements = record(doc.elements);
  const boards = record(doc.boards);
  const ops: CanvasOp[] = [];
  for (const id of moving) {
    if (id in boards) {
      const board = record(boards[id]);
      ops.push({ kind: "board", path: id, patch: { x: tidy(Number(board.x ?? 0) + dx), y: tidy(Number(board.y ?? 0) + dy) } });
      continue;
    }
    const element = record(elements[id]);
    if (element.type === "arrow") {
      const patch: Raw = {};
      const from = shiftedEnd(element.from, dx, dy);
      const to = shiftedEnd(element.to, dx, dy);
      const bends = shiftedBends(element.bends, dx, dy);
      if (from) patch.from = from;
      if (to) patch.to = to;
      if (bends) patch.bends = bends;
      if (Object.keys(patch).length) ops.push({ kind: "update", id, patch });
    } else if (element.type) {
      ops.push({ kind: "update", id, patch: { x: tidy(Number(element.x ?? 0) + dx), y: tidy(Number(element.y ?? 0) + dy) } });
    }
  }
  for (const [id, value] of Object.entries(elements)) {
    const element = record(value);
    if (element.type !== "arrow" || moving.has(id)) continue;
    const from = record(element.from).id;
    const to = record(element.to).id;
    if (typeof from !== "string" || typeof to !== "string" || !moving.has(from) || !moving.has(to)) continue;
    const bends = shiftedBends(element.bends, dx, dy);
    if (bends) ops.push({ kind: "update", id, patch: { bends } });
  }
  return ops;
}

/** The operation that gives one item a new box. A text keeps only a width (its height is its words');
 *  an artboard's size is whole pixels within what the format takes. */
export function boxOps(doc: RawDoc, id: string, box: Box): CanvasOp[] {
  if (isBoard(doc, id)) {
    return [{ kind: "board", path: id, patch: { x: tidy(box.x), y: tidy(box.y), w: Math.min(8000, Math.max(40, Math.round(box.w))), h: Math.min(8000, Math.max(40, Math.round(box.h))) } }];
  }
  const element = record(record(doc.elements)[id]);
  if (!element.type || element.type === "arrow" || element.type === "path") return [];
  if (element.type === "text") return [{ kind: "update", id, patch: { x: tidy(box.x), y: tidy(box.y), w: tidy(box.w) } }];
  return [{ kind: "update", id, patch: { x: tidy(box.x), y: tidy(box.y), w: tidy(box.w), h: tidy(box.h) } }];
}

/** The removal of `ids`: the elements, the artboards, and every arrow attached to one of them, which
 *  would otherwise be left pointing at nothing. */
export function removeOps(doc: RawDoc, ids: readonly string[]): CanvasOp[] {
  const gone = new Set(ids);
  const ops: CanvasOp[] = arrowsOn(doc, gone).map((id) => ({ kind: "remove", id }));
  for (const id of ids) {
    if (isBoard(doc, id)) ops.push({ kind: "remove-board", path: id });
    else if (id in record(doc.elements)) ops.push({ kind: "remove", id });
  }
  return ops;
}

/** Elements as they are kept to be pasted: their entries, in stacking order. Artboards are not
 *  copied here: an artboard is a file, and copying one is a write of its own. */
export type Clip = { kind: "daedalus-canvas"; elements: [string, Raw][] };

export function clipOf(doc: RawDoc, ids: readonly string[]): Clip {
  const elements = record(doc.elements);
  const wanted = new Set(ids);
  return { kind: "daedalus-canvas", elements: fullOrder(doc).filter((id) => wanted.has(id) && id in elements).map((id) => [id, elements[id] as Raw]) };
}

export function readClip(text: string): Clip | null {
  try {
    const parsed = JSON.parse(text) as Clip;
    if (!parsed || parsed.kind !== "daedalus-canvas" || !Array.isArray(parsed.elements)) return null;
    // The clipboard's text is anyone's to write. Every entry has to be an id and an element, or the
    // paste that walks them as pairs throws in the middle of the operator's keystroke.
    const pairs = parsed.elements.every((entry: unknown) => Array.isArray(entry) && typeof entry[0] === "string" && !!entry[1] && typeof entry[1] === "object" && !Array.isArray(entry[1]));
    return pairs ? parsed : null;
  } catch {
    return null;
  }
}

/**
 * The operations that put a clip's elements on the canvas, moved by `offset`, on `page`, on top,
 * under new ids. An arrow between two pasted elements joins the copies; one whose other end stayed
 * behind stays attached to the original.
 */
export function pasteOps(doc: RawDoc, clip: Clip, offset: Point, page: string | null): { ops: CanvasOp[]; ids: string[] } {
  const taken = new Set([...Object.keys(record(doc.elements)), ...Object.keys(record(doc.boards))]);
  const renamed = new Map<string, string>();
  for (const [id] of clip.elements) {
    const fresh = newId((candidate) => taken.has(candidate));
    taken.add(fresh);
    renamed.set(id, fresh);
  }
  const ops: CanvasOp[] = [];
  for (const [id, raw] of clip.elements) {
    const element: Raw = { ...raw };
    if (page) element.page = page;
    else delete element.page;
    if (element.type === "arrow") {
      for (const key of ["from", "to"] as const) {
        const end = record(element[key]);
        if (typeof end.id === "string") element[key] = renamed.has(end.id) ? { ...end, id: renamed.get(end.id) } : end;
        else element[key] = shiftedEnd(end, offset.x, offset.y) ?? end;
      }
      const bends = shiftedBends(element.bends, offset.x, offset.y);
      if (bends) element.bends = bends;
    } else {
      element.x = tidy(Number(element.x ?? 0) + offset.x);
      element.y = tidy(Number(element.y ?? 0) + offset.y);
      if (typeof element.parent === "string") {
        if (renamed.has(element.parent)) element.parent = renamed.get(element.parent);
        else delete element.parent;
      }
    }
    ops.push({ kind: "add", id: renamed.get(id)!, element });
  }
  return { ops, ids: [...renamed.values()] };
}

function placeOps(doc: RawDoc, scene: Scene, places: readonly { id: string; x: number; y: number }[]): CanvasOp[] {
  const ops: CanvasOp[] = [];
  for (const place of places) {
    const box = scene.boxOf(place.id);
    if (!box) continue;
    ops.push(...moveOps(doc, scene, [place.id], place.x - box.x, place.y - box.y));
  }
  return ops;
}

function boxed(view: DesignIndex, scene: Scene, ids: readonly string[]): { id: string; box: Box }[] {
  const arrows = new Set(view.elements.filter((element) => element.type === "arrow").map((element) => element.id));
  return ids.flatMap((id) => {
    const box = arrows.has(id) ? null : scene.boxOf(id);
    return box ? [{ id, box }] : [];
  });
}

/** The chosen items lined up on one edge or middle of the box around them all. Arrows are left
 *  where their ends put them. */
export function alignOps(doc: RawDoc, view: DesignIndex, scene: Scene, ids: readonly string[], how: Alignment): CanvasOp[] {
  return placeOps(doc, scene, alignBoxes(boxed(view, scene, ids), how));
}

/** The chosen items spread out with equal gaps between them along one axis. */
export function distributeOps(doc: RawDoc, view: DesignIndex, scene: Scene, ids: readonly string[], axis: "x" | "y"): CanvasOp[] {
  return placeOps(doc, scene, distributeBoxes(boxed(view, scene, ids), axis));
}
