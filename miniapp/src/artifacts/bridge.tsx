// The app's side of the bridge to an artifact's frames: support.js inside each frame says when the
// page is ready (with its title, size and the tweaks it offers) and reports its errors; the app sends
// it tweak values. Messages are `{dae: 1, type, …}` over postMessage, and only a message whose source
// is the very frame this component made is read: the frames run on another origin under a sandbox
// without `allow-same-origin`, so their origin is the opaque "null" and says nothing about who sent it.

import { forwardRef, useCallback, useEffect, useImperativeHandle, useMemo, useRef, useState, type CSSProperties } from "react";
import { BRIDGE } from "./model";

export type TweakEditor = { editor: string; default?: unknown; label?: string; options?: unknown[]; min?: number; max?: number; step?: number; unit?: string };
export type TweakSpec = Record<string, TweakEditor>;
export type TweakValues = Record<string, string>;

export type BridgeReady = { type: "ready"; title: string; size: { w: number; h: number } | null; tweaks: TweakSpec | null };
export type BridgeError = { type: "error"; message: string; source: string; line: number | null };
export type BridgeMessage = BridgeReady | BridgeError;

/** The sandbox every artifact frame gets: scripts and forms run, popups open (and leave the sandbox, so
 *  a link the page opens is an ordinary tab), and nothing is same-origin with anything. */
export const FRAME_SANDBOX = "allow-scripts allow-forms allow-popups allow-popups-to-escape-sandbox";

/** The most errors one frame keeps: a page that throws on every animation frame must not grow the
 *  app's memory with it. */
export const ERRORS_KEPT = 20;

function record(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : null;
}

/** A message from a frame, read into one the app knows, or null for anything else. */
export function readBridge(data: unknown): BridgeMessage | null {
  const message = record(data);
  if (!message || message.dae !== BRIDGE) return null;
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

/** The values a frame starts with: each tweak's default, under the values set since. */
export function tweakValues(spec: TweakSpec | null, values: TweakValues | undefined): TweakValues {
  const out: TweakValues = {};
  for (const [name, entry] of Object.entries(spec ?? {})) if (entry.default !== undefined && entry.default !== null) out[name] = String(entry.default);
  return { ...out, ...(values ?? {}) };
}

export type TweakStore = {
  /** What each artboard said it offers, by its path, as its page reported when ready. */
  specs: Record<string, TweakSpec | null>;
  /** The values set from the app, by artboard path; an artboard with none shows its defaults. */
  values: Record<string, TweakValues>;
  learn: (path: string, spec: TweakSpec | null) => void;
  set: (path: string, name: string, value: string) => void;
  reset: (path: string) => void;
};

/**
 * The tweaks of a design's artboards: what each one offers and the values set for it. The values are
 * held by artboard rather than by frame, so a frame that reloads (a new version, scrolled out of
 * view and back) is sent the same values again when it says it is ready. The panel that edits them
 * comes later; the store is the part every frame already needs.
 */
export function useTweakStore(): TweakStore {
  const [specs, setSpecs] = useState<Record<string, TweakSpec | null>>({});
  const [values, setValues] = useState<Record<string, TweakValues>>({});
  const learn = useCallback((path: string, spec: TweakSpec | null) => {
    setSpecs((current) => (current[path] === spec || (path in current && JSON.stringify(current[path]) === JSON.stringify(spec)) ? current : { ...current, [path]: spec }));
  }, []);
  const set = useCallback((path: string, name: string, value: string) => {
    setValues((current) => ({ ...current, [path]: { ...(current[path] ?? {}), [name]: value } }));
  }, []);
  const reset = useCallback((path: string) => {
    setValues((current) => {
      if (!(path in current)) return current;
      const next = { ...current };
      delete next[path];
      return next;
    });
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
  onReady?: (message: BridgeReady) => void;
  onError?: (message: BridgeError) => void;
};

/** One sandboxed frame of an artifact, with the bridge wired to it. */
export const ArtifactFrame = forwardRef<FrameHandle, FrameProps>(function ArtifactFrame({ src, title, width, height, className, style, values, onReady, onError }, handle) {
  const frame = useRef<HTMLIFrameElement>(null);
  const ready = useRef(false);
  const latest = useRef({ values, onReady, onError });
  latest.current = { values, onReady, onError };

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
        latest.current.onReady?.(message);
      } else latest.current.onError?.(message);
    };
    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, [src]);

  useEffect(() => {
    if (ready.current && values) post({ type: "tweaks", values });
  }, [values]);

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
