// CSS values as the properties panel reads and writes them: a number with its unit, a colour, a
// grid's column count, one box shadow. Pure functions, so the panel's arithmetic has tests of its own.

export type Quantity = { n: number; unit: string };

const QUANTITY = /^(-?(?:\d+\.?\d*|\.\d+))\s*([a-z%]*)$/i;

/** `12px`, `1.5`, `50%`, `-0.01em`; null for anything that is not one number (`auto`, `var(--x)`). */
export function readQuantity(value: string | null | undefined): Quantity | null {
  const match = QUANTITY.exec((value ?? "").trim());
  if (!match) return null;
  const n = Number(match[1]);
  return Number.isFinite(n) ? { n, unit: match[2].toLowerCase() } : null;
}

export function trimNumber(n: number): string {
  return String(Math.round(n * 1000) / 1000);
}

export function writeQuantity(n: number, unit: string): string {
  return `${trimNumber(n)}${unit}`;
}

/**
 * What the operator typed into a number field, as a CSS value: a bare number takes the field's own
 * unit (`24` in a width is `24px`), a number with a unit keeps it (`50%`, `2rem`), and anything else
 * (`auto`, `var(--gap)`, `calc(…)`) is written as typed. Empty takes the property out (null).
 */
export function typedValue(text: string, unit: string): string | null {
  const clean = text.trim();
  if (!clean) return null;
  const quantity = readQuantity(clean);
  if (!quantity) return clean;
  return writeQuantity(quantity.n, quantity.unit || unit);
}

/** How a value reads in a field whose unit is `unit`: that unit is left off, another one is shown. */
export function shownValue(value: string | null | undefined, unit: string): string {
  const quantity = readQuantity(value);
  if (!quantity) return (value ?? "").trim();
  return quantity.unit === unit || !quantity.unit ? trimNumber(quantity.n) : writeQuantity(quantity.n, quantity.unit);
}

// -- colours -------------------------------------------------------------------------------------

export type Rgba = { r: number; g: number; b: number; a: number };
export type Hsv = { h: number; s: number; v: number };

function clamp(n: number, low: number, high: number): number {
  return Math.min(high, Math.max(low, n));
}

function channel(text: string): number {
  return text.trim().endsWith("%") ? (parseFloat(text) / 100) * 255 : parseFloat(text);
}

/** A colour written as hex or `rgb()`/`rgba()` (with commas or spaces), or `transparent`; null for
 *  a named colour, a variable or a gradient, which the picker shows as text and leaves alone. */
export function parseColor(value: string | null | undefined): Rgba | null {
  const text = (value ?? "").trim().toLowerCase();
  if (text === "transparent") return { r: 0, g: 0, b: 0, a: 0 };
  const hex = /^#([0-9a-f]{3,8})$/.exec(text);
  if (hex) {
    const digits = hex[1];
    if (digits.length === 3 || digits.length === 4) {
      const [r, g, b, a] = digits.split("").map((digit) => parseInt(digit + digit, 16));
      return { r, g, b, a: a === undefined ? 1 : a / 255 };
    }
    if (digits.length === 6 || digits.length === 8) {
      const part = (at: number) => parseInt(digits.slice(at, at + 2), 16);
      return { r: part(0), g: part(2), b: part(4), a: digits.length === 8 ? part(6) / 255 : 1 };
    }
    return null;
  }
  const rgb = /^rgba?\(([^)]+)\)$/.exec(text);
  if (rgb) {
    const parts = rgb[1].split(/[\s,/]+/).filter(Boolean);
    if (parts.length < 3) return null;
    const [r, g, b] = parts.slice(0, 3).map(channel);
    const a = parts[3] === undefined ? 1 : parts[3].endsWith("%") ? parseFloat(parts[3]) / 100 : parseFloat(parts[3]);
    if ([r, g, b, a].some((item) => !Number.isFinite(item))) return null;
    return { r: clamp(Math.round(r), 0, 255), g: clamp(Math.round(g), 0, 255), b: clamp(Math.round(b), 0, 255), a: clamp(a, 0, 1) };
  }
  return null;
}

function hex2(n: number): string {
  return clamp(Math.round(n), 0, 255).toString(16).padStart(2, "0");
}

/** `#rrggbb` for an opaque colour, `rgba(r, g, b, a)` for one that is not: the two forms every
 *  browser and every reader of the source knows. */
export function formatColor(color: Rgba): string {
  if (color.a >= 0.999) return `#${hex2(color.r)}${hex2(color.g)}${hex2(color.b)}`;
  return `rgba(${Math.round(color.r)}, ${Math.round(color.g)}, ${Math.round(color.b)}, ${trimNumber(Math.round(color.a * 100) / 100)})`;
}

export function hexOf(color: Rgba): string {
  return `#${hex2(color.r)}${hex2(color.g)}${hex2(color.b)}`;
}

export function toHsv({ r, g, b }: Rgba): Hsv {
  const max = Math.max(r, g, b) / 255;
  const min = Math.min(r, g, b) / 255;
  const delta = max - min;
  let h = 0;
  if (delta) {
    if (max === r / 255) h = ((g - b) / 255 / delta) % 6;
    else if (max === g / 255) h = (b - r) / 255 / delta + 2;
    else h = (r - g) / 255 / delta + 4;
    h *= 60;
    if (h < 0) h += 360;
  }
  return { h, s: max ? delta / max : 0, v: max };
}

export function fromHsv({ h, s, v }: Hsv, a = 1): Rgba {
  const c = v * s;
  const x = c * (1 - Math.abs(((h / 60) % 2) - 1));
  const m = v - c;
  const [r, g, b] = h < 60 ? [c, x, 0] : h < 120 ? [x, c, 0] : h < 180 ? [0, c, x] : h < 240 ? [0, x, c] : h < 300 ? [x, 0, c] : [c, 0, x];
  return { r: Math.round((r + m) * 255), g: Math.round((g + m) * 255), b: Math.round((b + m) * 255), a };
}

/** The colours a source uses, the most used first: the picker offers them, as a design keeps to a few. */
export function paletteOf(source: string, max = 12): string[] {
  const counts = new Map<string, number>();
  for (const match of source.matchAll(/#[0-9a-fA-F]{3,8}\b/g)) {
    const parsed = parseColor(match[0]);
    if (!parsed) continue;
    const key = formatColor(parsed);
    counts.set(key, (counts.get(key) ?? 0) + 1);
  }
  return [...counts.entries()].sort((a, b) => b[1] - a[1]).slice(0, max).map(([colour]) => colour);
}

// -- grid ------------------------------------------------------------------------------------------

/** Split on spaces that are not inside brackets: `repeat(2, 1fr) 360px` is two tracks. */
function tracks(value: string): string[] {
  const out: string[] = [];
  let depth = 0;
  let current = "";
  for (const char of value.trim()) {
    if (char === "(" || char === "[") depth += 1;
    else if (char === ")" || char === "]") depth = Math.max(0, depth - 1);
    if (/\s/.test(char) && depth === 0) {
      if (current) out.push(current);
      current = "";
    } else current += char;
  }
  if (current) out.push(current);
  return out;
}

/** How many tracks a grid template has: N of `repeat(N, …)`, or the count of what is listed (the
 *  resolved value a page reports is a list of lengths). 0 for `none`. */
export function gridCount(value: string | null | undefined): number {
  const text = (value ?? "").trim();
  if (!text || text === "none") return 0;
  let count = 0;
  for (const track of tracks(text)) {
    if (track.startsWith("[")) continue;
    const repeat = /^repeat\(\s*(\d+)\s*,/.exec(track);
    count += repeat ? Number(repeat[1]) : 1;
  }
  return count;
}

/** Whether a template is a count of equal tracks, which is all the panel's count field can say:
 *  `repeat(N, minmax(0, 1fr))` as the panel writes it, or `repeat(N, 1fr)`. Anything else
 *  (`1fr 360px`, `repeat(auto-fit, …)`) is the author's own, and is shown as it is written. */
export function gridUniform(value: string | null | undefined): boolean {
  return /^repeat\(\s*\d+\s*,\s*(?:minmax\(\s*0(?:px)?\s*,\s*1fr\s*\)|1fr)\s*\)$/.test((value ?? "").trim());
}

/** The one shape the panel writes a count in, so it reads the count back from what it wrote. */
export function gridTemplate(count: number): string {
  return `repeat(${Math.max(1, Math.round(count))}, minmax(0, 1fr))`;
}

// -- shadows and blur ------------------------------------------------------------------------------

export type Shadow = { x: number; y: number; blur: number; spread: number; color: string; inset: boolean };

/** The first shadow of a `box-shadow`, written either way round (the page reports the colour first,
 *  an author writes it last); null for `none`. */
export function parseShadow(value: string | null | undefined): Shadow | null {
  const text = (value ?? "").trim();
  if (!text || text === "none") return null;
  let depth = 0;
  let first = "";
  for (const char of text) {
    if (char === "(") depth += 1;
    else if (char === ")") depth -= 1;
    if (char === "," && depth === 0) break;
    first += char;
  }
  const parts = tracks(first);
  const lengths: number[] = [];
  let color = "";
  let inset = false;
  for (const part of parts) {
    const quantity = readQuantity(part);
    if (part === "inset") inset = true;
    else if (quantity && lengths.length < 4) lengths.push(quantity.n);
    else color = color ? `${color} ${part}` : part;
  }
  if (lengths.length < 2) return null;
  return { x: lengths[0], y: lengths[1], blur: lengths[2] ?? 0, spread: lengths[3] ?? 0, color: color || "rgba(0, 0, 0, 0.25)", inset };
}

export function formatShadow(shadow: Shadow): string {
  const lengths = [shadow.x, shadow.y, shadow.blur, shadow.spread].map((n) => (n ? `${trimNumber(n)}px` : "0"));
  if (!shadow.spread) lengths.pop();
  return `${shadow.inset ? "inset " : ""}${lengths.join(" ")} ${shadow.color}`;
}

/** The radius of a `filter: blur(…)`, 0 when the filter has none. */
export function blurOf(filter: string | null | undefined): number {
  const match = /blur\(\s*(-?[\d.]+)px\s*\)/.exec(filter ?? "");
  return match ? Number(match[1]) : 0;
}

/** A filter with its blur set (or taken out at 0), whatever else it holds kept. */
export function withBlur(filter: string | null | undefined, radius: number): string | null {
  const rest = (filter ?? "").replace(/blur\([^)]*\)/g, "").trim();
  const others = rest && rest !== "none" ? rest : "";
  const blur = radius > 0 ? `blur(${trimNumber(radius)}px)` : "";
  return [others, blur].filter(Boolean).join(" ") || null;
}
