// The wiki: the tree of pages (by cluster or by kind, with a filter), the three vault files, and a
// page — its Markdown with `[[wikilinks]]` as links that preview on hover, its frontmatter as fields
// that can be changed, the raw sources beside it, the edges in and out each with its why, the
// history as diffs with Undo, an editor for the Markdown itself, and delete.
//
// A desktop draws the tree, the page and its side together; a phone draws the tree as the page's
// list and the page as a detail with its side under the text, since three columns do not fit 390 px.

import { useEffect, useMemo, useRef, useState } from "react";
import { api } from "../api";
import { MarkdownView } from "../calendar/BlockView";
import { WindowedRows } from "../virtual";
import { relTime, relTimeLong, fullTime, absDate } from "../format";
import { plural, t } from "../i18n";
import { Icon } from "../icons";
import { atlasPath, navigate } from "../router";
import { go, Page as PageBody, PageHeader, useMedia } from "../shell";
import { invalidate, useQuery } from "../store";
import { errorText } from "../ui";
import { Button, EmptyState, IconButton, RowSkeleton, Segmented, Select, confirmDialog } from "../ui/primitives";
import { byId, clusterColour, foldTitle, LINKS_KEY, nodeKey, nodesKey, resolveWikilinks, revisionsKey, STATUS_KEY, useAtlasStatus, useLinks } from "./api";
import { RawList } from "./raws";
import { RemovalSheet } from "./RemovalCard";
import { KINDS, type AtlasNode, type Cluster, type Edge, type Kind, type NodeDetail, type NodeLite, type NodePreview, type NodeRow, type Page, type Revision, type Sensitivity, type Unread, type VaultFile } from "./types";

const FILES = ["index.md", "log.md", "schema.md"] as const;

/** Pages grouped for the tree: by cluster (in the clusters' order, pages without one last) or by kind. */
export function groupPages(pages: NodeRow[], by: "cluster" | "kind", clusters: Cluster[]): { id: string; label: string; colour: string | null; pages: NodeRow[] }[] {
  if (by === "kind") {
    return KINDS.map((k) => ({ id: k, label: t(`atlas.kind.${k}`), colour: null, pages: pages.filter((p) => p.kind === k) })).filter((g) => g.pages.length);
  }
  const groups = clusters.map((c) => ({ id: c.id, label: c.name, colour: clusterColour(c), pages: pages.filter((p) => p.cluster_id === c.id) }));
  const loose = pages.filter((p) => !p.cluster_id || !clusters.some((c) => c.id === p.cluster_id));
  return [...groups, { id: "none", label: t("atlas.wiki.noCluster"), colour: null, pages: loose }].filter((g) => g.pages.length);
}

function Tree({ slug, file, cluster, toast }: { slug: string | null; file: string | null; cluster: string | null; toast: (text: string) => void }) {
  const [by, setBy] = useState<"cluster" | "kind">("cluster");
  const [filter, setFilter] = useState("");
  const [closed, setClosed] = useState<Set<string>>(new Set());
  const [limit, setLimit] = useState(500);
  // Archived pages are out of the tree, the search and the graph; this shows them, and only them.
  const [archived, setArchived] = useState(false);
  // Picking pages to remove as one set: a box per row, a bar with the count, and the removal card in a sheet.
  const [picked, setPicked] = useState<Set<string> | null>(null);
  const [removing, setRemoving] = useState<string[] | null>(null);
  const phone = useMedia("(max-width: 1023px)");
  const { data: status } = useAtlasStatus();
  const key = nodesKey({ sort: "title", limit, cluster, archived });
  const { data, error, loading, refresh } = useQuery<Page<NodeRow>>(key, { staleMs: 10000 });
  const words = foldTitle(filter);
  const pages = (data?.items ?? []).filter((p) => !words || foldTitle(p.title).includes(words) || p.aliases.some((a) => foldTitle(a).includes(words)));
  const groups = groupPages(pages, by, status?.clusters ?? []);
  const toggle = (id: string) => setClosed((cur) => {
    const next = new Set(cur);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    return next;
  });
  const pick = (id: string) => setPicked((cur) => {
    const next = new Set(cur ?? []);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    return next;
  });
  return (
    <div className="atlas-tree" aria-label={t("atlas.wiki.tree")}>
      <div className="atlas-tree-tools">
        <input className="field atlas-tree-filter" type="search" value={filter} onChange={(e) => setFilter(e.target.value)} placeholder={t("atlas.wiki.filter")} aria-label={t("atlas.wiki.filter")} />
        <div className="atlas-tree-row">
          <Segmented value={by} onChange={setBy} label={t("atlas.wiki.group")} options={[{ id: "cluster", label: t("atlas.wiki.byCluster") }, { id: "kind", label: t("atlas.wiki.byKind") }]} />
          <Button size="sm" variant={archived ? "primary" : "quiet"} icon="archive" aria-pressed={archived} onClick={() => setArchived((a) => !a)} data-action="wiki-archived">{t("atlas.wiki.archived")}</Button>
          <Button size="sm" variant={picked ? "primary" : "quiet"} icon="check" aria-pressed={!!picked} onClick={() => setPicked((p) => p ? null : new Set())} data-action="wiki-pick">{t("atlas.remove.select")}</Button>
        </div>
      </div>
      {cluster && (
        <a className="atlas-tree-lens" href={atlasPath("pages")} onClick={(e) => go(e, atlasPath("pages"))}>
          <Icon name="close" size={14} /><span className="truncate">{status?.clusters.find((c) => c.id === cluster)?.name ?? cluster}</span>
        </a>
      )}
      <div className="atlas-tree-sec">{t("atlas.wiki.files")}</div>
      {FILES.map((name) => {
        const href = atlasPath("pages", null, { file: name });
        return (
          <a key={name} className={`atlas-tree-row file ${file === name ? "on" : ""}`} href={href} onClick={(e) => go(e, href)} data-file={name}>
            <Icon name={name === "schema.md" ? "sliders" : name === "log.md" ? "list" : "note"} size={14} /><span className="atlas-tree-t mono">{name}</span>
          </a>
        );
      })}
      {error && !data && <div className="atlas-side-note" role="alert">{error} <button type="button" className="linkbtn" onClick={() => void refresh()}>{t("common.retry")}</button></div>}
      {loading && <RowSkeleton rows={8} lead="none" />}
      {data && pages.length === 0 && <div className="atlas-side-note">{t("atlas.wiki.noMatch")}</div>}
      {groups.map((g) => (
        <section key={g.id} className="atlas-tree-group" data-group={g.id}>
          <button type="button" className="atlas-tree-sec atlas-tree-head" onClick={() => toggle(g.id)} aria-expanded={!closed.has(g.id)}>
            <span className={`atlas-chev ${closed.has(g.id) ? "turned" : ""}`}><Icon name="chevron" size={14} /></span>
            {g.colour && <span className="atlas-swatch" style={{ background: g.colour }} aria-hidden />}
            <span className="atlas-tree-head-t">{g.label}</span>
            <span className="num">{g.pages.length}</span>
          </button>
          {!closed.has(g.id) && <TreeRows pages={g.pages} slug={slug} picked={picked} pick={pick} />}
        </section>
      ))}
      {data && data.total > data.items.length && <div className="atlas-more"><Button size="sm" onClick={() => setLimit((l) => l + 500)}>{t("atlas.wiki.more", { n: data.total - data.items.length })}</Button></div>}
      {picked && (
        <div className="atlas-pick-bar" data-part="pick-bar">
          <span className="num">{plural("atlas.remove.selected", picked.size)}</span>
          <span className="grow" />
          <Button size="sm" variant="quiet" onClick={() => setPicked(null)}>{t("common.cancel")}</Button>
          <Button size="sm" variant="danger" icon="trash" disabled={picked.size === 0} onClick={() => setRemoving([...picked])} data-action="wiki-remove">{t("atlas.remove.remove")}</Button>
        </div>
      )}
      {removing && <RemovalSheet slugs={removing} phone={phone} toast={toast} onClose={(done) => {
        setRemoving(null);
        if (done) {
          setPicked(null);
          invalidate(key);
        }
      }} />}
    </div>
  );
}

/** A group's pages, windowed: a vault of thousands keeps a screenful of rows in the page, the rest
 *  stand in as spacers of their measured height (the sidebar's chat list does the same). */
function TreeRows({ pages, slug, picked, pick }: { pages: NodeRow[]; slug: string | null; picked: Set<string> | null; pick: (slug: string) => void }) {
  const host = useRef<HTMLDivElement>(null);
  const keys = useMemo(() => pages.map((p) => p.slug), [pages]);
  return (
    <div ref={host} className="atlas-tree-rows">
      <WindowedRows keys={keys} host={host} rowSelector=":scope > .atlas-tree-row" estimate={46} pin={slug ? keys.indexOf(slug) : -1} render={(i) => {
        const p = pages[i];
        const href = atlasPath("pages", p.slug);
        if (picked) {
          return (
            <label key={p.slug} className={`atlas-tree-row picking ${picked.has(p.slug) ? "on" : ""}`} data-slug={p.slug} title={p.title}>
              <input type="checkbox" checked={picked.has(p.slug)} onChange={() => pick(p.slug)} aria-label={p.title} />
              <span className="atlas-tree-t">{p.title}</span>
            </label>
          );
        }
        return (
          <a key={p.slug} className={`atlas-tree-row ${slug === p.slug ? "on" : ""}`} href={href} onClick={(e) => go(e, href)} data-slug={p.slug} title={p.title} aria-current={slug === p.slug ? "page" : undefined}>
            <span className="atlas-tree-t">{p.title}</span>
            {p.sensitivity === "sensitive" && <span className="atlas-sens-mark" aria-label={t("atlas.sens.sensitive")}><Icon name="lock" size={12} /></span>}
          </a>
        );
      }} />
    </div>
  );
}

/** The preview card of a wikilink: the page's kind, title and first lines, read once per slug. It opens
 *  on a mouse's hover, on the keyboard's focus (Tab onto the link) and on a finger's first tap, whose
 *  second tap on the same link follows it — a touch screen has no hover, and a link that navigated on
 *  the first tap would never show what it is. */
const previews = new Map<string, Promise<NodePreview>>();
export type PreviewAt = { slug: string; x: number; y: number };
export function usePreview(): [PreviewAt | null, (e: React.MouseEvent | React.FocusEvent) => void, () => void, { onFocus: (e: React.FocusEvent) => void; onBlur: () => void; onPointerDown: (e: React.PointerEvent) => void; tapped: (e: React.MouseEvent) => boolean }] {
  const [at, setAt] = useState<PreviewAt | null>(null);
  const timer = useRef<number | undefined>(undefined);
  const touch = useRef(false);
  const shownFor = useRef<string | null>(null);
  const linkOf = (target: EventTarget) => (target as Element).closest?.("a[href^='/app/atlas/memory/pages/']") as HTMLAnchorElement | null;
  const place = (link: HTMLAnchorElement): PreviewAt => {
    const slug = decodeURIComponent(link.getAttribute("href")!.slice("/app/atlas/memory/pages/".length).split("?")[0]);
    const box = link.getBoundingClientRect();
    return { slug, x: Math.min(box.left, window.innerWidth - 336), y: box.bottom + 6 };
  };
  const over = (e: React.MouseEvent | React.FocusEvent) => {
    if (touch.current) return;
    const link = linkOf(e.target);
    window.clearTimeout(timer.current);
    if (!link) return;
    timer.current = window.setTimeout(() => setAt(place(link)), 250);
  };
  const out = () => {
    // A finger's tap is followed by emulated mouse leaves; they must not close the card it opened.
    if (touch.current) return;
    window.clearTimeout(timer.current);
    shownFor.current = null;
    setAt(null);
  };
  const keys = {
    onFocus: (e: React.FocusEvent) => {
      const link = linkOf(e.target);
      if (link) setAt(place(link));
    },
    onBlur: () => setAt(null),
    onPointerDown: (e: React.PointerEvent) => {
      touch.current = e.pointerType === "touch";
    },
    /** True when this click is a finger's first tap on a link: the card opens and the click stops there. */
    tapped: (e: React.MouseEvent) => {
      const link = linkOf(e.target);
      if (!link || !touch.current) return false;
      const href = link.getAttribute("href");
      if (shownFor.current === href) return false;
      shownFor.current = href;
      setAt(place(link));
      return true;
    },
  };
  return [at, over, out, keys];
}

export function PreviewCard({ at }: { at: { slug: string; x: number; y: number } }) {
  const [card, setCard] = useState<NodePreview | null>(null);
  useEffect(() => {
    let alive = true;
    let found = previews.get(at.slug);
    if (!found) {
      found = api.get<NodePreview>(`${nodeKey(at.slug)}/preview`);
      previews.set(at.slug, found);
      found.catch(() => previews.delete(at.slug));
    }
    found.then((c) => alive && setCard(c), () => undefined);
    return () => {
      alive = false;
    };
  }, [at.slug]);
  if (!card) return null;
  return (
    <div className="atlas-preview" role="tooltip" style={{ left: Math.max(8, at.x), top: at.y }}>
      <div className="atlas-preview-head"><span className="atlas-kind-chip" data-kind={card.kind}>{t(`atlas.kind.${card.kind}`)}</span><span className="num">{relTime(card.updated_at)}</span></div>
      <b className="atlas-preview-title">{card.title}</b>
      <p className="atlas-preview-text">{card.excerpt || card.summary}</p>
    </div>
  );
}

/** Markdown with resolved wikilinks; a link to a page goes through the router and previews on hover. */
function WikiMarkdown({ body }: { body: string }) {
  const { index } = useLinks();
  const text = useMemo(() => resolveWikilinks(body, index), [body, index]);
  const [at, over, out, keys] = usePreview();
  return (
    <div className="atlas-md" onMouseOver={over} onMouseLeave={out} onFocus={keys.onFocus} onBlur={keys.onBlur} onPointerDown={keys.onPointerDown} onClick={(e) => {
      const link = (e.target as Element).closest?.("a[href^='/app/atlas/']") as HTMLAnchorElement | null;
      if (!link || e.metaKey || e.ctrlKey || e.shiftKey) return;
      e.preventDefault();
      e.stopPropagation();
      if (keys.tapped(e)) return;
      out();
      navigate(link.getAttribute("href")!);
    }}>
      <MarkdownView text={text} />
      {at && <PreviewCard at={at} />}
    </div>
  );
}

const SENSITIVITIES: Sensitivity[] = ["normal", "private", "sensitive"];

function Fields({ node, clusters, onPatch }: { node: AtlasNode; clusters: Cluster[]; onPatch: (fields: Partial<AtlasNode>) => Promise<void> }) {
  const [aliases, setAliases] = useState(node.aliases.join(", "));
  useEffect(() => setAliases(node.aliases.join(", ")), [node.aliases]);
  const saveAliases = () => {
    const next = aliases.split(",").map((a) => a.trim()).filter(Boolean);
    if (next.join("\n") !== node.aliases.join("\n")) void onPatch({ aliases: next });
  };
  return (
    <dl className="atlas-fields" aria-label={t("atlas.page.fields")}>
      <div className="atlas-field"><dt>{t("atlas.field.kind")}</dt><dd>
        <Select value={node.kind} label={t("atlas.field.kind")} onChange={(kind) => void onPatch({ kind })} options={KINDS.map((k) => ({ id: k, label: t(`atlas.kind.${k}`) }))} />
      </dd></div>
      <div className="atlas-field"><dt>{t("atlas.field.cluster")}</dt><dd>
        <Select value={node.cluster_id ?? "none"} label={t("atlas.field.cluster")} onChange={(id) => void onPatch({ cluster_id: id === "none" ? null : id })}
          options={[{ id: "none", label: t("atlas.wiki.noCluster") }, ...clusters.map((c) => ({ id: c.id, label: c.name }))]} />
      </dd></div>
      <div className="atlas-field wide"><dt>{t("atlas.field.sensitivity")}</dt><dd>
        <Select value={node.sensitivity} label={t("atlas.field.sensitivity")} onChange={(sensitivity) => void onPatch({ sensitivity })} options={SENSITIVITIES.map((s) => ({ id: s, label: t(`atlas.sens.${s}`) }))} />
      </dd></div>
      <div className="atlas-field wide"><dt>{t("atlas.field.aliases")}</dt><dd>
        <input className="field" value={aliases} onChange={(e) => setAliases(e.target.value)} onBlur={saveAliases} onKeyDown={(e) => e.key === "Enter" && saveAliases()} placeholder={t("atlas.field.aliasesHint")} aria-label={t("atlas.field.aliases")} />
      </dd></div>
      <div className="atlas-field"><dt>{t("atlas.field.confidence")}</dt><dd className="num">{Math.round(node.confidence * 100)}%</dd></div>
      <div className="atlas-field"><dt>{t("atlas.field.version")}</dt><dd className="num">v{node.version}</dd></div>
      <div className="atlas-field"><dt>{t("atlas.field.created")}</dt><dd title={fullTime(node.created_at)}>{absDate(node.created_at)}</dd></div>
      <div className="atlas-field"><dt>{t("atlas.field.updated")}</dt><dd title={fullTime(node.updated_at)}>{relTimeLong(node.updated_at)}</dd></div>
    </dl>
  );
}

function EdgeList({ title, edges, side, names }: { title: string; edges: Edge[]; side: "from" | "to"; names: Map<string, NodeLite> }) {
  if (!edges.length) return null;
  return (
    <section className="atlas-side-sec">
      <h3 className="atlas-side-h">{title}<span className="num">{edges.length}</span></h3>
      <ul className="atlas-edges">
        {edges.map((e) => {
          const other = side === "from" ? e.from_slug : e.to_slug;
          const href = atlasPath("pages", other);
          return (
            <li key={e.id} className="atlas-edge" data-relation={e.relation}>
              <a href={href} onClick={(ev) => go(ev, href)} className="atlas-edge-t">{names.get(other)?.title ?? other}</a>
              <span className="atlas-edge-rel">{t(`atlas.rel.${e.relation}`)}</span>
              <span className="atlas-edge-why">{e.why}</span>
            </li>
          );
        })}
      </ul>
    </section>
  );
}

/** One revision's unified diff, drawn line by line in the added and removed colours. */
export function diffLines(diff: string): { kind: "add" | "del" | "hunk" | "ctx"; text: string }[] {
  return diff.split("\n").filter((l) => !l.startsWith("+++") && !l.startsWith("---") && l !== "").map((l) => ({
    kind: l.startsWith("@@") ? "hunk" : l.startsWith("+") ? "add" : l.startsWith("-") ? "del" : "ctx",
    text: l.startsWith("@@") ? l : l.slice(1),
  }));
}

function History({ slug, onUndo }: { slug: string; onUndo: (revision: Revision) => void }) {
  const { data, error } = useQuery<{ items: Revision[]; total: number }>(revisionsKey(slug), { staleMs: 5000 });
  const [open, setOpen] = useState<string | null>(null);
  if (error && !data) return <div className="atlas-side-note">{error}</div>;
  if (!data) return <RowSkeleton rows={3} lead="none" />;
  if (!data.items.length) return <div className="atlas-side-note">{t("atlas.history.none")}</div>;
  return (
    <ol className="atlas-history">
      {data.items.map((r) => (
        <li key={r.id} className="atlas-rev" data-version={r.version}>
          <div className="atlas-rev-head">
            <button type="button" className="atlas-rev-toggle" onClick={() => setOpen(open === r.id ? null : r.id)} aria-expanded={open === r.id}>
              <span className={`atlas-chev ${open === r.id ? "" : "turned"}`}><Icon name="chevron" size={14} /></span>
              <span className="num">v{r.version}</span>
              <span className="atlas-rev-reason">{r.reason}</span>
            </button>
            <span className="atlas-rev-meta">{t(`atlas.actor.${r.actor}`)} · {relTime(r.created_at)}</span>
            <Button size="sm" variant="quiet" icon="undo" onClick={() => onUndo(r)} data-action="rev-undo">{t("atlas.history.undo")}</Button>
          </div>
          {open === r.id && (
            <pre className="atlas-diff" aria-label={t("atlas.history.diff")}>
              {diffLines(r.diff_unified).map((l, i) => <span key={i} className={`dl dl-${l.kind}`}>{l.kind === "add" ? "+ " : l.kind === "del" ? "− " : l.kind === "hunk" ? "" : "  "}{l.text}{"\n"}</span>)}
            </pre>
          )}
        </li>
      ))}
    </ol>
  );
}

function PageView({ slug, wide, toast }: { slug: string; wide: boolean; toast: (text: string) => void }) {
  const { index: links } = useLinks();
  const { data, error, errorStatus, loading, refresh } = useQuery<NodeDetail>(nodeKey(slug), { staleMs: 3000 });
  const { data: status } = useAtlasStatus();
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState({ title: "", body: "" });
  const [busy, setBusy] = useState(false);
  const [tab, setTab] = useState<"links" | "sources" | "history">("links");
  const [lookingUp, setLookingUp] = useState(false);
  const [lookedUp, setLookedUp] = useState<string | null>(null);
  const [removingRaws, setRemovingRaws] = useState<string[] | null>(null);
  useEffect(() => setEditing(false), [slug]);
  const changed = () => {
    invalidate(nodeKey(slug));
    invalidate(revisionsKey(slug));
    invalidate("/api/atlas/nodes?");
    invalidate(LINKS_KEY);
    invalidate(STATUS_KEY);
  };
  const patch = async (fields: Record<string, unknown>) => {
    if (!data) return;
    setBusy(true);
    try {
      await api.patch(nodeKey(slug), { ...fields, expected_version: data.node.version });
      changed();
    } catch (e) {
      toast(errorText(e));
      changed();
    } finally {
      setBusy(false);
    }
  };
  // Absent is said in words with the address it was looked for at; the host's "Atlas node not found: <slug>"
  // stood there in English. Any other failure is not "no such page": it says so, with the reason and a retry.
  if (error && !data && errorStatus === 404) return <EmptyState icon="search" title={t("atlas.page.missing")} body={t("atlas.page.missingBody", { slug })} />;
  if (error && !data) return <EmptyState icon="alert" tone="bad" title={t("atlas.page.failed")} body={error} action={<Button onClick={() => void refresh()}>{t("common.retry")}</Button>} />;
  if (loading || !data) return <RowSkeleton rows={8} lead="none" />;
  const node = data.node;
  const cluster = data.cluster;
  const names = new Map(data.neighbours.map((n) => [n.slug, n]));
  const remove = async () => {
    if (!(await confirmDialog({ title: t("atlas.page.deleteTitle", { title: node.title }), body: t("atlas.page.deleteBody"), action: t("common.delete"), danger: true }))) return;
    try {
      await api.delete(nodeKey(slug));
      changed();
      navigate(atlasPath("pages"));
    } catch (e) {
      toast(errorText(e));
    }
  };
  const undo = async (revision: Revision | null) => {
    try {
      await api.post(`${nodeKey(slug)}/undo`, { revision_id: revision?.id ?? null });
      changed();
      toast(t("atlas.history.undone"));
    } catch (e) {
      toast(errorText(e));
    }
  };
  const unread = node.frontmatter?.unread as Unread | undefined;
  const archived = !!node.frontmatter?.archived;
  // Filed in doubt: the wiki decided by itself and keeps why it is unsure, for its settle pass; the page
  // says so quietly, with the question it chose not to ask.
  const doubt = node.frontmatter?.settled === false ? (node.frontmatter?.doubt as { question?: string } | undefined) ?? {} : null;
  const readAgain = async () => {
    if (!unread?.drop) return;
    try {
      await api.post(`/api/atlas/drops/${encodeURIComponent(unread.drop)}/read-again`, {});
      toast(t("atlas.unread.queued"));
    } catch (e) {
      toast(errorText(e));
    }
  };
  // A page with an address in it can have that address read and the page filled in from it: what a link saved before
  // the lookups became ("a link to a profile"). The page changing is the answer; a page with nothing readable says so.
  const hasLink = /https?:\/\//.test(node.body_md);
  const lookUp = async () => {
    setLookingUp(true);
    try {
      const r = await api.post<{ patched: boolean; looked_up: { status: string }[] }>(`${nodeKey(slug)}/enrich`, {});
      setLookedUp(r.patched ? null : t("atlas.page.lookUpNothing"));
      if (r.patched) changed();
    } catch (e) {
      toast(errorText(e));
    } finally {
      setLookingUp(false);
    }
  };
  const restore = async () => {
    try {
      await api.post(`${nodeKey(slug)}/restore`, {});
      // The banner going is the answer: a page restored says nothing more than that it is back.
      changed();
    } catch (e) {
      toast(errorText(e));
    }
  };
  const side = (
    <aside className="atlas-side" aria-label={t("atlas.page.side")}>
      <section className="atlas-side-sec">
        <h3 className="atlas-side-h">{t("atlas.page.fields")}</h3>
        <Fields node={node} clusters={status?.clusters ?? []} onPatch={patch} />
      </section>
      <Segmented value={tab} onChange={setTab} label={t("atlas.page.side")} className="atlas-side-tabs"
        options={[{ id: "links", label: t("atlas.page.links"), badge: data.backlinks.length + data.outgoing.length || undefined }, { id: "sources", label: t("atlas.page.sources"), badge: data.raws.length || undefined }, { id: "history", label: t("atlas.page.history"), badge: node.version > 1 ? node.version - 1 : undefined }]} />
      {tab === "links" && <>
        <EdgeList title={t("atlas.page.backlinks")} edges={data.backlinks} side="from" names={names} />
        <EdgeList title={t("atlas.page.outgoing")} edges={data.outgoing} side="to" names={names} />
        {!data.backlinks.length && !data.outgoing.length && <div className="atlas-side-note">{t("atlas.page.noLinks")}</div>}
      </>}
      {tab === "sources" && (data.raws.length ? (
        <div className="atlas-side-sec">
          <RawList raws={data.raws} />
          <Button size="sm" variant="quiet" icon="trash" onClick={() => setRemovingRaws(data.raws.map((r) => r.id))} data-action="page-remove-sources">{t("atlas.remove.source")}</Button>
        </div>
      ) : <div className="atlas-side-note">{t("atlas.page.noSources")}</div>)}
      {removingRaws && <RemovalSheet slugs={[]} raws={removingRaws} phone={!wide} toast={toast} onClose={(done) => {
        setRemovingRaws(null);
        if (done) changed();
      }} />}
      {tab === "history" && <History slug={slug} onUndo={(r) => void undo(r)} />}
    </aside>
  );
  return (
    <div className={`atlas-pagewrap ${wide ? "wide" : ""}`}>
      <article className="atlas-article" data-slug={slug} data-sensitivity={node.sensitivity}>
        {node.parent_slug && (
          // Where the page was put: its parent, a link back up.
          <nav className="atlas-crumbs" data-breadcrumb aria-label={t("atlas.page.parent")}>
            <a href={atlasPath("pages", node.parent_slug)} onClick={(e) => go(e, atlasPath("pages", node.parent_slug!))}>{links.get(node.parent_slug)?.title ?? node.parent_slug}</a>
            <Icon name="forward" size={12} />
          </nav>
        )}
        <div className="atlas-article-over">
          <span className="atlas-kind-chip" data-kind={node.kind}>{byId("atlas.kind", node.kind, node.kind)}</span>
          {cluster && <span className="atlas-cluster-chip"><span className="atlas-swatch" style={{ background: clusterColour(cluster) }} aria-hidden />{cluster.name}</span>}
          {node.sensitivity !== "normal" && <span className={`atlas-sens sens-${node.sensitivity}`}><Icon name={node.sensitivity === "sensitive" ? "lock" : "eyeoff"} size={12} />{t(`atlas.sens.${node.sensitivity}`)}</span>}
        </div>
        {unread && (
          <div className="atlas-unread" role="status" data-unread={unread.reason}>
            <Icon name="alert" size={16} />
            <span className="atlas-unread-text">{byId("atlas.unread", unread.reason, t("atlas.unread.other"))}</span>
            {unread.drop && <Button size="sm" icon="reload" onClick={() => void readAgain()} data-action="page-read-again">{t("atlas.unread.again")}</Button>}
          </div>
        )}
        {doubt && (
          <div className="atlas-unread atlas-unsettled" role="status" data-unsettled>
            <Icon name="question" size={16} />
            <span className="atlas-unread-text">{doubt.question ? t("atlas.page.unsettledAsk", { question: doubt.question }) : t("atlas.page.unsettled")}</span>
          </div>
        )}
        {archived && (
          <div className="atlas-unread" role="status" data-archived>
            <Icon name="archive" size={16} />
            <span className="atlas-unread-text">{t("atlas.page.archived")}</span>
            <Button size="sm" icon="undo" onClick={() => void restore()} data-action="page-restore">{t("atlas.page.restore")}</Button>
          </div>
        )}
        {editing ? (
          <input className="field atlas-title-field" value={draft.title} onChange={(e) => setDraft({ ...draft, title: e.target.value })} aria-label={t("atlas.page.title")} />
        ) : <h1 className="atlas-article-title">{node.title}</h1>}
        <div className="atlas-article-meta">
          <span>{t("atlas.page.updated", { when: relTimeLong(node.updated_at) })}</span><span className="num">v{node.version}</span>
          <span>{plural("atlas.page.sourcesN", data.raws.length)}</span><span className="mono truncate">wiki/{node.slug}.md</span>
        </div>
        <div className="atlas-article-acts">
          {editing ? <>
            <Button variant="primary" size="sm" icon="check" busy={busy} onClick={() => void patch({ title: draft.title, body_md: draft.body }).then(() => setEditing(false))} data-action="page-save">{t("common.save")}</Button>
            <Button size="sm" onClick={() => setEditing(false)}>{t("common.cancel")}</Button>
          </> : <>
            <Button size="sm" icon="pen" onClick={() => { setDraft({ title: node.title, body: node.body_md }); setEditing(true); }} data-action="page-edit">{t("common.edit")}</Button>
            <Button size="sm" icon="graph" onClick={() => navigate(atlasPath("graph", null, { focus: slug }))}>{t("atlas.page.onGraph")}</Button>
            {hasLink && <Button size="sm" icon="search" busy={lookingUp} onClick={() => void lookUp()} data-action="page-look-up">{t("atlas.page.lookUp")}</Button>}
            {node.version > 1 && <Button size="sm" icon="undo" onClick={() => void undo(null)} data-action="page-undo">{t("atlas.page.undoLast")}</Button>}
            <IconButton icon="trash" label={t("common.delete")} onClick={() => void remove()} className="atlas-delete" />
          </>}
        </div>
        {lookedUp && <p className="atlas-side-note" role="status" data-looked-up="nothing">{lookedUp}</p>}
        {node.summary && !editing && <p className="atlas-summary">{node.summary}</p>}
        {editing ? (
          <textarea className="atlas-editor" value={draft.body} onChange={(e) => setDraft({ ...draft, body: e.target.value })} aria-label={t("atlas.page.editor")} spellCheck />
        ) : <WikiMarkdown body={node.body_md} />}
      </article>
      {side}
    </div>
  );
}

function FileView({ name, toast }: { name: string; toast: (text: string) => void }) {
  const key = `/api/atlas/files/${encodeURIComponent(name)}`;
  const { data, error } = useQuery<VaultFile>(key, { staleMs: 5000 });
  const [draft, setDraft] = useState<string | null>(null);
  if (error && !data) return <EmptyState icon="alert" tone="bad" title={name} body={error} />;
  if (!data) return <RowSkeleton rows={8} lead="none" />;
  const save = async () => {
    try {
      await api.put(key, { body: draft ?? "" });
      invalidate(key);
      setDraft(null);
    } catch (e) {
      toast(errorText(e));
    }
  };
  return (
    <article className="atlas-article atlas-file-page" data-file={name}>
      <div className="atlas-article-over"><span className="atlas-kind-chip">{t(data.editable ? "atlas.file.yours" : "atlas.file.archivist")}</span></div>
      <h1 className="atlas-article-title mono">{name}</h1>
      <div className="atlas-article-meta"><span>{t("atlas.page.updated", { when: relTimeLong(data.updated_at) })}</span>{data.truncated && <span>{t("atlas.file.truncated")}</span>}</div>
      {data.editable && <div className="atlas-article-acts">
        {draft === null ? <Button size="sm" icon="pen" onClick={() => setDraft(data.body)} data-action="schema-edit">{t("common.edit")}</Button>
          : <><Button size="sm" variant="primary" icon="check" onClick={() => void save()} data-action="schema-save">{t("common.save")}</Button><Button size="sm" onClick={() => setDraft(null)}>{t("common.cancel")}</Button></>}
      </div>}
      {draft !== null ? <textarea className="atlas-editor" value={draft} onChange={(e) => setDraft(e.target.value)} aria-label={name} /> : <WikiMarkdown body={data.body} />}
    </article>
  );
}

function CreateView({ title, toast }: { title: string; toast: (text: string) => void }) {
  const [kind, setKind] = useState<Kind>("concept");
  const [name, setName] = useState(title);
  const [busy, setBusy] = useState(false);
  const create = async () => {
    setBusy(true);
    try {
      const node = await api.post<AtlasNode>("/api/atlas/nodes", { title: name, kind, body_md: "" });
      invalidate("/api/atlas/nodes?");
      invalidate(LINKS_KEY);
      invalidate(STATUS_KEY);
      navigate(atlasPath("pages", node.slug), { replace: true });
    } catch (e) {
      toast(errorText(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="atlas-create">
      <EmptyState icon="note" title={t("atlas.create.title")} body={t("atlas.create.body")} />
      <div className="atlas-create-form">
        <input className="field" value={name} onChange={(e) => setName(e.target.value)} aria-label={t("atlas.page.title")} />
        <Select value={kind} onChange={setKind} label={t("atlas.field.kind")} size="md" options={KINDS.map((k) => ({ id: k, label: t(`atlas.kind.${k}`) }))} />
        <Button variant="primary" icon="plus" busy={busy} disabled={!name.trim()} onClick={() => void create()} data-action="page-create">{t("atlas.create.go")}</Button>
      </div>
    </div>
  );
}

/** Where the vault is, and the export: the operator's way to Obsidian, a backup, or Git. */
function VaultActions({ toast }: { toast: (text: string) => void }) {
  const { data } = useQuery<{ path: string; pages: number; raws: number; bytes: number }>("/api/atlas/vault", { staleMs: 60000 });
  const exportZip = async (withSensitive: boolean) => {
    if (withSensitive && !(await confirmDialog({ title: t("atlas.vault.sensitiveTitle"), body: t("atlas.vault.sensitiveBody"), action: t("atlas.vault.export") }))) return;
    try {
      const response = await api.fetch(`/api/atlas/export?include_sensitive=${withSensitive ? 1 : 0}`);
      if (!response.ok) throw new Error(String(response.status));
      const a = document.createElement("a");
      a.href = URL.createObjectURL(await response.blob());
      a.download = `atlas-${new Date().toISOString().slice(0, 10)}.zip`;
      a.click();
    } catch (e) {
      toast(errorText(e));
    }
  };
  // The page cannot open a folder of the host's: a browser has no way to, and the host's reveal is confined
  // to a chat's or a project's folders. So the action says what it does, copying the path, where it once
  // said "Vault folder" and left the operator pressing it for a window that never opened.
  const copy = async () => {
    if (!data) return;
    const copied = await navigator.clipboard?.writeText(data.path).then(() => true, () => false);
    toast(t(copied ? "atlas.vault.copied" : "atlas.vault.where", { path: data.path }));
  };
  // A phone's bar has room for the page's name or for words on the buttons, not both: there they are icons.
  const phone = useMedia("(max-width: 1023px)");
  return (
    <div className="atlas-vault">
      {phone ? <IconButton icon="copy" label={t("atlas.vault.copy")} onClick={() => void copy()} /> : <Button size="sm" icon="copy" onClick={() => void copy()} title={data?.path} data-action="vault-copy">{t("atlas.vault.copy")}</Button>}
      {phone ? <IconButton icon="download" label={t("atlas.vault.export")} onClick={() => void exportZip(false)} /> : <Button size="sm" icon="download" onClick={() => void exportZip(false)} data-action="vault-export">{t("atlas.vault.export")}</Button>}
      <IconButton icon="lock" label={t("atlas.vault.exportAll")} onClick={() => void exportZip(true)} />
    </div>
  );
}

export function WikiView({ slug, query, toast }: { slug: string | null; query: URLSearchParams; toast: (text: string) => void }) {
  const wide = useMedia("(min-width: 1024px)");
  const roomy = useMedia("(min-width: 1440px)");
  const file = query.get("file");
  const create = query.get("create");
  const cluster = query.get("cluster");
  const { data: status } = useAtlasStatus();
  const showTree = wide || (!slug && !file && !create);
  const showPage = !!(slug || file || create);
  const back = !wide && showPage ? atlasPath("pages") : undefined;
  // An empty vault is the place's first screen, not a tree that found nothing beside a pane asking to pick.
  if (status && status.counts.nodes === 0 && !showPage) {
    const today = atlasPath("today");
    const telegram = atlasPath("telegram");
    return (
      <>
        <PageHeader title={t("atlas.view.wiki")} actions={<VaultActions toast={toast} />} />
        <PageBody width="list" className="atlas-page atlas-wiki-empty">
          <div className="atlas-hero" data-state="empty">
            <span className="atlas-hero-mark" aria-hidden><Icon name="brain" size={28} /></span>
            <h2 className="atlas-hero-title">{t("atlas.memory.empty")}</h2>
            <p className="atlas-hero-body">{t("atlas.memory.emptyBody")}</p>
            <div className="atlas-hero-starters">
              <a className="atlas-starter" href={today} onClick={(e) => go(e, today)} data-starter="today"><span className="atlas-starter-t">{t("atlas.memory.toToday")}</span></a>
              <a className="atlas-starter" href={telegram} onClick={(e) => go(e, telegram)} data-starter="import"><span className="atlas-starter-t">{t("atlas.today.start.import")}</span></a>
            </div>
          </div>
        </PageBody>
      </>
    );
  }
  return (
    <>
      <PageHeader title={t("atlas.view.wiki")} subtitle={status ? plural("atlas.wiki.count", status.counts.nodes) : undefined} back={back} actions={<VaultActions toast={toast} />} ruled />
      <div className={`screen page-full atlas-page atlas-wiki ${showPage ? "has-page" : ""}`}>
      <div className="atlas-wiki-body">
        {showTree && <Tree slug={slug} file={file} cluster={cluster} toast={toast} />}
        {showPage && (
          <div className="atlas-wiki-main">
            {create ? <CreateView title={create} toast={toast} /> : file ? <FileView name={file} toast={toast} /> : slug ? <PageView slug={slug} wide={roomy} toast={toast} /> : null}
          </div>
        )}
        {/* With no page named, a desktop reads the vault's own index rather than a pane asking to pick one: the
            empty pane beside the tree was most of the window, and the screen looked as if nothing had loaded. */}
        {wide && !showPage && <div className="atlas-wiki-main"><FileView name="index.md" toast={toast} /></div>}
      </div>
      </div>
    </>
  );
}
