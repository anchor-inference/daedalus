// Journal: what the assistant did with its memory by itself, newest first. Each run is one line (when it woke,
// what it did, what it cost) and opens to its entries, each of which can be undone. The hygiene findings follow:
// the few loose ends the passes left, no longer a queue of work for the operator.

import { useState } from "react";
import { api } from "../api";
import { relTime, usd } from "../format";
import { t } from "../i18n";
import { Icon } from "../icons";
import { atlasPath } from "../router";
import { go, Page, PageHeader } from "../shell";
import { invalidate, useQuery } from "../store";
import { errorText } from "../ui";
import { Button, RowSkeleton } from "../ui/primitives";
import { foldTitle, invalidateAll, useLinks } from "./api";
import { LintFindings } from "./LintDashboard";
import type { JournalEntry, Run, Runs } from "./types";

export const JOURNAL_KEY = "/api/atlas/journal";
export const RUNS_KEY = "/api/atlas/runs?limit=30";

function Entry({ entry, toast }: { entry: JournalEntry; toast: (text: string) => void }) {
  const [busy, setBusy] = useState(false);
  const { index } = useLinks();
  const undo = async () => {
    setBusy(true);
    try {
      await api.post(`/api/atlas/journal/${encodeURIComponent(entry.id)}/undo`, {});
      invalidate(JOURNAL_KEY);
      invalidateAll();
    } catch (e) {
      toast(errorText(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <li className="atlas-did-row" data-entry={entry.id} data-undone={entry.undone_at ? "" : undefined}>
      <span className="atlas-did-t">
        {entry.summary}
        {(entry.slugs ?? []).slice(0, 3).map((slug) => {
          const href = atlasPath("pages", slug);
          // The page's title: the slug once stood here, a file name where the operator reads names.
          return <a key={slug} className="atlas-did-page" href={href} onClick={(e) => go(e, href)}>{index.get(foldTitle(slug))?.title ?? slug}</a>;
        })}
      </span>
      <span className="atlas-did-when num">{relTime(entry.at)}</span>
      {entry.undone_at ? <span className="atlas-chip">{t("atlas.did.undoneShort")}</span>
        : entry.can_undo !== false && <Button size="sm" variant="quiet" icon="undo" busy={busy} onClick={() => void undo()} data-action="journal-undo">{t("atlas.did.undo")}</Button>}
    </li>
  );
}

function RunRow({ run, toast }: { run: Run; toast: (text: string) => void }) {
  const [open, setOpen] = useState(false);
  const entries = useQuery<{ entries: JournalEntry[] }>(open ? `${JOURNAL_KEY}?run=${encodeURIComponent(run.id)}` : null, { staleMs: 10000 }).data?.entries;
  return (
    <section className={`atlas-run ${open ? "open" : ""}`} data-run={run.id} data-status={run.status}>
      <button type="button" className="atlas-run-head" onClick={() => setOpen((o) => !o)} aria-expanded={open}>
        <span className="atlas-run-when num">{relTime(run.started_at)}</span>
        <span className="atlas-run-what">{run.summary || t(`atlas.run.wake.${run.wake}`)}</span>
        <span className="atlas-run-cost num">{run.cost_usd ? usd(run.cost_usd) : t("atlas.run.free")}</span>
        <span className="atlas-month-chev" aria-hidden><Icon name="chevron" size={16} /></span>
      </button>
      {open && (entries ? (entries.length ? <ul className="atlas-did">{entries.map((e) => <Entry key={e.id} entry={e} toast={toast} />)}</ul>
        : <p className="atlas-day-quiet">{t("atlas.run.nothing")}</p>) : <RowSkeleton />)}
    </section>
  );
}

export function JournalScreen({ toast }: { toast: (text: string) => void }) {
  const runs = useQuery<Runs>(RUNS_KEY, { staleMs: 10000, pollMs: 60000 }).data;
  const loose = useQuery<{ entries: JournalEntry[]; next: string | null }>(JOURNAL_KEY, { staleMs: 10000 }).data;
  // Entries made outside a run (the operator's own undo, a hand edit the journal keeps) stand on their own.
  const free = (loose?.entries ?? []).filter((e) => !e.run_id).slice(0, 10);
  // A run that found nothing to do did nothing: "what I did" lists only the runs that did something.
  const listed = (runs?.runs ?? []).filter((r) => r.status !== "idle");
  const nothing = !!runs && !!loose && listed.length === 0 && free.length === 0;
  const sub = runs?.next_run_at ? t("atlas.journal.next", { when: relTime(runs.next_run_at) }) : undefined;
  return (
    <>
      <PageHeader title={t("atlas.memory.journal")} subtitle={sub} />
      <Page width="list" className="atlas-page atlas-journal" data-atlas-view="journal">
        <h2 className="atlas-src-group">{t("atlas.journal.did")}</h2>
        {!runs && !loose && <RowSkeleton />}
        {nothing && <p className="atlas-day-quiet" data-state="empty">{t("atlas.journal.empty")}</p>}
        {free.length > 0 && <ul className="atlas-did">{free.map((e) => <Entry key={e.id} entry={e} toast={toast} />)}</ul>}
        {listed.map((run) => <RunRow key={run.id} run={run} toast={toast} />)}
        <LintFindings toast={toast} />
      </Page>
    </>
  );
}
