// Settings → Transcripts: what is done with the words once they are heard. Tidying them by a model
// (off by default: it is a call on every voice note) and the model that writes meeting notes.
//
// A section of its own rather than more rows under Voice input: that section is about which engine
// hears the recording, this one about what a model makes of the words.

import type { Settings } from "../api";
import { t } from "../i18n";
import { ModelChoice } from "../modelchoice";
import { Row, SetGroup } from "../settingsrow";
import { WithEffort } from "../taskeffort";
import { Switch } from "../ui/primitives";

export function TranscriptSettingsCard({ s, save }: { s: Settings; save: (patch: Partial<Settings>) => Promise<void> | void }) {
  const asr = s.asr;
  // The key is never sent back unless it is being set: an empty one means "keep what is there".
  const put = (patch: Partial<Settings["asr"]>) => save({ asr: { ...asr, api_key: "", ...patch } });
  const assist = s.assist ?? { predict: true };
  const putAssist = (patch: Partial<NonNullable<Settings["assist"]>>) => save({ assist: { ...assist, ...patch } });
  return (
    <>
      <SetGroup title={t("settings.transcripts.tidy")} help={t("settings.transcripts.tidy.sub")}>
        <Row title={t("settings.transcripts.cleanup")} desc={t("settings.transcripts.cleanup.sub")} data-setting="asr.cleanup">
          <Switch checked={!!asr.cleanup} onChange={(cleanup) => put({ cleanup })} label={t("settings.transcripts.cleanup")} />
        </Row>
        {asr.cleanup && (
          <Row title={t("settings.transcripts.cleanup.model")} stack data-setting="asr.cleanup_preset">
            <WithEffort id="cleanup-effort" value={asr.cleanup_effort} onChange={(cleanup_effort) => put({ cleanup_effort })} fallback="off">
              <ModelChoice id="cleanup-preset" label={t("settings.transcripts.cleanup.model")} catalogue={s} value={asr.cleanup_preset ?? ""}
                onChange={(cleanup_preset) => put({ cleanup_preset })} defaultOption={{ label: t("rules.model.auto") }} />
            </WithEffort>
          </Row>
        )}
      </SetGroup>
      <SetGroup title={t("settings.transcripts.meeting")} help={t("settings.transcripts.meeting.sub")}>
        <Row title={t("settings.transcripts.meeting.model")} stack data-setting="assist.meeting_preset">
          <WithEffort id="meeting-effort" value={assist.meeting_effort} onChange={(meeting_effort) => putAssist({ meeting_effort })} fallback="off">
            <ModelChoice id="meeting-preset" label={t("settings.transcripts.meeting.model")} catalogue={s} value={assist.meeting_preset ?? ""}
              onChange={(meeting_preset) => putAssist({ meeting_preset })} defaultOption={{ label: t("settings.background.chat") }} />
          </WithEffort>
        </Row>
      </SetGroup>
    </>
  );
}
