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
import { relTime, usd } from "../format";
import { invalidate } from "../store";
import { errorText } from "../ui";
import type { Runs } from "../atlas/types";
import { api, type NotificationPreferences, type Settings } from "../api";
import { plural, t } from "../i18n";
import { navigate } from "../router";
import { Page, PageHeader } from "../shell";
import { prime } from "../store";
import { CompilePanel } from "../atlas/compile";
import type { AtlasStatus } from "../atlas/types";
import { ModelChoice } from "../modelchoice";
import { NumRow, Row, SetGroup } from "../settingsrow";
import { useQuery } from "../store";
import { WithEffort } from "../taskeffort";
import { AlphaNote } from "../alphatag";

type AtlasSection = NonNullable<Settings["atlas"]>;

const DEFAULTS: AtlasSection = {
  enabled: true, concurrent_drops: 2, compile_preset: "", compile_effort: "", vision_preset: "", vision_effort: "",
  max_file_mb: 25, max_drop_mb: 100, nightly: true, nightly_hour: 3,
  usd_per_day: 1, usd_per_import: 3, confirm_import_usd: 0.5, auto_usd_per_mtok: 2, questions_open: 5, question_every: 100,
  chat_preset: "", read_chats: false, brief: true, brief_time: "08:30", review_day: "sun", review_time: "18:00", nudges_per_day: 3,
  brief_telegram: false, brief_push: false, life: true, life_usd_per_day: 0.25,
  helpers: true, helpers_where: "container", helpers_host_unasked: false, helpers_usd_per_day: 1,
  enrich: true, enrich_public_channels: true, enrich_search_drops: true, enrich_search_imports: false,
  enrich_fetches_per_drop: 4, enrich_fetches_per_import: 300, enrich_kb_per_drop: 600, enrich_seconds_per_drop: 30,
  enrich_channel_posts: 5, enrich_channel_hours: 24,
};

const TIMES = Array.from({ length: 48 }, (_, i) => `${String(Math.floor(i / 2)).padStart(2, "0")}:${i % 2 ? "30" : "00"}`).map((id) => ({ id, label: id }));
const DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];
const MUTES_KEY = "/api/atlas/nudges/mutes";

/** What the operator said "Never about this" to, each with its undo. */
function Mutes() {
  const { data } = useQuery<{ mutes: { subject: string; reason: string; created_at: string }[] }>(MUTES_KEY, { staleMs: 10000 });
  const mutes = data?.mutes ?? [];
  if (!mutes.length) return <Row title={t("settings.atlas.mutes")} desc={t("settings.atlas.mutes.none")} data-setting="atlas.mutes"><span /></Row>;
  return (
    <Row title={t("settings.atlas.mutes")} desc={t("settings.atlas.mutes.sub")} stack data-setting="atlas.mutes">
      <ul className="atlas-mutes">
        {mutes.map((m) => (
          <li key={m.subject} className="atlas-mute">
            <span className="atlas-mute-t">{m.subject.split(":").slice(1).join(":") || m.subject}</span>
            <span className="atlas-did-when num">{relTime(m.created_at)}</span>
            <Button size="sm" variant="quiet" icon="undo" onClick={() => void api.delete(`${MUTES_KEY}/${encodeURIComponent(m.subject)}`).then(() => invalidate(MUTES_KEY))}
              data-action="mute-undo">{t("settings.atlas.mutes.undo")}</Button>
          </li>
        ))}
      </ul>
    </Row>
  );
}

/** The background life's last runs and the button that runs the night's jobs now. */
function LifeRuns() {
  const { data, refresh } = useQuery<Runs>("/api/atlas/runs?limit=5", { staleMs: 10000 });
  const [busy, setBusy] = useState(false);
  const [said, setSaid] = useState("");
  const think = async () => {
    setBusy(true);
    try {
      await api.post("/api/atlas/life/run", { wake: "night" });
      setSaid(t("settings.atlas.think.started"));
      window.setTimeout(() => void refresh(), 1500);
    } catch (e) {
      setSaid(errorText(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <>
      <Row title={t("settings.atlas.think")} desc={said || t("settings.atlas.think.sub")} data-setting="atlas.think">
        <Button size="sm" icon="bolt" busy={busy} onClick={() => void think()} data-action="atlas-think">{t("settings.atlas.think.run")}</Button>
      </Row>
      {data && data.runs.length > 0 && (
        <Row title={t("settings.atlas.runs")} desc={t("settings.atlas.runs.sub", { spent: usd(data.spend_24h.usd), cap: usd(data.cap.usd) })} stack data-setting="atlas.runs">
          <ul className="atlas-mutes">
            {data.runs.slice(0, 5).map((run) => (
              <li key={run.id} className="atlas-mute">
                <span className="atlas-mute-t">{run.summary || t(`atlas.run.wake.${run.wake}`)}</span>
                <span className="atlas-did-when num">{relTime(run.started_at)}</span>
              </li>
            ))}
          </ul>
        </Row>
      )}
    </>
  );
}

export function AtlasSettings({ s, save }: { s: Settings; save: (patch: Partial<Settings>) => void }) {
  const atlas = { ...DEFAULTS, ...(s.atlas ?? {}) };
  // The whole section goes back each time, as the other sections send theirs.
  const put = (patch: Partial<AtlasSection>) => save({ atlas: { ...atlas, ...patch } });
  const vault = useQuery<{ path: string; pages: number; raws: number }>(atlas.enabled ? "/api/atlas/vault" : null, { staleMs: 60000 });
  const status = useQuery<AtlasStatus>(atlas.enabled ? "/api/atlas/status" : null, { staleMs: 5000 });
  // Quiet hours are the notifications' own setting: shown here, changed there.
  const quiet = useQuery<NotificationPreferences>("/api/notifications/preferences", { staleMs: 30000 }).data?.quiet_hours ?? "";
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
      <AlphaNote />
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
      <SetGroup title={t("settings.atlas.group.assistant")} help={t("settings.atlas.group.assistant.help")} data-setting="atlas.assistant">
        <Row title={t("settings.atlas.chat")} desc={t("settings.atlas.chat.sub")} data-setting="atlas.chat_preset">
          <ModelChoice id="atlas-chat" label={t("settings.atlas.chat")} catalogue={s} value={atlas.chat_preset ?? ""}
            onChange={(chat_preset) => put({ chat_preset })} defaultOption={{ label: t("settings.atlas.chat.default") }} />
        </Row>
        <Row title={t("settings.atlas.briefTime")} desc={t("settings.atlas.briefTime.sub")} data-setting="atlas.brief_time">
          <Select value={atlas.brief_time ?? "08:30"} label={t("settings.atlas.briefTime")} options={TIMES} onChange={(brief_time) => put({ brief_time })} />
        </Row>
        <Row title={t("settings.atlas.review")} desc={t("settings.atlas.review.sub")} data-setting="atlas.review_day">
          <Select value={atlas.review_day ?? "sun"} label={t("settings.atlas.review")} options={DAYS.map((id) => ({ id, label: t(`settings.atlas.day.${id}`) }))}
            onChange={(review_day) => put({ review_day })} />
        </Row>
        <Row title={t("settings.atlas.reviewTime")} data-setting="atlas.review_time">
          <Select value={atlas.review_time ?? "18:00"} label={t("settings.atlas.reviewTime")} options={TIMES} onChange={(review_time) => put({ review_time })} />
        </Row>
        <Row title={t("settings.atlas.readChats")} desc={t("settings.atlas.readChats.sub")} data-setting="atlas.read_chats">
          <Switch checked={!!atlas.read_chats} label={t("settings.atlas.readChats")} onChange={(read_chats) => put({ read_chats })} />
        </Row>
      </SetGroup>
      <SetGroup title={t("settings.atlas.group.enrich")} help={t("settings.atlas.group.enrich.help")} data-setting="atlas.enrich">
        <Row title={t("settings.atlas.enrich")} desc={t("settings.atlas.enrich.sub")} data-setting="atlas.enrich">
          <Switch checked={atlas.enrich !== false} label={t("settings.atlas.enrich")} onChange={(enrich) => put({ enrich })} />
        </Row>
        <Row title={t("settings.atlas.enrichChannels")} desc={t("settings.atlas.enrichChannels.sub")} data-setting="atlas.enrich_public_channels">
          <Switch checked={atlas.enrich_public_channels !== false} label={t("settings.atlas.enrichChannels")} onChange={(enrich_public_channels) => put({ enrich_public_channels })} />
        </Row>
        <Row title={t("settings.atlas.enrichSearch")} desc={t("settings.atlas.enrichSearch.sub")} data-setting="atlas.enrich_search_drops">
          <Switch checked={atlas.enrich_search_drops !== false} label={t("settings.atlas.enrichSearch")} onChange={(enrich_search_drops) => put({ enrich_search_drops })} />
        </Row>
        <Row title={t("settings.atlas.enrichSearchImports")} desc={t("settings.atlas.enrichSearchImports.sub")} data-setting="atlas.enrich_search_imports">
          <Switch checked={!!atlas.enrich_search_imports} label={t("settings.atlas.enrichSearchImports")} onChange={(enrich_search_imports) => put({ enrich_search_imports })} />
        </Row>
        <NumRow id="atlas-enrich-drop" setting="atlas.enrich_fetches_per_drop" title={t("settings.atlas.enrichPerDrop")} desc={t("settings.atlas.enrichPerDrop.sub")}
          value={atlas.enrich_fetches_per_drop ?? 4} min={0} max={20} step={1} onSave={(enrich_fetches_per_drop) => put({ enrich_fetches_per_drop })} />
        <NumRow id="atlas-enrich-import" setting="atlas.enrich_fetches_per_import" title={t("settings.atlas.enrichPerImport")} desc={t("settings.atlas.enrichPerImport.sub")}
          value={atlas.enrich_fetches_per_import ?? 300} min={0} max={100000} step={10} onSave={(enrich_fetches_per_import) => put({ enrich_fetches_per_import })} />
        <NumRow id="atlas-enrich-kb" setting="atlas.enrich_kb_per_drop" title={t("settings.atlas.enrichKb")} desc={t("settings.atlas.enrichKb.sub")} unit={t("settings.unit.kb")}
          value={atlas.enrich_kb_per_drop ?? 600} min={16} max={20000} step={16} onSave={(enrich_kb_per_drop) => put({ enrich_kb_per_drop })} />
        <NumRow id="atlas-enrich-seconds" setting="atlas.enrich_seconds_per_drop" title={t("settings.atlas.enrichSeconds")} desc={t("settings.atlas.enrichSeconds.sub")} unit={t("settings.unit.seconds")}
          value={atlas.enrich_seconds_per_drop ?? 30} min={5} max={300} step={5} onSave={(enrich_seconds_per_drop) => put({ enrich_seconds_per_drop })} />
        <NumRow id="atlas-enrich-posts" setting="atlas.enrich_channel_posts" title={t("settings.atlas.enrichPosts")} desc={t("settings.atlas.enrichPosts.sub")}
          value={atlas.enrich_channel_posts ?? 5} min={0} max={20} step={1} onSave={(enrich_channel_posts) => put({ enrich_channel_posts })} />
        <NumRow id="atlas-enrich-hours" setting="atlas.enrich_channel_hours" title={t("settings.atlas.enrichHours")} desc={t("settings.atlas.enrichHours.sub")} unit={t("settings.unit.hours")}
          value={atlas.enrich_channel_hours ?? 24} min={1} max={720} step={1} onSave={(enrich_channel_hours) => put({ enrich_channel_hours })} />
      </SetGroup>
      <SetGroup title={t("settings.atlas.group.nudges")} help={t("settings.atlas.group.nudges.help")} data-setting="atlas.nudges">
        <NumRow id="atlas-nudges" setting="atlas.nudges_per_day" title={t("settings.atlas.nudges")} desc={t("settings.atlas.nudges.sub")}
          value={atlas.nudges_per_day ?? 3} min={0} max={20} step={1} onSave={(nudges_per_day) => put({ nudges_per_day })} />
        <Row title={t("settings.atlas.briefTelegram")} desc={t("settings.atlas.briefTelegram.sub")} data-setting="atlas.brief_telegram">
          <Switch checked={!!atlas.brief_telegram} label={t("settings.atlas.briefTelegram")} onChange={(brief_telegram) => put({ brief_telegram })} />
        </Row>
        <Row title={t("settings.atlas.briefPush")} desc={t("settings.atlas.briefPush.sub")} data-setting="atlas.brief_push">
          <Switch checked={!!atlas.brief_push} label={t("settings.atlas.briefPush")} onChange={(brief_push) => put({ brief_push })} />
        </Row>
        <Row title={t("settings.atlas.quiet")} desc={quiet ? t("settings.atlas.quiet.set", { hours: quiet }) : t("settings.atlas.quiet.none")} data-setting="atlas.quiet">
          <Button size="sm" icon="bell" onClick={() => navigate("/app/settings/notifications")} data-action="atlas-quiet">{t("settings.atlas.quiet.open")}</Button>
        </Row>
        {atlas.enabled && <Mutes />}
      </SetGroup>
      <SetGroup title={t("settings.atlas.group.life")} help={t("settings.atlas.group.life.help")} data-setting="atlas.life">
        <Row title={t("settings.atlas.life")} desc={t("settings.atlas.life.sub")} data-setting="atlas.life_on">
          <Switch checked={atlas.life !== false} label={t("settings.atlas.life")} onChange={(life) => put({ life })} />
        </Row>
        <NumRow id="atlas-life-cap" setting="atlas.life_usd_per_day" title={t("settings.atlas.lifeCap")} desc={t("settings.atlas.lifeCap.sub")} unit="$"
          value={atlas.life_usd_per_day ?? 0.25} min={0} max={100} step={0.05} onSave={(life_usd_per_day) => put({ life_usd_per_day })} />
        {atlas.enabled && <LifeRuns />}
      </SetGroup>
      <SetGroup title={t("settings.atlas.group.helpers")} help={t("settings.atlas.group.helpers.help")} data-setting="atlas.helpers">
        <Row title={t("settings.atlas.helpers")} desc={t("settings.atlas.helpers.sub")} data-setting="atlas.helpers_on">
          <Switch checked={atlas.helpers !== false} label={t("settings.atlas.helpers")} onChange={(helpers) => put({ helpers })} />
        </Row>
        <Row title={t("settings.atlas.helpersWhere")} desc={t("settings.atlas.helpersWhere.sub")} data-setting="atlas.helpers_where">
          <Select value={atlas.helpers_where ?? "container"} label={t("settings.atlas.helpersWhere")} disabled={atlas.helpers === false}
            options={[{ id: "container", label: t("subagents.place.container") }, { id: "host", label: t("subagents.place.host") }]}
            onChange={(where) => put({ helpers_where: where === "host" ? "host" : "container" })} />
        </Row>
        <Row title={t("settings.atlas.helpersUnasked")} desc={t("settings.atlas.helpersUnasked.sub")} data-setting="atlas.helpers_host_unasked">
          <Switch checked={!!atlas.helpers_host_unasked} disabled={atlas.helpers === false} label={t("settings.atlas.helpersUnasked")} onChange={(helpers_host_unasked) => put({ helpers_host_unasked })} />
        </Row>
        <NumRow id="atlas-helpers-cap" setting="atlas.helpers_usd_per_day" title={t("settings.atlas.helpersCap")} desc={t("settings.atlas.helpersCap.sub")} unit="$"
          value={atlas.helpers_usd_per_day ?? 1} min={0} max={100} step={0.1} onSave={(helpers_usd_per_day) => put({ helpers_usd_per_day })} />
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
      <SetGroup title={t("settings.atlas.group.questions")} help={t("settings.atlas.group.questions.note")}>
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
