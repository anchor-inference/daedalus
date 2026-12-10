// An artboard's source as the editor reads and writes it. The text is parsed once with an HTML5
// parser that keeps the offset of every tag and attribute, the elements under <body> are numbered the
// way the page's own runtime numbers the live ones (depth first, elements only), and every change is
// a splice of the text at those offsets: the style attribute of one start tag, the words between one
// pair of tags, one element's span. The document is never written back from a tree, so what the agent
// wrote stays byte for byte what it wrote everywhere the operator did not touch.
//
// An edit that would change how the document parses (a <div> wrapped round a table row, which the
// parser moves out of the table) is refused rather than made: after it the element numbers in the
// source and in the page would no longer name the same things, and every later edit would land on
// the wrong element.
//
// Pure functions over strings, so the tests run them without a browser.

import { parse } from "parse5";

export type Address = { tid: number; path: string; tag?: string };

export type AttrInfo = { name: string; value: string; start: number; end: number };

export type ElementNode = {
  /** The element's place in a depth-first walk of <body>'s elements, from 0. */
  tid: number;
  /** Child-element indices from <body>'s children down, joined by `/`. */
  path: string;
  tag: string;
  parent: number | null;
  children: number[];
  depth: number;
  /** How many elements the subtree holds, itself included. */
  size: number;
  /** An element the parser made up: a <tbody> nobody wrote, or the second <i> it opens after
   *  `<b><i></b>` to carry the italics on. It has no text of its own to edit. */
  implied: boolean;
  /** Its start tag also opened an element the parser made up after it (the first <i> of that
   *  `<b><i></b>`): what is written into the tag lands on both, so the page has to load again. */
  twin: boolean;
  /** Whether its span sits cleanly inside its parent's, after its elder sibling's. Markup the parser
   *  had to move (a <div> straight inside a <table>) does not, and is not moved, removed or copied. */
  sound: boolean;
  start: number;
  end: number;
  /** Where the start tag ends, and where the end tag starts (null when none was written). */
  openEnd: number;
  closeStart: number | null;
  attrs: AttrInfo[];
  /** The words inside, when it holds nothing but text and may be edited in place; else null. */
  text: string | null;
};

export type TweakBlock = { start: number; end: number; raw: string; spec: Record<string, Record<string, unknown>> | null };

export type SourceDoc = { source: string; elements: ElementNode[]; roots: number[]; tweaks: TweakBlock | null };

type Loc = { startOffset: number; endOffset: number };
type RawNode = {
  nodeName: string;
  tagName?: string;
  value?: string;
  attrs?: { name: string; value: string; prefix?: string }[];
  childNodes?: RawNode[];
  sourceCodeLocation?: (Loc & { startTag?: Loc; endTag?: Loc; attrs?: Record<string, Loc> }) | null;
};

/** Elements whose content is not markup, or that have none: their words are not edited in place. */
const NO_TEXT = new Set(["script", "style", "textarea", "title", "template", "select", "option", "iframe", "noscript", "svg", "math", "area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"]);

function find(node: RawNode, tag: string): RawNode | null {
  return (node.childNodes ?? []).find((child) => child.tagName === tag) ?? null;
}

export function parseSource(source: string): SourceDoc {
  const root = parse(source, { sourceCodeLocationInfo: true }) as unknown as RawNode;
  const html = find(root, "html");
  const body = html ? find(html, "body") : null;
  const elements: ElementNode[] = [];
  const roots: number[] = [];
  // Which element each start tag opened first. A formatting element the parser reopens after a
  // misnested end tag is given the place of the tag it was copied from; taken for a written one, an
  // edit of the copy would be spliced into the original's tag and change both.
  const opened = new Map<number, ElementNode>();

  const walk = (node: RawNode, parent: ElementNode | null, index: number, low: number, high: number, parentSound: boolean): ElementNode => {
    const loc = node.sourceCodeLocation ?? null;
    const first = loc?.startTag ? opened.get(loc.startTag.startOffset) : undefined;
    if (first) first.twin = true;
    const implied = !loc || !loc.startTag || !!first;
    const start = loc ? loc.startOffset : -1;
    const end = loc ? loc.endOffset : -1;
    const sound = !implied && parentSound && start >= low && end <= high && end >= start;
    const attrs: AttrInfo[] = [];
    for (const attr of node.attrs ?? []) {
      const key = (attr.prefix ? `${attr.prefix}:${attr.name}` : attr.name).toLowerCase();
      const at = loc?.attrs?.[key];
      attrs.push({ name: key, value: attr.value, start: at ? at.startOffset : -1, end: at ? at.endOffset : -1 });
    }
    const element: ElementNode = {
      tid: elements.length,
      path: parent ? `${parent.path}/${index}` : String(index),
      tag: node.tagName ?? "",
      parent: parent ? parent.tid : null,
      children: [],
      depth: parent ? parent.depth + 1 : 0,
      size: 1,
      implied,
      twin: false,
      sound,
      start,
      end,
      openEnd: loc?.startTag ? loc.startTag.endOffset : -1,
      closeStart: loc?.endTag ? loc.endTag.startOffset : null,
      attrs,
      text: null,
    };
    elements.push(element);
    if (loc?.startTag && !first) opened.set(loc.startTag.startOffset, element);
    const kids = node.childNodes ?? [];
    // A made-up element has no span of its own: what it holds answers to the span around it.
    const innerLow = implied ? low : element.openEnd;
    const innerHigh = implied ? high : element.closeStart ?? element.end;
    let cursor = innerLow;
    let at = 0;
    for (const kid of kids) {
      if (!kid.tagName) continue;
      const child = walk(kid, element, at, cursor, innerHigh, implied ? parentSound : sound);
      element.children.push(child.tid);
      element.size += child.size;
      if (child.end > cursor) cursor = child.end;
      at += 1;
    }
    if (!implied && element.closeStart !== null && !NO_TEXT.has(element.tag) && kids.every((kid) => kid.nodeName === "#text")) {
      element.text = kids.map((kid) => kid.value ?? "").join("");
    }
    return element;
  };

  if (body) {
    const loc = body.sourceCodeLocation ?? null;
    let cursor = loc?.startTag ? loc.startTag.endOffset : 0;
    const high = loc?.endTag ? loc.endTag.startOffset : source.length;
    let at = 0;
    for (const kid of body.childNodes ?? []) {
      if (!kid.tagName) continue;
      // What follows </body> in the text still lands in the body; its span is past the body's own end.
      const child = walk(kid, null, at, cursor, Math.max(high, kid.sourceCodeLocation?.endOffset ?? 0), true);
      roots.push(child.tid);
      if (child.end > cursor) cursor = child.end;
      at += 1;
    }
  }
  return { source, elements, roots, tweaks: findTweaks(root, source) };
}

function findTweaks(root: RawNode, source: string): TweakBlock | null {
  const stack: RawNode[] = [root];
  while (stack.length) {
    const node = stack.pop()!;
    if (node.tagName === "script" && node.attrs?.some((attr) => attr.name === "id" && attr.value === "tweaks")) {
      const loc = node.sourceCodeLocation;
      if (!loc?.startTag || !loc.endTag) return null;
      const start = loc.startTag.endOffset;
      const end = loc.endTag.startOffset;
      const raw = source.slice(start, end);
      let spec: TweakBlock["spec"] = null;
      try {
        const parsed: unknown = JSON.parse(raw);
        if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
          spec = Object.fromEntries(Object.entries(parsed as Record<string, unknown>).filter(([, entry]) => entry && typeof entry === "object" && !Array.isArray(entry))) as TweakBlock["spec"];
        }
      } catch {
        spec = null;
      }
      return { start, end, raw, spec };
    }
    for (const child of [...(node.childNodes ?? [])].reverse()) stack.push(child);
  }
  return null;
}

/** The element an address names, when its number, its path and (if given) its tag all agree. A copy
 *  where they disagree is a stale one: the page or the source moved on since the address was taken. */
export function resolve(doc: SourceDoc, address: Address): ElementNode | null {
  const element = doc.elements[address.tid];
  if (!element || element.path !== address.path) return null;
  if (address.tag && address.tag !== element.tag) return null;
  return element;
}

export function addressOf(element: ElementNode): Address {
  return { tid: element.tid, path: element.path, tag: element.tag };
}

/** `<file>#<tid>:<path>`, the address the agent and the comments use for the same element. */
export function addressText(file: string, element: Address): string {
  return `${file}#${element.tid}:${element.path}`;
}

export function attrOf(element: ElementNode, name: string): string | null {
  return element.attrs.find((attr) => attr.name === name)?.value ?? null;
}

// -- the style attribute -------------------------------------------------------------------------

export type Declaration = { name: string; value: string; important: boolean; start: number; end: number; valueStart: number; valueEnd: number };

type Chunk = { start: number; end: number; declaration: Declaration | null };

/** The text between semicolons, read past strings, brackets and comments: a `;` inside `url(…)` or a
 *  quoted font name ends nothing. */
function chunks(text: string): Chunk[] {
  const out: Chunk[] = [];
  let depth = 0;
  let quote = "";
  let from = 0;
  let colon = -1;
  const close = (to: number) => {
    let start = from;
    let end = to;
    while (start < end && /\s/.test(text[start])) start += 1;
    while (end > start && /\s/.test(text[end - 1])) end -= 1;
    if (end > start) {
      let declaration: Declaration | null = null;
      if (colon > start) {
        let valueStart = colon + 1;
        while (valueStart < end && /\s/.test(text[valueStart])) valueStart += 1;
        // A comment written before the name belongs to the chunk, not to the name.
        const rawName = text.slice(start, colon).replace(/\/\*[\s\S]*?\*\//g, "").trim();
        const whole = text.slice(valueStart, end);
        const bang = /\s*!\s*important\s*$/i.exec(whole);
        if (rawName && /^[-_A-Za-z][-_A-Za-z0-9]*$/.test(rawName)) {
          declaration = {
            name: rawName.startsWith("--") ? rawName : rawName.toLowerCase(),
            value: bang ? whole.slice(0, bang.index) : whole,
            important: !!bang,
            start,
            end,
            valueStart,
            valueEnd: end,
          };
        }
      }
      out.push({ start, end, declaration });
    }
    from = to + 1;
    colon = -1;
  };
  for (let i = 0; i < text.length; i += 1) {
    const char = text[i];
    if (quote) {
      if (char === "\\") i += 1;
      else if (char === quote) quote = "";
      continue;
    }
    if (char === "/" && text[i + 1] === "*") {
      const stop = text.indexOf("*/", i + 2);
      i = stop < 0 ? text.length : stop + 1;
      continue;
    }
    if (char === '"' || char === "'") quote = char;
    else if (char === "(" || char === "[" || char === "{") depth += 1;
    else if (char === ")" || char === "]" || char === "}") depth = Math.max(0, depth - 1);
    else if (char === ":" && depth === 0 && colon < 0) colon = i;
    else if (char === ";" && depth === 0) close(i);
  }
  close(text.length);
  return out;
}

export function parseDeclarations(text: string): Declaration[] {
  return chunks(text).flatMap((chunk) => (chunk.declaration ? [chunk.declaration] : []));
}

/** The last value an inline style gives a property, as written; null when it gives none. */
export function inlineValue(element: ElementNode | null, name: string): string | null {
  if (!element) return null;
  const found = parseDeclarations(attrOf(element, "style") ?? "").filter((declaration) => declaration.name === name);
  return found.length ? found[found.length - 1].value : null;
}

/** The shorthands that reset a property: a longhand written before one of them is overruled by it. */
const RESET_BY: Record<string, string[]> = {};
for (const [shorthand, longhands] of Object.entries({
  background: ["background-color", "background-image", "background-size", "background-position", "background-repeat"],
  border: ["border-width", "border-style", "border-color", "border-top", "border-right", "border-bottom", "border-left"],
  "border-radius": ["border-top-left-radius", "border-top-right-radius", "border-bottom-right-radius", "border-bottom-left-radius"],
  font: ["font-family", "font-size", "font-weight", "font-style", "line-height"],
  padding: ["padding-top", "padding-right", "padding-bottom", "padding-left"],
  margin: ["margin-top", "margin-right", "margin-bottom", "margin-left"],
  flex: ["flex-grow", "flex-shrink", "flex-basis"],
  "flex-flow": ["flex-direction", "flex-wrap"],
  gap: ["row-gap", "column-gap"],
  inset: ["top", "right", "bottom", "left"],
  "grid-template": ["grid-template-columns", "grid-template-rows"],
  overflow: ["overflow-x", "overflow-y"],
})) for (const longhand of longhands) (RESET_BY[longhand] ??= []).push(shorthand);

/**
 * An inline style with some properties set and some (`null`) taken out. Every other declaration
 * stays as it was written and where it was; a property that is already there keeps its place and
 * its `!important`, and a new one goes last, written the way the others are (`a: b; c: d;` or
 * `a:b;c:d`). A property that a shorthand further on would overrule is moved after it, or setting
 * it would change nothing on the page.
 */
export function editDeclarations(text: string, props: Record<string, string | null>): string {
  const parts = chunks(text);
  const declarations = parts.flatMap((part) => (part.declaration ? [part.declaration] : []));
  // How this style is written, so what is added reads the same.
  const first = declarations[0];
  const colonGap = first ? text.slice(text.indexOf(":", first.start) + 1, first.valueStart) : " ";
  const between = parts.length > 1 ? text.slice(parts[0].end + 1, parts[1].start) : colonGap ? " " : "";
  const lead = parts.length ? text.slice(0, parts[0].start) : "";
  const afterLast = parts.length ? text.slice(parts[parts.length - 1].end) : "";
  const closed = parts.length ? afterLast.trimStart().startsWith(";") : true;
  const tail = parts.length ? afterLast.replace(/^\s*;/, "") : "";

  const kept: { name: string | null; text: string }[] = parts.map((part) => ({ name: part.declaration?.name ?? null, text: text.slice(part.start, part.end) }));
  const added: string[] = [];
  for (const [rawName, value] of Object.entries(props)) {
    const name = rawName.startsWith("--") ? rawName : rawName.toLowerCase();
    const found = kept.map((item, index) => (item.name === name ? index : -1)).filter((index) => index >= 0);
    if (value === null || value.trim() === "") {
      for (const index of found.reverse()) kept.splice(index, 1);
      continue;
    }
    const last = found.length ? found[found.length - 1] : -1;
    const overruled = last >= 0 && kept.slice(last + 1).some((item) => item.name !== null && (RESET_BY[name] ?? []).includes(item.name));
    if (last >= 0 && !overruled) {
      const declaration = parts.map((part) => part.declaration).filter((item): item is Declaration => !!item && item.name === name).pop()!;
      const raw = kept[last].text;
      const head = raw.slice(0, declaration.valueStart - declaration.start);
      kept[last] = { name, text: `${head}${value.trim()}${declaration.important ? " !important" : ""}` };
      for (const index of found.slice(0, -1).reverse()) kept.splice(index, 1);
    } else {
      for (const index of found.reverse()) kept.splice(index, 1);
      added.push(`${name}:${colonGap}${value.trim()}`);
      kept.push({ name, text: added[added.length - 1] });
    }
  }
  if (!kept.length) return "";
  return `${lead}${kept.map((item) => item.text).join(`;${between}`)}${closed ? ";" : ""}${tail}`;
}

// -- splices ---------------------------------------------------------------------------------------

export type Splice = { start: number; end: number; text: string };

export function applySplices(source: string, splices: readonly Splice[]): string {
  // From the end back, so an earlier offset still means what it meant; two insertions at one point
  // keep the order they were asked in.
  const ordered = splices.map((splice, index) => ({ splice, index })).sort((a, b) => b.splice.start - a.splice.start || b.index - a.index);
  let out = source;
  for (const { splice } of ordered) out = out.slice(0, splice.start) + splice.text + out.slice(splice.end);
  return out;
}

export function escapeText(value: string): string {
  return value.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/ /g, "&nbsp;");
}

function escapeAttr(value: string, quote: string): string {
  const safe = value.replace(/&/g, "&amp;");
  return quote === "'" ? safe.replace(/'/g, "&#39;") : safe.replace(/"/g, "&quot;");
}

/** One attribute set, added or (`null`) taken out, as a splice of the element's start tag. `null`
 *  back when there is nothing to change or the tag cannot be written to. */
export function attrSplice(doc: SourceDoc, element: ElementNode, name: string, value: string | null): Splice | null {
  if (element.implied) return null;
  const { source } = doc;
  const found = element.attrs.find((attr) => attr.name === name);
  if (found) {
    if (found.start < 0) return null;
    const raw = source.slice(found.start, found.end);
    if (!raw.toLowerCase().startsWith(name)) return null;
    if (value === null) {
      let start = found.start;
      while (start > element.start && /\s/.test(source[start - 1])) start -= 1;
      return { start, end: found.end, text: "" };
    }
    if (value === found.value && raw.includes("=")) return null;
    const written = /^[^\s=]+\s*=\s*(["'])/.exec(raw);
    const quote = written ? written[1] : '"';
    return { start: found.start, end: found.end, text: `${raw.slice(0, name.length)}=${quote}${escapeAttr(value, quote)}${quote}` };
  }
  if (value === null) return null;
  let at = element.start + 1;
  while (at < element.openEnd && !/[\s/>]/.test(source[at])) at += 1;
  for (const attr of element.attrs) if (attr.end > at) at = attr.end;
  return { start: at, end: at, text: ` ${name}="${escapeAttr(value, '"')}"` };
}

export function styleSplice(doc: SourceDoc, element: ElementNode, props: Record<string, string | null>): { splice: Splice | null; css: string } {
  const before = attrOf(element, "style") ?? "";
  const css = editDeclarations(before, props);
  if (css === before) return { splice: null, css };
  return { splice: attrSplice(doc, element, "style", css || null), css };
}

// -- the tweaks block ------------------------------------------------------------------------------

function skipSpace(text: string, at: number): number {
  let i = at;
  while (i < text.length && /\s/.test(text[i])) i += 1;
  return i;
}

/** The index just past the JSON value that starts at `at`, or -1 when it is not one. */
function skipValue(text: string, at: number): number {
  const char = text[at];
  if (char === '"') {
    for (let i = at + 1; i < text.length; i += 1) {
      if (text[i] === "\\") i += 1;
      else if (text[i] === '"') return i + 1;
    }
    return -1;
  }
  if (char === "{" || char === "[") {
    let depth = 0;
    for (let i = at; i < text.length; i += 1) {
      if (text[i] === '"') {
        const end = skipValue(text, i);
        if (end < 0) return -1;
        i = end - 1;
      } else if (text[i] === "{" || text[i] === "[") depth += 1;
      else if (text[i] === "}" || text[i] === "]") {
        depth -= 1;
        if (depth === 0) return i + 1;
      }
    }
    return -1;
  }
  const match = /^(?:-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|true|false|null)/.exec(text.slice(at));
  return match ? at + match[0].length : -1;
}

type Member = { key: string; valueStart: number; valueEnd: number };

/** The members of the JSON object that opens at `at`, with where each value sits, and where the
 *  object closes; null when the text there is not an object. */
function members(text: string, at: number): { list: Member[]; close: number } | null {
  if (text[at] !== "{") return null;
  const list: Member[] = [];
  let i = skipSpace(text, at + 1);
  while (i < text.length && text[i] !== "}") {
    const keyEnd = text[i] === '"' ? skipValue(text, i) : -1;
    if (keyEnd < 0) return null;
    let key: unknown;
    try {
      key = JSON.parse(text.slice(i, keyEnd));
    } catch {
      return null;
    }
    i = skipSpace(text, keyEnd);
    if (text[i] !== ":") return null;
    const valueStart = skipSpace(text, i + 1);
    const valueEnd = skipValue(text, valueStart);
    if (valueEnd < 0) return null;
    list.push({ key: String(key), valueStart, valueEnd });
    i = skipSpace(text, valueEnd);
    if (text[i] === ",") i = skipSpace(text, i + 1);
  }
  return text[i] === "}" ? { list, close: i } : null;
}

/** The tweaks block with new defaults written into it, the rest of its text as it was. A `<` is
 *  written as an escape: `</script>` inside the block would end it. */
export function tweakDefaults(raw: string, values: Record<string, unknown>): string | null {
  const splices: Splice[] = [];
  const top = members(raw, skipSpace(raw, 0));
  if (!top) return null;
  for (const [name, value] of Object.entries(values)) {
    const entry = top.list.find((member) => member.key === name);
    if (!entry) continue;
    const inner = members(raw, entry.valueStart);
    if (!inner) continue;
    const text = JSON.stringify(value).replace(/</g, "\\u003c");
    const current = inner.list.find((member) => member.key === "default");
    if (current) splices.push({ start: current.valueStart, end: current.valueEnd, text });
    else if (inner.list.length) {
      const last = inner.list[inner.list.length - 1].valueEnd;
      splices.push({ start: last, end: last, text: `, "default": ${text}` });
    } else splices.push({ start: entry.valueStart + 1, end: entry.valueStart + 1, text: `"default": ${text}` });
  }
  return splices.length ? applySplices(raw, splices) : raw;
}

// -- what an edit is ---------------------------------------------------------------------------------

export type Op =
  | { kind: "style"; targets: Address[]; props: Record<string, string | null> }
  | { kind: "attr"; targets: Address[]; name: string; value: string | null }
  | { kind: "text"; target: Address; text: string }
  | { kind: "hide"; target: Address; hidden: boolean }
  | { kind: "remove"; targets: Address[] }
  | { kind: "duplicate"; targets: Address[] }
  | { kind: "wrap"; targets: Address[]; css: string }
  /** Among its siblings only: to the place of `index`, counted with the element taken out. */
  | { kind: "move"; target: Address; index: number }
  | { kind: "tweaks"; values: Record<string, unknown> }
  /** The whole text, from the Code tab or from Undo. */
  | { kind: "replace"; source: string };

/** Why an edit was not made. `stale`: the address names nothing here any more. `fixed`: the element
 *  is one the parser made up or had to move, or the tag cannot be written to. `reparse`: the result
 *  would parse into a different tree. `text`: not an element whose words can be edited in place.
 *  `siblings`: the elements to wrap are not neighbours under one parent. `tweaks`: no tweaks block. */
export type Refusal = "stale" | "fixed" | "reparse" | "text" | "siblings" | "tweaks";

/** What the page's runtime is told so that its live document matches the new source without a
 *  reload; `reload` when only loading the page again will do. */
export type FrameStep = Record<string, unknown> & { type: string };

export type Applied =
  | { ok: true; changed: boolean; doc: SourceDoc; selection: Address[] | null; frame: FrameStep[] | "reload" }
  | { ok: false; reason: Refusal };

const HIDDEN_KEEP = "data-dae-display";

function refuse(reason: Refusal): Applied {
  return { ok: false, reason };
}

function resolveAll(doc: SourceDoc, targets: readonly Address[]): ElementNode[] | null {
  const out: ElementNode[] = [];
  for (const target of targets) {
    const element = resolve(doc, target);
    if (!element) return null;
    if (!out.includes(element)) out.push(element);
  }
  return out.sort((a, b) => a.tid - b.tid);
}

/** Without the ones that sit inside another of the list: removing a card removes its title too. */
function outermost(elements: readonly ElementNode[]): ElementNode[] {
  return elements.filter((element) => !elements.some((other) => other !== element && other.tid < element.tid && element.tid < other.tid + other.size));
}

function sameTags(a: SourceDoc, b: SourceDoc): boolean {
  return a.elements.length === b.elements.length && a.elements.every((element, index) => element.tag === b.elements[index].tag && element.path === b.elements[index].path);
}

/** The element's span, grown to its whole line when it stands alone on one, so removing it leaves no
 *  blank line behind. */
function lineSpan(source: string, start: number, end: number): { start: number; end: number } {
  let from = start;
  while (from > 0 && (source[from - 1] === " " || source[from - 1] === "\t")) from -= 1;
  let to = end;
  while (to < source.length && (source[to] === " " || source[to] === "\t")) to += 1;
  if (from > 0 && source[from - 1] === "\n" && source[to] === "\n") return { start: from, end: to + 1 };
  return { start, end };
}

function indentOf(source: string, start: number): string | null {
  let from = start;
  while (from > 0 && (source[from - 1] === " " || source[from - 1] === "\t")) from -= 1;
  return from === 0 || source[from - 1] === "\n" ? source.slice(from, start) : null;
}

export function applyOp(doc: SourceDoc, op: Op): Applied {
  const { source } = doc;
  const unchanged: Applied = { ok: true, changed: false, doc, selection: null, frame: [] };

  if (op.kind === "replace") {
    if (op.source === source) return unchanged;
    const next = parseSource(op.source);
    return { ok: true, changed: true, doc: next, selection: null, frame: liveDiff(doc, next) ?? "reload" };
  }

  if (op.kind === "tweaks") {
    if (!doc.tweaks) return refuse("tweaks");
    const raw = tweakDefaults(doc.tweaks.raw, op.values);
    if (raw === null) return refuse("tweaks");
    if (raw === doc.tweaks.raw) return unchanged;
    const next = parseSource(applySplices(source, [{ start: doc.tweaks.start, end: doc.tweaks.end, text: raw }]));
    if (!sameTags(doc, next) || !next.tweaks?.spec) return refuse("reparse");
    return { ok: true, changed: true, doc: next, selection: null, frame: [] };
  }

  if (op.kind === "style" || op.kind === "attr") {
    const elements = resolveAll(doc, op.targets);
    if (!elements) return refuse("stale");
    const splices: Splice[] = [];
    const frame: FrameStep[] = [];
    let twins = false;
    for (const element of elements) {
      if (element.implied) return refuse("fixed");
      twins ||= element.twin;
      if (op.kind === "style") {
        const { splice, css } = styleSplice(doc, element, op.props);
        if (splice) {
          splices.push(splice);
          frame.push({ type: "preview-style", tid: element.tid, path: element.path, css });
        }
      } else {
        const splice = attrSplice(doc, element, op.name, op.value);
        if (splice) {
          splices.push(splice);
          frame.push({ type: "dom", op: "attr", tid: element.tid, path: element.path, name: op.name, value: op.value });
        }
      }
    }
    if (!splices.length) return unchanged;
    const next = parseSource(applySplices(source, splices));
    if (!sameTags(doc, next)) return refuse("reparse");
    return { ok: true, changed: true, doc: next, selection: null, frame: twins ? "reload" : frame };
  }

  if (op.kind === "hide") {
    const element = resolve(doc, op.target);
    if (!element) return refuse("stale");
    if (element.implied) return refuse("fixed");
    const shown = inlineValue(element, "display");
    const kept = attrOf(element, HIDDEN_KEEP);
    // What the element was displayed as is kept beside it: taking `display: none` off a flex row
    // must give the row back, not a block.
    const display = op.hidden ? "none" : kept;
    const keep = op.hidden ? (shown && shown !== "none" ? shown : kept) : null;
    const style = styleSplice(doc, element, { display });
    const attr = attrSplice(doc, element, HIDDEN_KEEP, keep);
    const splices = [style.splice, attr].filter((splice): splice is Splice => !!splice);
    if (!splices.length) return unchanged;
    const next = parseSource(applySplices(source, splices));
    if (!sameTags(doc, next)) return refuse("reparse");
    const frame: FrameStep[] = [{ type: "preview-style", tid: element.tid, path: element.path, css: style.css }];
    if (attr) frame.push({ type: "dom", op: "attr", tid: element.tid, path: element.path, name: HIDDEN_KEEP, value: keep });
    return { ok: true, changed: true, doc: next, selection: null, frame };
  }

  if (op.kind === "text") {
    const element = resolve(doc, op.target);
    if (!element) return refuse("stale");
    if (element.text === null || element.closeStart === null) return refuse("text");
    if (op.text === element.text) return unchanged;
    const next = parseSource(applySplices(source, [{ start: element.openEnd, end: element.closeStart, text: escapeText(op.text) }]));
    if (!sameTags(doc, next)) return refuse("reparse");
    return { ok: true, changed: true, doc: next, selection: null, frame: [{ type: "dom", op: "text", tid: element.tid, path: element.path, text: op.text }] };
  }

  if (op.kind === "remove" || op.kind === "duplicate") {
    const all = resolveAll(doc, op.targets);
    if (!all) return refuse("stale");
    const elements = outermost(all);
    if (!elements.length) return unchanged;
    if (elements.some((element) => element.implied || !element.sound)) return refuse("fixed");
    const total = elements.reduce((sum, element) => sum + element.size, 0);
    const items = elements.map((element) => ({ tid: element.tid, path: element.path }));
    if (op.kind === "remove") {
      const next = parseSource(applySplices(source, elements.map((element) => ({ ...lineSpan(source, element.start, element.end), text: "" }))));
      if (next.elements.length !== doc.elements.length - total) return refuse("reparse");
      const parent = elements[0].parent === null ? null : next.elements[elements[0].parent] ?? null;
      return { ok: true, changed: true, doc: next, selection: parent ? [addressOf(parent)] : [], frame: [{ type: "dom", op: "remove", items }] };
    }
    const splices = elements.map((element) => {
      const raw = source.slice(element.start, element.end);
      const indent = element.closeStart !== null || element.end === element.openEnd ? indentOf(source, element.start) : null;
      return { start: element.end, end: element.end, text: indent === null ? raw : `\n${indent}${raw}` };
    });
    const next = parseSource(applySplices(source, splices));
    if (next.elements.length !== doc.elements.length + total) return refuse("reparse");
    // Each copy follows its original; the copies made before it in the document pushed its number on.
    let shift = 0;
    const copies: Address[] = [];
    for (const element of elements) {
      const copy = next.elements[element.tid + shift + element.size];
      if (!copy || copy.tag !== element.tag || copy.size !== element.size) return refuse("reparse");
      copies.push(addressOf(copy));
      shift += element.size;
    }
    return { ok: true, changed: true, doc: next, selection: copies, frame: [{ type: "dom", op: "duplicate", items }] };
  }

  if (op.kind === "wrap") {
    const elements = resolveAll(doc, op.targets);
    if (!elements) return refuse("stale");
    if (!elements.length) return unchanged;
    if (elements.some((element) => element.implied || !element.sound)) return refuse("fixed");
    const parent = elements[0].parent;
    const siblings = parent === null ? doc.roots : doc.elements[parent].children;
    const first = siblings.indexOf(elements[0].tid);
    if (elements.some((element, index) => element.parent !== parent || siblings[first + index] !== element.tid)) return refuse("siblings");
    const last = elements[elements.length - 1];
    const next = parseSource(applySplices(source, [
      { start: elements[0].start, end: elements[0].start, text: `<div style="${escapeAttr(op.css, '"')}">` },
      { start: last.end, end: last.end, text: "</div>" },
    ]));
    const wrapper = next.elements[elements[0].tid];
    const inside = elements.reduce((sum, element) => sum + element.size, 0);
    if (next.elements.length !== doc.elements.length + 1 || !wrapper || wrapper.tag !== "div" || wrapper.size !== inside + 1 || wrapper.children.length !== elements.length) return refuse("reparse");
    return { ok: true, changed: true, doc: next, selection: [addressOf(wrapper)], frame: [{ type: "dom", op: "wrap", items: elements.map((element) => ({ tid: element.tid, path: element.path })), css: op.css }] };
  }

  // move
  const element = resolve(doc, op.target);
  if (!element) return refuse("stale");
  const siblings = (element.parent === null ? doc.roots : doc.elements[element.parent].children).map((tid) => doc.elements[tid]);
  const from = siblings.indexOf(element);
  const to = Math.max(0, Math.min(siblings.length - 1, op.index));
  if (from === to) return unchanged;
  const lo = Math.min(from, to);
  const hi = Math.max(from, to);
  const slots = siblings.slice(lo, hi + 1);
  if (slots.some((slot) => slot.implied || !slot.sound)) return refuse("fixed");
  // The elements trade the places they are written in, so what stands between them (a line break,
  // an indent) stays where it was.
  const order = [...slots];
  order.splice(from - lo, 1);
  order.splice(to - lo, 0, element);
  const next = parseSource(applySplices(source, slots.map((slot, index) => ({ start: slot.start, end: slot.end, text: source.slice(order[index].start, order[index].end) }))));
  if (next.elements.length !== doc.elements.length) return refuse("reparse");
  const moved = next.elements[(element.parent === null ? next.roots : next.elements[element.parent]?.children ?? [])[to] ?? -1];
  if (!moved || moved.tag !== element.tag || moved.size !== element.size) return refuse("reparse");
  return { ok: true, changed: true, doc: next, selection: [addressOf(moved)], frame: [{ type: "dom", op: "move", tid: element.tid, path: element.path, index: to }] };
}

/** Elements whose attributes mean something only when the page loads: setting them on the live one
 *  would not run the script again or fetch the frame anew. */
const LOADED = new Set(["script", "link", "style", "iframe", "object", "embed", "base", "meta"]);

/** The source with what a live page can be told cut out: every attribute of <body>'s elements and
 *  the words of every element that holds words alone. Two sources with the same skeleton differ in
 *  those and in nothing else. */
function skeleton(doc: SourceDoc): string {
  const splices: Splice[] = [];
  for (const element of doc.elements) {
    if (element.implied) continue;
    for (const attr of element.attrs) {
      if (attr.start < 0) continue;
      let start = attr.start;
      while (start > element.start && /\s/.test(doc.source[start - 1])) start -= 1;
      splices.push({ start, end: attr.end, text: "" });
    }
    if (element.text !== null && element.closeStart !== null) splices.push({ start: element.openEnd, end: element.closeStart, text: "" });
  }
  return applySplices(doc.source, splices);
}

/**
 * What to tell a page that shows `before` so it shows `after`, when the two differ only in the
 * attributes of <body>'s elements (the inline style among them) and in the words of elements that
 * hold words alone: each element's new style, each attribute set or taken off, each element's new
 * words. `null` when they differ in anything else (an element added, a rule in the head, a script),
 * and the page has to load again. Undo walks whole texts, and this is what lets an undone colour or
 * an undone word show without the page blinking.
 */
export function liveDiff(before: SourceDoc, after: SourceDoc): FrameStep[] | null {
  if (!sameTags(before, after) || skeleton(before) !== skeleton(after)) return null;
  const steps: FrameStep[] = [];
  for (let index = 0; index < after.elements.length; index += 1) {
    const element = after.elements[index];
    const was = before.elements[index];
    const names = new Set([...was.attrs, ...element.attrs].map((attr) => attr.name));
    for (const name of names) {
      const value = attrOf(element, name);
      if (value === attrOf(was, name)) continue;
      if (LOADED.has(element.tag)) return null;
      if (name === "style") steps.push({ type: "preview-style", tid: element.tid, path: element.path, css: value ?? "" });
      else steps.push({ type: "dom", op: "attr", tid: element.tid, path: element.path, name, value });
    }
    if (element.text !== null && was.text !== null && element.text !== was.text) steps.push({ type: "dom", op: "text", tid: element.tid, path: element.path, text: element.text });
  }
  return steps;
}
