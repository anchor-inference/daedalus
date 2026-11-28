// The conversation with the Archivist. It is an ordinary session of the app (its streaming, steps,
// attachments, stop and model are the chat's own), opened the way the main chat is: the mode asks for
// its session and draws `SessionScreen` around it. What is the mode's own sits around the chat: its
// `[[wikilinks]]` become links with the wiki's hover card, its tools carry their own names, an answer
// offers what to do next, and the side lists the nineteen tools the Archivist has.

import { Suspense, useEffect, useState } from "react";
import { api } from "../api";
import { SessionScreen } from "../chunks";
import { t } from "../i18n";
import { Icon } from "../icons";
import { setWikilinkResolver } from "../md";
import { messageBody } from "../project/goalmodel";
import { atlasPath, navigate } from "../router";
import { PageHeader, useMedia } from "../shell";
import { invalidate, useQuery } from "../store";
import { errorText } from "../ui";
import { Button, EmptyState, Sheet } from "../ui/primitives";
import type { SessionDetail } from "../api";
import { resolveWikilinks, useLinks } from "./api";
import { ATLAS_TOOL_GROUPS, suggestedActions } from "./tools";
import { PreviewCard, usePreview } from "./WikiView";

const CHAT_KEY = "/api/atlas/chat";

function ToolList() {
  return (
    <div className="atlas-tools" data-tools={ATLAS_TOOL_GROUPS.reduce((n, g) => n + g.tools.length, 0)}>
      <p className="atlas-tools-note">{t("atlas.chat.toolsNote")}</p>
      {ATLAS_TOOL_GROUPS.map((group, gi) => (
        <section key={group.id} className="atlas-tools-group" aria-labelledby={`atlas-tools-${group.id}`}>
          <h3 id={`atlas-tools-${group.id}`} className="atlas-tools-h"><span className="num">{gi + 1}.</span>{t(`atlas.chat.group.${group.id}`)}<span className="num">{group.tools.length}</span></h3>
          <ul>
            {group.tools.map((tool) => (
              <li key={tool} className="atlas-tools-row" data-tool={tool}>
                <code className="atlas-tool">{tool}</code>
                <span className="atlas-tools-line">{t(`atlas.tool.${tool}.line`)}</span>
              </li>
            ))}
          </ul>
        </section>
      ))}
    </div>
  );
}

const EXAMPLES = ["atlas.chat.ex1", "atlas.chat.ex2", "atlas.chat.ex3", "atlas.chat.ex4"];

/** Under the latest turn: what to ask while the conversation is empty, and what to do next after an
 *  answer. A button sends the request as the operator's own message, so the Archivist does it with its
 *  tools and the step is in the conversation like any other. */
function Flow({ sessionId, toast }: { sessionId: string; toast: (text: string) => void }) {
  const { data } = useQuery<SessionDetail>(`/api/sessions/${sessionId}?tail=6`, { pollMs: 8000, staleMs: 2000 });
  const [sent, setSent] = useState<string | null>(null);
  const messages = data?.messages ?? [];
  const last = [...messages].reverse().find((m) => m.role === "assistant" && m.text?.trim());
  const busy = data?.status === "running";
  const send = async (text: string, id: string) => {
    setSent(id);
    try {
      await api.post(`/api/sessions/${sessionId}/messages`, messageBody(text, {}));
      invalidate(`/api/sessions/${sessionId}`);
    } catch (e) {
      toast(errorText(e));
      setSent(null);
    }
  };
  if (data && messages.length === 0) {
    return (
      <div className="atlas-chat-empty" data-state="empty">
        <EmptyState icon="chat" title={t("atlas.chat.emptyTitle")} body={t("atlas.chat.emptyBody")} />
        <div className="atlas-chat-examples">
          {EXAMPLES.map((key) => <Button key={key} size="sm" onClick={() => void send(t(key), key)} disabled={sent !== null} data-example={key}>{t(key)}</Button>)}
        </div>
      </div>
    );
  }
  if (!last || busy) return null;
  const actions = suggestedActions(last.text);
  if (actions.length === 0) return null;
  return (
    <div className="atlas-chat-actions" role="group" aria-label={t("atlas.chat.next")} data-for={last.seq}>
      {actions.includes("calendar") && <Button size="sm" icon="calendar" disabled={sent === `cal-${last.seq}`} onClick={() => void send(t("atlas.chat.askCalendar"), `cal-${last.seq}`)} data-action="suggest-calendar">{t("atlas.chat.calendar")}</Button>}
      {actions.includes("task") && <Button size="sm" icon="board" disabled={sent === `task-${last.seq}`} onClick={() => void send(t("atlas.chat.askTask"), `task-${last.seq}`)} data-action="suggest-task">{t("atlas.chat.task")}</Button>}
      {actions.includes("page") && <Button size="sm" icon="book" disabled={sent === `page-${last.seq}`} onClick={() => void send(t("atlas.chat.askPage"), `page-${last.seq}`)} data-action="suggest-page">{t("atlas.chat.page")}</Button>}
    </div>
  );
}

export function ArchivistChat({ toast }: { toast: (text: string) => void }) {
  const { data, error, refresh } = useQuery<{ session_id: string; model: string; busy: boolean }>(CHAT_KEY, { staleMs: 30000 });
  const [opening, setOpening] = useState<string | null>(null);
  const [tools, setTools] = useState(false);
  const wide = useMedia("(min-width: 1280px)");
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
  // second title. What the mode adds sits in the side column, or in one slim row when there is none.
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
          {!wide && (
            <div className="atlas-chat-bar">
              <Button size="sm" icon="wrench" onClick={() => setTools(true)} data-action="chat-tools">{t("atlas.chat.tools", { n: 19 })}</Button>
              <Button size="sm" icon="plus" onClick={() => void fresh()} data-action="chat-new">{t("atlas.chat.new")}</Button>
            </div>
          )}
          {!sessionId ? <div className="empty">{t("common.loading")}</div> : (
            <Suspense fallback={<div className="empty">{t("common.loading")}</div>}>
              <SessionScreen key={sessionId} id={sessionId} onBack={() => navigate(atlasPath("drop"))} toast={toast}
                flow={<Flow sessionId={sessionId} toast={toast} />} placeholder={t("atlas.chat.composer")} embedded />
            </Suspense>
          )}
          {at && <PreviewCard at={at} />}
        </div>
        {wide && (
          <aside className="atlas-chat-side" aria-label={t("atlas.chat.toolsTitle")}>
            <div className="atlas-chat-side-top">
              <span className="atlas-chat-side-model">{data?.model ? t("atlas.chat.model", { model: data.model }) : t("atlas.chat.subtitle")}</span>
              <Button size="sm" icon="plus" onClick={() => void fresh()} data-action="chat-new">{t("atlas.chat.new")}</Button>
            </div>
            <h2 className="atlas-chat-side-h"><Icon name="wrench" size={16} />{t("atlas.chat.toolsTitle")}<span className="num">19</span></h2>
            <ToolList />
          </aside>
        )}
      </div>
      {tools && <Sheet title={t("atlas.chat.toolsTitle")} onClose={() => setTools(false)} size="md"><ToolList /></Sheet>}
    </>
  );
}
