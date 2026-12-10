// The view context: what the operator has open in an artifact beside the chat, sent with each message
// they write there, so "make this red" reaches the agent with what "this" is. The host's contract is
// `daedalus/artifacts/view_context.py`; it drops the whole object at the first thing out of shape,
// so the builder here keeps to it field by field and checks the result the way the host will.
//
// The viewer reports into a tracker as it draws; the composer reads the tracker only when a message
// goes, and the chip over the field listens to a short summary that changes when the selection does,
// not with every frame of a pan.

import { useSyncExternalStore } from "react";
import { ADDRESS_RE } from "./threads";

export type ViewMode = "canvas" | "focused" | "present" | "page";
export type SelectionEntry = { id: string; kind: string; label: string };

/** The object the host takes, under `artifact_context` on a message. */
export type ArtifactContext = {
  artifact_id: string;
  version: number;
  mode: ViewMode;
  page?: string;
  visible: string[];
  selected: string[];
  selection: SelectionEntry[];
  words?: string;
  dirty: boolean;
  edits: number;
  errored: string[];
  first_error?: string;
};

export const CONTEXT_LIMITS = { visible: 20, selected: 20, selection: 5, errored: 10, label: 200, id: 260, words: 2000, error: 500, page: 200, count: 1_000_000, raw: 64 * 1024 };
const MODES: readonly ViewMode[] = ["canvas", "focused", "present", "page"];
const ARTIFACT_ID = /^[a-z0-9]{1,40}$/;
const KIND = /^[a-z][a-z_-]{0,19}$/;
/** Control characters, line breaks among them: refused in a one-line field. */
const IN_LINE = /[\u0000-\u001f\u007f]/;
/** Control characters but tabs and line breaks: refused in text. */
const IN_TEXT = /[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/;
const SEGMENT = /^[A-Za-z0-9_][A-Za-z0-9._-]*$/;

/** A file path of an artifact as the host's `check_path` takes it. */
export function validPath(path: string): boolean {
  if (typeof path !== "string" || !path || path.length > 200) return false;
  const parts = path.split("/");
  return parts.every((part) => SEGMENT.test(part)) && parts[0] !== "_blob";
}

/** The host's check, as a predicate: the first fault it would drop the object for, or "" when it holds. */
export function contextFault(raw: unknown): string {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return "not an object";
  const context = raw as Record<string, unknown>;
  if (JSON.stringify(context).length > CONTEXT_LIMITS.raw) return "too large";
  const known = new Set(["artifact_id", "version", "mode", "page", "visible", "selected", "selection", "words", "dirty", "edits", "errored", "first_error"]);
  const unknown = Object.keys(context).filter((key) => !known.has(key));
  if (unknown.length) return `unknown fields: ${unknown.join(", ")}`;
  if (typeof context.artifact_id !== "string" || !ARTIFACT_ID.test(context.artifact_id)) return "artifact_id";
  if (!MODES.includes(context.mode as ViewMode)) return "mode";
  if (typeof context.dirty !== "boolean") return "dirty";
  const count = (value: unknown) => typeof value === "number" && Number.isInteger(value) && value >= 0 && value <= CONTEXT_LIMITS.count;
  if (!count(context.version)) return "version";
  if (!count(context.edits)) return "edits";
  const line = (value: unknown, limit: number) => typeof value === "string" && value.length <= limit && !IN_LINE.test(value);
  const text = (value: unknown, limit: number) => typeof value === "string" && value.length <= limit && !IN_TEXT.test(value);
  const list = (value: unknown, limit: number) => value === undefined || value === null || (Array.isArray(value) && value.length <= limit);
  if (context.page !== undefined && context.page !== null && !line(context.page, CONTEXT_LIMITS.page)) return "page";
  if (!list(context.visible, CONTEXT_LIMITS.visible) || !((context.visible as unknown[] | undefined) ?? []).every((item) => validPath(item as string))) return "visible";
  if (!list(context.selected, CONTEXT_LIMITS.selected) || !((context.selected as unknown[] | undefined) ?? []).every((item) => typeof item === "string" && ADDRESS_RE.test(item))) return "selected";
  if (!list(context.selection, CONTEXT_LIMITS.selection)) return "selection";
  for (const item of (context.selection as unknown[] | undefined) ?? []) {
    if (!item || typeof item !== "object") return "selection";
    const entry = item as Record<string, unknown>;
    if (Object.keys(entry).sort().join(",") !== "id,kind,label") return "selection";
    if (typeof entry.kind !== "string" || !KIND.test(entry.kind) || !line(entry.id, CONTEXT_LIMITS.id) || !line(entry.label, CONTEXT_LIMITS.label)) return "selection";
  }
  if (context.words !== undefined && context.words !== null && !text(context.words, CONTEXT_LIMITS.words)) return "words";
  if (!list(context.errored, CONTEXT_LIMITS.errored) || !((context.errored as unknown[] | undefined) ?? []).every((item) => validPath(item as string))) return "errored";
  if (context.first_error !== undefined && context.first_error !== null && !text(context.first_error, CONTEXT_LIMITS.error)) return "first_error";
  return "";
}

/** One line of text as the host takes it: control characters out, runs of space folded, cut to the limit. */
function oneLine(value: string, limit: number): string {
  return value.replace(/[\u0000-\u001f\u007f]+/g, " ").replace(/\s+/g, " ").trim().slice(0, limit);
}

/** Text as the host takes it: line breaks and tabs kept, other control characters out. */
function someText(value: string, limit: number): string {
  return value.replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/g, "").trim().slice(0, limit);
}

/** What the viewer knows, before it is shaped for the host. */
export type ContextParts = {
  artifactId: string;
  version: number;
  mode: ViewMode;
  page?: string | null;
  visible?: readonly string[];
  selected?: readonly string[];
  selection?: readonly SelectionEntry[];
  words?: string;
  dirty?: boolean;
  edits?: number;
  errors?: readonly { path: string; message: string }[];
  /** What the chip calls it (the artboard in hand, else the artifact); not sent. */
  label?: string;
};

/** The context in the host's shape, every list cut to its cap and every field to its grammar, or null
 *  when what is left would still be refused (an id the host does not issue). */
export function buildContext(parts: ContextParts): ArtifactContext | null {
  const unique = <T,>(items: readonly T[]) => [...new Set(items)];
  const errored = unique((parts.errors ?? []).map((item) => item.path)).filter(validPath).slice(0, CONTEXT_LIMITS.errored);
  const firstError = (parts.errors ?? []).find((item) => item.message.trim())?.message;
  const page = parts.page ? oneLine(parts.page, CONTEXT_LIMITS.page) : "";
  const words = parts.words ? someText(parts.words, CONTEXT_LIMITS.words) : "";
  const context: ArtifactContext = {
    artifact_id: parts.artifactId,
    version: Math.max(0, Math.floor(parts.version)),
    mode: parts.mode,
    ...(page ? { page } : {}),
    visible: unique(parts.visible ?? []).filter(validPath).slice(0, CONTEXT_LIMITS.visible),
    selected: unique(parts.selected ?? []).filter((item) => ADDRESS_RE.test(item)).slice(0, CONTEXT_LIMITS.selected),
    selection: (parts.selection ?? [])
      .filter((item) => KIND.test(item.kind))
      .map((item) => ({ id: oneLine(item.id, CONTEXT_LIMITS.id), kind: item.kind, label: oneLine(item.label, CONTEXT_LIMITS.label) }))
      .filter((item) => item.id)
      .slice(0, CONTEXT_LIMITS.selection),
    ...(words ? { words } : {}),
    dirty: !!parts.dirty,
    edits: Math.min(CONTEXT_LIMITS.count, Math.max(0, Math.floor(parts.edits ?? 0))),
    errored,
    ...(firstError && errored.length ? { first_error: someText(firstError, CONTEXT_LIMITS.error) } : {}),
  };
  return contextFault(context) ? null : context;
}

/** What the chip says: the thing looked at, and how many elements are chosen in it. */
export type ContextSummary = { title: string; count: number };

/** The operator's hand edits to each artifact in this tab, which the context reports: a number the
 *  agent reads as "the operator has been changing this since you wrote it". */
const edits = new Map<string, number>();

export function countEdit(artifactId: string): void {
  edits.set(artifactId, (edits.get(artifactId) ?? 0) + 1);
}

export function editsOf(artifactId: string): number {
  return edits.get(artifactId) ?? 0;
}

/**
 * The one viewer of an artifact that writes into a chat's context. The viewer hands in how to read
 * what it shows (`read`, asked only when a message goes) and calls `touch` after it draws; the chip's
 * listeners hear of it only when the summary changed.
 */
export class ViewTracker {
  private reader: (() => ContextParts | null) | null = null;
  private listeners = new Set<() => void>();
  private shown: ContextSummary | null = null;

  constructor(readonly summarize: (parts: ContextParts) => ContextSummary) {}

  setReader(reader: (() => ContextParts | null) | null): void {
    this.reader = reader;
    this.touch();
  }

  read(): ContextParts | null {
    return this.reader ? this.reader() : null;
  }

  touch(): void {
    const parts = this.read();
    const next = parts ? this.summarize(parts) : null;
    if (next?.title === this.shown?.title && next?.count === this.shown?.count) return;
    this.shown = next;
    for (const listener of this.listeners) listener();
  }

  summary = (): ContextSummary | null => this.shown;

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };
}

// -- which chat a viewer belongs to ---------------------------------------------------------------

type Entry = { tracker: ViewTracker; dropped: boolean };
const chats = new Map<string, Entry>();
const chatListeners = new Set<() => void>();
let revision = 0;

function announce(): void {
  revision += 1;
  for (const listener of chatListeners) listener();
}

/** The viewer open beside a chat takes the chat's context; the one it replaces, or itself on the way
 *  out, gives it back. */
export function attachTracker(sessionId: string, tracker: ViewTracker): () => void {
  chats.set(sessionId, { tracker, dropped: false });
  const unsubscribe = tracker.subscribe(announce);
  announce();
  return () => {
    unsubscribe();
    if (chats.get(sessionId)?.tracker === tracker) {
      chats.delete(sessionId);
      announce();
    }
  };
}

/** Leave the context off the next message of this chat (the chip's ×); the one after has it again. */
export function dropContext(sessionId: string, dropped = true): void {
  const entry = chats.get(sessionId);
  if (!entry || entry.dropped === dropped) return;
  entry.dropped = dropped;
  announce();
}

/** The context for a message being sent now, read fresh, or null; a drop is used up by the send. */
export function takeContext(sessionId: string): ArtifactContext | null {
  const entry = chats.get(sessionId);
  if (!entry) return null;
  if (entry.dropped) {
    entry.dropped = false;
    announce();
    return null;
  }
  const parts = entry.tracker.read();
  return parts ? buildContext(parts) : null;
}

export type ChipState = { summary: ContextSummary; dropped: boolean } | null;

/** The chip's state by chat, kept so a read with nothing changed hands React the very same object. */
const chipCache = new Map<string, { revision: number; value: ChipState }>();

function chipState(sessionId: string): ChipState {
  const cached = chipCache.get(sessionId);
  if (cached && cached.revision === revision) return cached.value;
  const entry = chats.get(sessionId);
  const summary = entry?.tracker.summary() ?? null;
  const value = entry && summary ? { summary, dropped: entry.dropped } : null;
  const same = cached?.value && value && cached.value.dropped === value.dropped && cached.value.summary === value.summary;
  const kept = same ? cached!.value : value;
  chipCache.set(sessionId, { revision, value: kept });
  return kept;
}

function subscribeChats(listener: () => void): () => void {
  chatListeners.add(listener);
  return () => chatListeners.delete(listener);
}

/** What the composer's chip shows for this chat; re-rendered only when that changes. */
export function useContextChip(sessionId: string): ChipState {
  return useSyncExternalStore(subscribeChats, () => chipState(sessionId), () => null);
}
