// The app's side of the bridge to an artifact's frames: support.js inside each frame says when the
// page is ready (with its title, size and the tweaks it offers), reports its errors and, while the
// canvas is choosing elements, says which element the pointer chose, the words typed into one, and
// the keys and the wheel it would otherwise keep from the canvas, where the elements comments are
// pinned to are, the words highlighted in it and a link to follow; the app sends it tweak values, the
// mode, the elements to report the place of and the editor's changes. Messages are `{dae: 1, type, …}` over postMessage, and only a message whose source
// is the very frame this component made is read: the frames run on another origin under a sandbox
// without `allow-same-origin`, so their origin is the opaque "null" and says nothing about who sent it.

import { forwardRef, useCallback, useEffect, useImperativeHandle, useMemo, useRef, useState, type CSSProperties } from "react";
import type { LiveElement } from "./editor";
import { BRIDGE } from "./model";
import type { Address } from "./source";

export type TweakEditor = { editor: string; default?: unknown; label?: string; options?: unknown[]; min?: number; max?: number; step?: number; unit?: string };
export type TweakSpec = Record<string, TweakEditor>;
/** A value as the page takes it: a range's number gets its unit there, a boolean becomes 1 or 0. */
export type TweakValue = string | number | boolean;
export type TweakValues = Record<string, TweakValue>;

export type BridgeReady = { type: "ready"; title: string; size: { w: number; h: number } | null; tweaks: TweakSpec | null };
export type BridgeError = { type: "error"; message: string; source: string; line: number | null };
/** What the pointer chose in the page: every chosen element, and the page's description of the last. */
/** Where a press landed in the page's window, with the page's scroll at that moment. */
export type BridgePoint = { x: number; y: number; sx: number; sy: number };
export type BridgeSelect = { type: "select"; items: Address[]; live: LiveElement | null; /** Chosen by a press in the page, not at the app's asking. */ pointer: boolean; point: BridgePoint | null };
export type BridgeText = { type: "text"; tid: number; path: string; text: string };
export type BridgeKey = { type: "key"; key: string; code: string; ctrl: boolean; shift: boolean; alt: boolean };
/** The wheel over a page being pointed at, in the page's own pixels from its top left corner. */
export type BridgeWheel = { type: "wheel"; dx: number; dy: number; unit: number; ctrl: boolean; x: number; y: number };
export type BridgeRect = { type: "rect"; items: { tid: number; path: string; rect: Box }[] };
/** Where each element the app pins a comment to is now; no box for an address that names nothing. */
export type BridgePins = { type: "pins"; items: { tid: number; path: string; rect: Box | null }[]; scroll: { x: number; y: number } };
export type BridgeWords = { type: "words"; text: string };
/** A link the page did not follow itself: the `href` as written, for the app to resolve. */
export type BridgeNavigate = { type: "navigate"; href: string };
export type BridgeEdit = BridgeSelect | BridgeText | BridgeKey | BridgeWheel | BridgeRect | BridgePins | BridgeWords | BridgeNavigate;
export type BridgeMessage = BridgeReady | BridgeError | BridgeEdit;

export type Box = { x: number; y: number; w: number; h: number };

/** The sandbox every artifact frame gets: scripts and forms run, popups open (and leave the sandbox, so
 *  a link the page opens is an ordinary tab), and nothing is same-origin with anything. */
export const FRAME_SANDBOX = "allow-scripts allow-forms allow-popups allow-popups-to-escape-sandbox";

/** The most errors one frame keeps: a page that throws on every animation frame must not grow the
 *  app's memory with it. */
export const ERRORS_KEPT = 20;

function record(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : null;
}

function box(value: unknown): Box {
  const rect = record(value) ?? {};
  const n = (key: string) => (Number.isFinite(Number(rect[key])) ? Number(rect[key]) : 0);
  return { x: n("x"), y: n("y"), w: n("w"), h: n("h") };
}

function address(value: unknown): Address | null {
  const item = record(value);
  if (!item || !Number.isInteger(item.tid) || (item.tid as number) < 0 || typeof item.path !== "string" || !/^\d+(\/\d+)*$/.test(item.path)) return null;
  return { tid: item.tid as number, path: item.path, ...(typeof item.tagName === "string" ? { tag: item.tagName } : {}) };
}

/** A message from a frame, read into one the app knows, or null for anything else. */
export function readBridge(data: unknown): BridgeMessage | null {
  const message = record(data);
  if (!message || message.dae !== BRIDGE) return null;
  if (message.type === "select") {
    const primary = address(message);
    const items = (Array.isArray(message.selection) ? message.selection : []).map(address).filter((item): item is Address => !!item);
    const pointer = message.pointer === true;
    const at = record(message.point);
    const n = (key: string) => (at && Number.isFinite(Number(at[key])) ? Number(at[key]) : 0);
    const point = at ? { x: n("x"), y: n("y"), sx: n("sx"), sy: n("sy") } : null;
    if (!primary || !items.length) return { type: "select", items: [], live: null, pointer, point };
    const computed = record(message.computed) ?? {};
    const parent = record(message.parent);
    return {
      type: "select",
      items,
      pointer,
      point,
      live: {
        tid: primary.tid,
        path: primary.path,
        tag: primary.tag ?? "",
        rect: box(message.rect),
        computed: Object.fromEntries(Object.entries(computed).filter(([, value]) => typeof value === "string")) as Record<string, string>,
        parent: parent ? { display: String(parent.display ?? ""), flexDirection: String(parent.flexDirection ?? ""), alignItems: String(parent.alignItems ?? "") } : null,
        text: typeof message.text === "string" ? message.text : "",
        editable: message.editable === true,
      },
    };
  }
  if (message.type === "text") {
    const target = address(message);
    return target && typeof message.text === "string" ? { type: "text", tid: target.tid, path: target.path, text: message.text.slice(0, 20000) } : null;
  }
  if (message.type === "key") {
    return typeof message.key === "string" ? { type: "key", key: message.key, code: typeof message.code === "string" ? message.code : "", ctrl: message.ctrl === true, shift: message.shift === true, alt: message.alt === true } : null;
  }
  if (message.type === "wheel") {
    const n = (key: string) => (Number.isFinite(Number(message[key])) ? Number(message[key]) : 0);
    return { type: "wheel", dx: n("dx"), dy: n("dy"), unit: n("unit"), ctrl: message.ctrl === true, x: n("x"), y: n("y") };
  }
  if (message.type === "rect") {
    const items = (Array.isArray(message.items) ? message.items : []).flatMap((item) => { const found = address(item); return found ? [{ tid: found.tid, path: found.path, rect: box(record(item)?.rect) }] : []; });
    return { type: "rect", items };
  }
  if (message.type === "pins") {
    const scroll = box(message.scroll);
    const items = (Array.isArray(message.items) ? message.items : []).flatMap((item) => {
      const found = address(item);
      if (!found) return [];
      const rect = record(item)?.rect;
      return [{ tid: found.tid, path: found.path, rect: record(rect) ? box(rect) : null }];
    });
    return { type: "pins", items, scroll: { x: scroll.x, y: scroll.y } };
  }
  if (message.type === "words") return { type: "words", text: typeof message.text === "string" ? message.text.slice(0, 2000) : "" };
  if (message.type === "navigate") return typeof message.href === "string" && message.href ? { type: "navigate", href: message.href.slice(0, 2000) } : null;
  if (message.type === "ready") {
    const size = record(message.size);
    const w = Number(size?.w);
    const h = Number(size?.h);
    const tweaks = record(message.tweaks);
    return {
      type: "ready",
      title: typeof message.title === "string" ? message.title : "",
      size: size && Number.isFinite(w) && Number.isFinite(h) ? { w, h } : null,
      tweaks: tweaks ? (Object.fromEntries(Object.entries(tweaks).filter(([, spec]) => record(spec))) as TweakSpec) : null,
    };
  }
  if (message.type === "error") {
    const line = Number(message.line);
    return {
      type: "error",
      message: String(message.message ?? "").slice(0, 2000),
      source: typeof message.source === "string" ? message.source : "",
      line: Number.isFinite(line) && message.line !== null && message.line !== undefined ? line : null,
    };
  }
  return null;
}

/** The values a frame starts with: each tweak's default, under the values set since. A number and a
 *  boolean stay what they are: the page adds a range's unit to a number, and not to a string. */
export function tweakValues(spec: TweakSpec | null, values: TweakValues | undefined): TweakValues {
  const out: TweakValues = {};
  for (const [name, entry] of Object.entries(spec ?? {})) {
    const value = entry.default;
    if (typeof value === "string" || typeof value === "number" || typeof value === "boolean") out[name] = value;
  }
  return { ...out, ...(values ?? {}) };
}

export type TweakStore = {
  /** What each artboard said it offers, by its path, as its page reported when ready. */
  specs: Record<string, TweakSpec | null>;
  /** The values set from the app, by artboard path; an artboard with none shows its defaults. */
  values: Record<string, TweakValues>;
  learn: (path: string, spec: TweakSpec | null) => void;
  set: (path: string, name: string, value: TweakValue) => void;
  /** Back to the defaults the artboard declares: sent as values, since the page keeps what it was last told. */
  reset: (path: string) => void;
};

/**
 * The tweaks of a design's artboards: what each one offers and the values set for it. The values are
 * held by artboard rather than by frame, so a frame that reloads (a new version, scrolled out of
 * view and back) is sent the same values again when it says it is ready.
 */
export function useTweakStore(): TweakStore {
  const [specs, setSpecs] = useState<Record<string, TweakSpec | null>>({});
  const [values, setValues] = useState<Record<string, TweakValues>>({});
  const learn = useCallback((path: string, spec: TweakSpec | null) => {
    setSpecs((current) => (current[path] === spec || (path in current && JSON.stringify(current[path]) === JSON.stringify(spec)) ? current : { ...current, [path]: spec }));
  }, []);
  const set = useCallback((path: string, name: string, value: TweakValue) => {
    setValues((current) => ({ ...current, [path]: { ...(current[path] ?? {}), [name]: value } }));
  }, []);
  const specsRef = useRef(specs);
  specsRef.current = specs;
  const reset = useCallback((path: string) => {
    setValues((current) => (path in current ? { ...current, [path]: tweakValues(specsRef.current[path] ?? null, undefined) } : current));
  }, []);
  return useMemo(() => ({ specs, values, learn, set, reset }), [specs, values, learn, set, reset]);
}

export type FrameHandle = { post: (message: Record<string, unknown>) => void };

type FrameProps = {
  src: string;
  title: string;
  width?: number;
  height?: number;
  className?: string;
  style?: CSSProperties;
  /** The tweak values set from the app; sent whenever they change and again once the page is ready. */
  values?: TweakValues;
  /** The canvas's mode, told to the page when it is ready and whenever it changes; with it the colour
   *  of the outlines the page draws and the scale it is shown at, so they stay thin at any zoom. */
  mode?: "view" | "select" | "comment" | "play";
  /** The app follows the links between artboards itself (see support.js); told with the mode. */
  links?: boolean;
  accent?: string;
  zoom?: number;
  onReady?: (message: BridgeReady) => void;
  onError?: (message: BridgeError) => void;
  /** What the page says while elements are being chosen in it. */
  onEdit?: (message: BridgeEdit) => void;
};

/** One sandboxed frame of an artifact, with the bridge wired to it. */
export const ArtifactFrame = forwardRef<FrameHandle, FrameProps>(function ArtifactFrame({ src, title, width, height, className, style, values, mode, links, accent, zoom, onReady, onError, onEdit }, handle) {
  const frame = useRef<HTMLIFrameElement>(null);
  const ready = useRef(false);
  const latest = useRef({ values, mode, links, accent, zoom, onReady, onError, onEdit });
  latest.current = { values, mode, links, accent, zoom, onReady, onError, onEdit };

  const post = (message: Record<string, unknown>) => {
    // "*": the frame's origin is opaque and cannot be named. The window is the frame's own, which is
    // what keeps the message from going anywhere else.
    frame.current?.contentWindow?.postMessage({ dae: BRIDGE, ...message }, "*");
  };
  useImperativeHandle(handle, () => ({ post }), []);

  useEffect(() => {
    ready.current = false;
    const onMessage = (event: MessageEvent) => {
      if (!frame.current || event.source !== frame.current.contentWindow) return;
      const message = readBridge(event.data);
      if (!message) return;
      if (message.type === "ready") {
        ready.current = true;
        if (latest.current.values && Object.keys(latest.current.values).length) post({ type: "tweaks", values: latest.current.values });
        if (latest.current.mode) post({ type: "mode", mode: latest.current.mode, links: latest.current.links === true, accent: latest.current.accent, zoom: latest.current.zoom });
        latest.current.onReady?.(message);
      } else if (message.type === "error") latest.current.onError?.(message);
      else latest.current.onEdit?.(message);
    };
    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, [src]);

  useEffect(() => {
    if (ready.current && values) post({ type: "tweaks", values });
  }, [values]);

  useEffect(() => {
    if (ready.current && mode) post({ type: "mode", mode, links: links === true, accent, zoom });
  }, [mode, links, accent, zoom]);

  return (
    <iframe
      ref={frame}
      src={src}
      title={title}
      className={className}
      style={style}
      width={width}
      height={height}
      sandbox={FRAME_SANDBOX}
      referrerPolicy="no-referrer"
    />
  );
});
