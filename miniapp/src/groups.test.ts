// @vitest-environment jsdom
// The sidebar's groups as a model: a grouped folder drawn in its group alone, a pinned group among the
// pinned projects by its pin's time, a filter that leaves out a group with nothing in the answer, the
// focus that keeps everything else for the folded section, and the writes the drags and menus make.
import { afterEach, describe, expect, it, vi } from "vitest";
import { api, type ProjectFolder, type SessionSummary, type SidebarGroup } from "./api";
import { arrange } from "./grouping";
import { groupColor, initials, movedPin, pinKeys, placeInGroup, reordered, sidebarModel } from "./groups";

vi.mock("./store", () => ({ useQuery: () => ({ data: null }), invalidate: () => undefined }));
const toasts = vi.hoisted(() => ({ calls: [] as unknown[][] }));
vi.mock("./ui/dialogs", () => ({ toast: (...args: unknown[]) => toasts.calls.push(args) }));

const NOW = new Date(2026, 9, 8, 12, 0, 0);
const ago = (hours: number) => new Date(NOW.getTime() - hours * 3_600_000).toISOString();
function project(id: string, extra: Partial<ProjectFolder> = {}): ProjectFolder {
  return { id, name: id, created_at: "2026-01-01T00:00:00Z", settings: { snapshots: false }, folders: [], total: 1, members: 1, active: 0, loops: 0, last_message_at: ago(1), ...extra };
}
const scratch = (id: string, extra: Partial<ProjectFolder> = {}) => project(id, { settings: { snapshots: true, ephemeral: true }, ...extra });
function chat(id: string, projectId: string, extra: Partial<SessionSummary> = {}): SessionSummary {
  return { id, title: id, project_id: projectId, project: projectId, model: "m", status: "idle", created_at: ago(2), last_message_at: ago(1), run_id: null, ...extra };
}
function group(id: string, items: string[], extra: Partial<SidebarGroup> = {}): SidebarGroup {
  return { id, name: id, color: "cyan", pinned_at: "", position: 0, created_at: "2026-10-01T00:00:00Z", items, ...extra };
}

const projects = [project("a", { total: 3 }), project("b"), project("c"), scratch("x"), scratch("y")];
const sessions = [chat("a1", "a"), chat("b1", "b"), chat("c1", "c"), chat("x", "x"), chat("y", "y", { status: "waiting" })];
const folders = (filter: "all" | "working" = "all") => arrange(sessions, projects, { filter }).folders;

afterEach(() => { vi.restoreAllMocks(); toasts.calls = []; });

describe("sidebarModel", () => {
  it("draws a grouped project or chat in its group alone, in the group's order", () => {
    const model = sidebarModel(folders(), [group("g", ["x", "b", "a"])], { now: NOW });
    expect(model.groups.map((v) => [v.group.id, v.items.map((f) => f.key), v.projects, v.chats])).toEqual([["g", ["x", "b", "a"], 2, 1]]);
    expect(model.projects.map((f) => f.key)).toEqual(["c"]);
    expect(model.days.flatMap((d) => d.rows.map((r) => r.s.id))).toEqual(["y"]);
    expect(model.chats).toBe(1);
  });

  it("pins a group among the pinned projects by its pin's time, newest first", () => {
    const pinned = folders().map((f) => (f.key === "c" ? { ...f, pinned_at: "2026-10-02T00:00:00Z" } : f));
    const model = sidebarModel(pinned, [group("g", ["a"], { pinned_at: "2026-10-03T00:00:00Z" }), group("h", ["b"])], { now: NOW });
    expect(model.pinned.map((e) => e.key)).toEqual(["group:g", "c"]);
    expect(model.groups.map((v) => v.group.id)).toEqual(["h"]);
    // An item's own pin waits while it is grouped: it is drawn in its group, not in the block.
    const both = sidebarModel(pinned, [group("g", ["c"])], { now: NOW });
    expect(both.pinned).toEqual([]);
    expect(both.groups[0].items.map((f) => f.key)).toEqual(["c"]);
  });

  it("leaves out under a filter a group with nothing in the answer, and keeps an empty one otherwise", () => {
    const groups = [group("g", ["a", "b"]), group("h", ["y"]), group("e", [])];
    expect(sidebarModel(folders(), groups, { now: NOW }).groups.map((v) => v.group.id)).toEqual(["g", "h", "e"]);
    expect(sidebarModel(folders("working"), groups, { filtered: true, now: NOW }).groups.map((v) => v.group.id)).toEqual(["h"]);
  });

  it("keeps everything outside a focused group for the folded section, and counts it", () => {
    const model = sidebarModel(folders(), [group("g", ["a", "x"]), group("h", ["b", "y"])], { focus: "g", now: NOW });
    expect(model.focused?.items.map((f) => f.key)).toEqual(["a", "x"]);
    // Three chats in project a and the loose chat x.
    expect(model.focused?.inside).toBe(4);
    expect(model.groups.map((v) => v.group.id)).toEqual(["h"]);
    expect(model.hidden).toEqual({ projects: 2, chats: 1 });
  });

  it("forgets an item the listing no longer has, such as a deleted chat", () => {
    expect(sidebarModel(folders(), [group("g", ["gone", "a"])], { now: NOW }).groups[0].items.map((f) => f.key)).toEqual(["a"]);
  });
});

describe("the parts", () => {
  it("names a group by its initials and draws it in a theme colour", () => {
    expect(initials("Anchor Inference")).toBe("AI");
    expect(initials("Work")).toBe("W");
    expect(initials("личное дело")).toBe("ЛД");
    expect(groupColor("orange")).toBe("var(--attention)");
    expect(groupColor("nonsense")).toBe("var(--accent)");
  });

  it("puts a dropped group before or after the one it was dropped on", () => {
    expect(reordered(["a", "b", "c"], "c", "a", "before")).toEqual(["c", "a", "b"]);
    expect(reordered(["a", "b", "c"], "a", "b", "after")).toEqual(["b", "a", "c"]);
  });

  it("moves an item into a group and undoes to where it was", async () => {
    const put = vi.spyOn(api, "put").mockResolvedValue({});
    const groups = [group("g", ["a", "b"], { name: "Work" }), group("h", [], { name: "Home" })];
    await placeInGroup("b", "h", { groups, position: 0 });
    expect(put).toHaveBeenLastCalledWith("/api/projects/b/group", { group_id: "h", position: 0 });
    const [words, opts] = toasts.calls.at(-1) as [string, { undo: () => void }];
    expect(words).toBe("Moved into Home");
    opts.undo();
    expect(put).toHaveBeenLastCalledWith("/api/projects/b/group", { group_id: "g", position: 1 });
  });
});

describe("the pinned block's order", () => {
  const pinned = [
    project("a", { pinned_at: "2026-10-01T00:00:00Z" }), project("b", { pinned_at: "2026-10-02T00:00:00Z" }),
    project("c", { pinned_at: "2026-10-03T00:00:00Z", pin_position: 1 }), project("d", { pinned_at: "2026-10-04T00:00:00Z" }),
  ];
  const pinnedSessions = ["a", "b", "c", "d"].map((id) => chat(`${id}1`, id));
  const groups = [group("g", ["d"], { pinned_at: "2026-10-05T00:00:00Z", pin_position: -1 })];

  it("sorts by the operator's places, then newest pin first, a group among the projects", () => {
    // The grouped project is in its group, not in the block; the listing and the column agree.
    expect(pinKeys({ projects: pinned, groups })).toEqual(["group:g", "b", "a", "c"]);
    const model = sidebarModel(arrange(pinnedSessions, pinned).folders, groups, { now: NOW });
    expect(model.pinned.map((e) => e.key)).toEqual(["group:g", "b", "a", "c"]);
  });

  it("moves a key up or down, and nowhere past either end", () => {
    expect(movedPin(["a", "b", "c"], "c", -1)).toEqual(["a", "c", "b"]);
    expect(movedPin(["a", "b", "c"], "a", 1)).toEqual(["b", "a", "c"]);
    expect(movedPin(["a", "b", "c"], "a", -1)).toBeNull();
    expect(movedPin(["a", "b", "c"], "x", 1)).toBeNull();
  });
});
