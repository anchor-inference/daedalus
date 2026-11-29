// The planner's own settings: the shape of the week and the working day, what a new event starts
// with, and the time zone everything is drawn in. Saved as a whole, the way the host stores them.

import { useState } from "react";
import { api } from "../api";
import { t } from "../i18n";
import { Button, Segmented, Select, Sheet, Switch } from "../ui/primitives";
import { errorText } from "../ui";
import { prime } from "../store";
import { parseClock } from "./dates";
import { SETTINGS } from "./data";
import { ClockSelect, Reminders, ZonePicker } from "./fields";
import type { CalendarSettings } from "./types";
import { duration } from "./words";
import { Row, SetBlock, SetGroup } from "../settingsrow";

const DURATIONS = [15, 30, 45, 60, 90, 120];

export function SettingsSheet({ settings, zone, onClose, toast }: { settings: CalendarSettings; zone: string; onClose: () => void; toast: (text: string) => void }) {
  const [s, setS] = useState<CalendarSettings>({ ...settings, timezone: settings.timezone || zone });
  const [busy, setBusy] = useState(false);
  const set = (patch: Partial<CalendarSettings>) => setS((cur) => ({ ...cur, ...patch }));
  const invalid = (parseClock(s.work_end) ?? 0) <= (parseClock(s.work_start) ?? 0);

  async function save() {
    setBusy(true);
    try {
      const saved = await api.put<CalendarSettings>(SETTINGS, s);
      prime(SETTINGS, saved ?? s);
      onClose();
    } catch (exc) { toast(errorText(exc)); }
    finally { setBusy(false); }
  }

  const views = ["day", "week", "month", "agenda"] as const;
  return (
    <Sheet title={t("cal.settings")} onClose={onClose} className="cal-settings"
      footer={<>
        <span className="cal-spacer" />
        <Button onClick={onClose}>{t("common.cancel")}</Button>
        <Button variant="primary" disabled={busy || invalid} onClick={() => void save()}>{t("common.save")}</Button>
      </>}>
      {/* The app's settings rows: words on the left, one control on the right, every control ending at one
          edge. The sheet is the width most tasks get, which leaves the words a column of their own beside
          the controls' lane; at the short form's width they were squeezed to a word a line. */}
      <div className="cal-set settings-body">
        <SetGroup title={t("cal.settings.section.week")}>
          <Row title={t("cal.settings.week.start")} data-setting="cal.week_start">
            <Segmented value={String(s.week_start) as "0" | "1"} onChange={(v) => set({ week_start: Number(v) as 0 | 1 })} label={t("cal.settings.week.start")} options={[{ id: "1", label: t("cal.weekday.mo") }, { id: "0", label: t("cal.weekday.su") }]} />
          </Row>
          <Row title={t("cal.settings.weekends")} data-setting="cal.show_weekends">
            <Switch checked={s.show_weekends} onChange={(on) => set({ show_weekends: on })} label={t("cal.settings.weekends")} />
          </Row>
          <Row title={t("cal.settings.view")} data-setting="cal.default_view">
            <Select value={s.default_view} label={t("cal.settings.view")} onChange={(v) => set({ default_view: v })} options={views.map((v) => ({ id: v, label: t(`cal.view.${v}`) }))} />
          </Row>
        </SetGroup>
        <SetGroup title={t("cal.settings.section.day")}>
          <Row title={t("cal.settings.work")} desc={<span className={invalid ? "cal-set-bad" : ""}>{invalid ? t("cal.invalid.range") : t("cal.settings.work.hint")}</span>} data-setting="cal.work_hours">
            <span className="cal-settings-pair">
              <ClockSelect value={s.work_start} onChange={(v) => set({ work_start: v })} label={t("cal.settings.work.start")} />
              <span aria-hidden="true">–</span>
              <ClockSelect value={s.work_end} onChange={(v) => set({ work_end: v })} label={t("cal.settings.work.end")} />
            </span>
          </Row>
          <Row title={t("cal.settings.zone")} desc={t("cal.settings.zone.hint")} data-setting="cal.timezone">
            <ZonePicker value={s.timezone} onChange={(timezone) => set({ timezone })} />
          </Row>
        </SetGroup>
        <SetGroup title={t("cal.settings.section.new")}>
          <Row title={t("cal.settings.duration")} data-setting="cal.default_duration">
            <Select value={String(s.default_duration)} label={t("cal.settings.duration")} onChange={(m) => set({ default_duration: Number(m) })} options={DURATIONS.map((m) => ({ id: String(m), label: duration(m) }))} />
          </Row>
          {/* A list that grows by rows is not a setting of one control: it takes the card's width. */}
          <SetBlock data-setting="cal.default_reminders">
            <span className="field-label">{t("cal.settings.reminders")}</span>
            <Reminders value={s.default_reminders} onChange={(default_reminders) => set({ default_reminders })} />
          </SetBlock>
        </SetGroup>
      </div>
    </Sheet>
  );
}
