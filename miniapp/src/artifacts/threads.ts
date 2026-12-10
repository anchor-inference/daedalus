// Comment threads on an artifact: what the host keeps (threads of messages pinned to an element, a
// point of the canvas or the artifact as a whole), how an element is named in a thread, the rule
// that sends a message on to the agent, and where a thread's pin is drawn once the artboard has
// moved on from the version the thread was written against.
//
// No React in the pure part: the pin's place and the address grammar are tested on their own. The
// hook at the end keeps one artifact's threads fresh for whatever draws them.

import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../api";
import { useEvent, useStreamUp } from "../events";
import type { Box } from "./bridge";

export type CommentAnchor = { file?: string; address?: string; words?: string; x?: number; y?: number; version?: number };
export type CommentMessage = { id: string; author: "agent" | "operator" | string; text: string; created_at: string | null; sent_to_agent: boolean; session_id: string | null };
export type Thread = { id: string; artifact_id: string; anchor: CommentAnchor; status: "open" | "resolved"; created_at: string | null; updated_at: string | null; messages: CommentMessage[] };
/** What became of a message asked to go to the agent: `null` when it was not asked. */
export type Delivery = null | { sent: true; session_id: string; run_id?: string | null } | { sent: false; error: "no_chat" | "refused" | string; detail?: string };
export type Answered = { thread: Thread; delivery: Delivery };

// -- addresses ----------------------------------------------------------------------------------

/** The host's grammar of an element address (`daedalus/artifacts/addresses.py`), matched whole. */
export const ADDRESS_RE = /^[A-Za-z0-9_.~()!*'%-]{1,200}\.html#\d{1,4}:\d{1,2}(\/\d{1,2}){0,8}$/;

/** An artboard's path as the file part of an address: a folder's slash is written `%2F`, as the
 *  grammar has no slash, and the host decodes it back. */
export function encodeFile(path: string): string {
  return encodeURIComponent(path);
}

/** `<file>#<tid>:<path>` for an element of an artboard, or null where the grammar cannot name it (an
 *  element deeper than nine levels, more than 99 children, past the 10 000th element, a file that is
 *  not HTML). Such an element is commented on as a point of the artboard instead. */
export function elementAddress(file: string, element: { tid: number; path: string }): string | null {
  const text = `${encodeFile(file)}#${element.tid}:${element.path}`;
  return ADDRESS_RE.test(text) ? text : null;
}

/** The parts of an address of the grammar, the file decoded; null for anything else. */
export function parseAddress(text: string): { file: string; tid: number; path: string } | null {
  if (!ADDRESS_RE.test(text)) return null;
  const hash = text.indexOf("#");
  const colon = text.indexOf(":", hash);
  try {
    return { file: decodeURIComponent(text.slice(0, hash)), tid: Number(text.slice(hash + 1, colon)), path: text.slice(colon + 1) };
  } catch {
    return null;
  }
}

// -- the agent ----------------------------------------------------------------------------------

/** `@agent` or `@агент` as a word of its own, in any case: the host's rule
 *  (`comment_delivery.MENTION`), with Python's `\w` written out as the letters, digits and marks of
 *  every script so that `name@agent` or `@agents` are not taken for it here when the host would not. */
const MENTION = /(?<![\p{L}\p{M}\p{N}_@])@(?:agent|агент)(?![\p{L}\p{M}\p{N}_])/iu;

export function mentionsAgent(text: string): boolean {
  return MENTION.test(text);
}

/** Whether the host will send a message on to the agent: asked for, or named in the words. */
export function wantsAgent(text: string, asked: boolean): boolean {
  return asked || mentionsAgent(text);
}

// -- where a pin is drawn -----------------------------------------------------------------------

/** A pin's place. `space` says what the numbers are measured in: the artboard's (or the page's)
 *  own pixels, or the canvas's. `free`: drawn where its element last was, not on it. `changed`: the
 *  element it was pinned to is not in the live version any more. */
export type PinPlace = { x: number; y: number; space: "board" | "canvas"; free: boolean; changed: boolean };

export type PinInput = {
  anchor: CommentAnchor;
  liveVersion: number;
  /** Whether the address names the same element in the live source: null while it is not read. */
  inSource: boolean | null;
  /** The element's box as the page reports it now: null when the page says the address names
   *  nothing, undefined when the page has not said (it is not running). */
  rect: Box | null | undefined;
  /** Where the pin was last drawn on its element, in the artboard's pixels. */
  remembered: { x: number; y: number } | null;
  /** The artboard's size, for a pin with nothing better to go on. */
  board: { w: number; h: number } | null;
};

function fraction(value: number | undefined, fallback: number): number {
  return typeof value === "number" && Number.isFinite(value) ? Math.min(1, Math.max(0, value)) : fallback;
}

/**
 * Where a thread's pin goes, or null for a thread with nothing to pin to (one about the artifact as
 * a whole, listed but not drawn).
 *
 * The host never moves an anchor: an address written against an older version may name another
 * element in the live one, or none. When the address no longer holds (the live source or the page
 * says it names nothing) the pin stays where the element last was, marked, rather than jump onto
 * whatever element took the number. The check is only made for an older version: a thread written
 * against the live version names what the operator pressed.
 */
export function placePin({ anchor, liveVersion, inSource, rect, remembered, board }: PinInput): PinPlace | null {
  if (!anchor.address) {
    if (typeof anchor.x !== "number" || typeof anchor.y !== "number") return null;
    return { x: anchor.x, y: anchor.y, space: "canvas", free: false, changed: false };
  }
  const fx = fraction(anchor.x, 1);
  const fy = fraction(anchor.y, 0);
  const older = (anchor.version ?? liveVersion) < liveVersion;
  const fallback = remembered ?? (board ? { x: fx * board.w, y: fy * board.h } : { x: 0, y: 0 });
  if (inSource === false || (rect === null && older)) return { ...fallback, space: "board", free: true, changed: true };
  // The live version's own element the page cannot find is the page's script at work (it rebuilt
  // the element): the source still names it, so the pin waits where it was, unmarked.
  if (rect === null) return { ...fallback, space: "board", free: true, changed: false };
  if (rect) return { x: rect.x + fx * rect.w, y: rect.y + fy * rect.h, space: "board", free: false, changed: false };
  return { ...fallback, space: "board", free: false, changed: false };
}

// -- remembered places --------------------------------------------------------------------------

const PLACES_KEY = "daedalus.artifact.pins.";
const PLACES_MAX = 300;

/** Where each pin of an artifact was last drawn on its element, kept in this browser so a pin whose
 *  element went away is left where the operator last saw it. */
export function rememberedPlaces(artifactId: string): Record<string, { x: number; y: number }> {
  try {
    const parsed = JSON.parse(localStorage.getItem(PLACES_KEY + artifactId) ?? "{}");
    return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : {};
  } catch {
    return {};
  }
}

export function rememberPlaces(artifactId: string, places: Record<string, { x: number; y: number }>): void {
  const entries = Object.entries(places).slice(-PLACES_MAX).map(([id, at]) => [id, { x: Math.round(at.x), y: Math.round(at.y) }]);
  try {
    localStorage.setItem(PLACES_KEY + artifactId, JSON.stringify(Object.fromEntries(entries)));
  } catch {
    /* a full or refused store: the pins are drawn from the anchor alone */
  }
}

// -- the host -----------------------------------------------------------------------------------

const base = (id: string) => `/api/artifacts/${encodeURIComponent(id)}/comments`;

export const commentsApi = {
  list: (id: string) => api.get<{ threads: Thread[] }>(`${base(id)}?status=all`).then((answer) => (Array.isArray(answer.threads) ? answer.threads : [])),
  create: (id: string, body: { anchor: CommentAnchor; text: string; send_to_agent: boolean; session_id?: string }) => api.post<Answered>(base(id), body),
  reply: (id: string, thread: string, body: { text: string; send_to_agent: boolean; session_id?: string }) => api.post<Answered>(`${base(id)}/${encodeURIComponent(thread)}/messages`, body),
  send: (id: string, thread: string, body: { message_id: string; session_id?: string }) => api.post<Answered>(`${base(id)}/${encodeURIComponent(thread)}/send`, body),
  status: (id: string, thread: string, status: "open" | "resolved") => api.patch<{ thread: Thread }>(`${base(id)}/${encodeURIComponent(thread)}`, { status }),
  remove: (id: string, thread: string) => api.delete<{ ok: boolean }>(`${base(id)}/${encodeURIComponent(thread)}`),
};

/** A thread's number on its pin and in the list: its place among the artifact's threads, oldest
 *  first, so a number stays with its thread while others are resolved. */
export function numbered(threads: readonly Thread[]): Map<string, number> {
  const sorted = [...threads].sort((a, b) => (a.created_at ?? "").localeCompare(b.created_at ?? ""));
  return new Map(sorted.map((thread, index) => [thread.id, index + 1]));
}

export type ThreadStore = {
  threads: Thread[] | null;
  failed: string;
  reload: () => void;
  /** A thread as the host answered it after a change made here, without waiting for the event. */
  put: (thread: Thread) => void;
  drop: (id: string) => void;
};

/** One artifact's threads, read once and again whenever the host says they changed
 *  (`artifact.comments`) or the event stream comes back after missing some. */
export function useThreads(artifactId: string, enabled = true): ThreadStore {
  const [threads, setThreads] = useState<Thread[] | null>(null);
  const [failed, setFailed] = useState("");
  const ticket = useRef(0);
  const reload = useCallback(() => {
    if (!enabled) return;
    const mine = ++ticket.current;
    commentsApi.list(artifactId).then(
      (list) => { if (mine === ticket.current) { setThreads(list); setFailed(""); } },
      (error) => { if (mine === ticket.current) setFailed(error instanceof Error ? error.message : String(error)); },
    );
  }, [artifactId, enabled]);
  useEffect(() => {
    setThreads(null);
    reload();
  }, [reload]);
  useEvent(["artifact.comments"], (event) => {
    const payload = event.payload as { id?: string };
    if (payload.id === artifactId) reload();
  }, [artifactId, reload]);
  const up = useStreamUp();
  const wasUp = useRef(up);
  useEffect(() => {
    if (up && !wasUp.current) reload();
    wasUp.current = up;
  }, [up, reload]);
  const put = useCallback((thread: Thread) => {
    ticket.current += 1;
    setThreads((current) => {
      const list = current ?? [];
      return list.some((item) => item.id === thread.id) ? list.map((item) => (item.id === thread.id ? thread : item)) : [...list, thread];
    });
  }, []);
  const drop = useCallback((id: string) => {
    ticket.current += 1;
    setThreads((current) => (current ? current.filter((item) => item.id !== id) : current));
  }, []);
  return { threads, failed, reload, put, drop };
}
