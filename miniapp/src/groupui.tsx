// The parts of a sidebar group every place that offers one draws the same way: its badge, the sheet
// that names it, its own menu, and "Move to group" on a project's or a chat's menu. The column itself
// (screens/Sessions.tsx) arranges them; groups.ts holds the model and the writes.

import { type CSSProperties, type ReactNode, useEffect, useRef, useState } from "react";
import type { SidebarGroup } from "./api";
import { GROUP_COLORS, usePinMoves, createGroup, groupColor, groupOf, initials, patchGroup, placeInGroup, setGroupFocus, ungroup, useGroupFocus, useGroups } from "./groups";
import { t } from "./i18n";
import { openNewProject } from "./project/NewProject";
import { navigate, pathFor, useRoute } from "./router";
import { type MenuItem, Popover, Sheet } from "./ui/dialogs";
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
      <p className="muted">{t("group.agents")}</p>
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
  const pinMoves = usePinMoves(pinned ? `group:${group.id}` : null);
  const items: MenuItem[] = [
    { label: t("group.focus"), icon: "eye", onSelect: opts.onFocus },
    { label: t(pinned ? "pin.off" : "pin.on"), icon: "pushpin", hint: t("side.key.pin"), onSelect: pin },
    ...pinMoves,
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

/** Which group a chat about to start lands in, and whether the operator may choose it. */
export type StartGroup = { group?: SidebarGroup; fixed: boolean; groups: SidebarGroup[]; choose: (id: string) => void };

/**
 * The group of the new chat on the start screen. A chat started in a project is the project's and lands
 * in whatever group holds that project, so the chip only says which (`fixed`). A chat of its own joins
 * the group the operator picks; until they pick, the one "New chat in group" named in the address, else
 * the group shown alone in the column. What this answers is what the start screen sends: `group_id` for a
 * chat of its own, nothing for a chat in a project, whose group is its project's.
 */
export function useStartGroup(project: string): StartGroup {
  const groups = useGroups();
  const asked = useRoute().query.get("group") ?? "";
  const focus = useGroupFocus();
  // null is "not chosen here": the address and the focus decide. A choice of "" is "no group".
  const [chosen, setChosen] = useState<string | null>(null);
  useEffect(() => setChosen(null), [asked, focus]);
  if (project) return { group: groupOf(groups, project), fixed: true, groups, choose: setChosen };
  const id = chosen ?? [asked, focus].find((x) => x && groups.some((g) => g.id === x)) ?? "";
  return { group: groups.find((g) => g.id === id), fixed: false, groups, choose: setChosen };
}

/** Every group, and "No group" first, for the start screen's chip: a popover on a desktop, a sheet on a phone. */
function GroupPickList({ groups, current, onPick }: { groups: SidebarGroup[]; current: string; onPick: (id: string) => void }) {
  const badge = (g: SidebarGroup) => <GroupBadge group={g} size="sm" />;
  const row = (id: string, name: string, tile: ReactNode) => (
    <button key={id || "none"} type="button" className={`project-pick-row ${current === id ? "on" : ""}`} data-group={id || undefined} aria-pressed={current === id} onClick={() => onPick(id)}>
      <span className="project-pick-tile">{tile}</span>
      <span className="project-pick-main"><span className="project-pick-name truncate">{name}</span></span>
      {current === id && <Icon name="check" size={16} />}
    </button>
  );
  return (
    <div className="project-pick group-pick">
      <div className="project-pick-list" role="group" aria-label={t("start.group.label")}>
        {row("", t("start.group.none"), <Icon name="grid" size={14} />)}
        {groups.map((g) => row(g.id, g.name, badge(g)))}
      </div>
    </div>
  );
}

/**
 * The group chip beside the project chip: the group's badge and name where the new chat will land in one,
 * a picker of groups and "No group" for a chat of its own, and the project's group said, not offered,
 * for a chat in a project. Absent on an installation without groups, whose start screen reads as it did.
 */
export function GroupChip({ start, phone = false }: { start: StartGroup; phone?: boolean }) {
  const button = useRef<HTMLButtonElement>(null);
  const [open, setOpen] = useState(false);
  if (!start.groups.length) return null;
  const g = start.group;
  const name = g ? g.name : t("start.group.none");
  const className = phone ? "ph-btn sm ph-group" : "composer-project composer-group";
  if (start.fixed) {
    if (!g) return null;
    const words = t("start.group.fixed", { name: g.name });
    return <span className={`${className} fixed`} data-group={g.id} role="note" aria-label={words} title={words}><GroupBadge group={g} size="sm" /><span className="truncate">{g.name}</span></span>;
  }
  const pick = (id: string) => { setOpen(false); start.choose(id); };
  const list = <GroupPickList groups={start.groups} current={g?.id ?? ""} onPick={pick} />;
  return (
    <>
      <button ref={button} type="button" className={className} data-group={g?.id} aria-haspopup="dialog" aria-expanded={open}
        aria-label={`${t("start.group.label")}: ${name}`} title={t("start.group.label")} onClick={() => setOpen(!open)}>
        {g ? <GroupBadge group={g} size="sm" /> : <Icon name="grid" size={phone ? 16 : 14} />}
        <span className="truncate">{name}</span>
        <Icon name="chevron" size={14} />
      </button>
      {open && (phone
        ? <Sheet title={t("start.group.label")} onClose={() => setOpen(false)} size="sm">{list}</Sheet>
        : <Popover anchor={button.current} onClose={() => setOpen(false)} className="project-menu" label={t("start.group.label")}>{list}</Popover>)}
    </>
  );
}
