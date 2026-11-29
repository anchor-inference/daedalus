// Settings → Atlas: the personal wiki's own knobs. Whether the mode runs at all, the models that compile
// a drop and read a picture, what compiling may spend, how rarely the wiki may ask, the nightly hygiene
// and its hour, the size limits of a drop, how many drops compile at once, and where the vault lives on
// the host (read only: it is the host's state directory, set where the host is installed, not here).
//
// One implementation, shown in two places: as the Atlas section of the general Settings (which stays a
// deep-link target) and as the mode's own Settings screen, last in its column, which loads and saves the
// settings itself the way the general screen does.

import { useEffect, useState } from "react";
import { Button, Select, Switch } from "../ui/primitives";
import { api, type Settings } from "../api";
import { plural, t } from "../i18n";
import { Page, PageHeader } from "../shell";
import { prime } from "../store";
import { CompilePanel } from "../atlas/compile";
import type { AtlasStatus } from "../atlas/types";
import { ModelChoice } from "../modelchoice";
import { NumRow, Row, SetGroup } from "../settingsrow";
import { useQuery } from "../store";
import { WithEffort } from "../taskeffort";

type AtlasSection = NonNullable<Settings["atlas"]>;

const DEFAULTS: AtlasSection = {
  enabled: true, concurrent_drops: 2, compile_preset: "", compile_effort: "", vision_preset: "", vision_effort: "",
  max_file_mb: 25, max_drop_mb: 100, nightly: true, nightly_hour: 3,
  usd_per_day: 1, usd_per_import: 3, confirm_import_usd: 0.5, auto_usd_per_mtok: 2, questions_open: 5, question_every: 100,
};

export function AtlasSettings({ s, save }: { s: Settings; save: (patch: Partial<Settings>) => void }) {
  const atlas = { ...DEFAULTS, ...(s.atlas ?? {}) };
  // The whole section goes back each time, as the other sections send theirs.
  const put = (patch: Partial<AtlasSection>) => save({ atlas: { ...atlas, ...patch } });
  const vault = useQuery<{ path: string; pages: number; raws: number }>(atlas.enabled ? "/api/atlas/vault" : null, { staleMs: 60000 });
  const status = useQuery<AtlasStatus>(atlas.enabled ? "/api/atlas/status" : null, { staleMs: 5000 });
  const [retitling, setRetitling] = useState(false);
  const [retitled, setRetitled] = useState<number | null>(null);
  async function retitle() {
    setRetitling(true);
    try {
      const done = await api.post<{ changed: unknown[] }>("/api/atlas/nodes/retitle", {});
      setRetitled(done.changed.length);
    } finally {
      setRetitling(false);
    }
  }
  return (
    <>
      {status.data?.compile && (
        <SetGroup title={t("settings.atlas.group.now")} data-setting="atlas.now">
          <div className="set-block atlas-set-now"><CompilePanel view={status.data.compile} compact /></div>
        </SetGroup>
      )}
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
      <SetGroup title={t("settings.atlas.group.spend")}>
        <NumRow id="atlas-day" setting="atlas.usd_per_day" title={t("settings.atlas.perDay")} desc={t("settings.atlas.perDay.sub")} unit="$"
          value={atlas.usd_per_day ?? 1} min={0} max={1000} step={0.1} onSave={(usd_per_day) => put({ usd_per_day })} />
        <NumRow id="atlas-import-cap" setting="atlas.usd_per_import" title={t("settings.atlas.perImport")} desc={t("settings.atlas.perImport.sub")} unit="$"
          value={atlas.usd_per_import ?? 3} min={0} max={1000} step={0.1} onSave={(usd_per_import) => put({ usd_per_import })} />
        <NumRow id="atlas-confirm" setting="atlas.confirm_import_usd" title={t("settings.atlas.confirm")} desc={t("settings.atlas.confirm.sub")} unit="$"
          value={atlas.confirm_import_usd ?? 0.5} min={0} max={1000} step={0.1} onSave={(confirm_import_usd) => put({ confirm_import_usd })} />
        <NumRow id="atlas-auto" setting="atlas.auto_usd_per_mtok" title={t("settings.atlas.auto")} desc={t("settings.atlas.auto.sub")} unit={t("settings.atlas.perMtok")}
          value={atlas.auto_usd_per_mtok ?? 2} min={0} max={100} step={0.1} onSave={(auto_usd_per_mtok) => put({ auto_usd_per_mtok })} />
      </SetGroup>
      <SetGroup title={t("settings.atlas.group.questions")} note={t("settings.atlas.group.questions.note")}>
        <NumRow id="atlas-questions" setting="atlas.questions_open" title={t("settings.atlas.questions")} desc={t("settings.atlas.questions.sub")}
          value={atlas.questions_open ?? 5} min={0} max={100} step={1} onSave={(questions_open) => put({ questions_open })} />
        <NumRow id="atlas-question-every" setting="atlas.question_every" title={t("settings.atlas.questionEvery")} desc={t("settings.atlas.questionEvery.sub")}
          value={atlas.question_every ?? 100} min={1} max={100000} step={1} onSave={(question_every) => put({ question_every })} />
      </SetGroup>
      {atlas.enabled && (
        <SetGroup title={t("settings.atlas.group.upkeep")}>
          <Row title={t("settings.atlas.retitle")} desc={retitled === null ? t("settings.atlas.retitle.sub") : plural("settings.atlas.retitle.done", retitled)} data-setting="atlas.retitle">
            <Button size="sm" icon="reload" disabled={retitling} onClick={() => void retitle()} data-action="atlas-retitle">{t("settings.atlas.retitle.run")}</Button>
          </Row>
        </SetGroup>
      )}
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

/** The mode's own Settings screen: the same rows, read and saved here, inside the mode. */
export function AtlasSettingsScreen({ toast }: { toast: (text: string) => void }) {
  const [s, setS] = useState<Settings | null>(null);
  useEffect(() => {
    api.get<Settings>("/api/settings").then(setS).catch((e) => toast((e as Error).message));
  }, [toast]);
  async function save(patch: Partial<Settings>) {
    if (!s?.revision) return;
    try {
      // Validated first, as the general screen saves: a stale revision reads the settings again rather
      // than writing over a change made elsewhere.
      const validation = await api.post<{ valid: boolean; stale: boolean; problems?: { message: string }[] }>("/api/settings/validate", { base_revision: s.revision, candidate: patch });
      if (validation.stale) {
        setS(await api.get<Settings>("/api/settings"));
        throw new Error(t("settings.validation.stale"));
      }
      if (!validation.valid) throw new Error(validation.problems?.[0]?.message || t("settings.validation.invalid"));
      const saved = await api.put<Settings>("/api/settings", { ...patch, base_revision: s.revision });
      setS((now) => ({ ...saved, providers_available: saved.providers_available ?? now?.providers_available ?? [] }));
      prime("/api/settings", saved);
    } catch (e) {
      toast((e as Error).message);
    }
  }
  return (
    <>
      <PageHeader title={t("atlas.view.settings")} subtitle={t("atlas.settings.subtitle")} />
      <Page width="list" className="atlas-page atlas-settings settings-body" >
        {s ? <AtlasSettings s={s} save={save} /> : <div className="empty">{t("common.loading")}</div>}
      </Page>
    </>
  );
}
