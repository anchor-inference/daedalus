// The canvas's own controls, floating over it: the page it shows and what is done with the whole
// canvas (Play, the panel, comments, and whatever the viewer adds: Export, Share) along the top; the
// tools in one bar at the middle of the foot, ending in the way to the agent; Undo, Redo and the
// save's state in one corner of the foot and the zoom in the other, both small, since neither is
// what the canvas is for.

import { useRef, useState, type ReactNode } from "react";
import { Icon, type IconName } from "../../icons";
import { t } from "../../i18n";
import { IconButton, Menu, MenuRow, Popover, Tooltip, type MenuItem } from "../../ui/primitives";
import type { DesignPage, ShapeKind } from "./doc";
import { Glyph, type GlyphName } from "./glyphs";

export type Tool = "select" | "hand" | "text" | "frame" | "sticky" | "pen" | "rect" | "ellipse" | "diamond" | "line" | "arrow" | "comment";
export type ShapeTool = "rect" | "ellipse" | "diamond" | "line" | "arrow";
export const SHAPE_TOOLS: readonly ShapeTool[] = ["rect", "ellipse", "diamond", "line", "arrow"];
export const SHAPE_OF: Partial<Record<Tool, ShapeKind>> = { rect: "rect", ellipse: "ellipse", diamond: "diamond" };

/** The keys that choose a tool, by the key's place on the keyboard, so they are the same in any layout. */
export const TOOL_KEYS: Record<string, Tool> = { KeyV: "select", KeyH: "hand", KeyT: "text", KeyF: "frame", KeyS: "sticky", KeyP: "pen", KeyR: "rect", KeyO: "ellipse", KeyL: "line", KeyA: "arrow", KeyC: "comment" };

function ToolButton({ tool, on, kbd, onPick, children }: { tool: Tool; on: boolean; kbd: string; onPick: (tool: Tool) => void; children: ReactNode }) {
  const label = t(`artifacts.tool.${tool}`);
  return (
    <Tooltip label={label} kbd={kbd} side="top">
      <button type="button" className={`cv-tool ${on ? "on" : ""}`} aria-label={label} aria-pressed={on} data-tool={tool} onClick={() => onPick(tool)}>{children}</button>
    </Tooltip>
  );
}

export type ToolbarProps = {
  tool: Tool;
  /** The shape the shape tool last drew, which its button draws again. */
  shape: ShapeTool;
  onPick: (tool: Tool) => void;
  /** Hands what is chosen to the chat's composer; absent where there is no chat to ask. */
  onAsk?: () => void;
};

/** The tools, in the order the hand learns them: point, pan, write, frame, note, draw, shape. */
export function Toolbar({ tool, shape, onPick, onAsk }: ToolbarProps) {
  const more = useRef<HTMLButtonElement>(null);
  const [open, setOpen] = useState(false);
  const shapeOn = (SHAPE_TOOLS as readonly Tool[]).includes(tool);
  return (
    <div className="cv-toolbar" data-ui="" role="toolbar" aria-label={t("artifacts.tools")}>
      <ToolButton tool="select" on={tool === "select"} kbd="V" onPick={onPick}><Icon name="cursor" size={16} /></ToolButton>
      <ToolButton tool="hand" on={tool === "hand"} kbd="H" onPick={onPick}><Icon name="hand" size={16} /></ToolButton>
      <ToolButton tool="text" on={tool === "text"} kbd="T" onPick={onPick}><Glyph name="text" /></ToolButton>
      <ToolButton tool="frame" on={tool === "frame"} kbd="F" onPick={onPick}><Glyph name="frame" /></ToolButton>
      <ToolButton tool="sticky" on={tool === "sticky"} kbd="S" onPick={onPick}><Glyph name="sticky" /></ToolButton>
      <ToolButton tool="pen" on={tool === "pen"} kbd="P" onPick={onPick}><Icon name="pen" size={16} /></ToolButton>
      <span className="cv-tool-pair">
        <ToolButton tool={shape} on={shapeOn} kbd="R" onPick={onPick}><Glyph name={shape as GlyphName} /></ToolButton>
        <button ref={more} type="button" className="cv-tool-more" aria-label={t("artifacts.tool.shapes")} title={t("artifacts.tool.shapes")} aria-haspopup="menu" aria-expanded={open} data-tool-menu="shapes" onClick={() => setOpen((now) => !now)}><Icon name="chevron" size={12} /></button>
      </span>
      {open && (
        <Popover anchor={more.current} onClose={() => setOpen(false)} label={t("artifacts.tool.shapes")} side="top" align="center" width={200} className="cv-shape-menu">
          {SHAPE_TOOLS.map((item) => (
            <MenuRow key={item} label={<span className="cv-menu-glyph"><Glyph name={item as GlyphName} />{t(`artifacts.tool.${item}`)}</span>} kbd={item === "rect" ? "R" : item === "ellipse" ? "O" : item === "line" ? "L" : item === "arrow" ? "A" : undefined} checked={tool === item} data={{ shape: item }} onSelect={() => { setOpen(false); onPick(item); }} />
          ))}
        </Popover>
      )}
      {onAsk && (
        <>
          <span className="cv-tool-gap" />
          <button type="button" className="cv-ask" data-action="ask-agent" onClick={onAsk}><Icon name="chat" size={16} /><span>{t("artifacts.ask")}</span></button>
        </>
      )}
    </div>
  );
}

/** A quiet button of the top row with a menu under a small arrow beside it. */
function Split({ icon, label, pressed, kbd, onPress, items, menuLabel, action }: { icon: IconName; label: string; pressed?: boolean; kbd?: string; onPress: () => void; items: MenuItem[]; menuLabel: string; action: string }) {
  return (
    <span className="cv-split" data-split={action}>
      <IconButton icon={icon} size={28} label={label} kbd={kbd} pressed={pressed} onClick={onPress} />
      <Menu label={menuLabel} align="end" side="bottom" items={items} trigger={<button type="button" className="cv-split-more" aria-label={menuLabel} title={menuLabel}><Icon name="chevron" size={12} /></button>} />
    </span>
  );
}

export type TopBarProps = {
  pages: readonly DesignPage[];
  page: string | null;
  onPage: (id: string) => void;
  onAddPage?: () => void;
  canPlay: boolean;
  onPresent: () => void;
  /** Play from the artboard in hand; absent while none is. */
  onPlayHere?: () => void;
  /** The panel's toggle; absent where there is no panel (a version only looked at). */
  panel?: { open: boolean; toggle: () => void };
  comments?: { on: boolean; toggle: () => void; count: number; resolved: boolean; setResolved: (show: boolean) => void };
  /** The viewer's own controls at the end of the row. */
  actions?: ReactNode;
};

export function TopBar({ pages, page, onPage, onAddPage, canPlay, onPresent, onPlayHere, panel, comments, actions }: TopBarProps) {
  const current = pages.find((item) => item.id === page);
  const pageItems: MenuItem[] = [
    // A tick by hand rather than a checkbox: a checkbox keeps the menu open, and going to a page is
    // the end of what the menu was opened for.
    ...pages.map((item) => ({ label: item.name, icon: item.id === page ? ("check" as const) : undefined, onSelect: () => onPage(item.id) })),
    ...(onAddPage ? [...(pages.length ? ["-" as const] : []), { label: t("artifacts.pages.add"), icon: "plus" as const, onSelect: onAddPage }] : []),
  ];
  const name = current?.name ?? t("artifacts.pages.first");
  return (
    <div className="cv-top" data-ui="">
      {pageItems.length > 0
        ? <Menu label={t("artifacts.pages")} align="start" side="bottom" items={pageItems} trigger={<button type="button" className="cv-page" data-action="pages"><span>{name}</span><Icon name="chevron" size={12} /></button>} />
        : <span className="cv-page still"><span>{name}</span></span>}
      <span className="cv-top-gap" />
      <div className="cv-top-actions">
        <Split
          icon="play"
          action="play"
          label={t("artifacts.present")}
          kbd="Ctrl+Enter"
          onPress={onPresent}
          menuLabel={t("artifacts.play.menu")}
          items={[
            { label: t("artifacts.present"), icon: "play", kbd: "Ctrl+Enter", disabled: !canPlay, onSelect: onPresent },
            { label: t("artifacts.play.here"), icon: "forward", disabled: !onPlayHere, onSelect: () => onPlayHere?.() },
          ]}
        />
        {panel && (
          <Tooltip label={t("artifacts.edit.panel")} side="bottom">
            <button type="button" className={`iconbtn small cv-top-btn ${panel.open ? "on" : ""}`} aria-label={t("artifacts.edit.panel")} aria-pressed={panel.open} data-action="panel" onClick={panel.toggle}><Glyph name="sliders" /></button>
          </Tooltip>
        )}
        {comments && (
          <Split
            icon="chat"
            action="comments"
            label={t("artifacts.edit.mode.comment")}
            kbd="C"
            pressed={comments.on}
            onPress={comments.toggle}
            menuLabel={t("artifacts.comments.menu")}
            items={[
              { label: t("artifacts.edit.mode.comment"), icon: "chat", kbd: "C", onSelect: comments.toggle },
              { label: t("artifacts.comments.show.resolved"), checked: comments.resolved, onSelect: () => comments.setResolved(!comments.resolved) },
            ]}
          />
        )}
        {actions}
      </div>
    </div>
  );
}

export function ZoomCluster({ zoom, onZoom, onActual, onFit, snap, grid, onSnap, onGrid }: { zoom: number; onZoom: (factor: number) => void; onActual: () => void; onFit: () => void; snap?: boolean; grid?: boolean; onSnap?: (on: boolean) => void; onGrid?: (on: boolean) => void }) {
  const items: MenuItem[] = [
    { label: t("artifacts.zoom.in"), icon: "plus", kbd: "+", onSelect: () => onZoom(1.25) },
    { label: t("artifacts.zoom.out"), icon: "minus", kbd: "−", onSelect: () => onZoom(0.8) },
    { label: t("artifacts.zoom.actual"), onSelect: onActual },
    { label: t("artifacts.fit"), icon: "target", kbd: "Shift+1", onSelect: onFit },
    ...(onSnap && onGrid ? [
      "-" as const,
      { label: t("artifacts.snap.objects"), checked: !!snap, onSelect: () => onSnap(!snap) },
      { label: t("artifacts.snap.grid"), checked: !!grid, onSelect: () => onGrid(!grid) },
    ] : []),
  ];
  return (
    <div className="cv-cluster" data-ui="">
      <Menu label={t("artifacts.zoom")} align="end" side="top" items={items} trigger={<button type="button" className="cv-zoom" data-action="zoom">{Math.round(zoom * 100)}%</button>} />
    </div>
  );
}

export type SaveWord = "saved" | "saving" | "conflict" | "error";

export function HistoryCluster({ canUndo, canRedo, onUndo, onRedo, state, onRetry }: { canUndo: boolean; canRedo: boolean; onUndo: () => void; onRedo: () => void; state: SaveWord | null; onRetry: () => void }) {
  return (
    <div className="cv-cluster" data-ui="">
      <IconButton icon="undo" size={28} disabled={!canUndo} label={t("artifacts.edit.undo")} kbd="Ctrl+Z" onClick={onUndo} />
      <IconButton icon="redo" size={28} disabled={!canRedo} label={t("artifacts.edit.redo")} kbd="Ctrl+Shift+Z" onClick={onRedo} />
      {state === "error" && (
        <button type="button" className="af-save error" data-state="error" aria-label={t("artifacts.edit.save.retry")} title={t("artifacts.edit.save.retry")} onClick={onRetry}>
          <span className="af-save-dot" aria-hidden="true" />
          <span className="af-save-word">{t("artifacts.edit.save.error")}</span>
        </button>
      )}
      {state && state !== "error" && (
        <span className={`af-save ${state}`} role="status" data-state={state} title={t(`artifacts.edit.save.${state}`)}>
          <span className="af-save-dot" aria-hidden="true" />
          <span className="af-save-word">{t(`artifacts.edit.save.${state}`)}</span>
        </span>
      )}
    </div>
  );
}
