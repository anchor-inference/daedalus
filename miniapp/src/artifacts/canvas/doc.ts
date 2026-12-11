// canvas.json, the index of a design: its artboards (each a file of its own, drawn as a live page) and
// the freeform elements laid between and over them (text, stickies, shapes, sections, arrows, pen
// strokes, pictures and other artifacts shown live), all on pages, stacked in one order.
//
// The file is read leniently and never rebuilt from what was read. The agent writes it by hand and a
// later version of the host may add keys this app does not know, so the document that is edited and
// written back is the parsed JSON itself (`RawDoc`), changed by spreading the old objects; what the
// canvas draws is a view made from it (`viewOf`), with every default filled in and every bad value
// made harmless. No React here: the canvas, the export's renderer and the tests read the same view.

export type Raw = Record<string, unknown>;
export type RawDoc = Raw;

export const INDEX_FILE = "canvas.json";

export const PALETTE = ["gray", "yellow", "red", "orange", "green", "teal", "blue", "purple", "pink"] as const;
export type PaletteName = (typeof PALETTE)[number];

export type Point = { x: number; y: number };
export type Box = { x: number; y: number; w: number; h: number };

export type Side = "top" | "right" | "bottom" | "left";
export const SIDES: readonly Side[] = ["top", "right", "bottom", "left"];
/** An arrow's end: on an element or an artboard (at one side, or the side that faces the other end
 *  when none is named), or loose at a point of the canvas. */
export type End = { id: string; side: Side | null } | { x: number; y: number };
export type Curve = "straight" | "smooth" | "elbow";
export type Head = "none" | "arrow" | "dot";
export type ShapeKind = "rect" | "ellipse" | "diamond" | "triangle" | "line";
export const SHAPES: readonly ShapeKind[] = ["rect", "ellipse", "diamond", "triangle", "line"];
export type ElementType = "text" | "sticky" | "shape" | "section" | "arrow" | "path" | "image" | "embed";
const TYPES: readonly ElementType[] = ["text", "sticky", "shape", "section", "arrow", "path", "image", "embed"];

export type Style = {
  /** A palette name, a hex colour, or null for the kind's own default. */
  fill: string | null;
  stroke: string | null;
  strokeWidth: number;
  strokeStyle: "solid" | "dashed" | "dotted";
  radius: number;
  opacity: number;
  fontSize: number;
  fontWeight: number;
  color: string | null;
  align: "left" | "center" | "right";
  valign: "top" | "middle" | "bottom";
  padding: number;
  curve: Curve;
  head: Head;
  tail: Head;
};

export type CanvasElement = {
  id: string;
  type: ElementType;
  page: string | null;
  x: number;
  y: number;
  /** 0 for a text with no width of its own: it is as wide as its words. */
  w: number;
  /** 0 for a text: as tall as its words. A sticky's is the least it is drawn at. */
  h: number;
  text: string;
  title: string;
  shape: ShapeKind;
  from: End | null;
  to: End | null;
  bends: Point[];
  label: string;
  /** A pen stroke's points, measured from its x and y. */
  points: Point[];
  asset: string;
  artifact: string;
  parent: string | null;
  style: Style;
};

export type DesignPage = { id: string; name: string };

export type Artboard = {
  /** The artboard's file, which is also its key in `boards`. */
  path: string;
  x: number;
  y: number;
  w: number;
  h: number;
  title: string;
  page: string | null;
  /** `fill`: a fluid page that takes the room it is given when focused, rather than its frame's size. */
  fill: boolean;
  interactive: boolean;
  radius: number;
};

export type DesignIndex = {
  title: string;
  launch: { view: "canvas" | "focused"; file: string | null };
  pages: DesignPage[];
  /** Back to front, which is also the order Present walks. */
  boards: Artboard[];
  /** Back to front. */
  elements: CanvasElement[];
  /** Every artboard and element, back to front: the one order the canvas stacks them in. */
  order: string[];
};

export const SIZE_MIN = 40;
export const SIZE_MAX = 8000;
export const STICKY_SIZE = 200;

const HEX = /^#(?:[0-9a-fA-F]{3,4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$/;
const ID = /^[A-Za-z0-9_-]{1,64}$/;

function record(value: unknown): Raw {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as Raw) : {};
}

function isRecord(value: unknown): value is Raw {
  return !!value && typeof value === "object" && !Array.isArray(value);
}

function num(value: unknown, fallback: number): number {
  return typeof value === "number" && Number.isFinite(value) ? value : fallback;
}

function text(value: unknown): string {
  return typeof value === "string" ? value : "";
}

function oneOf<T extends string>(value: unknown, allowed: readonly T[], fallback: T): T {
  return (allowed as readonly unknown[]).includes(value) ? (value as T) : fallback;
}

function clampSize(value: unknown, fallback: number): number {
  return Math.min(SIZE_MAX, Math.max(SIZE_MIN, Math.round(num(value, fallback))));
}

/** A colour as the format takes one: a palette name or a hex; anything else is no colour. */
export function colorOf(value: unknown): string | null {
  if (typeof value !== "string") return null;
  return (PALETTE as readonly string[]).includes(value) || HEX.test(value) ? value : null;
}

export function isPalette(value: string | null): value is PaletteName {
  return value !== null && (PALETTE as readonly string[]).includes(value);
}

function points(value: unknown): Point[] {
  if (!Array.isArray(value)) return [];
  const out: Point[] = [];
  for (const item of value) {
    if (Array.isArray(item) && typeof item[0] === "number" && typeof item[1] === "number" && Number.isFinite(item[0]) && Number.isFinite(item[1])) out.push({ x: item[0], y: item[1] });
  }
  return out;
}

function endOf(value: unknown): End | null {
  const entry = record(value);
  if (typeof entry.id === "string" && entry.id) return { id: entry.id, side: SIDES.includes(entry.side as Side) ? (entry.side as Side) : null };
  if (typeof entry.x === "number" && typeof entry.y === "number" && Number.isFinite(entry.x) && Number.isFinite(entry.y)) return { x: entry.x, y: entry.y };
  return null;
}

/** What each kind looks like when its style says nothing. */
const BASE: Style = { fill: null, stroke: null, strokeWidth: 1.5, strokeStyle: "solid", radius: 0, opacity: 1, fontSize: 14, fontWeight: 400, color: null, align: "left", valign: "top", padding: 12, curve: "smooth", head: "arrow", tail: "none" };
const DEFAULTS: Record<ElementType, Partial<Style>> = {
  text: { fontSize: 20, padding: 0 },
  sticky: { fill: "yellow", fontSize: 16, padding: 16, strokeWidth: 0 },
  shape: { radius: 8, align: "center", valign: "middle" },
  section: { radius: 12, fontSize: 13, fontWeight: 600 },
  arrow: { fontSize: 12 },
  path: { strokeWidth: 3 },
  image: { strokeWidth: 0 },
  embed: { radius: 8, strokeWidth: 1 },
};

export function defaultStyle(type: ElementType): Style {
  return { ...BASE, ...DEFAULTS[type] };
}

function styleOf(type: ElementType, value: unknown): Style {
  const raw = record(value);
  const base = defaultStyle(type);
  return {
    fill: "fill" in raw ? (raw.fill === "none" ? "none" : colorOf(raw.fill) ?? base.fill) : base.fill,
    stroke: "stroke" in raw ? (raw.stroke === "none" ? "none" : colorOf(raw.stroke) ?? base.stroke) : base.stroke,
    strokeWidth: Math.min(40, Math.max(0, num(raw.strokeWidth, base.strokeWidth))),
    strokeStyle: oneOf(raw.strokeStyle, ["solid", "dashed", "dotted"] as const, base.strokeStyle),
    radius: Math.min(SIZE_MAX, Math.max(0, num(raw.radius, base.radius))),
    opacity: Math.min(1, Math.max(0, num(raw.opacity, base.opacity))),
    fontSize: Math.min(400, Math.max(6, num(raw.fontSize, base.fontSize))),
    fontWeight: Math.min(900, Math.max(100, num(raw.fontWeight, base.fontWeight))),
    color: colorOf(raw.color) ?? base.color,
    align: oneOf(raw.align, ["left", "center", "right"] as const, base.align),
    valign: oneOf(raw.valign, ["top", "middle", "bottom"] as const, base.valign),
    padding: Math.min(200, Math.max(0, num(raw.padding, base.padding))),
    curve: oneOf(raw.curve, ["straight", "smooth", "elbow"] as const, base.curve),
    head: oneOf(raw.head, ["none", "arrow", "dot"] as const, base.head),
    tail: oneOf(raw.tail, ["none", "arrow", "dot"] as const, base.tail),
  };
}

/** The file's last segment, which names an artboard whose index gave it no title. */
export function fileName(path: string): string {
  const last = path.split("/").pop() ?? path;
  return last.replace(/\.html?$/i, "") || path;
}

function elementOf(id: string, value: unknown, pageOf: (value: unknown) => string | null): CanvasElement | null {
  if (!isRecord(value) || !ID.test(id)) return null;
  const type = oneOf(value.type, TYPES, "" as ElementType);
  if (!type) return null;
  const boxed = type !== "arrow";
  const sized = type === "sticky" || type === "shape" || type === "section" || type === "image" || type === "embed";
  const fallback = type === "sticky" ? STICKY_SIZE : type === "embed" ? 480 : 240;
  const element: CanvasElement = {
    id,
    type,
    page: pageOf(value.page),
    x: boxed ? num(value.x, 0) : 0,
    y: boxed ? num(value.y, 0) : 0,
    // A line may be as thin as nothing one way; every other box is at least a hand's width.
    w: sized ? (type === "shape" && value.shape === "line" ? Math.max(0, num(value.w, fallback)) : Math.max(8, num(value.w, fallback))) : type === "text" ? Math.max(0, num(value.w, 0)) : 0,
    h: sized ? (type === "shape" && value.shape === "line" ? Math.max(0, num(value.h, 0)) : Math.max(8, num(value.h, type === "sticky" ? STICKY_SIZE : type === "embed" ? 320 : 160))) : 0,
    text: text(value.text),
    title: text(value.title),
    shape: oneOf(value.shape, SHAPES, "rect"),
    from: type === "arrow" ? endOf(value.from) : null,
    to: type === "arrow" ? endOf(value.to) : null,
    bends: type === "arrow" ? points(value.bends) : [],
    label: text(value.label),
    points: type === "path" ? points(value.points) : [],
    asset: text(value.asset),
    artifact: text(value.artifact),
    parent: typeof value.parent === "string" && value.parent ? value.parent : null,
    style: styleOf(type, value.style),
  };
  // An arrow with an end that says nothing has nowhere to be drawn.
  if (type === "arrow" && (!element.from || !element.to)) return null;
  if (type === "path" && element.points.length < 2) return null;
  return element;
}

const READ = new WeakMap<Raw, { id: string; pages: unknown; element: CanvasElement }>();

/** The view of a parsed canvas.json. One bad entry must not blank the whole design: an artboard
 *  without a number for a coordinate is put at 0, a size outside 40–8000 is clamped into it, an
 *  unknown colour is the kind's default, and what is not an object is left out. */
export function viewOf(doc: RawDoc): DesignIndex {
  const pages: DesignPage[] = Array.isArray(doc.pages)
    ? doc.pages.map(record).filter((page) => typeof page.id === "string" && page.id).map((page) => ({ id: page.id as string, name: text(page.name) || (page.id as string) }))
    : [];
  const firstPage = pages[0]?.id ?? null;
  const pageOf = (value: unknown): string | null => {
    if (!pages.length) return null;
    return typeof value === "string" && pages.some((page) => page.id === value) ? value : firstPage;
  };
  const boardMap = new Map<string, Artboard>();
  for (const [path, value] of Object.entries(record(doc.boards))) {
    if (!path || !isRecord(value)) continue;
    boardMap.set(path, {
      path,
      x: num(value.x, 0),
      y: num(value.y, 0),
      w: clampSize(value.w, 1280),
      h: clampSize(value.h, 800),
      title: text(value.title).trim(),
      page: pageOf(value.page),
      fill: value.expand === "fill",
      interactive: value.is_interactive === true,
      radius: Math.max(0, num(value.radius, 0)),
    });
  }
  const elementMap = new Map<string, CanvasElement>();
  for (const [id, value] of Object.entries(record(doc.elements))) {
    // An element may not take an artboard's name: the order could not tell them apart.
    if (boardMap.has(id)) continue;
    // An entry that is the same object as last time reads the same, so what is drawn from it is not
    // drawn again: while one element is dragged, the hundred around it keep theirs.
    const kept = isRecord(value) ? READ.get(value) : undefined;
    const element = kept && kept.id === id && kept.pages === doc.pages ? kept.element : elementOf(id, value, pageOf);
    if (element && isRecord(value) && element !== kept?.element) READ.set(value, { id, pages: doc.pages, element });
    if (element) elementMap.set(id, element);
  }
  // `order` stacks artboards and elements back to front; what it leaves out still belongs to the
  // design and goes on top, in the order the index lists it, and a name in it with nothing behind
  // it is dropped.
  const listed = Array.isArray(doc.order) ? doc.order.filter((id): id is string => typeof id === "string" && (boardMap.has(id) || elementMap.has(id))) : [];
  const order = [...new Set([...listed, ...boardMap.keys(), ...elementMap.keys()])];
  const launch = record(doc.launch);
  return {
    title: text(doc.title),
    launch: { view: launch.view === "focused" ? "focused" : "canvas", file: typeof launch.file === "string" && boardMap.has(launch.file) ? launch.file : null },
    pages,
    boards: order.flatMap((id) => { const board = boardMap.get(id); return board ? [board] : []; }),
    elements: order.flatMap((id) => { const element = elementMap.get(id); return element ? [element] : []; }),
    order,
  };
}

/** canvas.json's text as a document: null only when the text is not a JSON object at all. */
export function readCanvas(source: string): RawDoc | null {
  try {
    const parsed: unknown = JSON.parse(source);
    return isRecord(parsed) ? parsed : null;
  } catch {
    return null;
  }
}

export function parseDesign(source: string): DesignIndex | null {
  const doc = readCanvas(source);
  return doc ? viewOf(doc) : null;
}

/** The artboard's name on its strip: its title, or its file's name. */
export function boardName(board: Artboard): string {
  return board.title || fileName(board.path);
}

/**
 * The document as the file's text. One artboard and one element to a line, the rest of the keys one
 * to a line too: the agent reads the file numbered and edits it by replacing text, so a moved sticky
 * is a change of one line, and two versions of the file compare line by line.
 */
export function writeCanvas(doc: RawDoc): string {
  const lines: string[] = [];
  const first = ["v", "title", "launch", "pages", "boards", "elements", "order"];
  const keys = [...first.filter((key) => key in doc), ...Object.keys(doc).filter((key) => !first.includes(key))];
  for (const key of keys) {
    const value = doc[key];
    if ((key === "boards" || key === "elements") && isRecord(value)) {
      const entries = Object.entries(value);
      lines.push(entries.length ? ` ${JSON.stringify(key)}: {\n${entries.map(([name, entry]) => `  ${JSON.stringify(name)}: ${JSON.stringify(entry)}`).join(",\n")}\n }` : ` ${JSON.stringify(key)}: {}`);
    } else lines.push(` ${JSON.stringify(key)}: ${JSON.stringify(value)}`);
  }
  return `{\n${lines.join(",\n")}\n}\n`;
}

const ID_CHARS = "abcdefghijklmnopqrstuvwxyz0123456789";

/** A short id no element of the document has: `e` and seven letters or digits, by chance rather
 *  than by counting, so that two editors adding to one canvas at once do not both make `e12`. */
export function newId(taken: (id: string) => boolean, random: () => number = Math.random): string {
  for (;;) {
    let id = "e";
    for (let i = 0; i < 7; i += 1) id += ID_CHARS[Math.floor(random() * ID_CHARS.length) % ID_CHARS.length];
    if (!taken(id)) return id;
  }
}

/** A file name for a new artboard that no file of the design has: `Frame-3.html`. */
export function newBoardPath(taken: (path: string) => boolean): { path: string; n: number } {
  for (let n = 1; ; n += 1) {
    const path = `Frame-${n}.html`;
    if (!taken(path)) return { path, n };
  }
}

/** A blank artboard: one body of the frame's size, with the inline styles the editor edits. */
export function blankBoard(title: string, w: number, h: number): string {
  const safe = title.replace(/&/g, "&amp;").replace(/</g, "&lt;");
  return `<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n<meta name="viewport" content="width=device-width, initial-scale=1">\n<title>${safe}</title>\n</head>\n<body style="margin: 0; width: ${Math.round(w)}px; min-height: ${Math.round(h)}px; background: #ffffff; font-family: system-ui, sans-serif; color: #1c1c1c">\n</body>\n</html>\n`;
}

/** The address of an element in a comment's anchor and in what the agent is told: `canvas.json#<id>`. */
export function elementRef(id: string): string {
  return `${INDEX_FILE}#${id}`;
}

const ELEMENT_REF = /^canvas\.json#([A-Za-z0-9_-]{1,64})$/;

export function parseElementRef(value: string): string | null {
  return ELEMENT_REF.exec(value)?.[1] ?? null;
}

/** Words a person reads for an element: in a comment's head, the view context, an accessible name. */
export function elementLabel(element: CanvasElement): string {
  const raw = element.type === "section" ? element.title : element.type === "arrow" ? element.label : element.text;
  const words = raw.replace(/[#*_`>[\]()]+/g, " ").replace(/\s+/g, " ").trim();
  return words.length > 60 ? `${words.slice(0, 59)}…` : words;
}
