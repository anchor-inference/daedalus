// The conversation's place on a desktop: one chat, or up to six side by side in a grid of three
// columns and two rows (splitgrid.ts holds the rules, splitstore.ts the window's grid). Every pane
// is the whole conversation screen, with its own transcript, stream, composer and approval card;
// what there is one of on the page (the address, the side panel, the keys) belongs to the focused
// pane, which the address names.
//
// The panes are siblings in one box, each placed absolutely from the grid's shares. A pane that moves
// to another column, or a grid that gains a pane, keeps every conversation mounted: nested in column
// boxes, a moved pane would be a new component and would read its whole history again. The shares
// live as custom properties on the box, so a gutter dragged reflows the panes without a render.

import { ComponentType, ReactNode, Suspense, memo, useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import { SessionScreen } from "./chunks";
import { useEvent } from "./events";
import { t } from "./i18n";
import { readPanelPx, type PanelTab } from "./panel";
import { DropZone, Rect, SplitLayout, clampColumnEdge, clampRowSplit, columnEdges, drop, follow, paneIds, previewOf, rects, sameLayout, withColumnEdge, withRowSplit, zoneAt } from "./splitgrid";
import { DraggedChat, PANE_DRAG_TYPE, SplitPaneRole, closePane, focusPane, notePanelTab, placeDropped, setSplit, splitNow, useDraggedChat, useSplit, zoomPane } from "./splitstore";

type Props = {
  sessionId: string;
  toast: (text: string) => void;
  onOpen: (id: string) => void;
  /** The single chat's back: where closing the one open chat goes, as it always did. */
  onLeave: () => void;
  onSplit?: () => void;
  /** The app's error boundary, so a pane that fails is one pane's notice and not a blank window. */
  Boundary: ComponentType<{ children: ReactNode }>;
};

export function SplitView({ sessionId, toast, onOpen, onLeave, onSplit, Boundary }: Props) {
  const stored = useSplit();
  // The address decides which chat has the focus, and a chat in no pane opens in the focused one;
  // the result is written back so the store and the screen never disagree for longer than a render.
  // Written back from the store as it is when the effect runs, not as this render saw it: a press on
  // another pane's maximise moves the focus and zooms in one gesture, and the render the focus caused
  // wrote its older grid over the zoom.
  const layout = useMemo(() => follow(stored, sessionId), [stored, sessionId]);
  useEffect(() => {
    const now = splitNow();
    const next = follow(now, sessionId);
    if (!sameLayout(next, now)) setSplit(next);
  }, [layout, sessionId]);
  const ids = paneIds(layout);
  const multi = ids.length > 1;
  // A chat the host deleted (from another window, by the agent, with its leader) leaves its pane.
  useEvent(["session.deleted"], (event) => {
    if (event.session_id && paneIds(splitNow()).length > 1) closePane(event.session_id);
  });
  const dragging = useDraggedChat();
  // While a chat is dragged the grid is drawn whole, so every place it could land is in sight.
  const zoom = dragging ? null : layout.zoom;
  const root = useRef<HTMLDivElement>(null);
  const cells = useRef<HTMLDivElement>(null);
  const [panelSlot, setPanelSlot] = useState<HTMLDivElement | null>(null);
  const [panelShape, setPanelShape] = useState({ open: false, expanded: false });
  const onPanel = useCallback((tab: PanelTab | null, expanded: boolean) => {
    notePanelTab(tab);
    const open = tab !== null;
    setPanelShape((was) => (was.open === open && was.expanded === expanded ? was : { open, expanded }));
  }, []);
  const [panelPx] = useState(readPanelPx);
  const edges = columnEdges(layout);
  const vars: Record<string, string> = {};
  edges.forEach((edge, i) => (vars[`--split-e${i}`] = String(edge)));
  layout.columns.forEach((column, i) => (vars[`--split-r${i}`] = String(column.split)));
  if (panelPx) vars["--panel-w"] = `${panelPx}px`;
  const panelOpen = panelShape.open;
  return (
    <div ref={root} className={`split ${multi ? "multi" : ""} ${panelOpen ? "with-panel" : ""} ${panelOpen && panelShape.expanded ? "panel-full" : ""}`} style={vars as CSSProperties} data-panes={ids.length}>
      <div ref={cells} className="split-cells">
        {layout.columns.map((column, c) => column.panes.map((id, row) => (
          <SplitPane key={id} id={id} column={c} row={row} stacked={column.panes.length > 1} multi={multi}
            focused={id === layout.focus} zoom={zoom === null ? "none" : zoom === id ? "on" : "off"}
            panelSlot={panelSlot} panelArea={root} onPanel={onPanel} toast={toast} onOpen={onOpen} onLeave={onLeave} onSplit={onSplit} Boundary={Boundary} />
        ))).flat()}
        {multi && zoom === null && <Gutters layout={layout} cells={cells} root={root} />}
        {dragging && <DropLayer layout={layout} chat={dragging} cells={cells} />}
      </div>
      <div ref={setPanelSlot} className="split-panel" />
    </div>
  );
}

type PaneProps = {
  id: string;
  column: number;
  row: number;
  stacked: boolean;
  multi: boolean;
  focused: boolean;
  zoom: "none" | "on" | "off";
  panelSlot: HTMLElement | null;
  panelArea: { current: HTMLElement | null };
  onPanel: (tab: PanelTab | null, expanded: boolean) => void;
  toast: (text: string) => void;
  onOpen: (id: string) => void;
  onLeave: () => void;
  onSplit?: () => void;
  Boundary: ComponentType<{ children: ReactNode }>;
};

/** Where a pane stands, written against the grid's custom properties so a gutter's drag moves it. */
function placeOf(column: number, row: number, stacked: boolean): CSSProperties {
  const left = `var(--split-e${column})`;
  const right = `var(--split-e${column + 1})`;
  const split = `var(--split-r${column})`;
  return {
    left: `calc(${left} * 100%)`,
    width: `calc((${right} - ${left}) * 100%)`,
    top: !stacked || row === 0 ? 0 : `calc(${split} * 100%)`,
    height: !stacked ? "100%" : row === 0 ? `calc(${split} * 100%)` : `calc((1 - ${split}) * 100%)`,
  };
}

/** One pane. Memoised on plain values: the grid renders when it is rearranged or the focus moves,
 *  and a pane none of that touched is not rendered again for it. */
const SplitPane = memo(function SplitPane({ id, column, row, stacked, multi, focused, zoom, panelSlot, panelArea, onPanel, toast, onOpen, onLeave, onSplit, Boundary }: PaneProps) {
  // A lone chat is a pane too: its panel stands in the grid's panel column as well, so the grid is the
  // same width before and after a drop and the preview shows the size the dropped chat will have.
  const role = useMemo<SplitPaneRole>(
    () => ({ alone: !multi, focused, panelSlot, panelArea, onPanel, zoomed: zoom === "on", onZoom: () => zoomPane(id), onClose: () => closePane(id) }),
    [multi, focused, panelSlot, panelArea, onPanel, zoom, id],
  );
  const style = useMemo(() => (zoom === "on" || !multi ? undefined : placeOf(column, row, stacked)), [zoom, multi, column, row, stacked]);
  // The press that lands in another pane gives it the focus before anything in it answers the press:
  // a click on its composer, its approval card or its header acts as the focused pane's. A press on
  // the pane's panel switch focuses it with the panel closed, so the click that follows opens the
  // panel there rather than closing the one the focus brought along.
  const claim = multi && !focused ? (e: React.PointerEvent) => focusPane(id, !(e.target instanceof Element && e.target.closest(".panel-switch"))) : undefined;
  return (
    <div className={`split-cell ${multi && focused ? "focused" : ""} ${zoom === "on" ? "zoomed" : ""}`} style={style} hidden={zoom === "off"} data-pane={id} data-col={column} data-row={row} onPointerDownCapture={claim}>
      <Boundary>
        <Suspense fallback={null}>
          <SessionScreen id={id} onBack={multi ? () => closePane(id) : onLeave} onOpen={onOpen} toast={toast} onSplit={onSplit} split={role} leaveForOrchestration={!multi} />
        </Suspense>
      </Boundary>
    </div>
  );
});

/** The strips between the panes: one between each two columns, one inside each column of two. */
function Gutters({ layout, cells, root }: { layout: SplitLayout; cells: { current: HTMLElement | null }; root: { current: HTMLElement | null } }) {
  const edges = columnEdges(layout);
  return (
    <>
      {layout.columns.slice(1).map((_, i) => (
        <Gutter key={`c${i + 1}`} axis="x" index={i + 1} cells={cells} root={root}
          style={{ left: `calc(var(--split-e${i + 1}) * 100%)` }} />
      ))}
      {layout.columns.map((column, c) => column.panes.length > 1 && (
        <Gutter key={`r${c}`} axis="y" index={c} cells={cells} root={root}
          style={{ top: `calc(var(--split-r${c}) * 100%)`, left: `calc(${edges[c]} * 100%)`, width: `calc(${edges[c + 1] - edges[c]} * 100%)` }} />
      ))}
    </>
  );
}

/** How far one arrow key moves a gutter, as a share of the grid. */
const KEY_STEP = 0.02;

/**
 * A gutter: dragged, or moved with the arrow keys once focused; a double click shares the room evenly
 * again. While the pointer moves only the grid's custom property changes; the grid is stored once, on
 * release, as the sidebar's and the panel's edges do (see PaneDrag in layout.tsx).
 */
function Gutter({ axis, index, cells, root, style }: { axis: "x" | "y"; index: number; cells: { current: HTMLElement | null }; root: { current: HTMLElement | null }; style: CSSProperties }) {
  const live = useRef<{ pointer: number; value: number; frame: number } | null>(null);
  const property = axis === "x" ? `--split-e${index}` : `--split-r${index}`;
  const measure = (e: { clientX: number; clientY: number }) => {
    const box = cells.current?.getBoundingClientRect();
    const layout = splitNow();
    if (!box || !layout) return null;
    return axis === "x" ? clampColumnEdge(layout, index, (e.clientX - box.left) / box.width) : clampRowSplit((e.clientY - box.top) / box.height);
  };
  const keep = (value: number) => {
    const layout = splitNow();
    if (!layout) return;
    setSplit(axis === "x" ? withColumnEdge(layout, index, value) : withRowSplit(layout, index, value));
  };
  const current = () => {
    const layout = splitNow();
    if (!layout) return 0.5;
    return axis === "x" ? columnEdges(layout)[index] : layout.columns[index]?.split ?? 0.5;
  };
  const even = () => {
    const layout = splitNow();
    if (!layout) return;
    const edges = columnEdges(layout);
    keep(axis === "x" ? (edges[index - 1] + edges[index + 1]) / 2 : 0.5);
  };
  const end = (e: React.PointerEvent<HTMLDivElement>) => {
    const d = live.current;
    if (!d || e.pointerId !== d.pointer) return;
    live.current = null;
    if (d.frame) cancelAnimationFrame(d.frame);
    document.body.classList.remove("resizing", "resizing-rows");
    if (e.currentTarget.hasPointerCapture(e.pointerId)) e.currentTarget.releasePointerCapture(e.pointerId);
    keep(d.value);
  };
  const keys = axis === "x" ? ["ArrowLeft", "ArrowRight"] : ["ArrowUp", "ArrowDown"];
  return (
    <div className={`split-gutter ${axis}`} style={style} role="separator" aria-orientation={axis === "x" ? "vertical" : "horizontal"}
      aria-label={t("split.resize")} title={t("split.resize.hint")} tabIndex={0}
      onDoubleClick={even}
      onKeyDown={(e) => {
        const dir = e.key === keys[0] ? -1 : e.key === keys[1] ? 1 : 0;
        if (e.key === "Home") { e.preventDefault(); even(); return; }
        if (!dir) return;
        e.preventDefault();
        keep(current() + dir * KEY_STEP * (e.shiftKey ? 4 : 1));
      }}
      onPointerDown={(e) => {
        if (e.button !== 0) return;
        e.preventDefault();
        e.currentTarget.setPointerCapture(e.pointerId);
        live.current = { pointer: e.pointerId, value: current(), frame: 0 };
        // Transitions off and iframes deaf while the edge moves; the cursor says which way it goes.
        document.body.classList.add("resizing");
        if (axis === "y") document.body.classList.add("resizing-rows");
      }}
      onPointerMove={(e) => {
        const d = live.current;
        if (!d || e.pointerId !== d.pointer) return;
        const value = measure(e);
        if (value === null) return;
        d.value = value;
        if (!d.frame) d.frame = requestAnimationFrame(() => {
          d.frame = 0;
          root.current?.style.setProperty(property, String(d.value));
        });
      }}
      onPointerUp={end}
      onPointerCancel={end}
      onLostPointerCapture={end}
    />
  );
}

function sameZone(a: DropZone | null, b: DropZone | null): boolean {
  return a === b || (!!a && !!b && a.target === b.target && a.side === b.side);
}

function percent(rect: Rect): CSSProperties {
  return { left: `${rect.x * 100}%`, top: `${rect.y * 100}%`, width: `${rect.w * 100}%`, height: `${rect.h * 100}%` };
}

/**
 * The layer over the grid while a chat is dragged: every pane faintly as a place to land, and the
 * place the chat would take if let go now, drawn at its real size, as a window snap previews it. It
 * covers the panes so their composers and iframes do not take the drag for a text drop.
 */
function DropLayer({ layout, chat, cells }: { layout: SplitLayout; chat: DraggedChat; cells: { current: HTMLElement | null } }) {
  const [zone, setZone] = useState<DropZone | null>(null);
  const layer = useRef<HTMLDivElement>(null);
  const at = (e: React.DragEvent) => {
    const box = cells.current?.getBoundingClientRect();
    if (!box || !box.width || !box.height) return null;
    return zoneAt(layout, (e.clientX - box.left) / box.width, (e.clientY - box.top) / box.height, chat.id);
  };
  const preview = zone ? previewOf(layout, chat.id, zone) : null;
  const target = zone?.target ?? null;
  const replacing = zone?.side === "center" && paneIds(layout).includes(chat.id) ? "swap" : zone?.side === "center" ? "replace" : "split";
  return (
    <div ref={layer} className="split-drop" data-zone={zone ? `${zone.target}:${zone.side}` : ""}
      onDragOver={(e) => {
        if (!e.dataTransfer.types.includes(PANE_DRAG_TYPE)) return;
        const next = at(e);
        if (next) {
          e.preventDefault();
          e.dataTransfer.dropEffect = "move";
        }
        // dragover comes every few milliseconds; the layer renders only when the zone changes.
        setZone((was) => (sameZone(was, next) ? was : next));
      }}
      onDragLeave={(e) => {
        if (layer.current?.contains(e.relatedTarget as Node | null)) return;
        setZone(null);
      }}
      onDrop={(e) => {
        const next = at(e);
        setZone(null);
        if (!next) return;
        e.preventDefault();
        placeDropped(drop(layout, chat.id, next));
      }}>
      {[...rects(layout)].map(([id, rect]) => (
        <div key={id} className={`split-drop-cell ${id === target ? "target" : ""}`} style={percent(rect)} />
      ))}
      {preview && (
        <div className="split-drop-preview" style={percent(preview)} data-side={zone!.side}>
          <span className="split-drop-title truncate">{chat.title}</span>
          <span className="split-drop-what">{t(`split.drop.${replacing}`)}</span>
        </div>
      )}
    </div>
  );
}
