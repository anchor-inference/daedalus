// @vitest-environment jsdom
// The new-project dialog as the start screen opens it: the host and the container as places of their
// own, the project it makes handed back to start the chat in, and a folder another project already
// has offered as that project rather than made a second one.
import { act } from "react";
import { createRoot, Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLang } from "../i18n";

const environments = vi.hoisted(() => ({ data: { local: "container", available: ["container", "host"], host_bridge: true, docker: true, host_configured: true, workspaces_root: "/srv/workspaces", home: "/root" } as Record<string, unknown> }));
vi.mock("../store", () => ({ useQuery: () => ({ data: environments.data, loading: false }), useOffline: () => false, invalidate: () => undefined }));
vi.mock("../shell", () => ({ useMedia: () => true }));
const calls = vi.hoisted(() => ({ get: [] as string[], post: [] as { path: string; body: unknown }[] }));
vi.mock("../api", async (original) => {
  const real = await original<typeof import("../api")>();
  const listing = (env: string, path: string, here: Record<string, unknown> = {}) => ({
    env, path, parent: "/", home: "/home/someone", writable: true, is_git: true, crumbs: [{ name: path, path }], entries: [], truncated: false,
    roots: [], recent: [], favourites: [], here: { kind: "folder", project: null, ...here },
  });
  return {
    ...real,
    api: {
      get: vi.fn(async (path: string) => {
        calls.get.push(path);
        if (path.startsWith("/api/folders/check")) return { exists: false };
        if (path.startsWith("/api/folders?env=host&path=%2Fwork%2Fshared")) return listing("host", "/work/shared", { project: { id: "p-old", name: "Old" }, projects: [{ id: "p-old", name: "Old" }] });
        if (path.startsWith("/api/folders?env=host")) return listing("host", "/work/site");
        if (path.startsWith("/api/folders?env=container")) return listing("container", "/srv/workspaces");
        if (path === "/api/projects") return [];
        throw new Error(`unexpected ${path}`);
      }),
      post: vi.fn(async (path: string, body: unknown) => { calls.post.push({ path, body }); return { id: "p-new", name: (body as { name: string }).name, folders: [] }; }),
      put: vi.fn(),
    },
  };
});

import { NewProjectHost, openNewProject } from "./NewProject";

let host: HTMLDivElement;
let root: Root;
const flush = async () => { for (let i = 0; i < 5; i++) await act(async () => { await new Promise((r) => setTimeout(r, 0)); }); };
const button = (selector: string) => document.querySelector<HTMLButtonElement>(selector)!;
const byText = (text: string) => [...document.querySelectorAll<HTMLButtonElement>("button")].find((b) => b.textContent?.includes(text));

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  setLang("en");
  sessionStorage.clear();
  localStorage.clear();
  calls.get.length = 0;
  calls.post.length = 0;
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
});
afterEach(() => { act(() => root.unmount()); host.remove(); document.body.innerHTML = ""; });

async function open(onPicked: (id: string) => void, name?: string) {
  const created = vi.fn();
  await act(async () => root.render(<NewProjectHost mode="agents" toast={() => undefined} onCreated={created} />));
  await act(async () => openNewProject("agents", { name, onPicked }));
  await flush();
  return created;
}

describe("making a project to start a chat in", () => {
  it("offers a folder on the host as a place of its own, and hands the project made back", async () => {
    const picked = vi.fn();
    const created = await open(picked, "Site");
    expect((document.querySelector("#project-name") as HTMLInputElement).value).toBe("Site");
    // Three places, the host one of them: it was a switch inside "Existing folder" that opened on the container.
    expect([...document.querySelectorAll(".np-card")].map((c) => (c as HTMLElement).dataset.place)).toEqual(["new", "host", "container"]);
    await act(async () => button(".np-card[data-place='host']").click());
    await flush();
    expect(calls.get.some((path) => path.startsWith("/api/folders?env=host"))).toBe(true);
    // The card chose the side: the browser has no switch of its own to send it back to the container.
    expect(document.querySelector(".fb-seg")).toBeNull();
    expect(document.querySelector(".fb-foot[data-chosen='/work/site']")).not.toBeNull();
    await act(async () => button(".np-create").click());
    await flush();
    expect(calls.post).toEqual([{ path: "/api/projects", body: { name: "Site", snapshots: false, folders: [{ path: "/work/site", env: "host" }] } }]);
    expect(created).toHaveBeenCalledWith(expect.objectContaining({ id: "p-new" }));
    expect(picked).toHaveBeenCalledWith("p-new");
  });

  it("starts the chat in the project that has the folder already instead of making a second", async () => {
    localStorage.setItem("daedalus.folders.last.host", "/work/shared");
    const picked = vi.fn();
    await open(picked, "Shared");
    await act(async () => button(".np-card[data-place='host']").click());
    await flush();
    const use = byText("Start the chat in that project");
    expect(use).toBeTruthy();
    await act(async () => use!.click());
    expect(picked).toHaveBeenCalledWith("p-old");
    expect(calls.post).toEqual([]);
    expect(document.querySelector(".np-sheet")).toBeNull();
  });

  it("keeps one Existing folder card where the bot runs on the machine itself", async () => {
    environments.data = { ...environments.data, local: "host", docker: false, available: ["host"] };
    try {
      await open(() => undefined);
      expect([...document.querySelectorAll(".np-card")].map((c) => (c as HTMLElement).dataset.place)).toEqual(["new", "existing"]);
    } finally {
      environments.data = { ...environments.data, local: "container", docker: true, available: ["container", "host"] };
    }
  });
});
