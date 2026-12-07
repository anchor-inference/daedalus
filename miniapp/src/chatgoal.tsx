// A chat's goal (`/goal <objective>`): the strip over the composer that says what the work aims at and
// where it stands, the line in the conversation when its state changes, the label on the messages it
// sent, and the block in the panel's Overview. The host keeps the goal and judges it after every turn
// (daedalus/extensions/session_goal.py); everything here draws what it says and sends the operator's
// three words back: pause, resume, clear.
//
// The strip sits where the reply would be written, because that is where the operator decides whether
// to let the work go on: a goal that waits for them says so in the attention colour, and one that is
// over keeps its closing words until it is resumed or cleared, so "reached" is read rather than missed.

import { useState } from "react";
import { api, type GoalEvent, type GoalMark, type SessionGoal } from "./api";
import { Icon } from "./icons";
import { plural, t } from "./i18n";
import { usd } from "./format";
import { errorText } from "./ui";
import "./chatgoal.css";

/** What the strip and the Overview call the goal's state: the host's status, with an active goal read
 *  closer — held by something only the operator can answer, or a turn of it under way. */
export type GoalShown = "working" | "waiting" | "active" | "paused" | "done" | "impossible" | "capped";

export function goalShown(goal: SessionGoal): GoalShown {
  if (goal.status !== "active") return goal.status;
  if (goal.waiting) return "waiting";
  return goal.working ? "working" : "active";
}

/** The tone a state is drawn in: at work is live, a goal the operator owes something is the attention
 *  colour, reached is good, out of reach and stopped are the warning, paused is quiet. */
export function goalTone(shown: GoalShown): "live" | "attn" | "ok" | "warn" | "idle" {
  if (shown === "working" || shown === "active") return "live";
  if (shown === "waiting") return "attn";
  if (shown === "done") return "ok";
  if (shown === "impossible" || shown === "capped") return "warn";
  return "idle";
}

/** Minutes since the goal was set or resumed, as the host counts them for its time cap. */
export function goalMinutes(goal: SessionGoal, now: number): number {
  const started = Date.parse(goal.started_at);
  const until = goal.ended_at ? Date.parse(goal.ended_at) : now;
  return Number.isFinite(started) ? Math.max(0, Math.floor((until - started) / 60_000)) : 0;
}

/** The progress in a few words: the turns it started by itself against its cap, then the time, then
 *  what it spent where a cap on spend applies and anything was spent. */
export function goalProgress(goal: SessionGoal, now: number): string {
  const parts = [t("chatgoal.turns", { n: goal.turns, max: goal.max_turns }), t("chatgoal.minutes", { n: goalMinutes(goal, now), max: goal.max_minutes })];
  if (goal.usd_cap > 0 && goal.spent_usd > 0) parts.push(t("chatgoal.spend", { spent: usd(goal.spent_usd), cap: usd(goal.usd_cap) }));
  return parts.join(" · ");
}

/** The label on a message of the goal's, and its tooltip. */
export function goalMarkLabel(mark: GoalMark): string {
  if (mark.kind === "continue") return t("turn.goal.continue", { n: mark.turn ?? 1 });
  return t(`turn.goal.${mark.kind}`);
}

export function goalMarkTitle(mark: GoalMark): string {
  if (mark.kind === "choice" && mark.label) return t("turn.goal.choice.title", { label: mark.label });
  if (mark.kind === "answer" && mark.question) return t("turn.goal.answer.title", { question: mark.question });
  return t(`turn.goal.${mark.kind === "choice" || mark.kind === "answer" ? "continue" : mark.kind}.title`);
}

type GoalAct = "pause" | "resume" | "clear";

async function act(sessionId: string, what: GoalAct): Promise<{ goal: SessionGoal | null }> {
  const base = `/api/sessions/${encodeURIComponent(sessionId)}/goal`;
  return what === "clear" ? api.delete(base) : api.post(`${base}/${what}`, {});
}

/** The three buttons every place the goal is drawn offers: pause while it is active, resume once it is
 *  not, and clear. They answer at once with the host's new word, and a refusal is said in the corner. */
function useGoalActions(sessionId: string, onChanged: (goal: SessionGoal | null) => void, toast: (text: string) => void) {
  const [busy, setBusy] = useState(false);
  return {
    busy,
    run: async (what: GoalAct) => {
      setBusy(true);
      try {
        onChanged((await act(sessionId, what)).goal);
      } catch (e) {
        toast(errorText(e));
      } finally {
        setBusy(false);
      }
    },
  };
}

function GoalButtons({ goal, busy, run, compact }: { goal: SessionGoal; busy: boolean; run: (what: GoalAct) => void; compact?: boolean }) {
  return (
    <>
      {goal.status === "active"
        ? <button type="button" className="iconbtn chatgoal-act" data-goal-act="pause" disabled={busy} onClick={() => run("pause")} title={t("chatgoal.pause")} aria-label={t("chatgoal.pause")}><Icon name="pause" size={16} /></button>
        : <button type="button" className={`btn small chatgoal-resume ${compact ? "" : "primary"}`} data-goal-act="resume" disabled={busy} onClick={() => run("resume")}>{t("chatgoal.resume")}</button>}
      <button type="button" className="iconbtn chatgoal-act" data-goal-act="clear" disabled={busy} onClick={() => run("clear")} title={t("chatgoal.clear")} aria-label={t("chatgoal.clear")}><Icon name="close" size={16} /></button>
    </>
  );
}

/** What the goal may take by itself, said once where it is opened: the caps are safety stops the
 *  operator should know before they are hit, not news when they are. */
function capsLine(goal: SessionGoal): string {
  return goal.usd_cap > 0
    ? t("chatgoal.caps", { turns: goal.max_turns, minutes: goal.max_minutes, usd: usd(goal.usd_cap) })
    : t("chatgoal.caps.free", { turns: goal.max_turns, minutes: goal.max_minutes });
}

/** The strip over the composer. Closed it is one line — the state, the objective, the progress and the
 *  buttons; opened it shows the whole objective, the judge's last word and what the goal may take. */
export function ChatGoalStrip({ sessionId, goal, onChanged, toast }: { sessionId: string; goal: SessionGoal | null | undefined; onChanged: (goal: SessionGoal | null) => void; toast: (text: string) => void }) {
  const [open, setOpen] = useState(false);
  const { busy, run } = useGoalActions(sessionId, onChanged, toast);
  if (!goal) return null;
  const shown = goalShown(goal);
  const now = Date.now();
  return (
    <div className={`chatgoal ${open ? "open" : ""}`} data-goal-status={shown} data-tone={goalTone(shown)} role="region" aria-label={t("chatgoal.title")}>
      {open && (
        <div className="chatgoal-more">
          <p className="chatgoal-objective">{goal.objective}</p>
          {goal.note && <p className="chatgoal-note">{goal.note}</p>}
          <p className="chatgoal-caps">{goalProgress(goal, now)}<br />{capsLine(goal)}</p>
        </div>
      )}
      <div className="chatgoal-bar">
        <button type="button" className="chatgoal-line" aria-expanded={open} onClick={() => setOpen((o) => !o)} title={t(open ? "chatgoal.hide" : "chatgoal.show")}>
          <Icon name="target" size={16} />
          <span className="chatgoal-state">{t(`chatgoal.status.${shown}`)}</span>
          <span className="chatgoal-text">{goal.objective}</span>
          <span className="chatgoal-progress">{goalProgress(goal, now)}</span>
          <span className="chatgoal-chev" aria-hidden><Icon name="chevron" size={14} /></span>
        </button>
        <GoalButtons goal={goal} busy={busy} run={run} />
      </div>
    </div>
  );
}

/** The goal in the panel's Overview: its state, the objective, the turns as a bar, the judge's last
 *  word and the same three buttons. */
export function GoalBlock({ sessionId, goal, onChanged, toast }: { sessionId: string; goal: SessionGoal; onChanged: (goal: SessionGoal | null) => void; toast: (text: string) => void }) {
  const { busy, run } = useGoalActions(sessionId, onChanged, toast);
  const shown = goalShown(goal);
  const share = goal.max_turns > 0 ? Math.min(100, Math.round((100 * goal.turns) / goal.max_turns)) : 0;
  return (
    <section className="ov-goal" data-goal data-goal-status={shown} data-tone={goalTone(shown)} aria-label={t("chatgoal.title")}>
      <div className="ov-goal-head">
        <Icon name="target" size={16} />
        <span className="ov-goal-title">{t("chatgoal.title")}</span>
        <span className="ov-goal-state">{t(`chatgoal.status.${shown}`)}</span>
        <span className="ov-goal-acts"><GoalButtons goal={goal} busy={busy} run={run} compact /></span>
      </div>
      <p className="ov-goal-objective">{goal.objective}</p>
      <div className="ov-goal-bar" role="img" aria-label={t("chatgoal.turns", { n: goal.turns, max: goal.max_turns })}><i style={{ width: `${share}%` }} /></div>
      <div className="ov-goal-progress">{goalProgress(goal, Date.now())}</div>
      {goal.note && <p className="ov-goal-note">{goal.note}</p>}
    </section>
  );
}

/** The host's line in the conversation that the goal changed state: what became of it, and the judge's
 *  or the host's words about why. */
export function GoalEventLine({ event }: { event: GoalEvent }) {
  const tone = event.event === "done" ? "ok" : event.event === "impossible" || event.event === "capped" ? "warn" : "idle";
  const ended = event.event === "done" || event.event === "impossible" || event.event === "capped";
  return (
    <div className="goal-event" data-goal-event={event.event} data-tone={tone} role="status">
      <Icon name="target" size={14} />
      <span className="goal-event-what">{t(`chatgoal.event.${event.event}`)}</span>
      {ended && event.turns > 0 && <span className="goal-event-turns">{plural("chatgoal.event.turns", event.turns)}</span>}
      {event.note && <span className="goal-event-note">{event.note}</span>}
    </div>
  );
}
