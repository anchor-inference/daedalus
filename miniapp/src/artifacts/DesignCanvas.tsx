// A design drawn as an infinite canvas: artboards (each a live page in its own sandboxed frame, at
// its native size under one CSS scale, with its numbered name above it) and the freeform elements
// between them: words, stickies, shapes, sections, arrows, pen strokes, pictures. The view pans by
// the hand tool, the wheel, the middle button, Space and two fingers, and zooms around the cursor
// or the pinch.
//
// Only the artboards near the window run: a design of forty screens zoomed out to fit would start
// forty documents to draw specks, so the rest are a plain card with their name until the view comes
// near. One artboard can be focused to fill the view, and Present walks through them in order over
// the whole window.
//
// The live version can be edited, and two things are edited by two stores. An element of the canvas
// is an entry of canvas.json: every drag, resize and restyle is an operation on that entry, shown
// first as a preview over the document and written as one edit when the pointer lifts
// (canvas/store.ts). An element inside an artboard is a piece of that artboard's source: with the
// select tool its page says which element the pointer chose, and the panel's edits go to the
// artboard's own editor (editor.ts). What is under the pointer on the canvas is worked out from the
// geometry rather than heard from the nodes, so the same drawing serves a shared link and an export.
//
// In Play (Present, and a focused artboard) a link between artboards moves to the other artboard,
// with the way back kept: the page hands the link over and the canvas follows it (links.ts).

import { useCallback, useEffect, useLayoutEffect, useMemo, useReducer, useRef, useState, useSyncExternalStore, type CSSProperties, type PointerEvent as ReactPointerEvent, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { Icon } from "../icons";
import { plural, t } from "../i18n";
import { useTweakStore, type Box, type BridgeEdit, type BridgeError, type BridgeReady, type FrameHandle } from "./bridge";
import { CommentComposer, PinLayer, ThreadCard, type CommentFlow, type PlacedPin } from "./Comments";
import { elementAddress, parseAddress, placePin, rememberPlaces, rememberedPlaces, type Thread } from "./threads";
import { EditorHub, type CanvasMode, type HubEnv, type Notice, type Transport } from "./editor";
import { EditorPanel } from "./EditorPanel";
import { caption } from "./LayersTab";
import { pushTrail, resolveLink } from "./links";
import { WRAP_FLEX } from "./PropertiesTab";
import { addressOf, resolve } from "./source";
import type { SelectionEntry } from "./viewcontext";
import { alignOps, boxOps, clipOf, distributeOps, moveOps, pasteOps, removeOps, tidy, type Clip } from "./canvas/actions";
import { Board, Stage } from "./canvas/Boards";
import { HistoryCluster, SHAPE_OF, SHAPE_TOOLS, TOOL_KEYS, Toolbar, TopBar, ZoomCluster, type SaveWord, type ShapeTool, type Tool } from "./canvas/Chrome";
import { STICKY_SIZE, blankBoard, boardName, elementLabel, elementRef, newBoardPath, newId, parseElementRef, viewOf, type Artboard, type CanvasElement, type Raw } from "./canvas/doc";
import { ArrowView, ElementView, type ElementEnv } from "./canvas/Elements";
import { BoardsChosen, ElementProperties } from "./canvas/ElementPanel";
import { boxFrom, facingSides, hitTest, marqueeHits, movingSet, nearestSide, pageItems, sceneOf, simplify, unionBox, type Scene } from "./canvas/geometry";
import { applyOps, invertOps, type CanvasOp } from "./canvas/ops";
import { BOX_HANDLES, Overlay, WIDTH_HANDLES, type Outline } from "./canvas/Overlay";
import { lockAxis, resizeBox, snapMove, snapResize, snapToGrid, type Alignment, type Guide, type Handle, type Spacing } from "./canvas/snap";
import { CanvasEditor } from "./canvas/store";
import "./editor.css";
import "./canvas/canvas.css";
import { STRIP_H, bounds, fitView, frameSrc, intersects, liveBoards, visibleRect, zoomAround, type View, type VersionFile } from "./model";

type Point = { x: number; y: number };
type Held = { pointerId: number; start: Point; moved: boolean };
type Gesture =
  | (Held & { kind: "pan"; view: View; board: string | null; hit: string | null })
  | { kind: "pinch"; distance: number; center: Point; view: View }
  | (Held & { kind: "move"; ids: string[]; box: Box; others: Box[]; scene: Scene; hit: string; toggle: boolean; solo: boolean })
  | (Held & { kind: "resize"; id: string; handle: Handle; origin: Box; others: Box[] })
  | (Held & { kind: "marquee"; from: Point; base: string[] })
  | (Held & { kind: "draw"; tool: "rect" | "ellipse" | "diamond" | "frame"; from: Point; id: string })
  | (Held & { kind: "pen"; points: Point[]; id: string })
  | (Held & { kind: "arrow"; id: string; from: Raw; line: boolean })
  | (Held & { kind: "end"; id: string; end: "from" | "to" })
  | (Held & { kind: "bend"; id: string; index: number; bends: number[][] });

/** What a gesture under way shows before anything is written: the operations it would make, drawn
 *  over the document, and the marks that explain where it snapped. */
type Live = { ops: CanvasOp[]; guides: Guide[]; spacing: Spacing[]; marquee: Box | null; target: Box | null; badge: { box: Box; text: string } | null };
const IDLE: Live = { ops: [], guides: [], spacing: [], marquee: null, target: null, badge: null };

/** Words being typed in place: an element's text, a section's title, an arrow's label. `add` holds
 *  the element when it does not exist yet (the text tool's), written with its words or not at all. */
type Draft = { id: string; key: "text" | "title" | "label"; initial: string; add: CanvasOp | null };

const DRAG_THRESHOLD = 4;
const GRID = 24;
const GRID_STEP = 8;
/** How near, in the window's pixels, an edge comes to another before it snaps to it. */
const SNAP_PX = 6;
const HIT_PX = 6;
/** The room the tools' bar takes at the foot of the plane, its gap from the edge included. */
const TOOLBAR_ROOM = 56;
const NO_IDS: string[] = [];

function typing(target: EventTarget | null): boolean {
  const element = target as HTMLElement | null;
  return !!element && (element.tagName === "INPUT" || element.tagName === "TEXTAREA" || element.tagName === "SELECT" || element.isContentEditable);
}

function record(value: unknown): Raw {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as Raw) : {};
}

/** What the canvas needs to edit the version it shows: how to read and publish a file, which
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
  /** The elements of the canvas itself that are chosen, by id: what an export of the selection draws. */
  elements: string[];
  words: string;
  dirty: boolean;
  errors: { path: string; message: string }[];
};

/** The canvas writes `read` as it draws and calls `touch` after: whoever holds the probe reads the
 *  state only when it needs it, so a pan costs it nothing. */
export type CanvasProbe = { read: (() => CanvasState) | null; touch: () => void };

export type DesignCanvasProps = {
  /** canvas.json of the version shown, as text. */
  source: string;
  base: string;
  files: readonly VersionFile[];
  label: string;
  /** A phone or a column as narrow as the chat's panel: less margin around the fit. */
  compact?: boolean;
  editing?: Editing;
  /** The live version's comments; left out for a version that is only looked at. */
  comments?: CommentFlow;
  probe?: CanvasProbe;
  /** The viewer's own controls at the end of the top row: Export, Share. */
  actions?: ReactNode;
  /** Hands what is chosen to the chat; absent where there is no chat to ask. */
  onAsk?: () => void;
  /** Saves one artboard as a picture; absent where nothing can be exported. */
  onDownload?: (path: string, part?: { format: "png" | "svg"; element?: string }) => void;
  /** How another artifact placed on the canvas is drawn. */
  embed?: (element: CanvasElement) => ReactNode;
};

const NO_TRANSPORT: Transport = { read: () => Promise.reject(new Error("read only")), publish: () => Promise.reject(new Error("read only")) };

/** The words of a field typed in place. The node holds them itself while they are typed (React
 *  writing them back would move the caret), so it is filled once and read on every change. */
function Field({ initial, multiline, onChange, onDone }: { initial: string; multiline: boolean; onChange: (text: string) => void; onDone: () => void }) {
  const node = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const element = node.current;
    if (!element) return;
    element.textContent = initial;
    element.focus({ preventScroll: true });
    const range = document.createRange();
    range.selectNodeContents(element);
    const selection = window.getSelection();
    selection?.removeAllRanges();
    selection?.addRange(range);
  }, []); // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <div
      ref={node}
      className="cv-field"
      data-ui=""
      data-field=""
      role="textbox"
      aria-multiline={multiline}
      contentEditable="plaintext-only"
      suppressContentEditableWarning
      onInput={(event) => onChange(event.currentTarget.innerText.replace(/\n$/, ""))}
      onBlur={onDone}
      onKeyDown={(event) => {
        event.stopPropagation();
        if (event.key === "Escape" || (event.key === "Enter" && (!multiline || event.ctrlKey || event.metaKey))) {
          event.preventDefault();
          event.currentTarget.blur();
        }
      }}
    />
  );
}

export function DesignCanvas({ source, base, files, label, compact = false, editing, comments, probe, actions, onAsk, onDownload, embed }: DesignCanvasProps) {
  const root = useRef<HTMLDivElement>(null);
  const wrap = useRef<HTMLDivElement>(null);
  const [view, setView] = useState<View>({ x: 0, y: 0, zoom: 1 });
  const viewRef = useRef(view);
  viewRef.current = view;
  const [size, setSize] = useState({ width: 0, height: 0 });
  const [, redraw] = useReducer((n: number) => n + 1, 0);

  // -- the two stores ----------------------------------------------------------------------------

  const frames = useRef(new Map<string, FrameHandle>());
  const register = useCallback((path: string, handle: FrameHandle | null) => {
    if (handle) frames.current.set(path, handle);
    else frames.current.delete(path);
  }, []);
  /** Which store the operator changed last, so Undo takes back what they just did. */
  const touched = useRef<"canvas" | "hub">("hub");
  // The editors' state outlives every render and is not React's: each is made once and handed this
  // render's closures each time.
  const hubEnv: HubEnv = {
    transport: editing?.transport ?? NO_TRANSPORT,
    post: (path, message) => frames.current.get(path)?.post(message),
    srcOf: (path, list) => frameSrc(base, path, list),
    published: () => editing?.onPublished(),
    notify: (notice) => editing?.notify(notice),
    edited: () => { touched.current = "hub"; editing?.onEdited?.(); },
  };
  const hubRef = useRef<EditorHub | null>(null);
  if (!hubRef.current) hubRef.current = new EditorHub(hubEnv);
  else hubRef.current.setEnv(hubEnv);
  const hub = hubRef.current;
  useSyncExternalStore(hub.subscribe, hub.snapshot);
  const editorEnv = {
    transport: editing?.transport ?? NO_TRANSPORT,
    changed: redraw,
    published: () => editing?.onPublished(),
    notice: (notice: Notice) => editing?.notify(notice),
    edited: () => { touched.current = "canvas"; editing?.onEdited?.(); },
  };
  const editorRef = useRef<CanvasEditor | null>(null);
  if (!editorRef.current) editorRef.current = new CanvasEditor(editorEnv);
  else editorRef.current.setEnv(editorEnv);
  const editor = editorRef.current;
  const version = editing?.version ?? 0;
  // Before the first draw, so the canvas never shows an empty design for a frame.
  const synced = useRef<string | null>(null);
  if (synced.current !== `${version}\n${source}`) {
    synced.current = `${version}\n${source}`;
    editor.sync(source, version);
  }
  useEffect(() => hub.sync(files, version), [files, hub, version]);
  // What is unsaved when the view goes is saved on the way out.
  useEffect(() => () => { void hub.flush(); void editor.flush(); }, [editor, hub]);

  const [tool, setTool] = useState<Tool>(editing && !compact ? "select" : "hand");
  const [shapeTool, setShapeTool] = useState<ShapeTool>("rect");
  const [live, setLive] = useState<Live>(IDLE);
  const [draft, setDraft] = useState<Draft | null>(null);
  const draftText = useRef("");
  const [chosen, setChosen] = useState<string[]>(NO_IDS);
  const [selected, setSelected] = useState<string | null>(null);
  const [snapOn, setSnapOn] = useState(true);
  const [gridOn, setGridOn] = useState(false);
  const [showResolved, setShowResolved] = useState(false);

  const shownDoc = useMemo(() => {
    const ops = draft?.add ? [draft.add, ...live.ops] : live.ops;
    return ops.length ? applyOps(editor.doc, ops).doc : editor.doc;
    // `editor.revision` moves with every change of the document.
  }, [editor, editor.revision, draft, live.ops]); // eslint-disable-line react-hooks/exhaustive-deps
  const design = useMemo(() => viewOf(shownDoc), [shownDoc]);

  const [page, setPage] = useState<string | null>(design.pages[0]?.id ?? null);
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
  // The panel is asked for: by its button, or by choosing something beside a wide canvas, where it
  // covers a strip of the edge rather than half the work. Closed by hand it stays closed until asked.
  const [panelOpen, setPanelOpen] = useState(false);
  const panelShut = useRef(false);
  const anyChosen = chosen.length > 0;
  useEffect(() => { if (anyChosen && !compact && !panelShut.current) setPanelOpen(true); }, [anyChosen, compact]);
  const mode: CanvasMode = !editing || tool === "hand" ? "view" : tool === "comment" ? "comment" : "select";
  useEffect(() => { if (editing) hub.setMode(mode); }, [editing, hub, mode]);
  const gesture = useRef<Gesture | null>(null);
  const pointers = useRef(new Map<number, Point>());
  const fittedFor = useRef<string | null>(null);
  /** The view the last fit made, and the room it was made for: see the effect that fits. */
  const fitted = useRef<View | null>(null);
  const fittedRoom = useRef("");
  const space = useRef(false);
  const clip = useRef<{ clip: Clip; pastes: number } | null>(null);

  // A page that went away with a new version leaves the view on the first one there is.
  useEffect(() => {
    if (design.pages.length && !design.pages.some((item) => item.id === page)) setPage(design.pages[0].id);
    if (!design.pages.length && page !== null) setPage(null);
  }, [design.pages, page]);

  // A text and a sticky are as tall as their words, which only the browser knows: each tells its
  // size once drawn, and the geometry is worked out again when one changed.
  const sizes = useRef(new Map<string, { w: number; h: number }>());
  const [measure, remeasure] = useReducer((n: number) => n + 1, 0);
  const measured = useCallback((id: string, next: { w: number; h: number } | null) => {
    const kept = sizes.current.get(id);
    if (!next) {
      if (kept) sizes.current.delete(id);
      return;
    }
    if (kept && Math.abs(kept.w - next.w) < 0.5 && Math.abs(kept.h - next.h) < 0.5) return;
    sizes.current.set(id, next);
    remeasure();
  }, []);
  const env = useMemo<ElementEnv>(() => ({ assetUrl: (asset) => `${base}_blob/${encodeURIComponent(asset)}`, embed, measured }), [base, embed, measured]);

  const boards = useMemo(() => design.boards.filter((board) => board.page === page), [design.boards, page]);
  const elements = useMemo(() => design.elements.filter((element) => element.page === page), [design.elements, page]);
  const scene = useMemo(() => sceneOf(design, page, (id) => sizes.current.get(id) ?? null), [design, page, measure]); // eslint-disable-line react-hooks/exhaustive-deps
  const sceneRef = useRef(scene);
  sceneRef.current = scene;
  const stacking = useMemo(() => new Map(design.order.map((id, index) => [id, index + 1])), [design.order]);
  const known = useMemo(() => new Set(files.map((file) => file.path)), [files]);
  const sources = useMemo(() => new Map(design.boards.map((board) => [board.path, frameSrc(base, board.path, files)])), [design.boards, base, files]);
  const content = useMemo(() => bounds(pageItems(scene).flatMap((id) => { const box = scene.boxOf(id); return box ? [box] : []; })), [scene]);
  const boardsRef = useRef(boards);
  boardsRef.current = boards;
  const boardSet = useMemo(() => new Set(design.boards.map((board) => board.path)), [design.boards]);
  const elementMap = useMemo(() => new Map(design.elements.map((element) => [element.id, element])), [design.elements]);

  // What is chosen, focused or presented and a new version took away is let go.
  useEffect(() => {
    if (selected && !boards.some((board) => board.path === selected)) setSelected(null);
    if (chosen.some((id) => !boardSet.has(id) && !elementMap.has(id))) setChosen(chosen.filter((id) => boardSet.has(id) || elementMap.has(id)));
    if (focus && !design.boards.some((board) => board.path === focus)) setFocus(null);
    if (present !== null && present >= boards.length) setPresent(boards.length ? boards.length - 1 : null);
  }, [boardSet, boards, chosen, design.boards, elementMap, focus, present, selected]);

  /** Choose items of the canvas. One artboard chosen alone is also the artboard in hand. */
  const choose = useCallback((ids: string[]) => {
    setChosen(ids.length ? ids : NO_IDS);
    setSelected(ids.length === 1 && boardsRef.current.some((board) => board.path === ids[0]) ? ids[0] : null);
  }, []);

  const fit = useCallback(() => {
    const element = root.current;
    if (!element) return;
    // The tools' bar lies over the foot of the plane: what is fitted is fitted above it.
    const next = fitView(content, element.clientWidth, element.clientHeight, compact ? 16 : 64, editing ? TOOLBAR_ROOM : 0);
    fitted.current = next;
    setView(next);
  }, [compact, content, editing]);

  useLayoutEffect(() => {
    const element = root.current;
    if (!element) return;
    const measureRoot = () => setSize((current) => (current.width === element.clientWidth && current.height === element.clientHeight ? current : { width: element.clientWidth, height: element.clientHeight }));
    measureRoot();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(measureRoot);
    observer.observe(element);
    return () => observer.disconnect();
  }, []);

  // Fitted once for each page when it is first shown with a size to fit into. A new version of the same
  // page keeps the view: the agent writing must not pull the canvas from under the operator.
  // A view nobody has moved since it was fitted is fitted again when the plane's room changes: the
  // panel coming to stand beside the plane would otherwise leave the canvas cut at the panel's edge,
  // and there is no chosen view to lose. Only the room does this; what is on the canvas changing
  // does not. With something chosen the view is not fitted again but moved just enough to keep
  // that thing in sight, and only after the press that chose it is over: the panel comes up on
  // the press, and a canvas that slid then would take the element out from under the pointer
  // before the pointer was let go.
  useLayoutEffect(() => {
    const key = page ?? "";
    if (!size.width || !size.height) return;
    const room = `${size.width}x${size.height}`;
    const resized = fittedRoom.current !== room;
    fittedRoom.current = room;
    const holding = chosen.length > 0 || !!hub.selection?.items.length;
    if (fittedFor.current === key) {
      if (!resized) return;
      if (holding) {
        const timer = window.setTimeout(() => keepInSight.current(), 240);
        return () => window.clearTimeout(timer);
      }
      if (viewRef.current !== fitted.current) return;
    }
    fittedFor.current = key;
    fit();
  }, [fit, page, size]); // eslint-disable-line react-hooks/exhaustive-deps


  /** Slide the view until what is chosen is inside the plane again: left when the panel has come
   *  to stand beside the plane, up when it has come as a sheet under it. Never so far that the
   *  thing's near edge leaves on the other side. Called through a ref: it reads what is chosen
   *  when it runs, a moment after the room changed. */
  const keepInSight = useRef<() => void>(() => undefined);
  keepInSight.current = () => {
    const element = root.current;
    if (!element || gesture.current || pointers.current.size) return;
    const picked = hub.selection;
    const board = picked?.live ? boardsRef.current.find((item) => item.path === picked.board) : null;
    const boxes = board && picked?.live
      ? [{ x: board.x + picked.live.rect.x, y: board.y + picked.live.rect.y, w: picked.live.rect.w, h: picked.live.rect.h }]
      : chosen.flatMap((id) => { const box = sceneRef.current.boxOf(id); return box ? [box] : []; });
    const box = unionBox(boxes);
    if (!box) return;
    const now = viewRef.current;
    const margin = 24;
    const back = (far: number, near: number, room: number, head: number) => Math.max(0, Math.min(far - (room - margin), near - head));
    const dx = back(now.x + (box.x + box.w) * now.zoom, now.x + box.x * now.zoom, element.clientWidth, margin);
    const dy = back(now.y + (box.y + box.h) * now.zoom, now.y + box.y * now.zoom, element.clientHeight - (editing ? TOOLBAR_ROOM : 0), margin + STRIP_H);
    if (dx > 0 || dy > 0) setView({ ...now, x: now.x - dx, y: now.y - dy });
  };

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

  // -- edits of the canvas -----------------------------------------------------------------------

  const commit = useCallback((ops: CanvasOp[], options?: { undo?: CanvasOp[] }) => (ops.length ? editor.apply(ops, options) : false), [editor]);
  const chosenElements = useMemo(() => chosen.flatMap((id) => { const element = elementMap.get(id); return element ? [element] : []; }), [chosen, elementMap]);

  const pickTool = useCallback((next: Tool) => {
    if ((SHAPE_TOOLS as readonly Tool[]).includes(next)) setShapeTool(next as ShapeTool);
    setTool(next);
    if (next !== "select" && next !== "hand") choose([]);
    // Under a narrow canvas the panel is a sheet that takes half of it: it comes with the tool, while
    // nothing is chosen and the view can still be fitted into what is left, not over a chosen thing.
    if (next === "select" && compact) { panelShut.current = false; setPanelOpen(true); }
  }, [choose, compact]);

  /** Take the chosen items away. An artboard's file goes with it, and Undo must bring the file
   *  back, so its text is read before it goes. */
  const removeChosen = useCallback(async () => {
    const ops = removeOps(editor.doc, chosen);
    if (!ops.length) return;
    let undo = invertOps(editor.doc, ops);
    const gone = ops.flatMap((op) => (op.kind === "remove-board" ? [op.path] : []));
    if (gone.length && editing) {
      const texts = new Map<string, string>();
      for (const path of gone) texts.set(path, hub.editor(path)?.doc?.source ?? await editing.transport.read(path, editing.version).catch(() => ""));
      undo = undo.map((op) => (op.kind === "add-board" && texts.get(op.path) ? { ...op, html: texts.get(op.path)! } : op));
    }
    commit(ops, { undo });
    choose([]);
  }, [choose, chosen, commit, editing, editor, hub]);

  const paste = useCallback((kept: Clip, by: number) => {
    const made = pasteOps(editor.doc, kept, { x: by, y: by }, page);
    if (commit(made.ops)) choose(made.ids);
  }, [choose, commit, editor, page]);

  const align = useCallback((how: Alignment) => { commit(alignOps(editor.doc, design, sceneRef.current, chosen, how)); }, [chosen, commit, design, editor]);
  const distribute = useCallback((axis: "x" | "y") => { commit(distributeOps(editor.doc, design, sceneRef.current, chosen, axis)); }, [chosen, commit, design, editor]);

  const undo = useCallback(() => {
    if (touched.current === "canvas" ? editor.canUndo : !hub.editor(hub.active)?.canUndo && editor.canUndo) editor.undo();
    else hub.undo();
  }, [editor, hub]);
  const redo = useCallback(() => {
    if (touched.current === "canvas" ? editor.canRedo : !hub.editor(hub.active)?.canRedo && editor.canRedo) editor.redo();
    else hub.redo();
  }, [editor, hub]);

  /** Start typing an element's words in place. */
  const edit = useCallback((element: CanvasElement) => {
    const key = element.type === "section" ? "title" : element.type === "arrow" ? "label" : "text";
    if (element.type === "path" || element.type === "image" || element.type === "embed" || (element.type === "shape" && element.shape === "line")) return;
    draftText.current = element[key];
    setDraft({ id: element.id, key, initial: element[key], add: null });
  }, []);

  /** The words typed are written: one edit, or none when nothing changed. A new text left empty
   *  was never there. */
  const finishDraft = useCallback(() => {
    setDraft((current) => {
      if (!current) return null;
      const text = draftText.current;
      if (current.add && current.add.kind === "add") {
        if (text.trim()) {
          commit([{ ...current.add, element: { ...current.add.element, text } }]);
          setChosen([current.id]);
        }
      } else if (text !== current.initial) commit([{ kind: "update", id: current.id, patch: { [current.key]: text } }]);
      return null;
    });
  }, [commit]);

  // The editor's keys, by the key's place on the keyboard so they are the same in any layout. They
  // come from the window and, while a page being pointed at has the focus, from that page, which
  // hands them over. True when the key was the editor's.
  const editorKey = useCallback((key: string, code: string, chord: boolean, shift: boolean): boolean => {
    if (!editing) return false;
    if (!chord && TOOL_KEYS[code] && (TOOL_KEYS[code] !== "comment" || comments)) { pickTool(TOOL_KEYS[code]); return true; }
    if (chord && code === "KeyZ") { if (shift) redo(); else undo(); return true; }
    if (chord && code === "KeyY") { redo(); return true; }
    if (chord && code === "KeyS") { void hub.flush(); void editor.flush(); return true; }
    if (chosen.length && tool !== "hand") {
      if (key === "Delete" || key === "Backspace") { void removeChosen(); return true; }
      if (chord && code === "KeyD") { paste(clipOf(editor.doc, chosen), 16); return true; }
      if (chord && code === "KeyC") { clip.current = { clip: clipOf(editor.doc, chosen), pastes: 0 }; return true; }
      if (chord && code === "KeyX") { clip.current = { clip: clipOf(editor.doc, chosen), pastes: 0 }; void removeChosen(); return true; }
      if (key === "ArrowLeft" || key === "ArrowRight" || key === "ArrowUp" || key === "ArrowDown") {
        const by = shift ? 10 : 1;
        commit(moveOps(editor.doc, sceneRef.current, chosen, key === "ArrowLeft" ? -by : key === "ArrowRight" ? by : 0, key === "ArrowUp" ? -by : key === "ArrowDown" ? by : 0));
        return true;
      }
      if (code === "BracketRight") { commit([{ kind: "stack", ids: chosen, to: chord ? "front" : "forward" }]); return true; }
      if (code === "BracketLeft") { commit([{ kind: "stack", ids: chosen, to: chord ? "back" : "backward" }]); return true; }
      if (key === "Enter" && chosenElements.length === 1 && !chord) { edit(chosenElements[0]); return true; }
      if (key === "Escape") { choose([]); return true; }
    }
    if (chord && code === "KeyV" && clip.current && tool !== "hand") {
      clip.current.pastes += 1;
      paste(clip.current.clip, 24 * clip.current.pastes);
      return true;
    }
    if (chord && code === "KeyA" && tool === "select") { choose(pageItems(sceneRef.current).filter((id) => elementMap.has(id))); return true; }
    if (key === "Escape" && tool !== "select" && tool !== "hand") { setTool("select"); return true; }
    if (hub.mode !== "select" || !hub.selection) return false;
    if (key === "Delete" || key === "Backspace") { hub.edit((targets) => ({ kind: "remove", targets })); return true; }
    if (chord && code === "KeyD") { hub.edit((targets) => ({ kind: "duplicate", targets })); return true; }
    if (chord && code === "KeyG") { hub.edit((targets) => ({ kind: "wrap", targets, css: WRAP_FLEX })); return true; }
    if (key === "Escape") {
      // Out one level: the element around the chosen one, and nothing once there is none.
      const picked = hub.chosen();
      const last = picked[picked.length - 1];
      const above = last && last.parent !== null ? hub.editor(hub.selection.board)?.doc?.elements[last.parent] : null;
      hub.select(hub.selection.board, above ? [addressOf(above)] : []);
      return true;
    }
    return false;
  }, [choose, chosen, chosenElements, comments, commit, edit, editing, editor, elementMap, hub, paste, pickTool, redo, removeChosen, tool, undo]);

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
      if (event.code === "Space") {
        space.current = true;
        if (active === root.current || active === document.body) event.preventDefault();
        return;
      }
      const chord = event.ctrlKey || event.metaKey;
      // A chord with Alt is the browser's or the system's, never a tool.
      if (!event.altKey && !(event.key === "Enter" && chord) && editorKey(event.key, event.code, chord, event.shiftKey)) {
        event.preventDefault();
        return;
      }
      if (active && active !== document.body && !root.current?.contains(active)) return;
      if (event.key === "Enter" && chord) {
        event.preventDefault();
        startPresent(selected);
      } else if (event.key === "Enter") {
        const target = selected ?? boardsRef.current[0]?.path ?? null;
        if (!target) return;
        event.preventDefault();
        setFocus(target);
      } else if (event.key === "Escape" && (selected || chosen.length)) {
        choose([]);
      } else if ((event.key === "=" || event.key === "+") && !chord) {
        zoomBy(1.25);
      } else if (event.key === "-" && !chord) {
        zoomBy(0.8);
      } else if (event.key === "!" || (event.shiftKey && event.code === "Digit1")) {
        fit();
      }
    };
    const onKeyUp = (event: KeyboardEvent) => { if (event.code === "Space") space.current = false; };
    window.addEventListener("keydown", onKey);
    window.addEventListener("keyup", onKeyUp);
    return () => { window.removeEventListener("keydown", onKey); window.removeEventListener("keyup", onKeyUp); };
  }, [choose, chosen.length, editorKey, fit, focus, present, selected, startPresent, zoomBy]);

  // With the select tool the panel is about the artboard in hand; with none in hand its elements are let go.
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
      setChosen(NO_IDS);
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

  // -- the pointer -------------------------------------------------------------------------------

  const toWorld = (clientX: number, clientY: number): Point => {
    const rect = root.current?.getBoundingClientRect();
    const at = viewRef.current;
    return { x: (clientX - (rect?.left ?? 0) - at.x) / at.zoom, y: (clientY - (rect?.top ?? 0) - at.y) / at.zoom };
  };

  /** The element or artboard under a point of the canvas, the one drawn on top first. */
  const itemAt = (point: Point): string | null => {
    const hit = hitTest(sceneRef.current, point, HIT_PX / viewRef.current.zoom, { sectionEdge: true });
    if (hit) return hit;
    for (let i = boardsRef.current.length - 1; i >= 0; i -= 1) {
      const board = boardsRef.current[i];
      if (point.x >= board.x && point.x <= board.x + board.w && point.y >= board.y && point.y <= board.y + board.h) return board.path;
    }
    return null;
  };

  /** What an arrow's end at a point holds on to: the thing there, by the side nearest the point, or
   *  the point itself over nothing (and whenever Alt asks for a loose end). */
  const endAt = (point: Point, except: string, loose: boolean): { end: Raw; box: Box | null } => {
    const free = { end: { x: tidy(point.x), y: tidy(point.y) }, box: null };
    if (loose) return free;
    const id = itemAt(point);
    const element = id ? elementMap.get(id) : null;
    if (!id || id === except || element?.type === "arrow" || element?.type === "path") return free;
    const box = sceneRef.current.boxOf(id);
    return box ? { end: { id, side: nearestSide(box, point) }, box } : free;
  };

  /** The boxes a drag may line up with: everything on the page in or near the view that is not
   *  itself being dragged, arrows aside (they follow what they join). */
  const snapTargets = (moving: ReadonlySet<string>): Box[] => {
    const area = visibleRect(viewRef.current, size.width, size.height, 200 / viewRef.current.zoom);
    return pageItems(sceneRef.current).flatMap((id) => {
      if (moving.has(id) || elementMap.get(id)?.type === "arrow") return [];
      const box = sceneRef.current.boxOf(id);
      return box && intersects(area, box) ? [box] : [];
    });
  };

  function capture(pointerId: number) {
    try {
      root.current?.setPointerCapture(pointerId);
    } catch {
      // A pointer the browser no longer tracks (it lifted on the way here) cannot be captured; the drag
      // still works while it stays over the canvas.
    }
  }

  function onPointerDown(event: ReactPointerEvent<HTMLDivElement>) {
    const target = event.target as HTMLElement;
    if (target.closest("[data-ui]")) return;
    pointers.current.set(event.pointerId, { x: event.clientX, y: event.clientY });
    root.current?.focus({ preventScroll: true });
    if (pointers.current.size === 2) {
      // A second finger turns whatever the first began into a pinch; nothing it began is written.
      const [a, b] = [...pointers.current.values()];
      gesture.current = { kind: "pinch", distance: Math.hypot(a.x - b.x, a.y - b.y), center: { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 }, view: viewRef.current };
      setLive(IDLE);
      setPanning(true);
      return;
    }
    if (pointers.current.size > 2 || event.button === 2) return;
    capture(event.pointerId);
    const held: Held = { pointerId: event.pointerId, start: { x: event.clientX, y: event.clientY }, moved: false };
    const at = toWorld(event.clientX, event.clientY);
    const strip = target.closest("[data-strip]")?.getAttribute("data-strip") ?? null;
    const board = strip ?? target.closest("[data-board]")?.getAttribute("data-board") ?? null;
    const doc = editor.doc;
    const taken = (id: string) => id in record(doc.elements) || id in record(doc.boards);
    const pan = (hit: string | null = null): Gesture => ({ ...held, kind: "pan", view: viewRef.current, board, hit });
    if (!editing || tool === "hand" || event.button === 1 || space.current) {
      gesture.current = pan();
      return;
    }
    if (tool === "comment") {
      gesture.current = pan(hitTest(sceneRef.current, at, HIT_PX / viewRef.current.zoom));
      return;
    }
    const pageKey = page ? { page } : {};
    if (tool === "select") {
      const handle = target.closest<HTMLElement>("[data-handle]");
      const knob = target.closest<HTMLElement>("[data-end], [data-bend]");
      if (handle) {
        const id = handle.dataset.for ?? "";
        const origin = sceneRef.current.boxOf(id);
        if (origin) gesture.current = { ...held, kind: "resize", id, handle: handle.dataset.handle as Handle, origin, others: snapTargets(new Set([id])) };
        return;
      }
      if (knob) {
        const id = knob.dataset.for ?? "";
        const arrow = elementMap.get(id);
        if (!arrow) return;
        if (knob.dataset.end) gesture.current = { ...held, kind: "end", id, end: knob.dataset.end as "from" | "to" };
        else {
          const bends = arrow.bends.map((bend) => [bend.x, bend.y]);
          const index = knob.dataset.bend === "new" ? bends.length : Number(knob.dataset.bend);
          gesture.current = { ...held, kind: "bend", id, index, bends };
        }
        return;
      }
      const hit = strip ?? hitTest(sceneRef.current, at, HIT_PX / viewRef.current.zoom, { sectionEdge: true });
      if (hit) {
        const was = chosen.includes(hit);
        const ids = was ? chosen : event.shiftKey ? [...chosen, hit] : [hit];
        if (!was) choose(ids);
        const moving = new Set(movingSet(sceneRef.current, ids));
        const box = unionBox(ids.flatMap((id) => { const item = sceneRef.current.boxOf(id); return item ? [item] : []; }));
        if (box) gesture.current = { ...held, kind: "move", ids, box, others: snapTargets(moving), scene: sceneRef.current, hit, toggle: was && event.shiftKey, solo: was && !event.shiftKey && chosen.length > 1 };
        return;
      }
      // A finger on the empty canvas moves the view, as it does everywhere else on a phone; a mouse
      // there draws the marquee.
      if (event.pointerType === "touch") gesture.current = pan();
      else gesture.current = { ...held, kind: "marquee", from: at, base: event.shiftKey ? chosen : [] };
      return;
    }
    if (tool === "text") {
      const id = newId(taken);
      draftText.current = "";
      setDraft({ id, key: "text", initial: "", add: { kind: "add", id, element: { type: "text", x: tidy(at.x), y: tidy(at.y), text: "", ...pageKey } } });
      setTool("select");
      // The press that made the field must not take the focus back from it.
      event.preventDefault();
      pointers.current.delete(event.pointerId);
      return;
    }
    if (tool === "sticky") {
      const id = newId(taken);
      commit([{ kind: "add", id, element: { type: "sticky", x: tidy(at.x - STICKY_SIZE / 2), y: tidy(at.y - STICKY_SIZE / 2), w: STICKY_SIZE, h: STICKY_SIZE, text: "", ...pageKey } }]);
      choose([id]);
      draftText.current = "";
      setDraft({ id, key: "text", initial: "", add: null });
      setTool("select");
      event.preventDefault();
      pointers.current.delete(event.pointerId);
      return;
    }
    if (tool === "pen") {
      gesture.current = { ...held, kind: "pen", points: [at], id: newId(taken) };
      return;
    }
    if (tool === "arrow" || tool === "line") {
      gesture.current = { ...held, kind: "arrow", id: newId(taken), from: endAt(at, "", tool === "line" || event.altKey).end, line: tool === "line" };
      return;
    }
    gesture.current = { ...held, kind: "draw", tool: tool === "frame" ? "frame" : (tool as "rect" | "ellipse" | "diamond"), from: at, id: tool === "frame" ? "" : newId(taken) };
  }

  /** The element a tool is drawing, as the operation that would add it. */
  function drawn(current: Extract<Gesture, { kind: "draw" }>, box: Box): CanvasOp[] {
    const pageKey = page ? { page } : {};
    if (current.tool === "frame") return [];
    return [{ kind: "add", id: current.id, element: { type: "shape", shape: SHAPE_OF[current.tool], x: tidy(box.x), y: tidy(box.y), w: tidy(box.w), h: tidy(box.h), text: "", ...pageKey } }];
  }

  /** The arrow being drawn, from where it was pressed to `to` (a thing with its box, or a point).
   *  An end on a thing takes the side that looks at the other end, not the side the pointer was
   *  nearest: pressed anywhere on a card, the arrow leaves it towards what it goes to. */
  function arrowOps(current: Extract<Gesture, { kind: "arrow" }>, to: Raw, toBox: Box | null): CanvasOp[] {
    const pageKey = page ? { page } : {};
    let from = record(current.from);
    const fromBox = typeof from.id === "string" ? sceneRef.current.boxOf(from.id) : null;
    const spot = (end: Raw): Box => ({ x: Number(end.x ?? 0), y: Number(end.y ?? 0), w: 0, h: 0 });
    if (fromBox || toBox) {
      const [out, into] = facingSides(fromBox ?? spot(from), toBox ?? spot(to));
      if (fromBox) from = { ...from, side: out };
      if (toBox) to = { ...to, side: into };
    }
    return [{ kind: "add", id: current.id, element: { type: "arrow", from, to, style: current.line ? { curve: "straight", head: "none", tail: "none" } : { curve: "smooth", head: "arrow", tail: "none" }, ...pageKey } }];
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
    const px = event.clientX - current.start.x;
    const py = event.clientY - current.start.y;
    if (!current.moved && Math.hypot(px, py) < DRAG_THRESHOLD) return;
    current.moved = true;
    const zoom = viewRef.current.zoom;
    const at = toWorld(event.clientX, event.clientY);
    const snapping = snapOn && !event.altKey;
    const gridding = gridOn && !snapOn && !event.altKey;
    if (current.kind === "pan") {
      if (!panning) setPanning(true);
      setView({ ...current.view, x: current.view.x + px, y: current.view.y + py });
    } else if (current.kind === "move") {
      // Shift holds the drag to the axis it mostly follows; the snap then only settles that axis.
      let delta = { dx: Math.round(px / zoom), dy: Math.round(py / zoom) };
      if (event.shiftKey) delta = lockAxis(delta.dx, delta.dy);
      let guides: Guide[] = [];
      let spacing: Spacing[] = [];
      if (snapping) {
        const snap = snapMove({ ...current.box, x: current.box.x + delta.dx, y: current.box.y + delta.dy }, current.others, SNAP_PX / zoom);
        const free = { x: !event.shiftKey || delta.dx !== 0, y: !event.shiftKey || delta.dy !== 0 };
        delta = { dx: delta.dx + (free.x ? snap.dx : 0), dy: delta.dy + (free.y ? snap.dy : 0) };
        guides = snap.guides.filter((guide) => (guide.axis === "x" ? free.x : free.y));
        spacing = snap.spacing.filter((item) => (item.axis === "x" ? free.x : free.y));
      } else if (gridding) {
        delta = { dx: snapToGrid(current.box.x + delta.dx, GRID_STEP) - current.box.x, dy: snapToGrid(current.box.y + delta.dy, GRID_STEP) - current.box.y };
      }
      setLive({ ...IDLE, ops: moveOps(editor.doc, current.scene, current.ids, delta.dx, delta.dy), guides, spacing });
    } else if (current.kind === "resize") {
      // Shift keeps the proportions, and a box held to its proportions cannot also take an edge's snap.
      let box = resizeBox(current.origin, current.handle, px / zoom, py / zoom, 8, event.shiftKey);
      let guides: Guide[] = [];
      if (snapping && !event.shiftKey) ({ box, guides } = snapResize(box, current.handle, current.others, SNAP_PX / zoom, 8));
      else box = { x: Math.round(box.x), y: Math.round(box.y), w: Math.round(box.w), h: Math.round(box.h) };
      setLive({ ...IDLE, ops: boxOps(editor.doc, current.id, box), guides, badge: { box, text: `${Math.round(box.w)} × ${Math.round(box.h)}` } });
    } else if (current.kind === "marquee") {
      const box = boxFrom(current.from, at);
      setLive({ ...IDLE, marquee: box });
      choose([...new Set([...current.base, ...marqueeHits(sceneRef.current, box)])]);
    } else if (current.kind === "draw") {
      let box = boxFrom(current.from, at);
      if (event.shiftKey) { const side = Math.max(box.w, box.h); box = { x: at.x < current.from.x ? current.from.x - side : current.from.x, y: at.y < current.from.y ? current.from.y - side : current.from.y, w: side, h: side }; }
      box = { x: Math.round(box.x), y: Math.round(box.y), w: Math.max(1, Math.round(box.w)), h: Math.max(1, Math.round(box.h)) };
      setLive({ ...IDLE, ops: drawn(current, box), marquee: current.tool === "frame" ? box : null, badge: { box, text: `${box.w} × ${box.h}` } });
    } else if (current.kind === "pen") {
      current.points.push(at);
      const first = current.points[0];
      setLive({ ...IDLE, ops: [{ kind: "add", id: current.id, element: { type: "path", x: tidy(first.x), y: tidy(first.y), points: current.points.map((point) => [tidy(point.x - first.x), tidy(point.y - first.y)]), ...(page ? { page } : {}) } }] });
    } else if (current.kind === "arrow") {
      const from = record(current.from);
      const to = endAt(at, typeof from.id === "string" ? from.id : "", current.line || event.altKey);
      setLive({ ...IDLE, ops: arrowOps(current, to.end, to.box), target: to.box });
    } else if (current.kind === "end") {
      const arrow = elementMap.get(current.id);
      const other = arrow ? (current.end === "from" ? arrow.to : arrow.from) : null;
      const to = endAt(at, other && "id" in other ? other.id : "", event.altKey);
      setLive({ ...IDLE, ops: [{ kind: "update", id: current.id, patch: { [current.end]: to.end } }], target: to.box });
    } else if (current.kind === "bend") {
      const bends = current.bends.map((bend) => [...bend]);
      bends[current.index] = [tidy(at.x), tidy(at.y)];
      setLive({ ...IDLE, ops: [{ kind: "update", id: current.id, patch: { bends } }] });
    }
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
    const ops = live.ops;
    setLive(IDLE);
    const at = toWorld(event.clientX, event.clientY);
    if (current.kind === "pan") {
      // A press that did not move chooses what it was on: an artboard (whose page then takes the
      // pointer), or nothing. With the comment tool it pins a comment there instead.
      if (current.moved) return;
      if (mode === "comment" && comments) canvasComment(event.clientX, event.clientY, current.board, current.hit);
      else if (tool === "hand" || !editing) { setChosen(NO_IDS); setSelected(current.board); }
      return;
    }
    if (current.kind === "move") {
      if (current.moved) commit(ops);
      else if (current.toggle) choose(chosen.filter((id) => id !== current.hit));
      else if (current.solo) choose([current.hit]);
      return;
    }
    if (current.kind === "resize" || current.kind === "end" || current.kind === "bend") {
      if (current.moved) commit(ops);
      return;
    }
    if (current.kind === "marquee") {
      // A press on the empty canvas that did not move lets everything go; on an artboard whose page
      // is not running it takes the artboard in hand.
      if (!current.moved) { const board = itemAt(at); choose(board && boardSet.has(board) ? [board] : current.base); }
      return;
    }
    if (current.kind === "pen") {
      const first = current.points[0];
      const points = simplify(current.points, 1 / viewRef.current.zoom);
      if (points.length > 1) commit([{ kind: "add", id: current.id, element: { type: "path", x: tidy(first.x), y: tidy(first.y), points: points.map((point) => [tidy(point.x - first.x), tidy(point.y - first.y)]), ...(page ? { page } : {}) } }]);
      return;
    }
    if (current.kind === "arrow") {
      if (current.moved && commit(ops)) choose([current.id]);
      setTool("select");
      return;
    }
    // A shape or a frame: a drag makes it the size dragged, a press makes it the usual size there.
    const frame = current.tool === "frame";
    const usual = frame ? { w: 1280, h: 800 } : { w: 160, h: 100 };
    const dragged = current.moved ? boxFrom(current.from, at) : null;
    const box = dragged && dragged.w >= 4 && dragged.h >= 4
      ? { x: Math.round(dragged.x), y: Math.round(dragged.y), w: Math.round(dragged.w), h: Math.round(dragged.h) }
      : { x: Math.round(at.x - (frame ? 0 : usual.w / 2)), y: Math.round(at.y - (frame ? 0 : usual.h / 2)), ...usual };
    if (frame) {
      const made = newBoardPath((path) => path in record(editor.doc.boards) || known.has(path));
      const title = t("artifacts.frame.name", { n: made.n });
      const sized = { w: Math.min(8000, Math.max(40, box.w)), h: Math.min(8000, Math.max(40, box.h)) };
      if (commit([{ kind: "add-board", path: made.path, board: { x: box.x, y: box.y, ...sized, title, ...(page ? { page } : {}) }, html: blankBoard(title, sized.w, sized.h) }])) choose([made.path]);
    } else if (commit(current.moved && dragged && dragged.w >= 4 && dragged.h >= 4 && ops.length ? ops : drawn(current, box))) choose([current.id]);
    setTool("select");
  }

  function onPointerCancel(event: ReactPointerEvent<HTMLDivElement>) {
    pointers.current.delete(event.pointerId);
    gesture.current = null;
    setLive(IDLE);
    setPanning(false);
  }

  function onDoubleClick(event: React.MouseEvent<HTMLDivElement>) {
    // Not event.target: under the pointer capture the press took, a click is reported on the canvas.
    const hit = (document.elementFromPoint(event.clientX, event.clientY) ?? event.target) as HTMLElement;
    if (hit.closest("[data-ui]")) return;
    if (editing && tool === "select") {
      const id = hitTest(sceneRef.current, toWorld(event.clientX, event.clientY), HIT_PX / viewRef.current.zoom, { sectionEdge: true });
      const element = id ? elementMap.get(id) : null;
      if (element) { choose([element.id]); edit(element); return; }
    }
    const path = hit.closest("[data-board]")?.getAttribute("data-board") ?? hit.closest("[data-strip]")?.getAttribute("data-strip");
    if (path) setFocus(path);
  }

  const running = useMemo(() => liveBoards(boards.filter((board) => known.has(board.path)), view, size.width, size.height), [boards, known, view, size]);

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
    setChosen(NO_IDS);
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

  /** Each thread's pin in the artboard's (or the canvas's) own units, the artboard it is on and the
   *  design's page it belongs to (null for a pin the canvas itself holds, shown on every page). */
  const pinPlaces = useMemo(() => {
    const out: { thread: Thread; board: Artboard | null; page: string | null | undefined; x: number; y: number; free: boolean; changed: boolean }[] = [];
    const keep = (id: string, x: number, y: number) => {
      if (!places.current) return;
      const kept = places.current[id];
      if (kept && Math.abs(kept.x - x) <= 1 && Math.abs(kept.y - y) <= 1) return;
      places.current[id] = { x, y };
      placesDirty.current = true;
    };
    for (const thread of threads ?? []) {
      // A thread on an element of the canvas follows the element's box; one whose element is gone
      // stays where the element last was, marked.
      const own = thread.anchor.address ? parseElementRef(thread.anchor.address) : null;
      if (own) {
        const element = design.elements.find((item) => item.id === own);
        const box = element ? sceneOf(design, element.page, (id) => sizes.current.get(id) ?? null).boxOf(own) : null;
        if (box && element) {
          const x = box.x + Math.min(1, Math.max(0, thread.anchor.x ?? 1)) * box.w;
          const y = box.y + Math.min(1, Math.max(0, thread.anchor.y ?? 0)) * box.h;
          keep(thread.id, x, y);
          out.push({ thread, board: null, page: element.page, x, y, free: false, changed: false });
        } else if (places.current?.[thread.id]) out.push({ thread, board: null, page: undefined, ...places.current[thread.id], free: true, changed: true });
        continue;
      }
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
      if (place.space === "board" && !place.free && rect) keep(thread.id, place.x, place.y);
      out.push({ thread, board: place.space === "board" ? board : null, page: place.space === "board" ? board?.page : undefined, x: place.x, y: place.y, free: place.free, changed: place.changed });
    }
    return out;
    // `hub.revision` moves when a source is read, which is when an older address can be checked.
  }, [design, hub, hub.revision, measure, pinRects, threads, version]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!placesDirty.current || !comments || !places.current) return;
    placesDirty.current = false;
    const timer = window.setTimeout(() => rememberPlaces(comments.artifactId, places.current ?? {}), 500);
    return () => window.clearTimeout(timer);
  });

  const toScreen = (board: Artboard | null, x: number, y: number) => ({ left: view.x + ((board?.x ?? 0) + x) * view.zoom, top: view.y + ((board?.y ?? 0) + y) * view.zoom });
  const openId = comments?.openId ?? null;
  const pins: PlacedPin[] = focus !== null || present !== null ? [] : pinPlaces.flatMap((item) => {
    if (item.thread.status === "resolved" && item.thread.id !== openId && !showResolved) return [];
    if (item.page !== undefined && item.page !== page) return [];
    const at = toScreen(item.board, item.x, item.y);
    if (at.left < -20 || at.top < -20 || at.left > size.width + 20 || at.top > size.height + 20) return [];
    return [{ thread: item.thread, number: comments?.numbers.get(item.thread.id) ?? 0, ...at, free: item.free, changed: item.changed }];
  });
  const openPin = openId ? pinPlaces.find((item) => item.thread.id === openId) ?? null : null;
  const openThread = openId ? threads?.find((thread) => thread.id === openId) ?? null : null;

  /** What a thread is pinned to, in words: the artboard, and the element's own words when the source has them. */
  const where = useCallback((thread: Thread): string => {
    const own = thread.anchor.address ? parseElementRef(thread.anchor.address) : null;
    if (own) {
      const element = design.elements.find((item) => item.id === own);
      return element ? elementLabel(element) || t(`artifacts.el.type.${element.type}`) : t("artifacts.comments.canvas");
    }
    const parsed = thread.anchor.address ? parseAddress(thread.anchor.address) : null;
    const file = parsed?.file ?? thread.anchor.file ?? null;
    const board = file ? design.boards.find((item) => item.path === file) : null;
    if (!board) return file ? file : t("artifacts.comments.canvas");
    const doc = parsed ? hub.editor(parsed.file)?.doc : null;
    const node = doc && parsed ? resolve(doc, { tid: parsed.tid, path: parsed.path }) : null;
    const said = node ? caption(doc!, node) || `<${node.tag}>` : "";
    return said ? `${boardName(board)} · ${said}` : boardName(board);
  }, [design.boards, design.elements, hub]);

  if (comments) {
    comments.reveal.current = (id: string) => {
      const item = pinPlaces.find((entry) => entry.thread.id === id);
      const element = root.current;
      if (!item || !element) return;
      if (item.page !== undefined && item.page !== page) {
        fittedFor.current = item.page ?? "";
        setPage(item.page);
      }
      setFocus(null);
      setPresent(null);
      const x = (item.board?.x ?? 0) + item.x;
      const y = (item.board?.y ?? 0) + item.y;
      setView((current) => ({ ...current, x: element.clientWidth / 2 - x * current.zoom, y: element.clientHeight / 2 - y * current.zoom }));
    };
  }

  /** A comment pinned to an element of the canvas, to a point of the canvas, or to a point of an
   *  artboard whose page is not running. */
  function canvasComment(clientX: number, clientY: number, target: string | null, hit: string | null) {
    const element = root.current;
    if (!comments || !element) return;
    const rect = element.getBoundingClientRect();
    const left = clientX - rect.left;
    const top = clientY - rect.top;
    const at = { x: (left - view.x) / view.zoom, y: (top - view.y) / view.zoom };
    const item = hit ? elementMap.get(hit) : null;
    const box = item ? scene.boxOf(item.id) : null;
    if (item && box) {
      // On an element: by its id, at the fraction of its box the press landed on, so the pin follows it.
      const fx = box.w > 0 ? Math.min(1, Math.max(0, (at.x - box.x) / box.w)) : 0.5;
      const fy = box.h > 0 ? Math.min(1, Math.max(0, (at.y - box.y) / box.h)) : 0.5;
      comments.setDraft({ anchor: { address: elementRef(item.id), x: Number(fx.toFixed(4)), y: Number(fy.toFixed(4)), version }, left, top, about: elementLabel(item) || t(`artifacts.el.type.${item.type}`) });
      return;
    }
    const board = target ? design.boards.find((entry) => entry.path === target) ?? null : null;
    comments.setDraft({ anchor: { ...(board ? { file: board.path } : {}), x: Math.round(at.x), y: Math.round(at.y), version }, left, top, about: board ? boardName(board) : t("artifacts.comments.canvas") });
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
    const picked = message.items[message.items.length - 1];
    const address = picked ? elementAddress(path, picked) : null;
    const box = message.live?.rect;
    const at = toScreen(board, point.x, point.y);
    const doc = hub.editor(path)?.doc;
    const node = doc && picked ? resolve(doc, picked) : null;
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
  const setCommentDraft = comments?.setDraft;
  useEffect(() => {
    if (mode !== "comment" && setCommentDraft) setCommentDraft(null);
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
      // The canvas's own elements are named by their place in the index, which is not an address of
      // an artboard's element: they go in the selection's list, never among the addresses.
      if (!stageBoard) for (const element of chosenElements.slice(0, 5)) selection.push({ id: elementRef(element.id), kind: element.type, label: elementLabel(element) });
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
        selection: selection.slice(0, 5),
        elements: stageBoard ? [] : chosen.filter((id) => elementMap.has(id) || boardSet.has(id)),
        words: said,
        dirty: hub.dirty() || editor.busy,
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
  const hubState = hub.saveState();
  const canvasState: SaveWord = editor.state === "error" ? "error" : editor.conflicted ? "conflict" : editor.busy ? "saving" : "saved";
  const rank: Record<SaveWord, number> = { saved: 0, saving: 1, conflict: 2, error: 3 };
  const saveState: SaveWord = rank[canvasState] >= rank[hubState] ? canvasState : hubState;
  const elsewhere = hub.selection?.board ?? null;
  const showPanel = !!editing && tool !== "hand" && panelOpen && focus === null;
  // Under the canvas the panel takes close to half of it. With nothing chosen yet, the content is
  // fitted again into what is left, or the sheet opens over the very thing the operator meant to
  // press. Not once something is chosen: the view is then where they put it. A layout effect, so
  // the mark is cleared before the canvas hears of its new size and fits itself.
  const sheetOpen = showPanel && compact;
  const sheetWas = useRef(false);
  useLayoutEffect(() => {
    if (sheetOpen && !sheetWas.current && !hub.selection && !chosen.length) fittedFor.current = null;
    sheetWas.current = sheetOpen;
  }, [chosen.length, hub, sheetOpen]);

  // The tools that draw lay a shield over every page, so a press on an artboard starts the drawing
  // rather than pressing a button of the page.
  const shielded = !!editing && tool !== "select" && tool !== "hand" && tool !== "comment";
  const outlines: Outline[] = !editing || tool === "hand" || draft ? [] : chosen.flatMap((id) => {
    const box = scene.boxOf(id);
    if (!box) return [];
    const element = elementMap.get(id);
    const line = element?.type === "arrow" || element?.type === "path" || (element?.type === "shape" && element.shape === "line");
    return [{ id, box, line, handles: line ? [] : element?.type === "text" ? WIDTH_HANDLES : BOX_HANDLES }];
  });
  const oneArrow = chosenElements.length === 1 && chosen.length === 1 && chosenElements[0].type === "arrow" && !draft ? chosenElements[0] : null;
  const arrowRoute = oneArrow ? scene.routeOf(oneArrow.id) : null;
  const field = draft ? <Field key={draft.id} initial={draft.initial} multiline={draft.key === "text"} onChange={(text) => { draftText.current = text; }} onDone={finishDraft} /> : null;
  const stack = (to: "front" | "back") => { commit([{ kind: "stack", ids: chosen, to }]); };
  const chosenBoards = chosen.flatMap((id) => { const board = boards.find((item) => item.path === id); return board ? [board] : []; });
  const canvasBody = chosenElements.length
    ? <ElementProperties elements={chosenElements} count={chosen.length} boxOf={scene.boxOf} apply={(ops) => { commit(ops); }} onAlign={align} onDistribute={distribute} onStack={stack} />
    // One artboard chosen is also the artboard in hand, and a press on an element inside it chooses
    // both: the panel is then about the element, and about the artboard only when nothing in it is.
    : chosenBoards.length > 1 || (chosenBoards.length === 1 && !hub.selection?.items.length) ? <BoardsChosen boards={chosenBoards} apply={(ops) => { commit(ops); }} onAlign={align} onDistribute={distribute} onExport={onDownload ? (path, format) => { void hub.flush().then(() => onDownload(path, { format })); } : undefined} /> : null;
  // The chosen element of an artboard as a file of its own. What is being typed is saved first:
  // the host draws the version it has, not the page as it stands in this window.
  const exportElement = onDownload ? (format: "png" | "svg") => {
    const chosenNow = hub.selection;
    const item = chosenNow?.items[chosenNow.items.length - 1];
    if (!chosenNow || !item) return;
    void hub.flush().then(() => onDownload(chosenNow.board, { format, element: item.path }));
  } : undefined;
  const addPage = editing ? () => {
    const taken = new Set(design.pages.map((item) => item.id));
    let n = design.pages.length + 1;
    while (taken.has(`p${n}`)) n += 1;
    const ops: CanvasOp[] = design.pages.length ? [] : [{ kind: "page", id: "p1", name: t("artifacts.pages.n", { n: 1 }) }];
    const id = design.pages.length ? `p${n}` : "p2";
    if (commit([...ops, { kind: "page", id, name: t("artifacts.pages.n", { n: design.pages.length ? n : 2 }) }])) { fittedFor.current = null; setPage(id); choose([]); }
  } : undefined;

  return (
    <div ref={wrap} className={`af-canvas-wrap ${compact ? "stacked" : ""}`} onPointerMove={onOutside}>
      {/* The row of the page's name and the canvas's actions is a row of its own above the plane
          and the panel, not a layer over the plane: the panel stands beside the plane, and what is
          on the canvas is never under either. */}
      <TopBar
        pages={design.pages}
        page={page}
        onPage={(id) => { setPage(id); choose([]); }}
        onAddPage={addPage}
        canPlay={boards.length > 0}
        onPresent={() => startPresent(null)}
        onPlayHere={selected ? () => startPresent(selected) : undefined}
        panel={editing ? { open: showPanel, toggle: () => { if (tool === "hand") { setTool("select"); panelShut.current = false; setPanelOpen(true); } else { panelShut.current = showPanel; setPanelOpen(!showPanel); } } } : undefined}
        comments={editing && comments ? { on: tool === "comment", toggle: () => pickTool(tool === "comment" ? "select" : "comment"), count: threads?.filter((thread) => thread.status === "open").length ?? 0, resolved: showResolved, setResolved: setShowResolved } : undefined}
        actions={actions}
      />
     <div className="af-canvas-main">
     <div className="af-canvas-area">
      <div
        ref={root}
        className={`af-canvas cv-plane ${panning ? "panning" : ""} ${gesture.current && gesture.current.kind !== "pan" ? "busy" : ""} mode-${mode} tool-${editing ? tool : "hand"} ${editing && gridOn ? "grid" : ""}`}
        style={surface}
        tabIndex={0}
        role="application"
        aria-label={label}
        aria-roledescription={t("artifacts.canvas.role")}
        data-tool={editing ? tool : "hand"}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerCancel={onPointerCancel}
        onDoubleClick={onDoubleClick}
      >
        <div className="af-world" style={world}>
          {elements.map((element) => {
            const z = stacking.get(element.id) ?? 0;
            const typed = draft?.id === element.id ? field : undefined;
            if (element.type === "arrow") {
              const route = scene.routeOf(element.id);
              return route ? <ArrowView key={element.id} element={element} route={route} z={z} field={typed} /> : null;
            }
            const box = scene.boxOf(element.id);
            return box ? <ElementView key={element.id} element={element} box={box} z={z} env={env} field={typed} editing={!!typed} /> : null;
          })}
          {boards.map((board) => {
            // The frame's address is the hub's to say while the artboard is being edited: a page that
            // already shows the operator's change does not load again for the version that saved it.
            const src = hub.srcFor(board.path, sources.get(board.path) ?? "");
            const runs = running.has(board.path);
            return (
              <Board
                key={board.path}
                board={board}
                z={stacking.get(board.path) ?? 0}
                shielded={shielded}
                src={runs ? src : null}
                selected={selected === board.path || chosen.includes(board.path)}
                values={tweaks.values[board.path]}
                labelSize={runs ? 0 : Math.min(board.h / 4, 14 / view.zoom)}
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
          {boards.map((board, index) => {
            const width = board.w * view.zoom;
            const left = view.x + board.x * view.zoom;
            const top = view.y + board.y * view.zoom - STRIP_H;
            if (width < 24 || left > size.width || left + width < 0 || top > size.height || top + STRIP_H < 0) return null;
            const src = sources.get(board.path) ?? "";
            const failed = errors[src] ?? [];
            const on = selected === board.path || chosen.includes(board.path);
            return (
              <div key={board.path} className={`af-strip ${on ? "selected" : ""} ${elsewhere !== null && elsewhere !== board.path ? "dim" : ""}`} data-board={board.path} data-strip={board.path} style={{ left, top, width }}>
                <span className="af-strip-name">{`${index + 1}. ${boardName(board)}`}</span>
                {failed.length > 0 && (
                  <span className="af-strip-error" role="img" aria-label={plural("artifacts.errors", failed.length)} title={failed.map((item) => item.message).join("\n")}>
                    <Icon name="alert" size={12} />{failed.length}
                  </span>
                )}
                {width >= 120 && (
                  <span className="af-strip-actions" data-ui="">
                    <button type="button" className="af-strip-btn" aria-label={t("artifacts.focus")} title={t("artifacts.focus")} data-action="focus" onClick={() => setFocus(board.path)}><Icon name="expand" size={12} /></button>
                    {onDownload && <button type="button" className="af-strip-btn" aria-label={t("artifacts.board.download")} title={t("artifacts.board.download")} data-action="download" onClick={() => onDownload(board.path)}><Icon name="download" size={12} /></button>}
                  </span>
                )}
              </div>
            );
          })}
        </div>
        <Overlay
          view={view}
          outlines={outlines}
          arrow={oneArrow && arrowRoute && editing && tool === "select" ? { id: oneArrow.id, route: arrowRoute, bends: oneArrow.bends } : null}
          guides={live.guides}
          spacing={live.spacing}
          marquee={live.marquee}
          target={live.target}
          badge={live.badge}
        />
        {!boards.length && !elements.length && <div className="af-canvas-empty">{t(editing ? "artifacts.design.empty.edit" : "artifacts.design.empty")}</div>}
      </div>
      {editing && <Toolbar tool={tool} shape={shapeTool} onPick={pickTool} onAsk={onAsk} />}
      <div className="cv-corner" data-ui="">
        {editing && <HistoryCluster canUndo={editor.canUndo || !!hub.editor(hub.active)?.canUndo} canRedo={editor.canRedo || !!hub.editor(hub.active)?.canRedo} onUndo={undo} onRedo={redo} state={saveState} onRetry={() => { void hub.flush(); void editor.flush(); }} />}
        <ZoomCluster zoom={view.zoom} onZoom={(factor) => zoomBy(factor)} onActual={() => zoomBy(1 / view.zoom)} onFit={fit} snap={snapOn} grid={gridOn} onSnap={editing ? setSnapOn : undefined} onGrid={editing ? setGridOn : undefined} />
      </div>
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
          onClose={() => { setChosen(NO_IDS); setSelected(focusBoard.path); setFocus(null); root.current?.focus({ preventScroll: true }); }}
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
          onClose={() => { setChosen(NO_IDS); setSelected(presented.path); setPresent(null); root.current?.focus({ preventScroll: true }); }}
          onBack={trail.length ? back : undefined}
          onReady={onReady}
          onError={onError}
          onEdit={onStageEdit}
        />,
        document.body,
      )}
     </div>
      {showPanel && <EditorPanel hub={hub} onExport={exportElement} store={tweaks} sheet={compact} readOnlyCode={compact} onClose={() => { panelShut.current = true; setPanelOpen(false); }} comments={comments} where={where} commenting={mode === "comment"} canvas={canvasBody} />}
     </div>
    </div>
  );
}
