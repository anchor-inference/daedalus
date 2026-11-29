import { describe, expect, it } from "vitest";
import { ForceSim, clusterAnchor, filterGraph, fitView, hitNode, labelsPerCluster, placeLabels, radiusOf, seedPositions, zoomAt, type GraphEdge, type SimNode } from "./graphlayout";
import { wordDiff } from "./lintmodel";
import { applyProgress, importProgress, phoneStage, skippedSummary, tgErrorKey, wizardStep, type TgJob, type TgLogin } from "./telegram";
import { atlasGroup, atlasStep, atlasToolDetail, ATLAS_TOOLS } from "./tools";
import type { GraphNode } from "./types";

function graph(count: number, edges: number): { nodes: GraphNode[]; edges: GraphEdge[] } {
  const kinds = ["thought", "concept", "person", "event"] as const;
  const nodes: GraphNode[] = Array.from({ length: count }, (_, i) => ({ slug: `n${i}`, title: `Страница номер ${i}`, kind: kinds[i % 4], cluster_id: i % 5 ? `c${i % 3}` : null, sensitivity: "normal", degree: 0, updated_at: "" }));
  const list: GraphEdge[] = [];
  for (let i = 0; i < edges; i++) {
    const a = (i * 7) % count;
    const b = (i * 13 + 1) % count;
    if (a !== b) list.push({ id: `e${i}`, from_slug: `n${a}`, to_slug: `n${b}`, relation: i % 10 === 0 ? "contradicts" : "supports", why: "потому что", confidence: 0.9 });
  }
  return { nodes, edges: list };
}

const none = { kinds: new Set<never>(), relations: new Set<never>(), clusters: new Set<string>(), contradictions: false };

describe("the graph's filters", () => {
  it("keeps everything when nothing is chosen, and only both-ends-kept edges otherwise", () => {
    const g = graph(40, 80);
    expect(filterGraph(g.nodes, g.edges, none).nodes).toHaveLength(40);
    const people = filterGraph(g.nodes, g.edges, { ...none, kinds: new Set(["person"]) as never });
    expect(people.nodes.every((n) => n.kind === "person")).toBe(true);
    const slugs = new Set(people.nodes.map((n) => n.slug));
    expect(people.edges.every((e) => slugs.has(e.from_slug) && slugs.has(e.to_slug))).toBe(true);
  });
  it("keeps nodes without a cluster under 'none'", () => {
    const g = graph(40, 0);
    expect(filterGraph(g.nodes, g.edges, { ...none, clusters: new Set(["none"]) }).nodes.every((n) => n.cluster_id === null)).toBe(true);
  });
  it("shows only contradictions and their ends in the contradictions mode", () => {
    const g = graph(60, 120);
    const c = filterGraph(g.nodes, g.edges, { ...none, contradictions: true });
    expect(c.edges.length).toBeGreaterThan(0);
    expect(c.edges.every((e) => e.relation === "contradicts")).toBe(true);
    const ends = new Set(c.edges.flatMap((e) => [e.from_slug, e.to_slug]));
    expect(c.nodes.map((n) => n.slug).sort()).toEqual([...ends].sort());
  });
});

describe("the force layout", () => {
  function sim(count: number, layout: "force" | "cluster" = "force") {
    const g = graph(count, count * 3);
    const anchors = [0, 1, 2, 3].map((i) => clusterAnchor(i, 4, 300));
    const nodes: SimNode[] = g.nodes.map((n, i) => ({ slug: n.slug, x: 0, y: 0, vx: 0, vy: 0, r: radiusOf(i % 9), group: i % 4, fixed: false }));
    seedPositions(nodes, anchors);
    const index = new Map(nodes.map((n, i) => [n.slug, i]));
    return new ForceSim(nodes, g.edges.map((e) => ({ s: index.get(e.from_slug)!, t: index.get(e.to_slug)! })), { layout, anchors });
  }
  it("cools down and settles, with every position a finite number", () => {
    const s = sim(300);
    let steps = 0;
    while (!s.settled && steps < 1000) {
      s.tick();
      steps += 1;
    }
    expect(s.settled).toBe(true);
    expect(s.nodes.every((n) => Number.isFinite(n.x) && Number.isFinite(n.y))).toBe(true);
  });
  it("takes a bounded slice per step at three thousand nodes", () => {
    const s = sim(3000);
    const begin = performance.now();
    for (let i = 0; i < 5; i++) s.tick();
    // A step is a few milliseconds on a desktop; the frame loop runs as many as fit in seven.
    expect((performance.now() - begin) / 5).toBeLessThan(200);
  });
  it("gathers a cluster around its anchor in the cluster layout", () => {
    const s = sim(200, "cluster");
    for (let i = 0; i < 400; i++) s.tick();
    const group0 = s.nodes.filter((n) => n.group === 0);
    const cx = group0.reduce((a, n) => a + n.x, 0) / group0.length;
    const cy = group0.reduce((a, n) => a + n.y, 0) / group0.length;
    const anchor = clusterAnchor(0, 4, 300);
    expect(Math.hypot(cx - anchor.x, cy - anchor.y)).toBeLessThan(200);
  });
  it("leaves a dragged node where it was put", () => {
    const s = sim(50);
    s.nodes[3].x = 999;
    s.nodes[3].fixed = true;
    for (let i = 0; i < 20; i++) s.tick();
    expect(s.nodes[3].x).toBe(999);
  });
  it("grows a node with its degree but within a bound", () => {
    expect(radiusOf(0)).toBeLessThan(radiusOf(10));
    expect(radiusOf(10000)).toBeLessThanOrEqual(18);
  });
});

describe("the view", () => {
  it("zooms around the pointer, keeping the point under it still", () => {
    const v = zoomAt({ x: 10, y: 20, k: 1 }, 100, 100, 2);
    expect((100 - v.x) / v.k).toBeCloseTo(90);
    expect((100 - v.y) / v.k).toBeCloseTo(80);
  });
  it("fits every node in the box", () => {
    const v = fitView([{ x: -100, y: -50 }, { x: 300, y: 250 }], 800, 600);
    for (const p of [{ x: -100, y: -50 }, { x: 300, y: 250 }]) {
      expect(p.x * v.k + v.x).toBeGreaterThanOrEqual(0);
      expect(p.y * v.k + v.y).toBeLessThanOrEqual(600);
    }
  });
  it("hits the nearest node within its radius", () => {
    const nodes: SimNode[] = [{ slug: "a", x: 0, y: 0, vx: 0, vy: 0, r: 5, group: 0, fixed: false }, { slug: "b", x: 8, y: 0, vx: 0, vy: 0, r: 5, group: 0, fixed: false }];
    expect(hitNode(nodes, 6, 0, 0)).toBe(1);
    expect(hitNode(nodes, 40, 40, 2)).toBe(-1);
  });
});

describe("the labels", () => {
  it("never places two overlapping labels and prefers the more important", () => {
    const placed = placeLabels([
      { index: 0, x: 0, y: 0, width: 100, height: 16, priority: 1 },
      { index: 1, x: 50, y: 4, width: 100, height: 16, priority: 9 },
      { index: 2, x: 300, y: 0, width: 80, height: 16, priority: 0 },
    ]);
    expect(placed).toEqual([1, 2]);
  });
  it("never writes a label over a node more important than its own", () => {
    const candidate = { index: 0, x: 0, y: 0, width: 100, height: 16, priority: 1 };
    expect(placeLabels([candidate], [{ index: 1, x: 50, y: 8, r: 6, priority: 9 }])).toEqual([]);
    expect(placeLabels([candidate], [{ index: 1, x: 50, y: 8, r: 6, priority: 0 }])).toEqual([0]);
    expect(placeLabels([candidate], [{ index: 0, x: 50, y: 8, r: 6, priority: 9 }])).toEqual([0]);
  });
  it("names a few hubs per cluster zoomed out and every node zoomed in", () => {
    expect(labelsPerCluster(0.3)).toBeLessThanOrEqual(3);
    expect(labelsPerCluster(3)).toBe(Infinity);
  });
});

describe("the Telegram sign-in", () => {
  const login = (state: TgLogin["state"]): TgLogin => ({ state, method: "phone", error: null, updated_at: "" });
  it("walks number, code, password, account", () => {
    expect(wizardStep({ logged_in: false }, login("idle"))).toBe("choose");
    expect(wizardStep({ logged_in: false }, login("qr_waiting"))).toBe("qr");
    expect(wizardStep({ logged_in: false }, login("code_sent"))).toBe("code");
    expect(wizardStep({ logged_in: false }, login("password_required"))).toBe("password");
    expect(wizardStep({ logged_in: false }, login("expired"))).toBe("failed");
    expect(wizardStep({ logged_in: true }, login("done"))).toBe("account");
    expect([phoneStage("choose"), phoneStage("code"), phoneStage("password")]).toEqual([1, 2, 3]);
  });
  it("names every error the host names and only those", () => {
    expect(tgErrorKey("code_invalid")).toBe("atlas.tg.err.code_invalid");
    expect(tgErrorKey("something_new")).toBeNull();
  });
});

describe("an import's progress", () => {
  const job: TgJob = { id: "j", chat_id: "saved", chat_title: "", source_kind: "tg_saved", status: "running", total_estimated: 4200, processed_count: 600, last_message_id: 0, flood_wait_seconds: 12, flood_wait_until: "2026-11-28T10:00:12Z", include_media: true, max_file_mb: 25, since_date: null, stats: { skipped_large: 2, skipped_service: 0, drops: 4 }, skipped: [], error: "", created_at: "", updated_at: "" };
  it("counts a flood wait down from its end", () => {
    const p = importProgress(job, Date.parse("2026-11-28T10:00:05Z"));
    expect(p.waitLeft).toBe(7);
    expect(p.fraction).toBeCloseTo(600 / 4200);
    expect(p.canPause && !p.canResume).toBe(true);
    expect(importProgress({ ...job, status: "paused" }, 0).canResume).toBe(true);
  });
  it("folds an event into its job and ignores another job's", () => {
    expect(applyProgress(job, { job_id: "j", processed_count: 700, flood_wait_seconds: 0 }).processed_count).toBe(700);
    expect(applyProgress(job, { job_id: "other", processed_count: 1 }).processed_count).toBe(600);
  });
  it("lists only the reasons something was skipped", () => {
    expect(skippedSummary(job.stats)).toEqual([{ reason: "large", n: 2 }]);
  });
});

describe("hygiene and the assistant's steps", () => {
  it("diffs two claims by words", () => {
    const parts = wordDiff("Поездка весной 2027", "Поездка осенью 2026");
    expect(parts[0]).toEqual({ text: "Поездка ", side: "same" });
    expect(parts.filter((p) => p.side === "a").map((p) => p.text.trim()).join(" ")).toContain("весной");
    expect(parts.filter((p) => p.side === "b").map((p) => p.text.trim()).join(" ")).toContain("осенью");
  });
  it("names every step in words and never the tool", () => {
    expect(ATLAS_TOOLS).toContain("MemoryLookup");
    for (const name of ATLAS_TOOLS) {
      const step = atlasStep(name, {}, false);
      expect(step.verb, name).not.toContain(name);
      expect(step.family, name).toMatch(/^atlas\.(find|read|write|link|act)$/);
    }
    expect(atlasToolDetail("GraphLink", { from_slug: "a", relation: "supports", to_slug: "b" })).toBe("a · b");
    expect(atlasToolDetail("Exec", { command: "ls" })).toBe("");
    expect(atlasGroup("atlas.find", 3, false)).not.toMatch(/Wiki|Search/);
  });
});
