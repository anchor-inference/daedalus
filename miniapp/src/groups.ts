// Groups in the sidebar: a named, coloured place for projects and chats of one theme (three projects
// about one company, the work, the personal). A group is only a place in the list: it changes no folder,
// permission or secret of what it holds, and ungrouping returns its items to the plain lists.
//
// What a group holds is keyed by project, a chat by its scratch project, the way a pin is (pins.ts): a
// chat that becomes a project stays in its group. An item is in one group at most and is drawn there
// alone, never again under "Projects" or "Chats", and its own pin waits while it is grouped: a grouped
// item is pinned by pinning its group. One place at a time keeps the column from drawing a row twice.
//
// The model is pure, as grouping.ts is, so a test can ask what the column draws without a browser. The
// focus ("Show only this group") and the drag in flight are two small stores beside it, read by the
// sidebar through useSyncExternalStore.

import { useSyncExternalStore } from "react";
import { api, type GroupColor, type SessionList, type SidebarGroup } from "./api";
import { type Folder, type Row, type SidebarDay, sidebarSections } from "./grouping";
import { t } from "./i18n";
import { invalidate, useQuery } from "./store";
import { errorText } from "./ui";
import { type MenuAction, toast } from "./ui/dialogs";
import { agentsListingOf } from "./mode";

export const GROUP_COLORS: readonly GroupColor[] = ["violet", "orange", "cyan", "green", "rose"];

/** A group's colour as the theme draws it: the three accents and two of the staff hues, so a theme that
 *  repaints the accents repaints the groups with them. */
export function groupColor(color: string): string {
  switch (color) {
    case "orange": return "var(--attention)";
    case "cyan": return "var(--live)";
    case "green": return "var(--staff-green)";
    case "rose": return "var(--staff-rose)";
    default: return "var(--accent)";
  }
}

/** The badge's letters: the first of each of the first two words ("Anchor Inference" → "AI"), one for a
 *  name of one word. */
export function initials(name: string): string {
  const words = name.trim().split(/[\s\-_.]+/u).filter(Boolean);
  return words.slice(0, 2).map((w) => Array.from(w)[0] ?? "").join("").toUpperCase() || "?";
}

/** A group with the folders it holds that the list has, in the group's order. `chats` counts the loose
 *  chats it holds; `inside` every chat in it, those of its projects included, for the focus card. */
export type GroupView = { group: SidebarGroup; items: Folder[]; projects: number; chats: number; inside: number };

/** One item of the pinned block. `key` is a project's id (a chat's by its scratch project) or
 *  `group:<id>`, the same key the host orders the block by (`PUT /api/pins/order`). */
export type PinnedEntry = { key: string; pinned_at: string; pin_position: number; folder?: Folder; view?: GroupView };

export type SidebarModel = {
  /** Pinned projects, chats and groups, newest pin first. */
  pinned: PinnedEntry[];
  /** The groups that are not pinned, in the operator's order. */
  groups: GroupView[];
  projects: Folder[];
  days: { day: SidebarDay; rows: Row[] }[];
  chats: number;
  /** The group shown alone, when one is; the rest of the model is what lies outside it. */
  focused?: GroupView;
  /** What lies outside the focused group, for the collapsed section's words. */
  hidden: { projects: number; chats: number };
};

function viewOf(group: SidebarGroup, byKey: Map<string, Folder>, filtered: boolean): GroupView {
  // A chat that is not in this view (archived, filtered out) has no rows and no row to draw; a project
  // is listed empty, as it is under "Projects", unless a filter is on.
  const items = group.items.map((id) => byKey.get(id)).filter((f): f is Folder => !!f && ((f.chat || filtered) ? f.rows.length > 0 : true));
  const projects = items.filter((f) => !f.chat);
  return { group, items, projects: projects.length, chats: items.length - projects.length, inside: projects.reduce((n, f) => n + f.total, 0) + items.length - projects.length };
}

/**
 * The column's sections with the groups in them. A grouped folder is drawn in its group alone; the
 * rest is split as it always was (`sidebarSections`). A pinned group joins the pinned block by its pin's
 * time among the pinned projects and chats. Under a filter a group with nothing in the answer is left
 * out, as an empty project is.
 *
 * With `focus` naming a group, that group is `focused` and everything else stays in the model for the
 * collapsed section under it: the operator asked to see one group, not to lose sight of the rest.
 */
export function sidebarModel(all: Folder[], groups: SidebarGroup[], opts: { filtered?: boolean; pins?: boolean; focus?: string; now?: Date } = {}): SidebarModel {
  const filtered = !!opts.filtered;
  const byKey = new Map(all.map((f) => [f.key, f]));
  const held = new Set(groups.flatMap((g) => g.items));
  const views = groups.map((g) => viewOf(g, byKey, filtered)).filter((v) => !filtered || v.items.length > 0);
  const focused = opts.focus ? views.find((v) => v.group.id === opts.focus) : undefined;
  const others = views.filter((v) => v !== focused);
  const sections = sidebarSections(all.filter((f) => !held.has(f.key)), { filtered, pins: opts.pins, now: opts.now });
  const pinnedGroups = opts.pins === false ? [] : others.filter((v) => v.group.pinned_at);
  const pinned: PinnedEntry[] = [
    ...sections.pinned.map((folder) => ({ key: folder.key, pinned_at: folder.pinned_at, pin_position: folder.pin_position, folder })),
    ...pinnedGroups.map((view) => ({ key: `group:${view.group.id}`, pinned_at: view.group.pinned_at, pin_position: view.group.pin_position ?? 0, view })),
  ].sort(byPin);
  const outside = [...others.flatMap((v) => v.items), ...sections.pinned, ...sections.projects];
  const outsideProjects = outside.filter((f) => !f.chat).length;
  return {
    pinned,
    groups: others.filter((v) => !pinnedGroups.includes(v)),
    projects: sections.projects,
    days: sections.days,
    chats: sections.chats,
    focused,
    hidden: { projects: outsideProjects, chats: outside.length - outsideProjects + sections.chats },
  };
}

/** The pinned block's order: the operator's places first, then newest pin first among pins that share
 *  one (every pin made before the block could be reordered stands at 0), then by key so it is stable. */
function byPin(a: { key: string; pinned_at: string; pin_position: number }, b: { key: string; pinned_at: string; pin_position: number }): number {
  return a.pin_position - b.pin_position || b.pinned_at.localeCompare(a.pinned_at) || a.key.localeCompare(b.key);
}

/**
 * Every key of the pinned block in its order, read from the listing rather than from what the column
 * draws: a filter hides pins the order still has to keep a place for, and the phone's Chats page and
 * the drawer move an item without a column drawn. A grouped project or chat is not in the block (its
 * group is), so it is left out as the column leaves it out.
 */
export function pinKeys(listing: Pick<SessionList, "projects" | "groups"> | null | undefined): string[] {
  if (!listing) return [];
  const groups = listing.groups ?? [];
  const held = new Set(groups.flatMap((g) => g.items));
  return [
    ...listing.projects.filter((p) => p.pinned_at && !held.has(p.id)).map((p) => ({ key: p.id, pinned_at: p.pinned_at ?? "", pin_position: p.pin_position ?? 0 })),
    ...groups.filter((g) => g.pinned_at).map((g) => ({ key: `group:${g.id}`, pinned_at: g.pinned_at, pin_position: g.pin_position ?? 0 })),
  ].sort(byPin).map((e) => e.key);
}

/** The block's keys with `key` moved `delta` places (-1 up, +1 down), or null where it cannot go. */
export function movedPin(keys: string[], key: string, delta: number): string[] | null {
  const at = keys.indexOf(key);
  const to = at + delta;
  if (at < 0 || to < 0 || to >= keys.length) return null;
  const next = keys.filter((k) => k !== key);
  next.splice(to, 0, key);
  return next;
}

/** The group a folder is in, or undefined. */
export function groupOf(groups: SidebarGroup[], key: string): SidebarGroup | undefined {
  return groups.find((g) => g.items.includes(key));
}

/** The groups as the listing carries them: the same request the sidebar and the phone's Chats page
 *  already make, so a menu that offers "Move to group" costs nothing more. `enabled` false asks for
 *  nothing, for a frame drawn in a mode that has no groups. Every row's menu reads it, and a row
 *  mounts each time the windowed list scrolls it into sight: with the list's own three seconds a
 *  scroll re-read the whole listing, so a row waits a minute and leaves freshness to the list's poll
 *  and to the change events, which re-read it for every reader at once. */
export function useGroups(enabled = true): SidebarGroup[] {
  const { data } = useQuery<SessionList>(enabled ? "/api/sessions?view=all" : null, { staleMs: 60000 });
  return data?.groups ?? NONE;
}
const NONE: SidebarGroup[] = [];

// ── the writes ──────────────────────────────────────────────────────────────────────────────

function afterChange(): void {
  invalidate("/api/sessions");
}

export async function createGroup(name: string, opts: { color?: GroupColor; items?: string[] } = {}): Promise<SidebarGroup | null> {
  try {
    const made = await api.post<SidebarGroup>("/api/groups", { name, color: opts.color ?? nextColor(), project_ids: opts.items ?? [] });
    afterChange();
    return made;
  } catch (error) {
    toast(errorText(error));
    return null;
  }
}

/** The colour a new group gets: the palette in turn, so two groups made one after the other differ. */
let colorTurn = 0;
function nextColor(): GroupColor {
  return GROUP_COLORS[colorTurn++ % GROUP_COLORS.length];
}

export async function patchGroup(id: string, patch: { name?: string; color?: GroupColor; pinned?: boolean }): Promise<void> {
  try {
    await api.patch(`/api/groups/${encodeURIComponent(id)}`, patch);
    afterChange();
  } catch (error) {
    toast(errorText(error));
  }
}

/** Ungroup: the group goes, what it held returns to the plain lists. Undone by making it again with
 *  the same name, colour and items; its pin and place are the one thing the undo does not bring back. */
export async function ungroup(group: SidebarGroup): Promise<void> {
  try {
    await api.delete(`/api/groups/${encodeURIComponent(group.id)}`);
    if (focusedGroup() === group.id) setGroupFocus("");
    afterChange();
    toast(t("group.ungrouped", { name: group.name }), { undo: () => void createGroup(group.name, { color: group.color, items: group.items }) });
  } catch (error) {
    toast(errorText(error));
  }
}

/** The pinned block in a new order, top to bottom, as the host keeps it for every device. */
export async function reorderPins(keys: string[]): Promise<void> {
  try {
    await api.put("/api/pins/order", { keys });
    afterChange();
  } catch (error) {
    toast(errorText(error));
  }
}

/**
 * "Move up" and "Move down" for a pinned item's menu: the way to reorder the block without a drag, on a
 * phone above all, and the menu's twin of Alt+↑/↓ on a focused row. Nothing for an item that is not in
 * the block; the end it already stands at is offered disabled, so the pair never jumps about.
 */
export function usePinMoves(key: string | null | undefined): MenuAction[] {
  const { data } = useQuery<SessionList>(key ? "/api/sessions?view=all" : null, { staleMs: 60000 });
  if (!key || !data) return [];
  const keys = pinKeys(agentsListingOf(data));
  if (!keys.includes(key)) return [];
  const up = movedPin(keys, key, -1);
  const down = movedPin(keys, key, 1);
  return [
    { label: t("pin.up"), icon: "up", hint: t("side.key.pin.up"), disabled: !up, onSelect: () => { if (up) void reorderPins(up); } },
    { label: t("pin.down"), icon: "down", hint: t("side.key.pin.down"), disabled: !down, onSelect: () => { if (down) void reorderPins(down); } },
  ];
}

export async function reorderGroups(ids: string[]): Promise<void> {
  try {
    await api.put("/api/groups/order", { ids });
    afterChange();
  } catch (error) {
    toast(errorText(error));
  }
}

/**
 * Move a project, or a chat by its scratch project, into a group at `position` among its items (the end
 * when absent), or out of any group with an empty `groupId`. The toast says where it went and undoes to
 * where it was.
 */
export async function placeInGroup(projectId: string, groupId: string, opts: { position?: number; groups?: SidebarGroup[]; quiet?: boolean } = {}): Promise<void> {
  const before = opts.groups ? groupOf(opts.groups, projectId) : undefined;
  const at = before ? before.items.indexOf(projectId) : -1;
  try {
    await api.put(`/api/projects/${encodeURIComponent(projectId)}/group`, { group_id: groupId, ...(opts.position !== undefined ? { position: opts.position } : {}) });
    afterChange();
    if (opts.quiet) return;
    const target = opts.groups?.find((g) => g.id === groupId);
    const words = groupId ? t("group.moved", { name: target?.name ?? "" }) : t("group.removed", { name: before?.name ?? "" });
    toast(words, { undo: () => void api.put(`/api/projects/${encodeURIComponent(projectId)}/group`, { group_id: before?.id ?? "", ...(before ? { position: at } : {}) }).then(afterChange, (error) => toast(errorText(error))) });
  } catch (error) {
    toast(errorText(error));
  }
}

// ── the focus: one group shown alone ────────────────────────────────────────────────────────

// Remembered in this browser, as the project lens is: the operator who looks at one group today
// opens the app tomorrow on the same group, with the card at the top saying so.
const FOCUS_KEY = "daedalus.side.group";
const focusListeners = new Set<() => void>();
let focus = readFocus();

function readFocus(): string {
  try {
    return localStorage.getItem(FOCUS_KEY) ?? "";
  } catch {
    return "";
  }
}

export function focusedGroup(): string {
  return focus;
}

export function setGroupFocus(id: string): void {
  if (id === focus) return;
  focus = id;
  try {
    if (id) localStorage.setItem(FOCUS_KEY, id);
    else localStorage.removeItem(FOCUS_KEY);
  } catch {
    /* private mode: the focus lasts for the visit */
  }
  for (const listener of [...focusListeners]) listener();
}

function subscribeFocus(listener: () => void): () => void {
  focusListeners.add(listener);
  return () => {
    focusListeners.delete(listener);
  };
}

export function useGroupFocus(): string {
  return useSyncExternalStore(subscribeFocus, focusedGroup, focusedGroup);
}

// ── the drag ────────────────────────────────────────────────────────────────────────────────

/** What is being dragged across the column: a project or a loose chat (by its project), or a group.
 *  A drag's data cannot be read until the drop, and a row has to decide while the pointer is over it
 *  whether it takes what is dragged, so it is held here, as chatproject.ts holds a dragged chat. */
export type GroupDrag = { kind: "item"; projectId: string; name: string } | { kind: "group"; id: string; name: string; pinned: boolean };

const ITEM_TYPE = "application/x-daedalus-group-item";
const GROUP_TYPE = "application/x-daedalus-group";
let dragging: GroupDrag | null = null;
const dragListeners = new Set<() => void>();

function announceDrag(): void {
  // A tick later: the drop zones this draws change the column's layout, and a layout changed inside
  // dragstart itself makes Chromium cancel the drag before it begins.
  window.setTimeout(() => { for (const listener of [...dragListeners]) listener(); }, 0);
}

export function startGroupDrag(event: React.DragEvent, what: GroupDrag): void {
  dragging = what;
  event.dataTransfer.effectAllowed = "move";
  event.dataTransfer.setData(what.kind === "group" ? GROUP_TYPE : ITEM_TYPE, what.kind === "group" ? what.id : what.projectId);
  if (!event.dataTransfer.types.includes("text/plain")) event.dataTransfer.setData("text/plain", what.name);
  announceDrag();
}

export function endGroupDrag(): void {
  if (!dragging) return;
  dragging = null;
  announceDrag();
}

/** The drag over `event`, when it is one of these: a drag from another window or of a file is not. */
export function draggedNow(event: React.DragEvent): GroupDrag | null {
  if (!dragging) return null;
  return event.dataTransfer.types.includes(dragging.kind === "group" ? GROUP_TYPE : ITEM_TYPE) ? dragging : null;
}

function subscribeDrag(listener: () => void): () => void {
  dragListeners.add(listener);
  return () => {
    dragListeners.delete(listener);
  };
}

const currentDrag = () => dragging;

/** The drag in flight, for the drop zones that appear only while something is dragged. */
export function useGroupDrag(): GroupDrag | null {
  return useSyncExternalStore(subscribeDrag, currentDrag, currentDrag);
}

/** Where a drop over a row lands: before it in its top half, after it in its bottom half. */
export function dropSide(event: React.DragEvent): "before" | "after" {
  const box = (event.currentTarget as HTMLElement).getBoundingClientRect();
  return event.clientY < box.top + box.height / 2 ? "before" : "after";
}

/** The group order once `id` is dropped before or after `target`. */
export function reordered(ids: string[], id: string, target: string, side: "before" | "after"): string[] {
  const rest = ids.filter((x) => x !== id);
  const at = rest.indexOf(target);
  if (at < 0) return [...rest, id];
  rest.splice(side === "before" ? at : at + 1, 0, id);
  return rest;
}
