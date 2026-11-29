// @vitest-environment jsdom
// The rules the Atlas screens draw by, answered without a browser: how a wikilink finds its page,
// where a fresh copy of a drop lands in the stream, what a raw item is, how the column words the
// Archivist's state, and how the tree groups three hundred pages.
import { describe, expect, it } from "vitest";
import { clusterColour, dropMoving, firstUrl, foldTitle, linkIndex, linkedSlugs, mergeDrop, rawKind, resolveWikilinks } from "./api";
import { isCaptureKey, snippetParts } from "./QuickCaptureModal";
import { diffLines, groupPages } from "./WikiView";
import { layoutOf, sinceOf } from "./EntityGallery";
import { bodyLines } from "./Timeline";
import type { Drop, NodeLite, NodeRow } from "./types";

const pages: NodeLite[] = [
  { slug: "tokyo-trip-2027", title: "Поездка в Токио весной 2027 года", kind: "event", sensitivity: "normal", aliases: ["Токио", "Япония 2027"] },
  { slug: "alex-k", title: "Алекс К.", kind: "person", sensitivity: "normal", aliases: ["Алекс"] },
  { slug: "ёлка", title: "Ёлка во дворе", kind: "thought", sensitivity: "normal", aliases: [] },
];

describe("wikilinks", () => {
  const index = linkIndex(pages);
  it("resolve by slug, then title, then alias, whatever the case and ё", () => {
    expect(index.get(foldTitle("alex-k"))?.slug).toBe("alex-k");
    expect(index.get(foldTitle("поездка в токио весной 2027 года"))?.slug).toBe("tokyo-trip-2027");
    expect(index.get(foldTitle("япония 2027"))?.slug).toBe("tokyo-trip-2027");
    expect(index.get(foldTitle("Елка во дворе"))?.slug).toBe("ёлка");
  });
  it("become app links with their label, and a missing page offers to be created", () => {
    const out = resolveWikilinks("Был с [[Алекс|Алексом]] в [[Токио]], см. [[Нет такой]].", index);
    expect(out).toContain("[Алексом](/app/atlas/memory/pages/alex-k)");
    expect(out).toContain("[Токио](/app/atlas/memory/pages/tokyo-trip-2027)");
    expect(out).toContain(`[Нет такой](/app/atlas/memory/pages?create=${encodeURIComponent("Нет такой")})`);
  });
  it("leave code alone, as the host's parser does", () => {
    expect(resolveWikilinks("`[[Алекс]]` и [[Алекс]]", index)).toBe("`[[Алекс]]` и [Алекс](/app/atlas/memory/pages/alex-k)");
  });
  it("are listed once per page they reach", () => {
    expect(linkedSlugs("[[Алекс]] [[alex-k]] [[Токио]] [[Нет]]", index)).toEqual(["alex-k", "tokyo-trip-2027"]);
  });
});

function drop(id: string, at: string, status: Drop["status"] = "done"): Drop {
  return { id, raw_id: null, author_input: "", status, step: "", trace: [], clarification: null, created_nodes: [], error: "", created_at: at, updated_at: at, raws: [], nodes: [] };
}

describe("the stream", () => {
  const list = [drop("c", "2026-11-28T12:00:00Z"), drop("b", "2026-11-28T11:00:00Z"), drop("a", "2026-11-28T10:00:00Z")];
  it("puts a fresh copy where its time says, without moving the rest", () => {
    expect(mergeDrop(list, { ...drop("b", "2026-11-28T11:00:00Z"), status: "failed" }).map((d) => `${d.id}:${d.status}`)).toEqual(["c:done", "b:failed", "a:done"]);
    expect(mergeDrop(list, drop("d", "2026-11-28T13:00:00Z")).map((d) => d.id)).toEqual(["d", "c", "b", "a"]);
  });
  it("keeps a filed drop filed when the send's older answer arrives after the event", () => {
    const filed = { ...drop("e", "2026-11-28T13:00:00Z"), updated_at: "2026-11-28T13:00:02Z" };
    const late = { ...drop("e", "2026-11-28T13:00:00Z", "queued"), updated_at: "2026-11-28T13:00:00Z" };
    expect(mergeDrop([filed, ...list], late).map((d) => `${d.id}:${d.status}`)[0]).toBe("e:done");
  });
  it("replaces the row drawn before the host answered", () => {
    const local = mergeDrop(list, drop("local-1", "2026-11-28T13:00:00Z", "queued"));
    expect(mergeDrop(local, drop("real", "2026-11-28T13:00:01Z", "queued"), "local-1").map((d) => d.id)).toEqual(["real", "c", "b", "a"]);
  });
  it("polls only a drop that is still moving", () => {
    expect(["queued", "processing", "done", "needs_clarification", "failed"].map((s) => dropMoving(s as Drop["status"]))).toEqual([true, true, false, false, false]);
  });
});

describe("raw items and links", () => {
  it("are told apart by type first, then by name", () => {
    expect(rawKind({ mime: "image/png", name: "x" })).toBe("image");
    expect(rawKind({ mime: "audio/ogg", name: "voice.ogg" })).toBe("audio");
    expect(rawKind({ mime: "", name: "Полис.PDF" })).toBe("pdf");
    expect(rawKind({ mime: "application/zip", name: "a.zip" })).toBe("file");
  });
  it("find the first address in what was typed, without the sentence's full stop", () => {
    expect(firstUrl("глянуть https://github.com/graphify-labs/graphify.")).toBe("https://github.com/graphify-labs/graphify");
    expect(firstUrl("без ссылки")).toBeNull();
  });
  it("draw a cluster in its own colour, or always the same one picked by its id", () => {
    expect(clusterColour({ id: "c1", color_token: "teal" })).toBe("var(--staff-teal)");
    expect(clusterColour({ id: "c1", color_token: "" })).toBe(clusterColour({ id: "c1", color_token: "neon" }));
    expect(clusterColour(null)).toBe("var(--fg-3)");
  });
});

describe("quick capture", () => {
  it("opens on Ctrl or ⌘ with Shift and Space, by the key's place", () => {
    expect(isCaptureKey({ code: "Space", key: " ", ctrlKey: true, metaKey: false, shiftKey: true, altKey: false })).toBe(true);
    expect(isCaptureKey({ code: "Space", key: " ", ctrlKey: false, metaKey: true, shiftKey: true, altKey: false })).toBe(true);
    expect(isCaptureKey({ code: "KeyK", key: "k", ctrlKey: true, metaKey: false, shiftKey: false, altKey: false })).toBe(false);
    expect(isCaptureKey({ code: "Space", key: " ", ctrlKey: true, metaKey: false, shiftKey: false, altKey: false })).toBe(false);
  });
  it("bolds the words the search matched", () => {
    expect(snippetParts("…поездка в [токио] весной…")).toEqual([{ text: "…поездка в ", hit: false }, { text: "токио", hit: true }, { text: " весной…", hit: false }]);
  });
});

describe("the wiki and the catalogue", () => {
  const row = (slug: string, kind: NodeRow["kind"], cluster: string | null): NodeRow => ({ id: slug, slug, kind, title: slug, summary: "", aliases: [], raw_refs: [], cluster_id: cluster, sensitivity: "normal", confidence: 1, version: 1, created_at: "", updated_at: "" });
  it("groups pages by cluster in the clusters' order, the loose ones last, and by kind in the kinds' order", () => {
    const clusters = [{ id: "b", name: "B", color_token: "", summary: "", node_count: 1, updated_at: "" }, { id: "a", name: "A", color_token: "", summary: "", node_count: 1, updated_at: "" }];
    const rows = [row("x", "person", "a"), row("y", "thought", "b"), row("z", "thought", null), row("w", "thought", "gone")];
    expect(groupPages(rows, "cluster", clusters).map((g) => `${g.id}:${g.pages.map((p) => p.slug).join("")}`)).toEqual(["b:y", "a:x", "none:zw"]);
    expect(groupPages(rows, "kind", clusters).map((g) => g.id)).toEqual(["thought", "person"]);
  });
  it("reads a unified diff as added, removed and context lines", () => {
    expect(diffLines("--- a\n+++ b\n@@ -1 +1 @@\n-old\n+new\n same").map((l) => l.kind)).toEqual(["hunk", "del", "add", "ctx"]);
  });
  it("draws pictures as a grid, people and projects as cards, the rest as rows", () => {
    expect([layoutOf("image"), layoutOf("person"), layoutOf("project"), layoutOf("quote")]).toEqual(["grid", "cards", "cards", "rows"]);
  });
  it("turns the date filter into a since", () => {
    const now = Date.parse("2026-11-28T00:00:00Z");
    expect(sinceOf("week", now)).toBe("2026-11-21T00:00:00.000Z");
    expect(sinceOf("all", now)).toBeNull();
  });
});

describe("an agent the Archivist handed work to", () => {
  it("names the hand-over on its first message instead of the bare origin", async () => {
    const { systemNote } = await import("../turns");
    const { t } = await import("../i18n");
    const note = systemNote({ role: "user", text: "Узнай сроки продления", origin: "atlas" });
    expect(note?.kind).toBe("atlas");
    expect(t("turn.note.atlas")).not.toContain("{");
  });
});

describe("an episode's pane", () => {
  it("draws the body's lines without the title and the lead its header already shows", () => {
    const body = "# Сентябрь\n\nСентябрь: ремонт кухни начался.\n\n> Марина: смету пришлю к пятнице\n\nКупили плитку";
    expect(bodyLines(body, { title: "Сентябрь", summary: "Сентябрь: ремонт кухни начался" })).toEqual(["> Марина: смету пришлю к пятнице", "Купили плитку"]);
  });
});
