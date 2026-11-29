// The ten kinds as a catalogue: each with its count and what the Archivist fills in, and one kind
// opened as a list dense enough for hundreds of pages — pictures as a grid of thumbnails, people and
// projects as cards, everything else as rows — with filters by cluster, sensitivity and date, and a
// quick way to make a page of that kind.

import { useMemo, useRef, useState } from "react";
import { WindowedRows } from "../virtual";
import { api } from "../api";
import { relTime } from "../format";
import { lang, plural, t } from "../i18n";
import { Icon, type IconName } from "../icons";
import { atlasPath, navigate } from "../router";
import { go, Page, PageHeader } from "../shell";
import { invalidate, useQuery } from "../store";
import { errorText } from "../ui";
import { Button, EmptyState, RowSkeleton, Select } from "../ui/primitives";
import { clusterColour, kindCount, LINKS_KEY, nodesKey, STATUS_KEY, useAtlasStatus } from "./api";
import { RawThumb } from "./raws";
import { KINDS, type AtlasNode, type Cluster, type Kind, type NodeRow, type Page as Listing } from "./types";

export const KIND_ICONS: Record<Kind, IconName> = { thought: "bulb", image: "image", link: "link", file: "file", concept: "brain", decision: "flag", quote: "quote", event: "calendar", person: "user", project: "folder" };

/** How a kind's list is drawn: pictures need to be seen, people and projects read as cards. */
export function layoutOf(kind: Kind): "grid" | "cards" | "rows" {
  if (kind === "image") return "grid";
  if (kind === "person" || kind === "project") return "cards";
  return "rows";
}

/** The date filter as the `since` the listing takes. */
export function sinceOf(range: string, now = Date.now()): string | null {
  const days = range === "week" ? 7 : range === "month" ? 31 : range === "year" ? 366 : 0;
  return days ? new Date(now - days * 86400000).toISOString() : null;
}

type Word = { word: string; label_ru: string; label_en: string; count: number; canonical: string | null; status: string; inverse?: string | null };

/** A word of the open vocabulary in the reader's language: its own label, else the word itself. */
function wordLabel(w: Word): string {
  return (lang() === "ru" ? w.label_ru : w.label_en) || w.word;
}

/** The kinds and relations the assistant added to its vocabulary beyond the ten, each with its count; a word
 *  it has just invented says so, and one folded into another (`canonical`) is not drawn twice. */
function Vocabulary() {
  const vocab = useQuery<{ kinds: Word[]; relations: Word[] }>("/api/atlas/vocabulary", { staleMs: 30000 }).data;
  if (!vocab) return null;
  const added = vocab.kinds.filter((k) => !(KINDS as readonly string[]).includes(k.word) && !k.canonical && k.count > 0);
  const relations = vocab.relations.filter((r) => !r.canonical && r.count > 0);
  return (
    <>
      {added.length > 0 && <>
        <h2 className="atlas-src-group">{t("atlas.kinds.more")}</h2>
        <div className="atlas-kinds">
          {added.map((k) => {
            const href = atlasPath("pages", null, { kind: k.word });
            return (
              <a key={k.word} className="atlas-kind-card" href={href} onClick={(e) => go(e, href)} data-kind={k.word}>
                <span className="atlas-kind-icon" aria-hidden><Icon name="shapes" size={20} /></span>
                <span className="atlas-kind-body">
                  <span className="atlas-kind-name">{wordLabel(k)}<span className="num atlas-kind-n">{k.count}</span>
                    {k.status === "new" && <span className="atlas-chip attn">{t("atlas.kinds.newWord")}</span>}</span>
                </span>
              </a>
            );
          })}
        </div>
      </>}
      {relations.length > 0 && <>
        <h2 className="atlas-src-group">{t("atlas.kinds.relations")}</h2>
        <div className="atlas-relations">
          {relations.map((r) => <span key={r.word} className="atlas-chip" data-relation={r.word}>{wordLabel(r)} <span className="num">{r.count}</span></span>)}
        </div>
      </>}
    </>
  );
}

function Catalogue() {
  const { data: status, error } = useAtlasStatus();
  if (error && !status) return <EmptyState icon="alert" tone="bad" title={t("atlas.status.error")} body={error} />;
  return (
    <>
    <div className="atlas-kinds">
      {KINDS.map((k) => {
        const href = atlasPath("kinds", k);
        return (
          <a key={k} className="atlas-kind-card" href={href} onClick={(e) => go(e, href)} data-kind={k}>
            <span className="atlas-kind-icon" aria-hidden><Icon name={KIND_ICONS[k]} size={20} /></span>
            <span className="atlas-kind-body">
              <span className="atlas-kind-name">{t(`atlas.kind.${k}`)}<span className="num atlas-kind-n">{status ? kindCount(status, k) : "…"}</span></span>
              <span className="atlas-kind-about">{t(`atlas.kind.${k}.about`)}</span>
            </span>
          </a>
        );
      })}
    </div>
    <Vocabulary />
    </>
  );
}

function ClusterMark({ id, clusters }: { id: string | null; clusters: Cluster[] }) {
  const c = clusters.find((x) => x.id === id);
  if (!c) return null;
  return <span className="atlas-cluster-chip small"><span className="atlas-swatch" style={{ background: clusterColour(c) }} aria-hidden /><span className="truncate">{c.name}</span></span>;
}

function Item({ node, layout, clusters }: { node: NodeRow; layout: "grid" | "cards" | "rows"; clusters: Cluster[] }) {
  const href = atlasPath("pages", node.slug);
  const lock = node.sensitivity === "sensitive" && <span className="atlas-sens-mark" aria-label={t("atlas.sens.sensitive")}><Icon name="lock" size={12} /></span>;
  if (layout === "grid") {
    const raw = node.raw_refs[0];
    return (
      <figure className="atlas-tile" data-slug={node.slug}>
        {raw ? <RawThumb raw={{ id: raw, url: `/api/atlas/raw/${raw}`, name: node.title, mime: "image/png", sha256: "", source_kind: "drop", source_ref: "", path: "", size: 0, extracted_text: "", status: "done", created_at: node.created_at, deduplicated: false }} />
          : <span className="atlas-thumb"><Icon name="image" size={20} /></span>}
        <figcaption><a href={href} onClick={(e) => go(e, href)}>{node.title}</a>{lock}</figcaption>
      </figure>
    );
  }
  if (layout === "cards") {
    return (
      <a className="atlas-card" href={href} onClick={(e) => go(e, href)} data-slug={node.slug}>
        <span className="atlas-card-title">{node.title}{lock}</span>
        <span className="atlas-card-sum">{node.summary}</span>
        <span className="atlas-card-meta"><ClusterMark id={node.cluster_id} clusters={clusters} /><span className="num">{relTime(node.updated_at)}</span></span>
      </a>
    );
  }
  return (
    <a className="atlas-row" href={href} onClick={(e) => go(e, href)} data-slug={node.slug}>
      <span className="atlas-row-main">
        <span className="atlas-row-title">{node.title}{lock}</span>
        <span className="atlas-row-sum">{node.summary}</span>
      </span>
      <span className="atlas-row-meta"><ClusterMark id={node.cluster_id} clusters={clusters} /><span className="num">{relTime(node.updated_at)}</span></span>
    </a>
  );
}

/** A kind listed as rows, windowed: a few thousand thoughts are a screenful of rows in the page. The
 *  grid and the cards stay whole — a few hundred pictures or people at most, and a grid has no rows. */
function ItemRows({ items, clusters }: { items: NodeRow[]; clusters: Cluster[] }) {
  const host = useRef<HTMLDivElement>(null);
  const keys = useMemo(() => items.map((n) => n.slug), [items]);
  return (
    <div ref={host} className="atlas-items layout-rows">
      <WindowedRows keys={keys} host={host} rowSelector=":scope > .atlas-row" estimate={64} render={(i) => <Item key={items[i].slug} node={items[i]} layout="rows" clusters={clusters} />} />
    </div>
  );
}

function KindList({ kind, toast }: { kind: Kind; toast: (text: string) => void }) {
  const { data: status } = useAtlasStatus();
  const clusters = status?.clusters ?? [];
  const [cluster, setCluster] = useState("all");
  const [sensitivity, setSensitivity] = useState("all");
  const [range, setRange] = useState("all");
  const [limit, setLimit] = useState(200);
  const [making, setMaking] = useState(false);
  const [title, setTitle] = useState("");
  const key = nodesKey({ kind, cluster: cluster === "all" ? null : cluster, sensitivity: sensitivity === "all" ? null : sensitivity, since: sinceOf(range), limit });
  const { data, error, loading, refresh } = useQuery<Listing<NodeRow>>(key, { staleMs: 5000 });
  const layout = layoutOf(kind);
  const create = async () => {
    try {
      const node = await api.post<AtlasNode>("/api/atlas/nodes", { title, kind });
      invalidate("/api/atlas/nodes?");
      invalidate(LINKS_KEY);
      invalidate(STATUS_KEY);
      navigate(atlasPath("pages", node.slug));
    } catch (e) {
      toast(errorText(e));
    }
  };
  return (
    <>
      <div className="atlas-filters" role="group" aria-label={t("atlas.kinds.filters")}>
        <Select value={cluster} onChange={setCluster} label={t("atlas.field.cluster")} options={[{ id: "all", label: t("atlas.kinds.allClusters") }, { id: "none", label: t("atlas.wiki.noCluster") }, ...clusters.map((c) => ({ id: c.id, label: c.name }))]} />
        <Select value={sensitivity} onChange={setSensitivity} label={t("atlas.field.sensitivity")} options={[{ id: "all", label: t("atlas.kinds.anySensitivity") }, ...(["normal", "private", "sensitive"] as const).map((s) => ({ id: s, label: t(`atlas.sens.${s}`) }))]} />
        <Select value={range} onChange={setRange} label={t("atlas.kinds.when")} options={(["all", "week", "month", "year"] as const).map((r) => ({ id: r, label: t(`atlas.kinds.range.${r}`) }))} />
        <span className="atlas-filters-n num">{data ? plural("atlas.kinds.shown", data.total) : ""}</span>
      </div>
      {making && (
        <form className="atlas-quick-new" onSubmit={(e) => { e.preventDefault(); if (title.trim()) void create(); }}>
          <input className="field" autoFocus value={title} onChange={(e) => setTitle(e.target.value)} placeholder={t("atlas.kinds.newTitle", { kind: t(`atlas.kind.${kind}`) })} aria-label={t("atlas.page.title")} />
          <Button type="submit" variant="primary" disabled={!title.trim()} data-action="kind-create">{t("atlas.create.go")}</Button>
          <Button onClick={() => setMaking(false)}>{t("common.cancel")}</Button>
        </form>
      )}
      {!making && <div className="atlas-kind-new"><Button icon="plus" size="sm" onClick={() => setMaking(true)} data-action="kind-new">{t("atlas.kinds.new", { kind: t(`atlas.kind.${kind}`) })}</Button></div>}
      {error && !data && <EmptyState icon="alert" tone="bad" title={t("atlas.kinds.loadError")} body={error} action={<Button onClick={() => void refresh()}>{t("common.retry")}</Button>} />}
      {loading && <RowSkeleton rows={8} lead={layout === "rows" ? "none" : "square"} />}
      {data && data.items.length === 0 && <EmptyState icon={KIND_ICONS[kind]} title={t("atlas.kinds.empty")} body={t("atlas.kinds.emptyBody")} />}
      {layout === "rows" ? <ItemRows items={data?.items ?? []} clusters={clusters} /> : (
        <div className={`atlas-items layout-${layout}`}>
          {data?.items.map((n) => <Item key={n.slug} node={n} layout={layout} clusters={clusters} />)}
        </div>
      )}
      {data && data.total > data.items.length && <div className="atlas-more"><Button onClick={() => setLimit((l) => l + 200)}>{t("atlas.wiki.more", { n: data.total - data.items.length })}</Button></div>}
    </>
  );
}

export function EntityGallery({ kind, toast }: { kind: string | null; query: URLSearchParams; toast: (text: string) => void }) {
  const chosen = (KINDS as readonly string[]).includes(kind ?? "") ? (kind as Kind) : null;
  const { data: status } = useAtlasStatus();
  return (
    <>
      <PageHeader title={chosen ? t(`atlas.kind.${chosen}`) : t("atlas.view.kinds")} back={chosen ? atlasPath("kinds") : undefined}
        subtitle={chosen && status ? plural("atlas.kinds.count", kindCount(status, chosen)) : t("atlas.kinds.sub")} />
      <Page width={chosen && layoutOf(chosen) !== "rows" ? "full" : "list"} className="atlas-page atlas-gallery">
        {chosen ? <KindList kind={chosen} toast={toast} /> : <Catalogue />}
      </Page>
    </>
  );
}
