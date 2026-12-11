// What the app knows of an artifact: the host's records as the API sends them and the geometry of
// the view a design's canvas is looked at through. The design's index itself (canvas.json) is read
// in canvas/doc.ts. Pure functions only, so a test loads them without a browser.

import type { Activity, ToolItem } from "../turns";
import type { Artboard } from "./canvas/doc";

export { boardName, fileName, parseDesign, type Artboard, type CanvasElement, type DesignIndex, type DesignPage } from "./canvas/doc";

export type ArtifactType = "page" | "design";

export type Artifact = {
  id: string;
  type: ArtifactType | string;
  title: string;
  session_id: string | null;
  project_id: string | null;
  /** The live version; 0 while nothing was written yet. */
  version: number;
  created_at: string;
  updated_at: string;
  link: string;
  /** A link to it is out: anyone who holds the link can open it. */
  shared?: boolean;
};

export type VersionFile = { path: string; sha256: string; size: number; content_type: string };

/** Version 0, before anything was written, has no author and no time. */
export type Version = { n: number; author: "agent" | "operator" | string | null; label: string | null; session_id?: string | null; created_at?: string | null; files?: VersionFile[] };

export type ArtifactDetail = { artifact: Artifact; version: Version };

export type FrameAnswer = { base: string; expires_at: string | number; version?: number };

/** The bridge's envelope (support.js and the app speak it both ways). */
export const BRIDGE = 1;

// -- geometry -----------------------------------------------------------------------------------

export type Box = { x: number; y: number; w: number; h: number };
export type View = { x: number; y: number; zoom: number };

export const ZOOM_MIN = 0.05;
export const ZOOM_MAX = 4;

export function clampZoom(zoom: number): number {
  return Math.min(ZOOM_MAX, Math.max(ZOOM_MIN, zoom));
}

/** The name strip above an artboard is drawn in screen units, above its top edge. */
export const STRIP_H = 24;

export function bounds(boxes: readonly Box[]): Box | null {
  if (!boxes.length) return null;
  let x1 = Infinity;
  let y1 = Infinity;
  let x2 = -Infinity;
  let y2 = -Infinity;
  for (const box of boxes) {
    x1 = Math.min(x1, box.x);
    y1 = Math.min(y1, box.y);
    x2 = Math.max(x2, box.x + box.w);
    y2 = Math.max(y2, box.y + box.h);
  }
  return { x: x1, y: y1, w: x2 - x1, h: y2 - y1 };
}

/** The view that shows `box` whole in a `width`×`height` window with `pad` pixels around it, never
 *  closer than 1:1: a single phone frame fitted into a desktop window is a phone frame, not a poster. */
export function fitView(box: Box | null, width: number, height: number, pad: number, foot = 0): View {
  if (!box || width <= 0 || height <= 0) return { x: width / 2, y: height / 2, zoom: 1 };
  // The strip above the topmost artboard is drawn in screen pixels and needs its room too; `foot`
  // is the room something lying over the bottom of the window takes (the tools' bar).
  const top = pad + STRIP_H;
  const room = Math.max(1, height - top - pad - foot);
  const zoom = clampZoom(Math.min(1, (width - pad * 2) / Math.max(1, box.w), room / Math.max(1, box.h)));
  return { zoom, x: width / 2 - (box.x + box.w / 2) * zoom, y: top + room / 2 - (box.y + box.h / 2) * zoom };
}

/** The view after zooming by `factor` around a point of the window: the point under it stays there. */
export function zoomAround(view: View, factor: number, px: number, py: number): View {
  const zoom = clampZoom(view.zoom * factor);
  return { zoom, x: px - ((px - view.x) / view.zoom) * zoom, y: py - ((py - view.y) / view.zoom) * zoom };
}

/** The part of the canvas the window shows, in canvas units, grown by `inflate` of its size on each
 *  side. */
export function visibleRect(view: View, width: number, height: number, inflate = 0): Box {
  const w = width / view.zoom;
  const h = height / view.zoom;
  return { x: -view.x / view.zoom - w * inflate, y: -view.y / view.zoom - h * inflate, w: w * (1 + inflate * 2), h: h * (1 + inflate * 2) };
}

export function intersects(a: Box, b: Box): boolean {
  return a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;
}

/** How many artboards run live at once at most. Each is a page with its own scripts; a design of
 *  forty screens zoomed out to fit would otherwise start forty documents to draw specks. */
export const LIVE_MAX = 12;

/**
 * The artboards that get a live frame: those inside the window grown by half its size each way, the
 * ones nearest its middle first, at most `max`. The rest are drawn as a plain card with their name.
 */
export function liveBoards(boards: readonly Artboard[], view: View, width: number, height: number, max = LIVE_MAX): Set<string> {
  if (width <= 0 || height <= 0) return new Set();
  const area = visibleRect(view, width, height, 0.5);
  const cx = area.x + area.w / 2;
  const cy = area.y + area.h / 2;
  const near = boards.filter((board) => intersects(area, board)).map((board) => ({ path: board.path, d: Math.hypot(board.x + board.w / 2 - cx, board.y + board.h / 2 - cy) }));
  near.sort((a, b) => a.d - b.d);
  return new Set(near.slice(0, max).map((item) => item.path));
}

/** The scale a frame of `w`×`h` is shown at to fit a room of `width`×`height`: never above 1, as a
 *  page drawn larger than its pixels is only blurrier. */
export function fitScale(w: number, h: number, width: number, height: number): number {
  if (w <= 0 || h <= 0 || width <= 0 || height <= 0) return 1;
  return Math.min(1, width / w, height / h);
}

// -- files and frames ---------------------------------------------------------------------------

/**
 * The address an artboard (or a page's index) is loaded from. The base is the live one, which stays
 * the same from version to version; the query names what the frame's content was made from (its
 * own bytes and every file it may share with the others: styles, scripts, pictures), so a version
 * that changed one artboard reloads that one and leaves the frames beside it as they are, and a
 * change to a shared stylesheet reloads them all.
 */
export function frameSrc(base: string, path: string, files: readonly VersionFile[]): string {
  const own = files.find((file) => file.path === path)?.sha256 ?? "";
  const shared = files.filter((file) => file.path !== path && file.path !== "canvas.json" && !/\.html?$/i.test(file.path)).map((file) => file.sha256).sort().join("");
  const key = `${own.slice(0, 12)}${shared ? `.${shortHash(shared)}` : ""}`;
  const encoded = path.split("/").map(encodeURIComponent).join("/");
  return `${base}${encoded}${key ? `?h=${key}` : ""}`;
}

/** A short, stable digest of a string (FNV-1a), for a query that only has to change when it does. */
export function shortHash(value: string): string {
  let hash = 0x811c9dc5;
  for (let i = 0; i < value.length; i += 1) {
    hash ^= value.charCodeAt(i);
    hash = Math.imul(hash, 0x01000193);
  }
  return (hash >>> 0).toString(36);
}

// -- links in the conversation ------------------------------------------------------------------

const LINK = /\/app\/artifacts\/([A-Za-z0-9_-]{1,64})(?![A-Za-z0-9_-])/g;

/** Every artifact a text links to (`/app/artifacts/<id>`), once each, in the order they appear. */
export function artifactIds(value: string): string[] {
  const out: string[] = [];
  for (const match of value.matchAll(LINK)) if (!out.includes(match[1])) out.push(match[1]);
  return out;
}

/** The artifact tools whose results only look things up: a list of every artifact the chat has is not
 *  a card for each of them under the answer. */
const LOOKUPS = new Set(["ArtifactList", "ArtifactRead"]);

/**
 * The artifacts a turn's tool calls made or changed, by the link their results carry: one card each,
 * the latest call's position kept, drawn as soon as the call returns. A call that failed or is still
 * running is not a link to anything yet.
 */
export function turnArtifacts(items: readonly Activity[]): string[] {
  const out: string[] = [];
  for (const item of items) {
    if (item.kind !== "tool" || item.running || item.error || !item.name.startsWith("Artifact") || LOOKUPS.has(item.name)) continue;
    for (const id of artifactIds((item as ToolItem).result ?? "")) {
      const at = out.indexOf(id);
      if (at >= 0) out.splice(at, 1);
      out.push(id);
    }
  }
  return out;
}

/** The list's address for one scope, or every artifact. */
export function listKey(scope: { session?: string | null; project?: string | null } = {}): string {
  if (scope.session) return `/api/artifacts?session_id=${encodeURIComponent(scope.session)}`;
  if (scope.project) return `/api/artifacts?project_id=${encodeURIComponent(scope.project)}`;
  return "/api/artifacts";
}

export function typeIcon(type: string): "shapes" | "globe" | "file" {
  return type === "design" ? "shapes" : type === "page" ? "globe" : "file";
}

/** The address that opens the artifact in the chat's panel: the chat's own, with the tab named. */
export function besideChat(id: string, location: { pathname: string; search: string }): string | null {
  if (!/^\/app\/agents\/[^/]+\/?$/.test(location.pathname)) return null;
  const query = new URLSearchParams(location.search);
  for (const name of ["tab", "path", "lines", "sub", "task", "canvas"]) query.delete(name);
  query.set("panel", "artifacts");
  query.set("artifact", id);
  return `${location.pathname}?${query.toString()}`;
}
