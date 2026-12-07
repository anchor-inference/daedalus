// Markdown → HTML for the chat: headings, paragraphs, lists (nested, ordered, tasks), tables,
// fenced code with a language label and a copy button, quotes, dividers, inline marks, links,
// <details>/<summary> passthrough, the evidence tags an answer cites (<file …/>, <run …/>) as
// clickable chips, the cards and web citations of a rich answer (see rich.ts), its flows (flow.ts)
// and its mermaid diagrams (diagrams.ts). Everything else is HTML-escaped first, so model output
// cannot inject markup.

import { FLOW_OPEN_RE, type Flow, type FlowNode, flowIcon, parseFlow } from "./flow";
import { t } from "./i18n";
import { HIGHLIGHT_MAX_LINES, highlight, langOfLabel } from "./highlight";
import { fileTileIcon } from "./filetile";
import { iconSvg } from "./icons";
import { CARD_CLOSE_RE, CARD_OPEN_RE, CITE_RUN_RE, type Card, type Citation, citationsIn, parseCard, siteOf, webUrl } from "./rich";
import { BLOCK_CLOSE_RE, BLOCK_OPEN_RE, blockHtml, blockRow, parseBlock } from "./richblocks";

function escape(s: string): string {
  return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

/** `<file path="a.py" lines="3-9"/>` and `<run id="v12" label="14 passed"/>` — what an answer cites. */
const EVIDENCE_RE = /<\s*(file|run)\s+([^<>]*?)\/?\s*>/g;
const ATTR_RE = /([a-z_]+)\s*=\s*"([^"]*)"/g;

function attrs(raw: string): Record<string, string> {
  const out: Record<string, string> = {};
  for (const m of raw.matchAll(ATTR_RE)) out[m[1]] = m[2].trim();
  return out;
}

/** One evidence tag as a chip; the click is handled once for the whole app (see the bottom of this file). */
function evidenceChip(kind: string, raw: string): string | null {
  const a = attrs(raw);
  if (kind === "file") {
    if (!a.path) return null;
    const lines = a.lines ? `<span class="chip-lines">:${escape(a.lines)}</span>` : "";
    const where = a.path + (a.lines ? `:${a.lines}` : "");
    return `<button type="button" class="evidence file" data-evidence="file" data-path="${escape(a.path)}"${a.lines ? ` data-lines="${escape(a.lines)}"` : ""} title="${escape(where)}"><span aria-hidden>📄</span><span class="chip-text">${escape(a.path)}</span>${lines}</button>`;
  }
  if (!a.id) return null;
  return `<button type="button" class="evidence run" data-evidence="run" data-run="${escape(a.id)}" title="${escape(t("md.run", { id: a.id }))}"><span aria-hidden>🧾</span><span class="chip-text">${escape(a.label || a.id)}</span></button>`;
}

// The stash marks a slot in the text with a character the reader's own markdown cannot
// carry: a private-use code point, not the NUL this used to use. A NUL makes the file
// binary to git, and a source file nobody can read a diff of is its own defect.
const STASH = "\uE000";

/** What a note's rendering knows that an answer's does not: the files its references name. A note is
 *  drawn by this same renderer (see `renderNote`), with three things only a note has: pictures and file
 *  chips for `files/<id>/<name>` references, an anchor on every heading, and task boxes that toggle. */
export type NoteFileInfo = { name: string; mime: string; size: number; width?: number | null; height?: number | null };
export type NoteRender = { file: (id: string) => NoteFileInfo | null };

/** The note being drawn, or null for an answer. Set only for the duration of `renderNote`, so every
 *  helper below reads it without the option being threaded through each of them. */
let noteCtx: (NoteRender & { slugs: Map<string, number> }) | null = null;

/** A screen that knows a wiki's pages (Atlas's Archivist chat) resolves `[[wikilinks]]` in the text it
 *  renders into links of the app while it is mounted. The generation keys the render cache, so an answer
 *  rendered before the pages were known is rendered again once they are, rather than staying plain. */
let wikilinks: ((text: string) => string) | null = null;
let wikilinkGeneration = 0;
export function setWikilinkResolver(resolve: ((text: string) => string) | null): void {
  wikilinks = resolve;
  wikilinkGeneration += 1;
}

/** The mark `renderNote` puts after a task's box in the source, carrying the task's line number: the
 *  rendered box then names the very line it toggles. Counting boxes in order instead drifted the moment
 *  the renderer and a separate scan disagreed about one line (a list inside a card, a continuation
 *  line), and a tick landed on the wrong task. */
const TASK_MARK = "\uE001";
const TASK_MARK_RE = /\uE001(\d+)\uE001/g;

const NOTE_ESC = String.raw`((?:\\.|[^\]\\\n])*)`;
const NOTE_TARGET = String.raw`\(\s*(?:<files\/([a-z0-9]{12})(?:\/[^>\n]*)?>|files\/([a-z0-9]{12})(?:\/[^)\s]*)?)\s*\)`;
const NOTE_IMAGE_RE = new RegExp(String.raw`!\[` + NOTE_ESC + String.raw`\]` + NOTE_TARGET, "g");
const NOTE_LINK_RE = new RegExp(String.raw`\[` + NOTE_ESC + String.raw`\]` + NOTE_TARGET, "g");
const UPLOADING_RE = new RegExp(String.raw`!?\[` + NOTE_ESC + String.raw`\]\(uploading:\d+\)`, "g");
const REMOTE_IMAGE_RE = new RegExp(String.raw`!\[` + NOTE_ESC + String.raw`\]\((https?:\/\/[^)\s]+)\)`, "g");
const ANCHOR_LINK_RE = new RegExp(String.raw`\[` + NOTE_ESC + String.raw`\]\(#([\p{L}\p{N}_-]+)\)`, "gu");

function unescapeLabel(label: string): string {
  return label.replace(/\\([\[\]\\])/g, "$1");
}

/** The family a file belongs to, for the glyph in its grey square (`filetile.tsx`). */
export function fileFamily(info: Pick<NoteFileInfo, "name" | "mime">): string {
  const n = info.name.toLowerCase();
  if (/\.pdf$/.test(n)) return "pdf";
  if (/\.(docx?|odt|rtf)$/.test(n)) return "document";
  if (/\.(xlsx?|ods|csv|tsv)$/.test(n)) return "sheet";
  if (/\.(pptx?|odp|key)$/.test(n)) return "slides";
  if (/\.(zip|tar|gz|7z|rar)$/.test(n)) return "archive";
  if (info.mime.startsWith("audio/")) return "audio";
  if (info.mime.startsWith("video/")) return "video";
  if (/\.(py|ts|tsx|js|go|rs|java|c|cpp|sh|json|ya?ml|toml)$/.test(n)) return "code";
  if (info.mime.startsWith("text/") || /\.(md|txt)$/.test(n)) return "text";
  return "other";
}

function sizeWords(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(n < 10240 ? 1 : 0)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

function noteImage(label: string, id: string): string {
  const info = noteCtx?.file(id) ?? null;
  const alt = unescapeLabel(label) || info?.name || "";
  if (!info) return noteMissing(alt);
  const ratio = info.width && info.height ? ` style="aspect-ratio:${info.width} / ${info.height};--w:${info.width}px"` : "";
  return `<button type="button" class="note-img" data-note-image="${escape(id)}" aria-label="${escape(alt)}" title="${escape(alt)}"${ratio}><img alt="${escape(alt)}" data-note-src="${escape(id)}" decoding="async"/></button>`;
}

function noteLink(label: string, id: string): string {
  const info = noteCtx?.file(id) ?? null;
  const text = unescapeLabel(label) || info?.name || "";
  if (!info) return noteMissing(text);
  if (info.mime.startsWith("image/") && !label) return noteImage(label, id);
  return `<button type="button" class="note-file" data-note-file="${escape(id)}" title="${escape(info.name)}"><span class="file-tile sm" data-family="${fileFamily(info)}" aria-hidden="true">${iconSvg(fileTileIcon(fileFamily(info)), 14)}</span><span class="note-file-name">${escape(text)}</span><span class="note-file-size">${sizeWords(info.size)}</span></button>`;
}

function noteMissing(name: string): string {
  return `<span class="note-missing" title="${escape(t("notes.ref.missing"))}">${iconSvg("unlink", 13)}<span>${escape(name || t("notes.ref.missing"))}</span></span>`;
}

/** A heading's anchor: its words, lower-cased, spaces as dashes, letters of any script kept; a second
 *  heading with the same words gets `-2`, as GitHub numbers them. */
export function headingSlug(text: string, seen?: Map<string, number>): string {
  const base = text.toLowerCase().replace(/<[^>]*>/g, "").replace(/&[a-z]+;|&#\d+;/g, "").replace(/[^\p{L}\p{N}\s_-]/gu, "").trim().replace(/\s+/g, "-") || "section";
  if (!seen) return base;
  const n = (seen.get(base) ?? 0) + 1;
  seen.set(base, n);
  return n === 1 ? base : `${base}-${n}`;
}

// An address inside the app: /app, its segments, a query of plain characters (`&` arrives escaped)
// and a fragment that names a message or a settings row. Neither a segment nor the fragment ends in
// punctuation, so the full stop after an address in a sentence stays in the sentence.
// A segment may carry percent-escapes of bytes above 0x7F, which is how a Russian slug of an Atlas page
// travels; without them the link ended at the first escape and opened the wiki's front page. Only those
// bytes: an escaped dot or slash (%2e, %2f) would let a link climb out of /app once the browser decodes it.
const UNIT = "(?:[A-Za-z0-9_~-]|%[89A-Fa-f][0-9A-Fa-f])";
const SEGMENT = `${UNIT}+(?:\\.${UNIT}+)*`;
const APP_PATH = `/app(?:/${SEGMENT})*/?(?:\\?(?:[A-Za-z0-9_.~=%-]|&amp;)*)?(?:#[A-Za-z0-9_~%*:.-]*[A-Za-z0-9_~%*-])?`;
const APP_LINK = new RegExp(`\\[([^\\]]+)\\]\\((${APP_PATH})\\)`, "g");
const APP_BARE = new RegExp(`(^|[\\s(])(${APP_PATH})(?!\\.?[\\w/]|\\.\\.)`, "g");
const APP_PATH_WHOLE = new RegExp(`^${APP_PATH.replace("&amp;", "&")}$`);

function inline(s: string): string {
  const codes: string[] = [];
  const stash = (html: string) => {
    codes.push(html);
    return ` ${STASH}${codes.length - 1}${STASH} `;
  };
  // The sentinel is a private-use character nothing legitimately writes; text that carries it
  // could otherwise address a stashed element by number, so it is dropped before stashing.
  s = s.split(STASH).join("");
  s = s.replace(/`([^`\n]+)`/g, (_, c: string) => {
    // A place in the app quoted as code is still a place: models put paths in backticks by habit,
    // and a setting's address the reader cannot click is half an answer.
    const place = APP_PATH_WHOLE.test(c) ? c : null;
    return stash(place ? `<a href="${escape(place)}" data-app-link><code>${escape(c)}</code></a>` : `<code>${escape(c)}</code>`);
  });
  // A formula, after the code (a dollar quoted as code stays code) and before the emphasis, which
  // would read the underscores and stars of TeX as italics. See INLINE_MATH_RE for what counts.
  s = s.replace(INLINE_MATH_RE, (_, before: string, a?: string, b?: string) => before + stash(mathHtml((a ?? b) as string, false)));
  if (!noteCtx) s = s.replace(ANSWER_IMAGE_RE, (whole, label: string, address: string) => {
    const html = answerImage(unescapeLabel(label), address);
    return html ? stash(html) : whole;
  });
  if (noteCtx) {
    // A note's own references, before anything else reads the brackets as a plain link.
    s = s.replace(NOTE_IMAGE_RE, (_, label: string, a?: string, b?: string) => stash(noteImage(label, (a || b) as string)));
    s = s.replace(NOTE_LINK_RE, (_, label: string, a?: string, b?: string) => stash(noteLink(label, (a || b) as string)));
    // The editor's stand-in while a pasted file is on its way up.
    s = s.replace(UPLOADING_RE, (_, label: string) => stash(`<span class="note-uploading"><i aria-hidden="true"></i><span>${escape(unescapeLabel(label))}</span></span>`));
    // A picture from the web is not fetched: a note can be the agent's, and a picture's address is the
    // classic way to carry something out. It is a link the operator may open.
    s = s.replace(REMOTE_IMAGE_RE, (_, label: string, url: string) => stash(`<a class="note-remote" href="${escape(url)}" target="_blank" rel="noreferrer">${iconSvg("image", 13)}<span>${escape(unescapeLabel(label) || siteOf(url))}</span></a>`));
    s = s.replace(ANCHOR_LINK_RE, (_, label: string, slug: string) => stash(`<a href="#${escape(slug)}" data-note-anchor="${escape(slug)}">${escape(unescapeLabel(label))}</a>`));
  }
  // After the code stash, so a `[[name]]` quoted as code stays code; it becomes `[label](/app/…)`,
  // which the app-link rule below draws as a link the router opens.
  if (wikilinks) s = wikilinks(s);
  s = s.replace(TASK_MARK_RE, "");
  // After the code stash, so a tag quoted in backticks stays quoted, and before the escape, so the
  // tag itself never reaches the reader as markup.
  s = s.replace(EVIDENCE_RE, (whole, kind: string, raw: string) => {
    const chip = evidenceChip(kind, raw);
    if (chip === null) return whole;
    codes.push(chip);
    return ` ${STASH}${codes.length - 1}${STASH} `;
  });
  // Before the links: a citation is a link by its syntax, and read as one it would be a caret.
  s = s.replace(CITE_RUN_RE, (run) => {
    codes.push(citeChip(citationsIn(run)));
    return ` ${STASH}${codes.length - 1}${STASH} `;
  });
  s = escape(s);
  s = s.replace(/&lt;(\/?)(details|summary)&gt;/g, "<$1$2>");
  s = s.replace(/&lt;details open&gt;/g, "<details open>");
  s = s.replace(/\*\*(.+?)\*\*/g, "<b>$1</b>");
  s = s.replace(/__(.+?)__/g, "<b>$1</b>");
  s = s.replace(/(^|[^\w*])\*(?!\s)([^*\n]*?[^\s*])\*(?![\w*])/g, "$1<i>$2</i>");
  s = s.replace(/(^|[^\w_])_(?!\s)([^_\n]*?[^\s_])_(?![\w_])/g, "$1<i>$2</i>");
  s = s.replace(/~~(.+?)~~/g, "<s>$1</s>");
  s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noreferrer">$1</a>');
  // Only addresses inside the app are accepted as relative links, and opened by the app's own router:
  // an arbitrary relative path could turn model text into a request to an authenticated API endpoint,
  // and everything under /app is a screen, never the API. A segment cannot start with a dot, so no
  // `..` climbs out of it.
  s = s.replace(APP_LINK, (_, label: string, path: string) => `<a href="${path}" data-app-link>${label}</a>`);
  s = s.replace(/(^|[\s(])(https?:\/\/[^\s<)]+)/g, '$1<a href="$2" target="_blank" rel="noreferrer">$2</a>');
  // A bare address in the text — "open /app/settings/voice#asr.transcriber" — is a link as well.
  s = s.replace(APP_BARE, (_, before: string, path: string) => `${before}<a href="${path}" data-app-link>${path}</a>`);
  return s.replace(/ \uE000(\d+)\uE000 /g, (_, i) => codes[Number(i)]);
}

// A formula inside a sentence: $…$ the way Pandoc reads it, so a price is never one. The opening
// dollar is followed by a non-space, the closing one follows a non-space and is not followed by a
// digit: "$5 and $10" and "$5-$10" stay money. \(…\) is the other spelling models use.
const INLINE_MATH_RE = /(^|[^\\$\w])(?:\$(?![\s$])((?:\\.|[^$\\\n])+?)(?<![\s\\])\$(?![\d$\w])|\\\(((?:[^\n])+?)\\\))/g;
// A formula of its own: $$ on its own line (or the whole line), and \[ … \] the same way.
const DISPLAY_MATH_OPEN_RE = /^\s*(\$\$|\\\[)(.*)$/;

/** A formula as markup the math chunk draws when it arrives (hydrateRich); until then, and wherever
 *  it never does (a test, a page with no script), the source in monospace, which still reads. */
function mathHtml(tex: string, display: boolean): string {
  const source = escape(tex.trim());
  return display
    ? `<div class="math math-display" data-tex="${source}" role="math" aria-label="${source}">${source}</div>`
    : `<span class="math" data-tex="${source}" role="math" aria-label="${source}">${source}</span>`;
}

// A picture in an answer: ![words](address). The address is the model's, so it is drawn only by a
// route the app already trusts for it: a web address through the host's card-picture route (the
// browser never fetches it, see sources.tsx), a file Atlas keeps (raw:<id>) through Atlas's raw route,
// and a path among the conversation's files through the session's own file route. Anything else (a
// data: or javascript: address, another scheme) is not a picture and stays the text it was.
const ANSWER_IMAGE_RE = new RegExp(String.raw`!\[` + NOTE_ESC + String.raw`\]\(\s*<?([^)\s<>]+)>?(?:\s+"[^"\n]*")?\s*\)`, "g");
const RAW_ADDRESS_RE = /^raw:([0-9a-f]{8,64})$/;

function answerImage(label: string, address: string): string | null {
  let kind: "web" | "raw" | "file";
  let target = address;
  const raw = address.match(RAW_ADDRESS_RE);
  if (/^https?:\/\//i.test(address)) kind = "web";
  else if (raw) { kind = "raw"; target = raw[1]; }
  else if (/^[a-z][a-z0-9+.-]*:/i.test(address) || address.startsWith("//")) return null;
  else kind = "file";
  const name = label || (kind === "web" ? siteOf(address) : address.split("/").pop() || address);
  const open = escape(t("md.image.open", { name }));
  // A file of the conversation opens the way a cited file does: the session screen's viewer, with
  // the conversation's other pictures a swipe away. The others open in the app-wide viewer.
  const evidence = kind === "file" ? ` data-evidence="file" data-path="${escape(target)}"` : "";
  return `<button type="button" class="ans-img" data-img="${kind}" data-target="${escape(target)}"${evidence} aria-label="${open}" title="${escape(name)}"><img alt="${escape(name)}" decoding="async"/><span class="ans-img-name">${escape(name)}</span></button>`;
}

/** The site's mark: its first letter until the favicon arrives (rich hydration fills it in). */
function favicon(host: string, large = false): string {
  const letter = escape((host.match(/[\p{L}\p{N}]/u)?.[0] ?? "·").toUpperCase());
  return `<span class="fav${large ? " fav-lg" : ""}" data-host="${escape(host)}" aria-hidden="true">${letter}</span>`;
}

/** Citations side by side as one chip: the first site's mark and name, and how many more back the sentence. */
function citeChip(cites: Citation[]): string {
  const first = cites[0];
  const host = siteOf(first.url);
  const label = first.label || host;
  const more = cites.length > 1 ? `<span class="cite-more">+${cites.length - 1}</span>` : "";
  const urls = cites.map((c) => c.url).join(" ");
  const title = cites.map((c) => c.label || siteOf(c.url)).join(", ");
  return `<button type="button" class="cite" data-cite="${escape(urls)}" title="${escape(title)}" aria-label="${escape(t("rich.cite", { sites: title }))}">${favicon(host)}<span class="cite-label">${escape(label)}</span>${more}</button>`;
}

/** A card's address inside the app, `/app/…`, and the title to show for it. A `[[page]]` the screen's
 *  wikilink resolver knows counts as such an address, in `url:` or as the whole title: Atlas's answers name
 *  pages that way, and a card about a page that did not open the page was a card the reader had to go and
 *  search for. A title that was the link becomes the page's name, never a link inside the card's link. */
function inAppTarget(card: Card): { href: string; title: string } {
  const resolved = (raw: string): { href: string; label: string } | null => {
    const value = raw.trim().replace(/^<|>$/g, "");
    if (APP_PATH_WHOLE.test(value)) return { href: value, label: "" };
    if (!wikilinks || !/^\[\[[^\]\n]+\]\]$/.test(value)) return null;
    const link = wikilinks(value).match(/^\[([^\]]*)\]\((\/app\/[^)\s]+)\)$/);
    return link && APP_PATH_WHOLE.test(link[2]) ? { href: link[2], label: link[1] } : null;
  };
  const fromUrl = resolved(card.url);
  const fromTitle = resolved(card.title);
  const href = fromUrl?.href || fromTitle?.href || "";
  return { href, title: fromTitle ? fromTitle.label || card.title : card.title };
}

function cardHtml(card: Card): string {
  const url = webUrl(card.url);
  const inApp = url ? { href: "", title: card.title } : inAppTarget(card);
  const image = webUrl(card.image);
  const host = siteOf(url || image);
  const link = (cls: string, inner: string) => url ? `<a class="${cls}" href="${escape(url)}" target="_blank" rel="noreferrer">${inner}</a>`
    : inApp.href ? `<a class="${cls}" href="${escape(inApp.href)}" data-app-link>${inner}</a>` : `<span class="${cls}">${inner}</span>`;
  // The address is the model's, so the browser never fetches it: an injected page could have the
  // model write a picture whose address carries a secret. The picture has no src here; rich
  // hydration asks the host for it (/api/card-image, which drops the query string and checks the
  // site), and a picture the host will not fetch becomes the site's mark. A page of the app has no
  // site to show the mark of: its tile carries the title's first letter, as a person's avatar does.
  const letter = escape((inApp.title.match(/[\p{L}\p{N}]/u)?.[0] ?? "·").toUpperCase());
  const media = image
    ? link("rcard-media", `<img class="rcard-img" data-src="${escape(image)}" alt="" decoding="async" data-host="${escape(host)}"/>`)
    : host ? link("rcard-media rcard-tile", favicon(host, true))
    : inApp.href ? link("rcard-media rcard-tile rcard-page", `<span class="fav fav-lg" aria-hidden="true">${letter}</span>`) : "";
  // Inside a link the title's own marks stay but its links go: an anchor inside an anchor is not HTML.
  const titleText = inApp.href ? inline(inApp.title).replace(/<a\b[^>]*>|<\/a>/g, "") : inline(inApp.title);
  const title = inApp.title ? link("rcard-title", titleText) : "";
  const badge = card.badge ? `<span class="rcard-badge">${inline(card.badge)}</span>` : "";
  const head = title || badge ? `<div class="rcard-head">${title}${badge}</div>` : "";
  const meta = card.meta ? `<div class="rcard-meta">${inline(card.meta)}</div>` : "";
  const body = card.body ? `<div class="rcard-body">${renderMarkdown(card.body)}</div>` : "";
  const links = card.links ? `<div class="rcard-links">${inline(card.links)}</div>` : "";
  const note = card.note ? `<div class="rcard-note">${inline(card.note)}</div>` : "";
  return `<div class="rcard rcard-${card.kind}${media ? "" : " no-media"}${inApp.href ? " rcard-inapp" : ""}">${media}<div class="rcard-main">${head}${meta}${body}${links}${note}</div></div>`;
}

function flowNodeHtml(node: FlowNode): string {
  const known = node.icon ? flowIcon(node.icon) : null;
  const icon = known
    ? `<span class="flow-icon${known.tone ? ` tone-${known.tone}` : ""}">${iconSvg(known.name, 20)}</span>`
    : node.icon ? `<span class="flow-icon flow-emoji" aria-hidden="true">${escape(node.icon)}</span>` : "";
  const title = node.title ? `<span class="flow-title">${inline(node.title)}</span>` : "";
  const text = node.text ? `<span class="flow-text">${inline(node.text)}</span>` : "";
  return `<div class="flow-node${node.mark ? " is-mark" : ""}">${icon}${title}${text}</div>`;
}

function flowHtml(flow: Flow): string {
  const rows = flow.rows.map((row, index) => {
    const cells = row.nodes.map((node, at) => (at ? `<span class="flow-link${row.links[at - 1] ? "" : " is-none"}" aria-hidden="true">${row.links[at - 1]}</span>` : "") + flowNodeHtml(node));
    const before = index ? flow.steps[index - 1] : null;
    const step = before ? `<div class="flow-step"><span class="flow-arrow" aria-hidden="true">${before.arrow}</span>${before.label ? `<span class="flow-step-label">${inline(before.label)}</span>` : ""}</div>` : "";
    return `${step}<div class="flow-row" data-n="${row.nodes.length}">${cells.join("")}</div>`;
  });
  const known = flow.icon ? flowIcon(flow.icon) : null;
  const icon = known ? iconSvg(known.name, 18) : flow.icon ? `<span class="flow-emoji" aria-hidden="true">${escape(flow.icon)}</span>` : "";
  const head = flow.title || icon ? `<div class="flow-head">${icon}<span>${inline(flow.title)}</span></div>` : "";
  const note = flow.note ? `<div class="flow-note">${inline(flow.note)}</div>` : "";
  return `<figure class="flow">${head}<div class="flow-body">${rows.join("")}</div>${note}</figure>`;
}

type ListItem = { text: string; children: string[]; task?: boolean; checked?: boolean };

function indentOf(line: string): number {
  return (line.match(/^(\s*)/) as RegExpMatchArray)[1].length;
}

function renderList(lines: string[]): string {
  const ordered = /^\s*\d+[.)]\s/.test(lines[0]);
  const base = indentOf(lines[0]);
  const items: ListItem[] = [];
  for (const line of lines) {
    const indent = indentOf(line);
    const body = line.replace(/^\s*(?:[-*+]|\d+[.)])\s+/, "");
    if (indent > base && items.length) items[items.length - 1].children.push(line);
    else {
      const task = /^\[( |x|X)\]\s/.test(body);
      items.push({ text: task ? body.slice(4) : body, children: [], task, checked: task && /^\[(x|X)\]/.test(body) });
    }
  }
  const tag = ordered ? "ol" : "ul";
  const html = items
    .map((it) => {
      const line = it.task && noteCtx ? /^\uE001(\d+)\uE001/.exec(it.text)?.[1] : undefined;
      const check = !it.task ? ""
        // A note's box is a control: it names the source line it ticks (see TASK_MARK).
        : line !== undefined ? `<button type="button" class="check task-toggle${it.checked ? " on" : ""}" role="checkbox" aria-checked="${it.checked ? "true" : "false"}" aria-label="${escape(t(it.checked ? "notes.task.undo" : "notes.task.do"))}" data-task-line="${line}">${it.checked ? "✓" : ""}</button>`
        : `<span class="check${it.checked ? " on" : ""}">${it.checked ? "✓" : ""}</span>`;
      const kids = it.children.length ? renderList(it.children) : "";
      return `<li${it.task ? ' class="task"' : ""}>${check}${inline(it.text)}${kids}</li>`;
    })
    .join("");
  return `<${tag}>${html}</${tag}>`;
}

function renderTable(lines: string[]): string {
  const rows = lines.map((l) => l.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim()));
  if (rows.length < 2) return `<p>${inline(lines.join("\n")).replace(/\n/g, "<br/>")}</p>`;
  const align = rows[1].map((c) => (/^:-+:$/.test(c) ? "center" : /-+:$/.test(c) ? "right" : "left"));
  const head = `<tr>${rows[0].map((c, i) => `<th style="text-align:${align[i] ?? "left"}">${inline(c)}</th>`).join("")}</tr>`;
  const body = rows
    .slice(2)
    .map((r) => `<tr>${r.map((c, i) => `<td style="text-align:${align[i] ?? "left"}">${inline(c)}</td>`).join("")}</tr>`)
    .join("");
  return `<div class="tablewrap"><table><thead>${head}</thead><tbody>${body}</tbody></table></div>`;
}

// The copy control is a glyph, not the word: it sits in the head of every block and the word was
// the loudest thing in it. Two drawings, and the button's state says which one shows.
const COPY_GLYPH = '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 9h11v11H9zM15 9V4H4v11h5"/></svg>';
const DONE_GLYPH = '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 12l5 5 9-11"/></svg>';

/** A closed ```mermaid fence: the code card it always was, marked for diagrams.ts to draw. The two
 *  buttons show once the drawing is in (see the styles): back to the code, and the drawing large. */
function mermaidBlock(code: string): string {
  const source = escape(t("diagram.source"));
  const open = escape(t("diagram.open"));
  const buttons = `<button class="copy mermaid-toggle" data-mermaid-toggle="1" type="button" aria-label="${source}" title="${source}">${iconSvg("braces", 14)}</button><button class="copy mermaid-open" data-mermaid-open="1" type="button" aria-label="${open}" title="${open}">${iconSvg("expand", 14)}</button>`;
  return codeBlock(code, "mermaid", buttons).replace('<div class="codecard">', '<div class="codecard mermaid-card" data-mermaid="pending">');
}

/** The copy button of a code card; the composer's card draws the same one. */
export function copyButton(): string {
  const copy = escape(t("common.copy"));
  return `<button class="copy" data-copy="1" type="button" aria-label="${copy}" title="${copy}"><span class="glyph-copy">${COPY_GLYPH}</span><span class="glyph-done">${DONE_GLYPH}</span></button>`;
}

/**
 * A fenced block as a card: the label, the copy button, and the code coloured by its label. The code
 * scrolls sideways rather than wrapping, at every width: a wrapped line of code reads as two lines,
 * and a phone once broke "-quality 78" in the middle of the flag. The composer draws the same card
 * (codefield.tsx), so a message looks the same typed and sent.
 */
export function codeBlock(code: string, lang = "", buttons = ""): string {
  const label = lang || "text";
  const colours = code.split("\n").length > HIGHLIGHT_MAX_LINES ? "text" : langOfLabel(label);
  return `<div class="codecard"><div class="codehead"><span>${escape(label)}</span>${buttons}${copyButton()}</div><pre><code>${highlight(code, colours)}</code></pre></div>`;
}

const LIST_RE = /^\s*(?:[-*+]|\d+[.)])\s+/;
const TABLE_SEP_RE = /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/;

/**
 * The rendering of a message that is settled: keyed by the message's seq and the length of its
 * text, and checked against the text itself, so a turn that scrolls out of the window and back in
 * costs nothing. Only settled messages are put here; streaming text is parsed as it grows.
 */
const rendered = new Map<string, { text: string; html: string }>();
const RENDER_CACHE_MAX = 400;

export function renderCached(key: string, text: string): string {
  const k = `${key}:${text.length}:${wikilinks ? wikilinkGeneration : 0}`;
  const hit = rendered.get(k);
  if (hit && hit.text === text) return hit.html;
  const html = renderMarkdown(text);
  rendered.set(k, { text, html });
  if (rendered.size > RENDER_CACHE_MAX) {
    const oldest = rendered.keys().next();
    if (!oldest.done) rendered.delete(oldest.value);
  }
  return html;
}

export function renderMarkdown(text: string): string {
  const out: string[] = [];
  const lines = text.replace(/\r\n?/g, "\n").split("\n");
  let i = 0;
  const para: string[] = [];
  const flush = () => {
    if (para.length) {
      out.push(`<p>${inline(para.join("\n")).replace(/\n/g, "<br/>")}</p>`);
      para.length = 0;
    }
  };
  while (i < lines.length) {
    const line = lines[i];
    if (CARD_OPEN_RE.test(line)) {
      flush();
      // Cards one after another are one list: a ranked set of choices reads as a set, with a rule
      // between each two. An unclosed card runs to the end, which is what a card still streaming is.
      const cards: string[] = [];
      while (i < lines.length && CARD_OPEN_RE.test(lines[i])) {
        const open = lines[i].match(CARD_OPEN_RE) as RegExpMatchArray;
        const buf: string[] = [];
        i++;
        while (i < lines.length && !CARD_CLOSE_RE.test(lines[i])) buf.push(lines[i++]);
        i++;
        cards.push(cardHtml(parseCard(open[1], open[2], buf)));
        let next = i;
        while (next < lines.length && /^\s*$/.test(lines[next])) next++;
        if (next < lines.length && CARD_OPEN_RE.test(lines[next])) i = next;
      }
      out.push(`<div class="rcards">${cards.join("")}</div>`);
      continue;
    }
    const blockOpen = line.match(BLOCK_OPEN_RE);
    if (blockOpen) {
      flush();
      // Unclosed runs to the end, as a card and a flow do: that is the block still streaming.
      // It also ends before the first line that cannot be one of its rows: a block its writer did not close
      // must not take the rest of the answer for rows.
      const buf: string[] = [];
      i++;
      let afterBlank = false;
      while (i < lines.length && !BLOCK_CLOSE_RE.test(lines[i])) {
        if (!lines[i].trim()) afterBlank = true;
        else if (!blockRow(blockOpen[1], lines[i], afterBlank)) break;
        else afterBlank = false;
        buf.push(lines[i++]);
      }
      if (i < lines.length && BLOCK_CLOSE_RE.test(lines[i])) i++;
      const block = parseBlock(blockOpen[1], blockOpen[2], buf);
      if (block.items.length || block.title) out.push(blockHtml(block, inline));
      continue;
    }
    const flowOpen = line.match(FLOW_OPEN_RE);
    if (flowOpen) {
      flush();
      // An unclosed flow runs to the end, as a card does: that is a flow still streaming, and it is
      // drawn row by row as the rows arrive.
      const buf: string[] = [];
      i++;
      while (i < lines.length && !CARD_CLOSE_RE.test(lines[i])) buf.push(lines[i++]);
      i++;
      try {
        const flow = parseFlow(flowOpen[1], buf);
        if (flow.rows.length || flow.title || flow.note) out.push(flowHtml(flow));
      } catch {
        // The parser is written not to throw; should it ever, the reader still gets the words.
        out.push(codeBlock([line, ...buf].join("\n")));
      }
      continue;
    }
    const display = line.match(DISPLAY_MATH_OPEN_RE);
    if (display) {
      const close = display[1] === "$$" ? "$$" : "\\]";
      const rest = display[2];
      const end = rest.lastIndexOf(close);
      const buf: string[] = [];
      let closed = false;
      if (end >= 0 && rest.slice(end + close.length).trim() === "") {
        buf.push(rest.slice(0, end));
        closed = true;
        i++;
      } else {
        if (rest.trim()) buf.push(rest);
        let j = i + 1;
        while (j < lines.length) {
          const at = lines[j].lastIndexOf(close);
          if (at >= 0 && lines[j].slice(at + close.length).trim() === "") {
            buf.push(lines[j].slice(0, at));
            closed = true;
            break;
          }
          buf.push(lines[j]);
          j++;
        }
        // A formula still arriving stays a line of text until its closing mark comes: half of one is
        // an error on every token.
        if (closed) i = j + 1;
      }
      if (closed && buf.join("").trim()) {
        flush();
        out.push(mathHtml(buf.join("\n"), true));
        continue;
      }
      if (closed) continue;
    }
    const fence = line.match(/^\s*```([\w+#.-]*)\s*$/);
    if (fence) {
      flush();
      const buf: string[] = [];
      i++;
      while (i < lines.length && !/^\s*```\s*$/.test(lines[i])) buf.push(lines[i++]);
      // A diagram is drawn only once its fence has closed: half a mermaid source is a syntax error
      // on every token, and the reader would watch an error flicker until the model finished.
      const closed = i < lines.length;
      i++;
      const code = buf.join("\n");
      out.push(closed && fence[1].toLowerCase() === "mermaid" && code.trim() ? mermaidBlock(code) : codeBlock(code, fence[1]));
      continue;
    }
    if (/^\s*$/.test(line)) {
      flush();
      i++;
      continue;
    }
    const heading = line.match(/^(#{1,6})\s+(.*)$/);
    if (heading) {
      flush();
      const level = Math.min(heading[1].length + 1, 4);
      if (noteCtx) {
        const words = inline(heading[2]);
        const slug = headingSlug(words, noteCtx.slugs);
        const link = escape(t("notes.heading.link"));
        out.push(`<h${level} id="${escape(slug)}" class="note-heading">${words}<button type="button" class="note-anchor" data-note-heading="${escape(slug)}" aria-label="${link}" title="${link}">#</button></h${level}>`);
      } else out.push(`<h${level}>${inline(heading[2])}</h${level}>`);
      i++;
      continue;
    }
    if (/^\s*(-{3,}|\*{3,}|_{3,})\s*$/.test(line)) {
      flush();
      out.push("<hr/>");
      i++;
      continue;
    }
    if (/^\s*>/.test(line)) {
      flush();
      const buf: string[] = [];
      while (i < lines.length && /^\s*>/.test(lines[i])) buf.push(lines[i++].replace(/^\s*>\s?/, ""));
      out.push(`<blockquote>${renderMarkdown(buf.join("\n"))}</blockquote>`);
      continue;
    }
    if (/^\s*\|.*\|\s*$/.test(line) && i + 1 < lines.length && lines[i + 1].includes("|") && TABLE_SEP_RE.test(lines[i + 1])) {
      flush();
      const buf: string[] = [];
      while (i < lines.length && lines[i].includes("|") && /^\s*\|/.test(lines[i])) buf.push(lines[i++]);
      out.push(renderTable(buf));
      continue;
    }
    if (LIST_RE.test(line)) {
      flush();
      const buf: string[] = [];
      while (i < lines.length && (LIST_RE.test(lines[i]) || (/^\s{2,}\S/.test(lines[i]) && buf.length))) buf.push(lines[i++]);
      out.push(renderList(buf));
      continue;
    }
    if (/^\s*<\/?(details|summary)/.test(line)) {
      flush();
      out.push(inline(line.trim()));
      i++;
      continue;
    }
    para.push(line);
    i++;
  }
  flush();
  let html = out.join("");
  const opened = (html.match(/<details/g) ?? []).length;
  const closed = (html.match(/<\/details>/g) ?? []).length;
  if (opened > closed) html += "</details>".repeat(opened - closed);
  return html;
}

/** The task lines of a note: the source line of every list item with a box, outside fences and flows.
 *  A line inside a quote counts too, as the renderer draws it. */
export function noteTaskLines(text: string): number[] {
  const lines = text.replace(/\r\n?/g, "\n").split("\n");
  const found: number[] = [];
  let fence = false;
  let flow = false;
  lines.forEach((line, index) => {
    if (/^\s*```/.test(line)) fence = !fence;
    else if (!fence && FLOW_OPEN_RE.test(line)) flow = true;
    else if (flow && CARD_CLOSE_RE.test(line)) flow = false;
    else if (!fence && !flow && /^\s*(?:>\s?)*\s*(?:[-*+]|\d+[.)])\s+\[( |x|X)\]\s/.test(line)) found.push(index);
  });
  return found;
}

/**
 * A note, drawn by the answer renderer with what only a note has (see `NoteRender`). The source is
 * first marked: every task line carries its own line number after its box, so a tick in the drawing
 * names exactly the line it changes.
 */
export function renderNote(text: string, ctx: NoteRender): string {
  // A mark the text brought along could name a line it does not stand on; only ours count.
  const clean = text.split(TASK_MARK).join("");
  const lines = clean.replace(/\r\n?/g, "\n").split("\n");
  for (const index of noteTaskLines(clean)) lines[index] = lines[index].replace(/\[( |x|X)\]\s/, (box) => `${box}${TASK_MARK}${index}${TASK_MARK}`);
  const outer = noteCtx;
  noteCtx = { ...ctx, slugs: new Map() };
  try {
    return renderMarkdown(lines.join("\n"));
  } finally {
    noteCtx = outer;
  }
}

/** What a click on an evidence chip asks for; the session screen listens and opens the file or the run. */
export type EvidenceRequest = { kind: "file"; path: string; lines?: string } | { kind: "run"; id: string };

export const EVIDENCE_EVENT = "daedalus:evidence";

// Copy buttons, evidence chips and places in the app inside rendered markdown: one delegated handler for the whole app.
if (typeof document !== "undefined") {
  document.addEventListener("click", (e) => {
    const target = e.target as HTMLElement | null;
    const chip = target?.closest?.("button[data-evidence]") as HTMLButtonElement | null;
    if (chip) {
      const kind = chip.dataset.evidence;
      const detail: EvidenceRequest | null =
        kind === "file" && chip.dataset.path
          ? { kind: "file", path: chip.dataset.path, lines: chip.dataset.lines }
          : kind === "run" && chip.dataset.run
            ? { kind: "run", id: chip.dataset.run }
            : null;
      // From the chip itself, bubbling to the document: in the split view the pane the chip was pressed
      // in is the one that opens the file, and only the event's target says which pane that is.
      if (detail) chip.dispatchEvent(new CustomEvent<EvidenceRequest>(EVIDENCE_EVENT, { detail, bubbles: true }));
      return;
    }
    // A place in the app goes through the router, so the app stays open and Back returns to the
    // answer; a modified click is the reader asking for a new tab, and the browser does that itself.
    const place = target?.closest?.("a[data-app-link]") as HTMLAnchorElement | null;
    if (place) {
      if (e.defaultPrevented || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) return;
      e.preventDefault();
      // Imported when first needed: this module also renders where there is no window (the tests,
      // a worker), and the router reads the history the moment it loads.
      const href = place.getAttribute("href") ?? "/app";
      void import("./router").then(({ navigate }) => navigate(href));
      return;
    }
    const button = target?.closest?.("button[data-copy]") as HTMLButtonElement | null;
    if (!button) return;
    // A block whose text is not one <code> (an edit drawn as removed and added halves) carries
    // what to copy on the button itself.
    const code = button.dataset.copyText ?? button.closest(".codecard")?.querySelector("code")?.textContent ?? "";
    navigator.clipboard?.writeText(code).then(
      () => {
        button.dataset.state = "done";
        button.setAttribute("aria-label", t("common.copied"));
        setTimeout(() => {
          delete button.dataset.state;
          button.setAttribute("aria-label", t("common.copy"));
        }, 1200);
      },
      () => undefined,
    );
  });
}
