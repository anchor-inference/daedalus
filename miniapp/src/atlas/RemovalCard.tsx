// A removal waiting for the operator's one press: what goes, counted by kind and by source, why, the titles to
// untick, what else it touches, and the choice — archive (reversible) or delete for good — with cancel. The same
// card answers the assistant's proposal under its answer and the operator's own selection in Memory or Sources.
//
// The operator asked for exactly this: removal "at least with a manual approval — only so that it looks clear and
// is not one per note". So a set of forty pages is one card and one press, never forty questions.

import { useEffect, useRef, useState } from "react";
import { api } from "../api";
import { absDate, bytes, clock } from "../format";
import { DICT, plural, t } from "../i18n";
import { Icon } from "../icons";
import { invalidate, useQuery } from "../store";
import { errorText } from "../ui";
import { Button, Sheet } from "../ui/primitives";
import { byId, invalidateAll } from "./api";
import type { SessionDetail } from "../api";
import { StrikeCard, StrikeDone } from "./StrikeCard";
import type { Removal, RemovalPage, Strike } from "./types";

export const removalsKey = (session: string) => `/api/atlas/removals?session=${encodeURIComponent(session)}`;

/** "14 ссылок" for a kind the app knows the plural of; "Kind 14" for one only the vocabulary knows. */
function kindCount(kind: string, n: number): string {
  return DICT[`atlas.remove.kindn.${kind}`] ? plural(`atlas.remove.kindn.${kind}`, n) : `${byId("atlas.kind", kind, kind)} ${n}`;
}

function sourceCount(group: string, n: number): string {
  return plural(DICT[`atlas.remove.raw.${group}`] ? `atlas.remove.raw.${group}` : "atlas.remove.raw.other", n);
}

function byCount(counts: Record<string, number>): [string, number][] {
  return Object.entries(counts).filter(([, n]) => n > 0).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
}

function groupOf(page: RemovalPage): string {
  return page.role === "episode" ? "episode" : page.kind;
}

/** The headline and the line under it: "23 страницы · 31 исходник · 4,2 МБ", then the same counted by kind. */
export function removalSummary(r: Pick<Removal, "counts" | "raw_counts" | "bytes" | "pages" | "raws">, pages = r.pages.length, raws = r.raws.length): { head: string; kinds: string } {
  const head = [pages ? plural("atlas.remove.pages", pages) : "", raws ? plural("atlas.remove.sources", raws) : "", r.bytes > 0 ? bytes(r.bytes) : ""]
    .filter(Boolean).join(" · ");
  const kinds = [byCount(r.counts).map(([k, n]) => kindCount(k, n)).join(", "), byCount(r.raw_counts).map(([g, n]) => sourceCount(g, n)).join(", ")]
    .filter(Boolean).join(" · ");
  return { head, kinds };
}

export function RemovalCard({ removal, toast, phone, bare, onAnswered }: { removal: Removal; toast: (text: string) => void; phone?: boolean; bare?: boolean; onAnswered?: (r: Removal) => void }) {
  const [keep, setKeep] = useState<Set<string>>(new Set());
  const [keepRaws, setKeepRaws] = useState<Set<string>>(new Set());
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [answered, setAnswered] = useState<Removal | null>(null);
  const done = answered ?? (removal.status !== "pending" ? removal : null);
  if (done) return <RemovalDone removal={done} />;

  const pages = removal.pages.filter((p) => !keep.has(p.slug));
  const raws = removal.raws.filter((r) => !keepRaws.has(r.id));
  const counts: Record<string, number> = {};
  for (const p of pages) counts[groupOf(p)] = (counts[groupOf(p)] ?? 0) + 1;
  const rawCounts: Record<string, number> = {};
  for (const r of raws) rawCounts[r.group] = (rawCounts[r.group] ?? 0) + 1;
  const size = raws.reduce((sum, r) => sum + r.size, 0);
  const { head, kinds } = removalSummary({ counts, raw_counts: rawCounts, bytes: size, pages, raws });
  const mine = pages.filter((p) => p.mine).length;
  const nothing = pages.length === 0 && raws.length === 0;
  const groups = new Map<string, RemovalPage[]>();
  for (const p of removal.pages) groups.set(groupOf(p), [...(groups.get(groupOf(p)) ?? []), p]);
  const flip = (set: Set<string>, id: string, put: (next: Set<string>) => void) => {
    const next = new Set(set);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    put(next);
  };
  const press = async (action: "archive" | "delete" | "cancel") => {
    setBusy(action);
    try {
      const after = await api.post<Removal>(`/api/atlas/removals/${encodeURIComponent(removal.id)}/answer`, { action, keep: [...keep], keep_raws: [...keepRaws] });
      setAnswered(after);
      invalidateAll();
      if (removal.session_id) invalidate(removalsKey(removal.session_id));
      onAnswered?.(after);
    } catch (e) {
      toast(errorText(e));
    } finally {
      setBusy(null);
    }
  };
  const effects = removal.effects;
  const deleteFirst = removal.suggested === "delete";
  const archiveButton = (
    <Button key="archive" variant={deleteFirst ? "default" : "primary"} icon="archive" onClick={() => void press("archive")} busy={busy === "archive"}
      disabled={busy !== null || pages.length === 0} data-action="removal-archive">
      {deleteFirst ? t("atlas.remove.archiveInstead") : t("atlas.remove.do.archive")}
    </Button>
  );
  const deleteButton = (
    <Button key="delete" variant="danger" icon="trash" onClick={() => void press("delete")} busy={busy === "delete"} disabled={busy !== null || nothing}
      data-action="removal-delete">
      {t("atlas.remove.do.delete")}
    </Button>
  );
  return (
    <section className={`approval-card atlas-removal ${phone ? "phone" : ""} ${bare ? "bare" : ""}`} role="group" aria-label={t("atlas.remove.eyebrow")} data-removal={removal.id}
      data-state="pending">
      <div className="approval-eyebrow"><Icon name="trash" size={phone ? 20 : 16} />{t(removal.proposed_by === "assistant" ? "atlas.remove.eyebrow" : "atlas.remove.eyebrowOwn")}</div>
      <div className="approval-question num" data-part="removal-head">{nothing ? t("atlas.remove.nothing") : head}</div>
      {kinds && <div className="atlas-removal-kinds" data-part="removal-kinds">{kinds}</div>}
      {removal.proposed_by === "assistant" && removal.reason && <div className="approval-why atlas-removal-why">{removal.reason}</div>}
      {mine > 0 && <div className="atlas-removal-flag" data-part="removal-mine"><Icon name="pen" size={14} />{plural("atlas.remove.mine", mine)}</div>}
      <button type="button" className="atlas-removal-toggle" aria-expanded={open} onClick={() => setOpen((o) => !o)} data-action="removal-list">
        <span className={`atlas-chev ${open ? "" : "turned"}`}><Icon name="chevron" size={14} /></span>
        <span>{t("atlas.remove.list")}</span>
        <span className="num atlas-removal-n">{removal.pages.length + removal.raws.length}</span>
        {keep.size + keepRaws.size > 0 && <span className="atlas-removal-kept">{plural("atlas.remove.keeping", keep.size + keepRaws.size)}</span>}
      </button>
      {open && (
        <div className="atlas-removal-list" data-part="removal-list">
          <div className="atlas-removal-hint">{t("atlas.remove.keepHint")}</div>
          {[...groups.entries()].map(([group, items]) => (
            <div key={group} className="atlas-removal-group" data-group={group}>
              <div className="atlas-removal-gh">{group === "episode" ? t("atlas.remove.group.episode") : byId("atlas.kind", group, group)} <span className="num">{items.length}</span></div>
              {items.map((p) => (
                <label key={p.slug} className="atlas-removal-row" data-slug={p.slug}>
                  <input type="checkbox" checked={!keep.has(p.slug)} onChange={() => flip(keep, p.slug, setKeep)} />
                  <span className="atlas-removal-t">{p.title}</span>
                  {p.mine && <span className="atlas-removal-tag">{t("atlas.remove.mineTag")}</span>}
                  {p.sensitivity === "sensitive" && <Icon name="lock" size={12} />}
                  {p.when && <span className="atlas-removal-when num">{absDate(p.when)}</span>}
                </label>
              ))}
            </div>
          ))}
          {removal.raws.length > 0 && (
            <div className="atlas-removal-group" data-group="sources">
              <div className="atlas-removal-gh">{t("atlas.remove.sourcesList")} <span className="num">{removal.raws.length}</span></div>
              {removal.raws.map((r) => (
                <label key={r.id} className="atlas-removal-row" data-raw={r.id}>
                  <input type="checkbox" checked={!keepRaws.has(r.id)} onChange={() => flip(keepRaws, r.id, setKeepRaws)} />
                  <span className="atlas-removal-t">{sourceCount(r.group, 1).replace(/^1\s*/, "")} · {r.name}</span>
                  <span className="atlas-removal-when num">{bytes(r.size)}</span>
                </label>
              ))}
            </div>
          )}
        </div>
      )}
      {(effects.links_total > 0 || effects.episodes.length > 0 || effects.kept_sources > 0) && (
        <div className="atlas-removal-also" data-part="removal-also">
          <div className="atlas-removal-gh">{t("atlas.remove.also")}</div>
          {effects.links_total > 0 && (
            <div className="atlas-removal-effect"><Icon name="link" size={14} />
              <span>{plural("atlas.remove.links", effects.links_total)}{effects.links.length > 0 && <>: {effects.links.slice(0, 4).map((l) => l.title).join(", ")}{effects.links_total > 4 ? "…" : ""}</>}</span>
            </div>
          )}
          {effects.episodes.length > 0 && (
            <div className="atlas-removal-effect"><Icon name="calendar" size={14} /><span>{plural("atlas.remove.episodes", effects.episodes.length)}</span></div>
          )}
          {effects.kept_sources > 0 && (
            <div className="atlas-removal-effect"><Icon name="file" size={14} /><span>{plural("atlas.remove.kept", effects.kept_sources)}</span></div>
          )}
        </div>
      )}
      <div className="atlas-removal-choice">
        <span><b>{t("atlas.remove.choice.archive")}</b> {t("atlas.remove.choice.archiveSub")}</span>
        <span><b>{t("atlas.remove.choice.delete")}</b> {t("atlas.remove.choice.deleteSub")}</span>
      </div>
      {removal.expires_at && (
        <div className="atlas-removal-expires" data-part="removal-expires">
          <Icon name="clock" size={14} />
          <span>{t("atlas.remove.expires", { date: absDate(removal.expires_at), time: clock(removal.expires_at) })}</span>
        </div>
      )}
      <div className="approval-actions atlas-removal-actions">
        <Button variant="quiet" onClick={() => void press("cancel")} busy={busy === "cancel"} disabled={busy !== null} data-action="removal-cancel">{t("common.cancel")}</Button>
        <span className="grow" />
        {deleteFirst ? [archiveButton, deleteButton] : [deleteButton, archiveButton]}
      </div>
    </section>
  );
}

/** After the press: one line of what happened, kept in the conversation where the card stood. */
export function removalDoneText(removal: Removal): string {
  const result = removal.result ?? {};
  return removal.status === "cancelled" ? t("atlas.remove.done.cancelled")
    : removal.status === "expired" ? t("atlas.remove.done.expired")
    : result.action === "delete" ? t("atlas.remove.done.delete", { pages: plural("atlas.remove.pages", result.pages ?? 0), sources: plural("atlas.remove.sources", result.raws ?? 0) })
    : t("atlas.remove.done.archive", { pages: plural("atlas.remove.pages", result.pages ?? 0) });
}

function RemovalDone({ removal }: { removal: Removal }) {
  const result = removal.result ?? {};
  const text = removalDoneText(removal);
  return (
    <div className="atlas-removal-done" role="status" data-removal={removal.id} data-state={removal.status === "done" ? result.action ?? "done" : removal.status}>
      <Icon name={removal.status === "done" ? "check" : "close"} size={16} /><span>{text}</span>
    </div>
  );
}

/** Under the latest answer: the removals the assistant proposed in this conversation and the operator has not
 *  answered, each its own card. Kept in the database, so a restart or a reload shows the same card until it is
 *  answered or expires; one that ran out unanswered stays a week as its quiet line rather than vanishing, since a
 *  card that simply disappears reads as if it had been carried out. */
export function Removals({ sessionId, toast, phone }: { sessionId: string; toast: (text: string) => void; phone: boolean }) {
  const { data: session } = useQuery<SessionDetail>(`/api/sessions/${sessionId}?tail=6`, { pollMs: 8000, staleMs: 2000 });
  const busy = session?.status === "running";
  const { data } = useQuery<{ removals: Removal[]; strikes?: Strike[] }>(busy ? null : removalsKey(sessionId), { pollMs: 15000, staleMs: 2000 });
  // A card answered here stays as its one line until the conversation moves on, rather than vanishing under the press.
  const [answered, setAnswered] = useState<Removal[]>([]);
  const waiting = (data?.removals ?? []).filter((r) => !answered.some((a) => a.id === r.id));
  // A strike waits on the same card and route; it is its own card only in what it lists.
  const [struck, setStruck] = useState<Strike[]>([]);
  const strikes = (data?.strikes ?? []).filter((s) => !struck.some((a) => a.id === s.id));
  if (busy || (waiting.length === 0 && answered.length === 0 && strikes.length === 0 && struck.length === 0)) return null;
  return (
    <div className="atlas-removals">
      {answered.map((r) => <RemovalDone key={r.id} removal={r} />)}
      {waiting.map((r) => <RemovalCard key={r.id} removal={r} toast={toast} phone={phone} onAnswered={(after) => setAnswered((cur) => [...cur, after])} />)}
      {struck.map((s) => <StrikeDone key={s.id} strike={s} />)}
      {strikes.map((s) => <StrikeCard key={s.id} strike={s} toast={toast} phone={phone} onAnswered={(after) => setStruck((cur) => [...cur, after])} />)}
    </div>
  );
}

/** The operator's own set (pages picked in Memory, a source in Sources) on the same card, in a sheet. The set is
 *  proposed first, so what the card counts is what the host will remove. */
export function RemovalSheet({ slugs, raws, onClose, toast, phone }: { slugs: string[]; raws?: string[]; onClose: (done: boolean) => void; toast: (text: string) => void; phone: boolean }) {
  const [removal, setRemoval] = useState<Removal | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const asked = useRef(false);
  useEffect(() => {
    if (asked.current) return;
    asked.current = true;
    api.post<Removal>("/api/atlas/removals", { slugs, raws: raws ?? [], sources: (raws ?? []).length > 0, reason: t("atlas.remove.ownReason") })
      .then(setRemoval, (e: unknown) => setFailed(errorText(e)));
  }, [slugs, raws]);
  const close = () => {
    // A set proposed and left unanswered is cancelled, so no card of it waits anywhere.
    if (removal && removal.status === "pending") void api.post(`/api/atlas/removals/${encodeURIComponent(removal.id)}/answer`, { action: "cancel" }).catch(() => undefined);
    onClose(false);
  };
  return (
    <Sheet title={t("atlas.remove.sheet")} onClose={close} size="md" className="atlas-removal-sheet">
      {failed && <div className="atlas-side-note" role="alert">{failed}</div>}
      {!removal && !failed && <div className="empty">{t("common.loading")}</div>}
      {removal && <RemovalCard removal={removal} toast={toast} phone={phone} bare onAnswered={(after) => { toast(removalDoneText(after)); onClose(after.status === "done"); }} />}
    </Sheet>
  );
}
