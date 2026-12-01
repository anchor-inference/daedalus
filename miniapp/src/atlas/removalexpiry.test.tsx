// @vitest-environment jsdom
// A removal card says until when it waits, and one that ran out unanswered is a quiet line saying so, never a card
// that simply vanishes (which read as if the removal had been carried out).

import { act } from "react";
import { createRoot, Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLang } from "../i18n";
import { RemovalCard } from "./RemovalCard";
import type { Removal } from "./types";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const inThreeDays = new Date(Date.now() + 3 * 86400_000 - 60_000).toISOString();
const removal: Removal = {
  id: "r1", status: "pending", reason: "Ссылки на стримы", suggested: "archive", proposed_by: "assistant", session_id: "s1",
  created_at: new Date().toISOString(), expires_at: inThreeDays, result: {},
  pages: [{ slug: "a", title: "Стрим", kind: "link", role: "", level: "", mine: false, sensitivity: "normal", archived: false, when: "2026-10-06" }],
  raws: [], counts: { link: 1 }, raw_counts: {}, bytes: 0, mine: 0, effects: { links: [], links_total: 0, episodes: [], kept_sources: 0 },
};

describe("a removal's expiry", () => {
  let host: HTMLDivElement;
  let root: Root;
  beforeEach(() => {
    setLang("ru");
    host = document.createElement("div");
    document.body.appendChild(host);
    root = createRoot(host);
  });
  afterEach(() => {
    act(() => root.unmount());
    host.remove();
  });

  it("is said on the waiting card: until when, and that nothing goes without an answer", async () => {
    await act(async () => root.render(<RemovalCard removal={removal} toast={vi.fn()} />));
    const line = host.querySelector("[data-part=removal-expires]")!.textContent!;
    expect(line).toMatch(/^Ждёт ответа до .+, \d\d:\d\d; /);
    expect(line).toContain("без ответа ничего не убирается");
  });

  it("leaves the line «Предложение истекло» once it ran out", async () => {
    await act(async () => root.render(<RemovalCard removal={{ ...removal, status: "expired", pages: [] }} toast={vi.fn()} />));
    const done = host.querySelector("[data-removal][data-state=expired]")!;
    expect(done.textContent).toBe("Предложение истекло — ничего не убрано.");
    expect(host.querySelector("[data-part=removal-expires]")).toBeNull();
  });
});
