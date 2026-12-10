import { Component, Suspense, lazy, type ReactNode, useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { openPathOf } from "./subagents";
import { SchedulesDialogHost } from "./schedules/host";
import { api, SessionList, telegram, TerminalList } from "./api";
import { ConfirmHost, ToastHost, toast as showToast } from "./ui/dialogs";
import { SessionPicker } from "./sessionpicker";
import { SplitView } from "./splitview";
import { openBeside } from "./splitstore";
import type { OnboardingState } from "./screens/AddModel";
import { ATLAS, ORCHESTRATION, ORCHESTRATION_LIST, PROJECTS_PAGE, atlasPath, type Route, back, migrateLegacyLocation, navigate, newAgentPath, parse, pathFor, projectHome, projectPagePath, projectSessionPath, recallScroll, rememberScroll, useRoute } from "./router";
import { Counts, ICONS, PaletteItem, besideSession, chatStatus, go, goKey, screenTitle, useMedia, useShortcuts } from "./shell";
import { Palette } from "./palette";
import { AppDrawer } from "./drawer";
import { closeDrawer } from "./ui/primitives";
import { KEYS, Sidebar, SidebarFrame, UnfoldButton, useSidebar } from "./sidebar";
import { NavMenu } from "./navmenu";
import { useRecordVisit } from "./navfrequent";
import { shortcutFor } from "./navigation";
import { PaneHandle, clampWidth, pixelDrag, readSidebar, rememberSidebar, usePaneWidth } from "./layout";
import { Capabilities, SelfDevMode, visibleScreens } from "./capabilities";
import { ProjectSwitcher, rememberProject, storedProject, useProjects } from "./projects";
import { NewProjectHost, openNewProject } from "./project/NewProject";
import { ImportHost, openImport } from "./imports/ImportExplorer";
import { rememberFolder } from "./grouping";
import { projectViewPath, storedProjectView } from "./project/lastview";
import { projectPath } from "./folders";
import { ChangeStrip } from "./change";
import { MaintenanceNotice } from "./maintenance";
import { SCREENS } from "./router";
import { listOf, peek, useOffline, useQuery } from "./store";
import { t, useLang } from "./i18n";
import { startPresence } from "./presence";
import { insideTerminal } from "./terminal/keys";
import { startEvents } from "./events";
import { useSummary } from "./notifications";
import { NotificationToasts } from "./toasts";
import { PairingHost } from "./remote";
import { PetHost } from "./pethost";
import { UpdateHost } from "./updatedialog";
import { listenForOpen, syncPush } from "./push";
import { focusView, phoneTab } from "./project/focus";
import { MainEntry } from "./main/MainEntry";
import { Mode, isModeProject, isModeSession, modeHome, modeOf, rememberMode, storedMode } from "./mode";
import { applyAppearance } from "./appearance";
import { OrchestrationList, OrchestrationSidebar, useOrchestrationWaiting } from "./orchestration";
import { useNav } from "./usenav";
import { currentId } from "./navconfig";
import { SessionScreen, chunk, chunkVerdict, mayReload, retried, whenIdle } from "./chunks";
import { useDeskBridge } from "./quick/deskbridge";
import { usePendingSchedules } from "./schedulecard";
import { QuickCaptureHost, openQuickCapture } from "./atlas/QuickCaptureModal";

/** A chunk that would not load: the build moved under an open page, or its download dropped. */
function isChunkError(message: string): boolean {
  return /dynamically imported|Importing a module script failed|error loading dynamically imported/i.test(message);
}

// One screen per chunk: opening the app downloads the shell and the screen it lands on, not the
// settings, the usage charts and the conversation view as well. The service worker keeps each
// chunk once it has been used, so a screen visited before opens offline too. Every loader is
// retried (see chunks.ts), because a failed chunk on a flaky link is a normal event.
const StartScreen = lazy(retried(() => import("./screens/Start"), (m) => ({ default: m.StartScreen })));
const InboxScreen = lazy(retried(() => import("./screens/Inbox"), (m) => ({ default: m.InboxScreen })));
const BoardScreen = lazy(retried(() => import("./screens/Board"), (m) => ({ default: m.BoardScreen })));
const CompanionScreen = lazy(retried(() => import("./screens/Companion"), (m) => ({ default: m.CompanionScreen })));
const ProposalsScreen = lazy(retried(() => import("./screens/Proposals"), (m) => ({ default: m.ProposalsScreen })));
const SchedulesScreen = lazy(retried(() => import("./screens/Schedules"), (m) => ({ default: m.SchedulesScreen })));
const CalendarScreen = lazy(retried(() => import("./calendar/Calendar"), (m) => ({ default: m.CalendarScreen })));
const CanvasScreen = lazy(retried(() => import("./canvas/CanvasList"), (m) => ({ default: m.CanvasScreen })));
const ArtifactsScreen = lazy(retried(() => import("./artifacts/ArtifactsScreen"), (m) => ({ default: m.ArtifactsScreen })));
const UsageScreen = lazy(retried(() => import("./screens/Usage"), (m) => ({ default: m.UsageScreen })));
const SettingsScreen = lazy(retried(() => import("./screens/Settings"), (m) => ({ default: m.SettingsScreen })));
const HealthScreen = lazy(retried(() => import("./screens/Health"), (m) => ({ default: m.HealthScreen })));
const MemoryScreen = lazy(retried(() => import("./screens/Memory"), (m) => ({ default: m.MemoryScreen })));
const TerminalsScreen = lazy(retried(() => import("./screens/Terminals"), (m) => ({ default: m.TerminalsScreen })));
const BrowserFullScreen = lazy(retried(() => import("./screens/BrowserFull"), (m) => ({ default: m.BrowserFullScreen })));
const HarnessesScreen = lazy(retried(() => import("./screens/Harnesses"), (m) => ({ default: m.HarnessesScreen })));
const PrimitivesScreen = lazy(retried(() => import("./screens/Primitives"), (m) => ({ default: m.PrimitivesScreen })));
const ServicesScreen = lazy(retried(() => import("./screens/Services"), (m) => ({ default: m.ServicesScreen })));
const PageHostScreen = lazy(retried(() => import("./screens/PageHost"), (m) => ({ default: m.PageHostScreen })));
const LoginScreen = lazy(retried(() => import("./screens/Login"), (m) => ({ default: m.LoginScreen })));
const ProjectScreen = chunk(retried(() => import("./project/ProjectScreen"), (m) => ({ default: m.ProjectScreen })));
const ProjectSidebar = chunk(retried(() => import("./project/ProjectSidebar"), (m) => ({ default: m.ProjectSidebar })));
const ProjectTabs = lazy(retried(() => import("./project/phone"), (m) => ({ default: m.ProjectTabs })));
const MainScreen = chunk(retried(() => import("./main/MainScreen"), (m) => ({ default: m.MainScreen })));
const OnboardingScreen = lazy(retried(() => import("./screens/AddModel"), (m) => ({ default: m.OnboardingScreen })));
const SharedDialog = lazy(retried(() => import("./screens/Shared"), (m) => ({ default: m.SharedDialog })));
// Atlas mode's column and centre: one chunk for the frame, each destination a chunk of its own inside.
const AtlasSidebar = lazy(retried(() => import("./atlas/AtlasShell"), (m) => ({ default: m.AtlasSidebar })));
const AtlasScreen = lazy(retried(() => import("./atlas/AtlasShell"), (m) => ({ default: m.AtlasScreen })));
const SharedCanvas = lazy(retried(() => import("./canvas/SharedCanvas"), (m) => ({ default: m.SharedCanvas })));

/** A shared dialog lives at /app/c/<slug>. It is a page of its own, not a screen of the signed-in shell. */
function sharedSlug(): string | null {
  const match = /^\/app\/c\/([^/]+)\/?$/.exec(window.location.pathname);
  return match ? decodeURIComponent(match[1]) : null;
}

function sharedCanvasToken(): string | null {
  const match = /^\/app\/d\/([A-Za-z0-9_-]+)\/?$/.exec(window.location.pathname);
  return match ? match[1] : null;
}

/** The conversation is what the operator opens next, whatever screen they landed on: fetch it while the browser is idle. */
function prefetchSession(): void {
  whenIdle(SessionScreen.prefetch);
}

class ErrorBoundary extends Component<{ children: ReactNode }, { error: Error | null; verdict: "asking" | "dropped" | "stale" | "offline" | null }> {
  state = { error: null as Error | null, verdict: null as "asking" | "dropped" | "stale" | "offline" | null };
  static getDerivedStateFromError(error: Error) {
    return { error, verdict: isChunkError(error.message) ? "asking" : null };
  }
  componentDidCatch(error: Error) {
    if (!isChunkError(error.message)) return;
    // A chunk that will not load after three tries: either the build moved under the page, or a
    // download dropped and left a file the page shares between screens failed for the page's life
    // (see chunks.ts). The first is what the notice says; the second a reload recovers, and the
    // screen is gone either way, so a dropped download reloads by itself, once a minute at most.
    void chunkVerdict(error).then((verdict) => {
      if (verdict === "dropped" && mayReload(sessionStore())) location.reload();
      else this.setState({ verdict });
    });
  }
  render() {
    const { error, verdict } = this.state;
    if (error) {
      if (verdict === "asking") return <div className="empty">{t("common.loading")}</div>;
      // Clearing the error of a chunk would replay the same failure — what recovers it is fetching the
      // page again.
      const chunkFailed = verdict !== null;
      const stale = verdict === "stale";
      return (
        <div className="empty">
          <b>{t(stale ? "app.stale.title" : chunkFailed ? "app.dropped.title" : "app.broken.title")}</b>
          <div>{stale ? t("app.stale.body") : chunkFailed ? t("app.dropped.body") : error.message}</div>
          <button className="btn" onClick={() => (chunkFailed ? location.reload() : this.setState({ error: null, verdict: null }))}>
            {t(chunkFailed ? "app.stale.action" : "common.retry")}
          </button>
        </div>
      );
    }
    return this.props.children;
  }
}

function sessionStore(): Storage | null {
  try {
    return sessionStorage;
  } catch {
    return null;
  }
}

/** The sidebar's width: its default, and the range a drag is held to. The default is the 300 px the
 *  approved design draws; the operator's own drag still wins and is remembered. */
const SIDEBAR_W = 300;
const SIDEBAR_W_MIN = 232;
const SIDEBAR_W_MAX = 360;

export function App() {
  useLang();
  const live = useRoute();
  const wide = useWide();
  // Settings is a page of its own on a desktop: its list of sections stands where the sidebar was, so
  // the shell is not drawn under it. Where the operator was before it opened is kept, for its Back.
  const route = live;
  const beneath = useRef<{ href: string; depth: number } | null>(null);
  if (live.screen !== "settings") beneath.current = { href: window.location.pathname + window.location.search + window.location.hash, depth: historyDepth() };
  // Back goes through the history to where Settings was opened from, however many sections were
  // opened inside it; opened from scratch (a reload, a link from outside) it goes to the mode's home.
  const closeSettings = useCallback(() => {
    const under = beneath.current;
    const now = historyDepth();
    if (under && under.depth < now) window.history.go(under.depth - now);
    else navigate(under?.href ?? modeHome(storedMode(), wide));
  }, [wide]);
  // Which mode the shell is in: the route's, where the route belongs to one, and otherwise the one the
  // operator was last in — Terminals, Settings and the other shared screens keep the column they were
  // opened from. Remembered per device, so a reload or a bare /app opens the same mode again. A bare
  // /app is the landing, not a choice of Agents: it is sent on to the remembered mode (see
  // migrateLegacyLocation) and must not overwrite that memory on its way through.
  const landing = /^\/app\/?$/.test(window.location.pathname);
  const landedHere = useRef(landing && !window.location.hash);
  const restoredView = useRef(false);
  const routeMode = landing ? null : modeOf(route);
  const [lastMode, setLastMode] = useState<Mode>(storedMode);
  useEffect(() => {
    if (routeMode && routeMode !== lastMode) {
      rememberMode(routeMode);
      setLastMode(routeMode);
    }
  }, [routeMode, lastMode]);
  const mode = routeMode ?? lastMode;
  const [picking, setPicking] = useState(false);
  // The palette is open while this is a string: what it starts with typed in (empty from Ctrl K).
  const [palette, setPalette] = useState<string | null>(null);
  // Which project the operator is looking at ("" is all of them). A lens over every list of agents
  // rather than a destination, so it lives in the shell and not in the route.
  const [project, setProject] = useState(storedProject);
  const [switching, setSwitching] = useState(false);
  // "All projects": a desktop's page in the conversation's place, a phone's sheet over the screen.
  const openProjects = useCallback(() => (wide ? navigate(PROJECTS_PAGE) : setSwitching(true)), [wide]);
  const pickProject = useCallback((id: string) => {
    rememberProject(id);
    setProject(id);
  }, []);
  const clearProject = useCallback(() => pickProject(""), [pickProject]);
  // The sidebar: the current mode's column, or folded away with a button in the corner to bring it back.
  const [folded, flipSidebar] = useSidebar(readSidebar, rememberSidebar);
  const [sidebarWidth, setSidebarWidth] = usePaneWidth("sidebar", SIDEBAR_W, SIDEBAR_W_MIN, SIDEBAR_W_MAX);
  const shell = useRef<HTMLDivElement>(null);
  // The drag writes --sidebar-w on the shell itself, which the grid and the fixed column both read;
  // React hears of the width once, when the pointer lets go (see PaneDrag).
  const sidebarDrag = pixelDrag(() => shell.current, "--sidebar-w", () => sidebarWidth, (w) => clampWidth(w, SIDEBAR_W_MIN, SIDEBAR_W_MAX), setSidebarWidth);
  // Unfolding plays the column's entrance once; the attribute is on the shell, so a column drawn by a
  // change of mode or project simply appears.
  const toggleSidebar = useCallback(() => {
    const root = shell.current;
    if (root && folded) {
      root.dataset.unfolding = "";
      window.setTimeout(() => delete root.dataset.unfolding, 300);
    }
    flipSidebar();
  }, [folded, flipSidebar]);
  // An open canvas or artifact is a focus mode. The editor needs the width, and the column beside it
  // was a second left menu next to the canvas's own tools. The corner's unfold button shows the column
  // for this visit only, so the folding the operator chose for every other page is left alone.
  const canvasOpen = (route.screen === "canvas" || route.screen === "artifacts") && !!route.detail;
  const [columnShown, setColumnShown] = useState(false);
  useEffect(() => {
    if (!canvasOpen) setColumnShown(false);
  }, [canvasOpen]);
  const columnFolded = canvasOpen ? !columnShown : folded;
  const sidebarToggle = useCallback(() => (canvasOpen ? setColumnShown((open) => !open) : toggleSidebar()), [canvasOpen, toggleSidebar]);
  const [menu, setMenu] = useState(false);
  const menuButton = useRef<HTMLButtonElement>(null);
  const openPalette = useCallback(() => setPalette(""), []);
  const searchPalette = useCallback((query: string) => setPalette(query), []);
  const offline = useOffline();
  useEffect(prefetchSession, []);
  // In orchestration mode a project, or the main chat from inside one, is what the operator opens
  // next. Fetched ahead, the column and the centre render in the click's own frame; left to the click,
  // both drew their loading fallback first.
  useEffect(() => {
    if (mode === "orchestration") whenIdle(() => (ProjectScreen.prefetch(), ProjectSidebar.prefetch(), MainScreen.prefetch()));
  }, [mode]);
  // Inside Telegram every request carries initData; outside, the browser needs a token or the session cookie.
  const [authed, setAuthed] = useState<boolean | null>(() => (telegram()?.initData ? true : null));
  // Nothing in the app works without a model, so the app asks for one before it shows anything else.
  const [onboarding, setOnboarding] = useState<OnboardingState | null>(null);
  // What this window shows goes to the host from the moment it may ask anything at all.
  useEffect(() => (authed ? startPresence() : undefined), [authed]);
  // The host's events drive the badge and the lists from here on; the polls below are the net under it.
  useEffect(() => (authed ? startEvents() : undefined), [authed]);
  // A tap on a pushed notification while the app is open moves the app instead of opening another;
  // and a device the host forgot is registered again, since the browser still thinks it is.
  useEffect(() => listenForOpen((path) => navigate(path)), []);
  useEffect(() => {
    if (authed) void syncPush();
  }, [authed]);
  useEffect(() => {
    if (!authed) return;
    api
      .get<OnboardingState>("/api/onboarding")
      .then(setOnboarding)
      .catch(() => setOnboarding({ has_model: true } as OnboardingState)); // an older bot has no such route: let the app through
  }, [authed]);
  const notifications = useSummary(!!authed);
  useDeskBridge(!!authed, notifications, showToast);
  useEffect(() => {
    // A desktop window opened by the former Pet switch can survive a web reload. Close it when
    // the signed-in in-app companion takes over, so the operator never gets two mascots.
    if (authed) void window.daedalus?.pet?.(false);
  }, [authed]);
  useAppBadge(notifications.unseen);
  const projects = useProjects();
  const projectList = projects.data ?? [];
  useEffect(() => {
    if (!landedHere.current || restoredView.current || !projects.data || storedMode() !== "orchestration") return;
    restoredView.current = true;
    const view = storedProjectView();
    if (!view) return;
    const project = projects.data.find((item) => item.id === view.project_id);
    if (!project || !project.settings.orchestrator?.enabled) return;
    const destination = project.settings.orchestrator.session_id === view.coordinator_session_id
      ? projectViewPath(view) : projectHome(view.project_id);
    void api.get<{ project_id: string; body: string }>(`/api/projects/${encodeURIComponent(view.project_id)}/scope-revisions/current`)
      .then((goal) => {
        if (goal.project_id !== view.project_id || !goal.body) return;
        // A direct link or a click made while the read was in flight wins over the device preference.
        if (window.location.pathname !== modeHome("orchestration", wide)) return;
        navigate(destination + window.location.search, { replace: true });
        if (destination !== projectViewPath(view)) showToast(t("goal.start.sessionChanged"));
      }).catch(() => { /* Stay on the mode home when the project cannot be verified. */ });
  }, [projects.data, wide, showToast]);
  // The project lens of Agents mode offers the projects that mode lists: none with an orchestrator.
  const agentProjects = projectList.filter((p) => !p.settings.orchestrator?.enabled && !isModeProject(p) && !p.settings.archived);
  // Archived projects of either mode are kept out of every list and offered only under the
  // switcher's fold, which is where they are restored from.
  const archivedProjects = projectList.filter((p) => p.settings.archived && !isModeProject(p));
  // A project removed elsewhere must not leave the shell filtering by something that is gone.
  // So must one that went over to orchestration mode: the Agents list would be empty through its lens.
  useEffect(() => {
    if (project && projects.data && !projects.data.some((p) => p.id === project && !p.settings.orchestrator?.enabled && !p.settings.archived)) pickProject("");
  }, [project, projects.data, pickProject]);
  const waiting = useOrchestrationWaiting();
  // What this installation can do decides what the app offers. Until the answer arrives the nav is the
  // one a server install has: hiding a destination and putting it back a moment later reads as a glitch.
  // A minute rather than five: the mode never changes, but whether a change of the agent's own is
  // waiting for a restart does, and that is a banner the operator should not have to reload to see.
  const caps = useQuery<Capabilities>(authed ? "/api/capabilities" : null, { pollMs: 60000, staleMs: 20000 });
  // The answer is read defensively: a bot too old to have the route, or one that answers something
  // this app does not recognise, must not take the whole shell down over a nav label.
  const selfdev: SelfDevMode = caps.data?.selfdev?.mode ?? "server";
  const proposals = useQuery<{ status: string }[]>(authed && selfdev !== "off" ? "/api/proposals" : null, { pollMs: 60000, staleMs: 30000 });
  // A schedule the agent asks for counts on the Inbox like an unread entry: it waits for the operator
  // there, and a request with no counter anywhere is one nobody answers.
  const waitingSchedules = usePendingSchedules(!!authed);
  // Read as defensively as the capabilities above (see `listOf`): this count is one number in the
  // sidebar, and an answer that was not a list once took the whole shell down with it.
  const counts: Counts = { inbox: notifications.unseen + waitingSchedules.length, changes: listOf(proposals.data).filter((p) => p?.status === "pending").length };
  useShortcuts(openPalette, selfdev);
  const nav = useNav(selfdev, counts, !!authed);
  // The More launcher's Frequent tiles learn from where the operator goes, outside a chat.
  const standingOn = currentId(route.screen, route.detail);
  useRecordVisit(standingOn, !route.session && nav.shown.some((it) => it.id === standingOn));
  // Three more on a desktop: the menu, the sidebar and a new chat, each with a modifier so a text field never eats them.
  useEffect(() => {
    if (!wide) return;
    const onKey = (e: KeyboardEvent) => {
      // Ctrl+\ quits a program in a terminal; the sidebar waits until the terminal loses focus.
      if (insideTerminal(e.target)) return;
      const which = shortcutFor(e);
      if (!which) return;
      e.preventDefault();
      if (which === "menu") setMenu((m) => !m);
      else if (which === "newchat") navigate(pathFor("agents"));
      else sidebarToggle();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [wide, sidebarToggle]);
  // Ctrl , (⌘ , on a Mac) opens Settings, as it does in most desktop programs. By the key's place
  // rather than its letter: on a Russian layout the comma key types "б".
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!(e.ctrlKey || e.metaKey) || e.shiftKey || e.altKey || insideTerminal(e.target)) return;
      if (e.code !== "Comma" && e.key !== ",") return;
      e.preventDefault();
      if (parse().screen !== "settings") navigate(pathFor("settings"));
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, []);

  useEffect(() => {
    if (authed !== null) return;
    api
      .get("/api/auth/me")
      .then(() => setAuthed(true))
      .catch(() => setAuthed(false));
  }, [authed]);

  // The shell is exactly as tall as the browser really shows. dvh is a unit the WebView computes from
  // its own idea of the viewport, which on Android (Telegram's WebView, a soft keyboard, a collapsing
  // URL bar) is taller than the visible area: the page then gets a scroll of its own and the header or
  // the composer is pushed out of sight until the reader drags the whole page back.
  useEffect(() => {
    const vv = window.visualViewport;
    const root = document.documentElement;
    // The tallest visible height seen at this width: a soft keyboard is what takes a large part of
    // it away. A collapsing address bar takes 60 px at most, a keyboard 250 and more.
    let width = 0;
    let tallest = 0;
    const apply = () => {
      const height = vv ? vv.height : window.innerHeight;
      if (height > 0) root.style.setProperty("--vh", `${Math.round(height)}px`);
      // iOS pans the visual viewport over the page when the keyboard opens; a layer fixed to the top
      // of the page follows it down, or its header is above the screen.
      root.style.setProperty("--vv-top", `${Math.round(vv?.offsetTop ?? 0)}px`);
      if (window.innerWidth !== width) {
        width = window.innerWidth;
        tallest = 0;
      }
      tallest = Math.max(tallest, height);
      // With the keyboard up there is no home indicator to keep clear of, and a phone's bottom
      // tabs give their room to what is being typed (styles.css reads this).
      root.dataset.keyboard = height > 0 && tallest - height > 150 ? "open" : "closed";
      // The keyboard on iOS scrolls the page instead of resizing it; put it back.
      if (window.scrollY !== 0) window.scrollTo(0, 0);
    };
    apply();
    vv?.addEventListener("resize", apply);
    vv?.addEventListener("scroll", apply);
    window.addEventListener("resize", apply);
    window.addEventListener("orientationchange", apply);
    return () => {
      vv?.removeEventListener("resize", apply);
      vv?.removeEventListener("scroll", apply);
      window.removeEventListener("resize", apply);
      window.removeEventListener("orientationchange", apply);
    };
  }, []);

  useEffect(() => {
    const tg = telegram();
    migrateLegacyLocation(tg?.initDataUnsafe?.start_param, storedMode(), modeHome("orchestration", wide));
    if (!tg?.initData) {
      // Outside Telegram the system decides, unless the reader picked a scheme (?scheme=dark sticks).
      const wanted = new URLSearchParams(window.location.search).get("scheme");
      try {
        if (wanted === "dark" || wanted === "light") localStorage.setItem("daedalus.scheme", wanted);
        else if (wanted === "auto") localStorage.removeItem("daedalus.scheme");
      } catch {
        /* private mode */
      }
      const mq = window.matchMedia?.("(prefers-color-scheme: dark)");
      const apply = () => applyAppearance();
      apply();
      mq?.addEventListener("change", apply);
      window.addEventListener("daedalus-appearance", apply);
      return () => {
        mq?.removeEventListener("change", apply);
        window.removeEventListener("daedalus-appearance", apply);
      };
    }
    document.documentElement.dataset.tg = "1";
    tg.ready();
    tg.expand();
    // Reopened from the background, the app may come back collapsed: ask for the full height again.
    const onViewport = () => {
      if (!tg.isExpanded) tg.expand();
    };
    tg.onEvent("viewportChanged", onViewport);
    tg.onEvent("activated", onViewport);
    const apply = () => {
      document.documentElement.dataset.scheme = tg.colorScheme;
      for (const [key, value] of Object.entries(tg.themeParams ?? {})) {
        document.documentElement.style.setProperty(`--tg-theme-${key.replace(/_/g, "-")}`, value);
      }
    };
    const paint = () => {
      const bg = getComputedStyle(document.documentElement).getPropertyValue("--bg").trim() || "#000000";
      tg.setHeaderColor?.(bg);
      tg.setBackgroundColor?.(bg);
    };
    const onTheme = () => {
      apply();
      paint();
    };
    apply();
    paint();
    tg.onEvent("themeChanged", onTheme);
    return () => {
      tg.offEvent?.("themeChanged", onTheme);
      tg.offEvent?.("viewportChanged", onViewport);
      tg.offEvent?.("activated", onViewport);
    };
  }, []);

  // A project's focus mode: entering a project's route swaps the column for the project's own and puts
  // the project in the centre. The decision is made here and nowhere else, so every other screen keeps
  // the shell it always had.
  const focusProject = route.screen === "orchestration" ? route.project : null;
  // Orchestration's home on a desktop is the main orchestrator's chat; on a phone, which has no left
  // column, the list the column holds is a page of its own and the home, and the chat is a detail of it.
  const orchestrationList = route.screen === "orchestration" && !focusProject && route.detail === "projects";
  const mainChat = route.screen === "orchestration" && !focusProject && !orchestrationList;
  // A wide window with its column open already holds that list there, so the list's address (a
  // bookmark, a link, a window widened from a phone's size) opens the main chat instead: drawn as a
  // page, it repeated the column beside it and left most of the screen empty. With the column folded
  // (a tablet's default) the page is the only list on screen, and it stays.
  const listInColumn = orchestrationList && wide && !folded;
  useEffect(() => {
    if (listInColumn) navigate(ORCHESTRATION, { replace: true });
  }, [listInColumn]);
  const focusChat = (!!focusProject && (route.page === null || route.page === "s" || route.page === "staff")) || mainChat;
  // Telegram's own back button leaves a detail; the vertical swipe must not close the app mid-chat.
  // Orchestration's list is the mode's top on a phone, as the start screen is Agents'; on a desktop the
  // main chat is, with the list in the column beside it.
  // A page's slug is its address, not a detail under a list: it is a top-level destination.
  // Atlas's destinations are its top level; a page, a drop or a kind under one is the detail.
  const inDetail = !!route.session || (!!route.detail && !orchestrationList && route.screen !== "page" && route.screen !== "companion" && route.screen !== "atlas") || (route.screen === "atlas" && !!route.inner) || !!focusProject || (mainChat && !wide);
  useEffect(() => {
    const tg = telegram();
    if (!tg?.initData || !tg.BackButton) return;
    if (!inDetail) {
      tg.BackButton.hide();
      tg.enableVerticalSwipes?.();
      return;
    }
    const onBack = () => back(focusProject || route.screen === "orchestration" ? ORCHESTRATION_LIST : pathFor(route.screen));
    tg.BackButton.onClick(onBack);
    tg.BackButton.show();
    tg.disableVerticalSwipes?.();
    return () => tg.BackButton?.offClick(onBack);
  }, [inDetail, route.screen, focusProject]);

  // The list screens come back where the reader left them.
  const main = useRef<HTMLDivElement>(null);
  const scrollKey = route.session ? null : `${route.screen}/${route.detail ?? ""}`;
  const lastKey = useRef<string | null>(null);
  useLayoutEffect(() => {
    const el = main.current;
    if (!el) return;
    if (lastKey.current && lastKey.current !== scrollKey) rememberScroll(lastKey.current, el.scrollTop);
    if (scrollKey && lastKey.current !== scrollKey) el.scrollTop = recallScroll(scrollKey);
    lastKey.current = scrollKey;
  }, [scrollKey]);
  useEffect(() => {
    const el = main.current;
    if (!el) return;
    const on = () => {
      if (scrollKey) rememberScroll(scrollKey, el.scrollTop);
    };
    el.addEventListener("scroll", on, { passive: true });
    return () => el.removeEventListener("scroll", on);
  }, [scrollKey]);

  useEffect(() => {
    setMenu(false);
  }, [route.screen, route.session, live.screen]);
  // A window widened past the phone's size has no drawer to leave open behind the desktop's column.
  useEffect(() => {
    if (wide) closeDrawer();
  }, [wide]);

  // Stable, so the Agents list can skip a folder that did not change between two polls: a new
  // function on every render of the shell would defeat every memo below it.
  // A subagent opens beside its leader, in the Subagents tab; its full chat is the tab's own button.
  const open = useCallback((id: string) => navigate(openPathOf(id)), []);
  const closeSession = useCallback(() => back(pathFor("agents")), []);
  const pickBeside = useCallback(() => setPicking(true), []);
  const paletteItems = (): PaletteItem[] => {
    const listed = peek<SessionList>("/api/sessions");
    const sessions = listed?.sessions ?? [];
    const orchestratedSessionPath = (sessionId: string, projectId: string) =>
      listed?.projects.find((p) => p.id === projectId)?.orchestrator?.session_id === sessionId ? projectHome(projectId) : projectSessionPath(projectId, sessionId);
    // The terminals as the last listing left them: the Terminals screen's (with previews) or the
    // full view's. Nothing is fetched for the palette; a terminal opened a second ago may be missing.
    const listing = peek<TerminalList>("/api/terminals?preview=6") ?? peek<TerminalList>("/api/terminals");
    const termEnvs = listing?.envs ?? [];
    const envUp = (name: string) => termEnvs.some((e) => e.env === name && e.available);
    const lens = projectList.find((p) => p.id === project) ?? null;
    const newTerminal = (env: "container" | "host") => async () => {
      const { containerFolder, openFreeTerminal } = await import("./screens/Terminals");
      const place = env === "container" ? containerFolder(lens, sessions) : null;
      const home = termEnvs.find((e) => e.env === "host")?.home;
      await openFreeTerminal(env, env === "container" ? place?.path : home || undefined, place?.projectId ?? null, showToast);
    };
    const terminalItems: PaletteItem[] = [
      ...(listing?.terminals ?? []).filter((r) => r.status === "running").map((r): PaletteItem => ({ id: `t-${r.id}`, group: "go", label: t("term.palette.open", { title: r.title }), hint: r.cwd, icon: "terminal", run: () => navigate(pathFor("terminals", r.id)) })),
      // Before the first listing nothing is known about the environments: offer the container one,
      // which is the one an installation has; the host one only once it is known to answer.
      ...(!listing || envUp("container") ? [{ id: "new-term-container", group: "actions" as const, label: t("term.palette.container"), icon: "terminal" as const, run: () => void newTerminal("container")() }] : []),
      ...(envUp("host") ? [{ id: "new-term-host", group: "actions" as const, label: t("term.palette.host"), icon: "lock" as const, run: () => void newTerminal("host")() }] : []),
    ];
    // Both modes' places are offered whichever mode is open: a project with an orchestrator opens in
    // orchestration mode, a lens is Agents mode's, and each item says which by where it leads.
    const orchestratedIds = new Set(projectList.filter((p) => p.settings.orchestrator?.enabled).map((p) => p.id));
    const projectsOpen = projectList.filter((p) => !p.system && !p.settings.ephemeral && !p.settings.archived);
    return [
      { id: "new-chat", group: "actions", label: t("ph.newchat"), icon: "compose", right: KEYS.newChat, run: () => navigate(pathFor("agents")) },
      { id: "new-agent", group: "actions", label: t("shell.search.newagent"), icon: "plus", run: () => navigate(newAgentPath(project)) },
      { id: "mode", group: "actions", label: t(mode === "agents" ? "mode.to.orchestration" : "mode.to.agents"), icon: mode === "agents" ? "compass" : "bots", run: () => navigate(modeHome(mode === "agents" ? "orchestration" : "agents", wide)) },
      // What the reader's present state calls for comes before the standing entries: the idle list shows
      // only its first few actions, and lifting a lens that is on was pushed off its end by newer ones.
      ...(project ? [{ id: "show-all-projects", group: "actions" as const, label: t("shell.search.showall"), hint: agentProjects.find((p) => p.id === project)?.name, icon: "grid" as const, run: clearProject }] : []),
      ...(mode !== "atlas" ? [{ id: "mode-atlas", group: "actions" as const, label: t("mode.to.atlas"), icon: "atlas" as const, run: () => navigate(ATLAS) }] : []),
      { id: "atlas-capture", group: "actions", label: t("atlas.capture.open"), icon: "download", right: t("atlas.capture.keys"), run: () => openQuickCapture() },
      // Atlas's destinations are places like the screens, offered from any mode.
      ...(["chat", "pages", "people", "timeline", "incoming", "journal", "settings"] as const).map((v): PaletteItem => ({ id: `atlas-${v}`, group: "go", label: t("atlas.palette.go", { place: t(`atlas.place.${v}`) }), icon: "atlas", run: () => navigate(atlasPath(v)) })),
      { id: "main", group: "go", label: t("main.title"), icon: "compass", run: () => navigate(ORCHESTRATION) },
      { id: "new-project", group: "actions", label: t(mode === "orchestration" ? "np.orch.title" : "np.title"), icon: "plus", run: () => openNewProject() },
      { id: "import-session", group: "actions", label: t("imp.palette"), hint: t("imp.entry.hint"), icon: "download", run: () => openImport() },
      { id: "projects", group: "go", label: t("shell.projects"), hint: agentProjects.find((p) => p.id === project)?.name ?? t("shell.projects.all"), icon: "folder", run: () => { if (wide) navigate(PROJECTS_PAGE); else { navigate(pathFor("agents")); setSwitching(true); } } },
      // "Work in {name}" read like opening the project, and quietly narrowed the column instead; the
      // items now say what they do, and the one that lifts a lens is offered while one is on.
      ...agentProjects.map((p): PaletteItem => ({ id: `p-${p.id}`, group: "actions", label: t("projects.lens", { name: p.name }), hint: projectPath(p), icon: "folder", run: () => { pickProject(p.id); navigate(pathFor("agents")); } })),
      ...projectsOpen.map((p): PaletteItem => ({ id: `open-${p.id}`, group: "projects", label: t("focus.palette", { name: p.name }), icon: "conductor", run: () => navigate(projectHome(p.id)) })),
      ...projectsOpen.map((p): PaletteItem => ({ id: `team-${p.id}`, group: "projects", label: t("shell.search.team", { name: p.name }), icon: "bots", run: () => navigate(projectPagePath(p.id, "team")) })),
      ...projectsOpen.map((p): PaletteItem => ({ id: `board-${p.id}`, group: "projects", label: t("shell.search.board", { name: p.name }), icon: "board", run: () => navigate(projectPagePath(p.id, "board")) })),
      // A screen is a place to go, under its own name and, where it has one, the key that goes there.
      ...visibleScreens(SCREENS, selfdev).filter((s) => !nav.hidden.has(s)).map((s): PaletteItem => ({ id: `go-${s}`, group: "go", label: screenTitle(s), icon: ICONS[s], right: goKey(s), run: () => navigate(pathFor(s)) })),
      // A page is a destination like a screen, offered under its own name and glyph.
      ...nav.shown.filter((it) => it.kind === "page").map((it): PaletteItem => ({ id: `go-${it.id}`, group: "go", label: it.title, icon: it.icon, iconPath: it.iconPath, right: t("palette.right.page"), run: () => navigate(it.path) })),
      ...terminalItems,
      // An orchestrated session opens inside its project, not in the Agents list.
      // The leaders first: a helper is found by its name but is not one of the chats to come back to.
      ...[...sessions.filter((s) => !s.metadata?.subagent_of), ...sessions.filter((s) => s.metadata?.subagent_of)].filter((s) => !isModeSession(s)).map((s): PaletteItem => {
        const orchestrated = orchestratedIds.has(s.project_id);
        const run = () => (orchestrated ? navigate(orchestratedSessionPath(s.id, s.project_id)) : open(s.id));
        return { id: `s-${s.id}`, group: "chats", label: s.title, hint: orchestrated ? `${s.project} · ${s.model ?? ""}` : s.project, icon: orchestrated ? "conductor" : "bots", ...chatStatus(s), run, beside: () => besideSession(s.id, run) };
      }),
    ];
  };

  const shared = sharedSlug();
  const canvasToken = sharedCanvasToken();
  if (canvasToken) {
    return <ErrorBoundary><Suspense fallback={<div className="cv-shared-state">{t("common.loading")}</div>}><SharedCanvas token={canvasToken} /></Suspense></ErrorBoundary>;
  }
  if (shared) {
    return (
      <ErrorBoundary>
        <Suspense fallback={<div className="shared"><div className="empty">{t("common.loading")}</div></div>}>
          <SharedDialog slug={shared} />
        </Suspense>
      </ErrorBoundary>
    );
  }

  if (authed === null) return <div className="app"><div className="empty">{t("common.loading")}</div></div>;
  if (authed === false) {
    // Outside the shell on purpose: the shell's wide layout reserves the sidebar's column, and a login page has no sidebar.
    return (
      <Suspense fallback={<div className="gate"><div className="empty">{t("common.loading")}</div></div>}>
        <LoginScreen onDone={() => setAuthed(true)} />
      </Suspense>
    );
  }
  if (onboarding === null) return <div className="app"><div className="empty">{t("common.loading")}</div></div>;
  if (!onboarding.has_model) {
    // Outside the shell, like the login page: the wide shell is a grid whose first column belongs
    // to the sidebar, and a screen drawn in it without one sits beside the sidebar's width of nothing.
    return (
      <>
        <Suspense fallback={<div className="gate"><div className="empty">{t("common.loading")}</div></div>}>
          <OnboardingScreen toast={showToast} onDone={() => setOnboarding({ ...onboarding, has_model: true })} />
        </Suspense>
        <ToastHost />
        <ConfirmHost />
      </>
    );
  }

  const sessionId = route.session;
  let content: ReactNode;
  if (sessionId && wide) {
    // A desktop's conversation is the split view's: the open chat alone, or up to six side by side.
    // A narrower window draws the focused chat only, and the arrangement waits for the width to return.
    content = <SplitView sessionId={sessionId} toast={showToast} onOpen={open} onLeave={closeSession} onSplit={pickBeside} Boundary={ErrorBoundary} />;
  } else if (sessionId) {
    content = (
      <ErrorBoundary key={sessionId}>
        <SessionScreen id={sessionId} onBack={closeSession} onOpen={open} toast={showToast} leaveForOrchestration />
      </ErrorBoundary>
    );
  } else {
    content = (
      <ErrorBoundary key={route.screen}>
        {route.screen === "agents" && <StartScreen onOpen={open} toast={showToast} project={project} projects={agentProjects} onPickProject={pickProject} />}
        {route.screen === "companion" && <CompanionScreen tab={route.detail} onOpen={open} toast={showToast} />}
        {route.screen === "inbox" && <InboxScreen onOpen={open} toast={showToast} />}
        {route.screen === "board" && <BoardScreen onOpen={open} toast={showToast} selected={route.detail} project={projectList.find((p) => p.id === project) ?? null} projects={projectList} query={route.query} />}
        {route.screen === "changes" &&
          (selfdev === "off" ? (
            // In a screen of its own so it takes the page's height and sits in its middle, as every
            // other lone empty state does, rather than as two lines at the top of a blank page.
            <div className="screen">
              <div className="empty">
                <b>{t("app.selfdev.off.title")}</b>
                <div>{t("app.selfdev.off.body")}</div>
              </div>
            </div>
          ) : (
            <ProposalsScreen toast={showToast} selected={route.detail} />
          ))}
        {route.screen === "schedules" && <SchedulesScreen toast={showToast} onOpen={open} selected={route.detail} />}
        {route.screen === "calendar" && <CalendarScreen toast={showToast} query={route.query} />}
        {route.screen === "canvas" && <CanvasScreen toast={showToast} selected={route.detail} />}
        {route.screen === "artifacts" && <ArtifactsScreen toast={showToast} selected={route.detail} />}
        {route.screen === "terminals" && <TerminalsScreen detail={route.detail} query={route.query} toast={showToast} project={project} projects={projectList} />}
        {route.screen === "browser" && route.detail && <BrowserFullScreen id={route.detail} toast={showToast} />}
        {route.screen === "services" && <ServicesScreen onOpen={open} toast={showToast} />}
        {route.screen === "page" && route.detail && <PageHostScreen slug={route.detail} toast={showToast} />}
        {route.screen === "harnesses" && <HarnessesScreen toast={showToast} />}
        {route.screen === "primitives" && <PrimitivesScreen />}
        {route.screen === "memory" && <MemoryScreen toast={showToast} />}
        {route.screen === "usage" && <UsageScreen onOpen={open} />}
        {route.screen === "health" && <HealthScreen toast={showToast} />}
        {route.screen === "settings" && <SettingsScreen toast={showToast} section={route.detail} onClose={closeSettings} />}
        {mainChat && <MainScreen toast={showToast} />}
        {orchestrationList && !listInColumn && <OrchestrationList onProjects={() => setSwitching(true)} />}
        {route.screen === "atlas" && <AtlasScreen route={route} toast={showToast} />}
        {focusProject !== null &&
          (!route.project ? (
            <div className="empty"><b>{t("team.noproject")}</b></div>
          ) : (
            <ProjectScreen projectId={route.project} page={route.page} inner={route.inner} toast={showToast} wide={wide} />
          ))}
      </ErrorBoundary>
    );
  }

  // Inside a project the main orchestrator stays one click away, pinned above the project's column.
  const pinned = <MainEntry current={false} />;
  // A terminal full screen takes the column the way a conversation does: no scrolling page around it
  // and, on a phone, no tab bar under it. So does a custom page, which scrolls inside its own frame.
  const terminalOpen = (route.screen === "terminals" || route.screen === "browser" || route.screen === "page") && !!route.detail;
  // A project on a phone keeps a bar of its own: four tabs and a More (project/phone.tsx); a session
  // inside it is a detail with a back of its own and no bar under it. Everywhere else a phone has no
  // bottom bar at all: the destinations are in the drawer, which every top bar's hamburger opens.
  const projectBar = !wide && focusProject ? phoneTab(focusView(route.page, route.inner)) : null;
  if (wide && route.screen === "settings") {
    // A page that takes the window: the list of its sections is where the sidebar was. The layers
    // that belong to the whole app (toasts, the palette, a pairing request) stay over it.
    return (
      <div ref={shell} className="settings-shell">
        <MaintenanceNotice />
        {offline && <div className="offline-strip" role="status">{t("app.offline")}</div>}
        <Suspense fallback={<div className="empty">{t("common.loading")}</div>}>{content}</Suspense>
        {palette !== null && <Palette items={paletteItems} initialQuery={palette} onClose={() => setPalette(null)} />}
        <NotificationToasts />
        <PairingHost />
        {/* The companion stays on the screen: Appearance is where it is switched on, and seen. */}
        <PetHost needsReply={notifications.needs_you > 0} activity={route.screen} />
        <UpdateHost />
        <ToastHost />
        <ConfirmHost />
      </div>
    );
  }
  return (
    <div ref={shell} className={`app ${projectBar ? "project-phone" : ""} ${canvasOpen ? "focus-mode" : ""} ${wide && columnFolded ? "sidebar-folded" : ""}`} style={wide ? { ["--sidebar-w" as string]: `${columnFolded ? 0 : sidebarWidth}px` } : undefined}>
      {wide && (
        <SidebarFrame value={{ mode, screen: live.screen, detail: live.detail, waiting, nav, menuOpen: menu, onMenu: () => setMenu((m) => !m), menuButton, onToggle: sidebarToggle, onPalette: openPalette }}>
        {columnFolded ? <div className="sidebar-corner"><UnfoldButton onToggle={sidebarToggle} /></div> : (
        <div className="desktop-column">
      {focusProject && (
        <ErrorBoundary key={focusProject}>
        <Suspense fallback={<nav className="sidebar project-sidebar" />}>
          <ProjectSidebar
            projectId={focusProject}
            view={focusView(route.page, route.inner)}
            terminal={route.page === "terminals" ? route.query.get("t") : null}
            toast={showToast}
            pinned={pinned}
          />
        </Suspense>
        </ErrorBoundary>
      )}
      {!focusProject && mode === "orchestration" && <OrchestrationSidebar onMain={mainChat} />}
      {!focusProject && mode === "atlas" && (
        <Suspense fallback={<nav className="sidebar atlas-sidebar" />}>
          <AtlasSidebar view={route.screen === "atlas" ? route.detail : null} />
        </Suspense>
      )}
      {!focusProject && mode === "agents" && (
        <Sidebar
          session={sessionId}
          projects={agentProjects}
          project={project}
          onProjects={openProjects}
          onClearProject={clearProject}
          onOpen={open}
          toast={showToast}
        />
      )}
        <PaneHandle side="right" drag={sidebarDrag} />
        </div>
        )}
        </SidebarFrame>
      )}
      {wide && menu && <NavMenu current={currentId(route.screen, route.detail)} nav={nav} selfdev={selfdev} onClose={() => setMenu(false)} opener={menuButton.current} onSearchAll={searchPalette} />}
      <div ref={main} className={`main ${sessionId || focusChat || terminalOpen || canvasOpen ? "chat-open" : ""}`}>
        <MaintenanceNotice />
        {offline && <div className="offline-strip" role="status">{t("app.offline")}</div>}
        <ChangeStrip caps={caps} />
        <Suspense fallback={<div className="empty">{t("common.loading")}</div>}>{content}</Suspense>
      </div>
      {palette !== null && <Palette items={paletteItems} initialQuery={palette} onClose={() => setPalette(null)} />}
      {switching && <ProjectSwitcher projects={agentProjects} archived={archivedProjects} current={project} onPick={pickProject} onClose={() => setSwitching(false)} toast={showToast} />}
      {/* A project just made has no chat yet: its folder opens in the sidebar so it is seen at once.
          It used to become the lens as well, which narrowed the whole column to one empty project and
          left the operator thinking every other chat was gone. Now it only opens its folder, and a
          lens on some other project is lifted so the new folder is not hidden behind it. */}
      <NewProjectHost mode={mode === "orchestration" ? "orchestration" : "agents"} toast={showToast} onCreated={(created) => { rememberFolder(created.id, true); if (project && project !== created.id) clearProject(); }} />
      <ImportHost />
      <QuickCaptureHost toast={showToast} />
      {projectBar?.bar && focusProject && (
        <ErrorBoundary key={`tabs-${focusProject}`}>
          <Suspense fallback={<nav className="project-tabs" aria-hidden />}>
            <ProjectTabs projectId={focusProject} current={projectBar.tab} />
          </Suspense>
        </ErrorBoundary>
      )}
      {!wide && <AppDrawer mode={mode} nav={nav} waiting={waiting} selfdev={selfdev} onPalette={openPalette} onSearchAll={searchPalette} mainOpen={mainChat}
        session={sessionId} projects={agentProjects} project={project} onProjects={() => setSwitching(true)} onClearProject={clearProject} onOpen={open} toast={showToast} />}
      {picking && sessionId && <SessionPicker title={t("app.beside.title")} exclude={sessionId} onPick={(id) => { if (!openBeside(id)) showToast(t("split.full")); setPicking(false); }} onClose={() => setPicking(false)} />}
      <NotificationToasts />
      <PairingHost />
      <PetHost needsReply={notifications.needs_you > 0} activity={route.screen} />
      <UpdateHost />
      <SchedulesDialogHost onOpenSession={open} />
      <ToastHost />
      <ConfirmHost />
    </div>
  );
}

/** How deep in the app's own history the current entry is (the router writes it on every entry). */
function historyDepth(): number {
  return (window.history.state as { d?: number } | null)?.d ?? 0;
}

/** The unseen count on the installed app's icon, where the platform draws one. */
function useAppBadge(unseen: number): void {
  useEffect(() => {
    const nav = navigator as Navigator & { setAppBadge?: (n?: number) => Promise<void>; clearAppBadge?: () => Promise<void> };
    // Refused outside an installed app on some platforms; a badge is a courtesy, never an error.
    const done = unseen > 0 ? nav.setAppBadge?.(unseen) : nav.clearAppBadge?.();
    done?.catch(() => undefined);
  }, [unseen]);
}

/** Whether the layout is the wide one (the sidebar beside the screen): the same breakpoint as the stylesheet. */
function useWide(): boolean {
  return useMedia("(min-width: 1024px)");
}
