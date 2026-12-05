// What waits for the operator in this conversation and under it, as one list in the right panel: every
// request with who asks (the chat's own agent, or which helper by the name it was given), what it asks in
// the words the composer's card uses, how long it has waited and how long it still will, and its answers
// right there. The card under the conversation shows one request at a time; this is where the operator
// sees them all — a subagent's refusal, a quick agent's ask for their Chrome, a hand-over in the browser —
// and answers any of them. Each answer goes to the session that owns the request, which the host names.

import { useEffect, useState } from "react";
import { api, type WaitingRequest } from "./api";
import { CHROME_ASK_TOOL } from "./composer";
import { Icon, type IconName } from "./icons";
import { plural, t } from "./i18n";
import { duration } from "./format";
import { needWords } from "./browser/model";
import { errorText } from "./ui";
import { ServerGrantButton } from "./servergrant";
import "./approvallist.css";

/** How a request is answered from the list. */
export type RequestAnswer = "grant" | "refuse" | "grant-similar" | "done" | "decline";

/** Send one answer to where it belongs: the policy routes of the owning session, a handoff's own route,
 *  a browser group's decline. `hours` is the span of an "Allow all from the server". */
export async function answerRequest(r: WaitingRequest, how: RequestAnswer | "grant-server", hours?: number): Promise<void> {
  const owner = encodeURIComponent(r.owner.session_id);
  if (how === "done") await api.post(`/api/sessions/${owner}/handoffs/${encodeURIComponent(r.key)}/done`, {});
  else if (how === "decline") await api.post(`/api/browsers/${encodeURIComponent(r.group_id ?? "")}/decline`, {});
  else if (how === "grant-server") await api.post(`/api/sessions/${owner}/policy/grant-server`, { key: r.key, hours });
  else await api.post(`/api/sessions/${owner}/policy/${how}`, { key: r.key });
}

/** Who asks, in words: the chat's own agent, or the helper by its kind and name. */
export function askerWords(r: Pick<WaitingRequest, "asker">): string {
  const { kind, name } = r.asker;
  if (kind === "self") return t("req.who.self");
  if (kind === "quick") return t("req.who.quick", { name });
  if (kind === "helper") return t("req.who.helper", { name });
  return t("req.who.subagent", { name });
}

const ASKER_ICON: Record<string, IconName> = { self: "bots", quick: "bolt", subagent: "spawn", helper: "spawn" };

/** What the request asks, as the composer's card titles it. */
export function requestTitle(r: Pick<WaitingRequest, "type" | "tool" | "chrome">): string {
  if (r.type === "chrome" || r.tool === CHROME_ASK_TOOL) return t("composer.chrome.title", { name: r.chrome?.name ?? "Chrome" });
  if (r.type === "blocked") return t("composer.blocked.title", { tool: r.tool || "tool" });
  if (r.type === "browser") return r.tool === "login" ? t("req.browser.login") : t("req.browser.title");
  if (r.type === "handoff") return t("req.handoff.title", { tool: r.tool || "tool" });
  if (r.tool === "Helper") return t("composer.approval.helper");
  return t("composer.approval.title", { tool: r.tool || "tool" });
}

/** The seconds since a time, and to another, ticking once a second while anything is shown. */
function useNow(): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);
  return now;
}

function RequestItem({ request: r, now, phone, toast, onAnswered, onOpenBrowser }: {
  request: WaitingRequest;
  now: number;
  phone: boolean;
  toast: (text: string) => void;
  onAnswered: (id: string) => void;
  /** Opens the browser a hand-over waits in: this conversation's, or the helper's own. */
  onOpenBrowser?: (owner: string) => void;
}) {
  const [busy, setBusy] = useState(false);
  const send = async (how: RequestAnswer | "grant-server", hours?: number) => {
    setBusy(true);
    try {
      await answerRequest(r, how, hours);
      onAnswered(r.id);
    } catch (e) {
      toast(errorText(e));
    } finally {
      setBusy(false);
    }
  };
  const at = Date.parse(r.at);
  const until = r.until ? Date.parse(r.until) : NaN;
  const waited = Number.isNaN(at) ? "" : t("req.waited", { time: duration(Math.max(0, now - at)) });
  const left = Number.isNaN(until) ? "" : t("req.left", { time: duration(Math.max(0, until - now)) });
  const what = r.type === "browser" ? needWords({ reason: r.tool, what: r.text }) : r.chrome ? r.chrome.reason : r.text;
  const allowWord = r.type === "chrome" ? "composer.chrome.allow" : r.type === "blocked" ? "composer.allowAnyway" : "composer.approve";
  const denyWord = r.type === "chrome" ? "composer.chrome.deny" : r.type === "blocked" ? "composer.keepBlocked" : "composer.deny";
  return (
    <article className="req" data-request={r.id} data-type={r.type} data-asker={r.asker.kind}>
      <div className="req-who">
        <Icon name={ASKER_ICON[r.asker.kind] ?? "spawn"} size={14} />
        <b>{askerWords(r)}</b>
        <span className="grow" />
        {waited && <span className="req-time num">{waited}</span>}
      </div>
      <div className="req-title">{requestTitle(r)}</div>
      {what && (r.type === "policy" || r.type === "blocked" || r.type === "handoff"
        ? <div className="req-what mono" title={what}>{what}</div>
        : <div className="req-why">{what}</div>)}
      {r.blocked && <div className="req-why">{t("composer.blocked.reason", { reason: r.blocked })}</div>}
      {left && <div className="req-left num" data-left>{left}</div>}
      <div className={`req-actions ${phone ? "phone" : ""}`}>
        {r.type === "browser" ? <>
          {r.group_id && <button type="button" className="btn small" data-action="decline" disabled={busy} onClick={() => void send("decline")}>{t("qagent.wait.decline")}</button>}
          <span className="grow" />
          {onOpenBrowser && <button type="button" className="btn small primary" data-action="open" onClick={() => onOpenBrowser(r.owner.session_id)}>{r.tool === "login" ? t("qagent.wait.form") : t("qagent.wait.open")}</button>}
        </> : r.type === "handoff" ? <>
          <span className="grow" />
          <button type="button" className="btn small primary" data-action="done" disabled={busy} onClick={() => void send("done")}>{t("req.handoff.done")}</button>
        </> : <>
          <button type="button" className="btn small" data-action="deny" disabled={busy} onClick={() => void send("refuse")}>{t(denyWord)}</button>
          <span className="grow" />
          {r.server && r.type === "policy" && <ServerGrantButton phone={phone} server={r.server} onGrant={(hours) => void send("grant-server", hours)} />}
          {r.similar && r.type === "policy" && <button type="button" className="btn small" data-action="allow-similar" disabled={busy} title={t("composer.approve.similar.title", { label: r.similar })} onClick={() => void send("grant-similar")}><span className="truncate">{t("composer.approve.similar")}</span></button>}
          <button type="button" className="btn small primary" data-action="allow" disabled={busy} onClick={() => void send("grant")}>{t(allowWord)}</button>
        </>}
      </div>
    </article>
  );
}

/** The list itself: newest first, since the newest is what the card under the conversation shows. A
 *  request answered here leaves at once; the host's next list, which the event brings, settles the rest. */
export function ApprovalsList({ waiting, phone, toast, onOpenBrowser, onAnswered }: {
  waiting: readonly WaitingRequest[];
  phone: boolean;
  toast: (text: string) => void;
  onOpenBrowser?: (owner: string) => void;
  /** A request was answered here: the card under the conversation must not offer it again meanwhile. */
  onAnswered?: (request: WaitingRequest) => void;
}) {
  const now = useNow();
  const [answered, setAnswered] = useState<ReadonlySet<string>>(() => new Set());
  const shown = waiting.filter((r) => !answered.has(r.id)).slice().reverse();
  if (shown.length === 0) {
    return (
      <div className="reqs">
        <div className="reqs-empty"><Icon name="check" size={18} /><span>{t("req.none")}</span></div>
      </div>
    );
  }
  const helpers = new Set(shown.filter((r) => r.asker.kind !== "self").map((r) => r.asker.session_id)).size;
  return (
    <div className="reqs" data-requests={shown.length}>
      <div className="reqs-head">
        <span>{plural("panel.ov.diff.approval.n", shown.length)}</span>
        {helpers > 0 && <span className="reqs-aside">{plural("req.helpers", helpers)}</span>}
      </div>
      {shown.map((r) => <RequestItem key={r.id} request={r} now={now} phone={phone} toast={toast} onOpenBrowser={onOpenBrowser} onAnswered={(id) => { setAnswered((held) => new Set(held).add(id)); onAnswered?.(r); }} />)}
    </div>
  );
}
