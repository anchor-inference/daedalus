// The composer as a value: what its one circle means right now, what a key press asks for, the
// draft that survives leaving the session, and the messages the host is holding for a running agent. Nothing in
// here touches the screen, so every state the pill can be in can be read back without a browser.

import type { Question, RequestParty, WaitingRequest } from "./api";
import { DICT, t } from "./i18n";

export type ComposerStatus = "idle" | "running" | "waiting" | "failed" | "done" | "compacting";

/** What the primary circle does when pressed, and how it is drawn. */
export type Primary = "send" | "stop" | "queue" | "reply";

export type PrimaryInput = {
  status: ComposerStatus;
  hasDraft: boolean;
  hasFiles: boolean;
  /** The agent asked something and the dock above the pill holds the answer. */
  asking: boolean;
  sending: boolean;
};

/**
 * One circle, four meanings. While a run is on, an empty pill stops it and a written one queues
 * the message for when the turn ends (its card then offers to steer the run instead); while the
 * agent waits for an answer the circle is Reply; otherwise it sends. The second value says
 * whether pressing it does anything at all.
 *
 * There is no choice of delivery at the moment of sending: asking "steer or queue?" on every
 * message during a run made each one a decision, when nearly all of them can simply wait.
 */
export function primaryAction(i: PrimaryInput): { action: Primary; enabled: boolean } {
  const filled = i.hasDraft || i.hasFiles;
  if (i.status === "running") {
    if (filled) return { action: "queue", enabled: !i.sending };
    return { action: "stop", enabled: true };
  }
  if (i.status === "waiting" && i.asking && !filled) return { action: "reply", enabled: true };
  return { action: "send", enabled: filled && !i.sending };
}

/** The placeholder, by state: what typing here would do. */
/** The title of a question settled elsewhere, by who settled it: `system` withdrew it. */
export function answeredTitle(by: string): string {
  return by === "operator" || by === "orchestrator" || by === "system" ? `composer.answered.${by}` : "composer.answered.other";
}

export function placeholderKey(status: ComposerStatus, asking: boolean): string {
  if (status === "running") return "session.composer.running";
  if (status === "waiting" || asking) return "session.composer.waiting";
  return "session.composer.idle";
}

// ── keys ─────────────────────────────────────────────────────────────────────────────────

export type KeyIntent = "send" | "newline" | "complete" | "accept" | "escape" | "model" | "stop" | null;

type KeyLike = Pick<KeyboardEvent, "key" | "code" | "metaKey" | "ctrlKey" | "altKey" | "shiftKey"> & { isComposing?: boolean; keyCode?: number };

/**
 * What a key press in the field asks for. `Enter` and the letter shortcuts use physical position (`code`), with an Enter
 * name fallback for embedded browsers that omit it, so
 * ⌘M opens the model list whichever alphabet the keyboard is on.
 */
export function composerKey(e: KeyLike, opts: { enterSends: boolean; paletteOpen: boolean; ghost?: boolean }): KeyIntent {
  if (e.isComposing || e.key === "Process" || e.keyCode === 229) return null;
  const mod = e.metaKey || e.ctrlKey;
  if (mod && !e.altKey && e.shiftKey && e.code === "KeyS") return "stop";
  if (mod && !e.altKey && !e.shiftKey && e.code === "KeyM") return "model";
  if (e.key === "Tab" && opts.paletteOpen && !e.shiftKey) return "complete";
  // The guessed next message in an empty field: Tab takes it. Without one Tab moves the focus on, as it should.
  if (e.key === "Tab" && opts.ghost && !e.shiftKey && !mod && !e.altKey) return "accept";
  if (e.key === "Escape") return "escape";
  if (e.code !== "Enter" && e.code !== "NumpadEnter" && e.key !== "Enter") return null;
  if (mod) return "send";
  if (e.shiftKey || e.altKey) return "newline";
  return opts.enterSends ? "send" : "newline";
}

/** A key on the approval dock: `y` allows, `n` refuses — plain letters, so a text field never sees them. */
export function dockKey(e: KeyLike, typing: boolean): "approve" | "deny" | null {
  if (e.isComposing || e.key === "Process" || e.keyCode === 229) return null;
  if (typing || e.metaKey || e.ctrlKey || e.altKey) return null;
  if (e.code === "KeyY") return "approve";
  if (e.code === "KeyN") return "deny";
  return null;
}

// ── the draft, kept per session ──────────────────────────────────────────────────────────

const DRAFT_PREFIX = "daedalus.draft.";
/** How long after the last keystroke the draft is written down. */
export const DRAFT_DEBOUNCE_MS = 300;

type StorageLike = Pick<Storage, "getItem" | "setItem" | "removeItem">;

function safeStorage(): StorageLike | null {
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

export function draftKey(sessionId: string): string {
  return `${DRAFT_PREFIX}${sessionId}`;
}

export function readDraft(sessionId: string, storage: StorageLike | null = safeStorage()): string {
  try {
    return storage?.getItem(draftKey(sessionId)) ?? "";
  } catch {
    return "";
  }
}

/** An empty draft is removed rather than stored as an empty string: nothing to restore is nothing. */
export function writeDraft(sessionId: string, text: string, storage: StorageLike | null = safeStorage()): void {
  try {
    if (text.trim()) storage?.setItem(draftKey(sessionId), text);
    else storage?.removeItem(draftKey(sessionId));
  } catch {
    /* private mode, full storage: the draft lives in the field only */
  }
}

export function clearDraft(sessionId: string, storage: StorageLike | null = safeStorage()): void {
  writeDraft(sessionId, "", storage);
}

export type DraftTarget = { session: string; project: string; workspace: string; model: string; effort: string; reply: string };
const TARGET_PREFIX = "daedalus.draft-target.";

/** Keep the settings the words were written for, so a later move of the chat can be pointed out. */
export function readDraftTarget(sessionId: string, storage: StorageLike | null = safeStorage()): DraftTarget | null {
  try {
    const value = JSON.parse(storage?.getItem(`${TARGET_PREFIX}${sessionId}`) ?? "null") as DraftTarget | null;
    return value && value.session === sessionId && [value.project, value.workspace, value.model, value.effort, value.reply].every((part) => typeof part === "string") ? value : null;
  } catch { return null; }
}

export function writeDraftTarget(sessionId: string, target: DraftTarget | null, storage: StorageLike | null = safeStorage()): void {
  try {
    if (target) storage?.setItem(`${TARGET_PREFIX}${sessionId}`, JSON.stringify(target));
    else storage?.removeItem(`${TARGET_PREFIX}${sessionId}`);
  } catch { /* the visible draft remains editable if storage is unavailable */ }
}

/**
 * Whether the place a draft goes to moved since it was written: the chat was taken to another
 * project or folder. Only that is worth a word, and the word never blocks the send. The model, the
 * effort and the quoted reply are all in the composer next to the words, and changing
 * them is the operator's own act; asking to confirm a model just picked hid the send button behind
 * a notice nobody could make sense of.
 */
export function draftTargetChanged(saved: DraftTarget | null, current: DraftTarget): boolean {
  return !!saved && (saved.session !== current.session || saved.project !== current.project || saved.workspace !== current.workspace);
}

type SendIntent = { fingerprint: string; id: string };
const SEND_PREFIX = "daedalus.pending-send.";

/** A lost response must reuse the same message identity after a reload, but an edited draft is new work. */
export function sendIntent(sessionId: string, fingerprint: string, storage: StorageLike | null = safeStorage()): string {
  const key = `${SEND_PREFIX}${sessionId}`;
  try {
    const previous = JSON.parse(storage?.getItem(key) ?? "null") as SendIntent | null;
    if (previous?.fingerprint === fingerprint && typeof previous.id === "string") return previous.id;
  } catch {
    /* unavailable storage or a partial old write gets a fresh identity */
  }
  const id = crypto.randomUUID();
  try { storage?.setItem(key, JSON.stringify({ fingerprint, id })); } catch { /* the in-memory retry still works */ }
  return id;
}

export function clearSendIntent(sessionId: string, storage: StorageLike | null = safeStorage()): void {
  try { storage?.removeItem(`${SEND_PREFIX}${sessionId}`); } catch { /* storage can be unavailable */ }
}

// ── the queue ────────────────────────────────────────────────────────────────────────────

/** A message the host is holding for a running agent: a `steer` reaches it at the next model call,
 *  a `follow_up` when the turn ends. */
export type QueuedMessage = { id: string; kind: "steer" | "follow_up"; text: string; queued_at: string | null; files: string[] };

/** What the stream says about the queue; the whole queue rides in every event. `withdrawn` names the
 *  messages some device took back; `returned` carries whole the messages handed back unsent, and
 *  `cause` says what handed them back: a stop, a revert or a clear. */
export type QueueChange = { reason?: string; count?: number; queued?: unknown; withdrawn?: unknown; returned?: unknown; cause?: unknown };

/** A message the host gave back instead of sending: a stop returned it, or the operator took it back to
 *  edit. The words as typed, and the names of files, which cannot travel back into the field. */
export type ReturnedMessage = { id: string; text: string; files: string[] };

export function readReturned(raw: unknown): ReturnedMessage[] {
  if (!Array.isArray(raw)) return [];
  const out: ReturnedMessage[] = [];
  for (const it of raw) {
    if (!it || typeof it !== "object") continue;
    const r = it as Record<string, unknown>;
    const id = typeof r.id === "string" ? r.id : "";
    const files = Array.isArray(r.files) ? r.files.filter((name): name is string => typeof name === "string" && name !== "") : [];
    if (id) out.push({ id, text: typeof r.text === "string" ? r.text : "", files });
  }
  return out;
}

/** The ids a change says will never reach the transcript: withdrawn on any device, or handed back by a
 *  stop. The bubble a device drew while sending one of them waits for a transcript row that is never
 *  coming, so it goes now — it once stayed on the screen as a message sent, after it was withdrawn. */
export function settledIds(payload: QueueChange): string[] {
  const withdrawn = Array.isArray(payload.withdrawn) ? payload.withdrawn.filter((id): id is string => typeof id === "string" && id !== "") : [];
  return [...withdrawn, ...readReturned(payload.returned).map((m) => m.id)];
}

/** The toast that says why the words came back into the field. A revert or a clear hands back what was
 *  waiting just as a stop does, and saying "the run was stopped" about either would be untrue; an
 *  unknown cause reads as a stop, the one the host has always named. */
export function returnedNoticeKey(cause: unknown, withFiles: boolean): string {
  const base = cause === "revert" ? "composer.steer.returned.revert" : cause === "clear" ? "composer.steer.returned.clear" : "composer.steer.returned";
  return withFiles ? `${base}.files` : base;
}

/** The words handed back as one draft, in the order they were written, a blank line between them. */
export function returnedDraft(items: ReturnedMessage[]): string {
  return items.map((m) => m.text.trim()).filter((text) => text !== "").join("\n\n");
}

/** The queue with a card for a message the host has just accepted into it. Drawn at once, so the words
 *  are never shown as a sent bubble for the round trip it takes to read the queue again; the next read
 *  or change event replaces the whole list with the host's own. */
export function withQueued(queue: QueuedMessage[], message: QueuedMessage): QueuedMessage[] {
  return queue.some((q) => q.id === message.id) ? queue : [...queue, message];
}

/** The queue after a `steer_changed` event: the payload's list, whatever the reason, or nothing. */
export function queuedAfter(_current: QueuedMessage[], payload: QueueChange): QueuedMessage[] {
  return readQueued(payload.queued);
}

/** The queue as the API answers it, guarded: a route that is not there answers something else. */
export function readQueued(raw: unknown): QueuedMessage[] {
  if (!Array.isArray(raw)) return [];
  const out: QueuedMessage[] = [];
  for (const it of raw) {
    if (!it || typeof it !== "object") continue;
    const r = it as Record<string, unknown>;
    const id = typeof r.id === "string" ? r.id : "";
    const text = typeof r.text === "string" ? r.text : "";
    const files = Array.isArray(r.files) ? r.files.filter((name): name is string => typeof name === "string" && name !== "") : [];
    // A screenshot sent with no words is a message too: its card has only the file to show.
    if (!id || (!text.trim() && files.length === 0)) continue;
    out.push({ id, kind: r.kind === "follow_up" ? "follow_up" : "steer", text, queued_at: typeof r.queued_at === "string" ? r.queued_at : null, files });
  }
  return out;
}

// ── the approval dock ────────────────────────────────────────────────────────────────────

/** A tool call the policy refused, with the key that lets it through once. */
export type Approval = {
  key: string;
  callId: string;
  tool: string;
  detail: string;
  /** The agent's ask to work in the operator's Chrome: the name of that Chrome and the agent's reason.
   *  The operator's yes switches the conversation, so the card says that rather than "allow once". */
  chrome?: { name: string; reason: string };
  /** The change the call would make, as a patch. */
  diff?: string;
  /** A call the auto-review blocked, held for the operator's "Allow anyway": the reviewer's reason.
   *  Its Allow overrides a check rather than answering a question, so the card says so. */
  blocked?: string;
  /** Why the policy asks, in the host's words ("outside the project's folders"), when it gave a reason
   *  apart from the command it quotes. */
  reason?: string;
  /** The session the answer is sent to, when it is not this one: a helper's request is granted where
   *  its call waits, and that grant wakes the helper. */
  owner?: string;
  /** The helper that asked, when it was not this conversation's own agent. */
  asker?: RequestParty;
  /** How many requests wait for the card in all, when more than this one. */
  count?: number;
};

/** The tool by which the agent asks for the operator's Chrome; its card is the switch, not a grant. */
export const CHROME_ASK_TOOL = "BrowserAskOperatorChrome";

const APPROVAL_RE = /Approval key: ([0-9a-f]{12})/;
const REASON_RE = /needs (?:the operator's )?approval: (.+?) \(rule ([^)\s]+)\)/;
const OWN_RULES_RE = /^the operator's rules ask before/;

/** What a reason the app words names (the site, the app): the card's own line, as a command is for a shell call. */
export function ruleTarget(rule: string, hostWords: string): string {
  const found = rule === "browser.site" ? /open (\S+) in your own Chrome/.exec(hostWords)
    : rule === "browser.network" ? /reaches (\S+) \(/.exec(hostWords)
    : rule === "browser.sensitive" || rule === "computer.sensitive" ? / (?:on|in) (\S+)$/.exec(hostWords) : null;
  return found?.[1] ?? "";
}

/**
 * Why the policy asks, in the app's language. The host words its reasons for the agent, in English, and every
 * card used to show that sentence in the Russian app too; the reasons are a fixed set of templates keyed by
 * their rule, so the app words each one itself and the card's target (the command, path or address) stays on
 * its own line. Only a reason no template covers — the auto-review's, which a model writes — is shown as it came.
 */
export function ruleReason(rule: string, hostWords: string): string {
  if (rule && DICT[`approval.rule.${rule}`]) return t(`approval.rule.${rule}`);
  if (OWN_RULES_RE.test(hostWords)) return t("approval.rule.own");
  return hostWords;
}

const BLOCKED_RE = /Blocked by the auto-review: (.+?) \(rule review\.[a-z_]+\)/s;

/** The reviewer's reason when a tool result is the auto-review's block (``block_text`` on the host), else null. */
export function blockedReason(content: string): string | null {
  const reason = BLOCKED_RE.exec(content)?.[1]?.trim();
  return reason ? reason.slice(0, 300) : null;
}

type CallLike = { id: string; name: string; arguments: Record<string, unknown> };
type MessageLike = { run_id?: string | null; tool_calls: CallLike[]; tool_results: { id: string; content: string; is_error: boolean }[] };

/** The types of request the composer's card answers; a hand-over and a handoff are answered from the list. */
const CARD_TYPES = new Set(["policy", "blocked", "chrome", "webgl"]);

/** Whether a request is one the card can answer: Allow or Deny, at the session that owns it. */
export function cardRequest(r: Pick<WaitingRequest, "type" | "key">): boolean {
  return CARD_TYPES.has(r.type) && /^[0-9a-f]{12}$/.test(r.key);
}

/**
 * A request as the host lists it (`waiting`), as the card draws it: no transcript is read, so a helper's
 * request — refused in the helper's conversation, which this screen does not hold — is drawn the same way
 * as the conversation's own. The call id is the request's own id, so an answer given on this screen is
 * remembered as any other and the card moves on.
 */
export function requestApproval(r: WaitingRequest, sessionId: string): Approval {
  const helper = r.asker.session_id !== sessionId;
  const base = { key: r.key, callId: `request:${r.id}`, tool: r.tool, ...(r.owner.session_id !== sessionId ? { owner: r.owner.session_id } : {}), ...(helper ? { asker: r.asker } : {}) };
  if (r.chrome) return { ...base, detail: r.chrome.reason, chrome: { name: r.chrome.name, reason: r.chrome.reason } };
  return { ...base, detail: r.text.split("\n")[0].slice(0, 160), ...(r.blocked ? { blocked: r.blocked } : {}), ...(r.diff ? { diff: r.diff } : {}) };
}

/** The call id the host's listing of an answered request has: a refusal answered from the transcript's
 *  card is the same request as the host's row for it, and neither may come back until the list is read. */
export function requestCallId(a: Pick<Approval, "key" | "owner">, sessionId: string): string {
  return `request:policy:${a.owner ?? sessionId}:${a.key}`;
}

/**
 * The card under the conversation: its own newest refusal, read from the transcript as before, else the
 * newest request the host lists that this screen has not answered — a helper's, or one of its own whose
 * refusal is past the end of what was read. `count` is how many the card answers in all, so it can say
 * there are more and lead to the list.
 */
export function waitingApproval(own: Approval | null, waiting: readonly WaitingRequest[] | null | undefined, sessionId: string, seen: ReadonlySet<string>): Approval | null {
  const open = (waiting ?? []).filter(cardRequest);
  const count = open.length;
  if (own) return count > 1 ? { ...own, count } : own;
  const unseen = open.filter((r) => !seen.has(`request:${r.id}`));
  const newest = unseen[unseen.length - 1];
  if (!newest) return null;
  const approval = requestApproval(newest, sessionId);
  return count > 1 ? { ...approval, count } : approval;
}

/** What the host says about the session's requests: the keys still waiting on the operator, and the
 *  newest run it knows of. */
export type ApprovalState = { open: readonly string[] | null | undefined; runId?: string | null };

/**
 * The most recent refusal still waiting on the operator: the last error result that names an
 * approval key, read off the end of the history, where the refusal that matters is.
 *
 * Offered only when the host still lists the key as open and the refusal belongs to the newest run.
 * The transcript keeps every refusal for good and `seen` lives only as long as the screen, so read
 * from those two alone a request answered days before — in this window, on another device, in
 * Telegram — came back as an open card on every reload, and went away only when a new run pushed it
 * out of the last messages. The host closes a request when the next run starts; checking the run
 * here as well keeps a card from outliving it between that start and the next read.
 *
 * `seen` holds the refused calls the operator answered on this screen, by call id and not by key.
 * The key is a hash of the action, so the agent trying the same click again after an Allow is a new
 * request under the old key: kept by key, the screen that had answered the first one never offered
 * the second, and the only buttons left were inside the folded steps.
 */
export function pendingApproval(messages: readonly MessageLike[], seen: ReadonlySet<string>, host: ApprovalState, lastMessages = 12): Approval | null {
  if (!host.open?.length) return null;
  const open = new Set(host.open);
  const calls = new Map<string, CallLike>();
  const tail = messages.slice(-lastMessages);
  const newestRun = host.runId || [...messages].reverse().find((m) => m.run_id)?.run_id || "";
  for (const m of messages) for (const c of m.tool_calls) calls.set(c.id, c);
  for (let i = tail.length - 1; i >= 0; i--) {
    if (newestRun && tail[i].run_id && tail[i].run_id !== newestRun) return null;
    for (const r of [...tail[i].tool_results].reverse()) {
      if (!r.is_error) continue;
      const key = APPROVAL_RE.exec(r.content)?.[1];
      if (!key || seen.has(r.id) || !open.has(key)) continue;
      const call = calls.get(r.id);
      const a = call?.arguments ?? {};
      if (call?.name === CHROME_ASK_TOOL) {
        const reason = typeof a.reason === "string" ? a.reason.trim().slice(0, 300) : "";
        return { key, callId: r.id, tool: call.name, detail: reason, chrome: { name: /«([^»]{1,80})»/.exec(r.content)?.[1] ?? "Chrome", reason } };
      }
      // A browser action has no command, path or address to quote: the reason the host gave for asking
      // ("this would submit a form on …") is what says what Allow lets through.
      // A helper's task is what Allow lets through, as a command is for a shell call.
      const said = typeof a.command === "string" ? a.command : typeof a.path === "string" ? a.path : typeof a.url === "string" ? a.url
        : call?.name === "Helper" && typeof a.task === "string" ? a.task : "";
      const found = REASON_RE.exec(r.content);
      const why = found ? ruleReason(found[2] ?? "", found[1].trim()) : "";
      const target = said || (found ? ruleTarget(found[2] ?? "", found[1].trim()) : "");
      const detail = target || why;
      const blocked = blockedReason(r.content);
      const reason = target && why ? why.slice(0, 300) : "";
      return { key, callId: r.id, tool: call?.name ?? "", detail: detail.split("\n")[0].slice(0, 160), ...(blocked ? { blocked } : {}), ...(reason ? { reason } : {}) };
    }
  }
  return null;
}

/** What makes the agent's questions the same questions, whatever object carries them. The session is
 *  read again every few seconds, and every read carries the pending questions as a new array: keyed on
 *  that array, the answers the operator had started were wiped by a refresh between picking an option
 *  and pressing Reply, and Reply then found nothing chosen and did nothing. */
export function questionsKey(questions: readonly Question[] | null | undefined): string {
  return JSON.stringify((questions ?? []).map((q) => [q.question, q.header ?? "", (q.options ?? []).map((o) => o.label), !!q.multiSelect, !!q.allow_custom]));
}

/** Names only: context should orient the operator without repeating full filesystem paths. */
export type ComposerPlace = { project?: string; workspace?: string; system?: boolean };
export function composerContext(place?: ComposerPlace): { kind: "project" | "workspace"; name: string }[] {
  if (!place || place.system) return [];
  const short = (value = "") => value.trim().replace(/[\\/]+$/, "").split(/[\\/]/).at(-1) ?? "";
  const project = short(place.project);
  const workspace = short(place.workspace);
  const chips: { kind: "project" | "workspace"; name: string }[] = [];
  if (project) chips.push({ kind: "project", name: project });
  if (workspace && workspace !== "." && workspace.toLocaleLowerCase() !== project.toLocaleLowerCase() && !/^[a-f0-9-]{12,}$/i.test(workspace)) {
    chips.push({ kind: "workspace", name: workspace });
  }
  return chips;
}
