// What a rich answer needs once it is on the page: site marks and card pictures fetched through the
// host, a card picture that failed replaced by its site's mark, the popover of a citation chip, and
// the turn's sources — the button under the answer and the panel it opens.

import { createElement, memo, useEffect, useMemo, useState } from "react";
import { api } from "./api";
import { iconSvg } from "./icons";
import { renderMarkdown } from "./md";
import { RawHtml } from "./rawhtml";
import { inShare } from "./visit";
import { plural, t } from "./i18n";
import { Icon } from "./icons";
import { type Search, type TurnSources, type WebSource, knownSource, rememberSources, siteOf, sourceCount, turnSources, type SourceTool } from "./rich";

// ── site marks ──────────────────────────────────────────────────────────────────────────────

// One request per site for the whole app, answered by the host from its own cache. The bytes come
// back as a blob because the request must carry the credential, which an <img src> cannot (inside
// Telegram the credential is a header). A site with no mark resolves to null and keeps its letter.
const marks = new Map<string, Promise<string | null>>();

export function faviconUrl(host: string): Promise<string | null> {
  // A live link's door opens no route that is not the session's own, and a site's mark is not: the
  // visitor's page keeps the site's letter, which is what any site with no mark gets.
  if (inShare()) return Promise.resolve(null);
  const known = marks.get(host);
  if (known) return known;
  const asked = fetch(`/api/favicon?host=${encodeURIComponent(host)}`, { headers: api.authHeaders() })
    .then(async (response) => (response.ok && (response.headers.get("content-type") ?? "").startsWith("image/") ? URL.createObjectURL(await response.blob()) : null))
    .catch(() => null);
  marks.set(host, asked);
  return asked;
}

// A card's picture, through the host for the same reason and the one more that matters: the address
// is the model's, and fetched by the browser it was a way for an injected page to have the operator's
// browser send a secret out. One request per address for the whole app.
const pictures = new Map<string, Promise<string | null>>();

export function cardImageUrl(address: string): Promise<string | null> {
  if (inShare()) return Promise.resolve(null);
  const known = pictures.get(address);
  if (known) return known;
  const asked = fetch(`/api/card-image?url=${encodeURIComponent(address)}`, { headers: api.authHeaders() })
    .then(async (response) => (response.ok && (response.headers.get("content-type") ?? "").startsWith("image/") ? URL.createObjectURL(await response.blob()) : null))
    .catch(() => null);
  pictures.set(address, asked);
  return asked;
}

/** A card picture that will not come: the site's mark takes its place. */
function toTile(img: HTMLImageElement): void {
  const host = img.dataset.host ?? "";
  const tile = document.createElement("span");
  tile.className = "fav fav-lg";
  tile.dataset.host = host;
  tile.setAttribute("aria-hidden", "true");
  tile.textContent = (host.match(/[\p{L}\p{N}]/u)?.[0] ?? "·").toUpperCase();
  img.parentElement?.classList.add("rcard-tile");
  img.replaceWith(tile);
  if (host) paint(tile);
}

function load(img: HTMLImageElement): void {
  const address = img.dataset.src;
  if (!address) return;
  void cardImageUrl(address).then((url) => {
    if (!img.isConnected) return;
    if (url) img.src = url;
    else toTile(img);
  });
}

// Asked for as soon as the card is drawn. An observer of the screen cannot stand in for the
// browser's own lazy loading here: a card scrolled out of the conversation's column is clipped by
// it and never counts as near the screen, so the pictures of earlier cards never came. The host
// answers a picture it has seen from its disk, so a chat opened again costs it nothing.
function watch(img: HTMLImageElement): void {
  if (img.dataset.asked) return;
  img.dataset.asked = "1";
  load(img);
}

function paint(mark: HTMLElement): void {
  const host = mark.dataset.host;
  if (!host || mark.dataset.painted) return;
  mark.dataset.painted = "1";
  void faviconUrl(host).then((url) => {
    if (!url) return;
    mark.style.backgroundImage = `url("${url}")`;
    mark.classList.add("has-mark");
  });
}

// The diagram module is fetched with the first mermaid fence the reader meets, like the renderer it
// loads in turn; once here it is called synchronously, which is what keeps a drawing in place while
// the message around it streams (see diagrams.ts).
let diagrams: typeof import("./diagrams") | null = null;

// ── an answer's pictures and formulas ──────────────────────────────────────────────────────

// A picture of an answer as a blob address, one request per picture for the whole app: a web address
// through the host's card-picture route (cardImageUrl), a file Atlas keeps through its raw route, a
// file of the conversation through the session's file route. Each request carries the credential,
// which an <img src> cannot.
const answerPictures = new Map<string, Promise<string | null>>();

function blobOf(url: string): Promise<string | null> {
  const known = answerPictures.get(url);
  if (known) return known;
  const asked = api.fetch(url)
    .then(async (response) => (response.ok && (response.headers.get("content-type") ?? "").startsWith("image/") ? URL.createObjectURL(await response.blob()) : null))
    .catch(() => null);
  answerPictures.set(url, asked);
  return asked;
}

const rawRoute = (id: string, thumb: boolean) => `/api/atlas/raw/${encodeURIComponent(id)}${thumb ? "?variant=thumb" : ""}`;

/** Where the picture of a conversation's file is read from: the session screen marks its conversation
 *  with its file route and its folder, and a path outside that folder has no address there. */
function fileRoute(button: HTMLElement, path: string): string | null {
  const place = button.closest<HTMLElement>("[data-files-base]");
  const base = place?.dataset.filesBase;
  if (!base) return null;
  const root = (place?.dataset.workspace ?? "").replace(/\/+$/, "");
  const rel = !path.startsWith("/") ? path.replace(/^\.\//, "") : root && path.startsWith(root + "/") ? path.slice(root.length + 1) : null;
  return rel ? `${base}/download?path=${encodeURIComponent(rel)}` : null;
}

function pictureOf(button: HTMLElement, thumb: boolean): Promise<string | null> {
  const kind = button.dataset.img;
  const target = button.dataset.target ?? "";
  if (inShare()) return Promise.resolve(null);
  if (kind === "web") return cardImageUrl(target);
  if (kind === "raw") return blobOf(rawRoute(target, thumb));
  const route = fileRoute(button, target);
  return route ? blobOf(route) : Promise.resolve(null);
}

/** A picture that will not come. A web address becomes a link the reader may open; a file Atlas keeps
 *  that is not a picture (a document) becomes a tile that opens it; a file of the conversation keeps its
 *  name, and its press still opens the file where it can be opened. */
function pictureMissing(button: HTMLElement): void {
  const kind = button.dataset.img;
  const target = button.dataset.target ?? "";
  const name = button.title || target;
  const label = `<span class="ans-file-name">${escapeText(name)}</span>`;
  if (kind === "web") {
    const link = document.createElement("a");
    link.className = "note-remote";
    link.href = target;
    link.target = "_blank";
    link.rel = "noreferrer";
    link.innerHTML = `${iconSvg("image", 13)}${label}`;
    button.replaceWith(link);
    return;
  }
  button.classList.add("ans-file");
  button.innerHTML = `${iconSvg(kind === "raw" ? "file" : "image", 14)}${label}`;
}

function showPicture(button: HTMLElement): void {
  if (button.dataset.asked) return;
  button.dataset.asked = "1";
  const img = button.querySelector("img");
  void pictureOf(button, true).then((url) => {
    if (!button.isConnected) return;
    if (url && img) {
      img.src = url;
      button.classList.add("ready");
    } else pictureMissing(button);
  });
}

// The math renderer and its stylesheet are a chunk of their own, fetched with the first formula the
// reader meets; until then the formula reads as its source.
let katex: typeof import("katex").default | null = null;
let katexAsked = false;

function drawFormulas(root: HTMLElement): void {
  if (!katex) {
    if (katexAsked) return;
    katexAsked = true;
    void Promise.all([import("katex"), import("katex/dist/katex.min.css")]).then(([module]) => {
      katex = module.default;
      document.querySelectorAll<HTMLElement>(".math[data-tex]:not([data-drawn])").forEach(drawFormula);
    }).catch(() => { katexAsked = false; });
    return;
  }
  root.querySelectorAll<HTMLElement>(".math[data-tex]:not([data-drawn])").forEach(drawFormula);
}

function drawFormula(element: HTMLElement): void {
  if (!katex) return;
  element.dataset.drawn = "1";
  try {
    // No trust and no macros of the model's beyond TeX's own: \href and \url stay text, so a formula
    // cannot carry a link out of the answer.
    katex.render(element.dataset.tex ?? "", element, { displayMode: element.classList.contains("math-display"), throwOnError: false, trust: false, maxExpand: 200 });
  } catch {
    element.textContent = element.dataset.tex ?? "";
  }
}

/** Fill the site marks and draw the diagrams of markup just written into the page. Cheap when there are none. */
export function hydrateRich(root: HTMLElement): void {
  root.querySelectorAll<HTMLElement>(".fav[data-host]").forEach(paint);
  root.querySelectorAll<HTMLImageElement>("img.rcard-img[data-src]").forEach(watch);
  root.querySelectorAll<HTMLElement>("button.ans-img").forEach(showPicture);
  if (root.querySelector(".math[data-tex]")) drawFormulas(root);
  if (diagrams) diagrams.hydrateDiagrams(root);
  else if (root.querySelector(".codecard[data-mermaid]")) {
    void import("./diagrams").then((module) => {
      diagrams = module;
      if (root.isConnected) module.hydrateDiagrams(root);
    });
  }
}

/** Text an agent wrote, drawn as its answer in the chat is: the same renderer and the same hydration (site
 *  marks, card pictures, an answer's pictures, formulas, diagrams). For what shows an agent's words outside
 *  the conversation itself: a helper's report on its card, a teammate's turn, a schedule's last answer. */
export const RichText = memo(function RichText({ text, className = "" }: { text: string; className?: string }) {
  const html = useMemo(() => renderMarkdown(text), [text]);
  return <RawHtml className={className} html={html} onWritten={hydrateRich} />;
});

// ── the citation popover ────────────────────────────────────────────────────────────────────

let pop: HTMLDivElement | null = null;
let popFor: HTMLElement | null = null;
let hoverTimer = 0;

function closePop(): void {
  pop?.remove();
  pop = null;
  popFor = null;
}

function escapeText(s: string): string {
  return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

function openPop(chip: HTMLElement): void {
  if (popFor === chip) return;
  closePop();
  const urls = (chip.dataset.cite ?? "").split(" ").filter(Boolean);
  if (!urls.length) return;
  const rows = urls.map((url) => {
    const source = knownSource(url);
    const host = siteOf(url);
    const letter = escapeText((host.match(/[\p{L}\p{N}]/u)?.[0] ?? "·").toUpperCase());
    const title = source.title || url.replace(/^https?:\/\/(?:www\.)?/, "");
    return `<a class="cite-pop-row" href="${escapeText(url)}" target="_blank" rel="noreferrer"><span class="cite-pop-site"><span class="fav" data-host="${escapeText(host)}" aria-hidden="true">${letter}</span>${escapeText(host)}</span><span class="cite-pop-title">${escapeText(title)}</span></a>`;
  });
  pop = document.createElement("div");
  pop.className = "cite-pop";
  pop.setAttribute("role", "dialog");
  pop.setAttribute("aria-label", t("rich.sources.title"));
  pop.innerHTML = rows.join("");
  document.body.appendChild(pop);
  popFor = chip;
  hydrateRich(pop);
  // Under the chip, kept inside the window; above it when there is no room below.
  const box = chip.getBoundingClientRect();
  const width = Math.min(320, window.innerWidth - 16);
  pop.style.width = `${width}px`;
  pop.style.left = `${Math.max(8, Math.min(box.left, window.innerWidth - width - 8))}px`;
  const below = box.bottom + 6;
  const height = pop.getBoundingClientRect().height;
  pop.style.top = `${below + height > window.innerHeight - 8 ? Math.max(8, box.top - height - 6) : below}px`;
  pop.addEventListener("mouseenter", () => window.clearTimeout(hoverTimer));
  pop.addEventListener("mouseleave", () => { hoverTimer = window.setTimeout(closePop, 200); });
}

if (typeof document !== "undefined") {
  // A tap opens and closes the popover; a pointer that can hover opens it on hover as well, and the
  // popover stays while the pointer is over the chip or the popover itself.
  document.addEventListener("click", (e) => {
    const target = e.target as HTMLElement | null;
    const chip = target?.closest?.("button.cite") as HTMLElement | null;
    if (chip) {
      e.preventDefault();
      if (popFor === chip) closePop();
      else openPop(chip);
      return;
    }
    if (pop && !pop.contains(target)) closePop();
  });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") closePop(); });
  document.addEventListener("scroll", (e) => { if (pop && !pop.contains(e.target as Node)) closePop(); }, true);
  const hovers = typeof window !== "undefined" && window.matchMedia?.("(hover: hover)").matches;
  if (hovers) {
    document.addEventListener("mouseover", (e) => {
      const chip = (e.target as HTMLElement | null)?.closest?.("button.cite") as HTMLElement | null;
      if (!chip) return;
      window.clearTimeout(hoverTimer);
      hoverTimer = window.setTimeout(() => openPop(chip), 250);
    });
    document.addEventListener("mouseout", (e) => {
      const chip = (e.target as HTMLElement | null)?.closest?.("button.cite") as HTMLElement | null;
      if (!chip || chip.contains(e.relatedTarget as Node | null)) return;
      window.clearTimeout(hoverTimer);
      if (popFor === chip) hoverTimer = window.setTimeout(closePop, 200);
    });
  }
  // A picture in an answer opens full size in the app's viewer. A file of the conversation is not
  // here: it carries an evidence mark, and the session screen opens it with its other pictures.
  document.addEventListener("click", (e) => {
    const button = (e.target as HTMLElement | null)?.closest?.("button.ans-img") as HTMLElement | null;
    if (!button || button.dataset.evidence) return;
    e.preventDefault();
    if (button.classList.contains("ans-file")) {
      if (button.dataset.img === "raw") void blobOf(rawRoute(button.dataset.target ?? "", false)).then((url) => url && window.open(url, "_blank", "noopener"));
      else if (button.dataset.img === "raw" || !button.dataset.img) return;
      return;
    }
    void openViewer(button);
  });
  // A card's picture that did not load: the site's mark takes its place. Error events do not
  // bubble, so this listens in the capture phase.
  document.addEventListener("error", (e) => {
    const img = e.target as HTMLElement | null;
    if (!(img instanceof HTMLImageElement) || !img.classList.contains("rcard-img")) return;
    toTile(img);
  }, true);
}

/** The full picture in the app's viewer, mounted on its own: an answer is drawn in a chat, a note, a
 *  helper's card or a side window, and none of them has to carry a viewer for its pictures. */
async function openViewer(button: HTMLElement): Promise<void> {
  const url = await pictureOf(button, false);
  if (!url) return;
  const [{ MediaViewer }, { createRoot }] = await Promise.all([import("./media"), import("react-dom/client")]);
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  const name = button.title || button.dataset.target || "";
  const close = () => { root.unmount(); host.remove(); button.focus(); };
  root.render(createElement(MediaViewer, { items: [{ key: url, kind: "image", name, filename: name, url, download: url }], start: 0, onClose: close }));
}

// ── the turn's sources ──────────────────────────────────────────────────────────────────────

/** A site's mark as a component, for the panel and the button. */
export const Fav = memo(function Fav({ url, large = false }: { url: string; large?: boolean }) {
  const host = siteOf(url);
  const [mark, setMark] = useState<string | null>(null);
  useEffect(() => {
    let gone = false;
    if (host) void faviconUrl(host).then((found) => { if (!gone) setMark(found); });
    return () => { gone = true; };
  }, [host]);
  return (
    <span className={`fav ${large ? "fav-lg" : ""} ${mark ? "has-mark" : ""}`} style={mark ? { backgroundImage: `url("${mark}")` } : undefined} aria-hidden="true">
      {(host.match(/[\p{L}\p{N}]/u)?.[0] ?? "·").toUpperCase()}
    </span>
  );
});

/** A turn's sources, and the popover's knowledge of their titles kept up to date. */
export function useTurnSources(answer: string, activity: readonly SourceTool[]): TurnSources {
  const sources = useMemo(() => turnSources(answer, activity), [answer, activity]);
  useEffect(() => rememberSources(sources), [sources]);
  return sources;
}

/** "12 sources" with the first sites' marks stacked, under an answer that read or cited the web. */
export function SourcesButton({ sources, onOpen }: { sources: TurnSources; onOpen: () => void }) {
  const count = sourceCount(sources);
  if (!count) return null;
  const firsts = [...sources.cited, ...sources.more].filter((s, i, all) => all.findIndex((o) => siteOf(o.url) === siteOf(s.url)) === i).slice(0, 3);
  return (
    <button type="button" className="sources-button" onClick={onOpen} aria-label={plural("rich.sources.count", count)}>
      <span className="sources-stack">{firsts.map((source) => <Fav key={source.url} url={source.url} />)}</span>
      <span>{plural("rich.sources.count", count)}</span>
    </button>
  );
}

function SourceRow({ source }: { source: WebSource }) {
  const host = siteOf(source.url);
  return (
    <a className="source-row" href={source.url} target="_blank" rel="noreferrer">
      <span className="source-site"><Fav url={source.url} />{host}</span>
      <span className="source-title">{source.title || source.url.replace(/^https?:\/\/(?:www\.)?/, "")}</span>
      {source.snippet && <span className="source-snippet">{source.snippet}</span>}
    </a>
  );
}

function SearchRow({ search }: { search: Search }) {
  return (
    <div className="source-search">
      <Icon name="search" size={14} />
      <span className="source-search-text">
        <span className="source-search-label">{t("rich.sources.searched")}</span>
        <span className="source-search-query">{search.query}</span>
      </span>
      <span className="source-search-count">{search.count}</span>
    </div>
  );
}

/** The sources panel: what the answer cites, what else the turn read, and the searches it made. */
export function SourcesPanel({ sources }: { sources: TurnSources | null }) {
  const [all, setAll] = useState(false);
  if (!sources || (!sourceCount(sources) && !sources.searches.length)) return <div className="empty">{t("rich.sources.none")}</div>;
  const MORE_SHOWN = 8;
  const more = all ? sources.more : sources.more.slice(0, MORE_SHOWN);
  return (
    <div className="sources-panel">
      {sources.cited.length > 0 && (
        <section>
          <h4 className="sources-head">{t("rich.sources.cited")}</h4>
          {sources.cited.map((source) => <SourceRow key={source.url} source={source} />)}
        </section>
      )}
      {sources.more.length > 0 && (
        <section>
          <h4 className="sources-head">{sources.cited.length ? t("rich.sources.more") : t("rich.sources.read")}</h4>
          {more.map((source) => <SourceRow key={source.url} source={source} />)}
          {!all && sources.more.length > MORE_SHOWN && (
            <button type="button" className="sources-all" onClick={() => setAll(true)}>{plural("rich.sources.rest", sources.more.length - MORE_SHOWN)}</button>
          )}
        </section>
      )}
      {sources.searches.length > 0 && (
        <section>
          <h4 className="sources-head">{t("rich.sources.searches")}</h4>
          {sources.searches.map((search, index) => <SearchRow key={`${index}-${search.query}`} search={search} />)}
        </section>
      )}
    </div>
  );
}
