// The split view as data: which chats stand side by side in the conversation's place, how they are
// arranged, and which one has the keyboard. Pure, so the drop rules and their edge cases (a column
// that empties, a chat dropped onto its own pane, a full grid) are tested without a browser.
//
// The arrangement is columns of panes: at most three columns side by side, each holding one pane or
// two stacked. That is the 3 × 2 grid, and it holds every shape a window snap gives: halves, thirds,
// quarters, sixths, a tall pane beside two short ones. A wide pane over two narrow ones is not one of
// them. The preview of a drag is computed by applying the drop and measuring the result, so the shape
// it shows is always the shape the drop gives, never one the grid cannot draw.
//
// The drop rule, the same on every pane: the band along a pane's edge splits that pane on that side
// (a new column beside it, or a new pane above or below it in its column), and the middle replaces
// the pane's chat with the dropped one. A split the grid has no room for (a fourth column, a third
// pane in a column) is not offered: that edge band replaces too, and the preview says so by covering
// the whole pane. A chat already in the grid is moved rather than shown twice, and dropped on the
// middle of another pane it trades places with it.

export const MAX_COLUMNS = 3;
export const MAX_ROWS = 2;
export const MAX_PANES = MAX_COLUMNS * MAX_ROWS;
/** No column narrower, and no pane shorter, than this share of the grid: below it a pane's header no
 *  longer holds its title and buttons, and a gutter dragged to the very edge could not be found again. */
export const MIN_SHARE = 0.15;
/** How far in from a pane's edge, as a share of the pane's own width or height, a drop splits the pane
 *  instead of replacing its chat. Wide enough to hit without aiming, and the middle stays the larger part. */
export const EDGE_BAND = 0.28;

export type SplitColumn = {
  /** One chat, or two stacked top to bottom. */
  panes: string[];
  /** The column's share of the grid's width; the shares of all columns add up to one. */
  width: number;
  /** The top pane's share of the column's height while it holds two. */
  split: number;
};

export type SplitLayout = {
  columns: SplitColumn[];
  /** The pane the address is about: it has the keyboard, the side panel and the composer's focus. */
  focus: string;
  /** A pane drawn over the whole grid for a while, the others kept where they were, or null. */
  zoom: string | null;
};

export type Side = "left" | "right" | "top" | "bottom";
export type DropZone = { target: string; side: Side | "center" };
/** A place in the grid as shares of its width and height, from its top left corner. */
export type Rect = { x: number; y: number; w: number; h: number };

export function single(id: string): SplitLayout {
  return { columns: [{ panes: [id], width: 1, split: 0.5 }], focus: id, zoom: null };
}

export function paneIds(layout: SplitLayout | null): string[] {
  return layout ? layout.columns.flatMap((column) => column.panes) : [];
}

export function hasPane(layout: SplitLayout | null, id: string): boolean {
  return paneIds(layout).includes(id);
}

function locate(layout: SplitLayout, id: string): { column: number; row: number } | null {
  for (let column = 0; column < layout.columns.length; column++) {
    const row = layout.columns[column].panes.indexOf(id);
    if (row >= 0) return { column, row };
  }
  return null;
}

function copy(layout: SplitLayout): SplitLayout {
  return { ...layout, columns: layout.columns.map((column) => ({ ...column, panes: [...column.panes] })) };
}

/** Where each pane stands, by its chat. A zoom is the view's to draw and is not applied here: the
 *  arrangement under it is what a drop and a gutter work on. */
export function rects(layout: SplitLayout): Map<string, Rect> {
  const out = new Map<string, Rect>();
  let x = 0;
  for (const column of layout.columns) {
    const [top, bottom] = column.panes;
    if (bottom === undefined) out.set(top, { x, y: 0, w: column.width, h: 1 });
    else {
      out.set(top, { x, y: 0, w: column.width, h: column.split });
      out.set(bottom, { x, y: column.split, w: column.width, h: 1 - column.split });
    }
    x += column.width;
  }
  return out;
}

/** The columns' edges from the left: 0, then where each column ends, the last at 1. */
export function columnEdges(layout: SplitLayout): number[] {
  const edges = [0];
  for (const column of layout.columns) edges.push(edges[edges.length - 1] + column.width);
  edges[edges.length - 1] = 1;
  return edges;
}

function evenWidths(columns: SplitColumn[]): SplitColumn[] {
  return columns.map((column) => ({ ...column, width: 1 / columns.length }));
}

/** Shares brought back to a sum of one. Shares that would leave a column under the minimum are dealt
 *  out evenly instead: the operator's drag is kept where it fits, and a column too thin to use is not. */
function rescaled(columns: SplitColumn[]): SplitColumn[] {
  const sum = columns.reduce((total, column) => total + column.width, 0);
  if (!(sum > 0)) return evenWidths(columns);
  const next = columns.map((column) => ({ ...column, width: column.width / sum }));
  return next.some((column) => column.width < MIN_SHARE - 1e-9) ? evenWidths(next) : next;
}

/**
 * The grid without one chat's pane. A column left empty is dropped and its room goes to the others in
 * proportion; the focus passes to the pane that grows into the room (the other pane of its column, or
 * the column to its left, or to its right when it was the first). Null when it was the last pane.
 */
export function without(layout: SplitLayout, id: string): SplitLayout | null {
  const at = locate(layout, id);
  if (!at) return layout;
  const next = copy(layout);
  const column = next.columns[at.column];
  column.panes.splice(at.row, 1);
  let heir: string | undefined = column.panes[0];
  if (!column.panes.length) {
    next.columns.splice(at.column, 1);
    if (!next.columns.length) return null;
    next.columns = rescaled(next.columns);
    heir = next.columns[Math.max(0, at.column - 1)].panes[0];
  }
  if (next.focus === id) next.focus = heir;
  if (next.zoom === id) next.zoom = null;
  return next;
}

/** One chat in another's pane; the focus and the zoom go with the pane. */
function replaced(layout: SplitLayout, previous: string, id: string): SplitLayout {
  const next = copy(layout);
  for (const column of next.columns) column.panes = column.panes.map((pane) => (pane === previous ? id : pane));
  if (next.focus === previous) next.focus = id;
  if (next.zoom === previous) next.zoom = id;
  return next;
}

/** The pane the point is over, the zoom ignored (a drag draws the grid unzoomed). */
export function paneAt(layout: SplitLayout, x: number, y: number): string | null {
  for (const [id, r] of rects(layout)) {
    if (x >= r.x && x <= r.x + r.w && y >= r.y && y <= r.y + r.h) return id;
  }
  return null;
}

/**
 * What letting go of `dragged` at the point (shares of the grid's width and height) would do: which
 * pane it lands on and on which of its sides, or null where a drop changes nothing (a chat over its
 * own pane). The split a side would make must fit the grid once the chat has left its old place;
 * where it does not, the side is skipped for the next nearest one, and with none left the drop is a
 * replacement.
 */
export function zoneAt(layout: SplitLayout, x: number, y: number, dragged: string): DropZone | null {
  const target = paneAt(layout, x, y);
  if (!target || target === dragged) return null;
  const r = rects(layout).get(target)!;
  const after = hasPane(layout, dragged) ? without(layout, dragged)! : layout;
  const columnRoom = after.columns.length < MAX_COLUMNS;
  const rowRoom = after.columns[locate(after, target)!.column].panes.length < MAX_ROWS;
  const near: [number, Side][] = [
    [(x - r.x) / r.w, "left"],
    [(r.x + r.w - x) / r.w, "right"],
    [(y - r.y) / r.h, "top"],
    [(r.y + r.h - y) / r.h, "bottom"],
  ];
  const side = near
    .filter(([distance, which]) => distance < EDGE_BAND && (which === "left" || which === "right" ? columnRoom : rowRoom))
    .sort((a, b) => a[0] - b[0])[0]?.[1];
  return { target, side: side ?? "center" };
}

/** The grid after `id` is dropped on the zone. The dropped chat has the focus, and a zoom is lifted:
 *  the operator has just arranged the grid and wants to see it. */
export function drop(layout: SplitLayout, id: string, zone: DropZone): SplitLayout {
  const { target, side } = zone;
  if (target === id || !hasPane(layout, target)) return layout;
  const moving = hasPane(layout, id);
  if (side === "center") {
    const next = moving ? swapped(layout, id, target) : replaced(layout, target, id);
    return { ...next, focus: id, zoom: null };
  }
  const base = moving ? without(layout, id)! : layout;
  const next = copy(base);
  const at = locate(next, target)!;
  if (side === "left" || side === "right") {
    if (next.columns.length >= MAX_COLUMNS) return drop(layout, id, { target, side: "center" });
    // The new column takes an even share and the others keep their proportions in the rest.
    const share = 1 / (next.columns.length + 1);
    const kept = next.columns.map((column) => ({ ...column, width: column.width * (1 - share) }));
    kept.splice(side === "left" ? at.column : at.column + 1, 0, { panes: [id], width: share, split: 0.5 });
    return { columns: rescaled(kept), focus: id, zoom: null };
  }
  const column = next.columns[at.column];
  if (column.panes.length >= MAX_ROWS) return drop(layout, id, { target, side: "center" });
  column.panes = side === "top" ? [id, target] : [target, id];
  column.split = 0.5;
  return { ...next, focus: id, zoom: null };
}

function swapped(layout: SplitLayout, a: string, b: string): SplitLayout {
  const next = copy(layout);
  for (const column of next.columns) column.panes = column.panes.map((pane) => (pane === a ? b : pane === b ? a : pane));
  return next;
}

/** Where the dragged chat would stand after the drop: the preview's rectangle, measured on the very
 *  grid the drop produces. */
export function previewOf(layout: SplitLayout, id: string, zone: DropZone): Rect | null {
  return rects(drop(layout, id, zone)).get(id) ?? null;
}

/**
 * "Open beside" without a drag: the chat goes into a new column right of the focused pane while there
 * is room for one, then under the first single pane from the focused column on. Null when the grid is
 * full; a chat already in it is only focused.
 */
export function beside(layout: SplitLayout, id: string): SplitLayout | null {
  if (hasPane(layout, id)) return { ...layout, focus: id, zoom: null };
  const at = locate(layout, layout.focus) ?? { column: 0, row: 0 };
  const target = layout.columns[at.column].panes[0];
  if (layout.columns.length < MAX_COLUMNS) return drop(layout, id, { target, side: "right" });
  for (let step = 0; step < layout.columns.length; step++) {
    const column = layout.columns[(at.column + step) % layout.columns.length];
    if (column.panes.length < MAX_ROWS) return drop(layout, id, { target: column.panes[0], side: "bottom" });
  }
  return null;
}

/**
 * The grid once the address names `id`: the pane that shows it takes the focus (and the zoom, if one
 * is on), and a chat that is in no pane opens in the focused one, as a click on a chat in the sidebar
 * always opened it in the conversation's place.
 */
export function follow(layout: SplitLayout | null, id: string): SplitLayout {
  if (!layout) return single(id);
  if (hasPane(layout, id)) {
    const zoom = layout.zoom === null ? null : id;
    return layout.focus === id && layout.zoom === zoom ? layout : { ...layout, focus: id, zoom };
  }
  const focused = hasPane(layout, layout.focus) ? layout.focus : paneIds(layout)[0];
  return { ...replaced(layout, focused, id), focus: id };
}

/** A pane drawn over the grid, or the grid again. */
export function toggleZoom(layout: SplitLayout, id: string): SplitLayout {
  if (!hasPane(layout, id)) return layout;
  return { ...layout, focus: id, zoom: layout.zoom === id ? null : id };
}

/** Where a gutter between two columns may be: at least the minimum share from the edges beside it. */
export function clampColumnEdge(layout: SplitLayout, edge: number, x: number): number {
  const edges = columnEdges(layout);
  const low = edges[edge - 1] + MIN_SHARE;
  const high = edges[edge + 1] - MIN_SHARE;
  return Math.min(high, Math.max(low, Number.isFinite(x) ? x : edges[edge]));
}

/** The grid with the gutter left of column `edge` moved to `x`; only the two columns beside it change. */
export function withColumnEdge(layout: SplitLayout, edge: number, x: number): SplitLayout {
  if (edge <= 0 || edge >= layout.columns.length) return layout;
  const edges = columnEdges(layout);
  const at = clampColumnEdge(layout, edge, x);
  const next = copy(layout);
  next.columns[edge - 1].width = at - edges[edge - 1];
  next.columns[edge].width = edges[edge + 1] - at;
  return next;
}

export function clampRowSplit(y: number): number {
  return Math.min(1 - MIN_SHARE, Math.max(MIN_SHARE, Number.isFinite(y) ? y : 0.5));
}

export function withRowSplit(layout: SplitLayout, column: number, y: number): SplitLayout {
  if (!layout.columns[column] || layout.columns[column].panes.length < 2) return layout;
  const next = copy(layout);
  next.columns[column].split = clampRowSplit(y);
  return next;
}

/**
 * A grid from whatever storage held, or null when nothing usable is there. Anything malformed is
 * repaired or dropped rather than failing the page: a reload must always open the chat it names,
 * even after the stored shape changed.
 */
export function normalise(raw: unknown): SplitLayout | null {
  if (!raw || typeof raw !== "object") return null;
  const source = raw as { columns?: unknown; focus?: unknown; zoom?: unknown };
  if (!Array.isArray(source.columns)) return null;
  const seen = new Set<string>();
  const columns: SplitColumn[] = [];
  for (const item of source.columns.slice(0, MAX_COLUMNS)) {
    const column = (item && typeof item === "object" ? item : {}) as { panes?: unknown; width?: unknown; split?: unknown };
    const panes: string[] = [];
    for (const pane of Array.isArray(column.panes) ? column.panes : []) {
      if (panes.length >= MAX_ROWS || typeof pane !== "string" || !pane.trim() || seen.has(pane)) continue;
      seen.add(pane);
      panes.push(pane);
    }
    if (!panes.length) continue;
    const width = typeof column.width === "number" && Number.isFinite(column.width) && column.width > 0 ? column.width : 1;
    columns.push({ panes, width, split: clampRowSplit(typeof column.split === "number" ? column.split : 0.5) });
  }
  if (!columns.length) return null;
  const layout: SplitLayout = { columns: rescaled(columns), focus: "", zoom: null };
  layout.focus = typeof source.focus === "string" && seen.has(source.focus) ? source.focus : columns[0].panes[0];
  layout.zoom = typeof source.zoom === "string" && seen.has(source.zoom) ? source.zoom : null;
  return layout;
}

export function sameLayout(a: SplitLayout | null, b: SplitLayout | null): boolean {
  return JSON.stringify(a) === JSON.stringify(b);
}

/** Per window: the tab's own storage, so two windows keep two arrangements and a reload keeps its own. */
export const STORAGE_KEY = "daedalus.split";

export function loadSplit(storage: Pick<Storage, "getItem"> | null = sessionStorageOrNull()): SplitLayout | null {
  try {
    const text = storage?.getItem(STORAGE_KEY);
    return text ? normalise(JSON.parse(text)) : null;
  } catch {
    return null;
  }
}

export function saveSplit(layout: SplitLayout | null, storage: Pick<Storage, "setItem" | "removeItem"> | null = sessionStorageOrNull()): void {
  try {
    // A grid of one pane is the ordinary chat: nothing to remember about it.
    if (!layout || paneIds(layout).length < 2) storage?.removeItem(STORAGE_KEY);
    else storage?.setItem(STORAGE_KEY, JSON.stringify(layout));
  } catch {
    /* private mode: the arrangement lasts for the visit */
  }
}

function sessionStorageOrNull(): Storage | null {
  try {
    return typeof sessionStorage === "undefined" ? null : sessionStorage;
  } catch {
    return null;
  }
}
