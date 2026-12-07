// Settings → Chat: a chat's goal and the style profile, the two things that act on the operator's behalf.
//
// The goal's configuration sits beside what its judge spent today and what it decided, because the
// allowance means nothing without the number it is measured against. A goal is set in a chat with
// /goal, never here: these are the judge's model and the caps every goal keeps to. The style profile
// is shown as the host learned it and can only be forgotten, not edited: the next update would write
// over an edit, and a profile the operator wrote themselves is a prompt, which has its own place.

import { useCallback, useEffect, useState } from "react";
import { api, type GoalOverview, type GoalSettingsView, type Settings, type UserStyle } from "../api";
import { plural, t } from "../i18n";
import { NumRow, Row, SetBlock, SetGroup } from "../settingsrow";
import { ModelChoice } from "../modelchoice";
import { WithEffort } from "../taskeffort";
import { Button, confirmDialog } from "../ui/primitives";
import { errorText } from "../ui";
import { timeAgo } from "../ui/components";
import { usd } from "../format";

type SaveProps = { s: Settings; save: (patch: Partial<Settings>) => void };

const GOAL_DEFAULTS: GoalSettingsView = { preset: "", max_turns: 20, max_minutes: 180, usd_per_goal: 5, stall_turns: 3, usd_per_day: 0.2 };

export function GoalSettings({ s, save }: SaveProps) {
  const goal = { ...GOAL_DEFAULTS, ...s.goal };
  const put = (patch: Partial<GoalSettingsView>) => save({ goal: { ...goal, ...patch } });
  const [overview, setOverview] = useState<GoalOverview | null>(null);
  useEffect(() => {
    api.get<GoalOverview>("/api/goals").then(setOverview).catch(() => setOverview(null));
  }, [goal.usd_per_day]);
  const verdicts = overview?.verdicts_today ?? {};
  return (
    <SetGroup title={t("settings.goal")} data-section="goal">
      <SetBlock>
        <span className="set-hint">{t("settings.goal.about")}</span>
      </SetBlock>
      <Row title={t("settings.goal.preset")} desc={t("settings.goal.preset.sub")} stack data-setting="goal.preset">
        <WithEffort id="goal-effort" value={goal.effort} onChange={(effort) => put({ effort })} fallback="off">
          <ModelChoice id="goal-preset" label={t("settings.goal.preset")} catalogue={s} value={goal.preset ?? ""} onChange={(preset) => put({ preset })}
            defaultOption={{ label: t("settings.goal.preset.same") }} />
        </WithEffort>
      </Row>
      <NumRow id="goal-turns" setting="goal.max_turns" title={t("settings.goal.turns")} desc={t("settings.goal.turns.sub")}
        value={goal.max_turns} min={1} max={200} step={1} onSave={(max_turns) => put({ max_turns })} />
      <NumRow id="goal-minutes" setting="goal.max_minutes" title={t("settings.goal.minutes")} desc={t("settings.goal.minutes.sub")}
        value={goal.max_minutes} min={1} max={1440} step={10} onSave={(max_minutes) => put({ max_minutes })} />
      <NumRow id="goal-usd" setting="goal.usd_per_goal" title={t("settings.goal.usd")} desc={t("settings.goal.usd.sub")} unit="$"
        value={goal.usd_per_goal} min={0} step="0.5" onSave={(usd_per_goal) => put({ usd_per_goal })} />
      <NumRow id="goal-stall" setting="goal.stall_turns" title={t("settings.goal.stall")} desc={t("settings.goal.stall.sub")}
        value={goal.stall_turns} min={2} max={20} step={1} onSave={(stall_turns) => put({ stall_turns })} />
      <NumRow id="goal-daily" setting="goal.usd_per_day" title={t("settings.goal.daily")} desc={t("settings.goal.daily.sub")} unit="$"
        value={goal.usd_per_day} min={0} step="0.05" onSave={(usd_per_day) => put({ usd_per_day })} />
      {overview && (
        <SetBlock data-goal-today="">
          <span className="set-hint">
            {t("settings.goal.today", { spent: usd(overview.spent_today), cap: usd(overview.usd_per_day), active: plural("settings.goal.active", overview.active) })}
            {" · "}
            {t("settings.goal.verdicts", {
              go: String(verdicts.continue ?? 0),
              done: String(verdicts.done ?? 0),
              impossible: String(verdicts.impossible ?? 0),
              asked: String((verdicts.ask ?? 0) + (verdicts.choice ?? 0)),
            })}
          </span>
        </SetBlock>
      )}
    </SetGroup>
  );
}

export function UserStyleCard({ toast }: { toast: (text: string) => void }) {
  const [style, setStyle] = useState<UserStyle | null>(null);
  const load = useCallback(() => {
    api.get<UserStyle>("/api/user-style").then(setStyle).catch(() => setStyle(null));
  }, []);
  useEffect(load, [load]);
  async function forget() {
    if (!(await confirmDialog({ title: t("settings.style.forget.confirm"), action: t("settings.style.forget"), danger: true }))) return;
    try {
      setStyle(await api.delete<UserStyle>("/api/user-style"));
    } catch (e) {
      toast(errorText(e));
    }
  }
  return (
    <SetGroup title={t("settings.style")} data-section="user-style">
      <Row title={t("settings.style.profile")} desc={t("settings.style.profile.sub")} data-setting="user_style">
        <Button disabled={!style?.summary} onClick={() => void forget()}>{t("settings.style.forget")}</Button>
      </Row>
      {/* The profile is prose the host wrote about the operator, so it is drawn as text, not as code. */}
      <SetBlock>
        {style?.summary
          ? <p className="style-profile" data-style-profile>{style.summary}</p>
          : <span className="set-hint" data-style-empty>{t("settings.style.empty")}</span>}
        {style?.summary && (
          <span className="set-hint style-learned">
            {t("settings.style.learned", { count: plural("settings.style.messages", style.learned), when: style.updated_at ? timeAgo(style.updated_at) : "" })}
          </span>
        )}
      </SetBlock>
    </SetGroup>
  );
}
