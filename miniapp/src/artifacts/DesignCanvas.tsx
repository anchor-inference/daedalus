// A design drawn as an infinite canvas: every artboard is a live page in its own sandboxed frame,
// at its native size under one CSS scale, with its name on a strip above it; the index's title notes
// and stickies are drawn by the app between them. The view pans by a drag on anything but the chosen
// artboard (whose page takes the pointer, so it can be tried), by the wheel and by two fingers, and
// zooms around the cursor or the pinch.
//
// Only the artboards near the window run: a design of forty screens zoomed out to fit would start
// forty documents to draw specks, so the rest are a plain card with their name until the view comes
// near. One artboard can be focused to fill the view, and Present walks through them in order over
// the whole window.

import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type PointerEvent as ReactPointerEvent } from "react";
import { createPortal } from "react-dom";
import { Icon } from "../icons";
import { plural, t } from "../i18n";
import { IconButton } from "../ui/primitives";
import { useLayer } from "../ui/primitives/layers";
import { ArtifactFrame, useTweakStore, type BridgeError, type BridgeReady, type TweakValues } from "./bridge";
import {
  STICKY_SIZE, STRIP_H, TITLE_SIZE, boardName, bounds, fitScale, fitView, frameSrc, liveBoards, noteBox, zoomAround,
  type Artboard, type DesignIndex, type DesignNote, type View, type VersionFile,
} from "./model";

type Point = { x: number; y: number };
type Gesture =
  | { kind: "pan"; pointerId: number; start: Point; view: View; moved: boolean; target: string | null }
  | { kind: "pinch"; distance: number; center: Point; view: View };

const DRAG_THRESHOLD = 4;
const GRID = 24;

function typing(target: EventTarget | null): boolean {
  const element = target as HTMLElement | null;
  return !!element && (element.tagName === "INPUT" || element.tagName === "TEXTAREA" || element.tagName === "SELECT" || element.isContentEditable);
}

export type DesignCanvasProps = {
  design: DesignIndex;
  base: string;
  files: readonly VersionFile[];
  label: string;
  /** A phone or a column as narrow as the chat's panel: less margin around the fit. */
  compact?: boolean;
};

export function DesignCanvas({ design, base, files, label, compact = false }: DesignCanvasProps) {
  const root = useRef<HTMLDivElement>(null);
  const [view, setView] = useState<View>({ x: 0, y: 0, zoom: 1 });
  const viewRef = useRef(view);
  viewRef.current = view;
  const [size, setSize] = useState({ width: 0, height: 0 });
  const [page, setPage] = useState<string | null>(design.pages[0]?.id ?? null);
  const [selected, setSelected] = useState<string | null>(null);
  const [panning, setPanning] = useState(false);
  const [focus, setFocus] = useState<string | null>(() => (design.launch.view === "focused" ? design.launch.file ?? design.boards[0]?.path ?? null : null));
  const [present, setPresent] = useState<number | null>(null);
  const [errors, setErrors] = useState<Record<string, BridgeError[]>>({});
  const tweaks = useTweakStore();
  const gesture = useRef<Gesture | null>(null);
  const pointers = useRef(new Map<number, Point>());
  const fittedFor = useRef<string | null>(null);

  // A page that went away with a new version leaves the view on the first one there is.
  useEffect(() => {
    if (design.pages.length && !design.pages.some((item) => item.id === page)) setPage(design.pages[0].id);
    if (!design.pages.length && page !== null) setPage(null);
  }, [design.pages, page]);

  const boards = useMemo(() => design.boards.filter((board) => board.page === page), [design.boards, page]);
  const notes = useMemo(() => design.notes.filter((note) => note.page === page), [design.notes, page]);
  const sources = useMemo(() => new Map(design.boards.map((board) => [board.path, frameSrc(base, board.path, files)])), [design.boards, base, files]);
  const content = useMemo(() => bounds([...boards, ...notes.map(noteBox)]), [boards, notes]);
  const boardsRef = useRef(boards);
  boardsRef.current = boards;

  // An artboard chosen or focused that a new version took away is let go.
  useEffect(() => {
    if (selected && !boards.some((board) => board.path === selected)) setSelected(null);
    if (focus && !design.boards.some((board) => board.path === focus)) setFocus(null);
    if (present !== null && present >= boards.length) setPresent(boards.length ? boards.length - 1 : null);
  }, [boards, design.boards, focus, present, selected]);

  const fit = useCallback(() => {
    const element = root.current;
    if (!element) return;
    setView(fitView(content, element.clientWidth, element.clientHeight, compact ? 16 : 48));
  }, [compact, content]);

  useLayoutEffect(() => {
    const element = root.current;
    if (!element) return;
    const measure = () => setSize((current) => (current.width === element.clientWidth && current.height === element.clientHeight ? current : { width: element.clientWidth, height: element.clientHeight }));
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, []);

  // Fitted once for each page when it is first shown with a size to fit into. A new version of the same
  // page keeps the view: the agent writing must not pull the canvas from under the operator.
  useLayoutEffect(() => {
    const key = page ?? "";
    if (!size.width || !size.height || fittedFor.current === key) return;
    fittedFor.current = key;
    fit();
  }, [fit, page, size]);

  const zoomBy = useCallback((factor: number, clientX?: number, clientY?: number) => {
    const element = root.current;
    if (!element) return;
    const rect = element.getBoundingClientRect();
    const px = (clientX ?? rect.left + rect.width / 2) - rect.left;
    const py = (clientY ?? rect.top + rect.height / 2) - rect.top;
    setView((current) => zoomAround(current, factor, px, py));
  }, []);

  // Our own wheel listener, not React's passive one: a zoom that also scrolled the page behind would jump.
  useEffect(() => {
    const element = root.current;
    if (!element) return;
    const onWheel = (event: WheelEvent) => {
      if ((event.target as HTMLElement).closest?.("[data-ui]")) return;
      event.preventDefault();
      // A mouse wheel arrives in whole notches with nothing sideways and zooms; a trackpad's two
      // fingers arrive as small mixed deltas and pan, and its pinch arrives with ctrlKey and zooms.
      const notch = event.deltaMode === 1 || (Math.abs(event.deltaX) < 0.5 && Math.abs(event.deltaY) >= 50 && Number.isInteger(event.deltaY));
      if (event.ctrlKey || event.metaKey || notch) {
        const scale = event.deltaMode === 1 ? 0.05 : 0.0022;
        zoomBy(Math.exp(-event.deltaY * scale), event.clientX, event.clientY);
      } else {
        setView((current) => ({ ...current, x: current.x - event.deltaX, y: current.y - event.deltaY }));
      }
    };
    element.addEventListener("wheel", onWheel, { passive: false });
    return () => element.removeEventListener("wheel", onWheel);
  }, [zoomBy]);

  const order = boards;
  const startPresent = useCallback((from?: string | null) => {
    if (!boardsRef.current.length) return;
    const at = from ? boardsRef.current.findIndex((board) => board.path === from) : 0;
    setFocus(null);
    setPresent(Math.max(0, at));
  }, []);

  // The canvas's keys, heard on the window while the focus is on the canvas or on nothing in
  // particular: a frame that has the focus keeps its keys to itself, as it must.
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      // A key a layer already took (the Escape that closed a focused artboard) is not the canvas's
      // too: React commits between the layer's listener and this one, so this one is already the
      // canvas's again, and the same Escape went on to clear the artboard the layer had just chosen.
      if (event.defaultPrevented || focus !== null || present !== null || typing(event.target)) return;
      const active = document.activeElement;
      if (active && active !== document.body && !root.current?.contains(active)) return;
      if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
        event.preventDefault();
        startPresent(selected);
      } else if (event.key === "Enter") {
        const target = selected ?? boardsRef.current[0]?.path ?? null;
        if (!target) return;
        event.preventDefault();
        setFocus(target);
      } else if (event.key === "Escape" && selected) {
        setSelected(null);
      } else if ((event.key === "=" || event.key === "+") && !event.ctrlKey && !event.metaKey) {
        zoomBy(1.25);
      } else if (event.key === "-" && !event.ctrlKey && !event.metaKey) {
        zoomBy(0.8);
      } else if (event.key === "!" || (event.shiftKey && event.code === "Digit1")) {
        fit();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [fit, focus, present, selected, startPresent, zoomBy]);

  function onPointerDown(event: ReactPointerEvent<HTMLDivElement>) {
    const target = event.target as HTMLElement;
    if (target.closest("[data-ui]")) return;
    pointers.current.set(event.pointerId, { x: event.clientX, y: event.clientY });
    root.current?.focus({ preventScroll: true });
    if (pointers.current.size === 2) {
      // A second finger turns the drag into a pinch.
      const [a, b] = [...pointers.current.values()];
      gesture.current = { kind: "pinch", distance: Math.hypot(a.x - b.x, a.y - b.y), center: { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 }, view: viewRef.current };
      setPanning(true);
      return;
    }
    if (pointers.current.size > 2 || event.button === 2) return;
    try {
      root.current?.setPointerCapture(event.pointerId);
    } catch {
      // A pointer the browser no longer tracks (it lifted on the way here) cannot be captured; the drag
      // still works while it stays over the canvas.
    }
    const board = target.closest("[data-board]")?.getAttribute("data-board") ?? null;
    gesture.current = { kind: "pan", pointerId: event.pointerId, start: { x: event.clientX, y: event.clientY }, view: viewRef.current, moved: false, target: board };
  }

  function onPointerMove(event: ReactPointerEvent<HTMLDivElement>) {
    if (!pointers.current.has(event.pointerId)) return;
    pointers.current.set(event.pointerId, { x: event.clientX, y: event.clientY });
    const current = gesture.current;
    if (!current) return;
    if (current.kind === "pinch") {
      const [a, b] = [...pointers.current.values()];
      if (!a || !b || !root.current) return;
      const rect = root.current.getBoundingClientRect();
      const distance = Math.hypot(a.x - b.x, a.y - b.y);
      const center = { x: (a.x + b.x) / 2 - rect.left, y: (a.y + b.y) / 2 - rect.top };
      const start = { x: current.center.x - rect.left, y: current.center.y - rect.top };
      const zoomed = zoomAround(current.view, distance / Math.max(1, current.distance), start.x, start.y);
      setView({ ...zoomed, x: zoomed.x + center.x - start.x, y: zoomed.y + center.y - start.y });
      return;
    }
    if (current.pointerId !== event.pointerId) return;
    const dx = event.clientX - current.start.x;
    const dy = event.clientY - current.start.y;
    if (!current.moved && Math.hypot(dx, dy) < DRAG_THRESHOLD) return;
    if (!current.moved) {
      current.moved = true;
      setPanning(true);
    }
    setView({ ...current.view, x: current.view.x + dx, y: current.view.y + dy });
  }

  function onPointerUp(event: ReactPointerEvent<HTMLDivElement>) {
    pointers.current.delete(event.pointerId);
    const current = gesture.current;
    if (!current) return;
    if (current.kind === "pinch") {
      if (pointers.current.size < 2) {
        gesture.current = null;
        setPanning(false);
      }
      return;
    }
    if (current.pointerId !== event.pointerId) return;
    gesture.current = null;
    setPanning(false);
    // A press that did not move chooses what it was on: an artboard (whose page then takes the
    // pointer), or nothing.
    if (!current.moved) setSelected(current.target);
  }

  function onPointerCancel(event: ReactPointerEvent<HTMLDivElement>) {
    pointers.current.delete(event.pointerId);
    gesture.current = null;
    setPanning(false);
  }

  function onDoubleClick(event: React.MouseEvent<HTMLDivElement>) {
    // Not event.target: under the pointer capture the press took, a click is reported on the canvas.
    const hit = (document.elementFromPoint(event.clientX, event.clientY) ?? event.target) as HTMLElement;
    if (hit.closest("[data-ui]")) return;
    const path = hit.closest("[data-board]")?.getAttribute("data-board");
    if (path) setFocus(path);
  }

  const live = useMemo(() => liveBoards(boards, view, size.width, size.height), [boards, view, size]);

  const learn = tweaks.learn;
  const onReady = useCallback((path: string, message: BridgeReady) => learn(path, message.tweaks), [learn]);
  const onError = useCallback((src: string, message: BridgeError) => {
    setErrors((current) => ({ ...current, [src]: [...(current[src] ?? []), message].slice(-20) }));
  }, []);

  const step = Math.max(GRID * view.zoom, 1);
  let grid = step;
  while (grid < 12) grid *= 4;
  const surface: CSSProperties = { backgroundSize: `${grid}px ${grid}px`, backgroundPosition: `${view.x}px ${view.y}px` };
  const world: CSSProperties = { transform: `translate(${view.x}px, ${view.y}px) scale(${view.zoom})`, ["--af-zoom" as string]: String(view.zoom) };
  const focusBoard = focus ? design.boards.find((board) => board.path === focus) ?? null : null;
  const focusList = focusBoard ? design.boards.filter((board) => board.page === focusBoard.page) : [];
  const focusAt = focusBoard ? focusList.indexOf(focusBoard) : -1;
  const presented = present !== null ? order[present] ?? null : null;

  return (
    <div className="af-canvas-wrap">
      <div
        ref={root}
        className={`af-canvas ${panning ? "panning" : ""}`}
        style={surface}
        tabIndex={0}
        role="application"
        aria-label={label}
        aria-roledescription={t("artifacts.canvas.role")}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerCancel={onPointerCancel}
        onDoubleClick={onDoubleClick}
      >
        <div className="af-world" style={world}>
          {notes.map((note) => <Note key={note.id} note={note} />)}
          {boards.map((board) => {
            const src = sources.get(board.path) ?? "";
            return (
              <Board
                key={board.path}
                board={board}
                src={live.has(board.path) ? src : null}
                selected={selected === board.path}
                values={tweaks.values[board.path]}
                labelSize={live.has(board.path) ? 0 : Math.min(board.h / 4, 14 / view.zoom)}
                onReady={onReady}
                onError={onError}
              />
            );
          })}
        </div>
        <div className="af-strips" aria-hidden={false}>
          {boards.map((board) => {
            const width = board.w * view.zoom;
            const left = view.x + board.x * view.zoom;
            const top = view.y + board.y * view.zoom - STRIP_H;
            if (width < 24 || left > size.width || left + width < 0 || top > size.height || top + STRIP_H < 0) return null;
            const src = sources.get(board.path) ?? "";
            const failed = errors[src] ?? [];
            return (
              <div key={board.path} className={`af-strip ${selected === board.path ? "selected" : ""}`} data-board={board.path} style={{ left, top, width }}>
                <span className="af-strip-name">{boardName(board)}</span>
                {failed.length > 0 && (
                  <span className="af-strip-error" role="img" aria-label={plural("artifacts.errors", failed.length)} title={failed.map((item) => item.message).join("\n")}>
                    <Icon name="alert" size={12} />{failed.length}
                  </span>
                )}
              </div>
            );
          })}
        </div>
        {!boards.length && !notes.length && <div className="af-canvas-empty">{t("artifacts.design.empty")}</div>}
      </div>
      {design.pages.length > 1 && (
        <div className="af-pages" data-ui="" role="tablist" aria-label={t("artifacts.pages")}>
          {design.pages.map((item) => (
            <button key={item.id} type="button" role="tab" aria-selected={item.id === page} className={`af-page ${item.id === page ? "on" : ""}`} onClick={() => { setPage(item.id); setSelected(null); }}>{item.name}</button>
          ))}
        </div>
      )}
      <div className="af-tools" data-ui="">
        <IconButton icon="minus" size={28} label={t("artifacts.zoom.out")} onClick={() => zoomBy(0.8)} />
        <button type="button" className="af-zoom" onClick={() => zoomBy(1 / view.zoom)} title={t("artifacts.zoom.actual")} aria-label={t("artifacts.zoom.actual")}>{Math.round(view.zoom * 100)}%</button>
        <IconButton icon="plus" size={28} label={t("artifacts.zoom.in")} onClick={() => zoomBy(1.25)} />
        <IconButton icon="target" size={28} label={t("artifacts.fit")} onClick={fit} />
        <span className="af-tools-gap" />
        <IconButton icon="play" size={28} label={t("artifacts.present")} kbd="Ctrl+Enter" onClick={() => startPresent(selected)} disabled={!boards.length} />
      </div>
      {focusBoard && (
        <Stage
          variant="focus"
          board={focusBoard}
          src={sources.get(focusBoard.path) ?? ""}
          values={tweaks.values[focusBoard.path]}
          errors={errors[sources.get(focusBoard.path) ?? ""] ?? []}
          at={focusAt}
          count={focusList.length}
          onMove={(by) => { const next = focusList[focusAt + by]; if (next) setFocus(next.path); }}
          onClose={() => { setSelected(focusBoard.path); setFocus(null); root.current?.focus({ preventScroll: true }); }}
          onPresent={() => startPresent(focusBoard.path)}
          onReady={onReady}
          onError={onError}
        />
      )}
      {presented && present !== null && createPortal(
        <Stage
          variant="present"
          board={presented}
          src={sources.get(presented.path) ?? ""}
          values={tweaks.values[presented.path]}
          errors={[]}
          at={present}
          count={order.length}
          onMove={(by) => setPresent((current) => (current === null ? current : Math.min(order.length - 1, Math.max(0, current + by))))}
          onClose={() => { setSelected(presented.path); setPresent(null); root.current?.focus({ preventScroll: true }); }}
          onReady={onReady}
          onError={onError}
        />,
        document.body,
      )}
    </div>
  );
}

type BoardProps = {
  board: Artboard;
  /** The frame's address while it runs; null draws the plain card. */
  src: string | null;
  selected: boolean;
  values: TweakValues | undefined;
  /** The placeholder's name size in canvas units, so it reads at about the same size at any zoom. */
  labelSize: number;
  onReady: (path: string, message: BridgeReady) => void;
  onError: (src: string, message: BridgeError) => void;
};

/** How long a chosen artboard keeps its shield: the second press of a double click lands on the
 *  shield and focuses the artboard, rather than inside the page the first press opened. */
const SHIELD_LINGER_MS = 400;

/** One artboard. Until it is chosen, a clear shield lies over its page, so a drag across it pans the
 *  canvas and a double click focuses it; once chosen, the page takes the pointer. */
const Board = memo(function Board({ board, src, selected, values, labelSize, onReady, onError }: BoardProps) {
  const [open, setOpen] = useState(false);
  useEffect(() => {
    if (!selected) {
      setOpen(false);
      return;
    }
    const timer = window.setTimeout(() => setOpen(true), SHIELD_LINGER_MS);
    return () => window.clearTimeout(timer);
  }, [selected]);
  const style: CSSProperties = { left: board.x, top: board.y, width: board.w, height: board.h, borderRadius: board.radius || undefined };
  return (
    <div className={`af-board ${selected ? "selected" : ""} ${src ? "live" : "waiting"}`} data-board={board.path} style={style}>
      {src ? (
        <ArtifactFrame
          src={src}
          title={boardName(board)}
          width={board.w}
          height={board.h}
          className="af-board-frame"
          values={values}
          onReady={(message) => onReady(board.path, message)}
          onError={(message) => onError(src, message)}
        />
      ) : (
        <div className="af-board-wait" style={{ fontSize: labelSize || undefined }}><span>{boardName(board)}</span></div>
      )}
      {!open && <div className="af-board-shield" />}
    </div>
  );
});

const FILLS: Record<string, string> = {
  gray: "#e7e7ea", yellow: "#fdf0a6", red: "#fbc8c4", orange: "#fdd9b5", green: "#cdeccb", teal: "#c3ebe6", blue: "#cadcfb", purple: "#ddd1fa", pink: "#f9cfe6",
};

/** A title over a row of artboards, or a sticky beside them: words the agent left on the canvas,
 *  sized in the canvas's own units so they scale with it. */
function Note({ note }: { note: DesignNote }) {
  if (note.kind === "title") {
    return <div className="af-note-title" data-note={note.id} style={{ left: note.x, top: note.y, maxWidth: note.maxW, fontSize: TITLE_SIZE }}>{note.text}</div>;
  }
  return <div className="af-sticky" data-note={note.id} data-fill={note.fill} style={{ left: note.x, top: note.y, width: note.w, fontSize: STICKY_SIZE, background: FILLS[note.fill] }}>{note.text}</div>;
}

type StageProps = {
  variant: "focus" | "present";
  board: Artboard;
  src: string;
  values: TweakValues | undefined;
  errors: BridgeError[];
  at: number;
  count: number;
  onMove: (by: number) => void;
  onClose: () => void;
  onPresent?: () => void;
  onReady: (path: string, message: BridgeReady) => void;
  onError: (src: string, message: BridgeError) => void;
};

/**
 * One artboard over the canvas: focused, it fills the canvas's room under a bar of its own; presented,
 * it fills the window. A frame of a fixed size is shown whole, scaled down when the room is smaller,
 * never up; a fluid one (`expand: "fill"`) takes the room as it is. Escape leaves and the arrows step
 * through the artboards; both are heard on the window, as the stage has the screen to itself.
 */
function Stage({ variant, board, src, values, errors, at, count, onMove, onClose, onPresent, onReady, onError }: StageProps) {
  const room = useRef<HTMLDivElement>(null);
  const [space, setSpace] = useState({ width: 0, height: 0 });
  useLayer(onClose);
  useLayoutEffect(() => {
    const element = room.current;
    if (!element) return;
    const measure = () => setSpace({ width: element.clientWidth, height: element.clientHeight });
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (typing(event.target)) return;
      const back = event.key === "ArrowLeft" || event.key === "ArrowUp" || event.key === "PageUp";
      const forward = event.key === "ArrowRight" || event.key === "ArrowDown" || event.key === "PageDown" || (variant === "present" && event.key === " ");
      if (back || forward) {
        event.preventDefault();
        onMove(back ? -1 : 1);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onMove, variant]);
  // Into the stage, so the keys are heard here and not by whatever had the focus under it.
  const shell = useRef<HTMLDivElement>(null);
  useEffect(() => { shell.current?.focus({ preventScroll: true }); }, []);

  const scale = board.fill ? 1 : fitScale(board.w, board.h, space.width, space.height);
  const width = board.fill ? space.width : board.w;
  const height = board.fill ? space.height : board.h;
  const frame: CSSProperties = { width, height, transform: scale !== 1 ? `scale(${scale})` : undefined, borderRadius: board.radius || undefined };
  const counter = t("artifacts.counter", { at: at + 1, count });
  return (
    <div ref={shell} className={`af-stage ${variant}`} role="dialog" aria-modal={variant === "present"} aria-label={boardName(board)} tabIndex={-1} data-own-keys="">
      {variant === "focus" && (
        <div className="af-stage-bar">
          <IconButton icon="close" label={t("artifacts.focus.leave")} onClick={onClose} />
          <strong className="af-stage-name">{boardName(board)}</strong>
          {errors.length > 0 && <span className="af-stage-error" title={errors.map((item) => item.message).join("\n")}><Icon name="alert" size={14} />{errors[errors.length - 1].message}</span>}
          <span className="af-stage-gap" />
          <IconButton icon="back" label={t("artifacts.previous")} disabled={at <= 0} onClick={() => onMove(-1)} />
          <span className="af-stage-count">{counter}</span>
          <IconButton icon="forward" label={t("artifacts.next")} disabled={at >= count - 1} onClick={() => onMove(1)} />
          {onPresent && <IconButton icon="play" label={t("artifacts.present")} onClick={onPresent} />}
        </div>
      )}
      <div ref={room} className="af-stage-room">
        {space.width > 0 && (
          <div className="af-stage-fit" style={{ width: width * scale, height: height * scale }}>
            <ArtifactFrame
              key={src}
              src={src}
              title={boardName(board)}
              className="af-stage-frame"
              style={frame}
              values={values}
              onReady={(message) => onReady(board.path, message)}
              onError={(message) => onError(src, message)}
            />
          </div>
        )}
      </div>
      {variant === "present" && (
        <div className="af-present-bar" data-ui="">
          <IconButton icon="back" label={t("artifacts.previous")} disabled={at <= 0} onClick={() => onMove(-1)} />
          <span className="af-stage-count">{counter}</span>
          <IconButton icon="forward" label={t("artifacts.next")} disabled={at >= count - 1} onClick={() => onMove(1)} />
          <IconButton icon="close" label={t("artifacts.present.leave")} onClick={onClose} />
        </div>
      )}
    </div>
  );
}
