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
//
// The live version can be edited. In Select mode the pages stop taking presses for themselves and
// say which element the pointer chose instead; the panel beside the canvas edits that element, and
// every edit is a change to the artboard's source that the editor's hub saves (editor.ts). In
// Comment mode a press pins a comment where it lands instead: on an element of an artboard (by its
// address, so the pin follows the element) or on the canvas itself.
//
// In Play (Present, and a focused artboard) a link between artboards moves to the other artboard,
// with the way back kept: the page hands the link over and the canvas follows it (links.ts).

import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore, type CSSProperties, type PointerEvent as ReactPointerEvent } from "react";
import { createPortal } from "react-dom";
import { Icon } from "../icons";
import { plural, t } from "../i18n";
import { IconButton } from "../ui/primitives";
import { useLayer } from "../ui/primitives/layers";
import { ArtifactFrame, useTweakStore, type Box, type BridgeEdit, type BridgeError, type BridgeReady, type FrameHandle, type TweakValues } from "./bridge";
import { CommentComposer, PinLayer, ThreadCard, type CommentFlow, type PlacedPin } from "./Comments";
import { elementAddress, parseAddress, placePin, rememberPlaces, rememberedPlaces, type Thread } from "./threads";
import { EditorHub, type CanvasMode, type HubEnv, type Notice, type Transport } from "./editor";
import { EditorPanel } from "./EditorPanel";
import { caption } from "./LayersTab";
import { pushTrail, resolveLink } from "./links";
import { WRAP_FLEX } from "./PropertiesTab";
import { addressOf, resolve } from "./source";
import type { SelectionEntry } from "./viewcontext";
import "./editor.css";
import {
  STICKY_SIZE, STRIP_H, TITLE_SIZE, boardName, bounds, fitScale, fitView, frameSrc, intersects, liveBoards, noteBox, visibleRect, zoomAround,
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

/** What the canvas needs to edit the version it shows: how to read and publish an artboard, which
 *  version that is, and whom to tell. Left out for a version that is only looked at. */
export type Editing = { transport: Transport; version: number; onPublished: () => void; notify: (notice: Notice) => void; onEdited?: () => void };

/** What the canvas shows, as the view context and the export menu read it. */
export type CanvasState = {
  mode: "canvas" | "focused" | "present";
  /** The design's page on screen, by id and by name. */
  page: string | null;
  pageName: string;
  /** The artboard in hand: presented, focused or chosen. */
  board: string | null;
  boardName: string;
  visible: string[];
  selected: string[];
  selection: SelectionEntry[];
  words: string;
  dirty: boolean;
  errors: { path: string; message: string }[];
};

/** The canvas writes `read` as it draws and calls `touch` after: whoever holds the probe reads the
 *  state only when it needs it, so a pan costs it nothing. */
export type CanvasProbe = { read: (() => CanvasState) | null; touch: () => void };

export type DesignCanvasProps = {
  design: DesignIndex;
  base: string;
  files: readonly VersionFile[];
  label: string;
  /** A phone or a column as narrow as the chat's panel: less margin around the fit. */
  compact?: boolean;
  editing?: Editing;
  /** The live version's comments; left out for a version that is only looked at. */
  comments?: CommentFlow;
  probe?: CanvasProbe;
};

const NO_TRANSPORT: Transport = { read: () => Promise.reject(new Error("read only")), publish: () => Promise.reject(new Error("read only")) };

/** Where a pin or a box over the canvas is drawn: its place in the view, and the room it has. */
type Room = { width: number; height: number };

export function DesignCanvas({ design, base, files, label, compact = false, editing, comments, probe }: DesignCanvasProps) {
  const root = useRef<HTMLDivElement>(null);
  const wrap = useRef<HTMLDivElement>(null);
  const [view, setView] = useState<View>({ x: 0, y: 0, zoom: 1 });
  const viewRef = useRef(view);
  viewRef.current = view;
  const [size, setSize] = useState({ width: 0, height: 0 });
  const [page, setPage] = useState<string | null>(design.pages[0]?.id ?? null);
  const [selected, setSelected] = useState<string | null>(null);
  const [panning, setPanning] = useState(false);
  const [focus, setFocus] = useState<string | null>(() => (design.launch.view === "focused" ? design.launch.file ?? design.boards[0]?.path ?? null : null));
  const [present, setPresent] = useState<number | null>(null);
  /** The artboards Play left by following links, the last one first back. */
  const [trail, setTrail] = useState<string[]>([]);
  const [errors, setErrors] = useState<Record<string, BridgeError[]>>({});
  /** Where each pinned element of each artboard is, as its page last said: by artboard, then by
   *  `tid:path`; no box for an address the page found nothing at. */
  const [pinRects, setPinRects] = useState<Record<string, Record<string, Box | null>>>({});
  /** The words last highlighted in an artboard, by artboard. */
  const words = useRef<Record<string, string>>({});
  const tweaks = useTweakStore();
  const [panelOpen, setPanelOpen] = useState(true);
  const frames = useRef(new Map<string, FrameHandle>());
  const register = useCallback((path: string, handle: FrameHandle | null) => {
    if (handle) frames.current.set(path, handle);
    else frames.current.delete(path);
  }, []);
  // The editor's state outlives every render and is not React's: the hub is made once and handed
  // this render's closures each time.
  const hubEnv: HubEnv = {
    transport: editing?.transport ?? NO_TRANSPORT,
    post: (path, message) => frames.current.get(path)?.post(message),
    srcOf: (path, list) => frameSrc(base, path, list),
    published: () => editing?.onPublished(),
    notify: (notice) => editing?.notify(notice),
    edited: () => editing?.onEdited?.(),
  };
  const hubRef = useRef<EditorHub | null>(null);
  if (!hubRef.current) hubRef.current = new EditorHub(hubEnv);
  else hubRef.current.setEnv(hubEnv);
  const hub = hubRef.current;
  useSyncExternalStore(hub.subscribe, hub.snapshot);
  const mode: CanvasMode = editing ? hub.mode : "view";
  const version = editing?.version ?? 0;
  useEffect(() => hub.sync(files, version), [files, hub, version]);
  // What is unsaved when the view goes is saved on the way out.
  useEffect(() => () => { void hub.flush(); }, [hub]);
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

  // A mouse wheel arrives in whole notches with nothing sideways and zooms; a trackpad's two
  // fingers arrive as small mixed deltas and pan, and its pinch arrives with ctrlKey and zooms.
  const wheel = useCallback((deltaX: number, deltaY: number, unit: number, chord: boolean, clientX: number, clientY: number) => {
    const notch = unit === 1 || (Math.abs(deltaX) < 0.5 && Math.abs(deltaY) >= 50 && Number.isInteger(deltaY));
    if (chord || notch) zoomBy(Math.exp(-deltaY * (unit === 1 ? 0.05 : 0.0022)), clientX, clientY);
    else setView((current) => ({ ...current, x: current.x - deltaX, y: current.y - deltaY }));
  }, [zoomBy]);

  // Our own wheel listener, not React's passive one: a zoom that also scrolled the page behind would jump.
  useEffect(() => {
    const element = root.current;
    if (!element) return;
    const onWheel = (event: WheelEvent) => {
      if ((event.target as HTMLElement).closest?.("[data-ui]")) return;
      event.preventDefault();
      wheel(event.deltaX, event.deltaY, event.deltaMode, event.ctrlKey || event.metaKey, event.clientX, event.clientY);
    };
    element.addEventListener("wheel", onWheel, { passive: false });
    return () => element.removeEventListener("wheel", onWheel);
  }, [wheel]);

  const order = boards;
  const startPresent = useCallback((from?: string | null) => {
    if (!boardsRef.current.length) return;
    const at = from ? boardsRef.current.findIndex((board) => board.path === from) : 0;
    setFocus(null);
    setPresent(Math.max(0, at));
  }, []);

  // The editor's keys, by the key's place on the keyboard so they are the same in any layout. They
  // come from the window and, while a page being pointed at has the focus, from that page, which
  // hands them over. True when the key was the editor's.
  const editorKey = useCallback((key: string, code: string, chord: boolean, shift: boolean): boolean => {
    if (!editing) return false;
    if (!chord && code === "KeyV") { hub.setMode("select"); return true; }
    if (!chord && code === "KeyH") { hub.setMode("view"); return true; }
    if (!chord && code === "KeyC" && comments) { hub.setMode("comment"); return true; }
    if (hub.mode !== "select") return false;
    if (chord && code === "KeyZ") { if (shift) hub.redo(); else hub.undo(); return true; }
    if (chord && code === "KeyY") { hub.redo(); return true; }
    if (chord && code === "KeyS") { void hub.flush(); return true; }
    if (!hub.selection) return false;
    if (key === "Delete" || key === "Backspace") { hub.edit((targets) => ({ kind: "remove", targets })); return true; }
    if (chord && code === "KeyD") { hub.edit((targets) => ({ kind: "duplicate", targets })); return true; }
    if (chord && code === "KeyG") { hub.edit((targets) => ({ kind: "wrap", targets, css: WRAP_FLEX })); return true; }
    if (key === "Escape") {
      // Out one level: the element around the chosen one, and nothing once there is none.
      const chosen = hub.chosen();
      const last = chosen[chosen.length - 1];
      const above = last && last.parent !== null ? hub.editor(hub.selection.board)?.doc?.elements[last.parent] : null;
      hub.select(hub.selection.board, above ? [addressOf(above)] : []);
      return true;
    }
    return false;
  }, [comments, editing, hub]);

  // The canvas's keys, heard on the window while the focus is on the canvas or on nothing in
  // particular: a frame that has the focus keeps its keys to itself, as it must.
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      // A key a layer already took (the Escape that closed a focused artboard) is not the canvas's
      // too: React commits between the layer's listener and this one, so this one is already the
      // canvas's again, and the same Escape went on to clear the artboard the layer had just chosen.
      if (event.defaultPrevented || focus !== null || present !== null || typing(event.target)) return;
      const active = document.activeElement;
      // The panel's buttons are the canvas's too: Undo right after a press on one of them must work.
      if (active && active !== document.body && !wrap.current?.contains(active)) return;
      if (editorKey(event.key, event.code, event.ctrlKey || event.metaKey, event.shiftKey)) {
        event.preventDefault();
        return;
      }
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
  }, [editorKey, fit, focus, present, selected, startPresent, zoomBy]);

  // In Select mode the panel is about the artboard that is chosen; choosing none lets its elements go.
  useEffect(() => {
    if (mode === "select") hub.activate(selected);
  }, [hub, mode, selected]);

  // What a page says that is not the editor's: a press in Comment mode, where pinned elements are,
  // highlighted words, a link. Read through a ref so the artboards' handler stays the same function.
  const pageSaid = useRef<(path: string, message: BridgeEdit) => boolean>(() => false);
  const onEdit = useCallback((path: string, message: BridgeEdit) => {
    if (pageSaid.current(path, message)) return;
    if (message.type === "select") {
      hub.frameSelected(path, message.items, message.live);
      setSelected(path);
      if (message.items.length) setPanelOpen(true);
      // The press landed in the page, which does not take the focus while it is being pointed at: the
      // canvas takes it, so a field of the panel that was being typed into is finished and the
      // editor's keys (Delete, Undo) are heard next. Not from a page that has the focus already: it
      // took it to edit words in place (the second press of that double click is this message), and
      // taking it back would end the edit before a letter was typed; its keys are handed over anyway.
      if (message.pointer && !(document.activeElement instanceof HTMLIFrameElement)) root.current?.focus({ preventScroll: true });
    } else if (message.type === "text") {
      hub.apply(path, { kind: "text", target: { tid: message.tid, path: message.path }, text: message.text });
    } else if (message.type === "key") {
      editorKey(message.key, message.code, message.ctrl, message.shift);
    } else if (message.type === "wheel") {
      const board = boardsRef.current.find((item) => item.path === path);
      const rect = root.current?.getBoundingClientRect();
      if (!board || !rect) return;
      const at = viewRef.current;
      wheel(message.dx, message.dy, message.unit, message.ctrl, rect.left + at.x + (board.x + message.x) * at.zoom, rect.top + at.y + (board.y + message.y) * at.zoom);
    }
  }, [editorKey, hub, wheel]);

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
    // pointer), or nothing. In Comment mode it pins a comment there instead.
    if (current.moved) return;
    if (mode === "comment" && comments) {
      canvasComment(event.clientX, event.clientY, current.target);
      return;
    }
    setSelected(current.target);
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
  const askPins = useRef<(path: string) => void>(() => undefined);
  const onReady = useCallback((path: string, message: BridgeReady) => {
    learn(path, message.tweaks);
    hub.frameReady(path);
    askPins.current(path);
  }, [hub, learn]);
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

  // -- links between artboards ---------------------------------------------------------------

  const boardPaths = useMemo(() => design.boards.map((board) => board.path), [design.boards]);
  /** Bring an artboard to the middle of the view at the zoom it has, on its own page. */
  const centre = useCallback((path: string) => {
    const board = design.boards.find((item) => item.path === path);
    const element = root.current;
    if (!board || !element) return;
    if (board.page !== page) {
      fittedFor.current = board.page ?? "";
      setPage(board.page);
    }
    setView((current) => ({ ...current, x: element.clientWidth / 2 - (board.x + board.w / 2) * current.zoom, y: element.clientHeight / 2 - (board.y + board.h / 2) * current.zoom }));
    setSelected(path);
  }, [design.boards, page]);

  /** Play moves to another artboard: the one on screen joins the trail Back walks. */
  const playTo = useCallback((path: string, remember: boolean) => {
    const board = design.boards.find((item) => item.path === path);
    if (!board) return;
    const from = presented?.path ?? focus;
    if (remember && from) setTrail((current) => pushTrail(current, from));
    if (present !== null) {
      const list = design.boards.filter((item) => item.page === board.page);
      if (board.page !== page) {
        fittedFor.current = board.page ?? "";
        setPage(board.page);
      }
      setPresent(Math.max(0, list.indexOf(board)));
    } else setFocus(path);
  }, [design.boards, focus, page, present, presented]);

  const follow = useCallback((from: string, href: string, played: boolean) => {
    const target = resolveLink(from, href, boardPaths);
    if (target.kind === "external") window.open(target.url, "_blank", "noopener,noreferrer");
    else if (target.kind === "board" && target.path !== from) {
      if (played) playTo(target.path, true);
      else centre(target.path);
    }
  }, [boardPaths, centre, playTo]);

  const back = useCallback(() => {
    const last = trail[trail.length - 1];
    if (!last) return;
    setTrail(trail.slice(0, -1));
    playTo(last, false);
  }, [playTo, trail]);
  // Leaving Play forgets the way back.
  useEffect(() => {
    if (focus === null && present === null) setTrail([]);
  }, [focus, present]);

  const onStageEdit = useCallback((path: string, message: BridgeEdit) => {
    if (message.type === "navigate") follow(path, message.href, true);
    else if (message.type === "words") words.current = { [path]: message.text };
  }, [follow]);

  // -- comments ------------------------------------------------------------------------------

  const threads = comments?.threads ?? null;
  /** Which elements of each artboard threads are pinned to, as `tid:path`. */
  const pinned = useMemo(() => {
    const out: Record<string, { tid: number; path: string }[]> = {};
    for (const thread of threads ?? []) {
      const parsed = thread.anchor.address ? parseAddress(thread.anchor.address) : null;
      if (!parsed) continue;
      (out[parsed.file] ??= []).push({ tid: parsed.tid, path: parsed.path });
    }
    return out;
  }, [threads]);
  const pinnedKey = JSON.stringify(pinned);
  askPins.current = (path: string) => {
    const items = pinned[path];
    if (items?.length) frames.current.get(path)?.post({ type: "pins", items });
  };
  useEffect(() => {
    for (const path of Object.keys(pinned)) askPins.current(path);
    // The frames that run change with the view; each is asked again once it is ready (onReady).
  }, [pinnedKey]); // eslint-disable-line react-hooks/exhaustive-deps

  // An older thread's address is checked against the live source, which the editor reads.
  useEffect(() => {
    if (!editing) return;
    for (const thread of threads ?? []) {
      const parsed = thread.anchor.address ? parseAddress(thread.anchor.address) : null;
      if (parsed && (thread.anchor.version ?? version) < version && design.boards.some((board) => board.path === parsed.file) && !hub.editor(parsed.file)) hub.open(parsed.file);
    }
  }, [design.boards, editing, hub, threads, version]);

  const places = useRef<Record<string, { x: number; y: number }> | null>(null);
  if (comments && places.current === null) places.current = rememberedPlaces(comments.artifactId);
  const placesDirty = useRef(false);

  /** Each thread's pin in the artboard's (or the canvas's) own units, and the artboard it is on. */
  const pinPlaces = useMemo(() => {
    const out: { thread: Thread; board: Artboard | null; x: number; y: number; free: boolean; changed: boolean }[] = [];
    for (const thread of threads ?? []) {
      const parsed = thread.anchor.address ? parseAddress(thread.anchor.address) : null;
      const file = parsed?.file ?? thread.anchor.file ?? null;
      const board = file ? design.boards.find((item) => item.path === file) ?? null : null;
      if (file && !board) continue;
      const doc = parsed ? hub.editor(parsed.file)?.doc ?? null : null;
      const rect = parsed ? (pinRects[parsed.file] ? pinRects[parsed.file][`${parsed.tid}:${parsed.path}`] : undefined) : undefined;
      const place = placePin({
        anchor: thread.anchor,
        liveVersion: version,
        inSource: parsed && doc ? resolve(doc, { tid: parsed.tid, path: parsed.path }) !== null : null,
        rect,
        remembered: places.current?.[thread.id] ?? null,
        board: board ? { w: board.w, h: board.h } : null,
      });
      if (!place) continue;
      if (place.space === "board" && !place.free && rect && places.current) {
        const kept = places.current[thread.id];
        if (!kept || Math.abs(kept.x - place.x) > 1 || Math.abs(kept.y - place.y) > 1) {
          places.current[thread.id] = { x: place.x, y: place.y };
          placesDirty.current = true;
        }
      }
      out.push({ thread, board: place.space === "board" ? board : null, x: place.x, y: place.y, free: place.free, changed: place.changed });
    }
    return out;
    // `hub.revision` moves when a source is read, which is when an older address can be checked.
  }, [design.boards, hub, hub.revision, pinRects, threads, version]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!placesDirty.current || !comments || !places.current) return;
    placesDirty.current = false;
    const timer = window.setTimeout(() => rememberPlaces(comments.artifactId, places.current ?? {}), 500);
    return () => window.clearTimeout(timer);
  });

  const toScreen = (board: Artboard | null, x: number, y: number) => ({ left: view.x + ((board?.x ?? 0) + x) * view.zoom, top: view.y + ((board?.y ?? 0) + y) * view.zoom });
  const openId = comments?.openId ?? null;
  const pins: PlacedPin[] = focus !== null || present !== null ? [] : pinPlaces.flatMap((item) => {
    if (item.thread.status === "resolved" && item.thread.id !== openId) return [];
    if (item.board && item.board.page !== page) return [];
    const at = toScreen(item.board, item.x, item.y);
    if (at.left < -20 || at.top < -20 || at.left > size.width + 20 || at.top > size.height + 20) return [];
    return [{ thread: item.thread, number: comments?.numbers.get(item.thread.id) ?? 0, ...at, free: item.free, changed: item.changed }];
  });
  const openPin = openId ? pinPlaces.find((item) => item.thread.id === openId) ?? null : null;
  const openThread = openId ? threads?.find((thread) => thread.id === openId) ?? null : null;

  /** What a thread is pinned to, in words: the artboard, and the element's own words when the source has them. */
  const where = useCallback((thread: Thread): string => {
    const parsed = thread.anchor.address ? parseAddress(thread.anchor.address) : null;
    const file = parsed?.file ?? thread.anchor.file ?? null;
    const board = file ? design.boards.find((item) => item.path === file) : null;
    if (!board) return file ? file : t("artifacts.comments.canvas");
    const doc = parsed ? hub.editor(parsed.file)?.doc : null;
    const node = doc && parsed ? resolve(doc, { tid: parsed.tid, path: parsed.path }) : null;
    const said = node ? caption(doc!, node) || `<${node.tag}>` : "";
    return said ? `${boardName(board)} · ${said}` : boardName(board);
  }, [design.boards, hub]);

  if (comments) {
    comments.reveal.current = (id: string) => {
      const item = pinPlaces.find((entry) => entry.thread.id === id);
      const element = root.current;
      if (!item || !element) return;
      if (item.board && item.board.page !== page) {
        fittedFor.current = item.board.page ?? "";
        setPage(item.board.page);
      }
      setFocus(null);
      setPresent(null);
      const x = (item.board?.x ?? 0) + item.x;
      const y = (item.board?.y ?? 0) + item.y;
      setView((current) => ({ ...current, x: element.clientWidth / 2 - x * current.zoom, y: element.clientHeight / 2 - y * current.zoom }));
    };
  }

  /** A comment pinned to a point of the canvas, or of an artboard whose page is not running. */
  function canvasComment(clientX: number, clientY: number, target: string | null) {
    const element = root.current;
    if (!comments || !element) return;
    const rect = element.getBoundingClientRect();
    const left = clientX - rect.left;
    const top = clientY - rect.top;
    const x = Math.round((left - view.x) / view.zoom);
    const y = Math.round((top - view.y) / view.zoom);
    const board = target ? design.boards.find((item) => item.path === target) ?? null : null;
    comments.setDraft({ anchor: { ...(board ? { file: board.path } : {}), x, y, version }, left, top, about: board ? boardName(board) : t("artifacts.comments.canvas") });
  }

  pageSaid.current = (path: string, message: BridgeEdit): boolean => {
    if (message.type === "pins") {
      const next: Record<string, Box | null> = {};
      for (const item of message.items) next[`${item.tid}:${item.path}`] = item.rect;
      setPinRects((current) => (JSON.stringify(current[path]) === JSON.stringify(next) ? current : { ...current, [path]: next }));
      return true;
    }
    if (message.type === "words") {
      words.current = { ...words.current, [path]: message.text };
      return true;
    }
    if (message.type === "navigate") {
      follow(path, message.href, false);
      return true;
    }
    if (message.type !== "select" || mode !== "comment") return false;
    // In Comment mode a press in a page pins a comment: to the element it chose, at the spot it
    // landed, or to the spot alone where the grammar cannot name the element.
    if (!message.pointer || !message.point || !comments) return true;
    const board = design.boards.find((item) => item.path === path);
    const element = root.current;
    if (!board || !element) return true;
    const point = message.point;
    const chosen = message.items[message.items.length - 1];
    const address = chosen ? elementAddress(path, chosen) : null;
    const box = message.live?.rect;
    const at = toScreen(board, point.x, point.y);
    const doc = hub.editor(path)?.doc;
    const node = doc && chosen ? resolve(doc, chosen) : null;
    const said = node ? caption(doc!, node) || `<${node.tag}>` : message.live?.text ? message.live.text.slice(0, 60) : "";
    if (address && box && box.w > 0 && box.h > 0) {
      const fx = Math.min(1, Math.max(0, (point.x - box.x) / box.w));
      const fy = Math.min(1, Math.max(0, (point.y - box.y) / box.h));
      comments.setDraft({ anchor: { file: path, address, x: Number(fx.toFixed(4)), y: Number(fy.toFixed(4)), version }, ...at, about: said ? `${boardName(board)} · ${said}` : boardName(board) });
    } else {
      comments.setDraft({ anchor: { file: path, x: Math.round(board.x + point.x), y: Math.round(board.y + point.y), version }, ...at, about: boardName(board) });
    }
    return true;
  };

  // The element a comment is being written about stays outlined in its page; once the box goes, the
  // outline goes with it.
  const draftFile = comments?.draft?.anchor.address ? comments.draft.anchor.file ?? null : null;
  const outlined = useRef<string | null>(null);
  useEffect(() => {
    if (outlined.current && outlined.current !== draftFile) frames.current.get(outlined.current)?.post({ type: "select-set", items: [] });
    outlined.current = draftFile;
  }, [draftFile]);
  // Leaving Comment mode lets go of a comment half written.
  const setDraft = comments?.setDraft;
  useEffect(() => {
    if (mode !== "comment" && setDraft) setDraft(null);
  }, [mode]); // eslint-disable-line react-hooks/exhaustive-deps

  // -- what the canvas shows, for the view context and the export menu ----------------------------

  if (probe) {
    probe.read = (): CanvasState => {
      const pageName = design.pages.find((item) => item.id === page)?.name ?? "";
      const stageBoard = presented ?? focusBoard;
      const shownBoard = stageBoard ?? (selected ? design.boards.find((item) => item.path === selected) ?? null : null) ?? (hub.selection ? design.boards.find((item) => item.path === hub.selection!.board) ?? null : null);
      const visible = stageBoard ? [stageBoard.path] : (() => {
        const area = visibleRect(viewRef.current, size.width, size.height);
        return boardsRef.current.filter((board) => intersects(area, board)).map((board) => board.path);
      })();
      const selection: SelectionEntry[] = [];
      const addresses: string[] = [];
      if (hub.selection && !stageBoard) {
        const doc = hub.editor(hub.selection.board)?.doc ?? null;
        for (const item of hub.selection.items) {
          const address = elementAddress(hub.selection.board, item);
          if (!address) continue;
          addresses.push(address);
          const node = doc ? resolve(doc, item) : null;
          selection.push({ id: address, kind: "element", label: node ? caption(doc!, node) || `<${node.tag}>` : `<${item.tag ?? "element"}>` });
        }
      }
      if (!selection.length && shownBoard) selection.push({ id: shownBoard.path, kind: "artboard", label: boardName(shownBoard) });
      if (openThread) selection.push({ id: openThread.id, kind: "comment", label: openThread.messages[0]?.text ?? "" });
      const errored = Object.entries(errors).flatMap(([src, list]) => {
        const path = [...sources.entries()].find(([, address]) => address === src)?.[0];
        return path && list.length ? [{ path, message: list[0].message }] : [];
      });
      const said = Object.entries(words.current).find(([path, text]) => text && (!stageBoard || path === stageBoard.path))?.[1] ?? "";
      return {
        mode: present !== null ? "present" : focus !== null ? "focused" : "canvas",
        page,
        pageName,
        board: shownBoard?.path ?? null,
        boardName: shownBoard ? boardName(shownBoard) : "",
        visible,
        selected: addresses,
        selection,
        words: said,
        dirty: hub.dirty(),
        errors: errored,
      };
    };
  }
  useEffect(() => { probe?.touch(); });

  // A page is not always told that the pointer left it for the app around it, and would go on
  // outlining the element it was last over. The app hears the pointer only while it is outside
  // every page, so that is when it says so: a few times a second at most, to every page.
  const unhovered = useRef(0);
  const onOutside = (event: ReactPointerEvent<HTMLDivElement>) => {
    // Over the layers list the outline is the list's own: the row under the pointer names it.
    if (mode === "view" || Date.now() - unhovered.current < 150 || (event.target as HTMLElement).closest?.(".af-ed-layers")) return;
    unhovered.current = Date.now();
    for (const frame of frames.current.values()) frame.post({ type: "hover", tid: null });
  };

  const accent = useMemo(() => (typeof window === "undefined" ? "" : getComputedStyle(document.documentElement).getPropertyValue("--primary").trim()), []);
  const activeEditor = hub.editor(hub.active);
  const saveState = hub.saveState();
  const elsewhere = hub.selection?.board ?? null;
  const showPanel = (mode === "select" || mode === "comment") && panelOpen && focus === null;
  // Under the canvas the panel takes close to half of it. With nothing chosen yet, the artboards are
  // fitted again into what is left, or the sheet opens over the very artboard the operator meant to
  // press. Not once something is chosen: the view is then where they put it. A layout effect, so
  // the mark is cleared before the canvas hears of its new size and fits itself.
  const sheetOpen = showPanel && compact;
  const sheetWas = useRef(false);
  useLayoutEffect(() => {
    if (sheetOpen && !sheetWas.current && !hub.selection) fittedFor.current = null;
    sheetWas.current = sheetOpen;
  }, [hub, sheetOpen]);

  return (
    <div ref={wrap} className={`af-canvas-wrap ${compact ? "stacked" : ""}`} onPointerMove={onOutside}>
     <div className="af-canvas-area">
      <div
        ref={root}
        className={`af-canvas ${panning ? "panning" : ""} mode-${mode}`}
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
            // The frame's address is the hub's to say while the artboard is being edited: a page that
            // already shows the operator's change does not load again for the version that saved it.
            const src = hub.srcFor(board.path, sources.get(board.path) ?? "");
            return (
              <Board
                key={board.path}
                board={board}
                src={live.has(board.path) ? src : null}
                selected={selected === board.path}
                values={tweaks.values[board.path]}
                labelSize={live.has(board.path) ? 0 : Math.min(board.h / 4, 14 / view.zoom)}
                mode={mode}
                zoom={mode !== "view" ? view.zoom : 1}
                accent={accent}
                dim={elsewhere !== null && elsewhere !== board.path}
                register={register}
                onReady={onReady}
                onError={onError}
                onEdit={onEdit}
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
              <div key={board.path} className={`af-strip ${selected === board.path ? "selected" : ""} ${elsewhere !== null && elsewhere !== board.path ? "dim" : ""}`} data-board={board.path} style={{ left, top, width }}>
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
      {editing && (
        <div className="af-modes" data-ui="" role="toolbar" aria-label={t("artifacts.edit.modes")}>
          <IconButton icon="hand" size={28} pressed={mode === "view"} label={t("artifacts.edit.mode.view")} kbd="H" onClick={() => hub.setMode("view")} />
          <IconButton icon="cursor" size={28} pressed={mode === "select"} label={t("artifacts.edit.mode.select")} kbd="V" onClick={() => hub.setMode("select")} />
          <IconButton icon="chat" size={28} disabled={!comments} pressed={mode === "comment"} label={t("artifacts.edit.mode.comment")} kbd="C" onClick={() => hub.setMode("comment")} />
          {mode === "comment" && (
            <>
              <span className="af-tools-gap" />
              <IconButton icon="panel" size={28} pressed={panelOpen} label={t("artifacts.edit.panel")} onClick={() => setPanelOpen((open) => !open)} />
            </>
          )}
          {mode === "select" && (
            <>
              <span className="af-tools-gap" />
              <IconButton icon="undo" size={28} disabled={!activeEditor?.canUndo} label={t("artifacts.edit.undo")} kbd="Ctrl+Z" onClick={() => hub.undo()} />
              <IconButton icon="redo" size={28} disabled={!activeEditor?.canRedo} label={t("artifacts.edit.redo")} kbd="Ctrl+Shift+Z" onClick={() => hub.redo()} />
              <IconButton icon="panel" size={28} pressed={panelOpen} label={t("artifacts.edit.panel")} onClick={() => setPanelOpen((open) => !open)} />
              {activeEditor && saveState === "error" && (
                <button type="button" className="af-save error" data-state="error" aria-label={t("artifacts.edit.save.retry")} title={t("artifacts.edit.save.retry")} onClick={() => { void hub.flush(); }}>
                  <span className="af-save-dot" aria-hidden="true" />
                  <span className="af-save-word">{t("artifacts.edit.save.error")}</span>
                </button>
              )}
              {activeEditor && saveState !== "error" && (
                <span className={`af-save ${saveState}`} role="status" data-state={saveState}>
                  <span className="af-save-dot" aria-hidden="true" />
                  <span className="af-save-word">{t(`artifacts.edit.save.${saveState}`)}</span>
                </span>
              )}
            </>
          )}
        </div>
      )}
      {comments && pins.length > 0 && <PinLayer pins={pins} openId={openId} onOpen={(id) => comments.open(openId === id ? null : id)} />}
      {comments?.draft && mode === "comment" && focus === null && present === null && <CommentComposer key={`${comments.draft.left}:${comments.draft.top}`} flow={comments} room={size} />}
      {comments && openThread && focus === null && present === null && (() => {
        const at = openPin ? toScreen(openPin.board, openPin.x, openPin.y) : { left: size.width / 2 - 150, top: 48 };
        return <ThreadCard key={openThread.id} flow={comments} thread={openThread} left={at.left} top={at.top} room={size} about={where(openThread)} />;
      })()}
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
          onBack={trail.length ? back : undefined}
          onReady={onReady}
          onError={onError}
          onEdit={onStageEdit}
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
          onBack={trail.length ? back : undefined}
          onReady={onReady}
          onError={onError}
          onEdit={onStageEdit}
        />,
        document.body,
      )}
     </div>
      {showPanel && <EditorPanel hub={hub} store={tweaks} sheet={compact} readOnlyCode={compact} onClose={() => setPanelOpen(false)} comments={comments} where={where} commenting={mode === "comment"} />}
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
  mode: CanvasMode;
  zoom: number;
  accent: string;
  /** An element of another artboard is chosen: this one steps back. */
  dim: boolean;
  register: (path: string, handle: FrameHandle | null) => void;
  onReady: (path: string, message: BridgeReady) => void;
  onError: (src: string, message: BridgeError) => void;
  onEdit: (path: string, message: BridgeEdit) => void;
};

/** How long a chosen artboard keeps its shield: the second press of a double click lands on the
 *  shield and focuses the artboard, rather than inside the page the first press opened. */
const SHIELD_LINGER_MS = 400;

/** One artboard. Until it is chosen, a clear shield lies over its page, so a drag across it pans the
 *  canvas and a double click focuses it; once chosen, the page takes the pointer. In Select mode
 *  no artboard has a shield: every page answers the pointer by saying which element it is on. */
const Board = memo(function Board({ board, src, selected, values, labelSize, mode, zoom, accent, dim, register, onReady, onError, onEdit }: BoardProps) {
  const [open, setOpen] = useState(false);
  const handle = useCallback((frame: FrameHandle | null) => register(board.path, frame), [board.path, register]);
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
    <div className={`af-board ${selected ? "selected" : ""} ${src ? "live" : "waiting"} ${dim ? "dim" : ""}`} data-board={board.path} style={style}>
      {src ? (
        <ArtifactFrame
          ref={handle}
          mode={mode}
          links
          zoom={zoom}
          accent={accent}
          onEdit={(message) => onEdit(board.path, message)}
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
      {!open && !(mode !== "view" && src) && <div className="af-board-shield" />}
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
  /** Back along the links Play followed; absent while there is no way back. */
  onBack?: () => void;
  onReady: (path: string, message: BridgeReady) => void;
  onError: (src: string, message: BridgeError) => void;
  onEdit: (path: string, message: BridgeEdit) => void;
};

/**
 * One artboard over the canvas: focused, it fills the canvas's room under a bar of its own; presented,
 * it fills the window. A frame of a fixed size is shown whole, scaled down when the room is smaller,
 * never up; a fluid one (`expand: "fill"`) takes the room as it is. Escape leaves and the arrows step
 * through the artboards; both are heard on the window, as the stage has the screen to itself.
 */
function Stage({ variant, board, src, values, errors, at, count, onMove, onClose, onPresent, onBack, onReady, onError, onEdit }: StageProps) {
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
          {onBack && <button type="button" className="btn ghost small af-stage-back" onClick={onBack}><Icon name="back" size={14} />{t("artifacts.play.back")}</button>}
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
              mode="play"
              links
              onReady={(message) => onReady(board.path, message)}
              onError={(message) => onError(src, message)}
              onEdit={(message) => onEdit(board.path, message)}
            />
          </div>
        )}
      </div>
      {variant === "present" && (
        <div className="af-present-bar" data-ui="">
          {onBack && <button type="button" className="btn ghost small af-stage-back" onClick={onBack}><Icon name="undo" size={14} />{t("artifacts.play.back")}</button>}
          <IconButton icon="back" label={t("artifacts.previous")} disabled={at <= 0} onClick={() => onMove(-1)} />
          <span className="af-stage-count">{counter}</span>
          <IconButton icon="forward" label={t("artifacts.next")} disabled={at >= count - 1} onClick={() => onMove(1)} />
          <IconButton icon="close" label={t("artifacts.present.leave")} onClick={onClose} />
        </div>
      )}
    </div>
  );
}
