// The window's split view and the chat being dragged toward it, shared by the view that draws the
// grid (splitview.tsx) and the places that change it from outside: a sidebar row's "Open beside", a
// chat deleted from its menu or by the host, a row picked up and dragged. Kept apart from the view so
// those places do not pull the conversation's chunk in with them.

import { ReactNode, Suspense, createContext, createElement, useSyncExternalStore } from "react";
import { createPortal } from "react-dom";
import { PANEL_TABS, type PanelTab } from "./panel";
import { navigate, parse, pathFor, sessionPath } from "./router";
import { SplitLayout, beside, follow, hasPane, loadSplit, saveSplit, sameLayout, toggleZoom, without } from "./splitgrid";

let current: SplitLayout | null = loadSplit();
const listeners = new Set<() => void>();

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function splitNow(): SplitLayout | null {
  return current;
}

export function setSplit(next: SplitLayout | null): void {
  if (sameLayout(next, current)) return;
  current = next;
  saveSplit(next);
  for (const listener of listeners) listener();
}

export function useSplit(): SplitLayout | null {
  return useSyncExternalStore(subscribe, splitNow, splitNow);
}

/** The grid as the window shows it now: the stored one with the address's chat in it. */
function shown(): SplitLayout | null {
  const route = parse();
  return route.screen === "agents" && route.session ? follow(current, route.session) : current;
}

/** Whether the window is wide enough for the grid: the desktop layout's own breakpoint. Below it
 *  only the focused pane is drawn, and a drop has nowhere to land. */
export function splitAllowed(): boolean {
  return typeof window !== "undefined" && !!window.matchMedia?.("(min-width: 1024px)").matches;
}

/** The side panel's open tab, as the focused pane last told the grid (null while it is closed). A tab
 *  the panel opened by itself is in no address, so the grid keeps it here for the next focus. */
let panelTab: PanelTab | null = null;

export function notePanelTab(tab: PanelTab | null): void {
  panelTab = tab;
}

/**
 * Give the keyboard to another pane: the address names its chat from now on. The open tab of the
 * side panel goes with the focus, since the panel is one place beside the grid and the operator was
 * looking at that tool; what it showed (a file, a helper, a task) was the other chat's and is left.
 * A tool only some chats have (their helpers, their browser) becomes the Overview, which every chat
 * has. Replaced rather than pushed: moving between panes is not a step Back should walk through.
 */
export function focusPane(id: string, carryPanel = true): void {
  const route = parse();
  if (route.session === id) return;
  const tab = panelTab === null || !carryPanel ? null : PANEL_TABS.includes(panelTab) && panelTab !== "preview" ? panelTab : "overview";
  navigate(pathFor("agents", id, { panel: tab ?? undefined }), { replace: true });
}

/** A chat beside the open one, as the sidebar's "Open beside" and the palette's Ctrl+Enter ask.
 *  False when there is no room left in the grid (six panes) or no chat open to stand beside. */
export function openBeside(id: string): boolean {
  const layout = shown();
  if (!layout || !splitAllowed()) return false;
  const next = beside(layout, id);
  if (!next) return false;
  setSplit(next);
  focusPane(next.focus);
  return true;
}

/** Drop a chat into the grid, already arranged by the caller (see `drop`), and give it the focus. */
export function placeDropped(next: SplitLayout): void {
  setSplit(next);
  focusPane(next.focus);
}

/**
 * Close a chat's pane, for the pane's ✕, a chat deleted, a chat the host no longer has. The focus
 * passes to the pane that takes the room, and with the last pane gone the window goes back to the
 * list, as closing the one open chat always did. Nothing happens for a chat in no pane.
 */
export function closePane(id: string): void {
  const layout = shown();
  if (!layout || !hasPane(layout, id)) return;
  const next = without(layout, id);
  setSplit(next);
  const route = parse();
  if (route.screen !== "agents" || route.session !== id) return;
  if (next) focusPane(next.focus);
  else navigate(pathFor("agents"), { replace: true });
}

export function zoomPane(id: string): void {
  const layout = shown();
  if (!layout) return;
  setSplit(toggleZoom(layout, id));
  focusPane(id);
}

/** Back to where the chat was opened alone: the grid dissolved, the chat in the conversation's place. */
export function openAlone(id: string): void {
  setSplit(null);
  navigate(sessionPath(id), { replace: true });
}

// ── the chat being dragged ───────────────────────────────────────────────────────────────────

/** The drag's own type: the grid takes nothing else, so a file or a piece of text dragged over the
 *  conversation goes on to the composer's own drop target as before. */
export const PANE_DRAG_TYPE = "application/x-daedalus-pane";

export type DraggedChat = { id: string; title: string };

let dragged: DraggedChat | null = null;
const dragListeners = new Set<() => void>();

function subscribeDrag(listener: () => void): () => void {
  dragListeners.add(listener);
  return () => {
    dragListeners.delete(listener);
  };
}

function setDragged(next: DraggedChat | null): void {
  if (dragged === next) return;
  dragged = next;
  for (const listener of dragListeners) listener();
}

/**
 * Pick a chat up for the grid: a sidebar row, a helper's row, a helper's card in the Subagents tab,
 * a pane's own header. A drag's data cannot be read until the drop, and the grid has to draw where
 * the chat would land while the pointer moves, so the chat is kept here as well. The end is heard on
 * the window too: a row the list redraws mid-drag is no longer in the document to receive `dragend`.
 */
export function startPaneDrag(event: React.DragEvent | DragEvent, chat: DraggedChat): void {
  const data = event.dataTransfer;
  if (data) {
    // Moving: the chat leaves its old pane, and a row dropped on a project moves too (chatproject.ts).
    data.effectAllowed = "move";
    data.setData(PANE_DRAG_TYPE, chat.id);
    if (!data.types.includes("text/plain")) data.setData("text/plain", chat.title);
  }
  const end = () => {
    window.removeEventListener("dragend", end, true);
    window.removeEventListener("drop", end, true);
    // After the drop's own handlers: the grid reads the chat when the drop reaches it.
    window.setTimeout(() => setDragged(null), 0);
  };
  window.addEventListener("dragend", end, true);
  window.addEventListener("drop", end, true);
  // A turn later, not inside dragstart: the grid's drop layer appears over the panes, and a pane's own
  // title being covered in the very event that starts its drag made Chromium drop the drag on the spot.
  window.setTimeout(() => setDragged(chat), 0);
}

export function draggedChat(): DraggedChat | null {
  return dragged;
}

export function useDraggedChat(): DraggedChat | null {
  return useSyncExternalStore(subscribeDrag, draggedChat, draggedChat);
}

/**
 * Whether this pane has the keyboard. The conversation's document-wide keys (Escape stops a run,
 * Enter allows the request on the approval card, the model picker's key) are heard by every pane of
 * the grid; only the focused one may act on them, or one Enter would allow six requests at once.
 */
export const PaneKeys = createContext(true);

/** What the split view tells a conversation it draws about its place in the grid. */
export type SplitPaneRole = {
  /** The grid holds this chat only: it is the ordinary conversation, with no pane's header buttons. */
  alone: boolean;
  /** The pane the address names: it alone writes the address, hears the keys and shows the side panel. */
  focused: boolean;
  /** Where the focused pane draws its side panel: one column beside the whole grid, not one per pane. */
  panelSlot: HTMLElement | null;
  /** The box the panel's width is measured against and written on while its edge is dragged. */
  panelArea: { current: HTMLElement | null };
  /** The focused pane says which tab its panel has open (null while closed), and whether it covers the grid. */
  onPanel: (tab: PanelTab | null, expanded: boolean) => void;
  zoomed: boolean;
  onZoom: () => void;
  onClose: () => void;
};

/**
 * Draw the focused pane's side panel in the grid's own panel column, or where the chat has it alone.
 * The panel waits for its own parts behind a boundary of its own: a pane that gains the focus draws
 * its panel for the first time, and a part still loading then hid the whole pane under the press
 * that focused it, so the press let go over nothing and its click was lost.
 */
export function placePanel(role: SplitPaneRole | undefined, node: ReactNode): ReactNode {
  if (!role) return node;
  return role.focused && role.panelSlot ? createPortal(createElement(Suspense, { fallback: null }, node), role.panelSlot) : null;
}
