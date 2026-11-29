// How the Atlas screens read and write the host: the keys of every read, the hooks that keep them
// current from the event stream, and the pure rules (wikilinks, a drop's progress, the colour of a
// cluster) that a test answers without a browser.
//
// Events say "look again" and nothing more: a drop's event carries its status, not its trace, so the
// drop is read again; a page's event invalidates the page and the lists. While the stream is down the
// reads poll instead, faster for a drop that is still being compiled.

import { useEffect, useMemo, useRef, useState } from "react";
import { api } from "../api";
import { onEvent, useStreamUp } from "../events";
import { DICT, t } from "../i18n";
import { invalidate, peek, prime, useQuery } from "../store";
import type { AtlasStatus, Cluster, Drop, DropSource, DropStatus, Kind, NodeLite, Page, RawItem } from "./types";

export const STATUS_KEY = "/api/atlas/status";
export const LINKS_KEY = "/api/atlas/links";
export const DROPS_KEY = "/api/atlas/drops?limit=30";
export const nodeKey = (slug: string) => `/api/atlas/nodes/${encodeURIComponent(slug)}`;
export const revisionsKey = (slug: string) => `${nodeKey(slug)}/revisions?limit=50`;

/** The listing of pages for a filter: one key per filter, so each list keeps its own cache. */
export function nodesKey(filter: { kind?: string | null; cluster?: string | null; sensitivity?: string | null; q?: string; sort?: "updated" | "title"; limit?: number; since?: string | null; archived?: boolean }): string {
  const params = new URLSearchParams();
  if (filter.kind) params.set("kind", filter.kind);
  if (filter.cluster) params.set("cluster", filter.cluster);
  if (filter.sensitivity) params.set("sensitivity", filter.sensitivity);
  if (filter.q) params.set("q", filter.q);
  if (filter.since) params.set("since", filter.since);
  if (filter.archived) params.set("archived", "1");
  params.set("sort", filter.sort ?? "updated");
  params.set("limit", String(filter.limit ?? 200));
  return `/api/atlas/nodes?${params}`;
}

/** The mode's counts, the Archivist's state, the clusters and the recent pages: the column's one read. */
export function useAtlasStatus() {
  const live = useStreamUp();
  return useQuery<AtlasStatus>(STATUS_KEY, { pollMs: live ? 120000 : 30000, staleMs: 5000 });
}

/** Every live page by slug, title and alias: what a `[[wikilink]]` is resolved against. */
export function useLinks() {
  const query = useQuery<{ items: NodeLite[]; version: string }>(LINKS_KEY, { staleMs: 60000 });
  const index = useMemo(() => linkIndex(query.data?.items ?? []), [query.data]);
  return { ...query, index };
}

/** A cluster's colour: its token when it is one of the eight, otherwise one picked by its id so the
 *  same cluster is always drawn the same. */
const COLOURS = ["orange", "green", "blue", "violet", "rose", "teal", "amber", "slate"];
export function clusterColour(cluster: Pick<Cluster, "id" | "color_token"> | null | undefined): string {
  if (!cluster) return "var(--fg-3)";
  if (COLOURS.includes(cluster.color_token)) return `var(--staff-${cluster.color_token})`;
  let h = 0;
  for (const ch of cluster.id) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  return `var(--staff-${COLOURS[h % COLOURS.length]})`;
}

/** How a title is compared: case, ё and the spaces around it do not matter. */
export function foldTitle(text: string): string {
  return text.trim().toLowerCase().replace(/ё/g, "е").replace(/\s+/g, " ");
}

export type LinkIndex = Map<string, NodeLite>;

/** Slug first, then title, then alias: a page whose title is another's alias still wins by its title. */
export function linkIndex(items: NodeLite[]): LinkIndex {
  const index: LinkIndex = new Map();
  for (const item of items) for (const alias of item.aliases ?? []) if (!index.has(foldTitle(alias))) index.set(foldTitle(alias), item);
  for (const item of items) index.set(foldTitle(item.title), item);
  for (const item of items) index.set(foldTitle(item.slug), item);
  return index;
}

const WIKILINK = /(?<!!)\[\[([^\]|#\n]+?)(#[^\]|\n]+)?(?:\|([^\]\n]+))?\]\]/g;

/** The page's Markdown with every `[[target|label]]` made an ordinary link the renderer draws: a page
 *  that exists links to itself, one that does not to an address that offers to create it. Code is left
 *  alone, as the host's own parser leaves it. */
export function resolveWikilinks(body: string, index: LinkIndex): string {
  const parts = body.split(/(```[\s\S]*?```|`[^`\n]*`)/g);
  return parts.map((part, i) => (i % 2 ? part : part.replace(WIKILINK, (_, target: string, _heading: string | undefined, label: string | undefined) => {
    const found = index.get(foldTitle(target));
    // A link written by its slug ([[some-page]]) reads as the page's title: the slug is an address, not a name.
    const named = label ?? (found && found.slug === target.trim() ? found.title : target);
    const shown = named.trim().replace(/[[\]]/g, "");
    if (found) return `[${shown}](/app/atlas/memory/pages/${encodeURIComponent(found.slug)})`;
    return `[${shown}](/app/atlas/memory/pages?create=${encodeURIComponent(target.trim())})`;
  }))).join("");
}

/** The slugs a body links to, resolved; what the page's "links here" side checks against. */
export function linkedSlugs(body: string, index: LinkIndex): string[] {
  const out = new Set<string>();
  for (const match of body.matchAll(WIKILINK)) {
    const found = index.get(foldTitle(match[1]));
    if (found) out.add(found.slug);
  }
  return [...out];
}

/** Whether a drop is still moving: the page polls such a drop while the event stream is down. */
export function dropMoving(status: DropStatus): boolean {
  return status === "queued" || status === "processing";
}

/** Merges a fresh copy of one drop into a page of the stream, newest first, without moving the rest.
 *  An optimistic row (its id is the client's) is replaced by the host's copy that echoes it. */
export function mergeDrop(list: Drop[], drop: Drop, replaces?: string): Drop[] {
  // An older copy never replaces a newer one. The send's own answer (the drop as it was queued) can arrive
  // after the event of its filing has already been read: written over that, a filed drop stayed "queued"
  // with no further event to correct it, which a real-host check caught on a two-file drop.
  const held = list.find((d) => d.id === drop.id);
  if (held && held.updated_at && drop.updated_at && held.updated_at > drop.updated_at) return list;
  const without = list.filter((d) => d.id !== drop.id && d.id !== replaces);
  const at = without.findIndex((d) => d.created_at < drop.created_at);
  if (at < 0) return [...without, drop];
  return [...without.slice(0, at), drop, ...without.slice(at)];
}

/** What a raw item is, for how it is drawn. */
export function rawKind(raw: Pick<RawItem, "mime" | "name">): "image" | "audio" | "pdf" | "video" | "text" | "file" {
  const mime = raw.mime.toLowerCase();
  if (mime.startsWith("image/")) return "image";
  if (mime.startsWith("audio/")) return "audio";
  if (mime.startsWith("video/")) return "video";
  if (mime === "application/pdf" || raw.name.toLowerCase().endsWith(".pdf")) return "pdf";
  if (mime.startsWith("text/")) return "text";
  return "file";
}

/** The first address in a text: a pasted link is drawn as a card. */
export function firstUrl(text: string): string | null {
  const match = /https?:\/\/[^\s<>"']+/.exec(text);
  return match ? match[0].replace(/[.,;:!?)»]+$/, "") : null;
}

const blobs = new Map<string, Promise<string>>();

/** A raw item's bytes as a blob URL: an <img> or <audio> cannot send the auth header, and inside
 *  Telegram there is no cookie. Kept for the page's life, since the bytes of a raw item never change. */
export function rawBlob(url: string): Promise<string> {
  let found = blobs.get(url);
  if (!found) {
    found = api.fetch(url).then(async (response) => {
      if (!response.ok) throw new Error(String(response.status));
      return URL.createObjectURL(await response.blob());
    });
    found.catch(() => blobs.delete(url));
    blobs.set(url, found);
  }
  return found;
}

/** The blob URL of a raw item once fetched, null meanwhile, "" when it could not be had. */
export function useRawBlob(url: string | null): string | null {
  const [src, setSrc] = useState<string | null>(null);
  useEffect(() => {
    if (!url) return;
    let alive = true;
    setSrc(null);
    rawBlob(url).then((u) => alive && setSrc(u), () => alive && setSrc(""));
    return () => {
      alive = false;
    };
  }, [url]);
  return src;
}

/** One drop at a time is read again per event: the trace is in the drop, not in the event. */
const pending = new Map<string, number>();
function refetchDrop(id: string): void {
  if (pending.has(id)) return;
  pending.set(id, window.setTimeout(() => {
    pending.delete(id);
    void api.get<Drop>(`/api/atlas/drops/${encodeURIComponent(id)}`).then((drop) => {
      const listed = peek<{ items: Drop[]; next: string | null }>(DROPS_KEY);
      if (listed) prime(DROPS_KEY, { ...listed, items: mergeDrop(listed.items, drop) });
    }).catch(() => undefined);
  }, 150));
}

let wired = 0;
let unwire: (() => void) | null = null;

/** The mode's event wiring, held while any Atlas screen is mounted (the column is, in the mode). */
export function useAtlasEvents(): void {
  useEffect(() => {
    wired += 1;
    if (wired === 1) {
      let timer: number | undefined;
      const statusSoon = () => {
        if (timer) return;
        timer = window.setTimeout(() => {
          timer = undefined;
          invalidate(STATUS_KEY);
        }, 300);
      };
      const offs = [
        onEvent(["atlas.drop.updated"], (event) => {
          const id = String(event.payload.drop_id ?? "");
          if (id) refetchDrop(id);
          if (event.payload.status === "done") {
            invalidate("/api/atlas/nodes?");
            invalidate(LINKS_KEY);
          }
          statusSoon();
        }),
        onEvent(["atlas.node.changed"], (event) => {
          const slug = String(event.payload.slug ?? "");
          if (slug) invalidate(nodeKey(slug));
          invalidate("/api/atlas/nodes?");
          invalidate(LINKS_KEY);
          statusSoon();
        }),
        onEvent(["atlas.graph.changed"], () => {
          invalidate("/api/atlas/graph");
          invalidate("/api/atlas/clusters");
          statusSoon();
        }),
        onEvent(["atlas.lint.ready"], () => {
          invalidate("/api/atlas/lint");
          statusSoon();
        }),
      ];
      unwire = () => {
        for (const off of offs) off();
        if (timer) window.clearTimeout(timer);
      };
    }
    return () => {
      wired -= 1;
      if (wired === 0) {
        unwire?.();
        unwire = null;
      }
    };
  }, []);
}

/** The stream of drops: the first page from the cache key the events prime, older pages appended. */
export function useDrops() {
  const live = useStreamUp();
  const first = useQuery<{ items: Drop[]; next: string | null }>(DROPS_KEY, { pollMs: live ? 60000 : 10000, staleMs: 2000 });
  const moving = (first.data?.items ?? []).filter((d) => dropMoving(d.status)).map((d) => d.id);
  const key = moving.join(",");
  const ref = useRef(moving);
  ref.current = moving;
  // A drop being compiled fills in quickly where no event will say so: poll just those drops.
  useEffect(() => {
    if (live || !key) return;
    const timer = window.setInterval(() => ref.current.forEach(refetchDrop), 1500);
    return () => window.clearInterval(timer);
  }, [live, key]);
  return first;
}

/** Posts a drop: text, files and a recorded note in one form, with the upload's progress. `source` is
 *  where it was dropped from: the app's own stream, or the desktop's Quick Drop window. */
export function postDrop(text: string, files: File[], clientId: string, onProgress?: (fraction: number) => void, source: DropSource = "app"): Promise<{ drop: Drop; client_id: string }> {
  const form = new FormData();
  if (text.trim()) form.append("text", text);
  for (const file of files) form.append("files", file, file.name);
  form.append("client_id", clientId);
  form.append("source", source);
  return api.upload<{ drop: Drop; client_id: string }>("/api/atlas/drops", form, onProgress);
}

/** Puts a drop the host answered into the stream's cache at once, ahead of any event. */
export function primeDrop(drop: Drop, replaces?: string): void {
  const listed = peek<{ items: Drop[]; next: string | null }>(DROPS_KEY) ?? { items: [], next: null };
  prime(DROPS_KEY, { ...listed, items: mergeDrop(listed.items, drop, replaces) });
}

/** The stream read again from the host: after a failed send, its optimistic row must go. */
export function invalidateAll(): void {
  const listed = peek<{ items: Drop[]; next: string | null }>(DROPS_KEY);
  if (listed) prime(DROPS_KEY, { ...listed, items: listed.items.filter((d) => !d.id.startsWith("local-")) });
  invalidate(DROPS_KEY);
}

/** Counts of the ten kinds, read from the status; zero for a kind the host has none of. */
export function kindCount(status: AtlasStatus | undefined, kind: Kind): number {
  return status?.kinds?.[kind] ?? 0;
}

export type { Page };

/** A word the host sends in English, said in the reader's language by its id when the app knows the
 *  id, and as the host wrote it otherwise: a clarification's option, a step of a drop's trace. */
export function byId(prefix: string, id: string | null | undefined, fallback: string): string {
  const key = `${prefix}.${id ?? ""}`;
  return id && DICT[key] ? t(key) : fallback;
}
