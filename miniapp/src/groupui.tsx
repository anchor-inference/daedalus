// The parts of a sidebar group every place that offers one draws the same way: its badge, the sheet
// that names it, its own menu, and "Move to group" on a project's or a chat's menu. The column itself
// (screens/Sessions.tsx) arranges them; groups.ts holds the model and the writes.

import { type CSSProperties, type ReactNode, useState } from "react";
import type { SidebarGroup } from "./api";
import { GROUP_COLORS, createGroup, groupColor, groupOf, initials, patchGroup, placeInGroup, setGroupFocus, ungroup, useGroups } from "./groups";
import { t } from "./i18n";
import { openNewProject } from "./project/NewProject";
import { navigate, pathFor } from "./router";
import { type MenuItem, Sheet } from "./ui/dialogs";
import { Icon } from "./icons";

/** The group's mark: its initials on a rounded square of its colour. */
export function GroupBadge({ group, size }: { group: Pick<SidebarGroup, "name" | "color">; size?: "sm" }) {
  return <span className={`sb-gbadge ${size ?? ""}`} style={{ "--g": groupColor(group.color) } as CSSProperties} aria-hidden>{initials(group.name)}</span>;
}

/** Where a new chat in the group starts: the start screen, told which group the chat joins. */
export function groupChatPath(id: string): string {
  return pathFor("agents", null, { group: id });
}

/** A name for a new group or a group renamed: one field, the name as it stands offered. */
export function GroupNameSheet({ title, initial = "", action, onDone, onClose }: { title: string; initial?: string; action: string; onDone: (name: string) => unknown; onClose: () => void }) {
  const [name, setName] = useState(initial);
  const [busy, setBusy] = useState(false);
  async function save() {
    const label = name.trim();
    if (!label || busy) return;
    setBusy(true);
    try {
      await onDone(label);
      onClose();
    } finally {
      setBusy(false);
    }
  }
  return (
    <Sheet title={title} onClose={onClose} size="sm">
      <form className="group-name" onSubmit={(event) => { event.preventDefault(); void save(); }}>
        <input className="field" aria-label={t("group.name")} placeholder={t("group.name.placeholder")} autoFocus value={name} maxLength={80} onChange={(event) => setName(event.target.value)} />
        <button className="btn primary" type="submit" disabled={busy || !name.trim()}>{action}</button>
      </form>
    </Sheet>
  );
}

/**
 * A group's commands, for its ⋯, its right click and its keys: show it alone, pin it, start a chat or a
 * project in it, rename it, colour it, ungroup it. `layers` is the rename sheet, drawn beside the menu.
 */
export function useGroupCommands(group: SidebarGroup, opts: { onFocus: () => void }): { items: MenuItem[]; layers: ReactNode; run: { rename: () => void; pin: () => void } } {
  const [renaming, setRenaming] = useState(false);
  const pinned = !!group.pinned_at;
  const pin = () => void patchGroup(group.id, { pinned: !pinned });
  const items: MenuItem[] = [
    { label: t("group.focus"), icon: "eye", onSelect: opts.onFocus },
    { label: t(pinned ? "pin.off" : "pin.on"), icon: "pushpin", hint: t("side.key.pin"), onSelect: pin },
    { label: t("group.newchat"), icon: "compose", onSelect: () => navigate(groupChatPath(group.id)) },
    { label: t("group.newproject"), icon: "folderplus", onSelect: () => openNewProject("agents", { onPicked: (id) => void placeInGroup(id, group.id, { quiet: true }) }) },
    "-",
    { label: t("group.rename"), icon: "pen", hint: t("side.key.rename"), onSelect: () => setRenaming(true) },
    {
      label: t("group.color"), icon: "shapes",
      submenu: GROUP_COLORS.map((color) => ({
        label: t(`group.color.${color}`), checked: group.color === color,
        aside: <span className="sb-gswatch" style={{ "--g": groupColor(color) } as CSSProperties} aria-hidden />,
        onSelect: () => void patchGroup(group.id, { color }),
      })),
    },
    "-",
    { label: t("group.ungroup"), icon: "unlink", hint: t("group.ungroup.hint"), onSelect: () => void ungroup(group) },
  ];
  const layers = renaming ? <GroupNameSheet title={t("group.rename")} initial={group.name} action={t("common.save")} onDone={(name) => patchGroup(group.id, { name })} onClose={() => setRenaming(false)} /> : null;
  return { items, layers, run: { rename: () => setRenaming(true), pin } };
}

const NEW_GROUP_EVENT = "daedalus:new-group";

/** Ask for a new group from anywhere (New chat's menu): the Agents list, which owns the sheet, opens it. */
export function openNewGroup(): void {
  window.dispatchEvent(new CustomEvent(NEW_GROUP_EVENT));
}

/** Listen for `openNewGroup`; the returned function stops listening. */
export function onNewGroup(open: () => void): () => void {
  window.addEventListener(NEW_GROUP_EVENT, open);
  return () => window.removeEventListener(NEW_GROUP_EVENT, open);
}

/** Show one group alone, lifting a project lens first: the two narrow the column in different ways, and
 *  both on at once listed the group's items through a project nobody could see was chosen. */
export function focusGroup(id: string, clearLens?: () => void): void {
  clearLens?.();
  setGroupFocus(id);
}

/**
 * "Move to group ▸" for a project's or a loose chat's menu: every group with a tick on the one it is
 * in, "New group…" around it, and "Remove from group" while it is in one. `projectId` is the project,
 * or the chat's scratch project. The phone reaches it through the same menus, so no drag is needed.
 */
export function useMoveToGroup(projectId: string | null | undefined): { item: MenuItem | null; layer: ReactNode } {
  const groups = useGroups();
  const [naming, setNaming] = useState(false);
  if (!projectId) return { item: null, layer: null };
  const current = groupOf(groups, projectId);
  const submenu: MenuItem[] = [
    ...groups.map((g): MenuItem => ({
      label: g.name,
      aside: <span className="sb-gpick"><GroupBadge group={g} size="sm" />{current?.id === g.id && <Icon name="check" size={14} />}</span>,
      onSelect: () => { if (current?.id !== g.id) void placeInGroup(projectId, g.id, { groups }); },
    })),
    ...(groups.length ? ["-" as const] : []),
    { label: t("group.new.more"), icon: "plus", onSelect: () => setNaming(true) },
    ...(current ? [{ label: t("group.remove"), icon: "close" as const, onSelect: () => void placeInGroup(projectId, "", { groups }) }] : []),
  ];
  const layer = naming ? <GroupNameSheet title={t("group.new")} action={t("group.create")} onDone={(name) => createGroup(name, { items: [projectId] })} onClose={() => setNaming(false)} /> : null;
  return { item: { label: t("group.move"), icon: "grid", submenu }, layer };
}
