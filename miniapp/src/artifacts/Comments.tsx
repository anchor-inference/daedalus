// Comments on an artifact, as the viewer draws them: round pins with their author's letter over the
// artboards (or the page), a small box to write a new comment where the operator pressed, a thread's card with its messages,
// the reply field and what became of a message sent to the agent, and the list of every thread in
// the editor's panel. The pins' places are the canvas's to work out (it knows where the artboards
// are); everything here draws at the places it is given.

import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties, type KeyboardEvent as ReactKeyboardEvent, type ReactNode } from "react";
import { Icon } from "../icons";
import { plural, t } from "../i18n";
import { relTimeLong } from "../format";
import { errorText } from "../ui";
import { Button, IconButton, confirmDialog } from "../ui/primitives";
import { useLayer } from "../ui/primitives/layers";
import { commentsApi, mentionsAgent, numbered, useThreads, wantsAgent, type CommentAnchor, type Delivery, type Thread } from "./threads";
import "./editor.css";

/** A comment being written: where it will be pinned, where its box stands, and what it is about. */
export type CommentDraft = { anchor: CommentAnchor; left: number; top: number; about: string };

export type CommentFlow = {
  artifactId: string;
  threads: Thread[] | null;
  numbers: Map<string, number>;
  draft: CommentDraft | null;
  setDraft: (draft: CommentDraft | null) => void;
  /** The thread whose card is open. */
  openId: string | null;
  open: (id: string | null) => void;
  /** What became of each message asked to go to the agent, by message id, as the host last said. */
  deliveries: Record<string, Delivery>;
  busy: boolean;
  create: (text: string, send: boolean) => Promise<boolean>;
  reply: (thread: string, text: string, send: boolean) => Promise<boolean>;
  sendAgain: (thread: string, message: string) => Promise<void>;
  setStatus: (thread: string, status: "open" | "resolved") => Promise<void>;
  remove: (thread: string) => Promise<void>;
  /** The canvas's way to bring a thread's pin into view, registered by whatever draws the pins. */
  reveal: { current: ((id: string) => void) | null };
};

/** One artifact's comments and what is being done with them. `sessionId` is the chat the viewer is
 *  open beside: a message sent to the agent goes there, rather than wherever the host would pick. */
export function useCommentFlow(artifactId: string, sessionId: string | null, toast: (message: string) => void, enabled = true): CommentFlow {
  const store = useThreads(artifactId, enabled);
  const [draft, setDraft] = useState<CommentDraft | null>(null);
  const [openId, setOpenId] = useState<string | null>(null);
  const [deliveries, setDeliveries] = useState<Record<string, Delivery>>({});
  const [busy, setBusy] = useState(false);
  const reveal = useRef<((id: string) => void) | null>(null);
  const numbers = useMemo(() => numbered(store.threads ?? []), [store.threads]);
  const target = sessionId ? { session_id: sessionId } : {};

  const settle = useCallback((thread: Thread, delivery: Delivery, messageId: string | null) => {
    store.put(thread);
    if (delivery && messageId) setDeliveries((current) => ({ ...current, [messageId]: delivery }));
  }, [store]);

  async function guarded<T>(work: () => Promise<T>): Promise<T | null> {
    setBusy(true);
    try {
      return await work();
    } catch (error) {
      toast(errorText(error));
      return null;
    } finally {
      setBusy(false);
    }
  }

  return {
    artifactId,
    threads: store.threads,
    numbers,
    draft,
    setDraft: (next) => { setDraft(next); if (next) setOpenId(null); },
    openId,
    open: (id) => { setOpenId(id); if (id) setDraft(null); },
    deliveries,
    busy,
    create: async (text, send) => {
      if (!draft) return false;
      const answer = await guarded(() => commentsApi.create(artifactId, { anchor: draft.anchor, text, send_to_agent: send, ...target }));
      if (!answer) return false;
      settle(answer.thread, answer.delivery, answer.thread.messages[answer.thread.messages.length - 1]?.id ?? null);
      setDraft(null);
      // A comment asked to go to the agent opens as its thread, which says whether it went.
      setOpenId(answer.delivery ? answer.thread.id : null);
      return true;
    },
    reply: async (thread, text, send) => {
      const answer = await guarded(() => commentsApi.reply(artifactId, thread, { text, send_to_agent: send, ...target }));
      if (!answer) return false;
      settle(answer.thread, answer.delivery, answer.thread.messages[answer.thread.messages.length - 1]?.id ?? null);
      return true;
    },
    sendAgain: async (thread, message) => {
      const answer = await guarded(() => commentsApi.send(artifactId, thread, { message_id: message, ...target }));
      if (answer) settle(answer.thread, answer.delivery, message);
    },
    setStatus: async (thread, status) => {
      const answer = await guarded(() => commentsApi.status(artifactId, thread, status));
      if (answer) store.put(answer.thread);
    },
    remove: async (thread) => {
      const sure = await confirmDialog({ title: t("artifacts.comments.delete.title"), body: t("artifacts.comments.delete.body"), action: t("common.delete"), danger: true });
      if (!sure) return;
      const answer = await guarded(() => commentsApi.remove(artifactId, thread));
      if (answer) {
        store.drop(thread);
        setOpenId((current) => (current === thread ? null : current));
      }
    },
    reveal,
  };
}

// -- pins ---------------------------------------------------------------------------------------

/** A pin where the canvas put it, in the pin layer's pixels. */
/** Whether the agent began the thread; anyone else is the operator. */
function byAgent(thread: Thread): boolean {
  return thread.messages[0]?.author === "agent";
}

/** The letter on a thread's round mark: the first of the word the app calls its author by. The
 *  thread's number is for the list in the panel, where threads are told apart; on the canvas a
 *  pin says who is speaking, and the two colours say whether it is the operator or the agent. */
function initial(thread: Thread): string {
  const word = t(byAgent(thread) ? "artifacts.who.agent" : "artifacts.who.you");
  return (Array.from(word)[0] ?? "").toUpperCase();
}

export type PlacedPin = { thread: Thread; number: number; left: number; top: number; free: boolean; changed: boolean };

export function PinLayer({ pins, openId, onOpen }: { pins: readonly PlacedPin[]; openId: string | null; onOpen: (id: string) => void }) {
  return (
    <div className="af-cm-pins" data-ui="">
      {pins.map((pin) => {
        const words = pin.thread.messages[0]?.text ?? "";
        const label = `${t("artifacts.comments.pin", { n: pin.number })}${pin.changed ? `, ${t("artifacts.comments.changed")}` : ""}: ${words.slice(0, 80)}`;
        return (
          <button
            key={pin.thread.id}
            type="button"
            className={`af-cm-pin ${byAgent(pin.thread) ? "agent" : "operator"} ${pin.thread.status} ${pin.free ? "free" : ""} ${pin.changed ? "changed" : ""} ${openId === pin.thread.id ? "on" : ""}`}
            data-author={byAgent(pin.thread) ? "agent" : "operator"}
            style={{ left: pin.left, top: pin.top }}
            data-thread={pin.thread.id}
            aria-label={label}
            title={label}
            aria-expanded={openId === pin.thread.id}
            onPointerDown={(event) => event.stopPropagation()}
            onClick={() => onOpen(pin.thread.id)}
          >
            {initial(pin.thread)}
          </button>
        );
      })}
    </div>
  );
}

// -- the boxes over the view ----------------------------------------------------------------------

const CARD_W = 300;

/** Where a box beside a point stands inside a room of this size: to the right of the point and a
 *  little below it, moved in wherever it would hang out. */
function placeBox(left: number, top: number, room: { width: number; height: number }, height: number): CSSProperties {
  const width = Math.min(CARD_W, Math.max(200, room.width - 16));
  const x = Math.max(8, Math.min(left + 14, room.width - width - 8));
  const y = Math.max(8, Math.min(top + 8, room.height - height - 8));
  return { left: x, top: y, width };
}

function AgentToggle({ checked, onChange, mentioned }: { checked: boolean; onChange: (on: boolean) => void; mentioned: boolean }) {
  return (
    <label className={`af-cm-agent ${mentioned ? "mentioned" : ""}`}>
      <input type="checkbox" checked={checked || mentioned} disabled={mentioned} onChange={(event) => onChange(event.target.checked)} />
      <span>{t("artifacts.comments.send")}</span>
      {mentioned && <span className="af-cm-mention" role="status">{t("artifacts.comments.mention")}</span>}
    </label>
  );
}

/** A comment field: Ctrl+Enter sends, Escape leaves. */
function Field({ value, onChange, onSubmit, placeholder, label, autoFocus }: { value: string; onChange: (text: string) => void; onSubmit: () => void; placeholder: string; label: string; autoFocus?: boolean }) {
  const onKey = (event: ReactKeyboardEvent<HTMLTextAreaElement>) => {
    event.stopPropagation();
    if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
      event.preventDefault();
      onSubmit();
    }
  };
  return <textarea className="af-cm-field" value={value} rows={2} maxLength={8000} placeholder={placeholder} aria-label={label} autoFocus={autoFocus} onChange={(event) => onChange(event.target.value)} onKeyDown={onKey} />;
}

export function CommentComposer({ flow, room }: { flow: CommentFlow; room: { width: number; height: number } }) {
  const draft = flow.draft;
  const [text, setText] = useState("");
  const [send, setSend] = useState(false);
  const close = useCallback(() => flow.setDraft(null), [flow]);
  useLayer(close);
  if (!draft) return null;
  const mentioned = mentionsAgent(text);
  const submit = () => {
    if (!text.trim() || flow.busy) return;
    void flow.create(text.trim(), send).then((done) => { if (done) { setText(""); setSend(false); } });
  };
  return (
    <div className="af-cm-card af-cm-new" data-ui="" role="dialog" aria-label={t("artifacts.comments.new")} style={placeBox(draft.left, draft.top, room, 170)} onPointerDown={(event) => event.stopPropagation()}>
      {draft.about && <div className="af-cm-about" title={draft.about}><Icon name="target" size={12} /><span>{draft.about}</span></div>}
      <Field value={text} onChange={setText} onSubmit={submit} placeholder={t("artifacts.comments.placeholder")} label={t("artifacts.comments.new")} autoFocus />
      <div className="af-cm-row">
        <AgentToggle checked={send} onChange={setSend} mentioned={mentioned} />
        <span className="af-cm-gap" />
        <Button size="sm" variant="quiet" onClick={close}>{t("common.cancel")}</Button>
        <Button size="sm" variant="primary" busy={flow.busy} disabled={!text.trim()} onClick={submit}>{wantsAgent(text, send) ? t("artifacts.comments.post.agent") : t("artifacts.comments.post")}</Button>
      </div>
    </div>
  );
}

/** What became of a message asked to go to the agent, said calmly: a chat to send to is not always
 *  there, and the comment is kept either way. */
function DeliveryLine({ delivery }: { delivery: Delivery }) {
  if (!delivery) return null;
  if (delivery.sent) return <div className="af-cm-delivery sent" role="status" data-delivery="sent"><Icon name="check" size={12} />{t("artifacts.comments.delivery.sent")}</div>;
  const kind = delivery.error === "no_chat" ? "no_chat" : "refused";
  return (
    <div className={`af-cm-delivery ${kind}`} role="status" data-delivery={kind}>
      <Icon name={kind === "no_chat" ? "info" : "alert"} size={12} />
      <span>{kind === "no_chat" ? t("artifacts.comments.delivery.nochat") : t("artifacts.comments.delivery.refused", { detail: delivery.detail || "—" })}</span>
    </div>
  );
}

export function ThreadCard({ flow, thread, left, top, room, about }: { flow: CommentFlow; thread: Thread; left: number; top: number; room: { width: number; height: number }; about: string }) {
  const [text, setText] = useState("");
  const [send, setSend] = useState(false);
  const close = useCallback(() => flow.open(null), [flow]);
  useLayer(close);
  const list = useRef<HTMLDivElement>(null);
  useEffect(() => {
    list.current?.scrollTo({ top: list.current.scrollHeight });
  }, [thread.messages.length]);
  const number = flow.numbers.get(thread.id) ?? 0;
  const mentioned = mentionsAgent(text);
  const submit = () => {
    if (!text.trim() || flow.busy) return;
    void flow.reply(thread.id, text.trim(), send).then((done) => { if (done) { setText(""); setSend(false); } });
  };
  const resolved = thread.status === "resolved";
  return (
    <div className="af-cm-card af-cm-thread" data-ui="" data-thread-card={thread.id} role="dialog" aria-label={t("artifacts.comments.pin", { n: number })} style={placeBox(left, top, room, 320)} onPointerDown={(event) => event.stopPropagation()}>
      <div className="af-cm-head">
        <span className={`af-cm-face ${byAgent(thread) ? "agent" : "operator"}`} aria-hidden="true">{initial(thread)}</span>
        <span className="af-cm-about" title={about}>{about || t("artifacts.comments.whole")}</span>
        <span className="af-cm-gap" />
        <IconButton icon={resolved ? "undo" : "check"} size={28} label={resolved ? t("artifacts.comments.reopen") : t("artifacts.comments.resolve")} onClick={() => void flow.setStatus(thread.id, resolved ? "open" : "resolved")} />
        <IconButton icon="trash" size={28} label={t("artifacts.comments.delete")} onClick={() => void flow.remove(thread.id)} />
        <IconButton icon="close" size={28} label={t("common.close")} onClick={close} />
      </div>
      <div ref={list} className="af-cm-messages" role="list">
        {thread.messages.map((message) => {
          const delivery = flow.deliveries[message.id];
          const agent = message.author === "agent";
          return (
            <div key={message.id} role="listitem" className={`af-cm-message ${agent ? "agent" : "operator"}`} data-message={message.id}>
              <div className="af-cm-meta">
                <span className="af-cm-who"><Icon name={agent ? "bots" : "user"} size={12} />{t(agent ? "artifacts.who.agent" : "artifacts.who.you")}</span>
                <time dateTime={message.created_at ?? undefined}>{relTimeLong(message.created_at)}</time>
                {!agent && message.sent_to_agent && <span className="af-cm-sent" title={t("artifacts.comments.delivery.sent")}><Icon name="forward" size={11} />{t("artifacts.comments.sent.short")}</span>}
              </div>
              <div className="af-cm-text">{message.text}</div>
              {!agent && !message.sent_to_agent && (
                <button type="button" className="af-cm-resend" disabled={flow.busy} onClick={() => void flow.sendAgain(thread.id, message.id)}>
                  <Icon name="forward" size={12} />{t("artifacts.comments.send.this")}
                </button>
              )}
              <DeliveryLine delivery={delivery ?? null} />
            </div>
          );
        })}
      </div>
      <Field value={text} onChange={setText} onSubmit={submit} placeholder={resolved ? t("artifacts.comments.reply.reopens") : t("artifacts.comments.reply")} label={t("artifacts.comments.reply")} />
      <div className="af-cm-row">
        <AgentToggle checked={send} onChange={setSend} mentioned={mentioned} />
        <span className="af-cm-gap" />
        <Button size="sm" variant="primary" busy={flow.busy} disabled={!text.trim()} onClick={submit}>{t("artifacts.comments.reply.send")}</Button>
      </div>
    </div>
  );
}

// -- the list -----------------------------------------------------------------------------------

/** Every thread of the artifact, open ones first; a press opens a thread's card and brings its pin
 *  into view. `where` names what a thread is pinned to, for its row. */
export function CommentsList({ flow, where, empty }: { flow: CommentFlow; where: (thread: Thread) => string; empty?: ReactNode }) {
  const [shown, setShown] = useState<"open" | "resolved">("open");
  const threads = flow.threads;
  if (!threads) return <div className="af-ed-empty" role="status">{t("common.loading")}</div>;
  const open = threads.filter((thread) => thread.status === "open");
  const resolved = threads.filter((thread) => thread.status === "resolved");
  const rows = shown === "open" ? open : resolved;
  return (
    <div className="af-cm-list">
      <div className="af-cm-filter" role="tablist" aria-label={t("artifacts.comments")}>
        <button type="button" role="tab" aria-selected={shown === "open"} className={shown === "open" ? "on" : ""} onClick={() => setShown("open")}>{t("artifacts.comments.open")} <span>{open.length}</span></button>
        <button type="button" role="tab" aria-selected={shown === "resolved"} className={shown === "resolved" ? "on" : ""} onClick={() => setShown("resolved")}>{t("artifacts.comments.resolved")} <span>{resolved.length}</span></button>
      </div>
      {rows.length === 0 && (empty && shown === "open" ? empty : <div className="af-ed-empty">{t(shown === "open" ? "artifacts.comments.none" : "artifacts.comments.none.resolved")}</div>)}
      <div role="list" className="af-cm-rows">
        {rows.map((thread) => {
          const first = thread.messages[0];
          const replies = thread.messages.length - 1;
          return (
            <button
              key={thread.id}
              type="button"
              role="listitem"
              className={`af-cm-rowitem ${flow.openId === thread.id ? "on" : ""}`}
              data-thread-row={thread.id}
              onClick={() => { flow.open(thread.id); flow.reveal.current?.(thread.id); }}
            >
              <span className={`af-cm-num ${thread.status}`}>{flow.numbers.get(thread.id) ?? ""}</span>
              <span className="af-cm-rowmain">
                <span className="af-cm-rowtext">{first?.text ?? ""}</span>
                <span className="af-cm-rowmeta">{[where(thread), replies > 0 ? plural("artifacts.comments.replies", replies) : ""].filter(Boolean).join(" · ")}</span>
              </span>
            </button>
          );
        })}
      </div>
    </div>
  );
}
