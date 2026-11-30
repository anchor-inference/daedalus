// The assistant's helpers under its conversation: each one an ordinary subagent's card (name, status, the step
// it is on, how long, what it runs on and has cost, stop, its whole conversation one press away), with the mark
// that says whether it works in the sandbox or on the operator's own machine. The list is the subagents' own
// read of the assistant's session, so a helper here and a helper in any chat's panel are the same thing.

import { useEffect, useRef, useState } from "react";
import { api, type SubagentView } from "../api";
import { useEvent, useStreamUp } from "../events";
import { t } from "../i18n";
import { navigate, sessionPath } from "../router";
import { errorText } from "../ui";
import { SubagentCard, SUBAGENTS_EVENT_DEBOUNCE_MS, SUBAGENTS_POLL_MS, subagentActive, subagentPhase, touchesSubagents } from "../subagents";

/** The helpers shown under the conversation: every one still at work, and the newest few that finished. */
export function shownHelpers(children: readonly SubagentView[], finished = 3): SubagentView[] {
  const active = children.filter((c) => subagentActive(subagentPhase(c)));
  const done = children.filter((c) => !subagentActive(subagentPhase(c))).slice(0, finished);
  return [...active, ...done];
}

export function Helpers({ sessionId, toast }: { sessionId: string; toast: (text: string) => void }) {
  const [children, setChildren] = useState<SubagentView[]>([]);
  const load = (gone: () => boolean = () => false) =>
    api.get<{ subagents: SubagentView[] }>(`/api/sessions/${sessionId}/subagents`)
      .then((answer) => !gone() && setChildren(answer.subagents ?? []))
      .catch(() => undefined);
  useEffect(() => {
    let gone = false;
    void load(() => gone);
    return () => { gone = true; };
  }, [sessionId]);
  const known = useRef<Set<string>>(new Set());
  known.current = new Set(children.map((c) => c.session_id));
  const soon = useRef<number | null>(null);
  useEffect(() => () => { if (soon.current) window.clearTimeout(soon.current); }, [sessionId]);
  useEvent(["session.created", "session.status", "session.deleted", "run.finished"], (event) => {
    if (!touchesSubagents(event, sessionId, known.current) || soon.current) return;
    soon.current = window.setTimeout(() => { soon.current = null; void load(); }, SUBAGENTS_EVENT_DEBOUNCE_MS);
  }, [sessionId]);
  const live = useStreamUp();
  const working = children.some((c) => subagentActive(subagentPhase(c)));
  useEffect(() => {
    if (!working && live) return;
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") void load();
    }, SUBAGENTS_POLL_MS);
    return () => window.clearInterval(timer);
  }, [sessionId, working, live]);
  const shown = shownHelpers(children);
  if (!shown.length) return null;
  const stop = async (id: string) => {
    try {
      await api.post(`/api/sessions/${id}/stop`);
      void load();
    } catch (e) {
      toast(errorText(e));
    }
  };
  const now = Date.now();
  return (
    <section className="atlas-helpers" aria-label={t("atlas.helpers.title")} data-atlas-helpers>
      <div className="dt-label"><span>{t("atlas.helpers.title")}</span><span className="dt-aside">{children.length}</span></div>
      {shown.map((child) => (
        <SubagentCard key={child.session_id} child={child} now={now} place
          onOpen={() => navigate(sessionPath(child.session_id))} onOpenFull={() => navigate(sessionPath(child.session_id))} onStop={() => void stop(child.session_id)} />
      ))}
    </section>
  );
}
