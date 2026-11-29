// Atlas mode's frame: its column (the eight destinations by name, its own settings last, the clusters, the pages touched
// last and what the Archivist is doing), and the screen that picks the destination from the address.
// The column is the other modes' frame — head, pinned block, foot — around this mode's own list, so a
// change of mode changes the list and nothing around it, and the phone's drawer is this same column.

import { Suspense, lazy } from "react";
import { retried } from "../chunks";
import { plural, t } from "../i18n";
import { Icon, type IconName } from "../icons";
import { atlasPath, type Route } from "../router";
import { go } from "../shell";
import { SidebarFoot, SidebarHead } from "../sidebar";
import { relTime } from "../format";
import { clusterColour, useAtlasEvents, useAtlasStatus } from "./api";
import { VIEWS, type AtlasStatus, type AtlasView } from "./types";
import { openQuickCapture } from "./QuickCaptureModal";
import "./atlas.css";

const DropStream = lazy(retried(() => import("./DropStream"), (m) => ({ default: m.DropStream })));
const WikiView = lazy(retried(() => import("./WikiView"), (m) => ({ default: m.WikiView })));
const EntityGallery = lazy(retried(() => import("./EntityGallery"), (m) => ({ default: m.EntityGallery })));
const KnowledgeGraph = lazy(retried(() => import("./KnowledgeGraph"), (m) => ({ default: m.KnowledgeGraph })));
const ArchivistChat = lazy(retried(() => import("./ArchivistChat"), (m) => ({ default: m.ArchivistChat })));
const SourcesView = lazy(retried(() => import("./SourcesView"), (m) => ({ default: m.SourcesView })));
const LintDashboard = lazy(retried(() => import("./LintDashboard"), (m) => ({ default: m.LintDashboard })));
const AtlasSettingsScreen = lazy(retried(() => import("../screens/AtlasSettings"), (m) => ({ default: m.AtlasSettingsScreen })));

export const VIEW_ICONS: Record<AtlasView, IconName> = { drop: "download", wiki: "book", kinds: "shapes", graph: "graph", chat: "chat", sources: "plug", lint: "broom", settings: "settings" };

/** The count beside a destination, from the one status read: what the operator would count there. */
function countOf(view: AtlasView, status: AtlasStatus | undefined): { n: number; urgent: boolean } {
  const c = status?.counts;
  if (!c) return { n: 0, urgent: false };
  if (view === "drop") return { n: c.needs_you > 0 ? c.needs_you : c.drops_open, urgent: c.needs_you > 0 };
  if (view === "wiki") return { n: c.nodes, urgent: false };
  if (view === "kinds") return { n: 10, urgent: false };
  if (view === "graph") return { n: c.edges, urgent: false };
  if (view === "lint") return { n: c.lint_open, urgent: false };
  return { n: 0, urgent: false };
}

/** The Archivist's state in one line at the foot of the list: idle, compiling N, or N need you. */
export function archivistLine(status: AtlasStatus | undefined): { tone: "idle" | "running" | "waiting" | "failed"; text: string } {
  const a = status?.archivist;
  if (!a) return { tone: "idle", text: t("atlas.archivist.unknown") };
  if (a.state === "error") return { tone: "failed", text: a.detail || t("atlas.archivist.error") };
  if (a.needs_you > 0) return { tone: "waiting", text: plural("atlas.archivist.needs", a.needs_you) };
  if (a.compiling > 0) return { tone: "running", text: plural("atlas.archivist.compiling", a.compiling) };
  return { tone: "idle", text: t("atlas.archivist.idle") };
}

function AtlasRows({ view }: { view: string | null }) {
  const { data: status, error } = useAtlasStatus();
  const here = (view ?? "drop") as AtlasView;
  const line = archivistLine(status);
  return (
    <div className="sb-list atlas-list">
      <div className="sb-pinned-nav atlas-nav" role="group" aria-label={t("atlas.places")}>
        {VIEWS.map((v) => {
          const href = atlasPath(v);
          const { n, urgent } = countOf(v, status);
          return (
            <a key={v} className={`sb-nav ${here === v ? "on" : ""}`} href={href} onClick={(e) => go(e, href)} data-nav={`atlas-${v}`} aria-current={here === v ? "page" : undefined}>
              <Icon name={VIEW_ICONS[v]} size={16} />
              <span className="sb-nav-t">{t(`atlas.view.${v}`)}</span>
              {n > 0 && <span className={`sb-nav-n num ${urgent ? "urgent" : ""}`}>{n > 9999 ? "9999+" : n}</span>}
            </a>
          );
        })}
        <button type="button" className="sb-nav atlas-capture-nav" onClick={() => openQuickCapture()} data-nav="atlas-capture">
          <Icon name="plus" size={16} />
          <span className="sb-nav-t">{t("atlas.capture.open")}</span>
          <kbd className="sb-nav-kbd">{QUICK_KEY}</kbd>
        </button>
      </div>
      {error && !status && <div className="atlas-side-note" role="alert">{t("atlas.status.error")}</div>}
      {status && status.clusters.length > 0 && <>
        <div className="sb-sec"><span>{t("atlas.clusters")}</span><span className="num atlas-sec-n">{status.counts.clusters}</span></div>
        {status.clusters.map((c) => {
          const href = atlasPath("wiki", null, { cluster: c.id });
          return (
            <a key={c.id} className="sb-row atlas-cluster-row" href={href} onClick={(e) => go(e, href)} title={c.summary || c.name} data-cluster={c.id}>
              <span className="atlas-swatch" style={{ background: clusterColour(c) }} aria-hidden />
              <span className="sb-t">{c.name}</span>
              <span className="sb-time num">{c.node_count}</span>
            </a>
          );
        })}
      </>}
      {status && status.recent.length > 0 && <>
        <div className="sb-sec"><span>{t("atlas.recent")}</span></div>
        {status.recent.map((n) => {
          const href = atlasPath("wiki", n.slug);
          return (
            <a key={n.slug} className="sb-row atlas-recent-row" href={href} onClick={(e) => go(e, href)} title={n.title} data-slug={n.slug}>
              <span className="sb-t">{n.title}</span>
              {n.updated_at && <span className="sb-time num">{relTime(n.updated_at)}</span>}
            </a>
          );
        })}
      </>}
      <div className={`atlas-archivist tone-${line.tone}`} role="status" data-state={status?.archivist.state ?? "unknown"}>
        <span className="atlas-archivist-dot" aria-hidden />
        <span className="atlas-archivist-name">{t("atlas.archivist")}</span>
        <span className="atlas-archivist-text">{line.text}</span>
      </div>
    </div>
  );
}

/** A Mac says ⌘ where everything else says Ctrl; the capture's key is the same either way. */
const MAC = typeof navigator !== "undefined" && /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent);
export const QUICK_KEY = MAC ? "⌘ ⇧ Space" : "Ctrl ⇧ Space";

/** The mode's column on a desktop and in the phone's drawer. */
export function AtlasSidebar({ view }: { view: string | null }) {
  useAtlasEvents();
  return (
    <nav className="sidebar atlas-sidebar" aria-label={t("atlas.label")}>
      <SidebarHead />
      <div className="sidebar-body atlas-body">
        <AtlasRows view={view} />
      </div>
      <SidebarFoot />
    </nav>
  );
}

/** The centre of the mode: the destination the address names. */
export function AtlasScreen({ route, toast }: { route: Route; toast: (text: string) => void }) {
  useAtlasEvents();
  const view = (VIEWS as readonly string[]).includes(route.detail ?? "") ? (route.detail as AtlasView) : "drop";
  return (
    <Suspense fallback={<div className="empty">{t("common.loading")}</div>}>
      {view === "drop" && <DropStream focus={route.inner} toast={toast} />}
      {view === "wiki" && <WikiView slug={route.inner} query={route.query} toast={toast} />}
      {view === "kinds" && <EntityGallery kind={route.inner} query={route.query} toast={toast} />}
      {view === "graph" && <KnowledgeGraph focus={route.query.get("focus")} toast={toast} />}
      {view === "chat" && <ArchivistChat toast={toast} />}
      {view === "sources" && <SourcesView toast={toast} />}
      {view === "lint" && <LintDashboard toast={toast} />}
      {view === "settings" && <AtlasSettingsScreen toast={toast} />}
    </Suspense>
  );
}
