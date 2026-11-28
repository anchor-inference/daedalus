// Settings → Atlas: the personal wiki's own knobs. Whether the mode runs at all, the models that compile
// a drop and read a picture, the nightly hygiene and its hour, the size limits of a drop, how many drops
// compile at once, and where the vault lives on the host (read only: it is the host's state directory,
// set where the host is installed, not here).

import { Select, Switch } from "../ui/primitives";
import type { Settings } from "../api";
import { t } from "../i18n";
import { ModelChoice } from "../modelchoice";
import { NumRow, Row, SetGroup } from "../settingsrow";
import { useQuery } from "../store";
import { WithEffort } from "../taskeffort";

type AtlasSection = NonNullable<Settings["atlas"]>;

const DEFAULTS: AtlasSection = {
  enabled: true, concurrent_drops: 2, compile_preset: "", compile_effort: "", vision_preset: "", vision_effort: "",
  max_file_mb: 25, max_drop_mb: 100, nightly: true, nightly_hour: 3,
};

export function AtlasSettings({ s, save }: { s: Settings; save: (patch: Partial<Settings>) => void }) {
  const atlas = { ...DEFAULTS, ...(s.atlas ?? {}) };
  // The whole section goes back each time, as the other sections send theirs.
  const put = (patch: Partial<AtlasSection>) => save({ atlas: { ...atlas, ...patch } });
  const vault = useQuery<{ path: string; pages: number; raws: number }>(atlas.enabled ? "/api/atlas/vault" : null, { staleMs: 60000 });
  return (
    <>
      <SetGroup title={t("settings.atlas.group.mode")}>
        <Row title={t("settings.atlas.enabled")} desc={t("settings.atlas.enabled.sub")} data-setting="atlas.enabled">
          <Switch checked={atlas.enabled} label={t("settings.atlas.enabled")} onChange={(enabled) => put({ enabled })} />
        </Row>
        <Row title={t("settings.atlas.vault")} desc={t("settings.atlas.vault.sub")} stack data-setting="atlas.vault">
          <code className="set-path">{vault.data?.path ?? (atlas.enabled ? t("common.loading") : t("settings.atlas.vault.off"))}</code>
        </Row>
      </SetGroup>
      <SetGroup title={t("settings.atlas.group.models")}>
        <Row title={t("settings.atlas.compile")} desc={t("settings.atlas.compile.sub")} stack data-setting="atlas.compile_preset">
          <WithEffort id="atlas-compile-effort" value={atlas.compile_effort} onChange={(compile_effort) => put({ compile_effort })} fallback="off">
            <ModelChoice id="atlas-compile" label={t("settings.atlas.compile")} catalogue={s} value={atlas.compile_preset}
              onChange={(compile_preset) => put({ compile_preset })} defaultOption={{ label: t("settings.atlas.compile.default") }} />
          </WithEffort>
        </Row>
        <Row title={t("settings.atlas.vision")} desc={t("settings.atlas.vision.sub")} stack data-setting="atlas.vision_preset">
          <WithEffort id="atlas-vision-effort" value={atlas.vision_effort} onChange={(vision_effort) => put({ vision_effort })} fallback="off">
            <ModelChoice id="atlas-vision" label={t("settings.atlas.vision")} catalogue={s} value={atlas.vision_preset}
              onChange={(vision_preset) => put({ vision_preset })} defaultOption={{ label: t("settings.atlas.vision.default") }} />
          </WithEffort>
        </Row>
        <NumRow id="atlas-concurrent" setting="atlas.concurrent_drops" title={t("settings.atlas.concurrent")} desc={t("settings.atlas.concurrent.sub")}
          value={atlas.concurrent_drops} min={1} max={8} step={1} onSave={(concurrent_drops) => put({ concurrent_drops })} />
      </SetGroup>
      <SetGroup title={t("settings.atlas.group.limits")}>
        <NumRow id="atlas-file" setting="atlas.max_file_mb" title={t("settings.atlas.maxFile")} desc={t("settings.atlas.maxFile.sub")} unit={t("settings.atlas.mb")}
          value={atlas.max_file_mb} min={1} max={2048} step={1} onSave={(max_file_mb) => put({ max_file_mb })} />
        <NumRow id="atlas-drop" setting="atlas.max_drop_mb" title={t("settings.atlas.maxDrop")} desc={t("settings.atlas.maxDrop.sub")} unit={t("settings.atlas.mb")}
          value={atlas.max_drop_mb} min={1} max={8192} step={1} onSave={(max_drop_mb) => put({ max_drop_mb })} />
      </SetGroup>
      <SetGroup title={t("settings.atlas.group.hygiene")}>
        <Row title={t("settings.atlas.nightly")} desc={t("settings.atlas.nightly.sub")} data-setting="atlas.nightly">
          <Switch checked={atlas.nightly} label={t("settings.atlas.nightly")} onChange={(nightly) => put({ nightly })} />
        </Row>
        <Row title={t("settings.atlas.hour")} desc={t("settings.atlas.hour.sub")} data-setting="atlas.nightly_hour">
          <Select value={String(atlas.nightly_hour)} label={t("settings.atlas.hour")} disabled={!atlas.nightly}
            options={Array.from({ length: 24 }, (_, h) => ({ id: String(h), label: `${String(h).padStart(2, "0")}:00` }))}
            onChange={(hour) => put({ nightly_hour: Number(hour) })} />
        </Row>
      </SetGroup>
    </>
  );
}
