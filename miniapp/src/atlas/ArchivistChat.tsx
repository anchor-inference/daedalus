// The conversation with the Archivist. It is an ordinary session of the app (its streaming, steps,
// attachments, stop and model are the chat's own), opened the way the main chat is: the mode asks for
// its session and draws `SessionScreen` around it. What is the mode's own sits around the chat: its
// `[[wikilinks]]` become links with the wiki's hover card, its tools carry their own names, an answer
// offers what to do next. The tools themselves are not listed for the reader: they are the agent's
// means, seen where they are used, as steps of an answer.

import { Suspense, useEffect, useState } from "react";
import { api } from "../api";
import { absDate } from "../format";
import { SessionScreen } from "../chunks";
import { t } from "../i18n";
import { setWikilinkResolver } from "../md";
import { messageBody } from "../project/goalmodel";
import { atlasPath, navigate } from "../router";
import { PageHeader } from "../shell";
import { invalidate, useQuery } from "../store";
import { errorText } from "../ui";
import { Button, EmptyState } from "../ui/primitives";
import type { SessionDetail } from "../api";
import { resolveWikilinks, useLinks } from "./api";
import { PreviewCard, usePreview } from "./WikiView";

const CHAT_KEY = "/api/atlas/chat";

const EXAMPLES = ["atlas.chat.ex1", "atlas.chat.ex2", "atlas.chat.ex3", "atlas.chat.ex4"];

type Offered = { id: string; kind: "calendar" | "task" | "page"; title: string; date?: string; page?: string; project?: string; done: Record<string, unknown> | null };

/** Under the latest answer: exactly what the Archivist offered for it (its SuggestNext call), each a button
 *  that does the thing when pressed — the event booked with its date shown first, the task on the project's
 *  board, the page made. No offer, no buttons: nothing is guessed from the answer's words. */
function Flow({ sessionId, toast }: { sessionId: string; toast: (text: string) => void }) {
  const { data } = useQuery<SessionDetail>(`/api/sessions/${sessionId}?tail=6`, { pollMs: 8000, staleMs: 2000 });
  const busy = data?.status === "running";
  const key = `${CHAT_KEY}/actions?session=${encodeURIComponent(sessionId)}`;
  const offer = useQuery<{ actions: Offered[] }>(busy ? null : key, { pollMs: 15000, staleMs: 2000 });
  const [pressed, setPressed] = useState<string | null>(null);
  const actions = offer.data?.actions ?? [];
  if (busy || actions.length === 0) return null;
  const run = async (action: Offered) => {
    setPressed(action.id);
    try {
      await api.post(`${CHAT_KEY}/actions/${encodeURIComponent(action.id)}?session=${encodeURIComponent(sessionId)}`, {});
      toast(t(`atlas.chat.done.${action.kind}`, { title: action.title, date: action.date ? absDate(action.date) : "", project: action.project ?? "" }));
      invalidate(key);
    } catch (e) {
      toast(errorText(e));
    } finally {
      setPressed(null);
    }
  };
  const label = (a: Offered) => a.kind === "calendar" ? t("atlas.chat.offer.calendar", { title: a.title, date: a.date ? absDate(a.date) : "" })
    : a.kind === "task" ? t("atlas.chat.offer.task", { project: a.project ?? "" }) : t("atlas.chat.offer.page", { title: a.title });
  return (
    <div className="atlas-chat-actions" role="group" aria-label={t("atlas.chat.next")}>
      {actions.map((a) => (
        <Button key={a.id} size="sm" icon={a.done ? "check" : a.kind === "calendar" ? "calendar" : a.kind === "task" ? "board" : "book"} disabled={!!a.done || pressed !== null}
          onClick={() => void run(a)} data-action={`suggest-${a.kind}`} data-done={a.done ? "" : undefined} title={a.title}>{label(a)}</Button>
      ))}
    </div>
  );
}

/** An empty conversation's first screen, drawn by the chat in place of its own "write the first message":
 *  one empty state, with what one can ask the Archivist as buttons that send it. */
function ArchivistEmpty({ sessionId, toast }: { sessionId: string; toast: (text: string) => void }) {
  const [sent, setSent] = useState<string | null>(null);
  const send = async (key: string) => {
    setSent(key);
    try {
      await api.post(`/api/sessions/${sessionId}/messages`, messageBody(t(key), {}));
      invalidate(`/api/sessions/${sessionId}`);
    } catch (e) {
      toast(errorText(e));
      setSent(null);
    }
  };
  return (
    <div className="atlas-chat-empty" data-state="empty">
      <EmptyState icon="chat" title={t("atlas.chat.emptyTitle")} body={t("atlas.chat.emptyBody")} />
      <div className="atlas-chat-examples">
        {EXAMPLES.map((key) => <Button key={key} size="sm" onClick={() => void send(key)} disabled={sent !== null} data-example={key}>{t(key)}</Button>)}
      </div>
    </div>
  );
}

export function ArchivistChat({ toast }: { toast: (text: string) => void }) {
  const { data, error, refresh } = useQuery<{ session_id: string; model: string; busy: boolean }>(CHAT_KEY, { staleMs: 30000 });
  const [opening, setOpening] = useState<string | null>(null);
  const { index } = useLinks();
  const [at, over, out, keys] = usePreview();
  const sessionId = data?.session_id || opening || "";
  useEffect(() => {
    if (!data || data.session_id || opening !== null) return;
    setOpening("");
    api.post<{ session_id: string }>(CHAT_KEY, {}).then((made) => {
      setOpening(made.session_id);
      invalidate(CHAT_KEY);
    }, (e) => {
      toast(errorText(e));
      setOpening(null);
    });
  }, [data, opening, toast]);
  // The chat's renderer turns `[[wikilinks]]` into the mode's links only while this screen is up.
  useEffect(() => {
    if (index.size === 0) return;
    setWikilinkResolver((text) => resolveWikilinks(text, index));
    return () => setWikilinkResolver(null);
  }, [index]);
  const fresh = async () => {
    try {
      const made = await api.post<{ session_id: string }>(`${CHAT_KEY}/replace`, {});
      setOpening(made.session_id);
      invalidate(CHAT_KEY);
    } catch (e) {
      toast(errorText(e));
    }
  };
  const header = <PageHeader title={t("atlas.view.chat")} subtitle={t("atlas.chat.subtitle")} />;
  if (error && !data) {
    return <>{header}<div className="screen page-list"><EmptyState icon="alert" tone="bad" title={t("atlas.chat.error")} body={error} action={<Button onClick={() => void refresh()}>{t("common.retry")}</Button>} /></div></>;
  }
  // The session draws its own head (title, model, stop); a second page header over it would be a
  // second title. What the mode adds sits in one slim row above it.
  return (
    <>
      <div className="screen page-full atlas-chat" data-atlas-view="chat">
        <div className="atlas-chat-main" onMouseOver={over} onMouseLeave={out} onFocus={keys.onFocus} onBlur={keys.onBlur} onPointerDown={keys.onPointerDown} onClick={(e) => {
          // A wikilink in an answer opens the page through the router, as the wiki's own links do.
          const link = (e.target as Element).closest?.("a[href^='/app/atlas/']") as HTMLAnchorElement | null;
          if (!link || e.metaKey || e.ctrlKey || e.shiftKey) return;
          e.preventDefault();
          e.stopPropagation();
          if (keys.tapped(e)) return;
          out();
          navigate(link.getAttribute("href")!);
        }}>
          {/* One header, the chat's own: "new conversation" joins its actions, and the model is named where the
              composer names it, once, rather than in a second bar that could disagree with it. */}
          {!sessionId ? <div className="empty">{t("common.loading")}</div> : (
            <Suspense fallback={<div className="empty">{t("common.loading")}</div>}>
              <SessionScreen key={sessionId} id={sessionId} onBack={() => navigate(atlasPath("drop"))} toast={toast}
                flow={<Flow sessionId={sessionId} toast={toast} />} placeholder={t("atlas.chat.composer")} embedded
                headActions={<Button size="sm" icon="plus" onClick={() => void fresh()} data-action="chat-new">{t("atlas.chat.new")}</Button>}
                emptyState={<ArchivistEmpty sessionId={sessionId} toast={toast} />} />
            </Suspense>
          )}
          {at && <PreviewCard at={at} />}
        </div>
      </div>
    </>
  );
}
