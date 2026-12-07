// Where a side chat (the prompt coach, a side question) stands, as arithmetic: the share of the right
// panel's height its docked half takes, and the place and size of its floating window, each kept inside
// what the screen and the panel give it and remembered for the next one. Plain functions, so the rules
// are tested without a document.

export type Point = { x: number; y: number };
export type Size = { width: number; height: number };
export type Rect = Point & Size;

/**
 * Docked in the lower part of the right panel, the panel's whole height, or a window over the chat. A
 * phone has no window: its docked chat is a bottom sheet, and its full height a tall one.
 */
export type SideChatMode = "docked" | "full" | "floating";

/** How far a floating window keeps from every edge of the screen. */
export const EDGE = 16;

/**
 * The room a resting composer takes at the bottom of the chat. A window first stands above it: in the
 * corner itself it covered the chat's Send button, which is the very thing pressed after a prompt the
 * coach wrote is inserted.
 */
export const COMPOSER_CLEARANCE = 132;

/** The smallest window a resize leaves: a composer, its attachment row and two lines of an answer. */
export const MIN_WINDOW: Size = { width: 320, height: 280 };

/**
 * The least either part of a split panel keeps. Below it the panel's tab row and a line of its page, or
 * the side chat's header and its composer, would be all that is left of one of them.
 */
export const MIN_PART = 160;

/** The side chat's first share of the panel: the lower half, as asked for. */
export const SPLIT_DEFAULT = 0.5;

export const SPLIT_KEY = "daedalus.sidechat.split";
export const WINDOW_KEY = "daedalus.sidechat.window";

/** Which sides of a floating window a resize handle moves: one edge, or a corner's two. */
export type Edge = "n" | "s" | "e" | "w" | "ne" | "nw" | "se" | "sw";
export const EDGES: readonly Edge[] = ["n", "s", "e", "w", "ne", "nw", "se", "sw"];

const clamp = (value: number, low: number, high: number) => Math.min(Math.max(value, low), Math.max(low, high));

/** A window's first size: room for a question card and a few turns, never more than the screen. */
export function windowSize(viewport: Size): Size {
  return { width: Math.min(460, viewport.width - 2 * EDGE), height: Math.max(240, Math.min(620, viewport.height - EDGE - COMPOSER_CLEARANCE)) };
}

/**
 * The position moved back inside the screen. A window dragged half off, or remembered from a larger
 * screen, would otherwise keep its title bar — the only way to move it back — out of reach.
 */
export function clampPosition(at: Point, size: Size, viewport: Size): Point {
  return { x: Math.round(clamp(at.x, EDGE, viewport.width - size.width - EDGE)), y: Math.round(clamp(at.y, EDGE, viewport.height - size.height - EDGE)) };
}

/** Where a window first stands: on the right, above the composer. */
export function defaultRect(viewport: Size): Rect {
  const size = windowSize(viewport);
  return { ...size, ...clampPosition({ x: viewport.width - size.width - EDGE * 1.5, y: viewport.height - size.height - COMPOSER_CLEARANCE }, size, viewport) };
}

/**
 * The window made to fit the screen: no smaller than a usable window where the screen has room for one,
 * no larger than the screen, and placed inside it. A window remembered from a larger monitor shrinks to
 * this one rather than hanging off its edge.
 */
export function clampRect(rect: Rect, viewport: Size): Rect {
  const width = Math.round(clamp(rect.width, Math.min(MIN_WINDOW.width, viewport.width - 2 * EDGE), viewport.width - 2 * EDGE));
  const height = Math.round(clamp(rect.height, Math.min(MIN_WINDOW.height, viewport.height - 2 * EDGE), viewport.height - 2 * EDGE));
  return { width, height, ...clampPosition(rect, { width, height }, viewport) };
}

/** The window moved by a drag of its title bar, kept inside the screen. */
export function moveRect(start: Rect, dx: number, dy: number, viewport: Size): Rect {
  return { ...start, ...clampPosition({ x: start.x + dx, y: start.y + dy }, start, viewport) };
}

/**
 * The window resized by a drag of one of its edges or corners. The opposite edge stays where it was —
 * a window that grows to the left grows from its right edge — and the moving one stops at the screen's
 * margin and at the smallest window.
 */
export function resizeRect(start: Rect, edge: Edge, dx: number, dy: number, viewport: Size): Rect {
  let { x, y, width, height } = start;
  const minWidth = Math.min(MIN_WINDOW.width, start.width);
  const minHeight = Math.min(MIN_WINDOW.height, start.height);
  if (edge.includes("e")) width = clamp(start.width + dx, minWidth, viewport.width - EDGE - start.x);
  if (edge.includes("w")) {
    width = clamp(start.width - dx, minWidth, start.x + start.width - EDGE);
    x = start.x + start.width - width;
  }
  if (edge.includes("s")) height = clamp(start.height + dy, minHeight, viewport.height - EDGE - start.y);
  if (edge.includes("n")) {
    height = clamp(start.height - dy, minHeight, start.y + start.height - EDGE);
    y = start.y + start.height - height;
  }
  return { x: Math.round(x), y: Math.round(y), width: Math.round(width), height: Math.round(height) };
}

/**
 * The docked chat's share of a panel ``height`` pixels tall, kept so that both parts have
 * :data:`MIN_PART`. A panel too short for two such parts is shared half and half.
 */
export function clampSplit(share: number, height: number): number {
  const wanted = Number.isFinite(share) ? share : SPLIT_DEFAULT;
  if (height < 2 * MIN_PART) return SPLIT_DEFAULT;
  const least = MIN_PART / height;
  return clamp(wanted, least, 1 - least);
}

/** The share a divider dragged to ``pointerY`` gives the docked chat, in a panel at ``top`` and ``height`` tall. */
export function splitAt(pointerY: number, box: { top: number; height: number }): number {
  return clampSplit((box.top + box.height - pointerY) / box.height, box.height);
}

/** The share last left by this viewer, or the half; storage that throws or holds junk is the half. */
export function readSplit(): number {
  try {
    const raw = Number(window.localStorage.getItem(SPLIT_KEY));
    if (raw > 0 && raw < 1) return raw;
  } catch {
    /* a private window or blocked storage: the half it is */
  }
  return SPLIT_DEFAULT;
}

export function writeSplit(share: number): void {
  try {
    window.localStorage.setItem(SPLIT_KEY, String(Math.round(share * 1000) / 1000));
  } catch {
    /* remembered for this visit only */
  }
}

/** The window this viewer last left, or null; storage that throws or holds junk is no window. */
export function readRect(): Rect | null {
  try {
    const raw = JSON.parse(window.localStorage.getItem(WINDOW_KEY) ?? "null") as Partial<Rect> | null;
    if (raw && [raw.x, raw.y, raw.width, raw.height].every((n) => Number.isFinite(n)) && raw.width! > 0 && raw.height! > 0) {
      return { x: raw.x!, y: raw.y!, width: raw.width!, height: raw.height! };
    }
  } catch {
    /* the default place it is */
  }
  return null;
}

export function writeRect(rect: Rect): void {
  try {
    window.localStorage.setItem(WINDOW_KEY, JSON.stringify(rect));
  } catch {
    /* remembered for this visit only */
  }
}
