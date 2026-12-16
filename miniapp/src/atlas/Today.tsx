// Today, the mode's home: the conversation with the assistant, with the day around it. The conversation is an
// ordinary session of the app (streaming, steps, attachments, stop, the model picker are the chat's own), drawn
// without its header because this page names the place; its one composer both asks (Enter) and saves (a drop,
// the cheap pipeline), and a field holding only a link or only files saves by default. The day (the brief, up
// to three nudges, what the assistant did by itself, its state) is a column beside the conversation where the
// window is wide, and a card above it on a phone that opens in place. With nothing in the vault the page is a
// first screen, not a set of empty panels: who the assistant is, what to do first, and the composer.

import { Suspense, useEffect, useRef, useState } from "react";
import { api } from "../api";
import { SessionScreen } from "../chunks";
import { absDate, relTime, usd } from "../format";
import { DICT, lang, plural, t } from "../i18n";
import { setWikilinkResolver } from "../md";
import { messageBody } from "../project/goalmodel";
import { atlasPath, navigate } from "../router";
import { go, PageHeader, useMedia } from "../shell";
import { invalidate, useQuery } from "../store";
import { errorText } from "../ui";
import { Button } from "../ui/primitives";
import type { SessionDetail, Settings } from "../api";
import { Icon } from "../icons";
import { AlphaTag } from "../alphatag";
import { byId, invalidateAll, postDrop, resolveWikilinks, useAtlasStatus, useLinks } from "./api";
import { Removals } from "./RemovalCard";
import { PreviewCard, usePreview } from "./WikiView";
import type { AssistantView, Brief, BriefItem, JournalEntry, Nudge, NudgeResult, Today, WeekReview } from "./types";

export const CHAT_KEY = "/api/atlas/chat";
export const TODAY_KEY = "/api/atlas/today";

const STARTERS = ["atlas.today.start.import", "atlas.today.start.about", "atlas.today.start.can"];
const ASKS = ["atlas.today.ask.1", "atlas.today.ask.2", "atlas.today.ask.3"];

type Offered = { id: string; kind: "calendar" | "task" | "page"; title: string; date?: string; page?: string; project?: string; done: Record<string, unknown> | null };

/** Under the latest answer: exactly what the assistant offered for it (its SuggestNext call), each a button that
 *  does the thing when pressed. No offer, no buttons: nothing is guessed from the answer's words. */
function Offers({ sessionId, toast }: { sessionId: string; toast: (text: string) => void }) {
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

async function ask(sessionId: string, text: string): Promise<void> {
  await api.post(`/api/sessions/${sessionId}/messages`, messageBody(text, {}));
  invalidate(`/api/sessions/${sessionId}`);
}

/** The conversation's first screen. With an empty vault it is the mode's first screen: who the assistant is and
 *  three things to do first; with a vault, three things worth asking. Each is a button that sends it. */
function Starters({ sessionId, first, toast }: { sessionId: string; first: boolean; toast: (text: string) => void }) {
  const [sent, setSent] = useState<string | null>(null);
  const send = async (key: string) => {
    if (key === "atlas.today.start.import") {
      navigate(atlasPath("telegram"));
      return;
    }
    setSent(key);
    try {
      await ask(sessionId, t(`${key}.text`));
    } catch (e) {
      toast(errorText(e));
      setSent(null);
    }
  };
  const keys = first ? STARTERS : ASKS;
  return (
    <div className={`atlas-hero ${first ? "first" : ""}`} data-state={first ? "first" : "empty"}>
      <span className="atlas-hero-mark" aria-hidden><Icon name="atlas" size={28} /></span>
      <h2 className="atlas-hero-title">{t(first ? "atlas.today.hero" : "atlas.today.again")}</h2>
      <p className="atlas-hero-body">{t(first ? "atlas.today.heroBody" : "atlas.today.againBody")}</p>
      <div className="atlas-hero-starters">
        {keys.map((key) => (
          <button key={key} type="button" className="atlas-starter" onClick={() => void send(key)} disabled={sent !== null} data-starter={key}>
            <span className="atlas-starter-t">{t(key)}</span>
            {first && <span className="atlas-starter-m">{t(`${key}.sub`)}</span>}
          </button>
        ))}
      </div>
    </div>
  );
}

/** The model chip: which model answers and what it costs, always in sight; it is the one place Atlas spends on
 *  a model the operator chose himself. No model at all links to the settings that choose one. */
export function ModelChip({ view }: { view: AssistantView | undefined }) {
  if (!view) return null;
  const href = atlasPath("settings");
  if (!view.model) {
    return <a className="atlas-model-chip bad" href={href} onClick={(e) => go(e, href)} data-model="">{t("atlas.today.noModel")}</a>;
  }
  const price = view.billing === "subscription" ? t("atlas.today.price.plan") : view.billing === "local" ? t("atlas.today.price.local")
    : view.usd_in !== null && view.usd_out !== null ? t("atlas.today.price", { input: usd(view.usd_in), output: usd(view.usd_out) }) : t("atlas.today.price.unknown");
  return (
    <a className="atlas-model-chip" href={href} onClick={(e) => go(e, href)} data-model={view.model} title={t("atlas.today.modelHint")}>
      <Icon name="model" size={14} />
      <span className="atlas-model-name">{view.model_name || view.model}</span>
      <span className="atlas-model-price num">{price}</span>
    </a>
  );
}

function itemLine(item: BriefItem): string {
  if (item.section === "date" || item.section === "event") return [item.on ? absDate(item.on) : "", item.what ?? item.title ?? ""].filter(Boolean).join(" · ");
  if (item.section === "reminder") return t("atlas.brief.reminder", { at: item.at ? relTime(item.at) : "", text: item.text ?? "" });
  if (item.section === "thread") return t("atlas.brief.thread", { what: item.what ?? "" });
  if (item.section === "overnight") return overnight(item.counts ?? {});
  return item.text ?? item.title ?? "";
}

/** The night's work as counts: "filed 12 pages, linked 3". */
function didWhat(counts: Record<string, number>): string {
  // The journal's actions the screen has words for; the rest (a later job's) are counted together, never shown by key.
  const known = Object.entries(counts).filter(([action, n]) => n > 0 && DICT[`atlas.did.${action}`]);
  const rest = Object.entries(counts).filter(([action, n]) => n > 0 && !DICT[`atlas.did.${action}`]).reduce((sum, [, n]) => sum + n, 0);
  return [...known.map(([action, n]) => plural(`atlas.did.${action}`, n)), ...(rest ? [plural("atlas.did.other", rest)] : [])].join(", ");
}

function overnight(counts: Record<string, number>): string {
  const what = didWhat(counts);
  return what ? t("atlas.brief.overnight", { what }) : "";
}

function BriefList({ brief }: { brief: Brief | null }) {
  const items = (brief?.items ?? []).filter((item) => itemLine(item));
  if (!items.length) return <p className="atlas-day-quiet">{t("atlas.brief.quiet")}</p>;
  return (
    <ul className="atlas-brief">
      {items.map((item, i) => {
        const href = item.page ? atlasPath("pages", item.page.slug) : null;
        return (
          <li key={i} className="atlas-brief-item" data-section={item.section}>
            <Icon name={item.section === "date" || item.section === "event" ? "calendar" : item.section === "reminder" ? "bell" : item.section === "thread" ? "flag" : "check"} size={16} />
            <span className="atlas-brief-t">{itemLine(item)}</span>
            {href && item.page && <a className="atlas-brief-page" href={href} onClick={(e) => go(e, href)}>{item.page.title}</a>}
          </li>
        );
      })}
    </ul>
  );
}

/** The week: what it added, what the background work settled, the threads left open, whom it was about. */
function ReviewList({ review, toast }: { review: WeekReview; toast: (text: string) => void }) {
  const [muted, setMuted] = useState<string[]>([]);
  const [busy, setBusy] = useState<string | null>(null);
  const mute = async (kind: string) => {
    setBusy(kind);
    try {
      await api.post("/api/atlas/nudges/mutes", { subject: `kind:${kind}`, reason: byId("atlas.nudge.kind", kind, kind) });
      setMuted((cur) => [...cur, kind]);
      toast(t("atlas.review.mutedKind", { kind: byId("atlas.nudge.kind", kind, kind) }));
      invalidate(TODAY_KEY);
    } catch (e) {
      toast(errorText(e));
    } finally {
      setBusy(null);
    }
  };
  const dismissed = (review.dismissed ?? []).filter((d) => !muted.includes(d.kind));
  const added = [
    review.added.pages ? plural("atlas.review.pages", review.added.pages) : "",
    review.added.episodes ? plural("atlas.review.episodes", review.added.episodes) : "",
  ].filter(Boolean).join(", ");
  const from = review.added.drops ? ` ${plural("atlas.review.drops", review.added.drops)}` : "";
  const settled = didWhat(review.settled);
  const people = review.people.map((p) => p.title).join(", ");
  const link = (slug: string, title: string) => {
    const href = atlasPath("pages", slug);
    return <a className="atlas-brief-page" href={href} onClick={(e) => go(e, href)}>{title}</a>;
  };
  return (
    <ul className="atlas-brief">
      {added && <li className="atlas-brief-item" data-section="added"><Icon name="plus" size={16} /><span className="atlas-brief-t">{added + from}</span></li>}
      {review.pages.slice(0, 3).map((p) => (
        <li key={p.slug} className="atlas-brief-item" data-section="page"><Icon name="note" size={16} /><span className="atlas-brief-t">{link(p.slug, p.title)}</span></li>
      ))}
      {settled && <li className="atlas-brief-item" data-section="settled"><Icon name="check" size={16} /><span className="atlas-brief-t">{t("atlas.review.settled", { what: settled })}</span></li>}
      {review.threads.map((th) => (
        <li key={th.slug} className="atlas-brief-item" data-section="thread"><Icon name="flag" size={16} />
          <span className="atlas-brief-t">{t("atlas.brief.thread", { what: th.what || th.title })}</span>{th.what && link(th.slug, th.title)}</li>
      ))}
      {people && <li className="atlas-brief-item" data-section="people"><Icon name="user" size={16} /><span className="atlas-brief-t">{t("atlas.review.people", { names: people })}</span></li>}
      {dismissed.map((d) => (
        <li key={d.kind} className="atlas-brief-item atlas-review-dismissed" data-section="dismissed" data-kind={d.kind}>
          <Icon name="bell" size={16} />
          <span className="atlas-brief-t">{plural("atlas.review.dismissed", d.n, { kind: byId("atlas.nudge.kind", d.kind, d.kind) })}</span>
          <Button size="sm" variant="quiet" busy={busy === d.kind} disabled={busy !== null} onClick={() => void mute(d.kind)} data-action="review-mute-kind">
            {t("atlas.review.muteKind")}
          </Button>
        </li>
      ))}
    </ul>
  );
}

function NudgeCard({ nudge, sessionId, toast }: { nudge: Nudge; sessionId: string; toast: (text: string) => void }) {
  const [busy, setBusy] = useState<string | null>(null);
  const act = async (choice: "do" | "later" | "never") => {
    setBusy(choice);
    try {
      const done = await api.post<NudgeResult>(`/api/atlas/nudges/${encodeURIComponent(nudge.id)}/act`, { choice });
      invalidate(TODAY_KEY);
      const result = done.result;
      if (choice === "do" && result?.link) navigate(result.link);
      else if (choice === "do" && result?.type === "asked" && sessionId) invalidate(`/api/sessions/${sessionId}`);
    } catch (e) {
      toast(errorText(e));
    } finally {
      setBusy(null);
    }
  };
  return (
    <article className="atlas-nudge" data-nudge={nudge.id} data-kind={nudge.kind}>
      <div className="atlas-nudge-head">
        <Icon name={nudge.kind === "date" ? "calendar" : nudge.kind === "person" ? "user" : nudge.kind === "contradiction" ? "alert" : nudge.kind === "synthesis" ? "shapes" : "flag"} size={16} />
        <span className="atlas-nudge-kind">{t(`atlas.nudge.kind.${nudge.kind}`)}{nudge.kind === "synthesis" && (nudge.count ?? 0) > 1 ? ` · ${plural("atlas.nudge.count", nudge.count ?? 0)}` : ""}</span>
      </div>
      <h3 className="atlas-nudge-title">{nudge.title}</h3>
      {nudge.body && <p className="atlas-nudge-body">{nudge.body}</p>}
      <div className="atlas-nudge-actions">
        <Button size="sm" variant="primary" busy={busy === "do"} disabled={busy !== null} onClick={() => void act("do")} data-action="nudge-do">{t("atlas.nudge.do")}</Button>
        <Button size="sm" busy={busy === "later"} disabled={busy !== null} onClick={() => void act("later")} data-action="nudge-later">{t("atlas.nudge.later")}</Button>
        <Button size="sm" variant="quiet" busy={busy === "never"} disabled={busy !== null} onClick={() => void act("never")} data-action="nudge-never">{t("atlas.nudge.never")}</Button>
      </div>
    </article>
  );
}

function DidList({ entries, toast }: { entries: JournalEntry[]; toast: (text: string) => void }) {
  const [undone, setUndone] = useState<Set<string>>(new Set());
  const undo = async (entry: JournalEntry) => {
    try {
      await api.post(`/api/atlas/journal/${encodeURIComponent(entry.id)}/undo`, {});
      setUndone((was) => new Set([...was, entry.id]));
      invalidate(TODAY_KEY);
      invalidateAll();
    } catch (e) {
      toast(errorText(e));
    }
  };
  const journal = atlasPath("journal");
  return (
    <>
      <ul className="atlas-did">
        {entries.slice(0, 3).map((entry) => {
          const gone = undone.has(entry.id) || !!entry.undone_at;
          return (
            <li key={entry.id} className="atlas-did-row" data-entry={entry.id}>
              <span className="atlas-did-t">{entry.summary}</span>
              <span className="atlas-did-when num">{relTime(entry.at)}</span>
              {entry.can_undo !== false && <Button size="sm" variant="quiet" icon="undo" disabled={gone} onClick={() => void undo(entry)} data-action="did-undo">{gone ? t("atlas.did.undoneShort") : t("atlas.did.undo")}</Button>}
            </li>
          );
        })}
      </ul>
      <a className="atlas-day-more" href={journal} onClick={(e) => go(e, journal)}>{t("atlas.did.all")}</a>
    </>
  );
}

function StateBlock({ today, view }: { today: Today; view: AssistantView | undefined }) {
  const s = today.state;
  return (
    <dl className="atlas-state">
      <div><dt>{t("atlas.state.answers")}</dt><dd><ModelChip view={view} /></dd></div>
      {/* The compiling cap of 0 is "no limit" (the life's 0 is "nothing at all"): it read "$0.01 of $0". */}
      <div><dt>{t("atlas.state.compile")}</dt><dd className="num">{s.spend.caps.compile > 0 ? t("atlas.state.of", { spent: usd(s.spend.compile_today), cap: usd(s.spend.caps.compile) }) : t("atlas.state.noCap", { spent: usd(s.spend.compile_today) })}</dd></div>
      <div><dt>{t("atlas.state.life")}</dt><dd className="num">{t("atlas.state.of", { spent: usd(s.spend.life_24h), cap: usd(s.spend.caps.life) })}</dd></div>
      {s.spend.helpers_24h !== undefined && <div><dt>{t("atlas.state.helpers")}</dt><dd className="num">{t("atlas.state.of", { spent: usd(s.spend.helpers_24h), cap: usd(s.spend.caps.helpers ?? 0) })}</dd></div>}
      {s.next_run_at && <div><dt>{t("atlas.state.next")}</dt><dd className="num">{relTime(s.next_run_at)}</dd></div>}
    </dl>
  );
}

/** The day as chips for the collapsed card: "3 dates", "2 nudges", "overnight: filed 12 pages". */
function dayChips(today: Today | undefined): string[] {
  if (!today) return [];
  const items = today.brief?.items ?? [];
  const dates = items.filter((i) => i.section === "date" || i.section === "event").length;
  const chips = [];
  if (dates) chips.push(plural("atlas.chip.dates", dates));
  // The day shows at most three, and the chip counts what it shows.
  if (today.nudges.length) chips.push(plural("atlas.chip.nudges", Math.min(3, today.nudges.length)));
  if (today.state.compiling) chips.push(plural("atlas.chip.compiling", today.state.compiling));
  const night = items.find((i) => i.section === "overnight");
  if (night) {
    const line = overnight(night.counts ?? {});
    if (line) chips.push(line);
  }
  return chips;
}

/** The brief's one offer to go to Telegram, under the first brief, only while the host offers it (a bot is
 *  connected and the operator has not answered). It names what would leave the machine, titles and dates only,
 *  and once answered either way the host stops offering it. */
function TelegramOffer({ brief }: { brief: Brief }) {
  const settings = useQuery<Settings>("/api/settings", { staleMs: 60000 }).data;
  const [busy, setBusy] = useState(false);
  const at = settings?.atlas?.brief_time || "08:30";
  const sample = brief.items.filter((i) => (i.section === "date" || i.section === "event") && (!i.page || i.page.sensitivity === "normal" || !i.page.sensitivity))
    .slice(0, 3).map((i) => [i.on ? absDate(i.on) : "", i.what ?? i.title ?? ""].filter(Boolean).join(" · "));
  const answer = async (on: boolean) => {
    setBusy(true);
    try {
      await api.post("/api/atlas/today/brief/telegram", { on });
      invalidate(TODAY_KEY);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="atlas-offer" data-part="telegram-offer">
      <p className="atlas-offer-t">{t("atlas.offer.title")}</p>
      <p className="atlas-day-quiet">{t("atlas.offer.body")}</p>
      {sample.length > 0 && <ul className="atlas-offer-sample">{sample.map((line, i) => <li key={i}>{line}</li>)}</ul>}
      <div className="atlas-nudge-actions">
        <Button size="sm" variant="primary" busy={busy} onClick={() => void answer(true)} data-action="offer-yes">{t("atlas.offer.yes", { at })}</Button>
        <Button size="sm" variant="quiet" disabled={busy} onClick={() => void answer(false)} data-action="offer-no">{t("atlas.offer.no")}</Button>
      </div>
    </div>
  );
}

/** The day's parts, each drawn only when it has something: the brief, the nudges, what the assistant did, its state. */
function DayParts({ today, view, sessionId, toast }: { today: Today; view: AssistantView | undefined; sessionId: string; toast: (text: string) => void }) {
  const did = today.did?.entries ?? [];
  return (
    <>
      <section className="atlas-day-sec" data-part="brief">
        <h2 className="atlas-day-h">{t("atlas.day.brief")}</h2>
        <BriefList brief={today.brief} />
        {today.brief?.offer_telegram && <TelegramOffer brief={today.brief} />}
      </section>
      {today.review && (
        <section className="atlas-day-sec" data-part="review">
          <h2 className="atlas-day-h">{t("atlas.day.review")}</h2>
          <ReviewList review={today.review} toast={toast} />
        </section>
      )}
      {today.nudges.length > 0 && (
        <section className="atlas-day-sec" data-part="nudges">
          <h2 className="atlas-day-h">{t("atlas.day.nudges")}</h2>
          <div className="atlas-nudges">{today.nudges.slice(0, 3).map((n) => <NudgeCard key={n.id} nudge={n} sessionId={sessionId} toast={toast} />)}</div>
        </section>
      )}
      {did.length > 0 && (
        <section className="atlas-day-sec" data-part="did">
          <h2 className="atlas-day-h">{t("atlas.day.did")}</h2>
          <DidList entries={did} toast={toast} />
        </section>
      )}
      <section className="atlas-day-sec" data-part="state">
        <h2 className="atlas-day-h">{t("atlas.day.state")}</h2>
        <StateBlock today={today} view={view} />
      </section>
    </>
  );
}

/** The phone's card above the conversation: the brief's line and the day's chips, opened in place. */
function DayCard({ today, view, sessionId, toast }: { today: Today; view: AssistantView | undefined; sessionId: string; toast: (text: string) => void }) {
  const [open, setOpen] = useState(false);
  const chips = dayChips(today);
  // One line in the flow above the conversation, the list starting under it; opened, the day pushes the list down.
  // The chips, in the reader's language, when there are any; the brief's own headline only when there are not:
  // both at once said the dates twice ("dates: 2 · 2 dates").
  const line = chips.length ? chips.join(" · ") : today.brief?.headline || t("atlas.brief.quiet");
  return (
    <div className={`atlas-daycard ${open ? "open" : ""}`} data-part="daycard">
      <button type="button" className="atlas-daycard-head" onClick={() => setOpen((o) => !o)} aria-expanded={open} data-action="day-toggle">
        <span className="atlas-daycard-title">{t("atlas.day.title")}</span>
        {line && <span className="atlas-daycard-line">{line}</span>}
        <span className="atlas-daycard-chev" aria-hidden><Icon name="chevron" size={16} /></span>
      </button>
      {open && <div className="atlas-daycard-body"><DayParts today={today} view={view} sessionId={sessionId} toast={toast} /></div>}
    </div>
  );
}

export function TodayScreen({ query, toast }: { query: URLSearchParams; toast: (text: string) => void }) {
  const { data: view, error, refresh } = useQuery<AssistantView>(CHAT_KEY, { staleMs: 30000 });
  const dayQuery = useQuery<Today>(TODAY_KEY, { staleMs: 15000, pollMs: 60000 });
  const today = dayQuery.data;
  const status = useAtlasStatus().data;
  const [opening, setOpening] = useState<string | null>(null);
  // The chat puts its helpers' button here, beside the model, and the helpers open in the right panel.
  const [headSlot, setHeadSlot] = useState<HTMLSpanElement | null>(null);
  const { index } = useLinks();
  const [at, over, out, keys] = usePreview();
  const wide = useMedia("(min-width: 1280px)");
  const phone = useMedia("(max-width: 1023px)");
  const sessionId = view?.session_id || opening || "";
  // An empty vault is the mode's first evening: the page is the hero and the composer, and nothing else.
  const first = !!status && status.counts.nodes === 0 && status.counts.drops_open === 0;
  useEffect(() => {
    if (!view || view.session_id || opening !== null) return;
    setOpening("");
    api.post<{ session_id: string }>(CHAT_KEY, {}).then((made) => {
      setOpening(made.session_id);
      invalidate(CHAT_KEY);
    }, (e) => {
      toast(errorText(e));
      setOpening(null);
    });
  }, [view, opening, toast]);
  useEffect(() => {
    if (index.size === 0) return;
    setWikilinkResolver((text) => resolveWikilinks(text, index));
    return () => setWikilinkResolver(null);
  }, [index]);
  // Quick capture's Ask lands here with the words in the address: asked once, and the address forgets them.
  const asked = useRef(false);
  const question = query.get("ask");
  useEffect(() => {
    if (!question || !sessionId || asked.current) return;
    asked.current = true;
    navigate(atlasPath("chat"), { replace: true });
    ask(sessionId, question).catch((e) => toast(errorText(e)));
  }, [question, sessionId, toast]);
  const fresh = async () => {
    try {
      const made = await api.post<{ session_id: string }>(`${CHAT_KEY}/replace`, {});
      setOpening(made.session_id);
      invalidate(CHAT_KEY);
    } catch (e) {
      toast(errorText(e));
    }
  };
  const save = {
    label: t("atlas.today.save"),
    send: t("atlas.today.ask"),
    onSave: async (text: string, files: File[]) => {
      await postDrop(text, files, `today-${Date.now()}`);
      // Saved shows where it went: the field empties and the drop is in Incoming; no line says so.
      invalidateAll();
    },
  };
  const day = new Date().toLocaleDateString(lang() === "ru" ? "ru-RU" : "en-GB", { weekday: "long", day: "numeric", month: "long" });
  const header = (
    <PageHeader title={<>{t("atlas.view.chat")} <AlphaTag /></>} subtitle={phone ? undefined : day}
      actions={<><span className="atlas-head-slot" ref={setHeadSlot} />{!phone && <ModelChip view={view} />}{phone
        ? <button type="button" className="iconbtn" onClick={() => void fresh()} data-action="chat-new" aria-label={t("atlas.chat.new")} title={t("atlas.chat.new")}><Icon name="compose" /></button>
        : <Button size="sm" icon="plus" onClick={() => void fresh()} data-action="chat-new">{t("atlas.chat.new")}</Button>}</>} />
  );
  if (error && !view) {
    return <>{header}<div className="screen page-list"><div className="atlas-side-note" role="alert">{t("atlas.chat.error")} <Button size="sm" onClick={() => void refresh()}>{t("common.retry")}</Button></div></div></>;
  }
  const showDay = !first && !!today;
  // A day that could not be read says so where it would stand: it once just vanished, the column and the
  // phone's card gone with nothing to tell a failure from a quiet day.
  const dayFailed = !first && !today && !!dayQuery.error;
  const dayNote = dayFailed ? <p className="atlas-side-note atlas-day-failed" role="alert">{t("atlas.day.failed")}</p> : undefined;
  return (
    <>
      {header}
      <div className={`screen page-full atlas-today ${(showDay || dayFailed) && wide ? "with-day" : ""}`} data-atlas-view="chat" data-first={first ? "" : undefined}>
        <div className="atlas-today-talk" onMouseOver={over} onMouseLeave={out} onFocus={keys.onFocus} onBlur={keys.onBlur} onPointerDown={keys.onPointerDown} onClick={(e) => {
          const link = (e.target as Element).closest?.("a[href^='/app/atlas/']") as HTMLAnchorElement | null;
          if (!link || e.metaKey || e.ctrlKey || e.shiftKey) return;
          e.preventDefault();
          e.stopPropagation();
          if (keys.tapped(e)) return;
          out();
          navigate(link.getAttribute("href")!);
        }}>
          {!sessionId ? <div className="empty">{t("common.loading")}</div> : (
            <Suspense fallback={<div className="empty">{t("common.loading")}</div>}>
              {/* Under the conversation, what waits for his press comes first: a removal decides nothing until he
                  chooses, and the offers are only suggestions. The helpers are not here: as full cards they took the
                  screen above the composer, so they live in the right panel's Subagents tab like any chat's. */}
              <SessionScreen key={sessionId} id={sessionId} onBack={() => navigate(atlasPath("chat"))} toast={toast} embedded headless headSlot={headSlot}
                banner={showDay && !wide ? <DayCard today={today!} view={view} sessionId={sessionId} toast={toast} /> : !wide ? dayNote : undefined}
                flow={<><Removals sessionId={sessionId} toast={toast} phone={phone} /><Offers sessionId={sessionId} toast={toast} /></>} placeholder={t("atlas.today.composer")} composerSave={save}
                emptyState={<Starters sessionId={sessionId} first={first} toast={toast} />} />
            </Suspense>
          )}
          {at && <PreviewCard at={at} />}
        </div>
        {showDay && wide && <aside className="atlas-today-day" aria-label={t("atlas.day.title")}><DayParts today={today!} view={view} sessionId={sessionId} toast={toast} /></aside>}
        {dayFailed && wide && <aside className="atlas-today-day" aria-label={t("atlas.day.title")}>{dayNote}</aside>}
      </div>
    </>
  );
}
