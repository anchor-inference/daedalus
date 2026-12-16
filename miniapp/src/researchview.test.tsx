// @vitest-environment jsdom
// The research card and its detailed view after a run stops and works again: a run still waiting for a slot
// cannot be extended, and the refused draft of the earlier stop does not outlive it.

import { act } from "react";
import { createRoot, Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLang, t } from "./i18n";
import { Research, ResearchPanel, type Run } from "./research";
import { chatTitle } from "./researchbar";

const calls = vi.hoisted(() => ({ monitor: undefined as unknown, fail: false }));
vi.mock("./api", async (original) => {
  const real = await original<typeof import("./api")>();
  return {
    ...real,
    api: {
      ...real.api,
      get: vi.fn(() => calls.fail ? Promise.reject(new real.ApiError(500, "down")) : Promise.resolve(calls.monitor)),
      post: vi.fn(() => Promise.resolve({})),
    },
  };
});

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const run = (over: Partial<Run> = {}): Run => ({
  id: "r".repeat(32), started_at: "2026-12-16T10:00:00+00:00", topic: "Libraries", status: "running", stage: "collecting", reason: "",
  limits: { seconds: 3600 }, used: { seconds: 60, total_tokens: 10, total_usd: 0.1 }, accounting: 1, source_count: 0,
  tasks: [{ question: "Q", status: "running", returned: false }], ...over,
});
const monitor = { model: "m", active: {}, events: [], tasks: [], sources: [], claims_dropped: {},
  unaudited_draft: "UNAUDITED DRAFT. refused text", rejections: [{ by: "audit", revision: "Cite it", issues: [], length: 5 }] };

describe("research views", () => {
  let host: HTMLDivElement;
  let root: Root;
  beforeEach(() => {
    setLang("en");
    host = document.createElement("div");
    document.body.appendChild(host);
    root = createRoot(host);
    calls.monitor = monitor;
    calls.fail = false;
  });
  afterEach(() => {
    act(() => root.unmount());
    host.remove();
  });

  const card = (value: Run) => ({ run: value, loadError: "", path: "/api/sessions/s/research", reload: () => {} });
  const flush = () => act(async () => { await Promise.resolve(); });

  it("offers extending a working run but not one still waiting for a slot", () => {
    act(() => root.render(<Research state={card(run())} onOpen={() => {}} />));
    expect(host.querySelector("button[aria-expanded]")).not.toBeNull();
    act(() => root.render(<Research state={card(run({ stage: "queued" }))} onOpen={() => {}} />));
    expect(host.querySelector("button[aria-expanded]")).toBeNull();
    // Wrapping up a waiting run is still offered: the host marks it and the engine honours the mark on start.
    expect(host.querySelector(`button[aria-label="${t("research.finish")}"]`)).not.toBeNull();
  });

  it("draws the question through the chat's own message renderer when it is given one", () => {
    act(() => root.render(<Research state={card(run({ topic: "# Title\n\n**bold**" }))} onOpen={() => {}} topic={(text) => <b data-topic="">{text.length}</b>} />));
    expect(host.querySelector("[data-topic]")?.textContent).toBe("17");
  });

  it("names the chat after the question's first line without its marks", () => {
    expect(chatTitle("\n# Morphara · study A\n\n## Context\nlong")).toBe("Morphara · study A");
    expect(chatTitle("**" + "x".repeat(200) + "**")).toHaveLength(120);
  });

  it("drops the refused draft once the stopped run works again, even when the next read fails", async () => {
    const stopped = run({ status: "partial", stage: "finished", reason: "diminishing_returns" });
    act(() => root.render(<ResearchPanel session="s" run={stopped} open={() => {}} files={() => {}} />));
    await flush();
    expect(host.textContent).toContain("UNAUDITED DRAFT");
    calls.fail = true;
    act(() => root.render(<ResearchPanel session="s" run={run()} open={() => {}} files={() => {}} />));
    await flush();
    expect(host.textContent).not.toContain("UNAUDITED DRAFT");
    expect(host.textContent).not.toContain("Cite it");
  });

  it("does not show a refusal that a late monitor read from before the restart still carries", async () => {
    act(() => root.render(<ResearchPanel session="s" run={run()} open={() => {}} files={() => {}} />));
    await flush();
    expect(host.textContent).not.toContain("UNAUDITED DRAFT");
    expect(host.textContent).not.toContain(t("research.rejections"));
  });
});
