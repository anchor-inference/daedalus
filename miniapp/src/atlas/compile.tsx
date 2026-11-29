// What compiling the wiki costs and who does it, said where the drops are: the model that reads a drop
// and the one that reads a picture (each a link to the mode's settings), what Atlas spent today and on
// this import, and the queue with how long it will take at the pace measured. The compiling model used
// to be chosen silently; on the first real import it was a metered Opus, and nothing on the page said so.

import { useState } from "react";
import { api } from "../api";
import { duration, tokens, usd } from "../format";
import { plural, t } from "../i18n";
import { Icon } from "../icons";
import { atlasPath } from "../router";
import { go } from "../shell";
import { invalidate } from "../store";
import { taskEffortLabel } from "../taskeffort";
import { STATUS_KEY } from "./api";
import type { AtlasModel, CompileView, DropSpend } from "./types";
// The panel is drawn in Settings → Atlas too, a screen that never loads the mode's shell: without
// its sheet there the rows ran into one line of purple links.
import "./atlas.css";

/** Money to the cent, and below a cent to a hundredth of one: a drop costs a tenth of a cent on a cheap
 *  model, and "< $0.01" for every drop would hide the difference between one model and the next. */
export function money(value: number): string {
  return value > 0 && value < 0.01 ? `$${value.toFixed(4)}` : usd(value);
}

/** A model's name with the way it was chosen, as one short phrase. */
export function modelWords(model: AtlasModel | null): string {
  if (!model) return t("atlas.compile.none");
  if (model.chosen_by === "rules") return t("atlas.compile.rules");
  return model.label || model.model;
}

/** Money for a metered model, tokens for a plan or the operator's own hardware: what the operator pays in. */
export function spendWords(amount: number, count: number, metered: boolean): string {
  return metered ? money(amount) : t("atlas.compile.tokens", { n: tokens(count) });
}

/** One drop's cost, quietly: "DeepSeek V4 Flash · $0.0012" or "· 3.1k tokens" on a plan. */
export function dropSpendWords(spend: DropSpend): string {
  const paid = spend.billing === "metered";
  const cost = paid ? (spend.cost_usd == null ? t("atlas.compile.unpriced") : money(spend.cost_usd)) : t("atlas.compile.tokens", { n: tokens(spend.input_tokens + spend.output_tokens) });
  return `${spend.model} · ${cost}`;
}

function pauseWords(view: CompileView): string {
  const p = view.paused;
  if (!p) return "";
  if (p.reason === "daily_cap") return t("atlas.compile.paused.daily", { spent: usd(p.spent_usd ?? 0), cap: usd(p.cap_usd ?? 0) });
  if (p.reason === "import_cap") return t("atlas.compile.paused.import", { spent: usd(p.spent_usd ?? 0), cap: usd(p.cap_usd ?? 0) });
  if (p.reason === "no_model") return t("atlas.compile.paused.noModel");
  return t("atlas.compile.paused.operator");
}

/** The models, the spend and the queue, with pause and continue for compiling (not for the import). */
export function CompilePanel({ view, toast, compact = false }: { view: CompileView; toast?: (text: string) => void; compact?: boolean }) {
  const [busy, setBusy] = useState(false);
  const settings = atlasPath("settings");
  const metered = view.compiler?.billing === "metered";
  const q = view.queue;
  async function act(path: "pause" | "continue") {
    setBusy(true);
    try {
      await api.post(`/api/atlas/compile/${path}`, {});
      invalidate(STATUS_KEY);
      invalidate("/api/atlas/compile");
    } catch (e) {
      toast?.((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  const effort = view.compiler && view.compiler.chosen_by !== "rules" ? taskEffortLabel(view.compiler.effort) : "";
  return (
    <div className={`atlas-compile ${compact ? "compact" : ""}`} data-compile={view.paused ? "paused" : "running"}>
      <a className="atlas-compile-row" href={settings} onClick={(e) => go(e, settings)} data-link="compile-model">
        <Icon name="settings" size={14} />
        <span>{t("atlas.compile.with", { model: modelWords(view.compiler) })}{effort ? ` · ${effort}` : ""}</span>
      </a>
      <a className="atlas-compile-row" href={settings} onClick={(e) => go(e, settings)} data-link="vision-model">
        <Icon name="image" size={14} />
        <span>{t("atlas.compile.vision", { model: modelWords(view.vision) })}</span>
      </a>
      <div className="atlas-compile-row" data-spend="today">
        <Icon name="chart" size={14} />
        <span>{t("atlas.compile.today", { spent: spendWords(view.today.usd, view.today.tokens, metered) })}{view.caps.usd_per_day > 0 && metered ? ` / ${usd(view.caps.usd_per_day)}` : ""}</span>
      </div>
      {view.import && (
        <div className="atlas-compile-row" data-spend="import">
          <Icon name="send" size={14} />
          <span>{t("atlas.compile.import", { spent: spendWords(view.import.usd, view.import.tokens, metered) })}{view.caps.usd_per_import > 0 && metered ? ` / ${usd(view.caps.usd_per_import)}` : ""}</span>
        </div>
      )}
      <div className="atlas-compile-row" data-queue={q.waiting}>
        <Icon name="loop" size={14} />
        <span>
          {q.waiting > 0 ? plural("atlas.compile.waiting", q.waiting) : t("atlas.compile.empty")}
          {q.waiting > 0 && q.eta_seconds ? ` · ${t("atlas.compile.eta", { time: duration(q.eta_seconds * 1000) })}` : ""}
        </span>
      </div>
      {view.paused && <p className="atlas-compile-paused" role="status">{pauseWords(view)}</p>}
      {view.paused?.reason === "no_model" ? (
        <a className="btn small" href={settings} onClick={(e) => go(e, settings)} data-action="choose-model">{t("atlas.compile.choose")}</a>
      ) : view.paused ? (
        <button type="button" className="btn primary small" disabled={busy} onClick={() => act("continue")} data-action="continue-compiling">
          <Icon name="play" size={14} />{view.paused.reason === "operator" ? t("atlas.compile.continue") : t("atlas.compile.continueCap")}
        </button>
      ) : q.waiting > 0 || q.compiling > 0 ? (
        <button type="button" className="btn small" disabled={busy} onClick={() => act("pause")} data-action="pause-compiling">
          <Icon name="pause" size={14} />{t("atlas.compile.pause")}
        </button>
      ) : null}
    </div>
  );
}
