// @vitest-environment jsdom
// The desktop sidebar's list: the pinned block, the projects and the chats apart by the project rule, a collapsed
// project that still shows what asks for the operator, the filters on the Chats label, the search, and the keyboard.
import { act, useState } from "react";
import { createRoot, Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ProjectFolder, SessionSummary, api } from "../api";
import { setLang } from "../i18n";
import { SessionsScreen } from "./Sessions";

const listing = vi.hoisted(() => ({ data: { sessions: [] as SessionSummary[], projects: [] as ProjectFolder[] } }));
vi.mock("../store", () => ({ useQuery: () => ({ data: listing.data, loading: false }), invalidate: () => undefined }));
const environments = vi.hoisted(() => ({ docker: true }));
vi.mock("../projects", () => ({
  useProjects: () => ({ data: [] }),
  useEnvironments: () => ({ data: { local: environments.docker ? "container" : "host", docker: environments.docker, host_bridge: true, available: [] } }),
  ProjectSettingsSheet: () => <div data-settings />,
  MoveSessionSheet: () => <div data-move />,
}));
vi.mock("../events", () => ({ useStreamUp: () => true }));
const newProject = vi.hoisted(() => ({ open: vi.fn() }));
vi.mock("../project/NewProject", () => ({ openNewProject: newProject.open }));
const importer = vi.hoisted(() => ({ open: vi.fn() }));
vi.mock("../imports/ImportExplorer", () => ({ openImport: importer.open }));
const dialogs = vi.hoisted(() => ({ confirm: vi.fn(async () => false) }));
vi.mock("../ui/dialogs", async (original) => ({ ...(await original<typeof import("../ui/dialogs")>()), confirmDialog: dialogs.confirm }));

// A fixed clock at local noon. The day groups are cut at local midnight, and the rows were placed at
// hours before the real now: between midnight and six in the morning "30 hours ago" is two days back
// and lands in "This week", and before half past midnight "half an hour ago" is yesterday. The test
// failed every night until it stopped reading the clock. Only `Date` is faked; the search's debounce
// still waits on a real timer.
const NOW = new Date(2026, 9, 8, 12, 0, 0).getTime();
const ago = (hours: number) => new Date(NOW - hours * 3_600_000).toISOString();
function project(id: string, name: string, extra: Partial<ProjectFolder> = {}): ProjectFolder {
  return { id, name, created_at: "2026-01-01T00:00:00Z", settings: { snapshots: false }, folders: [{ id: `f-${id}`, path: `/projects/${id}`, label: "", env: "container", is_git: false, readonly: false, position: 0, managed: false, reachable: true, writable: true }], total: 1, members: 1, active: 0, loops: 0, last_message_at: ago(1), ...extra };
}
function chat(id: string, projectId: string, hours: number, extra: Partial<SessionSummary> = {}): SessionSummary {
  return { id, title: `Chat ${id}`, project_id: projectId, project: projectId, model: "Local model", status: "idle", created_at: ago(hours + 1), last_message_at: ago(hours), run_id: null, ...extra };
}

let host: HTMLDivElement;
let root: Root;
const onOpen = vi.fn();
const toast = vi.fn();
const onProjects = vi.fn();

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"], now: NOW });
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  localStorage.clear();
  setLang("en");
  environments.docker = true;
  dialogs.confirm.mockClear();
  listing.data = {
    projects: [
      project("home", "Smart home", { total: 2, members: 2, last_message_at: ago(0.2) }),
      project("esp", "Firmware", { last_message_at: ago(40) }),
      project("voice", "Voice", { system: "voice", settings: { snapshots: false, system: "voice" } }),
      project("c1", "Bank statement", { settings: { snapshots: true, ephemeral: true } }),
      project("c2", "Docker build", { settings: { snapshots: true, ephemeral: true }, last_message_at: ago(30) }),
    ],
    sessions: [
      chat("h1", "home", 0.2, { status: "waiting", title: "Smart lock" }),
      chat("h2", "home", 5, { title: "Zigbee gateway" }),
      chat("e1", "esp", 40, { title: "Door sensor" }),
      chat("c1", "c1", 0.5, { title: "Bank statement", unread_result: true }),
      chat("c2", "c2", 30, { title: "Docker build", env: "host" }),
    ],
  };
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  onOpen.mockClear();
  onProjects.mockClear();
});
afterEach(async () => { await act(async () => root.unmount()); host.remove(); vi.restoreAllMocks(); vi.useRealTimers(); });

/** The list as the sidebar holds it: the search's open state is the sidebar's, opened from its head or with `/`. */
function Column({ current, search = false }: { current?: string; search?: boolean }) {
  const [open, setOpen] = useState(search);
  return <SessionsScreen onOpen={onOpen} toast={toast} current={current} onProjects={onProjects} searchOpen={open} onSearchOpen={setOpen} />;
}
async function render(current?: string, search = false) {
  await act(async () => root.render(<Column current={current} search={search} />));
}
const projectRow = (id: string) => host.querySelector<HTMLElement>(`[data-project="${id}"] .sb-prow`)!;
const rowsOf = (id: string) => Array.from(host.querySelectorAll<HTMLElement>(`[data-project="${id}"] [data-session]`)).map((r) => r.dataset.session);
const key = (target: Element, init: KeyboardEventInit) => act(async () => { target.dispatchEvent(new KeyboardEvent("keydown", { bubbles: true, cancelable: true, ...init })); });

// Each test draws the whole column in jsdom and opens menus on it: a fifth of a second on an idle
// machine, and a busy one stretches that past the default five seconds.
describe("the sidebar", { timeout: 30_000 }, () => {
  it("lists projects and chats apart by the project rule, and the chats by day", async () => {
    await render();
    const sections = Array.from(host.querySelectorAll(".sb-sec")).map((s) => s.firstElementChild?.textContent);
    expect(sections).toEqual(["Projects", "Chats"]);
    // A project made by hand is a project with one chat in it; Voice is one whatever it holds.
    expect(Array.from(host.querySelectorAll("[data-project]")).map((s) => (s as HTMLElement).dataset.project).sort()).toEqual(["esp", "home", "voice"]);
    expect(Array.from(host.querySelectorAll(".sb-day")).map((d) => [(d as HTMLElement).dataset.day, Array.from(d.querySelectorAll("[data-session]")).map((r) => (r as HTMLElement).dataset.session)]))
      .toEqual([["today", ["c1"]], ["yesterday", ["c2"]]]);
  });

  it("starts projects collapsed, keeps a waiting chat in sight under one, and opens on a click", async () => {
    await render();
    expect(projectRow("home").getAttribute("aria-expanded")).toBe("false");
    expect(rowsOf("home")).toEqual(["h1"]);
    // The folder says in a word that something in it asks, where it would otherwise say its count.
    expect(projectRow("home").querySelector(".sb-word.waiting")?.textContent).toBe("needs you");
    expect(projectRow("esp").querySelector(".sb-pcount")?.textContent).toBe("1");
    expect(rowsOf("esp")).toEqual([]);
    await act(async () => projectRow("home").click());
    expect(projectRow("home").getAttribute("aria-expanded")).toBe("true");
    expect(rowsOf("home")).toEqual(["h1", "h2"]);
    expect(localStorage.getItem("daedalus.folder.home")).toBe("1");
  });

  it("opens the project of the open chat without remembering it", async () => {
    await render("e1");
    expect(projectRow("esp").getAttribute("aria-expanded")).toBe("true");
    expect(host.querySelector('[data-session="e1"]')?.classList.contains("current")).toBe(true);
    expect(localStorage.getItem("daedalus.folder.esp")).toBeNull();
  });

  it("draws a chat in one line: a glyph in its slot, its state in a word or its time, the rest in its name", async () => {
    await render();
    const waiting = host.querySelector('[data-session="h1"]')!;
    expect(waiting.querySelector(".sb-word.waiting")?.textContent).toBe("needs you");
    // The word takes the time's place: a row says one thing at its right edge, and its state is a
    // dot in its slot as well, where the eye runs down the list.
    expect(waiting.querySelector(".sb-time")).toBeNull();
    expect(waiting.querySelector(".sb-gut .sb-pip.waiting")).not.toBeNull();
    // One of the two chats outside projects runs on the host, so the container is the rule and the
    // host one carries a lock in its slot; no pill is drawn on any row.
    const onHost = host.querySelector('[data-session="c2"]')!;
    expect(onHost.querySelector(".sb-gut.g-env-host")).not.toBeNull();
    expect(host.querySelector('[data-session="c1"] .sb-gut.g-env-container')).toBeNull();
    expect(host.querySelector(".term-env, .host-mark")).toBeNull();
    expect(onHost.querySelector(".sb-word")).toBeNull();
    expect(onHost.getAttribute("title")).toContain("Local model");
    expect(onHost.getAttribute("title")).toContain("On the host");
    expect(onHost.getAttribute("aria-label")).toContain("On the host");
    expect(onHost.querySelector(".sb-time")?.getAttribute("title")).toBeTruthy();
    const unread = host.querySelector('[data-session="c1"]')!;
    expect(unread.classList.contains("unread")).toBe(true);
    expect(unread.querySelector(".sb-gut .unread-dot")).not.toBeNull();
    // Natively every chat runs on the host, so nothing is marked. A fresh tree: a memoised row
    // hears of the environment from its query, which this fake does not publish.
    environments.docker = false;
    await act(async () => root.unmount());
    root = createRoot(host);
    await render();
    expect(host.querySelector(".g-env-host, .sb-env")).toBeNull();
    expect(host.querySelector('[data-session="c2"]')?.getAttribute("aria-label")).not.toContain("On the host");
  });

  it("says once, on the Chats label and a project's line, that their chats run on the host", async () => {
    listing.data.sessions = listing.data.sessions.map((s) => (s.id === "c1" || s.id === "h1" || s.id === "h2" ? { ...s, env: "host" as const } : s));
    await render();
    expect(host.querySelector(".sb-sec-chats .sb-env")?.getAttribute("data-env-rule")).toBe("all");
    expect(host.querySelector('[data-project="home"] .sb-prow .sb-env')?.getAttribute("aria-label")).toBe("Every chat here runs on the host");
    expect(projectRow("home").getAttribute("aria-label")).toContain("Every chat here runs on the host");
    expect(host.querySelector('[data-project="esp"] .sb-env')).toBeNull();
    // The rows themselves say nothing in their slots: the rule is their group's.
    expect(host.querySelector(".g-env-host, .g-env-container")).toBeNull();
    expect(host.querySelector('[data-session="c1"]')?.getAttribute("aria-label")).toContain("On the host");
  });

  it("leads to every project from the Projects label, and makes one with a named New project beside it", async () => {
    await render();
    await act(async () => host.querySelector<HTMLButtonElement>(".sb-sec-projects .sb-sec-link")!.click());
    expect(onProjects).toHaveBeenCalled();
    // Named, not a bare +: the operator could not find how to start work in a folder of his own.
    const make = host.querySelector<HTMLButtonElement>(".sb-sec-projects [data-action='new-project']")!;
    expect(make.textContent).toBe("New project");
    await act(async () => make.click());
    expect(newProject.open).toHaveBeenCalledWith("agents");
  });

  it("holds the filters in one menu on the Chats label, and says on the label which is on", async () => {
    await render();
    expect(host.querySelector(".sb-sec-filter")).toBeNull();
    await act(async () => host.querySelector<HTMLButtonElement>(".sb-chats-menu")!.click());
    const items = Array.from(document.querySelectorAll<HTMLButtonElement>('[role="menuitemcheckbox"]'));
    expect(items.map((b) => b.querySelector(".menu-row-t, span")?.textContent ?? b.textContent)).toEqual(expect.arrayContaining(["Every kind", "Waiting", "Working", "Loops", "Archive"]));
    await act(async () => items.find((b) => (b.textContent ?? "").startsWith("Waiting"))!.click());
    expect(host.querySelector(".sb-sec-filter")?.textContent).toBe("Waiting");
  });

  it("says in words when a project lens narrows the column, and lifts it in one click or with Escape", async () => {
    // The operator once read a column narrowed to one project as every other chat being gone: the
    // lens was a grey chip naming the project, with nothing to say the list was filtered.
    const onClearProject = vi.fn();
    const home = listing.data.projects[0];
    await act(async () => root.render(<SessionsScreen onOpen={onOpen} toast={toast} onProjects={onProjects} project="home" projects={[home as never]} onClearProject={onClearProject} searchOpen onSearchOpen={() => undefined} />));
    const strip = host.querySelector<HTMLElement>(".sb-lens")!;
    expect(strip.textContent).toContain("2 chats in Smart home");
    expect(strip.textContent).toContain("Show all");
    expect(rowsOf("esp")).toEqual([]);
    await act(async () => strip.querySelector<HTMLButtonElement>(".sb-lens-clear")!.click());
    expect(onClearProject).toHaveBeenCalledTimes(1);
    await key(projectRow("home"), { key: "Escape" });
    expect(onClearProject).toHaveBeenCalledTimes(2);
    // The search keeps its own Escape.
    await key(host.querySelector("input[type=search]")!, { key: "Escape" });
    expect(onClearProject).toHaveBeenCalledTimes(2);
  });

  it("draws no lens strip while every project is listed", async () => {
    await render();
    expect(host.querySelector(".sb-lens")).toBeNull();
  });

  it("is driven from the keyboard: slash, arrows, F2 and Delete", async () => {
    await render();
    await key(document.body, { key: "/" });
    expect(document.activeElement).toBe(host.querySelector(".sb-search input"));
    await key(document.activeElement!, { key: "ArrowDown" });
    expect(document.activeElement).toBe(projectRow("home"));
    await key(projectRow("home"), { key: "ArrowRight" });
    expect(projectRow("home").getAttribute("aria-expanded")).toBe("true");
    await key(projectRow("home"), { key: "ArrowRight" });
    expect((document.activeElement as HTMLElement).dataset.session).toBe("h1");
    await key(document.activeElement!, { key: "ArrowDown" });
    expect((document.activeElement as HTMLElement).dataset.session).toBe("h2");
    await key(document.activeElement!, { key: "ArrowLeft" });
    expect(document.activeElement).toBe(projectRow("home"));
    await key(projectRow("home"), { key: "ArrowLeft" });
    expect(projectRow("home").getAttribute("aria-expanded")).toBe("false");
    const row = host.querySelector<HTMLElement>('[data-session="c1"]')!;
    row.focus();
    await key(row, { key: "Enter" });
    expect(onOpen).toHaveBeenCalledWith("c1");
    await key(row, { key: "Delete" });
    expect(dialogs.confirm).toHaveBeenCalled();
    await key(row, { key: "F2" });
    expect(document.querySelector<HTMLInputElement>('input[aria-label="Rename"]')?.value).toBe("Bank statement");
  });

  it("puts the phone sheet's commands in the row menu, Delete last", async () => {
    await render();
    await act(async () => host.querySelector<HTMLButtonElement>('[data-session="c1"] .sb-acts button[aria-haspopup="menu"]')!.click());
    const words = Array.from(document.querySelectorAll('[role="menuitem"]')).map((b) => b.textContent ?? "");
    expect(words).toEqual(expect.arrayContaining(["Open beside", "Rename", "Move to a project…", "Archive", "Delete"]));
    expect(words[words.length - 1]).toBe("Delete");
  });

  it("makes a chat a project from its row, and offers the way back only on a project with one chat", async () => {
    listing.data.projects = listing.data.projects.map((p) => (p.id === "c1" ? { ...p, entity_revision: 3 } : p));
    const post = vi.spyOn(api, "post").mockResolvedValue({ receipt_id: "r", entity_revision: 4 });
    await render();
    const menuOf = async (selector: string) => {
      await act(async () => host.querySelector<HTMLButtonElement>(`${selector} .sb-acts button[aria-haspopup="menu"]`)!.click());
      return Array.from(document.querySelectorAll<HTMLButtonElement>('[role="menuitem"]'));
    };
    const close = async () => { await act(async () => document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }))); };

    const chatItems = await menuOf('[data-session="c1"]');
    const make = chatItems.find((b) => b.textContent === "Make a project")!;
    expect(make).toBeTruthy();
    await act(async () => make.click());
    const name = document.querySelector<HTMLInputElement>("#make-project-name")!;
    expect(name.value).toBe("Bank statement");
    await act(async () => { Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(name, "Bank"); name.dispatchEvent(new Event("input", { bubbles: true })); });
    await act(async () => name.form!.requestSubmit());
    expect(post).toHaveBeenCalledWith("/api/projects/c1/as-project", expect.objectContaining({ name: "Bank", expected_entity_revision: 3 }));
    // The project it became is opened with the chat inside, selected.
    expect(onOpen).toHaveBeenCalledWith("c1");
    expect(localStorage.getItem("daedalus.folder.c1")).toBe("1");

    // One chat: the way back is there. Two: shown, disabled, and saying why. The installation's own: absent.
    const lone = (await menuOf('[data-project="esp"] .sb-prow')).find((b) => b.textContent === "Turn back into a chat")!;
    expect(lone.disabled).toBe(false);
    await act(async () => lone.click());
    expect(post).toHaveBeenCalledWith("/api/projects/esp/as-chat", expect.objectContaining({ client_operation_id: expect.any(String) }));
    const busy = (await menuOf('[data-project="home"] .sb-prow')).find((b) => b.textContent === "Turn back into a chat")!;
    // Base UI keeps a disabled command focusable, so a reader can reach it and hear why it is off.
    expect(busy.getAttribute("aria-disabled")).toBe("true");
    expect(busy.title).toBe("Only with one chat in it");
    await close();
    const voice = await menuOf('[data-project="voice"] .sb-prow');
    expect(voice.some((b) => b.textContent === "Turn back into a chat")).toBe(false);
    await close();
    // A chat inside a project is moved, not made a project.
    await act(async () => projectRow("home").click());
    expect((await menuOf('[data-session="h2"]')).some((b) => b.textContent === "Make a project")).toBe(false);
  });

  it("lists no subagents in a chat's menu: the row's slot folds them out instead", async () => {
    listing.data.sessions = [...listing.data.sessions,
      chat("k1", "c2", 30, { title: "[sub] lint", metadata: { subagent_of: "c2", subagent_name: "lint" } }),
      chat("k2", "c2", 30, { title: "[sub] build", metadata: { subagent_of: "c2", subagent_name: "build" } })];
    await render();
    await act(async () => host.querySelector<HTMLButtonElement>('[data-session="c2"] .sb-acts button[aria-haspopup="menu"]')!.click());
    const words = Array.from(document.querySelectorAll('[role="menuitem"]')).map((b) => b.textContent ?? "");
    expect(words.some((w) => w.includes("lint") || w.includes("build"))).toBe(false);
    const fold = host.querySelector<HTMLButtonElement>('[data-session="c2"] .sb-fold')!;
    expect(fold.getAttribute("aria-expanded")).toBe("false");
    expect(host.querySelector('[data-session="c2"]')?.getAttribute("aria-label")).toContain("2 subagents");
    await act(async () => fold.click());
    expect(Array.from(host.querySelectorAll(".sb-sub")).map((r) => (r as HTMLElement).dataset.subagent)).toEqual(["k1", "k2"]);
    await act(async () => host.querySelector<HTMLButtonElement>('[data-session="c2"] .sb-fold')!.click());
    expect(host.querySelectorAll(".sb-sub")).toHaveLength(0);
  });

  it("hangs a project's chats on its guide line, and a leader's subagents a step further in", async () => {
    // h1 leads two helpers; h2 follows it in the project, so the project's line runs on past the
    // helpers to h2, where it ends.
    listing.data.sessions = [...listing.data.sessions,
      chat("k1", "home", 0.3, { title: "[sub] lint", metadata: { subagent_of: "h1", subagent_name: "lint" } }),
      chat("k2", "home", 0.3, { title: "[sub] build", metadata: { subagent_of: "h1", subagent_name: "build" } })];
    localStorage.setItem("daedalus.folder.home", "1");
    await render();
    await act(async () => host.querySelector<HTMLButtonElement>('[data-session="h1"] .sb-fold')!.click());
    const section = host.querySelector('[data-project="home"]')!;
    expect(section.classList.contains("kids")).toBe(true);
    const lined = Array.from(section.querySelectorAll<HTMLElement>(".sb-kids > .sb-row")).map((r) => [r.dataset.session ?? r.dataset.subagent, r.className.split(/\s+/).filter((c) => ["nested", "tail", "through"].includes(c)).join(" ")]);
    expect(lined).toEqual([["h1", "nested"], ["k1", "nested through"], ["k2", "tail nested through"], ["h2", "nested tail"]]);
    // A loose chat stands outside every line.
    expect(host.querySelector('[data-session="c1"]')!.classList.contains("nested")).toBe(false);
  });

  it("lists what is pinned in a block above both sections, and not again below it", async () => {
    listing.data.projects = listing.data.projects.map((p) => p.id === "esp" ? { ...p, pinned_at: "2026-10-01T09:00:00Z" } : p.id === "c2" ? { ...p, pinned_at: "2026-10-02T09:00:00Z" } : p);
    await render();
    expect(Array.from(host.querySelectorAll(".sb-sec")).map((s) => s.firstElementChild?.textContent)).toEqual(["Pinned", "Projects", "Chats"]);
    const block = host.querySelector("[data-pinned]")!;
    // Newest pin first: the chat, then the project, which keeps its fold.
    expect(Array.from(block.querySelectorAll("[data-session], [data-project-head]")).map((r) => (r as HTMLElement).dataset.session ?? (r.closest("[data-project]") as HTMLElement).dataset.project)).toEqual(["c2", "esp"]);
    expect(host.querySelectorAll('[data-session="c2"]')).toHaveLength(1);
    expect(host.querySelectorAll('[data-project="esp"]')).toHaveLength(1);
    expect(block.querySelector('[data-project="esp"] .sb-prow')?.getAttribute("aria-expanded")).toBe("false");
    await act(async () => block.querySelector<HTMLElement>('[data-project="esp"] .sb-prow')!.click());
    expect(Array.from(block.querySelectorAll('[data-project="esp"] [data-session]')).map((r) => (r as HTMLElement).dataset.session)).toEqual(["e1"]);
    // Nothing pinned, no block.
    listing.data.projects = listing.data.projects.map((p) => ({ ...p, pinned_at: "" }));
    await render();
    expect(host.querySelector("[data-pinned]")).toBeNull();
  });

  it("pins and unpins from the row menu and with P, a chat by its scratch project", async () => {
    const put = vi.spyOn(api, "put").mockResolvedValue({ project_id: "c1", pinned_at: "2026-10-08T12:00:00Z" });
    listing.data.projects = listing.data.projects.map((p) => p.id === "c2" ? { ...p, pinned_at: "2026-10-02T09:00:00Z" } : p);
    await render();
    await act(async () => host.querySelector<HTMLButtonElement>('[data-session="c1"] .sb-acts button[aria-haspopup="menu"]')!.click());
    const pin = Array.from(document.querySelectorAll<HTMLButtonElement>('[role="menuitem"]')).find((b) => b.textContent === "Pin")!;
    expect(pin.title).toBe("P");
    await act(async () => pin.click());
    expect(put).toHaveBeenLastCalledWith("/api/projects/c1/pin", { pinned: true });
    const pinned = host.querySelector<HTMLElement>('[data-session="c2"]')!;
    pinned.focus();
    await key(pinned, { key: "p", code: "KeyP" });
    expect(put).toHaveBeenLastCalledWith("/api/projects/c2/pin", { pinned: false });
    // By the key's place, so a Russian layout's "з" pins too.
    await key(projectRow("esp"), { key: "з", code: "KeyP" });
    expect(put).toHaveBeenLastCalledWith("/api/projects/esp/pin", { pinned: true });
    // A chat inside a project is not pinned on its own: its project is.
    await act(async () => projectRow("home").click());
    await act(async () => host.querySelector<HTMLButtonElement>('[data-session="h2"] .sb-acts button[aria-haspopup="menu"]')!.click());
    expect(Array.from(document.querySelectorAll('[role="menuitem"]')).map((b) => b.textContent)).not.toContain("Pin");
  });

  it("searches after a pause and says when the search is exact only", async () => {
    const fetcher = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(JSON.stringify({ sessions: [{ ...chat("c1", "c1", 1), match: { snippet: "Grow tomatoes on the balcony", score: 1 } }], projects: listing.data.projects, semantic: false, reason: "off", partial: false, indexing: false })));
    // The pause is stepped over on a clock of its own: waited out, it was a third of a second of real
    // time that a busy machine stretched past the test's limit. Faked from here, before the field is typed in.
    vi.useFakeTimers({ toFake: ["Date", "setTimeout", "clearTimeout"], now: NOW });
    await render(undefined, true);
    expect(host.querySelector(".sb-chats-menu")).not.toBeNull();
    const input = host.querySelector('input[type="search"]') as HTMLInputElement;
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, "vegetables outside");
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await act(async () => { await vi.advanceTimersByTimeAsync(350); });
    expect(fetcher).toHaveBeenCalledWith(expect.stringContaining("/api/sessions/search?q=vegetables%20outside"), expect.anything());
    expect(host.textContent).toContain("Exact search only");
    expect(host.querySelector(".search-passage")?.textContent).toBe("Grow tomatoes on the balcony");
    // A search looks through every kind and state, so the filters' menu stands down while it runs.
    expect(host.querySelector(".sb-chats-menu")).toBeNull();
  });

  it("closes the search with Escape on an empty field, and forgets what it held", async () => {
    await render();
    expect(host.querySelector(".sb-search")).toBeNull();
    await key(document.body, { key: "/" });
    const input = host.querySelector<HTMLInputElement>(".sb-search input")!;
    expect(document.activeElement).toBe(input);
    await key(input, { key: "Escape" });
    expect(host.querySelector(".sb-search")).toBeNull();
  });
});
