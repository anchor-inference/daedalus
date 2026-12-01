// Three more blocks of a rich answer, beside the cards and the flow: a row of figures, a timeline and a
// bar chart. They exist because the answers that needed them came out as a table every time: "23 pages,
// 31 sources" as a two-column grid, a person's year as a table of dates, a count per month as a table of
// numbers nobody compares by eye. Each is written, like a card, so that it still reads as text wherever
// nothing draws it (Telegram, an export, a copy):
//
//   :::stats                       :::timeline Title             :::chart Notes per month
//   23 — pages                     2026-03 — Moved — to Lisbon   Sep — 12
//   31 — sources                   2026-05 — ==New job==         Oct — 31
//   :::                            :::                           unit: notes
//                                                                :::
//
// One line is one item and the first spaced dash splits it, as a flow's node does; `==…==` marks the one
// item that matters; `title:` and `note:` are keys as in a flow. A line that does not parse is kept as
// an item with the whole line as its words, so a malformed block reads as a list, never as nothing.
// The renderer of each takes `inline` as an argument: these live beside md.ts, which calls them, and an
// import back from md.ts would be a cycle.

export type Stat = { value: string; label: string; mark: boolean };
export type Moment = { when: string; title: string; text: string; mark: boolean };
export type Bar = { label: string; value: number; shown: string; mark: boolean };
export type RichBlock =
  | { kind: "stats"; title: string; note: string; items: Stat[] }
  | { kind: "timeline"; title: string; note: string; items: Moment[] }
  | { kind: "chart"; title: string; note: string; unit: string; items: Bar[] };

export const BLOCK_OPEN_RE = /^\s*:::\s*(stats|timeline|chart)\b\s*(.*)$/i;
const KEY_RE = /^\s*(title|note|unit)\s*:\s?(.*)$/i;
const SPLIT_RE = /\s+[—–-]\s+/;
const BULLET_RE = /^\s*(?:[-*+]|\d+[.)])\s+/;
const MAX_ITEMS = 40;
/** A figure: a number with its sign, separators and unit around it ("23", "≈ 1 600 ₸", "4.5 h", "80%"). */
const FIGURE_RE = /^[~≈<>+−-]?\s*[$€£₽₸]?\s*\d[\d\s.,  ]*\S{0,6}$/u;

function marked(raw: string): { text: string; mark: boolean } {
  const mark = /==(?=\S)/.test(raw);
  return { text: mark ? raw.replace(/==(?=\S)|(?<=\S)==/g, "") : raw, mark };
}

/** The halves of a line split at its first spaced dash, or at a colon when it has none: "23 — pages"
 *  and "pages: 23" are both written, and the reader should not pay for which one the model chose. */
function halves(line: string): [string, string] | null {
  const dash = line.search(SPLIT_RE);
  if (dash >= 0) return [line.slice(0, dash).trim(), line.slice(dash).replace(SPLIT_RE, "").trim()];
  const colon = line.match(/^(.+?):\s+(\S.*)$/);
  return colon ? [colon[1].trim(), colon[2].trim()] : null;
}

/** The number a chart's value says, "1 600", "1,600.5" or "12 %", or null when it says none. */
export function figure(raw: string): number | null {
  const digits = raw.replace(/[\s  ]/g, "").match(/[−-]?\d[\d.,]*/)?.[0];
  if (!digits) return null;
  // A comma followed by exactly three digits groups thousands; any other comma is a decimal point.
  const plain = digits.replace(/−/g, "-").replace(/,(?=\d{3}(?:\D|$))/g, "").replace(",", ".");
  const value = Number.parseFloat(plain);
  return Number.isFinite(value) ? value : null;
}

function stat(line: string): Stat {
  const { text, mark } = marked(line);
  const parts = halves(text);
  if (!parts) return { value: text.trim(), label: "", mark };
  const [left, right] = parts;
  // The figure leads as a rule; a model that put the label first is read the other way round.
  return FIGURE_RE.test(left) || !FIGURE_RE.test(right) ? { value: left, label: right, mark } : { value: right, label: left, mark };
}

function moment(line: string): Moment {
  const { text, mark } = marked(line);
  const dash = text.search(SPLIT_RE);
  if (dash < 0) return { when: "", title: text.trim(), text: "", mark };
  const when = text.slice(0, dash).trim();
  const rest = text.slice(dash).replace(SPLIT_RE, "");
  const next = rest.search(SPLIT_RE);
  return next < 0 ? { when, title: rest.trim(), text: "", mark } : { when, title: rest.slice(0, next).trim(), text: rest.slice(next).replace(SPLIT_RE, "").trim(), mark };
}

function bar(line: string): Bar | null {
  const { text, mark } = marked(line);
  const parts = halves(text);
  if (!parts) return null;
  const [left, right] = parts;
  const value = figure(right) ?? figure(left);
  if (value === null) return null;
  const leftIsValue = figure(right) === null;
  return { label: leftIsValue ? right : left, value, shown: leftIsValue ? left : right, mark };
}

/** A line of colons alone ends a block: `:::` as documented, and the `::` or `::::` a model writes for it. */
export const BLOCK_CLOSE_RE = /^\s*:{2,}\s*$/;
const ROW_MAX = 90;

/** Whether `line` can be a row of the block, as opposed to the prose that follows a block its writer never
 *  closed (or closed with something that is not a line of colons). Without this the rest of the answer was
 *  taken for rows: every paragraph became a tile of a `:::stats` strip a hand wide. A number tile or a bar is
 *  a short line with a figure in it or a line short enough to be a label; a moment has its dash. A heading, a
 *  table row, a fence or another block's opening is never a row. */
export function blockRow(kind: string, line: string, afterBlank: boolean): boolean {
  if (/^\s*(#{1,6}\s|\||```|:::\s*\w|>\s)/.test(line)) return false;
  if (KEY_RE.test(line)) return true;
  const text = line.replace(BULLET_RE, "").trim();
  if (kind.toLowerCase() === "timeline") return !afterBlank || SPLIT_RE.test(text);
  if (text.length > ROW_MAX) return false;
  const parts = halves(marked(text).text);
  return parts ? figure(parts[0]) !== null || figure(parts[1]) !== null || !afterBlank : !afterBlank && text.length <= 40;
}

/** The lines between `:::stats|timeline|chart` and `:::` as a block. Never throws: a block still streaming
 *  is the items that have arrived, and a chart line without a number is left out rather than drawn as 0. */
export function parseBlock(kind: string, rest: string, lines: readonly string[]): RichBlock {
  let title = rest.trim();
  let note = "";
  let unit = "";
  const rows: string[] = [];
  for (const raw of lines) {
    if (!raw.trim() || /^\s*```/.test(raw)) continue;
    const key = raw.match(KEY_RE);
    if (key) {
      const which = key[1].toLowerCase();
      if (which === "title") title = key[2].trim();
      else if (which === "note") note = key[2].trim();
      else unit = key[2].trim();
      continue;
    }
    if (rows.length < MAX_ITEMS) rows.push(raw.replace(BULLET_RE, "").trim());
  }
  const lower = kind.toLowerCase();
  if (lower === "stats") return { kind: "stats", title, note, items: rows.map(stat) };
  if (lower === "timeline") return { kind: "timeline", title, note, items: rows.map(moment) };
  return { kind: "chart", title, note, unit, items: rows.map(bar).filter((b): b is Bar => b !== null) };
}

function escape(s: string): string {
  return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

/** The block as HTML; `inline` is md.ts's renderer of a line's marks and links. */
export function blockHtml(block: RichBlock, inline: (text: string) => string): string {
  const head = block.title ? `<div class="rblock-head">${inline(block.title)}</div>` : "";
  const note = block.note ? `<div class="rblock-note">${inline(block.note)}</div>` : "";
  if (block.kind === "stats") {
    const items = block.items.map((s) => `<div class="rstat${s.mark ? " is-mark" : ""}"><span class="rstat-value num">${inline(s.value)}</span>${s.label ? `<span class="rstat-label">${inline(s.label)}</span>` : ""}</div>`);
    return `<figure class="rblock rstats">${head}<div class="rstats-row" data-n="${block.items.length}">${items.join("")}</div>${note}</figure>`;
  }
  if (block.kind === "timeline") {
    const items = block.items.map((m) => `<li class="rmoment${m.mark ? " is-mark" : ""}"><span class="rmoment-dot" aria-hidden="true"></span>${m.when ? `<span class="rmoment-when num">${inline(m.when)}</span>` : ""}<span class="rmoment-title">${inline(m.title)}</span>${m.text ? `<span class="rmoment-text">${inline(m.text)}</span>` : ""}</li>`);
    return `<figure class="rblock rtimeline">${head}<ol class="rtimeline-list">${items.join("")}</ol>${note}</figure>`;
  }
  // Bars from zero, so a bar's length is its value; a negative value draws an empty bar and its number.
  const top = Math.max(0, ...block.items.map((b) => b.value));
  const unit = block.unit ? ` <span class="rbar-unit">${escape(block.unit)}</span>` : "";
  const items = block.items.map((b) => {
    const share = top > 0 ? Math.max(0, b.value) / top : 0;
    return `<div class="rbar${b.mark ? " is-mark" : ""}"><span class="rbar-label">${inline(b.label)}</span><span class="rbar-track"><span class="rbar-fill" style="width:${(share * 100).toFixed(1)}%"></span></span><span class="rbar-value num">${escape(b.shown)}${unit}</span></div>`;
  });
  return `<figure class="rblock rchart">${head}<div class="rchart-bars">${items.join("")}</div>${note}</figure>`;
}
