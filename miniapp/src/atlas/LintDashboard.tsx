// Hygiene: what the nightly pass found wrong with the wiki, one kind per tab, and a decision on each
// finding. A conflict is the two pages side by side with the two claims and what differs between them;
// a duplicate shows what a merge would move before it moves anything; an orphan offers the links the
// pass suggested; a stale fact asks whether it still holds. Every decision is the host's ordinary
// revision, so the page's own Undo takes it back.

import { useEffect, useState } from "react";
import { api } from "../api";
import { relTime } from "../format";
import { plural, t } from "../i18n";
import { Icon } from "../icons";
import { atlasPath, navigate } from "../router";
import { go } from "../shell";
import { invalidate, useQuery } from "../store";
import { errorText } from "../ui";
import { Button, EmptyState, RowSkeleton, Segmented, Tabs, confirmDialog } from "../ui/primitives";
import { STATUS_KEY, invalidateAll, nodeKey, useAtlasStatus } from "./api";
import { wordDiff } from "./lintmodel";
import type { LintIssue, NodeDetail, NodeRow, NodeLite } from "./types";

export const LINT_KINDS = ["conflict", "orphan", "duplicate", "stale"] as const;
type LintKind = (typeof LINT_KINDS)[number];

/** The state of the hygiene pass: when it last finished and whether one is running now. */
export type LintRun = { running: boolean; started_at: string | null; checked: number; total: number; last_finished_at: string | null; last_trigger: "nightly" | "manual" | null };
export type LintAnswer = { items: LintIssue[]; counts: { open: number; conflict: number; orphan: number; duplicate: number; stale: number }; run?: LintRun };

export const LINT_KEY = "/api/atlas/lint?status=open&limit=100";

function str(payload: Record<string, unknown>, key: string): string {
  const v = payload[key];
  return typeof v === "string" ? v : v === undefined || v === null ? "" : String(v);
}

type Resolve = (issue: LintIssue, body: Record<string, unknown>) => Promise<void>;

/** A conflicting field by its name in the reader's language: the compiler writes the frontmatter's own key
 *  ("date"), which stood as it was in a Russian sentence. A key with no word of its own is shown as written. */
const FIELDS = ["date", "place", "status", "amount", "deadline", "person"];
function fieldName(field: string): string {
  return FIELDS.includes(field) ? t(`atlas.lint.fieldName.${field}`) : field;
}

function PageLink({ slug, title }: { slug: string; title: string }) {
  const href = atlasPath("pages", slug);
  return <a className="atlas-lint-page" href={href} onClick={(e) => go(e, href)} data-slug={slug}>{title}</a>;
}

function Conflict({ issue, resolve, busy }: { issue: LintIssue; resolve: Resolve; busy: boolean }) {
  const a = str(issue.payload, "claim_a");
  const b = str(issue.payload, "claim_b");
  const field = str(issue.payload, "field");
  const diff = wordDiff(a, b);
  const both = () => {
    navigate(atlasPath("pages", issue.primary_slug));
    if (issue.secondary_slug) window.open(atlasPath("pages", issue.secondary_slug), "_blank", "noopener");
  };
  return (
    <>
      <div className="atlas-lint-pair">
        <div className="atlas-lint-side side-a">
          <span className="atlas-lint-sidelabel">{t("atlas.lint.sideA")}</span>
          <PageLink slug={issue.primary_slug} title={issue.primary_title} />
          <p className="atlas-lint-claim">{a}</p>
        </div>
        <div className="atlas-lint-side side-b">
          <span className="atlas-lint-sidelabel">{t("atlas.lint.sideB")}</span>
          {issue.secondary_slug ? <PageLink slug={issue.secondary_slug} title={issue.secondary_title ?? issue.secondary_slug} /> : <span className="atlas-lint-page">{t("atlas.lint.newSource")}</span>}
          <p className="atlas-lint-claim">{b}</p>
        </div>
      </div>
      <div className="atlas-lint-diff" aria-label={t("atlas.lint.diff")}>
        {field && <span className="atlas-lint-field">{t("atlas.lint.field", { field: fieldName(field) })}</span>}
        <span className="atlas-lint-difftext">
          {diff.map((part, i) => part.side === "same" ? <span key={i}>{part.text}</span> : part.side === "a" ? <del key={i}>{part.text}</del> : <ins key={i}>{part.text}</ins>)}
        </span>
      </div>
      <div className="atlas-lint-actions">
        <Button size="sm" variant="primary" disabled={busy} onClick={() => void resolve(issue, { action: "keep_old", status: "resolved" })} data-action="keep-a">{t("atlas.lint.keepA")}</Button>
        <Button size="sm" variant="primary" disabled={busy} onClick={() => void resolve(issue, { action: "accept_new", status: "resolved" })} data-action="keep-b">{t("atlas.lint.keepB")}</Button>
        <Button size="sm" disabled={busy} onClick={() => void resolve(issue, { action: "keep_both", status: "resolved" })} data-action="keep-both">{t("atlas.lint.keepBoth")}</Button>
        <Button size="sm" icon="external" onClick={both} data-action="open-both">{t("atlas.lint.openBoth")}</Button>
        <Button size="sm" variant="quiet" disabled={busy} onClick={() => void resolve(issue, { action: "dismiss", status: "dismissed" })} data-action="dismiss">{t("atlas.lint.dismiss")}</Button>
      </div>
    </>
  );
}

function Duplicate({ issue, resolve, busy }: { issue: LintIssue; resolve: Resolve; busy: boolean }) {
  const [into, setInto] = useState<"a" | "b">("a");
  const target = into === "a" ? issue.primary_slug : issue.secondary_slug ?? issue.primary_slug;
  const source = into === "a" ? issue.secondary_slug ?? "" : issue.primary_slug;
  const sourceTitle = into === "a" ? issue.secondary_title ?? "" : issue.primary_title;
  const targetTitle = into === "a" ? issue.primary_title : issue.secondary_title ?? "";
  const { data } = useQuery<NodeDetail>(source ? nodeKey(source) : null, { staleMs: 30000 });
  const similarity = Number(issue.payload.similarity ?? 0);
  const shared = Array.isArray(issue.payload.shared_aliases) ? (issue.payload.shared_aliases as string[]) : [];
  return (
    <>
      <div className="atlas-lint-pair">
        <div className="atlas-lint-side"><PageLink slug={issue.primary_slug} title={issue.primary_title} /></div>
        <div className="atlas-lint-side">{issue.secondary_slug && <PageLink slug={issue.secondary_slug} title={issue.secondary_title ?? issue.secondary_slug} />}</div>
      </div>
      <div className="atlas-lint-meta">{t("atlas.lint.similar", { n: Math.round(similarity * 100) })}{shared.length > 0 && ` · ${t("atlas.lint.sharedAliases", { list: shared.join(", ") })}`}</div>
      <div className="atlas-lint-merge">
        <span className="atlas-lint-sidelabel">{t("atlas.lint.mergeInto")}</span>
        <Segmented value={into} onChange={setInto} label={t("atlas.lint.mergeInto")} options={[{ id: "a", label: issue.primary_title }, { id: "b", label: issue.secondary_title ?? "" }]} className="atlas-lint-into" />
        <div className="atlas-lint-moves" data-preview="merge">
          <b>{t("atlas.lint.moves", { from: sourceTitle, to: targetTitle })}</b>
          {data ? (
            <ul>
              <li>{plural("atlas.lint.moveAliases", data.node.aliases.length + 1)}</li>
              <li>{plural("atlas.lint.moveLinks", data.backlinks.length + data.outgoing.length)}</li>
              <li>{plural("atlas.lint.moveSources", data.raws.length)}</li>
              <li>{t("atlas.lint.moveBody")}</li>
            </ul>
          ) : <span className="atlas-side-note">{t("common.loading")}</span>}
        </div>
      </div>
      <div className="atlas-lint-actions">
        <Button size="sm" variant="primary" disabled={busy || !source} onClick={() => void resolve(issue, { action: "merge", status: "resolved", target })} data-action="merge">{t("atlas.lint.merge")}</Button>
        <Button size="sm" variant="quiet" disabled={busy} onClick={() => void resolve(issue, { action: "dismiss", status: "dismissed" })} data-action="dismiss">{t("atlas.lint.different")}</Button>
      </div>
    </>
  );
}

function Orphan({ issue, resolve, busy, toast }: { issue: LintIssue; resolve: Resolve; busy: boolean; toast: (text: string) => void }) {
  const suggested = Array.isArray(issue.payload.suggested) ? (issue.payload.suggested as { slug: string; relation: string; why: string; title?: string }[]) : [];
  const remove = async () => {
    const yes = await confirmDialog({ title: t("atlas.lint.deleteTitle", { title: issue.primary_title }), body: t("atlas.lint.deleteBody"), action: t("atlas.lint.delete"), danger: true });
    if (!yes) return;
    try {
      await resolve(issue, { action: "delete", status: "resolved" });
    } catch (e) {
      toast(errorText(e));
    }
  };
  return (
    <>
      <div className="atlas-lint-line"><PageLink slug={issue.primary_slug} title={issue.primary_title} /><span className="atlas-lint-meta">{t("atlas.lint.noLinks")}</span></div>
      {suggested.length > 0 && <div className="atlas-lint-sidelabel">{t("atlas.lint.linkTo")}</div>}
      <ul className="atlas-lint-suggest">
        {suggested.map((s) => (
          <li key={s.slug}>
            <span className="atlas-lint-suggest-main">
              <span className={`atlas-rel rel-${s.relation}`}>{t(`atlas.rel.${s.relation}`)}</span>
              <PageLink slug={s.slug} title={s.title ?? s.slug} />
              <span className="atlas-lint-why">{s.why}</span>
            </span>
            <Button size="sm" variant="primary" disabled={busy} onClick={() => void resolve(issue, { action: "link", status: "resolved", target: s.slug, relation: s.relation, why: s.why })} data-action="link">{t("atlas.lint.link")}</Button>
          </li>
        ))}
      </ul>
      <div className="atlas-lint-actions">
        <Button size="sm" variant="danger" icon="trash" disabled={busy} onClick={() => void remove()} data-action="delete">{t("atlas.lint.delete")}</Button>
        <Button size="sm" variant="quiet" disabled={busy} onClick={() => void resolve(issue, { action: "dismiss", status: "dismissed" })} data-action="dismiss">{t("atlas.lint.dismiss")}</Button>
      </div>
    </>
  );
}

function Stale({ issue, resolve, busy }: { issue: LintIssue; resolve: Resolve; busy: boolean }) {
  const href = atlasPath("pages", issue.primary_slug);
  return (
    <>
      <div className="atlas-lint-line"><PageLink slug={issue.primary_slug} title={issue.primary_title} /></div>
      <blockquote className="atlas-lint-fact">{str(issue.payload, "fact")}</blockquote>
      <div className="atlas-lint-meta">{t("atlas.lint.asOf", { date: str(issue.payload, "as_of") })}{str(issue.payload, "reason") && ` · ${str(issue.payload, "reason")}`}</div>
      <div className="atlas-lint-actions">
        <Button size="sm" variant="primary" disabled={busy} onClick={() => void resolve(issue, { action: "confirm", status: "resolved" })} data-action="still-true">{t("atlas.lint.stillTrue")}</Button>
        <a className="btn small" href={href} onClick={(e) => go(e, href)} data-action="update"><Icon name="pen" size={16} />{t("atlas.lint.update")}</a>
        <Button size="sm" disabled={busy} onClick={() => void resolve(issue, { action: "archive", status: "resolved" })} data-action="archive">{t("atlas.lint.archive")}</Button>
        <Button size="sm" variant="quiet" disabled={busy} onClick={() => void resolve(issue, { action: "dismiss", status: "dismissed" })} data-action="dismiss">{t("atlas.lint.dismiss")}</Button>
      </div>
    </>
  );
}

const KIND_ICON = { conflict: "bolt", orphan: "unlink", duplicate: "copy", stale: "clock" } as const;

function Issue({ issue, resolve, busy, toast }: { issue: LintIssue; resolve: Resolve; busy: boolean; toast: (text: string) => void }) {
  return (
    <article className={`atlas-lint-card kind-${issue.kind}`} data-issue={issue.id} data-kind={issue.kind}>
      <header className="atlas-lint-head">
        <span className={`atlas-lint-badge kind-${issue.kind}`}><Icon name={KIND_ICON[issue.kind]} size={12} />{t(`atlas.lint.kind.${issue.kind}`)}</span>
        <span className="atlas-lint-found num">{t("atlas.lint.found", { when: relTime(issue.created_at) })}</span>
      </header>
      {issue.kind === "conflict" && <Conflict issue={issue} resolve={resolve} busy={busy} />}
      {issue.kind === "duplicate" && <Duplicate issue={issue} resolve={resolve} busy={busy} />}
      {issue.kind === "orphan" && <Orphan issue={issue} resolve={resolve} busy={busy} toast={toast} />}
      {issue.kind === "stale" && <Stale issue={issue} resolve={resolve} busy={busy} />}
    </article>
  );
}

type Serendipity = { items: { node: NodeRow; because: string; related: NodeLite }[] };

function SerendipityStrip() {
  const { data } = useQuery<Serendipity>("/api/atlas/serendipity?limit=2", { staleMs: 300000 });
  if (!data || data.items.length === 0) return null;
  return (
    <section className="atlas-seren" aria-label={t("atlas.lint.serendipity")}>
      <h2 className="atlas-seren-h"><Icon name="star" size={14} />{t("atlas.lint.serendipity")}</h2>
      <div className="atlas-seren-row">
        {data.items.map((item) => {
          const href = atlasPath("pages", item.node.slug);
          return (
            <a key={item.node.slug} className="atlas-seren-card" href={href} onClick={(e) => go(e, href)} data-slug={item.node.slug}>
              <b className="atlas-seren-title">{item.node.title}</b>
              <span className="atlas-seren-why">{item.because}</span>
              {item.related && <span className="atlas-seren-rel">{t("atlas.lint.relatedTo", { title: item.related.title })}</span>}
            </a>
          );
        })}
      </div>
    </section>
  );
}

/** The hygiene findings under the journal: what the passes left loose, with the check run by hand beside them. */
export function LintFindings({ toast }: { toast: (text: string) => void }) {
  const [kind, setKind] = useState<LintKind>("conflict");
  const [busy, setBusy] = useState<string | null>(null);
  const [running, setRunning] = useState(false);
  const { data, error, loading, refresh } = useQuery<LintAnswer>(LINT_KEY, { staleMs: 3000, pollMs: running ? 1500 : 60000 });
  const run = data?.run;
  // The pass runs on the host; the end comes as an event, and the read is polled meanwhile in case
  // the stream is down. A pass started elsewhere (the nightly one) is followed the same way.
  useEffect(() => {
    if (run?.running && !running) setRunning(true);
    if (running && run && !run.running && run.last_finished_at) setRunning(false);
  }, [running, run]);
  const items = (data?.items ?? []).filter((i) => i.kind === kind && i.status === "open");
  const resolve: Resolve = async (issue, body) => {
    setBusy(issue.id);
    try {
      await api.post(`/api/atlas/lint/${encodeURIComponent(issue.id)}/resolve`, body);
      invalidate("/api/atlas/lint");
      invalidate("/api/atlas/nodes");
      invalidate("/api/atlas/graph");
      invalidate(STATUS_KEY);
    } catch (e) {
      toast(errorText(e));
    } finally {
      setBusy(null);
    }
  };
  const start = async () => {
    try {
      await api.post("/api/atlas/lint/run", {});
      setRunning(true);
      void refresh();
    } catch (e) {
      toast(errorText(e));
    }
  };
  const going = running || !!run?.running;
  // The few drops still waiting on a question (only a future date for the calendar asks now) can be filed
  // from here too, with no answer: the date stays on its page and no event is made.
  const asking = useAtlasStatus().data?.counts.needs_you ?? 0;
  const fileAll = async () => {
    try {
      const done = await api.post<{ filed: number }>("/api/atlas/drops/file-all", {});
      toast(plural("atlas.drop.filedAll", done.filed));
      invalidateAll();
    } catch (e) {
      toast(errorText(e));
    }
  };
  const counts = data?.counts;
  const last = run?.last_finished_at ? t(run.last_trigger === "manual" ? "atlas.lint.lastManual" : "atlas.lint.lastNightly", { when: relTime(run.last_finished_at) }) : t("atlas.lint.neverRun");
  return (
    <section className="atlas-findings" data-part="findings">
      <div className="atlas-findings-head">
        <h2 className="atlas-src-group">{t("atlas.journal.findings")}</h2>
        <span className="atlas-findings-last">{last}</span>
        {asking > 0 && <Button size="sm" icon="check" onClick={() => void fileAll()} data-action="file-all">{t("atlas.drop.fileAll")}</Button>}
        <Button size="sm" icon="broom" busy={going} onClick={() => void start()} data-action="lint-run">{going ? t("atlas.lint.running") : t("atlas.lint.run")}</Button>
      </div>
      {going && (
        <div className="atlas-lint-progress" role="status" data-state="running">
          <span>{run && run.total ? t("atlas.lint.progress", { n: run.checked, total: run.total }) : t("atlas.lint.starting")}</span>
          <progress max={run?.total || 1} value={run?.total ? run.checked : undefined} aria-label={t("atlas.lint.running")} />
        </div>
      )}
      <SerendipityStrip />
      <Tabs variant="page" value={kind} onChange={(v) => setKind(v as LintKind)} label={t("atlas.lint.kinds")} className="atlas-lint-tabs"
        tabs={LINT_KINDS.map((k) => ({ id: k, label: t(`atlas.lint.tab.${k}`), count: counts ? counts[k] : undefined }))} />
      {error && !data && <EmptyState icon="alert" tone="bad" title={t("atlas.lint.error")} body={error} action={<Button onClick={() => void refresh()}>{t("common.retry")}</Button>} />}
      {!data && !error && loading && <RowSkeleton />}
      {data && items.length === 0 && <p className="atlas-day-quiet">{t(`atlas.lint.empty.${kind}`)}</p>}
      <div className="atlas-lint-list">
        {items.map((issue) => <Issue key={issue.id} issue={issue} resolve={resolve} busy={busy === issue.id} toast={toast} />)}
      </div>
    </section>
  );
}
