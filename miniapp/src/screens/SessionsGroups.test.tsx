// @vitest-environment jsdom
// The sidebar's groups: a group's row and tree, its items drawn there alone and never again under
// "Projects" or "Chats", a pinned group in the pinned block, one group shown alone with the rest folded
// at the bottom, and the menus and keys that manage them.
import { act } from "react";
import { createRoot, Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ProjectFolder, SessionSummary, type SidebarGroup, api } from "../api";
import { setGroupFocus } from "../groups";
import { setLang } from "../i18n";
import { SessionsScreen } from "./Sessions";

const listing = vi.hoisted(() => ({ data: { sessions: [] as SessionSummary[], projects: [] as ProjectFolder[], groups: [] as SidebarGroup[] } }));
vi.mock("../store", () => ({ useQuery: () => ({ data: listing.data, loading: false }), invalidate: () => undefined }));
vi.mock("../projects", () => ({
  useProjects: () => ({ data: [] }),
  useEnvironments: () => ({ data: { local: "container", docker: false, host_bridge: true, available: [] } }),
  ProjectSettingsSheet: () => <div data-settings />,
  MoveSessionSheet: () => <div data-move />,
}));
vi.mock("../events", () => ({ useStreamUp: () => true }));
const newProject = vi.hoisted(() => ({ open: vi.fn() }));
vi.mock("../project/NewProject", () => ({ openNewProject: newProject.open }));
vi.mock("../imports/ImportExplorer", () => ({ openImport: vi.fn() }));

const NOW = new Date(2026, 9, 8, 12, 0, 0).getTime();
const ago = (hours: number) => new Date(NOW - hours * 3_600_000).toISOString();
function project(id: string, name: string, extra: Partial<ProjectFolder> = {}): ProjectFolder {
  return { id, name, created_at: "2026-01-01T00:00:00Z", settings: { snapshots: false }, folders: [{ id: `f-${id}`, path: `/projects/${id}`, label: "", env: "container", is_git: false, readonly: false, position: 0, managed: false, reachable: true, writable: true }], total: 1, members: 1, active: 0, loops: 0, last_message_at: ago(1), ...extra };
}
function chat(id: string, projectId: string, hours: number, extra: Partial<SessionSummary> = {}): SessionSummary {
  return { id, title: `Chat ${id}`, project_id: projectId, project: projectId, model: "Local model", status: "idle", created_at: ago(hours + 1), last_message_at: ago(hours), run_id: null, ...extra };
}
function group(id: string, name: string, items: string[], extra: Partial<SidebarGroup> = {}): SidebarGroup {
  return { id, name, color: "orange", pinned_at: "", position: 0, created_at: "2026-10-01T00:00:00Z", items, ...extra };
}

let host: HTMLDivElement;
let root: Root;
const onOpen = vi.fn();
const toast = vi.fn();
const onClearProject = vi.fn();

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"], now: NOW });
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  localStorage.clear();
  setGroupFocus("");
  setLang("en");
  listing.data = {
    projects: [
      project("site", "Site", { total: 2, members: 2, last_message_at: ago(0.2) }),
      project("oracle", "Oracle server", { last_message_at: ago(3) }),
      project("pentest", "Pentest", { last_message_at: ago(40) }),
      project("c1", "Bank statement", { settings: { snapshots: true, ephemeral: true } }),
      project("c2", "Meal plan", { settings: { snapshots: true, ephemeral: true }, last_message_at: ago(30) }),
    ],
    sessions: [
      chat("s1", "site", 0.2, { status: "waiting", title: "Landing page" }),
      chat("s2", "site", 5, { title: "Logo" }),
      chat("o1", "oracle", 3, { title: "Backups" }),
      chat("p1", "pentest", 40, { title: "Scan" }),
      chat("c1", "c1", 0.5, { title: "Bank statement" }),
      chat("c2", "c2", 30, { title: "Meal plan" }),
    ],
    groups: [group("gw", "Work", ["site", "oracle", "c1"])],
  };
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  onOpen.mockClear();
  onClearProject.mockClear();
});
afterEach(async () => { await act(async () => root.unmount()); host.remove(); vi.restoreAllMocks(); vi.useRealTimers(); });

async function render(current?: string, project = "") {
  await act(async () => root.render(<SessionsScreen onOpen={onOpen} toast={toast} current={current} project={project} projects={[]} onClearProject={onClearProject} />));
}
const groupRow = (id: string) => host.querySelector<HTMLElement>(`[data-group="${id}"] .sb-grow`)!;
const labels = () => Array.from(host.querySelectorAll(".sb-sec")).map((s) => s.firstElementChild?.textContent);
const key = (target: Element, init: KeyboardEventInit) => act(async () => { target.dispatchEvent(new KeyboardEvent("keydown", { bubbles: true, cancelable: true, ...init })); });
/** The commands of the menu opened last: an earlier one may still be closing. */
const menuItems = () => Array.from([...document.querySelectorAll(".menu[role='menu']")].at(-1)?.querySelectorAll<HTMLElement>('[role="menuitem"], [role="menuitemcheckbox"]') ?? []);

describe("the sidebar's groups", { timeout: 30_000 }, () => {
  it("draws a group between the pinned block and the projects, its items there alone", async () => {
    await render();
    expect(labels()).toEqual(["Groups", "Projects", "Chats"]);
    // Folded, the row says what it holds; nothing it holds is drawn again under Projects or Chats.
    expect(groupRow("gw").getAttribute("aria-expanded")).toBe("false");
    expect(groupRow("gw").querySelector(".sb-gbadge")?.textContent).toBe("W");
    expect(groupRow("gw").querySelector(".sb-word.waiting")?.textContent).toBe("needs you");
    expect(host.querySelectorAll('[data-project="site"]')).toHaveLength(0);
    expect(Array.from(host.querySelectorAll("[data-project]")).map((s) => (s as HTMLElement).dataset.project)).toEqual(["pentest"]);
    expect(Array.from(host.querySelectorAll(".sb-day [data-session]")).map((r) => (r as HTMLElement).dataset.session)).toEqual(["c2"]);
    // Open, the tree: the projects as they are drawn under Projects, the loose chat as its row.
    await act(async () => groupRow("gw").click());
    expect(groupRow("gw").getAttribute("aria-expanded")).toBe("true");
    expect(localStorage.getItem("daedalus.folder.group:gw")).toBe("1");
    const tree = host.querySelector('[data-group="gw"] .sb-gkids')!;
    expect(Array.from(tree.querySelectorAll("[data-gitem]")).map((r) => (r as HTMLElement).dataset.gitem)).toEqual(["site", "oracle", "c1"]);
    expect(tree.querySelector('[data-project="site"] .sb-prow')).not.toBeNull();
    expect(tree.querySelector('[data-session="c1"]')).not.toBeNull();
  });

  it("says what a folded group holds when nothing in it waits", async () => {
    listing.data.sessions = listing.data.sessions.map((s) => ({ ...s, status: "idle" }));
    await render();
    expect(groupRow("gw").querySelector(".sb-pcount")?.textContent).toBe("2 projects · 1 chat");
  });

  it("opens the group of the open chat by itself", async () => {
    await render("o1");
    expect(groupRow("gw").getAttribute("aria-expanded")).toBe("true");
    expect(localStorage.getItem("daedalus.folder.group:gw")).toBeNull();
  });

  it("puts a pinned group into the pinned block, by its pin's time among the pinned projects, with its tree", async () => {
    listing.data.groups = [group("gw", "Work", ["site", "oracle", "c1"], { pinned_at: "2026-10-05T00:00:00Z" }), group("gp", "Personal", ["c2"])];
    listing.data.projects = listing.data.projects.map((p) => (p.id === "pentest" ? { ...p, pinned_at: "2026-10-06T00:00:00Z" } : p));
    await render();
    expect(labels()).toEqual(["Pinned", "Groups", "Projects", "Chats"]);
    const block = host.querySelector("[data-pinned]")!;
    expect(Array.from(block.children).map((c) => (c as HTMLElement).dataset.pin)).toEqual(["pentest", "group:gw"]);
    await act(async () => groupRow("gw").click());
    expect(block.querySelector('[data-gitem="site"]')).not.toBeNull();
    // The unpinned group stays under Groups; nothing is left under Chats but its header.
    expect(host.querySelector('[data-group="gp"]')?.closest("[data-pinned]")).toBeNull();
    expect(host.querySelectorAll(".sb-day [data-session]")).toHaveLength(0);
  });

  it("shows one group alone with the rest folded at the bottom, and Esc or Show all brings everything back", async () => {
    await render();
    await act(async () => host.querySelector<HTMLButtonElement>('[data-group="gw"] .sb-geye')!.click());
    expect(localStorage.getItem("daedalus.side.group")).toBe("gw");
    const card = host.querySelector<HTMLElement>("[data-group-card]")!;
    expect(card.querySelector(".sb-gcard-name")?.textContent).toBe("Work");
    // Two projects with three chats between them, and the loose chat.
    expect(card.querySelector(".sb-gcard-foot .truncate")?.textContent).toBe("2 projects · 4 chats");
    const focus = host.querySelector("[data-focus]")!;
    expect(Array.from(focus.querySelectorAll("[data-gitem]")).map((r) => (r as HTMLElement).dataset.gitem)).toEqual(["site", "oracle", "c1"]);
    // The rest is there, folded: the words say what it is, and opening it lists it.
    const outside = host.querySelector<HTMLButtonElement>('[data-action="outside"]')!;
    expect(outside.textContent).toBe("Outside: 1 project, 1 chat");
    expect(outside.title).toBe("Hidden: 1 project, 1 chat outside the group");
    expect(outside.getAttribute("aria-expanded")).toBe("false");
    expect(host.querySelector('[data-project="pentest"]')).toBeNull();
    await act(async () => outside.click());
    expect(host.querySelector('[data-project="pentest"]')).not.toBeNull();
    expect(host.querySelector('[data-group="gw"]')).toBeNull();
    await key(host.querySelector(".sb-list")!, { key: "Escape" });
    expect(host.querySelector("[data-group-card]")).toBeNull();
    expect(localStorage.getItem("daedalus.side.group")).toBeNull();
    // Remembered like the lens, and lifted by Show all.
    setGroupFocus("gw");
    await render();
    await act(async () => host.querySelector<HTMLButtonElement>('[data-action="show-all"]')!.click());
    expect(host.querySelector("[data-group-card]")).toBeNull();
    expect(groupRow("gw")).not.toBeNull();
  });

  it("lifts a focus on a group that was ungrouped elsewhere, and gives way to a project lens", async () => {
    setGroupFocus("gone");
    await render();
    expect(host.querySelector("[data-group-card]")).toBeNull();
    expect(localStorage.getItem("daedalus.side.group")).toBeNull();
    setGroupFocus("gw");
    await render(undefined, "pentest");
    expect(localStorage.getItem("daedalus.side.group")).toBeNull();
  });

  it("offers the group's commands on its ⋯, and pins with P and renames with F2", async () => {
    const patch = vi.spyOn(api, "patch").mockResolvedValue({});
    await render();
    await act(async () => groupRow("gw").querySelector<HTMLButtonElement>('button[aria-haspopup="menu"]')!.click());
    expect(menuItems().map((b) => b.textContent)).toEqual(expect.arrayContaining(["Show only this group", "Pin", "New chat in group", "New project in group", "Rename", "Colour", "Ungroup"]));
    await act(async () => menuItems().find((b) => b.textContent === "New project in group")!.click());
    expect(newProject.open).toHaveBeenCalledWith("agents", expect.objectContaining({ onPicked: expect.any(Function) }));
    groupRow("gw").focus();
    await key(groupRow("gw"), { key: "p", code: "KeyP" });
    expect(patch).toHaveBeenLastCalledWith("/api/groups/gw", { pinned: true });
    await key(groupRow("gw"), { key: "F2" });
    const field = document.querySelector<HTMLInputElement>(".group-name input")!;
    expect(field.value).toBe("Work");
    await key(groupRow("gw"), { key: "Enter" });
  });

  it("toggles with Enter and walks into the tree with the right arrow", async () => {
    await render();
    groupRow("gw").focus();
    await key(groupRow("gw"), { key: "Enter" });
    expect(groupRow("gw").getAttribute("aria-expanded")).toBe("true");
    await key(groupRow("gw"), { key: "ArrowRight" });
    expect((document.activeElement as HTMLElement).closest("[data-gitem]")?.getAttribute("data-gitem")).toBe("site");
    await key(groupRow("gw"), { key: "ArrowLeft" });
    expect(groupRow("gw").getAttribute("aria-expanded")).toBe("false");
  });

  it("offers Move to group on a project's and a loose chat's menu, and no pin on what a group holds", async () => {
    await render();
    await act(async () => host.querySelector<HTMLButtonElement>('[data-project="pentest"] .sb-acts button[aria-haspopup="menu"]')!.click());
    expect(menuItems().map((b) => b.textContent)).toContain("Move to group");
    await act(async () => groupRow("gw").click());
    await act(async () => host.querySelector<HTMLButtonElement>('[data-gitem="site"] .sb-prow .sb-acts button[aria-haspopup="menu"]')!.click());
    expect(menuItems().map((b) => b.textContent)).not.toContain("Pin");
    expect(menuItems().map((b) => b.textContent)).toContain("Move to group");
    await act(async () => host.querySelector<HTMLButtonElement>('[data-session="c2"] .sb-acts button[aria-haspopup="menu"]')!.click());
    expect(menuItems().map((b) => b.textContent)).toContain("Move to group");
  });

  it("reorders the pinned block with Alt and an arrow on a row and from its menu, in the operator's order", async () => {
    const put = vi.spyOn(api, "put").mockResolvedValue({});
    listing.data.groups = [group("gw", "Work", ["site", "oracle", "c1"], { pinned_at: "2026-10-05T00:00:00Z", pin_position: 1 })];
    listing.data.projects = listing.data.projects.map((p) => (p.id === "pentest" ? { ...p, pinned_at: "2026-10-06T00:00:00Z", pin_position: 0 } : p.id === "c2" ? { ...p, pinned_at: "2026-10-01T00:00:00Z", pin_position: 2 } : p));
    await render();
    const block = host.querySelector("[data-pinned]")!;
    expect(Array.from(block.children).map((c) => (c as HTMLElement).dataset.pin)).toEqual(["pentest", "group:gw", "c2"]);
    groupRow("gw").focus();
    await key(groupRow("gw"), { key: "ArrowUp", altKey: true });
    expect(put).toHaveBeenLastCalledWith("/api/pins/order", { keys: ["group:gw", "pentest", "c2"] });
    // A pinned chat's menu has the same moves; the end it stands at is offered disabled.
    await act(async () => host.querySelector<HTMLButtonElement>('[data-session="c2"] .sb-acts button[aria-haspopup="menu"]')!.click());
    const down = menuItems().find((b) => b.textContent === "Move down")!;
    expect(down.getAttribute("aria-disabled") === "true" || down.hasAttribute("data-disabled")).toBe(true);
    await act(async () => menuItems().find((b) => b.textContent === "Move up")!.click());
    expect(put).toHaveBeenLastCalledWith("/api/pins/order", { keys: ["pentest", "c2", "group:gw"] });
  });
});
