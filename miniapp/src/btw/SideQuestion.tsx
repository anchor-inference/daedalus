// The side question's conversation (/btw), as a side chat draws it (sidechat/SideChats.tsx owns the frame).
// It is a conversation from the first moment: the host opens the side question's session at once, lent
// the chat's conversation, and the session is drawn by the caller (so this file does not import the
// session screen that imports it) with its composer, which takes files, pictures, a paste and a drop as
// the chat's own does. A question typed after /btw is asked in it; a passage chosen in an answer waits
// in its composer for the question. The chat's own run goes on untouched, and nothing here reaches it.

import { type MutableRefObject, type ReactNode, useCallback, useEffect, useRef, useState } from "react";
import { api } from "../api";
import { t } from "../i18n";
import { Icon } from "../icons";
import { errorText } from "../ui";
import { Banner } from "../ui/primitives";
import type { BtwView } from "./btw";

/** What the side question's composer is handed: a passage to ask about, new with each `n`. */
export type SideDraft = { text: string; n: number };

export type SideQuestionProps = {
  parentId: string;
  /** What was asked after /btw, or nothing from the button. */
  question: string;
  /** A passage of an answer, quoted, that the operator selected and wants to ask about: it goes into the
   *  composer with the caret after it, where the question is typed. */
  prefill?: string;
  /** Changes with every /btw, every press of the button and every passage. */
  ask: number;
  /** Where the frame's "New question" finds this side question's own. */
  restart: MutableRefObject<(() => void) | null>;
  /** The side question's session, drawn by the screen that owns the side chat. */
  chat: (sessionId: string, options: { draft?: SideDraft; emptyState: ReactNode }) => ReactNode;
};

export function SideQuestion({ parentId, question, prefill, ask, restart, chat }: SideQuestionProps) {
  const [current, setCurrent] = useState<BtwView | null>(null);
  const [error, setError] = useState("");
  const [draft, setDraft] = useState<SideDraft | undefined>(undefined);
  const path = `/api/sessions/${encodeURIComponent(parentId)}/btw`;
  // The host keeps the chat's open side question and asks a question in it; only "New question" (fresh)
  // replaces it. So a second /btw is a follow-up in the same conversation, not a new window's worth.
  const open = useCallback(async (text: string, fresh: boolean) => {
    setError("");
    if (fresh) setCurrent(null);
    try {
      const opened = await api.post<{ btw: BtwView }>(path, { question: text, fresh });
      setCurrent(opened.btw);
    } catch (e) {
      setError(errorText(e));
    }
  }, [path]);
  restart.current = () => { setDraft(undefined); void open("", true); };
  const asked = useRef(question);
  asked.current = question;
  const passage = useRef(prefill);
  passage.current = prefill;
  const opened = useRef(false);
  useEffect(() => {
    const text = asked.current.trim();
    if (text || !opened.current) void open(text, false);
    opened.current = true;
    if (passage.current) setDraft({ text: passage.current, n: ask });
  }, [ask, open]);
  // Closing the side chat, or leaving the chat, ends the side question: the host deletes its session and
  // stops an answer still being written, so nothing is left running that no window shows.
  useEffect(() => () => { void api.delete(path).catch(() => undefined); }, [path]);

  const empty = (
    <div className="btw-empty">
      <Icon name="ask" size={20} />
      <p>{t("btw.note")}</p>
    </div>
  );
  return (
    <div className="coach-body btw-body">
      {error && <div className="coach-note"><Banner tone="bad" icon="alert" action={<button type="button" className="btn small" onClick={() => void open(asked.current.trim(), false)}>{t("btw.retry")}</button>}>{t("btw.failed", { error })}</Banner></div>}
      {current ? <div className="coach-chat">{chat(current.session_id, { draft, emptyState: empty })}</div>
        : !error && <div className="coach-note sub" role="status">{t("btw.starting")}</div>}
    </div>
  );
}
