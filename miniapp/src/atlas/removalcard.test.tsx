// @vitest-environment jsdom
// The removal card: one card for a whole set, counted by kind in the operator's words; unticking a page keeps it
// and the counts follow; the suggested way is the primary button; one press sends the set with what was kept.

import { act } from "react";
import { createRoot, Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLang } from "../i18n";
import { RemovalCard } from "./RemovalCard";
import type { Removal } from "./types";

const calls = vi.hoisted(() => ({ post: [] as [string, unknown][] }));
vi.mock("../api", async (original) => {
  const real = await original<typeof import("../api")>();
  return {
    ...real,
    api: {
      ...real.api,
      post: vi.fn((path: string, body: unknown) => {
        calls.post.push([path, body]);
        return Promise.resolve({ id: "r1", status: "done", result: { action: "archive", pages: 2, raws: 0 } });
      }),
    },
  };
});

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const page = (slug: string, kind: string, role = "", mine = false) =>
  ({ slug, title: `Title ${slug}`, kind, role, level: role ? "day" : "", mine, sensitivity: "normal" as const, archived: false, when: "2026-10-06" });

const removal: Removal = {
  id: "r1", status: "pending", reason: "Ссылки на стримы больше не нужны", suggested: "archive", proposed_by: "assistant", session_id: "s1",
  created_at: "2026-12-01T10:00:00Z", expires_at: "2026-12-04T10:00:00Z", result: {},
  pages: [page("a", "link"), page("b", "link"), page("c", "thought", "", true), page("d", "episode", "episode")],
  raws: [{ id: "x", group: "image", size: 2 * 1024 * 1024, when: "2026-10-06", name: "shot.png" }, { id: "y", group: "link", size: 1024, when: "2026-10-06", name: "source.md" }],
  counts: { link: 2, thought: 1, episode: 1 }, raw_counts: { image: 1, link: 1 }, bytes: 2 * 1024 * 1024 + 1024, mine: 1,
  effects: { links: [{ slug: "z", title: "Проект", n: 2 }], links_total: 1, episodes: [{ slug: "w", title: "Неделя", n: 3 }], kept_sources: 2 },
};

describe("the removal card", () => {
  let host: HTMLDivElement;
  let root: Root;
  beforeEach(() => {
    setLang("ru");
    host = document.createElement("div");
    document.body.appendChild(host);
    root = createRoot(host);
    calls.post = [];
  });
  afterEach(() => {
    act(() => root.unmount());
    host.remove();
  });

  it("counts the set by kind and by source in one line each, with the reason and the pages he wrote", async () => {
    await act(async () => root.render(<RemovalCard removal={removal} toast={vi.fn()} />));
    expect(host.querySelector("[data-part=removal-head]")!.textContent).toBe("4 страницы · 2 исходника · 2.0 МБ");
    expect(host.querySelector("[data-part=removal-kinds]")!.textContent).toBe("2 ссылки, 1 эпизод, 1 мысль · 1 картинка, 1 ссылка");
    expect(host.textContent).toContain("Ссылки на стримы больше не нужны");
    expect(host.querySelector("[data-part=removal-mine]")!.textContent).toBe("1 из них вы написали сами");
    expect(host.querySelector("[data-part=removal-also]")!.textContent).toContain("1 оставшаяся страница ссылается сюда: Проект");
    const actions = [...host.querySelectorAll(".atlas-removal-actions button")].map((b) => b.getAttribute("data-action"));
    expect(actions).toEqual(["removal-cancel", "removal-delete", "removal-archive"]);
  });

  it("keeps what is unticked, counts the rest, and sends the set with one press", async () => {
    await act(async () => root.render(<RemovalCard removal={removal} toast={vi.fn()} />));
    await act(async () => (host.querySelector("[data-action=removal-list]") as HTMLButtonElement).click());
    const boxes = host.querySelectorAll<HTMLInputElement>("[data-slug=c] input");
    await act(async () => boxes[0].click());
    expect(host.querySelector("[data-part=removal-head]")!.textContent).toBe("3 страницы · 2 исходника · 2.0 МБ");
    expect(host.querySelector("[data-part=removal-mine]")).toBeNull();
    await act(async () => (host.querySelector("[data-action=removal-archive]") as HTMLButtonElement).click());
    expect(calls.post).toEqual([["/api/atlas/removals/r1/answer", { action: "archive", keep: ["c"], keep_raws: [] }]]);
    expect(host.querySelector("[data-state=archive]")!.textContent).toBe("Убрано в архив: 2 страницы. Вернуть можно из журнала.");
  });

  it("puts delete first when delete was suggested and says it cannot be undone", async () => {
    await act(async () => root.render(<RemovalCard removal={{ ...removal, suggested: "delete" }} toast={vi.fn()} />));
    const actions = [...host.querySelectorAll(".atlas-removal-actions button")].map((b) => b.getAttribute("data-action"));
    expect(actions).toEqual(["removal-cancel", "removal-archive", "removal-delete"]);
    expect(host.querySelector("[data-action=removal-archive]")!.textContent).toBe("Лучше в архив");
    expect(host.textContent).toContain("отменить нельзя");
  });
});
