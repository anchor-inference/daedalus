import { useEffect, useRef, useState } from "react";
import type { CSSProperties, KeyboardEvent as ReactKeyboardEvent, PointerEvent as ReactPointerEvent, WheelEvent as ReactWheelEvent } from "react";
import type { MediaItem, MediaPresentation } from "./api";
import { api, inPanel } from "./api";
import { FullscreenLayer } from "./ui/primitives";
import { Icon } from "./icons";
import { t } from "./i18n";
import { downloadHref, openOrSave, saveFromPanel, useBlobUrl, type PreviewSource } from "./preview";
import { ArtifactCard } from "./artifact";
import { bytes } from "./format";
import { sourceKey, viewerKind, type HostSource } from "./mediaroute";
import { inShare, routed } from "./visit";
export { mediaCopyText, splitMediaAnswer, withoutMediaRefs } from "./mediaformat";

// A clip opened from a chat used to start at the browser's full volume. A tenth is loud enough
// to hear and quiet enough that opening an album does not take over the room.
const QUIET_VOLUME = 0.1;
const SEEK_STEP_SECONDS = 5;

function seekBy(el: HTMLVideoElement | null, delta: number) {
  if (!el || el.readyState < 1) return;
  const limit = Number.isFinite(el.duration) ? el.duration : Number.POSITIVE_INFINITY;
  el.currentTime = Math.min(limit, Math.max(0, el.currentTime + delta));
}

function source(sessionId: string, presentationId: string, item: MediaItem): string {
  // A remote item is already a URL. Routing it through the content endpoint would only download
  // it onto this machine, which is what attaching by link is there to avoid.
  if (item.url) return item.url;
  return routed(`/api/sessions/${encodeURIComponent(sessionId)}/media/${encodeURIComponent(presentationId)}/${encodeURIComponent(item.id)}/content`);
}

/** Where a press on "download" fetches an attached item, and the name it is saved under. */
export type MediaSave = { href: string; filename: string; outside: boolean };

/**
 * The save address of an attached item: the presentation's ``/download`` route, which hands even a
 * picture over as an attachment and carries the token a link needs, rather than the ``/content``
 * address the element shows it from. The card used to save from ``/content``: that worked where the
 * browser honours the link's ``download`` attribute, and where it did not, the app navigated away to
 * the bare picture. A remote item is the link itself, ``outside`` this origin.
 */
export function mediaSave(sessionId: string, presentationId: string, item: MediaItem): MediaSave {
  if (item.url) return { href: item.url, filename: item.filename, outside: true };
  const src = attachedSource(sessionId, presentationId, item);
  return { href: downloadHref(src.base, src.path), filename: item.filename, outside: false };
}

/**
 * The download control. A same-origin link with ``download`` saves under the original name in a
 * browser, on a phone and in the desktop window, whose shell answers a download with the system's
 * save dialog. A link to another origin ignores the attribute and would replace the app, so it opens
 * beside it instead: a new tab, or the system browser from the desktop window.
 */
export function SaveLink({ save, className }: { save: MediaSave; className?: string }) {
  const label = t("media.download", { name: save.filename });
  // The side panel's link carries no credential, so its press reads the file itself.
  const panelSave = inPanel() && !save.outside;
  return <a className={className} href={save.href} download={save.filename} target={save.outside ? "_blank" : undefined} rel="noreferrer" aria-label={label} title={label} onClick={panelSave ? (e) => { e.preventDefault(); void saveFromPanel(save.href, save.filename); } : undefined}><Icon name="download" /></a>;
}

function clock(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) return "0:00";
  const whole = Math.floor(seconds);
  const hours = Math.floor(whole / 3600);
  const minutes = Math.floor(whole / 60) % 60;
  const rest = whole % 60;
  const padded = String(rest).padStart(2, "0");
  if (hours) return `${hours}:${String(minutes).padStart(2, "0")}:${padded}`;
  return `${minutes}:${padded}`;
}

let accessRequest: Promise<void> | null = null;
function requestMediaAccess(): Promise<void> {
  if (!accessRequest) {
    accessRequest = api.post("/api/media/access").then(() => undefined).catch((error) => {
      accessRequest = null;
      throw error;
    });
  }
  return accessRequest;
}

function VideoPlayer({ src, autoPlay }: { src: string; autoPlay?: boolean }) {
  const video = useRef<HTMLVideoElement>(null);
  const hide = useRef<number>(0);
  const [playing, setPlaying] = useState(false);
  const [time, setTime] = useState(0);
  const [duration, setDuration] = useState(0);
  const [volume, setVolume] = useState(QUIET_VOLUME);
  const [muted, setMuted] = useState(false);
  const [shown, setShown] = useState(true);

  const reveal = (stay: boolean) => {
    setShown(true);
    window.clearTimeout(hide.current);
    if (!stay) hide.current = window.setTimeout(() => setShown(false), 2200);
  };
  const toggle = () => {
    const el = video.current;
    if (!el) return;
    if (el.paused) void el.play();
    else el.pause();
  };
  useEffect(() => () => window.clearTimeout(hide.current), []);
  // In fullscreen the browser delivers keys to the fullscreen element, not to the dialog
  // underneath, so the arrows never arrived there. This listener is that path only.
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      const shell = video.current?.parentElement;
      const full = document.fullscreenElement;
      if (!shell || !full || (full !== shell && !shell.contains(full))) return;
      if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
      if ((event.target as HTMLElement | null)?.closest("input.video-player-volume")) return;
      event.preventDefault();
      event.stopPropagation();
      seekBy(video.current, event.key === "ArrowRight" ? SEEK_STEP_SECONDS : -SEEK_STEP_SECONDS);
      setShown(true);
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, []);
  const onKey = (event: ReactKeyboardEvent) => {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    if ((event.target as HTMLElement).closest("input.video-player-volume")) return;
    event.preventDefault();
    event.stopPropagation();
    seekBy(video.current, event.key === "ArrowRight" ? SEEK_STEP_SECONDS : -SEEK_STEP_SECONDS);
    setShown(true);
  };
  return <div className={`video-player ${shown || !playing ? "shown" : ""}`} tabIndex={-1} onKeyDown={onKey} onMouseMove={() => reveal(!playing)} onMouseLeave={() => playing && setShown(false)}>
    <video
      ref={video}
      src={src}
      playsInline
      preload="metadata"
      autoPlay={autoPlay}
      onLoadedMetadata={(event) => {
        event.currentTarget.volume = QUIET_VOLUME;
        setVolume(QUIET_VOLUME);
        setMuted(false);
        setDuration(event.currentTarget.duration || 0);
      }}
      onTimeUpdate={(event) => setTime(event.currentTarget.currentTime)}
      onPlay={() => { setPlaying(true); reveal(false); }}
      onPause={() => { setPlaying(false); setShown(true); }}
      onClick={toggle}
    />
    {!playing && <button type="button" className="video-player-play" onClick={toggle} aria-label={t("media.play")}><Icon name="play" size={28} /></button>}
    <div className="video-player-bar">
      <button type="button" onClick={toggle} aria-label={t(playing ? "media.pause" : "media.play")}><Icon name={playing ? "pause" : "play"} /></button>
      <span className="video-player-time">{clock(time)}/{clock(duration)}</span>
      <input className="video-player-seek" type="range" min={0} max={duration || 0} step={0.1} value={Math.min(time, duration || 0)} aria-label={t("media.seek")} onChange={(event) => {
        const next = Number(event.target.value);
        if (video.current) video.current.currentTime = next;
        setTime(next);
      }} />
      <button type="button" onClick={() => {
        const el = video.current;
        if (!el) return;
        el.muted = !el.muted;
        setMuted(el.muted);
      }} aria-label={t(muted ? "media.unmute" : "media.mute")}><Icon name={muted || volume === 0 ? "mute" : "volume"} /></button>
      <input className="video-player-volume" type="range" min={0} max={1} step={0.05} value={muted ? 0 : volume} aria-label={t("media.volume")} onChange={(event) => {
        const next = Number(event.target.value);
        setVolume(next);
        setMuted(next === 0);
        if (video.current) {
          video.current.volume = next;
          video.current.muted = next === 0;
        }
      }} />
      <button type="button" onClick={() => {
        const shell = video.current?.parentElement;
        if (!shell) return;
        if (document.fullscreenElement) void document.exitFullscreen();
        else void shell.requestFullscreen();
      }} aria-label={t("media.fullscreen")}><Icon name="expand" /></button>
    </div>
  </div>;
}

/**
 * An item whose stored bytes are not the whole file: on native Windows the attach step once kept a
 * sound or an archive as its first few bytes, and the card played 0:00 or saved those as the file.
 * Nothing here plays or saves; the card says what happened and what to do.
 */
function DamagedItem({ item }: { item: MediaItem }) {
  return <div className="inline-media-damaged" role="note"><Icon name="alert" /><span>{t("media.damaged", { name: item.filename })}</span></div>;
}

function MediaElement({ sessionId, presentation, item, src, autoPlay, onOpen }: { sessionId: string; presentation: MediaPresentation; item: MediaItem; src: string; autoPlay?: boolean; onOpen: () => void }) {
  const save = mediaSave(sessionId, presentation.id, item);
  if (item.kind === "image" || item.kind === "animation" || (item.kind === "video" && presentation.layout === "album")) {
    return <figure className="inline-media-image">
      <button type="button" className="inline-media-surface" onClick={onOpen} aria-label={t("media.open", { name: item.alt || item.filename })}>
        {item.kind === "video" ? <><video src={src} muted playsInline preload="metadata" /><span className="inline-media-play"><Icon name="play" /></span></> : <img src={src} alt={item.alt || item.filename} loading="lazy" width={item.width || undefined} height={item.height || undefined} />}
      </button>
      <div className="inline-media-actions">
        <button type="button" onClick={onOpen} aria-label={t("media.open", { name: item.alt || item.filename })}><Icon name="expand" /></button>
        <SaveLink save={save} />
      </div>
      {item.caption && <figcaption>{item.caption}</figcaption>}
    </figure>;
  }
  // The clip's save control sits under the player, beside its caption, and not in the player's bar:
  // the bar hides while the clip plays, and a single clip had no way to be saved at all.
  if (item.kind === "video") return <figure className="inline-media-player">
    <VideoPlayer src={src} autoPlay={autoPlay} />
    <div className="inline-media-player-foot"><figcaption>{item.caption || item.filename}</figcaption><SaveLink save={save} /></div>
  </figure>;
  return <figure className="inline-media-player audio">
    <div className="inline-media-player-head"><span>{item.caption || item.filename}</span><SaveLink save={save} /></div>
    <audio controls preload="metadata" src={src} autoPlay={autoPlay} />
  </figure>;
}

/**
 * An attached item in the side panel. Its frame has no cookie and must not get one, so an element's
 * bare request is refused: the bytes are read with the panel's credential, through its door, and
 * drawn from a blob. A picture comes as it is drawn, as the app's would. A clip waits for a press,
 * because a blob is the whole file, and reading up to 100 MB each time a conversation opens is not
 * what an element's ``preload="metadata"`` would have cost.
 */
function PanelItem({ sessionId, presentation, item, onOpen, onRetry }: { sessionId: string; presentation: MediaPresentation; item: MediaItem; onOpen: () => void; onRetry: () => void }) {
  const still = item.kind === "image" || item.kind === "animation";
  const [pressed, setPressed] = useState(false);
  const wanted = !item.url && (still || pressed);
  const { url, error } = useBlobUrl(wanted ? attachedSource(sessionId, presentation.id, item) : null);
  if (item.url) return <MediaElement sessionId={sessionId} presentation={presentation} item={item} src={item.url} onOpen={onOpen} />;
  if (error) return <button type="button" className="inline-media-error" onClick={onRetry}>{t("media.retry")}</button>;
  if (url) return <MediaElement sessionId={sessionId} presentation={presentation} item={item} src={url} autoPlay={pressed} onOpen={onOpen} />;
  if (still || pressed) return <div className="inline-media-loading" aria-label={t("media.loading")} />;
  const name = item.caption || item.alt || item.filename;
  return <figure className="inline-media-player audio">
    <div className="inline-media-player-head">
      <button type="button" className="inline-media-load" onClick={() => setPressed(true)} aria-label={t("media.play")}><Icon name="play" /><span>{name}</span></button>
      <SaveLink save={mediaSave(sessionId, presentation.id, item)} />
    </div>
  </figure>;
}

/** The panel's item, drawn anew by a press on retry, which reads it again. */
function PanelElement(props: { sessionId: string; presentation: MediaPresentation; item: MediaItem; onOpen: () => void }) {
  const [attempt, setAttempt] = useState(0);
  return <PanelItem key={attempt} {...props} onRetry={() => setAttempt((n) => n + 1)} />;
}

/**
 * One picture or clip the viewer pages through. ``url`` is an address the element can load as it is;
 * ``source`` is a file under a session root, fetched the way the files panel fetches it — with the
 * auth header, so it loads wherever the panel's copy does. ``onPanel`` keeps the files panel one
 * press away for the file the viewer took over from it.
 */
export type ViewerItem = { key: string; kind: "image" | "video"; name: string; filename: string; url?: string; source?: HostSource; download: string; outside?: boolean; onPanel?: () => void };

/** A clip in the side panel's viewer, read as its stills are: an element's bare request is refused there. */
function SourceClip({ source, name }: { source: HostSource; name: string }) {
  const { url, error } = useBlobUrl(source);
  if (error) return <span className="media-viewer-error">{name}: {error}</span>;
  if (!url) return <span className="media-viewer-wait" aria-busy="true" aria-label={t("media.loading")} />;
  return <VideoPlayer src={url} />;
}

/** A still from a session file: the same bytes, and the same shared fetch, as the panel's preview. */
function SourceStill({ source, name, style }: { source: HostSource; name: string; style: CSSProperties }) {
  const { url, error } = useBlobUrl(source);
  if (error) return <span className="media-viewer-error">{name}: {error}</span>;
  if (!url) return <span className="media-viewer-wait" aria-busy="true" aria-label={t("media.loading")} />;
  return <img src={url} alt={name} draggable={false} style={style} />;
}

// A drag down this far, mostly downward, with the picture at its fitted size closes the viewer the
// way a photo app does; the horizontal swipe keeps its meaning of the next picture.
const SWIPE_CLOSE = 110;
const SWIPE_PAGE = 60;

/** The centred viewer: zoom, pan, pinch and swipe for a still, the player for a clip. */
export function MediaViewer({ items, start, onClose }: { items: ViewerItem[]; start: number; onClose: () => void }) {
  const [index, setIndex] = useState(Math.min(Math.max(0, start), items.length - 1));
  const [zoom, setZoom] = useState(1);
  const [offset, setOffset] = useState({ x: 0, y: 0 });
  const [pull, setPull] = useState(0);
  const root = useRef<HTMLDivElement>(null);
  const pointers = useRef(new Map<number, { x: number; y: number }>());
  const drag = useRef<{ x: number; y: number; ox: number; oy: number; distance?: number; pinched?: boolean } | null>(null);
  const item = items[index];
  const video = item.kind === "video";
  const name = item.name;
  useEffect(() => { setZoom(1); setOffset({ x: 0, y: 0 }); setPull(0); }, [index]);
  const changeZoom = (next: number) => {
    const bounded = Math.max(1, Math.min(4, next));
    setZoom(bounded);
    if (bounded === 1) setOffset({ x: 0, y: 0 });
  };
  const down = (event: ReactPointerEvent) => {
    if ((event.target as HTMLElement).closest("button, a, input")) return;
    event.currentTarget.setPointerCapture(event.pointerId);
    pointers.current.set(event.pointerId, { x: event.clientX, y: event.clientY });
    if (pointers.current.size === 1) drag.current = { x: event.clientX, y: event.clientY, ox: offset.x, oy: offset.y };
  };
  const move = (event: ReactPointerEvent) => {
    if (!pointers.current.has(event.pointerId)) return;
    pointers.current.set(event.pointerId, { x: event.clientX, y: event.clientY });
    const points = [...pointers.current.values()];
    if (points.length === 2) {
      const distance = Math.hypot(points[0].x - points[1].x, points[0].y - points[1].y);
      if (drag.current?.distance) changeZoom(zoom * distance / drag.current.distance);
      if (drag.current) { drag.current.distance = distance; drag.current.pinched = true; }
      setPull(0);
    } else if (drag.current && zoom > 1) {
      setOffset({ x: drag.current.ox + event.clientX - drag.current.x, y: drag.current.oy + event.clientY - drag.current.y });
    } else if (drag.current && !drag.current.pinched) {
      const dy = event.clientY - drag.current.y;
      setPull(dy > 0 && dy > Math.abs(event.clientX - drag.current.x) ? dy : 0);
    }
  };
  const up = (event: ReactPointerEvent) => {
    pointers.current.delete(event.pointerId);
    if (pointers.current.size || !drag.current) return;
    const dx = event.clientX - drag.current.x;
    const dy = event.clientY - drag.current.y;
    const pinched = drag.current.pinched;
    drag.current = null;
    setPull(0);
    if (zoom !== 1 || pinched) return;
    if (dy > SWIPE_CLOSE && dy > Math.abs(dx)) { onClose(); return; }
    if (Math.abs(dx) > SWIPE_PAGE && Math.abs(dx) > Math.abs(dy)) {
      if (dx < 0 && index < items.length - 1) setIndex((value) => value + 1);
      if (dx > 0 && index > 0) setIndex((value) => value - 1);
    }
  };
  const wheel = (event: ReactWheelEvent) => { event.preventDefault(); changeZoom(zoom * (event.deltaY < 0 ? 1.15 : 0.87)); };
  const onKey = (event: ReactKeyboardEvent) => {
    if ((event.target as HTMLElement).closest("input.video-player-volume")) return;
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    // A video seeks. The arrows turn the page only for a still.
    if (video) {
      event.preventDefault();
      seekBy(root.current?.querySelector("video") ?? null, event.key === "ArrowRight" ? SEEK_STEP_SECONDS : -SEEK_STEP_SECONDS);
      return;
    }
    if (event.key === "ArrowRight" && index < items.length - 1) setIndex((value) => value + 1);
    if (event.key === "ArrowLeft" && index > 0) setIndex((value) => value - 1);
  };
  const style: CSSProperties = { transform: `translate(${offset.x}px, ${offset.y + pull}px) scale(${zoom})` };
  const toPanel = item.onPanel;
  return <FullscreenLayer
    label={name}
    className="media-viewer lightbox"
    onClose={onClose}
    onKeyDown={onKey}
    style={pull ? { background: `rgba(0,0,0,${Math.max(0.35, 1 - pull / 400)})` } : undefined}
    toolbar={<>
      {items.length > 1 && <span className="lightbox-count">{index + 1}/{items.length}</span>}
      {!video && zoom !== 1 && <button type="button" className="btn small lightbox-zoom-reset" onClick={() => { setZoom(1); setOffset({ x: 0, y: 0 }); }} aria-label={t("preview.fit")}><span className="lightbox-zoom">{Math.round(zoom * 100)}%</span></button>}
      {toPanel && <button type="button" className="iconbtn lightbox-panel" onClick={() => { onClose(); toPanel(); }} aria-label={t("media.panel")} title={t("media.panel")}><Icon name="panel" /></button>}
      <SaveLink save={{ href: item.download, filename: item.filename, outside: !!item.outside }} className="iconbtn lightbox-save" />
    </>}
  >
    <div ref={root} className="media-viewer-body">
      <div className={`media-viewer-stage ${video ? "video" : ""}`} style={pull ? { background: "transparent" } : undefined} onPointerDown={video ? undefined : down} onPointerMove={video ? undefined : move} onPointerUp={video ? undefined : up} onPointerCancel={video ? undefined : up} onWheel={video ? undefined : wheel} onDoubleClick={video ? undefined : () => changeZoom(zoom === 1 ? 2 : 1)}>
        {video
          ? item.source && inPanel() ? <SourceClip key={item.key} source={item.source} name={name} /> : <VideoPlayer key={item.key} src={item.url ?? item.download} />
          : item.source ? <SourceStill key={item.key} source={item.source} name={name} style={style} /> : <img src={item.url} alt={name} draggable={false} style={style} />}
      </div>
      {index > 0 && <button type="button" className="lightbox-edge previous" onClick={() => setIndex((value) => value - 1)} aria-label={t("media.previous")}><Icon name="back" /></button>}
      {index < items.length - 1 && <button type="button" className="lightbox-edge next" onClick={() => setIndex((value) => value + 1)} aria-label={t("media.next")}><Icon name="forward" /></button>}
    </div>
  </FullscreenLayer>;
}

/** The viewer over session files, each fetched as the files panel fetches it and one press from it. */
export function FileGallery({ sources, start, onClose, onPanel }: { sources: HostSource[]; start: number; onClose: () => void; onPanel: (src: HostSource) => void }) {
  const items: ViewerItem[] = sources.map((src) => {
    const filename = src.path.split("/").pop() || src.path;
    return {
      key: sourceKey(src),
      kind: viewerKind(filename, src.mime) ?? "image",
      name: filename,
      filename,
      source: src,
      download: downloadHref(src.base, src.path),
      onPanel: () => onPanel(src),
    };
  });
  return <MediaViewer items={items} start={start} onClose={onClose} />;
}

function presentationItems(sessionId: string, presentation: MediaPresentation): ViewerItem[] {
  return presentation.items.filter((item) => !item.damaged).map((item) => {
    const save = mediaSave(sessionId, presentation.id, item);
    const shown = { key: item.id, kind: item.kind === "video" ? "video" as const : "image" as const, name: item.alt || item.filename, filename: item.filename, download: save.href, outside: save.outside };
    return inPanel() && !item.url ? { ...shown, source: attachedSource(sessionId, presentation.id, item) } : { ...shown, url: source(sessionId, presentation.id, item) };
  });
}

function albumRatio(items: MediaItem[]): string | undefined {
  const photo = items.find((item) => (item.kind === "image" || item.kind === "animation") && item.width && item.height);
  return photo?.width && photo.height ? `${photo.width} / ${photo.height}` : undefined;
}

/**
 * Where the Preview tab reads an attached file from. The host serves the item under a path that ends
 * in the file's own name, so Preview, which names the kind of a file by its name, draws a docx as a
 * document and a pdf as pages without being told the mime type.
 */
export function attachedSource(sessionId: string, presentationId: string, item: MediaItem): { base: string; path: string } {
  return { base: `/api/sessions/${encodeURIComponent(sessionId)}/media/${encodeURIComponent(presentationId)}`, path: `${item.id}/${item.filename}` };
}

/** An attached file, drawn where the answer placed it, as the same card a sent file gets under a turn. */
function AttachedFile({ sessionId, presentation, item, onPreview }: { sessionId: string; presentation: MediaPresentation; item: MediaItem; onPreview?: (src: PreviewSource) => void }) {
  const src = attachedSource(sessionId, presentation.id, item);
  const download = downloadHref(src.base, src.path);
  return <div className="artifacts inline-file">
    <ArtifactCard
      item={{ callId: item.id, path: item.filename, name: item.filename, how: "attached", caption: item.caption, size: item.byte_size ? bytes(item.byte_size) : null }}
      src={src}
      downloadUrl={download}
      // Without a panel to open it in, the press still gets the file: a card that did nothing would
      // read as broken.
      onOpen={onPreview ?? (() => openOrSave(download, item.filename))}
    />
  </div>;
}

export function InlineMedia({ sessionId, presentation, onPreview }: { sessionId: string; presentation: MediaPresentation; onPreview?: (src: PreviewSource) => void }) {
  // A file is read through the download address with the session token, as the files panel reads
  // it, so it needs none of the cookie upgrade a picture's <img> needs, and waiting for one would
  // only hold the card back behind a spinner, or behind a retry button if the upgrade failed.
  // The side panel has no cookie to upgrade: the upgrade answered 401, and every picture and clip
  // there stopped at the retry button.
  // A live link's page is in the same case from the other side: its addresses carry the link, the only
  // credential it has, and the door drops cookies. The upgrade is a route that signs a browser in as the
  // operator, which no link opens, so asking for it answered 404 and every picture stopped at the retry
  // button while the file cards beside it, which never ask, were drawn.
  const file = presentation.items.length === 1 && presentation.items[0].kind === "file" ? presentation.items[0] : null;
  const panel = inPanel();
  const visiting = inShare();
  const [open, setOpen] = useState<number | null>(null);
  const [access, setAccess] = useState<"loading" | "ready" | "error">(file || panel || visiting ? "ready" : "loading");
  const rail = useRef<HTMLDivElement>(null);
  const load = () => {
    if (file || panel || visiting) return;
    setAccess("loading");
    requestMediaAccess().then(() => setAccess("ready")).catch(() => setAccess("error"));
  };
  useEffect(load, []); // eslint-disable-line react-hooks/exhaustive-deps -- one credential upgrade per mount
  if (file?.damaged) return <DamagedItem item={file} />;
  if (file) return <AttachedFile sessionId={sessionId} presentation={presentation} item={file} onPreview={onPreview} />;
  if (access === "loading") return <div className="inline-media-loading" aria-label={t("media.loading")} />;
  if (access === "error") return <button type="button" className="inline-media-error" onClick={load}>{t("media.retry")}</button>;
  const ratio = presentation.layout === "album" ? albumRatio(presentation.items) : undefined;
  return <>
    <div className={`inline-media ${presentation.layout} items-${Math.min(4, presentation.items.length)}`} style={ratio ? { "--album-ratio": ratio } as CSSProperties : undefined}>
      <div className="inline-media-track" ref={rail}>
        {presentation.items.map((item) => {
          if (item.damaged) return <DamagedItem key={item.id} item={item} />;
          // The viewer pages through the whole items only, so its index skips the damaged ones.
          const open = () => setOpen(presentation.items.filter((other) => !other.damaged).indexOf(item));
          return panel
            ? <PanelElement key={item.id} sessionId={sessionId} presentation={presentation} item={item} onOpen={open} />
            : <MediaElement key={item.id} sessionId={sessionId} presentation={presentation} item={item} src={source(sessionId, presentation.id, item)} onOpen={open} />;
        })}
      </div>
      {presentation.layout === "album" && presentation.items.length > 3 && <>
        <button type="button" className="inline-media-nav previous" onClick={() => rail.current?.scrollBy({ left: -rail.current.clientWidth * .8, behavior: "smooth" })} aria-label={t("media.previous")}><Icon name="back" /></button>
        <button type="button" className="inline-media-nav next" onClick={() => rail.current?.scrollBy({ left: rail.current.clientWidth * .8, behavior: "smooth" })} aria-label={t("media.next")}><Icon name="forward" /></button>
      </>}
    </div>
    {open !== null && <MediaViewer items={presentationItems(sessionId, presentation)} start={open} onClose={() => setOpen(null)} />}
  </>;
}
