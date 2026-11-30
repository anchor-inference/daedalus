// A strike waiting for the operator's one press: the words the assistant wants out of several pages, and for each
// page the line as it reads now and as it would read after. The removal's card frame and its answer route, so a
// mention struck from eleven pages is one card and one press, as a set of pages removed is — and no page is
// archived to lose a line.

import { useState } from "react";
import { api } from "../api";
import { plural, t } from "../i18n";
import { Icon } from "../icons";
import { invalidate } from "../store";
import { errorText } from "../ui";
import { Button } from "../ui/primitives";
import { invalidateAll } from "./api";
import { removalsKey } from "./RemovalCard";
import type { Strike } from "./types";

export function strikeDoneText(strike: Strike): string {
  const result = strike.result ?? {};
  return strike.status === "cancelled" ? t("atlas.strike.done.cancelled")
    : strike.status === "expired" ? t("atlas.remove.done.expired")
    : t("atlas.strike.done", { pages: plural("atlas.strike.fromPages", result.pages ?? 0) });
}

export function StrikeDone({ strike }: { strike: Strike }) {
  return (
    <div className="atlas-removal-done" role="status" data-strike={strike.id} data-state={strike.status}>
      <Icon name={strike.status === "done" ? "check" : "close"} size={16} /><span>{strikeDoneText(strike)}</span>
    </div>
  );
}

export function StrikeCard({ strike, toast, phone, onAnswered }: { strike: Strike; toast: (text: string) => void; phone?: boolean; onAnswered?: (s: Strike) => void }) {
  const [keep, setKeep] = useState<Set<string>>(new Set());
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [answered, setAnswered] = useState<Strike | null>(null);
  const done = answered ?? (strike.status !== "pending" ? strike : null);
  if (done) return <StrikeDone strike={done} />;
  const pages = strike.pages.filter((p) => !keep.has(p.slug));
  const press = async (action: "strike" | "cancel") => {
    setBusy(action);
    try {
      const after = await api.post<Strike>(`/api/atlas/removals/${encodeURIComponent(strike.id)}/answer`, { action, keep: [...keep] });
      setAnswered(after);
      invalidateAll();
      if (strike.session_id) invalidate(removalsKey(strike.session_id));
      onAnswered?.(after);
    } catch (e) {
      toast(errorText(e));
    } finally {
      setBusy(null);
    }
  };
  const flip = (slug: string) => {
    const next = new Set(keep);
    if (next.has(slug)) next.delete(slug);
    else next.add(slug);
    setKeep(next);
  };
  return (
    <section className={`approval-card atlas-removal atlas-strike ${phone ? "phone" : ""}`} role="group" aria-label={t("atlas.strike.eyebrow")} data-strike={strike.id}
      data-state="pending">
      <div className="approval-eyebrow"><Icon name="pen" size={phone ? 20 : 16} />{t("atlas.strike.eyebrow")}</div>
      <div className="approval-question" data-part="strike-head">{t("atlas.strike.head", { what: strike.what, pages: plural("atlas.strike.fromPages", pages.length) })}</div>
      <div className="atlas-removal-kinds">
        {t("atlas.strike.sub")}{strike.messages > 0 ? ` ${plural("atlas.strike.messages", strike.messages)}` : ""}
      </div>
      <button type="button" className="atlas-removal-toggle" aria-expanded={open} onClick={() => setOpen((o) => !o)} data-action="strike-list">
        <span className={`atlas-chev ${open ? "" : "turned"}`}><Icon name="chevron" size={14} /></span>
        <span>{t("atlas.strike.list")}</span>
        <span className="num atlas-removal-n">{strike.pages.length}</span>
        {keep.size > 0 && <span className="atlas-removal-kept">{plural("atlas.remove.keeping", keep.size)}</span>}
      </button>
      {open && (
        <div className="atlas-removal-list" data-part="strike-list">
          <div className="atlas-removal-hint">{t("atlas.strike.keepHint")}</div>
          {strike.pages.map((p) => (
            <div key={p.slug} className="atlas-strike-page" data-slug={p.slug}>
              <label className="atlas-removal-row">
                <input type="checkbox" checked={!keep.has(p.slug)} onChange={() => flip(p.slug)} />
                <span className="atlas-removal-t">{p.title}</span>
              </label>
              {p.before.slice(0, 2).map((line, i) => (
                <div key={i} className="atlas-strike-diff">
                  <div className="atlas-strike-before" aria-label={t("atlas.strike.before")}>{line}</div>
                  <div className="atlas-strike-after" aria-label={t("atlas.strike.after")}>{p.after[i] || t("atlas.strike.lineGone")}</div>
                </div>
              ))}
              {p.before.length === 0 && p.raws.length > 0 && <div className="atlas-strike-after">{t("atlas.strike.onlyMessage")}</div>}
            </div>
          ))}
        </div>
      )}
      <div className="approval-actions atlas-removal-actions">
        <Button variant="quiet" onClick={() => void press("cancel")} busy={busy === "cancel"} disabled={busy !== null} data-action="strike-cancel">{t("common.cancel")}</Button>
        <span className="grow" />
        <Button variant="primary" icon="pen" onClick={() => void press("strike")} busy={busy === "strike"} disabled={busy !== null || pages.length === 0} data-action="strike-do">
          {t("atlas.strike.do")}
        </Button>
      </div>
    </section>
  );
}
