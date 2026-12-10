// @vitest-environment jsdom
// An artifact a turn made is a card under the answer: the kind's icon, the title and version as the
// host has them now, and Open, which puts it beside the chat when there is a chat to put it beside.
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLang } from "../i18n";
import { prime } from "../store";
import { ArtifactCards } from "./ArtifactCard";

const detail = (id: string, type: string, version: number) => ({
  artifact: { id, type, title: "Checkout flow", session_id: "s1", project_id: null, version, created_at: "2026-12-10T10:00:00Z", updated_at: "2026-12-10T10:00:00Z", link: `/app/artifacts/${id}` },
  version: { n: version, author: "agent", label: null, created_at: "2026-12-10T10:00:00Z", files: [] },
});

describe("the artifact card", () => {
  let host: HTMLDivElement;
  let root: Root;
  beforeEach(() => {
    (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    setLang("en");
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ detail: "no such artifact" }), { status: 404, headers: { "Content-Type": "application/json" } })));
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
  });
  afterEach(async () => {
    await act(async () => root.unmount());
    host.remove();
    vi.unstubAllGlobals();
    setLang("en");
  });

  it("draws the artifact as the host has it, and Open puts it beside the chat", async () => {
    window.history.replaceState(null, "", "/app/agents/s1?panel=files");
    prime("/api/artifacts/dz4q8n", detail("dz4q8n", "design", 2));
    await act(async () => root.render(<ArtifactCards ids={["dz4q8n"]} />));
    const card = host.querySelector<HTMLElement>(".af-card")!;
    expect(card.dataset.artifact).toBe("dz4q8n");
    expect(card.querySelector(".artifact-name")?.textContent).toBe("Checkout flow");
    expect(card.querySelector(".artifact-meta")?.textContent).toBe("Design · Version 2");
    expect(card.querySelector(".ic-shapes")).not.toBeNull();
    expect(card.querySelector<HTMLAnchorElement>(".af-card-page")?.getAttribute("href")).toBe("/app/artifacts/dz4q8n");
    await act(async () => card.querySelector<HTMLButtonElement>(".af-card-open")!.click());
    expect(window.location.pathname + window.location.search).toBe("/app/agents/s1?panel=artifacts&artifact=dz4q8n");
  });

  it("goes to the artifact's page where there is no chat beside it, in the reader's language", async () => {
    setLang("ru");
    window.history.replaceState(null, "", "/app/orchestration");
    prime("/api/artifacts/pg7k2m", detail("pg7k2m", "page", 3));
    await act(async () => root.render(<ArtifactCards ids={["pg7k2m"]} />));
    expect(host.querySelector(".artifact-meta")?.textContent).toBe("Страница · Версия 3");
    expect(host.querySelector(".ic-globe")).not.toBeNull();
    await act(async () => host.querySelector<HTMLButtonElement>(".artifact-main")!.click());
    expect(window.location.pathname).toBe("/app/artifacts/pg7k2m");
  });

  it("says an artifact that is gone is gone, and offers nothing to open", async () => {
    await act(async () => root.render(<ArtifactCards ids={["gone1"]} />));
    await act(async () => new Promise((resolve) => setTimeout(resolve, 20)));
    expect(host.querySelector(".artifact-meta")?.textContent).toBe("No longer there");
    expect(host.querySelector<HTMLButtonElement>(".af-card-open")?.disabled).toBe(true);
  });

  it("draws nothing for a turn that touched no artifact", async () => {
    await act(async () => root.render(<ArtifactCards ids={[]} />));
    expect(host.innerHTML).toBe("");
  });
});
