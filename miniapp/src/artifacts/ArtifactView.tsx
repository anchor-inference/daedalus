// One artifact open: a compact bar (back, the title with its menu, its version and the versions
// drawer, sharing, and the holder's own controls) over the artifact itself. A page is one sandboxed
// frame that fills the view; a design is the infinite canvas of its artboards and elements, which
// carries Export and Share in its own top row. The view follows the live
// version as the agent writes it (the `artifact.changed` event), and an older version is shown read
// only over it from the versions drawer, with Restore.
//
// What holds the viewer is the artifacts page or the chat's Artifacts tab; it knows neither, only the
// exits it is given. Beside a chat it also tells the chat's composer what is on screen (the view
// context, viewcontext.ts), and a comment sent to the agent from it goes to that chat.

import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { api, ApiError } from "../api";
import { useEvent, useStreamUp } from "../events";
import { Icon } from "../icons";
import { locale, plural, t } from "../i18n";
import { invalidate } from "../store";
import { errorText } from "../ui";
import { Sheet, useMedia } from "../ui/index";
import { Button, IconButton, OverflowMenu, type MenuItem } from "../ui/primitives";
import { saveBlob } from "../linkexport";
import { navigate } from "../router";
import { relTimeLong } from "../format";
import { type BridgeError } from "./bridge";
import { useCommentFlow, type CommentFlow } from "./Comments";
import { DesignCanvas, type CanvasProbe, type Editing } from "./DesignCanvas";
import { ConflictError, type Notice, type Transport } from "./editor";
import { Embed } from "./canvas/Embed";
import { INDEX_FILE, readCanvas, type CanvasElement } from "./canvas/doc";
import { ExportMenu, type ExportWhere } from "./ExportMenu";
import { failureOf, runExport } from "./exporting";
import { ShareMenu } from "./ShareMenu";
import { PageView } from "./PageView";
import { ViewTracker, attachTracker, countEdit, editsOf, type ContextParts } from "./viewcontext";
import { fileName, frameSrc, typeIcon, type Artifact, type ArtifactDetail, type FrameAnswer, type Version, type VersionFile } from "./model";
import "./artifacts.css";

/** Where the viewer leaves for: back to what opened it, and away from an artifact deleted under it. */
export type ViewerExits = { back: () => void; gone: () => void };

export type ArtifactViewProps = {
  id: string;
  exits: ViewerExits;
  toast: (message: string) => void;
  /** A column narrower than a page (the chat's panel): the bar keeps icons only and the versions are a sheet. */
  narrow?: boolean;
  /** More at the end of the bar: the holder's own controls. */
  tools?: ReactNode;
  /** The chat the viewer is open beside (or was opened from): a comment sent to the agent goes there. */
  sessionId?: string | null;
  /** The viewer stands beside that chat's composer, which then sends what it shows with each message. */
  context?: boolean;
};

/** One version of the artifact, ready to draw: its files, the base its frames load from and, for a
 *  design, its index (canvas.json) as text. `base` is empty when the installation has no services
 *  address to serve frames from (`noDoor`). */
type Loaded = { version: Version; files: VersionFile[]; base: string; canvas: string | null; missingIndex: boolean; noDoor: boolean };

/** A frame base the host signed is good until it expires; one asked for again a minute early. */
const BASE_MARGIN_MS = 60_000;

function expiry(value: string | number): number {
  if (typeof value === "number") return value < 1e12 ? value * 1000 : value;
  const parsed = Date.parse(value);
  return Number.isFinite(parsed) ? parsed : 0;
}

/** A design without an index still shows what it has: its pages side by side in one row. */
function looseCanvas(files: readonly VersionFile[]): string {
  const pages = files.filter((file) => /\.html?$/i.test(file.path));
  return JSON.stringify({ v: 2, boards: Object.fromEntries(pages.map((file, index) => [file.path, { x: index * (1280 + 80), y: 0, w: 1280, h: 800, title: fileName(file.path) }])), elements: {} });
}

/** Whether the host refused a frame because it has no services address: a setting to make, not a fault. */
function needsDoor(error: unknown): boolean {
  return error instanceof ApiError && error.status === 409 && error.data.error === "needs_door";
}

async function loadVersion(id: string, type: string, n: number | null, base: { url: string; until: number } | null): Promise<{ loaded: Loaded; artifact: Artifact; base: { url: string; until: number } | null }> {
  const query = n === null ? "" : `?version=${n}`;
  const detail = await api.get<ArtifactDetail>(`/api/artifacts/${encodeURIComponent(id)}${query}`);
  let frame = base;
  if (!frame || frame.until - BASE_MARGIN_MS < Date.now()) {
    try {
      const answer = await api.get<FrameAnswer>(`/api/artifacts/${encodeURIComponent(id)}/frame${query}`);
      frame = { url: answer.base.endsWith("/") ? answer.base : `${answer.base}/`, until: expiry(answer.expires_at) };
    } catch (error) {
      // A design nobody wrote yet has no frame to sign and needs none: its canvas starts empty.
      if (!needsDoor(error) && detail.version.n === 0 && (detail.artifact.type || type) === "design") return { loaded: { version: detail.version, files: [], base: "", canvas: looseCanvas([]), missingIndex: false, noDoor: false }, artifact: detail.artifact, base: null };
      if (!needsDoor(error)) throw error;
      // The artifact is still listed with its versions; only its frames have nowhere to load from.
      return { loaded: { version: detail.version, files: detail.version.files ?? [], base: "", canvas: null, missingIndex: false, noDoor: true }, artifact: detail.artifact, base: null };
    }
  }
  const files = detail.version.files ?? [];
  let canvas: string | null = null;
  let missingIndex = false;
  if ((detail.artifact.type || type) === "design") {
    if (files.some((file) => file.path === INDEX_FILE)) {
      canvas = await api.getText(`/api/artifacts/${encodeURIComponent(id)}/file/${INDEX_FILE}${query}`);
      if (!readCanvas(canvas)) {
        missingIndex = true;
        canvas = looseCanvas(files);
      }
    } else {
      // A design nobody wrote yet is an empty canvas the operator can start on; one with pages and
      // no index shows the pages.
      missingIndex = files.length > 0;
      canvas = looseCanvas(files);
    }
  }
  return { loaded: { version: detail.version, files, base: frame.url, canvas, missingIndex, noDoor: false }, artifact: detail.artifact, base: frame };
}

/** The chip's words for what is on screen: the artboard in hand, else the artifact. */
function summarize(parts: ContextParts) {
  return { title: parts.label || "", count: parts.selected?.length ?? 0 };
}

export function ArtifactView({ id, exits, toast, narrow: column = false, tools, sessionId = null, context = false }: ArtifactViewProps) {
  const phone = useMedia("(max-width: 1023px)");
  const narrow = phone || column;
  const exitsRef = useRef(exits);
  exitsRef.current = exits;
  const [artifact, setArtifact] = useState<Artifact | null>(null);
  const [live, setLive] = useState<Loaded | null>(null);
  const [failure, setFailure] = useState("");
  const [older, setOlder] = useState<{ n: number; loaded: Loaded | null } | null>(null);
  const [versionsOpen, setVersionsOpen] = useState(false);
  const [title, setTitle] = useState("");
  const [pageErrors, setPageErrors] = useState<BridgeError[]>([]);
  const liveBase = useRef<{ url: string; until: number } | null>(null);
  const loading = useRef(0);
  /** What the viewer shows now: the version and the base its frames load from. */
  const onScreen = useRef({ n: -1, base: "" });
  const versionsRefresh = useRef<() => void>(() => undefined);
  const registerVersions = useCallback((refresh: () => void) => { versionsRefresh.current = refresh; }, []);

  const reload = useCallback(async () => {
    const ticket = ++loading.current;
    try {
      const result = await loadVersion(id, artifact?.type ?? "", null, liveBase.current);
      if (ticket !== loading.current) return;
      liveBase.current = result.base;
      setArtifact(result.artifact);
      if (document.activeElement?.classList.contains("af-title") !== true) setTitle(result.artifact.title);
      // The same version from the same base (an event for a rename, a stream that came back) keeps
      // the frames as they are rather than handing the canvas a new object to compare.
      if (result.loaded.version.n !== onScreen.current.n || result.loaded.base !== onScreen.current.base) {
        onScreen.current = { n: result.loaded.version.n, base: result.loaded.base };
        setLive(result.loaded);
      }
      setFailure("");
    } catch (error) {
      if (ticket !== loading.current) return;
      if (error instanceof ApiError && error.status === 404 && artifact) {
        toast(t("artifacts.gone"));
        exitsRef.current.gone();
        return;
      }
      setFailure(errorText(error));
    }
  }, [artifact, id, toast]);

  const reloadRef = useRef(reload);
  reloadRef.current = reload;
  useEffect(() => {
    setArtifact(null);
    setLive(null);
    setOlder(null);
    setFailure("");
    liveBase.current = null;
    onScreen.current = { n: -1, base: "" };
    void reloadRef.current();
  }, [id]);

  useEvent(["artifact.changed"], (event) => {
    const payload = event.payload as { id?: string; version?: number; change?: string };
    if (payload.id !== id) return;
    if (payload.change === "deleted") {
      invalidate("/api/artifacts");
      toast(t("artifacts.gone"));
      exitsRef.current.gone();
      return;
    }
    invalidate("/api/artifacts");
    void reloadRef.current();
    versionsRefresh.current();
  }, [id]);
  // The event is live only: a stream that comes back may have missed some. Only a return counts; the
  // stream being up when the viewer opens is the load it already made.
  const up = useStreamUp();
  const wasUp = useRef(up);
  useEffect(() => {
    if (up && !wasUp.current) void reloadRef.current();
    wasUp.current = up;
  }, [up]);

  // The base the host signed expires. A frame already loaded does not care, but one mounted later
  // (an artboard scrolled into view) would load from a dead address, so a fresh base is asked for a
  // minute before; the frames move to it once, which is a reload every half a day at most.
  useEffect(() => {
    const until = liveBase.current?.until ?? 0;
    if (!live || !until) return;
    const timer = window.setTimeout(() => void reloadRef.current(), Math.max(30_000, until - BASE_MARGIN_MS - Date.now()));
    return () => window.clearTimeout(timer);
  }, [live]);

  useEffect(() => setPageErrors([]), [live?.version.n]);

  const showVersion = useCallback(async (n: number | null) => {
    if (n === null || (artifact && n === artifact.version)) {
      setOlder(null);
      return;
    }
    setOlder({ n, loaded: null });
    try {
      const result = await loadVersion(id, artifact?.type ?? "", n, null);
      setOlder((current) => (current && current.n === n ? { n, loaded: result.loaded } : current));
    } catch (error) {
      toast(errorText(error));
      setOlder(null);
    }
  }, [artifact, id, toast]);

  async function restore(n: number) {
    try {
      // No toast for it: the bar's version and the drawer's new row say it happened.
      await api.post<{ version: Version }>(`/api/artifacts/${encodeURIComponent(id)}/restore`, { version: n });
      setOlder(null);
      invalidate("/api/artifacts");
      await reloadRef.current();
      versionsRefresh.current();
    } catch (error) { toast(errorText(error)); }
  }

  async function rename(next: string) {
    const clean = next.trim();
    if (!artifact || !clean || clean === artifact.title) {
      setTitle(artifact?.title ?? "");
      return;
    }
    try {
      const saved = await api.patch<Artifact>(`/api/artifacts/${encodeURIComponent(id)}`, { title: clean });
      setArtifact((current) => (current ? { ...current, ...saved } : saved));
      setTitle(saved.title);
      invalidate("/api/artifacts");
    } catch (error) {
      setTitle(artifact.title);
      toast(errorText(error));
    }
  }

  // How the editor reads and writes this artifact's artboards. A refusal that names a conflict is
  // the one failure it handles itself; every other is the save's to report.
  const transport = useMemo<Transport>(() => ({
    read: (path, version) => api.getText(`/api/artifacts/${encodeURIComponent(id)}/file/${path.split("/").map(encodeURIComponent).join("/")}?version=${version}`),
    publish: async (base, files) => {
      try {
        const answer = await api.post<{ version: Version }>(`/api/artifacts/${encodeURIComponent(id)}/publish`, { base_version: base, files });
        return { version: answer.version.n, files: answer.version.files ?? [] };
      } catch (error) {
        if (error instanceof ApiError && error.status === 409 && error.data.error === "conflict") {
          throw new ConflictError(Number(error.data.live_version) || 0, Array.isArray(error.data.files) ? error.data.files.map(String) : []);
        }
        throw error;
      }
    },
  }), [id]);
  const onPublished = useCallback(() => {
    invalidate("/api/artifacts");
    void reloadRef.current();
    versionsRefresh.current();
  }, []);
  const notify = useCallback((notice: Notice) => toast(t(`artifacts.edit.notice.${notice}`)), [toast]);
  const liveVersion = live?.version.n ?? 0;
  const onEdited = useCallback(() => countEdit(id), [id]);
  const editing = useMemo<Editing>(() => ({ transport, version: liveVersion, onPublished, notify, onEdited }), [liveVersion, notify, onEdited, onPublished, transport]);

  const commentable = artifact?.type === "design" || artifact?.type === "page";
  const comments = useCommentFlow(id, sessionId, toast, commentable);
  const [pageCommenting, setPageCommenting] = useState(false);
  useEffect(() => setPageCommenting(false), [id]);

  // What is on screen, read when a message goes and when the export menu opens.
  const probe = useMemo<CanvasProbe>(() => ({ read: null, touch: () => undefined }), []);
  const pageSaid = useRef({ words: "" });
  const tracker = useMemo(() => new ViewTracker(summarize), []);
  probe.touch = () => tracker.touch();
  const shownRef = useRef({ artifact, live, pageErrors });
  shownRef.current = { artifact, live, pageErrors };
  useEffect(() => {
    tracker.setReader(() => {
      const { artifact: now, live: loaded, pageErrors: failed } = shownRef.current;
      if (!now || !loaded || loaded.version.n === 0) return null;
      const base = { artifactId: now.id, version: loaded.version.n, edits: editsOf(now.id) };
      if (now.type === "design") {
        const state = probe.read?.();
        if (!state) return null;
        return { ...base, mode: state.mode, page: state.page, visible: state.visible, selected: state.selected, selection: state.selection, words: state.words, dirty: state.dirty, errors: state.errors, label: state.boardName || now.title };
      }
      const file = loaded.files.find((item) => item.path === "index.html")?.path ?? loaded.files.find((item) => /\.html?$/i.test(item.path))?.path ?? "index.html";
      return { ...base, mode: "page", visible: [file], words: pageSaid.current.words, dirty: false, errors: failed.map((item) => ({ path: file, message: item.message })), label: now.title };
    });
    return () => tracker.setReader(null);
  }, [probe, tracker]);
  useEffect(() => { tracker.touch(); });
  useEffect(() => (context && sessionId ? attachTracker(sessionId, tracker) : undefined), [context, sessionId, tracker]);
  const exportWhere = useCallback((): ExportWhere => {
    const state = probe.read?.();
    return { board: state?.board ?? null, boardName: state?.boardName ?? "", page: state?.page ?? null, chosen: state?.elements ?? [] };
  }, [probe]);

  /** One artboard saved as a picture, from the icon on its name; or with `part`, from the panel,
   *  as a picture or an SVG, and cut to one of its elements when `part` names one. */
  const download = useCallback((path: string, part?: { format: "png" | "svg"; element?: string }) => {
    const format = part?.format ?? "png";
    const body = { format, paths: [path], ...(format === "png" ? { scale: 2 } : {}), ...(part?.element ? { element: part.element } : {}) };
    runExport(id, body, `${fileName(path)}.${format}`)
      .then((made) => saveBlob(made.blob, made.name))
      .catch((error) => {
        const failure = failureOf(error);
        toast(failure.kind === "no_browser" ? t("artifacts.export.error.nobrowser") : failure.kind === "render" ? t("artifacts.export.error.render", { detail: failure.detail }) : failure.detail);
      });
  }, [id, toast]);

  // Asking the agent about what is chosen is writing to the chat with the artifact beside it: the
  // composer there already sends what the viewer shows. Away from a chat the artifact is first
  // opened beside the one it belongs to.
  const chat = sessionId ?? artifact?.session_id ?? null;
  const ask = useMemo(() => {
    if (!chat) return undefined;
    return () => {
      const focusComposer = () => document.querySelector<HTMLElement>(".composer-box .composer-field")?.focus();
      if (context) { focusComposer(); return; }
      navigate(`/app/agents/${encodeURIComponent(chat)}?panel=artifacts&artifact=${encodeURIComponent(id)}`);
      window.setTimeout(focusComposer, 400);
    };
  }, [chat, context, id]);
  const embed = useCallback((element: CanvasElement) => <Embed artifact={element.artifact} />, []);

  async function remove() {
    try {
      await api.delete(`/api/artifacts/${encodeURIComponent(id)}`);
      invalidate("/api/artifacts");
      exitsRef.current.gone();
    } catch (error) { toast(errorText(error)); }
  }

  if (!artifact || !live) {
    return (
      <div className={`af-viewer ${column ? "narrow" : ""}`}>
        <div className="af-bar"><IconButton icon="back" label={t("artifacts.back")} onClick={exits.back} /><span className="af-bar-gap" />{tools}</div>
        <div className="af-loading" role={failure ? "alert" : "status"}>
          {failure ? <><span>{failure}</span><Button size="sm" onClick={() => void reload()}>{t("common.retry")}</Button></> : t("common.loading")}
        </div>
      </div>
    );
  }

  const shown = older?.loaded ?? null;
  const design = artifact.type === "design";
  const exportable = live.version.n > 0 && live.files.length > 0;
  const more: MenuItem[] = [
    { label: t("artifacts.rename"), icon: "pen", onSelect: () => { const field = document.querySelector<HTMLInputElement>(`[data-artifact="${artifact.id}"] .af-title`); field?.focus(); field?.select(); } },
    { label: t("artifacts.versions"), icon: "clock", onSelect: () => setVersionsOpen(true) },
    "-",
    { label: t("common.delete"), icon: "trash", danger: true, onSelect: () => void remove() },
  ];
  const exportMenu = exportable ? <ExportMenu artifactId={artifact.id} type={artifact.type} title={artifact.title} where={exportWhere} narrow={narrow} iconOnly={design} /> : null;
  const shareMenu = live.version.n > 0 ? <ShareMenu artifactId={artifact.id} version={artifact.version} shared={!!artifact.shared} narrow={narrow && !design} toast={toast} small={design} onShared={(shared) => setArtifact((now) => (now ? { ...now, shared } : now))} /> : null;
  return (
    <div className={`af-viewer ${versionsOpen ? "versions-open" : ""} ${column ? "narrow" : ""}`} data-own-keys="" data-artifact={artifact.id}>
      <header className="af-bar">
        <IconButton icon="back" label={t("artifacts.back")} onClick={exits.back} />
        <input
          className="af-title"
          aria-label={t("artifacts.title")}
          value={title}
          maxLength={160}
          onChange={(event) => setTitle(event.target.value)}
          onBlur={(event) => void rename(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter") (event.target as HTMLInputElement).blur();
            if (event.key === "Escape") { setTitle(artifact.title); (event.target as HTMLInputElement).blur(); }
          }}
        />
        <OverflowMenu items={more} label={t("artifacts.more")} small />
        <button type="button" className="af-version" aria-pressed={versionsOpen} aria-label={t("artifacts.versions")} title={t("artifacts.version.live", { n: artifact.version })} data-action="versions" onClick={() => setVersionsOpen((open) => !open)}>
          <Icon name="clock" size={12} />{t("artifacts.version.short", { n: artifact.version })}
        </button>
        {artifact.shared && <span className="af-shared-mark" role="img" aria-label={t("artifacts.shared")} title={t("artifacts.shared")}><Icon name="link" size={12} /></span>}
        {artifact.type !== "design" && pageErrors.length > 0 && (
          <span className="af-bar-error" role="status" title={pageErrors.map((item) => item.message).join("\n")}>
            <Icon name="alert" size={14} /><span className="af-bar-word">{plural("artifacts.errors", pageErrors.length)}</span>
          </span>
        )}
        <span className="af-bar-gap" />
        {artifact.type === "page" && live.version.n > 0 && !live.noDoor && (
          <Button variant="quiet" icon="chat" aria-pressed={pageCommenting} aria-label={t("artifacts.comments.mode")} title={t("artifacts.comments.mode")} onClick={() => setPageCommenting((on) => !on)} data-action="page-comments">
            <span className="af-bar-word">{t("artifacts.comments")}</span>
          </Button>
        )}
        {!design && exportMenu}
        {!design && shareMenu}
        {tools}
      </header>
      <div className="af-stage-wrap">
        <div className="af-body">
          {(live.version.n === 0 || !live.files.length) && !design ? (
            <div className="af-empty">
              <Icon name={typeIcon(artifact.type)} size={20} />
              <b>{t("artifacts.empty.version")}</b>
              <span>{t("artifacts.empty.version.body")}</span>
            </div>
          ) : (
            <Content artifact={artifact} loaded={live} narrow={narrow} editing={editing} comments={commentable ? comments : undefined} probe={probe} actions={<>{exportMenu}{shareMenu}</>} onAsk={ask} onDownload={exportable ? download : undefined} embed={embed} pageCommenting={pageCommenting} onPageWords={(text) => { pageSaid.current.words = text; }} onPageError={(error) => setPageErrors((current) => [...current, error].slice(-20))} />
          )}
          {older && (
            <div className="af-older" aria-label={t("artifacts.older.label", { n: older.n })}>
              <div className="af-banner" role="status">
                <Icon name="eye" size={16} />
                <span>{shown ? t("artifacts.older.at", { n: older.n, time: relTimeLong(shown.version.created_at) }) : t("common.loading")}</span>
                <Button size="sm" onClick={() => setOlder(null)}>{t("artifacts.older.back")}</Button>
                <Button size="sm" variant="primary" icon="undo" disabled={!shown} onClick={() => void restore(older.n)}>{t("artifacts.restore")}</Button>
              </div>
              {shown && <Content key={`v${older.n}`} artifact={artifact} loaded={shown} narrow={narrow} />}
            </div>
          )}
        </div>
        {versionsOpen && (
          <Versions
            id={id}
            current={artifact.version}
            selected={older?.n ?? null}
            sheet={narrow}
            hidden={narrow && older !== null}
            onSelect={(n) => void showVersion(n)}
            onClose={() => { setVersionsOpen(false); setOlder(null); }}
            register={registerVersions}
          />
        )}
      </div>
    </div>
  );
}

type ContentProps = {
  artifact: Artifact;
  loaded: Loaded;
  narrow: boolean;
  editing?: Editing;
  comments?: CommentFlow;
  probe?: CanvasProbe;
  actions?: ReactNode;
  onAsk?: () => void;
  onDownload?: (path: string, part?: { format: "png" | "svg"; element?: string }) => void;
  embed?: (element: CanvasElement) => ReactNode;
  pageCommenting?: boolean;
  onPageWords?: (text: string) => void;
  onPageError?: (error: BridgeError) => void;
};

/** `editing`, `comments`, `probe` and the canvas's actions are handed in for the live version only:
 *  an older one is looked at, never written, commented on or reported to the chat. */
function Content({ artifact, loaded, narrow, editing, comments, probe, actions, onAsk, onDownload, embed, pageCommenting = false, onPageWords, onPageError }: ContentProps) {
  if (loaded.noDoor) {
    return (
      <div className="af-empty af-nodoor" role="status">
        <Icon name="globe" size={20} />
        <b>{t("artifacts.nodoor.title")}</b>
        <span>{t("artifacts.nodoor.body")}</span>
      </div>
    );
  }
  if (loaded.canvas !== null) {
    return (
      <>
        {loaded.missingIndex && <div className="af-banner warn" role="status"><Icon name="alert" size={16} /><span>{t("artifacts.design.noindex")}</span></div>}
        <DesignCanvas source={loaded.canvas} base={loaded.base} files={loaded.files} label={artifact.title} compact={narrow} editing={loaded.missingIndex ? undefined : editing} comments={comments} probe={probe} actions={actions} onAsk={onAsk} onDownload={onDownload} embed={embed} />
      </>
    );
  }
  const index = loaded.files.find((file) => file.path === "index.html")?.path ?? loaded.files.find((file) => /\.html?$/i.test(file.path))?.path;
  if (!index) return <div className="af-empty"><Icon name="file" size={20} /><b>{t("artifacts.page.noindex")}</b></div>;
  return <PageView src={frameSrc(loaded.base, index, loaded.files)} title={artifact.title} file={index} version={loaded.version.n} comments={comments} commenting={pageCommenting && !!comments} wide={!narrow} onError={onPageError} onWords={onPageWords} />;
}

function clock(iso: string | null | undefined): string {
  if (!iso) return "";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  const today = new Date();
  const same = date.toDateString() === today.toDateString();
  return new Intl.DateTimeFormat(locale(), same ? { hour: "2-digit", minute: "2-digit" } : { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }).format(date);
}

function Versions({ id, current, selected, sheet, hidden, onSelect, onClose, register }: { id: string; current: number; selected: number | null; sheet: boolean; hidden: boolean; onSelect: (n: number | null) => void; onClose: () => void; register: (refresh: () => void) => void }) {
  const [items, setItems] = useState<Version[] | null>(null);
  const [failed, setFailed] = useState("");
  const load = useCallback(() => {
    api.get<{ versions: Version[] }>(`/api/artifacts/${encodeURIComponent(id)}/versions`).then((answer) => { setItems(answer.versions ?? []); setFailed(""); }).catch((error) => setFailed(errorText(error)));
  }, [id]);
  useEffect(() => {
    load();
    register(load);
    return () => register(() => undefined);
  }, [load, register]);
  const body = (
    <div className="af-versions-list" role="list">
      {failed && <div className="empty">{failed}</div>}
      {!items && !failed && <div className="empty">{t("common.loading")}</div>}
      {items && items.length === 0 && <div className="empty">{t("artifacts.versions.none")}</div>}
      {items?.map((item) => {
        const active = selected === item.n || (selected === null && item.n === current);
        return (
          <button key={item.n} type="button" role="listitem" className={`af-version-row ${active ? "active" : ""}`} data-version={item.n} onClick={() => onSelect(item.n === current ? null : item.n)} aria-current={item.n === current ? "true" : undefined}>
            <span className="af-version-top">
              <strong>{t("artifacts.version.n", { n: item.n })}</strong>
              <span className={`af-who ${item.author === "agent" ? "agent" : ""}`}><Icon name={item.author === "agent" ? "bots" : "user"} size={12} />{t(item.author === "agent" ? "artifacts.who.agent" : "artifacts.who.you")}</span>
              {item.n === current && <span className="af-current">{t("artifacts.current")}</span>}
            </span>
            <span className="af-version-meta">
              <time dateTime={item.created_at ?? undefined} title={relTimeLong(item.created_at)}>{clock(item.created_at)}</time>
              {item.label && <span className="af-version-label">{item.label}</span>}
            </span>
          </button>
        );
      })}
    </div>
  );
  if (sheet) {
    if (hidden) return null;
    return <Sheet title={t("artifacts.versions")} onClose={onClose} className="af-versions-sheet">{body}</Sheet>;
  }
  return (
    <aside className="af-versions" aria-label={t("artifacts.versions")}>
      <div className="af-versions-head">
        <strong>{t("artifacts.versions")}</strong>
        <IconButton icon="close" label={t("common.close")} onClick={onClose} />
      </div>
      <div className="af-versions-body">{body}</div>
    </aside>
  );
}
