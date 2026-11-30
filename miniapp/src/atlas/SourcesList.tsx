// Sources → All: every source the wiki keeps (the raw items: a message, a picture, a clip, a voice note, a file), what
// it is, where it came from, when, how big, which pages cite it and whether it was read. Filtered by kind and state,
// searched by name, address and text, and picked several at once to go on the same removal card the assistant's
// proposals use. Windowed, since an import of a few years leaves thousands of them.

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "../api";
import { absDate, bytes } from "../format";
import { DICT, plural, t } from "../i18n";
import { Icon, type IconName } from "../icons";
import { atlasPath } from "../router";
import { go, Page, PageHeader, useMedia } from "../shell";
import { errorText } from "../ui";
import { Button, EmptyState, RowSkeleton, Select } from "../ui/primitives";
import { WindowedRows } from "../virtual";
import { RemovalSheet } from "./RemovalCard";

type Source = {
  id: string; group: string; name: string; mime: string; size: number; at: string;
  origin: { kind: string; where: string }; state: "read" | "unread" | "waiting" | "set_aside";
  pages: { slug: string; title: string }[]; pages_total: number;
};
type SourcesPage = { items: Source[]; total: number; offset: number; groups: Record<string, number>; kept_out: Record<string, number> };

const GROUPS = ["message", "image", "link", "voice", "video", "document", "other"] as const;
const STATES = ["read", "unread", "waiting", "set_aside"] as const;
const PAGE = 200;
const ICONS: Record<string, IconName> = { message: "note", image: "image", link: "link", voice: "voice", video: "play", document: "file", other: "file" };

function groupWord(group: string, n: number): string {
  return plural(DICT[`atlas.remove.raw.${group}`] ? `atlas.remove.raw.${group}` : "atlas.remove.raw.other", n);
}

function originWord(origin: Source["origin"]): string {
  const where = origin.where ? ` · ${origin.where}` : "";
  const key = origin.kind === "telegram" ? "atlas.sources.telegram" : `atlas.srclist.from.${origin.kind}`;
  return DICT[key] ? t(key) + where : origin.kind + where;
}

export function SourcesList({ toast }: { toast: (text: string) => void }) {
  const phone = !useMedia("(min-width: 1024px)");
  const [query, setQuery] = useState("");
  const [typed, setTyped] = useState("");
  const [group, setGroup] = useState("");
  const [state, setState] = useState("");
  const [items, setItems] = useState<Source[]>([]);
  const [head, setHead] = useState<SourcesPage | null>(null);
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState<string | null>(null);
  const [picked, setPicked] = useState<Set<string> | null>(null);
  const [removing, setRemoving] = useState<string[] | null>(null);
  const asked = useRef(0);
  const host = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const timer = window.setTimeout(() => setQuery(typed.trim()), 250);
    return () => window.clearTimeout(timer);
  }, [typed]);

  const load = useCallback(async (offset: number) => {
    const ask = ++asked.current;
    setLoading(true);
    const params = new URLSearchParams({ q: query, group, state, offset: String(offset), limit: String(PAGE) });
    try {
      const found = await api.get<SourcesPage>(`/api/atlas/sources?${params}`);
      if (ask !== asked.current) return;
      setHead(found);
      setItems((cur) => (offset === 0 ? found.items : [...cur, ...found.items]));
      setFailed(null);
    } catch (e) {
      if (ask === asked.current) setFailed(errorText(e));
    } finally {
      if (ask === asked.current) setLoading(false);
    }
  }, [query, group, state]);

  useEffect(() => { void load(0); }, [load]);

  const keys = useMemo(() => items.map((s) => s.id), [items]);
  const pick = (id: string) => setPicked((cur) => {
    const next = new Set(cur ?? []);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    return next;
  });
  const keptOut = Object.values(head?.kept_out ?? {}).reduce((a, b) => a + b, 0);
  const all = Object.values(head?.groups ?? {}).reduce((a, b) => a + b, 0);
  const groupOptions = [{ id: "", label: t("atlas.srclist.allKinds", { n: all }) },
    ...GROUPS.filter((g) => (head?.groups[g] ?? 0) > 0 || g === group).map((g) => ({ id: g, label: groupWord(g, head?.groups[g] ?? 0) }))];
  const stateOptions = [{ id: "", label: t("atlas.srclist.anyState") }, ...STATES.map((s) => ({ id: s, label: t(`atlas.srclist.state.${s}`) }))];

  return (
    <>
      <PageHeader title={t("atlas.sources.all")} subtitle={t("atlas.srclist.subtitle")} />
      <Page width="list" className="atlas-page atlas-sources atlas-srclist" data-atlas-view="all">
        <div className="atlas-srclist-tools">
          <input className="field atlas-srclist-search" type="search" value={typed} onChange={(e) => setTyped(e.target.value)}
            placeholder={t("atlas.srclist.search")} aria-label={t("atlas.srclist.search")} data-part="sources-search" />
          <div className="atlas-srclist-filters">
            <Select value={group} label={t("atlas.srclist.kind")} onChange={(g) => setGroup(g)} options={groupOptions} />
            <Select value={state} label={t("atlas.srclist.stateLabel")} onChange={(s) => setState(s)} options={stateOptions} />
            <Button size="sm" variant={picked ? "primary" : "quiet"} icon="check" aria-pressed={!!picked} onClick={() => setPicked((p) => (p ? null : new Set()))}
              data-action="sources-pick">{t("atlas.remove.select")}</Button>
          </div>
          <div className="atlas-srclist-count num" data-part="sources-count">
            {head ? t("atlas.srclist.count", { shown: items.length, total: head.total }) : ""}
            {keptOut > 0 && <span className="atlas-srclist-kept" data-part="sources-kept-out"> · {plural("atlas.srclist.keptOut", keptOut)}</span>}
          </div>
        </div>
        {failed && <div className="atlas-side-note" role="alert">{failed} <button type="button" className="linkbtn" onClick={() => void load(0)}>{t("common.retry")}</button></div>}
        {loading && items.length === 0 && <RowSkeleton rows={8} lead="none" />}
        {!loading && head && items.length === 0 && (
          <EmptyState icon="file" title={query || group || state ? t("atlas.srclist.noMatch") : t("atlas.srclist.empty")} />
        )}
        <div ref={host} className="atlas-srclist-rows" role="list">
          <WindowedRows keys={keys} host={host} rowSelector=":scope > .atlas-srclist-row" estimate={58} overscan={800} render={(i) => {
            const s = items[i];
            const on = picked?.has(s.id) ?? false;
            const body = (
              <>
                {picked && <input type="checkbox" checked={on} onChange={() => pick(s.id)} aria-label={s.name} />}
                <span className="atlas-srclist-ico"><Icon name={ICONS[s.group] ?? "file"} size={16} /></span>
                <span className="atlas-srclist-main">
                  <span className="atlas-srclist-name truncate" title={s.name}>{s.name}</span>
                  <span className="atlas-srclist-meta">
                    <span>{originWord(s.origin)}</span>
                    {s.at && <span className="num">{absDate(s.at)}</span>}
                    {s.size > 0 && <span className="num">{bytes(s.size)}</span>}
                    {s.pages.length > 0 ? (
                      <span className="atlas-srclist-pages">
                        {s.pages.map((p) => {
                          const href = atlasPath("pages", p.slug);
                          return picked ? <span key={p.slug} className="truncate">{p.title}</span>
                            : <a key={p.slug} className="truncate" href={href} onClick={(e) => go(e, href)}>{p.title}</a>;
                        })}
                        {s.pages_total > s.pages.length && <span className="num">+{s.pages_total - s.pages.length}</span>}
                      </span>
                    ) : <span>{t("atlas.srclist.noPages")}</span>}
                  </span>
                </span>
                <span className={`atlas-srclist-state ${s.state}`} data-state={s.state}>{t(`atlas.srclist.state.${s.state}`)}</span>
              </>
            );
            return picked
              ? <label key={s.id} className={`atlas-srclist-row picking ${on ? "on" : ""}`} data-raw={s.id} role="listitem">{body}</label>
              : <div key={s.id} className="atlas-srclist-row" data-raw={s.id} role="listitem">{body}</div>;
          }} />
        </div>
        {head && head.total > items.length && (
          <div className="atlas-more">
            <Button size="sm" busy={loading} onClick={() => void load(items.length)} data-action="sources-more">{t("atlas.wiki.more", { n: head.total - items.length })}</Button>
          </div>
        )}
        {picked && (
          <div className="atlas-pick-bar" data-part="pick-bar">
            <span className="num">{plural("atlas.remove.selected", picked.size)}</span>
            <span className="grow" />
            <Button size="sm" variant="quiet" onClick={() => setPicked(null)}>{t("common.cancel")}</Button>
            <Button size="sm" variant="danger" icon="trash" disabled={picked.size === 0} onClick={() => setRemoving([...picked])} data-action="sources-remove">
              {t("atlas.remove.remove")}
            </Button>
          </div>
        )}
        {removing && <RemovalSheet slugs={[]} raws={removing} phone={phone} toast={toast} onClose={(done) => {
          setRemoving(null);
          if (done) {
            setPicked(null);
            void load(0);
          }
        }} />}
      </Page>
    </>
  );
}
