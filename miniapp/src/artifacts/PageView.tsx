// A page artifact: one sandboxed frame filling the view, with the comment pins over it. In Comment
// mode a press in the page pins a comment to the element it lands on (or to the spot, where the
// address grammar cannot name the element); the pins follow their elements as the page scrolls,
// since the page reports where they are.

import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { t } from "../i18n";
import { ArtifactFrame, type Box, type BridgeEdit, type BridgeError, type FrameHandle } from "./bridge";
import { CommentComposer, CommentsList, PinLayer, ThreadCard, type CommentFlow, type PlacedPin } from "./Comments";
import { elementAddress, parseAddress, placePin, rememberPlaces, rememberedPlaces, type Thread } from "./threads";

export type PageViewProps = {
  src: string;
  title: string;
  /** The page's file (`index.html`), which element addresses name. */
  file: string;
  version: number;
  comments?: CommentFlow;
  commenting: boolean;
  /** Room for the list of threads beside the page. */
  wide: boolean;
  onError?: (error: BridgeError) => void;
  onWords?: (text: string) => void;
};

export function PageView({ src, title, file, version, comments, commenting, wide, onError, onWords }: PageViewProps) {
  const wrap = useRef<HTMLDivElement>(null);
  const frame = useRef<FrameHandle>(null);
  const [room, setRoom] = useState({ width: 0, height: 0 });
  const [rects, setRects] = useState<Record<string, Box | null>>({});
  const [scroll, setScroll] = useState({ x: 0, y: 0 });
  useLayoutEffect(() => {
    const element = wrap.current;
    if (!element) return;
    const measure = () => setRoom({ width: element.clientWidth, height: element.clientHeight });
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, []);

  const threads = comments?.threads ?? null;
  const pinned = useMemo(() => (threads ?? []).flatMap((thread) => {
    const parsed = thread.anchor.address ? parseAddress(thread.anchor.address) : null;
    return parsed && parsed.file === file ? [{ tid: parsed.tid, path: parsed.path }] : [];
  }), [file, threads]);
  const pinnedKey = JSON.stringify(pinned);
  const ask = useCallback(() => {
    if (pinned.length) frame.current?.post({ type: "pins", items: pinned });
  }, [pinnedKey]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => ask(), [ask]);

  const places = useRef<Record<string, { x: number; y: number }> | null>(null);
  if (comments && places.current === null) places.current = rememberedPlaces(comments.artifactId);

  const onEdit = useCallback((message: BridgeEdit) => {
    if (message.type === "pins") {
      const next: Record<string, Box | null> = {};
      for (const item of message.items) next[`${item.tid}:${item.path}`] = item.rect;
      setRects((current) => (JSON.stringify(current) === JSON.stringify(next) ? current : next));
      setScroll((current) => (current.x === message.scroll.x && current.y === message.scroll.y ? current : message.scroll));
    } else if (message.type === "words") onWords?.(message.text);
    else if (message.type === "select" && commenting && comments && message.pointer && message.point) {
      const point = message.point;
      const chosen = message.items[message.items.length - 1];
      const address = chosen ? elementAddress(file, chosen) : null;
      const box = message.live?.rect;
      const said = message.live?.text ? message.live.text.slice(0, 60) : "";
      if (address && box && box.w > 0 && box.h > 0) {
        const fx = Math.min(1, Math.max(0, (point.x - box.x) / box.w));
        const fy = Math.min(1, Math.max(0, (point.y - box.y) / box.h));
        comments.setDraft({ anchor: { file, address, x: Number(fx.toFixed(4)), y: Number(fy.toFixed(4)), version }, left: point.x, top: point.y, about: said || (chosen?.tag ? `<${chosen.tag}>` : "") });
      } else {
        // The page itself, under no element: the spot in the document, so it scrolls with the page.
        comments.setDraft({ anchor: { file, x: Math.round(point.x + point.sx), y: Math.round(point.y + point.sy), version }, left: point.x, top: point.y, about: t("artifacts.comments.page") });
      }
    }
  }, [comments, commenting, file, onWords, version]);

  // Leaving Comment mode lets go of a comment half written, and of the outline the page drew for it.
  const setDraft = comments?.setDraft;
  const drafting = !!comments?.draft;
  useEffect(() => {
    if (!commenting && setDraft) setDraft(null);
  }, [commenting]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!drafting) frame.current?.post({ type: "select-set", items: [] });
  }, [drafting]);

  const placed = useMemo(() => {
    const out: { thread: Thread; left: number; top: number; free: boolean; changed: boolean }[] = [];
    for (const thread of threads ?? []) {
      if (thread.anchor.file && thread.anchor.file !== file) continue;
      const parsed = thread.anchor.address ? parseAddress(thread.anchor.address) : null;
      const rect = parsed ? (`${parsed.tid}:${parsed.path}` in rects ? rects[`${parsed.tid}:${parsed.path}`] : undefined) : undefined;
      const kept = places.current?.[thread.id] ?? null;
      const place = placePin({ anchor: thread.anchor, liveVersion: version, inSource: null, rect, remembered: kept, board: { w: room.width, h: room.height } });
      if (!place) continue;
      if (place.space === "canvas") {
        out.push({ thread, left: place.x - scroll.x, top: place.y - scroll.y, free: false, changed: false });
        continue;
      }
      // Kept in the document's own pixels, so a pin left behind scrolls with the page.
      if (!place.free && rect && places.current) places.current[thread.id] = { x: place.x + scroll.x, y: place.y + scroll.y };
      // Without a box from the page the pin stands where it was kept, which is in the document's pixels.
      const fromKept = !rect && !!kept;
      const left = fromKept ? place.x - scroll.x : place.x;
      const top = fromKept ? place.y - scroll.y : place.y;
      out.push({ thread, left, top, free: place.free, changed: place.changed });
    }
    return out;
  }, [file, rects, room, scroll, threads, version]);
  useEffect(() => {
    if (!comments || !places.current) return;
    const timer = window.setTimeout(() => rememberPlaces(comments.artifactId, places.current ?? {}), 800);
    return () => window.clearTimeout(timer);
  }, [comments, placed]);

  const openId = comments?.openId ?? null;
  const pins: PlacedPin[] = placed
    .filter((item) => item.thread.status === "open" || item.thread.id === openId)
    .filter((item) => item.left > -20 && item.top > -20 && item.left < room.width + 20 && item.top < room.height + 20)
    .map((item) => ({ ...item, number: comments?.numbers.get(item.thread.id) ?? 0 }));
  const openThread = openId ? threads?.find((thread) => thread.id === openId) ?? null : null;
  const openAt = openThread ? placed.find((item) => item.thread.id === openThread.id) ?? null : null;
  const where = useCallback((thread: Thread) => (thread.anchor.address ? t("artifacts.comments.element") : thread.anchor.x !== undefined ? t("artifacts.comments.page") : t("artifacts.comments.whole")), []);
  if (comments) comments.reveal.current = () => undefined;

  return (
    <div className="af-page-view">
      <div ref={wrap} className={`af-page-wrap ${commenting ? "commenting" : ""}`}>
        <ArtifactFrame ref={frame} src={src} title={title} className="af-page-frame" mode={commenting ? "comment" : "view"} onError={onError} onEdit={onEdit} onReady={ask} />
        {comments && pins.length > 0 && <PinLayer pins={pins} openId={openId} onOpen={(id) => comments.open(openId === id ? null : id)} />}
        {comments?.draft && commenting && <CommentComposer key={`${comments.draft.left}:${comments.draft.top}`} flow={comments} room={room} />}
        {comments && openThread && <ThreadCard key={openThread.id} flow={comments} thread={openThread} left={openAt?.left ?? room.width / 2 - 150} top={openAt?.top ?? 48} room={room} about={where(openThread)} />}
      </div>
      {comments && commenting && wide && (
        <aside className="af-ed af-cm-aside" data-ui="" aria-label={t("artifacts.comments")}>
          <div className="af-ed-head"><strong className="af-cm-aside-title">{t("artifacts.comments")}</strong></div>
          <div className="af-ed-body">
            <CommentsList flow={comments} where={where} empty={<div className="af-ed-empty"><b>{t("artifacts.comments.none")}</b><span>{t("artifacts.comments.hint.page")}</span></div>} />
          </div>
        </aside>
      )}
    </div>
  );
}
