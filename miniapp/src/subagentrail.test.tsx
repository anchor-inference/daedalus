// @vitest-environment jsdom
// The list of helpers beside an open helper opens only from its button. It used to open by itself once
// the panel was dragged past the room for it, taking a column from the conversation being read.

import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { SubagentView } from "./api";
import { setLang } from "./i18n";
import { SUBAGENT_RAIL_ROOM, SubagentsTab } from "./subagents";

const HELPERS = ["h1", "h2", "h3"].map((id) => ({
  session_id: id, name: `helper ${id}`, title: id, brief: id, status: "idle", running: false, parked: null,
}) as unknown as SubagentView);

vi.mock("./api", async (original) => ({
  ...(await original<typeof import("./api")>()),
  api: { get: async () => ({ subagents: HELPERS }), post: async () => ({ ok: true }) },
}));
vi.mock("./events", async (original) => ({
  ...(await original<typeof import("./events")>()),
  useEvent: () => {},
  useStreamUp: () => true,
}));

// The panel's width, as the resize observer reports it to the open helper's view.
let width = 400;
const watchers: ((entries: { contentRect: { width: number } }[]) => void)[] = [];
class FakeResizeObserver {
  constructor(private report: (entries: { contentRect: { width: number } }[]) => void) { watchers.push(report); }
  observe() {}
  unobserve() {}
  disconnect() {}
}

let host: HTMLDivElement;
let root: Root;

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  setLang("en");
  vi.stubGlobal("ResizeObserver", FakeResizeObserver);
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(() => ({ width, height: 600, top: 0, left: 0, right: width, bottom: 600, x: 0, y: 0, toJSON: () => ({}) }) as DOMRect);
  width = 400;
  watchers.length = 0;
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

async function resize(to: number) {
  width = to;
  await act(async () => { for (const report of watchers) report([{ contentRect: { width: to } }]); });
}

async function draw() {
  await act(async () => {
    root.render(<SubagentsTab leaderId="lead" selected="h1" onSelect={() => {}} onOpenFull={() => {}} chat={(id) => <div className="chat-stub">{id}</div>} toast={() => {}} />);
  });
  await act(async () => { await Promise.resolve(); });
}

const rail = () => host.querySelector(".subagent-rail");
const toggle = () => host.querySelector<HTMLButtonElement>(".subagent-rail-toggle")!;

it("stays closed while the panel is widened past the room for it, and narrowed again", async () => {
  await draw();
  expect(toggle()).not.toBeNull();
  expect(rail()).toBeNull();
  await resize(SUBAGENT_RAIL_ROOM + 300);
  expect(host.querySelector(".subagent-open")?.classList.contains("roomy")).toBe(true);
  expect(rail()).toBeNull();
  await resize(SUBAGENT_RAIL_ROOM - 100);
  expect(rail()).toBeNull();
  await resize(SUBAGENT_RAIL_ROOM + 500);
  expect(rail()).toBeNull();
});

it("is closed on first open even in a panel wide enough for it", async () => {
  width = SUBAGENT_RAIL_ROOM + 300;
  await draw();
  expect(host.querySelector(".subagent-open")?.classList.contains("roomy")).toBe(true);
  expect(rail()).toBeNull();
});

it("opens from its button and stays open as the panel widens", async () => {
  await draw();
  await act(async () => toggle().click());
  expect(rail()?.classList.contains("over")).toBe(true);
  await resize(SUBAGENT_RAIL_ROOM + 300);
  expect(rail()?.classList.contains("docked")).toBe(true);
  await act(async () => toggle().click());
  expect(rail()).toBeNull();
});

it("closes rather than covering the conversation when a docked list's panel is narrowed", async () => {
  width = SUBAGENT_RAIL_ROOM + 300;
  await draw();
  await act(async () => toggle().click());
  expect(rail()?.classList.contains("docked")).toBe(true);
  await resize(SUBAGENT_RAIL_ROOM - 100);
  expect(rail()).toBeNull();
});
