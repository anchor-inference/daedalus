// Atlas mode's frame: its column (the six destinations by name, Quick capture as the column's action, the
// clusters, the pages touched last and what the assistant is doing), and the screen that picks the destination
// from the address. The column is the other modes' frame (head, pinned block, foot) around this mode's own list,
// so a change of mode changes the list and nothing around it, and the phone's drawer is this same column.

import { Suspense, lazy, useEffect, type ReactNode } from "react";
import { retried } from "../chunks";
import { plural, t } from "../i18n";
import { Icon, type IconName } from "../icons";
import { ATLAS_MOVED, atlasPath, navigate, type AtlasPlace, type Route } from "../router";
import { go, PageTabs } from "../shell";
import { SidebarFoot, SidebarHead } from "../sidebar";
import { relTime } from "../format";
import { Tabs } from "../ui/primitives";
import { clusterColour, useAtlasEvents, useAtlasStatus } from "./api";
import { MEMORY_TABS, SOURCE_TABS, VIEWS, type AtlasStatus, type AtlasView, type MemoryTab, type SourceTab } from "./types";
import { openQuickCapture } from "./QuickCaptureModal";
import "./atlas.css";

const TodayScreen = lazy(retried(() => import("./Today"), (m) => ({ default: m.TodayScreen })));
const DropStream = lazy(retried(() => import("./DropStream"), (m) => ({ default: m.DropStream })));
const SourcesList = lazy(retried(() => import("./SourcesList"), (m) => ({ default: m.SourcesList })));
const WikiView = lazy(retried(() => import("./WikiView"), (m) => ({ default: m.WikiView })));
const EntityGallery = lazy(retried(() => import("./EntityGallery"), (m) => ({ default: m.EntityGallery })));
const KnowledgeGraph = lazy(retried(() => import("./KnowledgeGraph"), (m) => ({ default: m.KnowledgeGraph })));
const JournalScreen = lazy(retried(() => import("./Journal"), (m) => ({ default: m.JournalScreen })));
const PeopleScreen = lazy(retried(() => import("./People"), (m) => ({ default: m.PeopleScreen })));
const TimelineScreen = lazy(retried(() => import("./Timeline"), (m) => ({ default: m.TimelineScreen })));
const SourcesView = lazy(retried(() => import("./SourcesView"), (m) => ({ default: m.SourcesView })));
const AtlasSettingsScreen = lazy(retried(() => import("../screens/AtlasSettings"), (m) => ({ default: m.AtlasSettingsScreen })));

export const VIEW_ICONS: Record<AtlasView, IconName> = { chat: "chat", memory: "brain", people: "user", timeline: "clock", sources: "plug", settings: "settings" };
const HOME: Record<AtlasView, AtlasPlace> = { chat: "chat", memory: "pages", people: "people", timeline: "timeline", sources: "incoming", settings: "settings" };

/** The count beside a destination, from the one status read: what the operator would count there. */
function countOf(view: AtlasView, status: AtlasStatus | undefined): { n: number; urgent: boolean } {
  const c = status?.counts;
  if (!c) return { n: 0, urgent: false };
  if (view === "sources") return { n: c.drops_open, urgent: false };
  if (view === "memory") return { n: c.nodes, urgent: false };
  return { n: 0, urgent: false };
}

/** The assistant's state in one line at the foot of the list: idle, filing N, or stopped. */
export function assistantLine(status: AtlasStatus | undefined, unreachable = false): { tone: "idle" | "running" | "failed"; text: string } {
  const a = status?.archivist;
  // A status that could not be read is said as such: "connecting…" stood there for good when the host
  // answered with an error, a wait that would never end.
  if (!a && unreachable) return { tone: "failed", text: t("atlas.assistant.unreachable") };
  if (!a) return { tone: "idle", text: t("atlas.assistant.unknown") };
  if (a.state === "error") return { tone: "failed", text: a.detail || t("atlas.assistant.error") };
  if (a.compiling > 0) return { tone: "running", text: plural("atlas.assistant.compiling", a.compiling) };
  return { tone: "idle", text: t("atlas.assistant.idle") };
}

function AtlasRows({ view }: { view: AtlasView }) {
  const { data: status, error } = useAtlasStatus();
  const line = assistantLine(status, !!error);
  return (
    <div className="sb-list atlas-list">
      <div className="sb-pinned-nav atlas-nav" role="group" aria-label={t("atlas.places")}>
        {VIEWS.map((v) => {
          const href = atlasPath(HOME[v]);
          const { n, urgent } = countOf(v, status);
          return (
            <a key={v} className={`sb-nav ${view === v ? "on" : ""}`} href={href} onClick={(e) => go(e, href)} data-nav={`atlas-${v}`} aria-current={view === v ? "page" : undefined}>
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
      {status && status.clusters.length > 0 && <>
        <div className="sb-sec"><span>{t("atlas.clusters")}</span><span className="num atlas-sec-n">{status.counts.clusters}</span></div>
        {status.clusters.map((c) => {
          const href = atlasPath("pages", null, { cluster: c.id });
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
          const href = atlasPath("pages", n.slug);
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
        <span className="atlas-archivist-name">{t("atlas.label")}</span>
        <span className="atlas-archivist-text">{line.text}</span>
      </div>
    </div>
  );
}

/** A Mac says ⌘ where everything else says Ctrl; the capture's key is the same either way. */
const MAC = typeof navigator !== "undefined" && /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent);
export const QUICK_KEY = MAC ? "⌘ ⇧ Space" : "Ctrl ⇧ Space";

/** Which destination an address is in, and what it says beneath it. */
export function atlasRoute(route: Pick<Route, "detail" | "inner">): { view: AtlasView; tab: string; rest: string | null; moved: string | null } {
  const detail = route.detail ?? "chat";
  const inner = route.inner;
  const moved = ATLAS_MOVED[detail];
  if (moved) return { view: "chat", tab: "", rest: null, moved: atlasPath(moved, inner) };
  if (detail === "memory" || detail === "sources") {
    const [head, ...more] = (inner ?? "").split("/");
    const tabs: readonly string[] = detail === "memory" ? MEMORY_TABS : SOURCE_TABS;
    const tab = tabs.includes(head) ? head : tabs[0];
    return { view: detail, tab, rest: tabs.includes(head) ? more.join("/") || null : null, moved: null };
  }
  const view = (VIEWS as readonly string[]).includes(detail) ? (detail as AtlasView) : "chat";
  return { view, tab: "", rest: inner, moved: null };
}

/** The mode's column on a desktop and in the phone's drawer. */
export function AtlasSidebar({ view }: { view: string | null }) {
  useAtlasEvents();
  const here = atlasRoute({ detail: view, inner: null }).view;
  return (
    <nav className="sidebar atlas-sidebar" aria-label={t("atlas.label")}>
      <SidebarHead />
      <div className="sidebar-body atlas-body">
        <AtlasRows view={here} />
      </div>
      <SidebarFoot />
    </nav>
  );
}

/** Memory's and Sources' tabs, drawn by the header of whichever screen the tab shows. */
function Tabbed({ view, tab, children }: { view: "memory" | "sources"; tab: string; children: ReactNode }) {
  const tabs = view === "memory" ? MEMORY_TABS : SOURCE_TABS;
  const strip = (
    <Tabs variant="page" value={tab} label={t(`atlas.view.${view}`)} className="atlas-place-tabs"
      onChange={(next) => navigate(atlasPath(next as AtlasPlace))}
      tabs={tabs.map((id) => ({ id, label: t(`atlas.${view}.${id}`) }))} />
  );
  return <PageTabs.Provider value={{ title: t(`atlas.view.${view}`), tabs: strip }}>{children}</PageTabs.Provider>;
}

/** An old address of the mode, sent on to where the same thing lives now. */
function Moved({ to }: { to: string }) {
  useEffect(() => navigate(to + window.location.search, { replace: true }), [to]);
  return null;
}

/** The centre of the mode: the destination the address names. */
export function AtlasScreen({ route, toast }: { route: Route; toast: (text: string) => void }) {
  useAtlasEvents();
  const { view, tab, rest, moved } = atlasRoute(route);
  if (moved) return <Moved to={moved} />;
  return (
    <Suspense fallback={<div className="empty">{t("common.loading")}</div>}>
      {view === "chat" && <TodayScreen query={route.query} toast={toast} />}
      {view === "memory" && (
        <Tabbed view="memory" tab={tab}>
          {(tab as MemoryTab) === "pages" && <WikiView slug={rest} query={route.query} toast={toast} />}
          {(tab as MemoryTab) === "kinds" && <EntityGallery kind={rest} query={route.query} toast={toast} />}
          {(tab as MemoryTab) === "graph" && <KnowledgeGraph focus={route.query.get("focus")} toast={toast} />}
          {(tab as MemoryTab) === "journal" && <JournalScreen toast={toast} />}
        </Tabbed>
      )}
      {view === "people" && <PeopleScreen slug={rest} />}
      {view === "timeline" && <TimelineScreen slug={rest} query={route.query} />}
      {view === "sources" && (
        <Tabbed view="sources" tab={tab}>
          {(tab as SourceTab) === "incoming" ? <DropStream focus={rest} toast={toast} />
            : (tab as SourceTab) === "all" ? <SourcesList toast={toast} />
            : <SourcesView part={tab as "telegram" | "vault"} toast={toast} />}
        </Tabbed>
      )}
      {view === "settings" && <AtlasSettingsScreen toast={toast} />}
    </Suspense>
  );
}
