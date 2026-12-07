// What a chosen reasoning level is really sent as on one model.
//
// Six levels are offered everywhere a level is chosen, and not every model has all six. The host sends a
// level the model lacks as the nearest one it has (the higher of two equally near) and a model that cannot
// stop thinking its lowest level for "off"; it says so per preset in `effort_levels` (level → sent). This
// file turns that into the words the app shows, so a choice that moves is never silent: the option's
// tooltip and the note under the chooser name the level that goes out.

import { t } from "./i18n";

/** Level → what it is sent as, for one model; empty for a model the host knows nothing about. */
export type EffortPlan = Record<string, string>;

/** The levels in the order they are offered, off first. */
export const EFFORT_LEVELS = ["off", "low", "medium", "high", "xhigh", "max"] as const;

/** A level's name as the app writes it; "on" is a model that takes no level, where thinking is only on. */
export function levelName(level: string): string {
  if (level === "none") return t("add.effort.off");
  if (level === "on") return t("composer.effort.on");
  return t(`add.effort.${level}`);
}

/** What `level` goes out as on this model when that is not `level` itself; null when it goes as chosen. */
export function sentAs(plan: EffortPlan | null | undefined, level: string): string | null {
  const key = level === "none" ? "off" : level;
  const sent = plan?.[key];
  return sent && sent !== key ? sent : null;
}

/** The sentence that names the level really sent, or "" when the level goes out as chosen. */
export function mappedNote(plan: EffortPlan | null | undefined, level: string): string {
  const sent = sentAs(plan, level);
  if (!sent) return "";
  const key = level === "none" ? "off" : level;
  if (sent === "on") return t("effort.mapped.on", { level: levelName(key) });
  if (key === "off") return t("effort.mapped.off", { sent: levelName(sent) });
  return t("effort.mapped", { level: levelName(key), sent: levelName(sent) });
}

/** The short hint a menu row carries beside a level that moves ("sent as High"); undefined when it does not. */
export function sentHint(plan: EffortPlan | null | undefined, level: string): string | undefined {
  const sent = sentAs(plan, level);
  return sent ? t("effort.sent.short", { sent: levelName(sent) }) : undefined;
}
