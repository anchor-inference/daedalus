// What an edit of the canvas is: one operation on one item of canvas.json (an element added,
// changed or removed, an artboard's box changed, an artboard added with its file, the order of
// things changed, a page added or renamed). The operator's edits are kept as these rather than as
// whole documents, because that is what lets them be made again on a document the agent changed
// meanwhile: an operation finds its item by its id, changes only the keys it names, and one whose
// item is gone is left out. Undo is the same thing: the operations that take an edit back.
//
// Every operation keeps what it does not know. An element is changed by spreading the old object,
// so a key a later host or the agent wrote stays; `style` is merged key by key for the same reason.

import { INDEX_FILE, type Raw, type RawDoc } from "./doc";

export type CanvasOp =
  /** A new element; `index` is its place in the order, on top when left out. */
  | { kind: "add"; id: string; element: Raw; index?: number }
  /** Keys of an element set (`null` removes one); `style` likewise, merged into the element's. */
  | { kind: "update"; id: string; patch?: Raw; style?: Raw }
  | { kind: "remove"; id: string }
  /** Keys of an artboard's entry set: its box, its title. */
  | { kind: "board"; path: string; patch: Raw }
  /** A new artboard: its entry in the index and its file. `launch` is the canvas's launch entry to
   *  put back with it, when the artboard is one that was removed while the canvas opened on it. */
  | { kind: "add-board"; path: string; board: Raw; html: string; index?: number; launch?: Raw }
  /** An artboard taken off the canvas, its file with it. */
  | { kind: "remove-board"; path: string }
  /** Items moved in the stacking order. */
  | { kind: "stack"; ids: string[]; to: "front" | "back" | "forward" | "backward" }
  /** The order put back as it was: the ids it names take that order among themselves, and whatever
   *  it does not name (made by someone else since) stays above them. */
  | { kind: "arrange"; order: string[] }
  /** A page added, or renamed when the canvas has it already. `index` is where a new one goes among
   *  the pages, last when left out: a removed page that comes back must come back in its place,
   *  because the first page is the one everything that names no page is drawn on. */
  | { kind: "page"; id: string; name: string; index?: number }
  | { kind: "remove-page"; id: string };

function record(value: unknown): Raw {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as Raw) : {};
}

function merged(base: Raw, patch: Raw | undefined): Raw {
  if (!patch) return base;
  const next: Raw = { ...base };
  for (const [key, value] of Object.entries(patch)) {
    if (value === null || value === undefined) delete next[key];
    else next[key] = value;
  }
  return next;
}

/** The order as the document has it, completed: what it leaves out goes on top, artboards before
 *  elements, as the view reads it. */
export function fullOrder(doc: RawDoc): string[] {
  const boards = record(doc.boards);
  const elements = record(doc.elements);
  const listed = Array.isArray(doc.order) ? doc.order.filter((id): id is string => typeof id === "string" && (id in boards || id in elements)) : [];
  return [...new Set([...listed, ...Object.keys(boards), ...Object.keys(elements)])];
}

function inserted(order: string[], id: string, index: number | undefined): string[] {
  const next = order.filter((item) => item !== id);
  const at = index === undefined ? next.length : Math.max(0, Math.min(next.length, index));
  next.splice(at, 0, id);
  return next;
}

function restacked(order: string[], ids: readonly string[], to: "front" | "back" | "forward" | "backward"): string[] {
  const moving = new Set(ids.filter((id) => order.includes(id)));
  if (!moving.size) return order;
  const picked = order.filter((id) => moving.has(id));
  const rest = order.filter((id) => !moving.has(id));
  if (to === "front") return [...rest, ...picked];
  if (to === "back") return [...picked, ...rest];
  const next = [...order];
  if (to === "forward") {
    for (let i = next.length - 2; i >= 0; i -= 1) if (moving.has(next[i]) && !moving.has(next[i + 1])) [next[i], next[i + 1]] = [next[i + 1], next[i]];
  } else {
    for (let i = 1; i < next.length; i += 1) if (moving.has(next[i]) && !moving.has(next[i - 1])) [next[i], next[i - 1]] = [next[i - 1], next[i]];
  }
  return next;
}

function same(a: readonly string[], b: readonly string[]): boolean {
  return a.length === b.length && a.every((item, index) => item === b[index]);
}

/** The document after one operation, or null when the operation has nothing to act on there: its
 *  element or artboard is gone, or what it adds is there already. */
export function applyOp(doc: RawDoc, op: CanvasOp): RawDoc | null {
  const elements = record(doc.elements);
  const boards = record(doc.boards);
  switch (op.kind) {
    case "add": {
      if (op.id in elements || op.id in boards) return null;
      return { ...doc, elements: { ...elements, [op.id]: op.element }, order: inserted(fullOrder(doc), op.id, op.index) };
    }
    case "update": {
      const found = elements[op.id];
      if (!found || typeof found !== "object") return null;
      // Always a copy, with or without a patch: the style is written into it below, and written
      // into the old object it would change the document this one was made from, which the view
      // remembers its reading of and Undo reads the old values from.
      const next = merged(found as Raw, op.patch ?? {});
      if (op.style) {
        const style = merged(record(next.style), op.style);
        if (Object.keys(style).length) next.style = style;
        else delete next.style;
      }
      return { ...doc, elements: { ...elements, [op.id]: next } };
    }
    case "remove": {
      if (!(op.id in elements)) return null;
      const rest = { ...elements };
      delete rest[op.id];
      return { ...doc, elements: rest, order: fullOrder(doc).filter((id) => id !== op.id) };
    }
    case "board": {
      const found = boards[op.path];
      if (!found || typeof found !== "object") return null;
      return { ...doc, boards: { ...boards, [op.path]: merged(found as Raw, op.patch) } };
    }
    case "add-board": {
      if (op.path in boards || op.path in elements) return null;
      return { ...doc, boards: { ...boards, [op.path]: op.board }, order: inserted(fullOrder(doc), op.path, op.index), ...(op.launch ? { launch: op.launch } : {}) };
    }
    case "remove-board": {
      if (!(op.path in boards)) return null;
      const rest = { ...boards };
      delete rest[op.path];
      const next: RawDoc = { ...doc, boards: rest, order: fullOrder(doc).filter((id) => id !== op.path) };
      // A focused launch cannot name an artboard that is not there.
      if (record(doc.launch).file === op.path) next.launch = { view: "canvas" };
      return next;
    }
    case "stack": {
      const order = fullOrder(doc);
      const next = restacked(order, op.ids, op.to);
      return same(order, next) ? null : { ...doc, order: next };
    }
    case "arrange": {
      const order = fullOrder(doc);
      const known = op.order.filter((id) => order.includes(id));
      const next = [...known, ...order.filter((id) => !known.includes(id))];
      return same(order, next) ? null : { ...doc, order: next };
    }
    case "page": {
      const pages = Array.isArray(doc.pages) ? doc.pages.map(record) : [];
      if (pages.some((page) => page.id === op.id)) {
        if (pages.some((page) => page.id === op.id && page.name === op.name)) return null;
        return { ...doc, pages: pages.map((page) => (page.id === op.id ? { ...page, name: op.name } : page)) };
      }
      const next = [...pages];
      next.splice(op.index === undefined ? next.length : Math.max(0, Math.min(next.length, op.index)), 0, { id: op.id, name: op.name });
      return { ...doc, pages: next };
    }
    case "remove-page": {
      const pages = Array.isArray(doc.pages) ? doc.pages.map(record) : [];
      if (!pages.some((page) => page.id === op.id)) return null;
      return { ...doc, pages: pages.filter((page) => page.id !== op.id) };
    }
  }
}

export type Applied = { doc: RawDoc; done: CanvasOp[]; dropped: number };

/** Every operation in turn; the ones with nothing to act on are counted, not made. */
export function applyOps(doc: RawDoc, ops: readonly CanvasOp[]): Applied {
  let next = doc;
  const done: CanvasOp[] = [];
  let dropped = 0;
  for (const op of ops) {
    const result = applyOp(next, op);
    if (result) {
      next = result;
      done.push(op);
    } else dropped += 1;
  }
  return { doc: next, done, dropped };
}

/**
 * The operations that take `op` back, read from the document before it is made: a removed element
 * comes back whole at its place in the order, a changed key gets the value it had (or goes, where
 * it was not there). Empty for an operation that would do nothing.
 */
export function invertOp(doc: RawDoc, op: CanvasOp): CanvasOp[] {
  const elements = record(doc.elements);
  const boards = record(doc.boards);
  const before = (source: Raw, patch: Raw | undefined): Raw => {
    const out: Raw = {};
    for (const key of Object.keys(patch ?? {})) out[key] = key in source ? source[key] : null;
    return out;
  };
  switch (op.kind) {
    case "add":
      return op.id in elements || op.id in boards ? [] : [{ kind: "remove", id: op.id }];
    case "update": {
      const found = elements[op.id];
      if (!found || typeof found !== "object") return [];
      const back: CanvasOp = { kind: "update", id: op.id };
      if (op.patch) back.patch = before(found as Raw, op.patch);
      if (op.style) back.style = before(record((found as Raw).style), op.style);
      return [back];
    }
    case "remove":
      return op.id in elements ? [{ kind: "add", id: op.id, element: elements[op.id] as Raw, index: fullOrder(doc).indexOf(op.id) }] : [];
    case "board": {
      const found = boards[op.path];
      return found && typeof found === "object" ? [{ kind: "board", path: op.path, patch: before(found as Raw, op.patch) }] : [];
    }
    case "add-board":
      return op.path in boards || op.path in elements ? [] : [{ kind: "remove-board", path: op.path }];
    case "remove-board":
      // The file's text is not the index's to know: whoever removes an artboard hands it in
      // (`withHtml`), or the artboard comes back as an entry whose file the version before has.
      // Removing the artboard the canvas opens on turns the launch back to the canvas; taking the
      // removal back must turn it to the artboard again, or Undo leaves the design opening elsewhere.
      return op.path in boards
        ? [{ kind: "add-board", path: op.path, board: boards[op.path] as Raw, html: "", index: fullOrder(doc).indexOf(op.path), ...(record(doc.launch).file === op.path ? { launch: record(doc.launch) } : {}) }]
        : [];
    case "stack":
    case "arrange":
      return [{ kind: "arrange", order: fullOrder(doc) }];
    case "page": {
      const pages = Array.isArray(doc.pages) ? doc.pages.map(record) : [];
      const found = pages.find((page) => page.id === op.id);
      return found ? [{ kind: "page", id: op.id, name: typeof found.name === "string" ? found.name : op.id }] : [{ kind: "remove-page", id: op.id }];
    }
    case "remove-page": {
      const pages = Array.isArray(doc.pages) ? doc.pages.map(record) : [];
      const found = pages.find((page) => page.id === op.id);
      return found ? [{ kind: "page", id: op.id, name: typeof found.name === "string" ? found.name : op.id, index: pages.indexOf(found) }] : [];
    }
  }
}

/** The operations that take a whole batch back, in the order to make them. */
export function invertOps(doc: RawDoc, ops: readonly CanvasOp[]): CanvasOp[] {
  const back: CanvasOp[][] = [];
  let next = doc;
  for (const op of ops) {
    const result = applyOp(next, op);
    if (!result) continue;
    back.unshift(invertOp(next, op));
    next = result;
  }
  return back.flat();
}

/** The files a batch writes beside the index: a new artboard's page, and `null` for one removed.
 *  An artboard added and removed again in the same batch writes nothing. One removed and added
 *  again writes the page it is added with, since a new artboard may take a removed one's file name
 *  and must not show its page; added back with no text of its own, the host's file is left alone. */
export function filesOf(ops: readonly CanvasOp[]): Record<string, string | null> {
  const files: Record<string, string | null> = {};
  // The paths whose file the host has, known by the batch removing them. An artboard this batch
  // added and removed again leaves nothing to write; one the host had, removed, added again and
  // removed once more still has its file there to remove.
  const hosted = new Set<string>();
  for (const op of ops) {
    if (op.kind === "add-board") {
      if (op.html) files[op.path] = op.html;
      else if (files[op.path] === null) delete files[op.path];
    } else if (op.kind === "remove-board") {
      if (typeof files[op.path] === "string" && !hosted.has(op.path)) delete files[op.path];
      else {
        files[op.path] = null;
        hosted.add(op.path);
      }
    }
  }
  delete files[INDEX_FILE];
  return files;
}

/** The arrows of a document that are attached to one of `ids`: they go when what they hold on to goes. */
export function arrowsOn(doc: RawDoc, ids: ReadonlySet<string>): string[] {
  const out: string[] = [];
  for (const [id, value] of Object.entries(record(doc.elements))) {
    const element = record(value);
    if (element.type !== "arrow" || ids.has(id)) continue;
    const from = record(element.from).id;
    const to = record(element.to).id;
    if ((typeof from === "string" && ids.has(from)) || (typeof to === "string" && ids.has(to))) out.push(id);
  }
  return out;
}
