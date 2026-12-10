// Navigation state lives in the URL: /app/agents/<id>, /app/inbox, /app/settings/models.
// Opening a detail pushes history, so the browser's Back, Android's back gesture and Telegram's
// BackButton all return to where the reader came from, and a reload lands on the same screen.

import { useEffect, useState } from "react";
import { anchorHash, parseAnchor } from "./anchor";

export const BASE = "/app";

export type Screen = "agents" | "companion" | "inbox" | "board" | "terminals" | "harnesses" | "changes" | "schedules" | "calendar" | "canvas" | "artifacts" | "services" | "memory" | "usage" | "health" | "settings" | "orchestration" | "atlas" | "browser" | "page" | "primitives";

export const SCREENS: Screen[] = ["agents", "companion", "inbox", "board", "terminals", "harnesses", "changes", "schedules", "calendar", "artifacts", "services", "memory", "usage", "health", "settings"];
/** Orchestration is a mode of its own rather than a destination of the menu: the sidebar's mode
 *  menu (the drawer's on a phone) goes there, and so does everything that belongs to it. The primitives page
 *  is reached by its address only: it shows the parts the screens are drawn from. `canvas` is no screen
 *  any more: its address only sends an old link on to the whiteboard the canvas became. */
const INNER: Screen[] = ["orchestration", "atlas", "browser", "primitives", "canvas"];

/** Orchestration mode's home on a desktop: the main orchestrator's chat. */
export const ORCHESTRATION = `${BASE}/orchestration`;
/** On a phone, which has no left column, the list the left column holds on a desktop: orchestration's
 *  home there. */
export const ORCHESTRATION_LIST = `${BASE}/orchestration/projects`;

/** Atlas mode's home: the conversation with the assistant, with the day beside it. */
export const ATLAS = `${BASE}/atlas`;

/** Every place of the mode by its name, and the address it lives at: the six destinations, with the tabs of
 *  Memory and Sources under theirs. */
export const ATLAS_PLACES = {
  chat: "chat", pages: "memory/pages", kinds: "memory/kinds", graph: "memory/graph", journal: "memory/journal",
  people: "people", timeline: "timeline", incoming: "sources/incoming", all: "sources/all", telegram: "sources/telegram", vault: "sources/vault", settings: "settings",
} as const;
export type AtlasPlace = keyof typeof ATLAS_PLACES;

/** An Atlas address, `/app/atlas/<place>/<what>`: a page by its slug under `pages`, a drop by its id under
 *  `incoming`, a kind under `kinds`, a person under `people`. `query` carries the rest (the graph's focus). */
export function atlasPath(place: AtlasPlace, what?: string | null, query?: Record<string, string | null | undefined>): string {
  let p = `${ATLAS}/${ATLAS_PLACES[place]}`;
  if (what) p += `/${encodeURIComponent(what)}`;
  return withQuery(p, query);
}

/** The mode's addresses before it was the assistant, and where each lives now: a saved link or a bookmark
 *  still lands on the same thing. */
export const ATLAS_MOVED: Record<string, AtlasPlace> = { drop: "incoming", wiki: "pages", kinds: "kinds", graph: "graph", lint: "journal" };

/** The desktop's page of projects: a table in the conversation's place, where a phone opens the
 *  projects sheet instead. A query on the start screen rather than a screen of its own, because it is
 *  Agents mode's and keeps the mode's column beside it. */
export const PROJECTS_PAGE = `${BASE}/agents?view=projects`;

export type Route = {
  screen: Screen;
  /** The session open on the agents screen. */
  session: string | null;
  /** A second session beside the first (wide screens). */
  with: string | null;
  /** The settings section, a board task, an inbox entry, the terminal shown full screen… */
  detail: string | null;
  /** The project orchestration mode is focused on: /app/orchestration/project/<id>/<page>. */
  project: string | null;
  /** Which of the project's pages: team, board, journal… Null is the project's home, its orchestrator. */
  page: string | null;
  /** What a project page is about: the session of /app/project/<id>/s/<session>, or the staff
   *  member of /app/project/<id>/staff/<member>. */
  inner: string | null;
  query: URLSearchParams;
};

const ALIASES: Record<string, Screen> = { sessions: "agents", proposals: "changes", cron: "schedules" };

export function parse(pathname = window.location.pathname, search = window.location.search): Route {
  let path = canonical(pathname).split("?")[0];
  path = path.startsWith(BASE) ? path.slice(BASE.length) : path;
  path = path.replace(/^\/+|\/+$/g, "");
  const [head, ...rest] = path.split("/").map(decodeURIComponent);
  const query = new URLSearchParams(search);
  // A page the agent published lives under /app/p/<slug>: a segment of its own, so no slug can ever
  // take a screen's address.
  const screen = head === "p" ? "page" : ([...SCREENS, ...INNER] as string[]).includes(head) ? (head as Screen) : ALIASES[head] ?? "agents";
  const detail = rest[0] || null;
  if (screen === "atlas") {
    // The view (drop, wiki, kinds, graph, chat, sources, lint) and what it is about: a slug, a drop.
    return { screen, session: null, with: null, detail, project: null, page: null, inner: rest.slice(1).join("/") || null, query };
  }
  if (screen === "orchestration") {
    if (detail === "project") {
      const page = rest[2] || null;
      return { screen, session: null, with: null, detail: null, project: rest[1] || null, page, inner: page === "s" || page === "staff" ? rest[3] || null : null, query };
    }
    return { screen, session: null, with: null, detail, project: null, page: null, inner: null, query };
  }
  return { screen, session: screen === "agents" ? detail : null, with: screen === "agents" ? query.get("with") : null, detail: screen === "agents" ? null : detail, project: null, page: null, inner: null, query };
}

/** A custom page inside the app: /app/p/<slug>, the slug in the route's `detail`. */
export function pagePath(slug: string): string {
  return `${BASE}/p/${encodeURIComponent(slug)}`;
}

export function pathFor(screen: Screen, detail?: string | null, query?: Record<string, string | null | undefined>): string {
  // The page screen's address is /app/p/<slug> (see parse), never /app/page.
  let p = `${BASE}/${screen === "page" ? "p" : screen}`;
  if (detail) p += `/${encodeURIComponent(detail)}`;
  return withQuery(p, query);
}

const PROJECT = `${ORCHESTRATION}/project`;

/** One of a project's pages. */
export function projectPagePath(projectId: string, page: string, query?: Record<string, string | null | undefined>): string {
  return withQuery(`${PROJECT}/${encodeURIComponent(projectId)}/${encodeURIComponent(page)}`, query);
}

/** A project's home in its focus mode: the orchestrator's chat, or the way to switch one on. */
export function projectHome(projectId: string, query?: Record<string, string | null | undefined>): string {
  return withQuery(`${PROJECT}/${encodeURIComponent(projectId)}`, query);
}

/** A session of a project, opened without leaving the project's focus mode. */
export function projectSessionPath(projectId: string, sessionId: string, query?: Record<string, string | null | undefined>): string {
  return withQuery(`${PROJECT}/${encodeURIComponent(projectId)}/s/${encodeURIComponent(sessionId)}`, query);
}

/** A command-line staff member's view inside the project: its terminal or its Feed, its messages, its requests. */
export function projectStaffPath(projectId: string, staffId: string, query?: Record<string, string | null | undefined>): string {
  return withQuery(`${PROJECT}/${encodeURIComponent(projectId)}/staff/${encodeURIComponent(staffId)}`, query);
}

/**
 * The address a link means, in the shape the app uses now.
 *
 * The host writes `/app/project/<id>/…` and `/app/main` into notifications, pushes and Telegram
 * messages, and those already sent keep their words: a tap on one weeks later must still land in
 * orchestration mode, where a project and the main chat now live. Everything else is returned as it came.
 *
 * A hash (`#m<seq>`, the message the link is about) is set aside and put back: left in, it stopped
 * `/app/main#m5` from being recognised at all, and the main chat's rewrite would have eaten it.
 */
export function canonical(path: string): string {
  const cut = path.indexOf("#");
  const hash = cut < 0 ? "" : path.slice(cut);
  const bare = cut < 0 ? path : path.slice(0, cut);
  const m = /^\/app\/(project|main)(?=\/|\?|$)(.*)$/.exec(bare);
  if (!m) return path;
  if (m[1] === "project") return `${PROJECT}${m[2]}${hash}`;
  // The main chat is orchestration's home; whatever followed it (the panel's query) goes along.
  return `${ORCHESTRATION}${m[2].replace(/^\/[^?]*/, "")}${hash}`;
}

function withQuery(path: string, query?: Record<string, string | null | undefined>): string {
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(query ?? {})) if (v) qs.set(k, v);
  const s = qs.toString();
  return s ? `${path}?${s}` : path;
}

/** The new-chat screen with its composer in Agent mode, starting in `project` when one is named: where
 *  every "New agent" leads, since the composer took over what the new-agent window asked. */
export function newAgentPath(project?: string | null): string {
  return pathFor("agents", null, { agent: "1", in: project || undefined });
}

export function sessionPath(id: string, beside?: string | null): string {
  return pathFor("agents", id, { with: beside ?? undefined });
}

const listeners = new Set<() => void>();

function emit() {
  for (const l of listeners) l();
}

/** Each entry the app pushes carries its depth; the entry the document started on is depth 0. */
type HistoryState = { d: number } | null;
let depth = ((window.history.state as HistoryState)?.d ?? 0) as number;
if ((window.history.state as HistoryState)?.d === undefined) {
  try {
    window.history.replaceState({ d: 0 }, "", window.location.href);
  } catch {
    /* a sandboxed frame */
  }
}

/**
 * Goes to an address inside the app. `keepHash` is for a redirect — a plain session address moving to
 * where the session lives, an old address rewritten — which is the same link read correctly: the
 * message it pointed at (`#m<seq>`) goes along. Lost there, a link to a message in an orchestrator's
 * chat opened at the chat's end, as if it pointed at nothing.
 */
export function navigate(path: string, opts: { replace?: boolean; keepHash?: boolean } = {}): void {
  path = canonical(path);
  if (opts.keepHash && !path.includes("#")) path += window.location.hash;
  // A path without a hash is compared without one: going where the reader already is does not take
  // away the message they were sent to.
  const current = window.location.pathname + window.location.search + (path.includes("#") ? window.location.hash : "");
  if (current === path) return;
  // A layer's entry (the phone's open drawer) is not a place: going somewhere from inside it takes
  // its entry's place, so Back from the destination returns to the page under the layer instead of
  // to the same page with the layer gone. Every row of the drawer is an ordinary link or button of
  // the sidebar, so the rule lives here rather than in each of them.
  if (opts.replace || inLayer()) window.history.replaceState({ d: depth }, "", path);
  else {
    depth += 1;
    window.history.pushState({ d: depth }, "", path);
  }
  emit();
}

/**
 * An entry for a layer that Back closes, at the address the reader is already on: the phone's drawer.
 * It counts as depth like any other entry, so a destination chosen inside the layer replaces it
 * (`navigate(path, { replace: true })`) and Back from there returns to the page under the drawer,
 * not to the drawer. `inLayer` says whether the entry on top is still the layer's.
 */
export function pushLayer(): void {
  depth += 1;
  try {
    window.history.pushState({ d: depth, layer: true }, "", window.location.href);
  } catch {
    /* a sandboxed frame: the layer still closes by every other means */
  }
}

export function inLayer(): boolean {
  return !!(window.history.state as { layer?: boolean } | null)?.layer;
}

/** Back when there is an app entry to go back to; the given fallback otherwise (a fresh load, a deep link). */
export function back(fallback: string): void {
  if (depth > 0) window.history.back();
  else navigate(fallback, { replace: true });
}

window.addEventListener("popstate", () => {
  depth = (window.history.state as HistoryState)?.d ?? 0;
  emit();
});

/**
 * The message the address points at (`#m<seq>`), or null. It changes when the app navigates, when
 * the reader goes Back to an entry with another hash, and when a link on the page sets one.
 */
export function useAnchor(): number | null {
  const [seq, setSeq] = useState<number | null>(() => parseAnchor(window.location.hash));
  useEffect(() => {
    const on = () => setSeq(parseAnchor(window.location.hash));
    listeners.add(on);
    window.addEventListener("hashchange", on);
    return () => {
      listeners.delete(on);
      window.removeEventListener("hashchange", on);
    };
  }, []);
  return seq;
}

/** Writes the message the reader was taken to into the address, so a reload or a copied address
 *  opens it again. Replaced, not pushed, and nobody is told: the screen that calls this has already
 *  gone there, and Back should leave the chat rather than step through every hit that was opened. */
export function markAnchor(seq: number): void {
  try {
    window.history.replaceState(window.history.state, "", window.location.pathname + window.location.search + anchorHash(seq));
  } catch {
    /* a sandboxed frame */
  }
}

export function useRoute(): Route {
  const [route, setRoute] = useState<Route>(() => parse());
  useEffect(() => {
    const on = () => setRoute(parse());
    listeners.add(on);
    return () => {
      listeners.delete(on);
    };
  }, []);
  return route;
}

/** Legacy addresses still reach the right screen: /app/#settings, /app/?startapp=session_<id>
 *  (and `browser_<id>`, the same session with its Browser tab),
 *  /app/project/<id>. A bare /app opens the mode this device was last in, orchestration at
 *  `orchestrationHome` (the main chat on a desktop, the list on a phone). */
export function migrateLegacyLocation(startParam?: string | null, mode?: "agents" | "orchestration" | "atlas", orchestrationHome = ORCHESTRATION): void {
  const here = window.location.pathname + window.location.search;
  if (canonical(here) !== here) {
    navigate(canonical(here), { replace: true, keepHash: true });
    return;
  }
  if ((mode === "orchestration" || mode === "atlas") && /^\/app\/?$/.test(window.location.pathname) && !window.location.hash && !startParam) {
    navigate((mode === "atlas" ? ATLAS : orchestrationHome) + window.location.search, { replace: true });
    return;
  }
  // Only the bare app address ever named a screen by its fragment. Read on any page, the fragment that
  // names a row of Settings (`/app/settings/notifications#memory`, a field's anchor that happens to be
  // a screen's name) took the reader to that screen instead of the row.
  const hash = /^\/app\/?$/.test(window.location.pathname) ? window.location.hash.replace(/^#/, "") : "";
  if (hash && ((SCREENS as string[]).includes(hash) || ALIASES[hash])) {
    navigate(pathFor(ALIASES[hash] ?? (hash as Screen)), { replace: true });
    return;
  }
  const m = startParam ? /^session_([A-Za-z0-9_-]+)$/.exec(startParam) : null;
  if (m) {
    navigate(sessionPath(m[1]), { replace: true });
    return;
  }
  // "The browser needs you" in Telegram opens the session with its Browser tab: a start parameter
  // carries only letters, digits, _ and -, so the panel cannot travel as a query.
  const b = startParam ? /^browser_([A-Za-z0-9_-]+)$/.exec(startParam) : null;
  if (b) navigate(sessionPath(b[1]) + "?panel=browser", { replace: true });
}

/** Scroll offsets of the list screens, restored when the reader comes back. */
const scrolls = new Map<string, number>();
export function rememberScroll(key: string, top: number): void {
  scrolls.set(key, top);
}
export function recallScroll(key: string): number {
  return scrolls.get(key) ?? 0;
}
