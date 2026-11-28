// The graph of the wiki: every page a node coloured by its cluster and sized by its links, every link
// an edge that says why it exists. Drawn on a canvas, because three thousand SVG nodes make a page that
// stutters on every pan; laid out by the small force simulation in `graphlayout.ts`, a few milliseconds
// of it per frame, so the page keeps answering while the graph settles.
//
// A canvas says nothing to a screen reader, so what is on screen is also a list of buttons (the List
// toggle), and the inspector beside the canvas is ordinary markup: a node's kind, cluster, summary and
// links, or an edge's relation and its reason in full.

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "../api";
import { plural, t } from "../i18n";
import { Icon } from "../icons";
import { atlasPath, navigate } from "../router";
import { go, PageHeader, useMedia } from "../shell";
import { invalidate, useQuery } from "../store";
import { errorText } from "../ui";
import { Button, confirmDialog, EmptyState, IconButton, Segmented, Select, Sheet } from "../ui/primitives";
import { clusterColour, foldTitle, STATUS_KEY } from "./api";
import { ForceSim, clusterAnchor, filterGraph, fitView, hitEdge, hitNode, labelBudget, placeLabels, radiusOf, seedPositions, toWorld, zoomAt, type GraphEdge, type LabelCandidate, type SimLink, type SimNode, type View } from "./graphlayout";
import { KINDS, RELATIONS, type Cluster, type Edge, type GraphAnswer, type GraphNode, type Kind, type NodePreview, type NodeRow, type Relation } from "./types";

export const GRAPH_CAP = 3000;

/** The address of one read of the graph: the whole of it up to the cap, or a page's neighbourhood. */
export function graphKey(focus: string | null, depth: number): string {
  if (focus) return `/api/atlas/graph?mode=neighbourhood&focus=${encodeURIComponent(focus)}&depth=${depth}&limit=${GRAPH_CAP}`;
  return `/api/atlas/graph?mode=overview&limit=${GRAPH_CAP}`;
}

type Selection = { type: "node"; slug: string } | { type: "edge"; id: string } | null;

/** The colours of the canvas, read from the theme's tokens: a canvas cannot name a CSS variable. */
function readPalette(clusters: Cluster[]): { line: string; strong: string; fg: string; fg2: string; wash: string; accent: string; warn: string; font: string; clusters: Map<string, string>; none: string } {
  const style = getComputedStyle(document.documentElement);
  const token = (expr: string) => {
    const name = /var\((--[\w-]+)\)/.exec(expr)?.[1];
    return name ? style.getPropertyValue(name).trim() || "#888" : expr;
  };
  const map = new Map<string, string>();
  for (const c of clusters) map.set(c.id, token(clusterColour(c)));
  return {
    line: style.getPropertyValue("--line-strong").trim() || "#444",
    strong: style.getPropertyValue("--fg-3").trim() || "#888",
    fg: style.getPropertyValue("--fg").trim() || "#eee",
    fg2: style.getPropertyValue("--fg-2").trim() || "#aaa",
    wash: style.getPropertyValue("--wash").trim() || style.getPropertyValue("--bg").trim() || "#111",
    accent: style.getPropertyValue("--accent").trim() || "#a998ff",
    warn: style.getPropertyValue("--warn").trim() || "#f59e4c",
    font: getComputedStyle(document.body).fontFamily || "sans-serif",
    clusters: map,
    none: style.getPropertyValue("--fg-3").trim() || "#888",
  };
}

type Stage = {
  sim: ForceSim;
  nodes: GraphNode[];
  edges: GraphEdge[];
  index: Map<string, number>;
  neighbours: Set<number>[];
};

type CanvasProps = {
  nodes: GraphNode[];
  edges: GraphEdge[];
  clusters: Cluster[];
  layout: "force" | "cluster";
  selection: Selection;
  flyTo: { slug: string; at: number } | null;
  onSelect: (s: Selection) => void;
  onVisible: (slugs: string[]) => void;
  onLongTask?: (ms: number) => void;
};

/** The canvas itself: owns the simulation, the view and the pointer, and draws on every frame that
 *  has something new to show. React re-renders it only when the data, the layout or the selection
 *  change; a pan or a tick never goes through React. */
function GraphCanvas({ nodes, edges, clusters, layout, selection, flyTo, onSelect, onVisible }: CanvasProps) {
  const wrap = useRef<HTMLDivElement>(null);
  const canvas = useRef<HTMLCanvasElement>(null);
  const stage = useRef<Stage | null>(null);
  const view = useRef<View>({ x: 0, y: 0, k: 1 });
  const fitted = useRef(false);
  const dirty = useRef(true);
  const places = useRef(new Map<string, { x: number; y: number }>());
  const palette = useRef<ReturnType<typeof readPalette> | null>(null);
  const selectionRef = useRef<Selection>(selection);
  const hover = useRef(-1);
  const size = useRef({ width: 0, height: 0 });
  selectionRef.current = selection;
  const visibleRef = useRef(onVisible);
  visibleRef.current = onVisible;

  // A new answer or filter: a new simulation, every node that was already on screen kept where it was.
  useEffect(() => {
    const order = [...clusters].sort((a, b) => b.node_count - a.node_count).map((c) => c.id);
    const groupOf = new Map(order.map((id, i) => [id, i]));
    const groups = order.length + 1;
    const spread = Math.max(220, Math.sqrt(nodes.length) * 26);
    const anchors = Array.from({ length: groups }, (_, i) => clusterAnchor(i, groups, spread));
    const index = new Map<string, number>();
    const simNodes: SimNode[] = nodes.map((n, i) => {
      index.set(n.slug, i);
      return { slug: n.slug, x: 0, y: 0, vx: 0, vy: 0, r: radiusOf(n.degree), group: groupOf.get(n.cluster_id ?? "") ?? order.length, fixed: false };
    });
    seedPositions(simNodes, anchors);
    let known = 0;
    for (const n of simNodes) {
      const was = places.current.get(n.slug);
      if (was) {
        n.x = was.x;
        n.y = was.y;
        known += 1;
      }
    }
    const links: SimLink[] = [];
    const neighbours: Set<number>[] = simNodes.map(() => new Set());
    for (const e of edges) {
      const s = index.get(e.from_slug);
      const tt = index.get(e.to_slug);
      if (s === undefined || tt === undefined || s === tt) continue;
      links.push({ s, t: tt });
      neighbours[s].add(tt);
      neighbours[tt].add(s);
    }
    const sim = new ForceSim(simNodes, links, { layout, anchors });
    // Mostly the same nodes as before (a filter narrowed): a gentle settle, not a new explosion.
    if (known > simNodes.length * 0.8) sim.alpha = 0.3;
    stage.current = { sim, nodes, edges, index, neighbours };
    palette.current = readPalette(clusters);
    if (known < simNodes.length * 0.5) fitted.current = false;
    dirty.current = true;
  }, [nodes, edges, clusters, layout]);

  // The theme can change under the page: read the colours again when it does.
  useEffect(() => {
    const observer = new MutationObserver(() => {
      palette.current = readPalette(clusters);
      dirty.current = true;
    });
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ["class", "data-theme", "style"] });
    return () => observer.disconnect();
  }, [clusters]);

  useEffect(() => {
    dirty.current = true;
  }, [selection]);

  // Search flew somewhere: centre the node and zoom in enough to read its neighbours.
  useEffect(() => {
    if (!flyTo || !stage.current) return;
    const i = stage.current.index.get(flyTo.slug);
    if (i === undefined) return;
    const target = stage.current.sim.nodes[i];
    const from = { ...view.current };
    const k = Math.max(1.4, from.k);
    const to = { k, x: size.current.width / 2 - target.x * k, y: size.current.height / 2 - target.y * k };
    const start = performance.now();
    let frame = 0;
    const step = (now: number) => {
      const u = Math.min(1, (now - start) / 360);
      const e = 1 - (1 - u) ** 3;
      view.current = { k: from.k + (to.k - from.k) * e, x: from.x + (to.x - from.x) * e, y: from.y + (to.y - from.y) * e };
      dirty.current = true;
      if (u < 1) frame = requestAnimationFrame(step);
    };
    frame = requestAnimationFrame(step);
    fitted.current = true;
    return () => cancelAnimationFrame(frame);
  }, [flyTo]);

  // The size of the canvas follows its box; the backing store follows the screen's pixel ratio.
  useEffect(() => {
    const box = wrap.current;
    if (!box) return;
    const observer = new ResizeObserver(() => {
      const rect = box.getBoundingClientRect();
      size.current = { width: rect.width, height: rect.height };
      const c = canvas.current;
      if (c) {
        const ratio = window.devicePixelRatio || 1;
        c.width = Math.max(1, Math.round(rect.width * ratio));
        c.height = Math.max(1, Math.round(rect.height * ratio));
      }
      dirty.current = true;
    });
    observer.observe(box);
    return () => observer.disconnect();
  }, []);

  // The frame loop: a slice of simulation, then a draw when anything moved.
  useEffect(() => {
    let frame = 0;
    let lastVisible = 0;
    const loop = () => {
      frame = requestAnimationFrame(loop);
      const st = stage.current;
      const c = canvas.current;
      if (!st || !c) return;
      if (!st.sim.settled) {
        // A budget of a few milliseconds per frame: the reader's input is answered between slices.
        const begin = performance.now();
        let steps = 0;
        while (!st.sim.settled && performance.now() - begin < 7 && steps < 40) {
          st.sim.tick();
          steps += 1;
        }
        dirty.current = true;
        if (!fitted.current && size.current.width > 0) view.current = fitView(st.sim.nodes, size.current.width, size.current.height);
        if (st.sim.settled) {
          fitted.current = true;
          for (const n of st.sim.nodes) places.current.set(n.slug, { x: n.x, y: n.y });
        }
      }
      if (!dirty.current) return;
      dirty.current = false;
      draw(c, st, view.current, size.current, palette.current, selectionRef.current, hover.current, layout, clusters);
      const now = performance.now();
      if (now - lastVisible > 400) {
        lastVisible = now;
        visibleRef.current(onScreen(st, view.current, size.current));
      }
    };
    frame = requestAnimationFrame(loop);
    return () => cancelAnimationFrame(frame);
  }, [layout, clusters]);

  // Pointers: drag a node, pan the empty canvas, pinch with two fingers, click to inspect.
  const pointers = useRef(new Map<number, { x: number; y: number }>());
  const drag = useRef<{ node: number; moved: boolean; startX: number; startY: number; pinch: number } | null>(null);
  const local = (e: { clientX: number; clientY: number }) => {
    const rect = canvas.current!.getBoundingClientRect();
    return { x: e.clientX - rect.left, y: e.clientY - rect.top };
  };
  const down = (e: React.PointerEvent) => {
    const st = stage.current;
    if (!st) return;
    canvas.current!.setPointerCapture(e.pointerId);
    const p = local(e);
    pointers.current.set(e.pointerId, p);
    if (pointers.current.size === 2) {
      const [a, b] = [...pointers.current.values()];
      drag.current = { node: -1, moved: true, startX: p.x, startY: p.y, pinch: Math.hypot(a.x - b.x, a.y - b.y) };
      return;
    }
    const w = toWorld(view.current, p.x, p.y);
    const node = hitNode(st.sim.nodes, w.x, w.y, 4 / view.current.k);
    drag.current = { node, moved: false, startX: p.x, startY: p.y, pinch: 0 };
  };
  const move = (e: React.PointerEvent) => {
    const st = stage.current;
    if (!st) return;
    const p = local(e);
    const before = pointers.current.get(e.pointerId);
    if (before) pointers.current.set(e.pointerId, p);
    const d = drag.current;
    if (d && pointers.current.size === 2 && d.pinch > 0) {
      const [a, b] = [...pointers.current.values()];
      const dist = Math.hypot(a.x - b.x, a.y - b.y);
      view.current = zoomAt(view.current, (a.x + b.x) / 2, (a.y + b.y) / 2, dist / d.pinch);
      d.pinch = dist;
      dirty.current = true;
      return;
    }
    if (d && before) {
      if (!d.moved && Math.hypot(p.x - d.startX, p.y - d.startY) < 4) return;
      d.moved = true;
      if (d.node >= 0) {
        const w = toWorld(view.current, p.x, p.y);
        const n = st.sim.nodes[d.node];
        n.x = w.x;
        n.y = w.y;
        n.fixed = true;
        st.sim.reheat(0.12);
      } else {
        view.current = { ...view.current, x: view.current.x + p.x - before.x, y: view.current.y + p.y - before.y };
      }
      dirty.current = true;
      return;
    }
    // Hover: the node under the pointer and its links light up, and the cursor says it can be taken.
    const w = toWorld(view.current, p.x, p.y);
    const node = hitNode(st.sim.nodes, w.x, w.y, 4 / view.current.k);
    if (node !== hover.current) {
      hover.current = node;
      canvas.current!.style.cursor = node >= 0 ? "pointer" : "grab";
      dirty.current = true;
    }
  };
  const up = (e: React.PointerEvent) => {
    const st = stage.current;
    pointers.current.delete(e.pointerId);
    const d = drag.current;
    if (pointers.current.size > 0) return;
    drag.current = null;
    if (!st || !d) return;
    if (d.node >= 0) st.sim.nodes[d.node].fixed = false;
    if (d.moved) return;
    const p = local(e);
    const w = toWorld(view.current, p.x, p.y);
    if (d.node >= 0) {
      onSelect({ type: "node", slug: st.sim.nodes[d.node].slug });
      return;
    }
    const sim = st.sim;
    const edge = hitEdge(sim.nodes, sim.links, w.x, w.y, 5 / view.current.k);
    if (edge >= 0) {
      const link = sim.links[edge];
      const from = sim.nodes[link.s].slug;
      const to = sim.nodes[link.t].slug;
      const found = st.edges.find((x) => x.from_slug === from && x.to_slug === to) ?? st.edges.find((x) => x.from_slug === to && x.to_slug === from);
      if (found) onSelect({ type: "edge", id: found.id });
      return;
    }
    onSelect(null);
  };
  useEffect(() => {
    const c = canvas.current;
    if (!c) return;
    // Not React's onWheel: a passive listener cannot stop the page from scrolling under the zoom.
    const wheel = (e: WheelEvent) => {
      e.preventDefault();
      const p = local(e);
      view.current = zoomAt(view.current, p.x, p.y, Math.exp(-e.deltaY * (e.ctrlKey ? 0.01 : 0.0015)));
      dirty.current = true;
    };
    c.addEventListener("wheel", wheel, { passive: false });
    return () => c.removeEventListener("wheel", wheel);
  }, []);
  const zoomBy = (factor: number) => {
    view.current = zoomAt(view.current, size.current.width / 2, size.current.height / 2, factor);
    dirty.current = true;
  };
  const fit = () => {
    if (!stage.current) return;
    view.current = fitView(stage.current.sim.nodes, size.current.width, size.current.height);
    dirty.current = true;
  };
  return (
    <div className="atlas-graph-canvas" ref={wrap}>
      <canvas ref={canvas} role="img" aria-label={t("atlas.graph.canvasLabel", { nodes: nodes.length, edges: edges.length })}
        onPointerDown={down} onPointerMove={move} onPointerUp={up} onPointerCancel={up} data-nodes={nodes.length} data-edges={edges.length} />
      <div className="atlas-graph-zoom" role="group" aria-label={t("atlas.graph.zoom")}>
        <IconButton icon="plus" label={t("atlas.graph.zoomIn")} size={28} onClick={() => zoomBy(1.4)} />
        <IconButton icon="minus" label={t("atlas.graph.zoomOut")} size={28} onClick={() => zoomBy(1 / 1.4)} />
        <IconButton icon="expand" label={t("atlas.graph.fit")} size={28} onClick={fit} />
      </div>
    </div>
  );
}

/** The slugs inside the visible part of the canvas, the hubs first: what the list view offers. */
function onScreen(st: Stage, view: View, size: { width: number; height: number }): string[] {
  const out: { slug: string; degree: number }[] = [];
  for (let i = 0; i < st.sim.nodes.length; i++) {
    const n = st.sim.nodes[i];
    const x = n.x * view.k + view.x;
    const y = n.y * view.k + view.y;
    if (x >= 0 && y >= 0 && x <= size.width && y <= size.height) out.push({ slug: n.slug, degree: st.nodes[i].degree });
  }
  out.sort((a, b) => b.degree - a.degree);
  return out.slice(0, 400).map((x) => x.slug);
}

function draw(c: HTMLCanvasElement, st: Stage, view: View, size: { width: number; height: number }, pal: ReturnType<typeof readPalette> | null, selection: Selection, hover: number, layout: "force" | "cluster", clusters: Cluster[]): void {
  const ctx = c.getContext("2d");
  if (!ctx || !pal) return;
  const ratio = c.width / Math.max(1, size.width);
  ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  ctx.clearRect(0, 0, size.width, size.height);
  const nodes = st.sim.nodes;
  const sx = (x: number) => x * view.k + view.x;
  const sy = (y: number) => y * view.k + view.y;
  const chosen = selection?.type === "node" ? st.index.get(selection.slug) ?? -1 : -1;
  const chosenEdge = selection?.type === "edge" ? st.edges.find((e) => e.id === selection.id) : undefined;
  const lit = chosen >= 0 ? chosen : hover;
  const near = lit >= 0 ? st.neighbours[lit] : null;
  // Edges: faint when there are thousands, the contradictions always in the warning colour, the
  // chosen node's own links drawn last and bright.
  ctx.lineWidth = 1;
  ctx.globalAlpha = near ? 0.12 : st.edges.length > 1500 ? 0.22 : 0.38;
  ctx.strokeStyle = pal.line;
  ctx.beginPath();
  const contradictions: [number, number][] = [];
  const own: [number, number][] = [];
  for (const e of st.edges) {
    const a = st.index.get(e.from_slug);
    const b = st.index.get(e.to_slug);
    if (a === undefined || b === undefined) continue;
    if (e.relation === "contradicts") {
      contradictions.push([a, b]);
      continue;
    }
    if (lit >= 0 && (a === lit || b === lit)) {
      own.push([a, b]);
      continue;
    }
    ctx.moveTo(sx(nodes[a].x), sy(nodes[a].y));
    ctx.lineTo(sx(nodes[b].x), sy(nodes[b].y));
  }
  ctx.stroke();
  ctx.globalAlpha = 0.85;
  ctx.strokeStyle = pal.warn;
  ctx.lineWidth = 1.5;
  ctx.setLineDash([5, 4]);
  ctx.beginPath();
  for (const [a, b] of contradictions) {
    ctx.moveTo(sx(nodes[a].x), sy(nodes[a].y));
    ctx.lineTo(sx(nodes[b].x), sy(nodes[b].y));
  }
  ctx.stroke();
  ctx.setLineDash([]);
  ctx.globalAlpha = 0.9;
  ctx.strokeStyle = pal.accent;
  ctx.beginPath();
  for (const [a, b] of own) {
    ctx.moveTo(sx(nodes[a].x), sy(nodes[a].y));
    ctx.lineTo(sx(nodes[b].x), sy(nodes[b].y));
  }
  ctx.stroke();
  if (chosenEdge) {
    const a = st.index.get(chosenEdge.from_slug);
    const b = st.index.get(chosenEdge.to_slug);
    if (a !== undefined && b !== undefined) {
      ctx.globalAlpha = 1;
      ctx.lineWidth = 3;
      ctx.strokeStyle = chosenEdge.relation === "contradicts" ? pal.warn : pal.accent;
      ctx.beginPath();
      ctx.moveTo(sx(nodes[a].x), sy(nodes[a].y));
      ctx.lineTo(sx(nodes[b].x), sy(nodes[b].y));
      ctx.stroke();
    }
  }
  // Nodes.
  const margin = 20;
  for (let i = 0; i < nodes.length; i++) {
    const n = nodes[i];
    const x = sx(n.x);
    const y = sy(n.y);
    if (x < -margin || y < -margin || x > size.width + margin || y > size.height + margin) continue;
    const r = Math.max(1.5, n.r * Math.min(1.6, Math.max(0.45, view.k)));
    const dim = near && i !== lit && !near.has(i);
    ctx.globalAlpha = dim ? 0.25 : 1;
    ctx.fillStyle = pal.clusters.get(st.nodes[i].cluster_id ?? "") ?? pal.none;
    ctx.beginPath();
    ctx.arc(x, y, r, 0, Math.PI * 2);
    ctx.fill();
    if (i === chosen || i === hover) {
      ctx.globalAlpha = 1;
      ctx.lineWidth = 2;
      ctx.strokeStyle = pal.fg;
      ctx.beginPath();
      ctx.arc(x, y, r + 3, 0, Math.PI * 2);
      ctx.stroke();
    }
  }
  // Cluster names over their groups in the cluster layout, as a map names its regions.
  ctx.globalAlpha = 1;
  ctx.textBaseline = "middle";
  if (layout === "cluster" && clusters.length) {
    ctx.font = `600 12px ${pal.font}`;
    ctx.fillStyle = pal.fg2;
    ctx.textAlign = "center";
    const order = [...clusters].sort((a, b) => b.node_count - a.node_count);
    const sums = new Map<number, { x: number; y: number; top: number; n: number }>();
    for (const n of nodes) {
      const s = sums.get(n.group) ?? { x: 0, y: 0, top: Infinity, n: 0 };
      s.x += n.x;
      s.y += n.y;
      s.top = Math.min(s.top, n.y);
      s.n += 1;
      sums.set(n.group, s);
    }
    order.forEach((c, i) => {
      const s = sums.get(i);
      if (!s) return;
      ctx.fillText(c.name.toUpperCase(), sx(s.x / s.n), sy(s.top) - 14);
    });
  }
  // Labels: the hubs first, the chosen node and its neighbours before everyone, none overlapping.
  ctx.font = `12px ${pal.font}`;
  ctx.textAlign = "left";
  const budget = labelBudget(view.k, nodes.length);
  const order: number[] = [];
  for (let i = 0; i < nodes.length; i++) {
    const x = sx(nodes[i].x);
    const y = sy(nodes[i].y);
    if (x < 0 || y < 0 || x > size.width || y > size.height) continue;
    order.push(i);
  }
  const priority = (i: number) => (i === lit ? 1e9 : near?.has(i) ? 1e6 + st.nodes[i].degree : st.nodes[i].degree);
  order.sort((a, b) => priority(b) - priority(a));
  const candidates: LabelCandidate[] = [];
  for (const i of order.slice(0, Math.max(budget, near ? near.size + 1 : 0))) {
    const text = shortTitle(st.nodes[i].title);
    const width = ctx.measureText(text).width;
    const r = Math.max(1.5, nodes[i].r * Math.min(1.6, Math.max(0.45, view.k)));
    candidates.push({ index: i, x: sx(nodes[i].x) + r + 4, y: sy(nodes[i].y) - 8, width: width + 4, height: 16, priority: priority(i) });
  }
  const placed = placeLabels(candidates);
  for (const i of placed) {
    const r = Math.max(1.5, nodes[i].r * Math.min(1.6, Math.max(0.45, view.k)));
    const dim = near && i !== lit && !near.has(i);
    ctx.globalAlpha = dim ? 0.35 : 1;
    ctx.fillStyle = i === lit ? pal.fg : pal.fg2;
    ctx.fillText(shortTitle(st.nodes[i].title), sx(nodes[i].x) + r + 4, sy(nodes[i].y));
  }
  ctx.globalAlpha = 1;
}

/** A long Russian title cut at a word near forty characters: the full one is in the inspector. */
function shortTitle(title: string): string {
  if (title.length <= 42) return title;
  const cut = title.slice(0, 42);
  const space = cut.lastIndexOf(" ");
  return `${cut.slice(0, space > 24 ? space : 42)}…`;
}

type Filters = { kinds: Set<Kind>; relations: Set<Relation>; clusters: Set<string> };

function noFilters(): Filters {
  return { kinds: new Set(), relations: new Set(), clusters: new Set() };
}

function toggle<T>(set: Set<T>, value: T): Set<T> {
  const next = new Set(set);
  if (next.has(value)) next.delete(value);
  else next.add(value);
  return next;
}

function FilterPanel({ filters, setFilters, clusters, counts }: { filters: Filters; setFilters: (f: Filters) => void; clusters: Cluster[]; counts: { kinds: Map<string, number>; relations: Map<string, number> } }) {
  return (
    <div className="atlas-graph-filters" role="group" aria-label={t("atlas.graph.filters")}>
      <div className="atlas-graph-fgroup">
        <span className="atlas-graph-flabel">{t("atlas.field.kind")}</span>
        <div className="atlas-graph-fchips">
          {KINDS.map((k) => (
            <button key={k} type="button" className={`atlas-fchip ${filters.kinds.has(k) ? "on" : ""}`} aria-pressed={filters.kinds.has(k)} data-kind={k}
              onClick={() => setFilters({ ...filters, kinds: toggle(filters.kinds, k) })}>
              {t(`atlas.kind.${k}`)}<span className="num">{counts.kinds.get(k) ?? 0}</span>
            </button>
          ))}
        </div>
      </div>
      <div className="atlas-graph-fgroup">
        <span className="atlas-graph-flabel">{t("atlas.graph.relation")}</span>
        <div className="atlas-graph-fchips">
          {RELATIONS.map((r) => (
            <button key={r} type="button" className={`atlas-fchip ${filters.relations.has(r) ? "on" : ""}`} aria-pressed={filters.relations.has(r)} data-relation={r}
              onClick={() => setFilters({ ...filters, relations: toggle(filters.relations, r) })}>
              {t(`atlas.rel.${r}`)}<span className="num">{counts.relations.get(r) ?? 0}</span>
            </button>
          ))}
        </div>
      </div>
      <div className="atlas-graph-fgroup">
        <span className="atlas-graph-flabel">{t("atlas.field.cluster")}</span>
        <div className="atlas-graph-fchips">
          {clusters.map((c) => (
            <button key={c.id} type="button" className={`atlas-fchip ${filters.clusters.has(c.id) ? "on" : ""}`} aria-pressed={filters.clusters.has(c.id)} data-cluster={c.id}
              onClick={() => setFilters({ ...filters, clusters: toggle(filters.clusters, c.id) })}>
              <span className="atlas-swatch" style={{ background: clusterColour(c) }} aria-hidden />{c.name}
            </button>
          ))}
        </div>
      </div>
      {(filters.kinds.size > 0 || filters.relations.size > 0 || filters.clusters.size > 0) && (
        <Button size="sm" icon="close" onClick={() => setFilters(noFilters())} data-action="graph-clear">{t("atlas.graph.clear")}</Button>
      )}
    </div>
  );
}

/** A page picked by its title: search as you type over the wiki, the chosen page shown by its title. */
function PagePicker({ label, value, onChange, nodes }: { label: string; value: NodeRow | GraphNode | null; onChange: (n: { slug: string; title: string } | null) => void; nodes: GraphNode[] }) {
  const [text, setText] = useState("");
  const [found, setFound] = useState<{ slug: string; title: string }[]>([]);
  useEffect(() => {
    const words = foldTitle(text);
    if (!words) {
      setFound([]);
      return;
    }
    const local = nodes.filter((n) => foldTitle(n.title).includes(words)).slice(0, 8);
    setFound(local);
    if (local.length >= 8) return;
    const abort = new AbortController();
    const timer = window.setTimeout(() => {
      api.get<{ items: NodeRow[] }>(`/api/atlas/search?q=${encodeURIComponent(text)}&limit=8`)
        .then((r) => !abort.signal.aborted && setFound((was) => [...was, ...r.items.filter((x) => !was.some((w) => w.slug === x.slug))].slice(0, 8)))
        .catch(() => undefined);
    }, 120);
    return () => {
      abort.abort();
      window.clearTimeout(timer);
    };
  }, [text, nodes]);
  if (value) {
    return (
      <div className="atlas-picker-chosen">
        <span className="atlas-graph-flabel">{label}</span>
        <span className="atlas-picker-title">{value.title}</span>
        <IconButton icon="close" label={t("atlas.graph.change", { what: label })} size={28} onClick={() => onChange(null)} />
      </div>
    );
  }
  return (
    <label className="atlas-picker">
      <span className="atlas-graph-flabel">{label}</span>
      <input className="field" value={text} onChange={(e) => setText(e.target.value)} placeholder={t("atlas.graph.pickPage")} aria-label={label} />
      {found.length > 0 && (
        <span className="atlas-picker-list" role="listbox" aria-label={label}>
          {found.map((n) => (
            <button key={n.slug} type="button" role="option" aria-selected={false} className="atlas-picker-option" onClick={() => {
              onChange(n);
              setText("");
            }}>{n.title}</button>
          ))}
        </span>
      )}
    </label>
  );
}

function AddEdge({ from, nodes, onDone, onCancel, toast }: { from: GraphNode | null; nodes: GraphNode[]; onDone: (edge: Edge) => void; onCancel: () => void; toast: (text: string) => void }) {
  const [a, setA] = useState<{ slug: string; title: string } | null>(from);
  const [b, setB] = useState<{ slug: string; title: string } | null>(null);
  const [relation, setRelation] = useState<Relation>("supports");
  const [why, setWhy] = useState("");
  const [busy, setBusy] = useState(false);
  const ready = a && b && why.trim() && a.slug !== b.slug;
  const save = async () => {
    if (!a || !b) return;
    setBusy(true);
    try {
      const edge = await api.post<Edge>("/api/atlas/edges", { from_slug: a.slug, to_slug: b.slug, relation, why: why.trim() });
      invalidate("/api/atlas/graph");
      invalidate(STATUS_KEY);
      onDone(edge);
    } catch (e) {
      toast(errorText(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <form className="atlas-edge-form" onSubmit={(e) => {
      e.preventDefault();
      if (ready) void save();
    }} data-form="add-edge">
      <h2 className="atlas-insp-h">{t("atlas.graph.addEdge")}</h2>
      <PagePicker label={t("atlas.graph.from")} value={a as GraphNode | null} onChange={setA} nodes={nodes} />
      <PagePicker label={t("atlas.graph.to")} value={b as GraphNode | null} onChange={setB} nodes={nodes} />
      <label className="atlas-picker">
        <span className="atlas-graph-flabel">{t("atlas.graph.relation")}</span>
        <Select value={relation} onChange={(v) => setRelation(v as Relation)} label={t("atlas.graph.relation")} options={RELATIONS.map((r) => ({ id: r, label: t(`atlas.rel.${r}`) }))} />
      </label>
      <label className="atlas-picker">
        <span className="atlas-graph-flabel">{t("atlas.graph.why")}</span>
        <textarea className="field atlas-why-field" value={why} onChange={(e) => setWhy(e.target.value)} placeholder={t("atlas.graph.whyHint")} required aria-required />
      </label>
      {a && b && a.slug === b.slug && <div className="atlas-form-note">{t("atlas.graph.sameNode")}</div>}
      <div className="atlas-form-actions">
        <Button type="submit" variant="primary" disabled={!ready} busy={busy} data-action="edge-save">{t("atlas.graph.saveEdge")}</Button>
        <Button onClick={onCancel}>{t("common.cancel")}</Button>
      </div>
    </form>
  );
}

function NodeInspector({ node, edges, nodesBySlug, clusters, onSelect, onAdd }: { node: GraphNode; edges: GraphEdge[]; nodesBySlug: Map<string, GraphNode>; clusters: Cluster[]; onSelect: (s: Selection) => void; onAdd: () => void }) {
  const preview = useQuery<NodePreview>(`/api/atlas/nodes/${encodeURIComponent(node.slug)}/preview`, { staleMs: 60000 });
  const cluster = clusters.find((c) => c.id === node.cluster_id);
  const own = edges.filter((e) => e.from_slug === node.slug || e.to_slug === node.slug);
  const href = atlasPath("wiki", node.slug);
  const focus = atlasPath("graph", null, { focus: node.slug });
  return (
    <div className="atlas-insp-body" data-inspect="node" data-slug={node.slug}>
      <h2 className="atlas-insp-title">{node.title}</h2>
      <div className="atlas-insp-chips">
        <span className="atlas-kind-chip" data-kind={node.kind}>{t(`atlas.kind.${node.kind}`)}</span>
        {cluster && <span className="atlas-cluster-chip"><span className="atlas-swatch" style={{ background: clusterColour(cluster) }} aria-hidden />{cluster.name}</span>}
        {node.sensitivity === "sensitive" && <span className="atlas-sens sens-sensitive"><Icon name="lock" size={12} />{t("atlas.sens.sensitive")}</span>}
      </div>
      <p className="atlas-insp-text">{preview.data ? preview.data.summary || preview.data.excerpt : preview.error ? t("atlas.graph.noSummary") : t("common.loading")}</p>
      <div className="atlas-insp-actions">
        <a className="btn primary small" href={href} onClick={(e) => go(e, href)} data-action="open-page"><Icon name="book" size={14} />{t("atlas.graph.openPage")}</a>
        <a className="btn small" href={focus} onClick={(e) => go(e, focus)} data-action="focus"><Icon name="graph" size={14} />{t("atlas.graph.neighbourhood")}</a>
        <Button size="sm" icon="plus" onClick={onAdd} data-action="edge-add">{t("atlas.graph.addEdge")}</Button>
      </div>
      <div className="atlas-insp-sec">{t("atlas.graph.explained")}<span className="num">{own.length}</span></div>
      {own.length === 0 && <div className="atlas-side-note">{t("atlas.graph.noLinks")}</div>}
      <ul className="atlas-insp-edges">
        {own.slice(0, 60).map((e) => {
          const other = nodesBySlug.get(e.from_slug === node.slug ? e.to_slug : e.from_slug);
          const outgoing = e.from_slug === node.slug;
          return (
            <li key={e.id}>
              <button type="button" className="atlas-insp-edge" onClick={() => onSelect({ type: "edge", id: e.id })} data-edge={e.id}>
                <span className="atlas-insp-edge-head">
                  <span className={`atlas-rel rel-${e.relation}`}>{outgoing ? "→" : "←"} {t(`atlas.rel.${e.relation}`)}</span>
                  <b>{other?.title ?? (outgoing ? e.to_slug : e.from_slug)}</b>
                </span>
                <span className="atlas-insp-why">{e.why}</span>
              </button>
            </li>
          );
        })}
      </ul>
      {own.length > 60 && <div className="atlas-side-note">{t("atlas.graph.moreLinks", { n: own.length - 60 })}</div>}
    </div>
  );
}

function EdgeInspector({ edge, nodesBySlug, onSelect, onDeleted, toast }: { edge: GraphEdge; nodesBySlug: Map<string, GraphNode>; onSelect: (s: Selection) => void; onDeleted: () => void; toast: (text: string) => void }) {
  const from = nodesBySlug.get(edge.from_slug);
  const to = nodesBySlug.get(edge.to_slug);
  const remove = async () => {
    const yes = await confirmDialog({ title: t("atlas.graph.deleteTitle"), body: t("atlas.graph.deleteBody", { from: from?.title ?? edge.from_slug, to: to?.title ?? edge.to_slug }), action: t("atlas.graph.deleteEdge"), danger: true });
    if (!yes) return;
    try {
      await api.delete(`/api/atlas/edges/${encodeURIComponent(edge.id)}`);
      invalidate("/api/atlas/graph");
      invalidate(STATUS_KEY);
      onDeleted();
    } catch (e) {
      toast(errorText(e));
    }
  };
  return (
    <div className="atlas-insp-body" data-inspect="edge" data-edge={edge.id}>
      <div className="atlas-insp-chips"><span className={`atlas-rel rel-${edge.relation}`}>{t(`atlas.rel.${edge.relation}`)}</span><span className="num atlas-insp-conf">{t("atlas.graph.confidence", { n: Math.round(edge.confidence * 100) })}</span></div>
      <div className="atlas-insp-ends">
        <button type="button" className="atlas-insp-end" onClick={() => onSelect({ type: "node", slug: edge.from_slug })}>{from?.title ?? edge.from_slug}</button>
        <span className="atlas-insp-arrow" aria-hidden><Icon name="down" size={14} /></span>
        <button type="button" className="atlas-insp-end" onClick={() => onSelect({ type: "node", slug: edge.to_slug })}>{to?.title ?? edge.to_slug}</button>
      </div>
      <div className="atlas-insp-sec">{t("atlas.graph.why")}</div>
      <p className="atlas-insp-text atlas-insp-whyfull">{edge.why || t("atlas.graph.noWhy")}</p>
      <div className="atlas-insp-actions">
        <Button size="sm" variant="danger" icon="trash" onClick={() => void remove()} data-action="edge-delete">{t("atlas.graph.deleteEdge")}</Button>
      </div>
    </div>
  );
}

export function KnowledgeGraph({ focus: focusSlug, toast }: { focus: string | null; toast: (text: string) => void }) {
  const [depth, setDepth] = useState(2);
  const key = graphKey(focusSlug, depth);
  const { data, error, loading, refresh } = useQuery<GraphAnswer>(key, { staleMs: 30000 });
  const [layout, setLayout] = useState<"force" | "cluster">("force");
  const [mode, setMode] = useState<"all" | "contradictions">("all");
  const [filters, setFilters] = useState<Filters>(noFilters);
  const [showFilters, setShowFilters] = useState(false);
  const [listView, setListView] = useState(false);
  const [selection, setSelection] = useState<Selection>(focusSlug ? { type: "node", slug: focusSlug } : null);
  const [adding, setAdding] = useState(false);
  const [query, setQuery] = useState("");
  const [flyTo, setFlyTo] = useState<{ slug: string; at: number } | null>(null);
  const [visible, setVisible] = useState<string[]>([]);
  const [recomputing, setRecomputing] = useState(false);
  const wide = useMedia("(min-width: 1024px)");
  useEffect(() => {
    if (focusSlug) setSelection({ type: "node", slug: focusSlug });
  }, [focusSlug]);
  const clusters = data?.clusters ?? [];
  const shown = useMemo(() => filterGraph(data?.nodes ?? [], data?.edges ?? [], { ...filters, contradictions: mode === "contradictions" }), [data, filters, mode]);
  const nodesBySlug = useMemo(() => new Map((data?.nodes ?? []).map((n) => [n.slug, n])), [data]);
  const counts = useMemo(() => {
    const kinds = new Map<string, number>();
    const relations = new Map<string, number>();
    for (const n of data?.nodes ?? []) kinds.set(n.kind, (kinds.get(n.kind) ?? 0) + 1);
    for (const e of data?.edges ?? []) relations.set(e.relation, (relations.get(e.relation) ?? 0) + 1);
    return { kinds, relations };
  }, [data]);
  const clusterCounts = useMemo(() => {
    const m = new Map<string, number>();
    for (const n of shown.nodes) m.set(n.cluster_id ?? "none", (m.get(n.cluster_id ?? "none") ?? 0) + 1);
    return m;
  }, [shown]);
  const select = useCallback((s: Selection) => {
    setAdding(false);
    setSelection(s);
  }, []);
  const search = async (words: string) => {
    const folded = foldTitle(words);
    if (!folded) return;
    const hit = shown.nodes.find((n) => foldTitle(n.title) === folded) ?? shown.nodes.find((n) => foldTitle(n.title).includes(folded));
    if (hit) {
      setSelection({ type: "node", slug: hit.slug });
      setFlyTo({ slug: hit.slug, at: Date.now() });
      return;
    }
    // Not in what is drawn (a filter hides it, or the cap left it out): open its neighbourhood instead.
    try {
      const found = await api.get<{ items: NodeRow[] }>(`/api/atlas/search?q=${encodeURIComponent(words)}&limit=1`);
      if (found.items[0]) navigate(atlasPath("graph", null, { focus: found.items[0].slug }));
      else toast(t("atlas.graph.notFound", { q: words }));
    } catch (e) {
      toast(errorText(e));
    }
  };
  const recompute = async () => {
    setRecomputing(true);
    try {
      await api.post("/api/atlas/clusters/recompute", {});
      toast(t("atlas.graph.recomputing"));
      // The answer comes as an event; without the stream, read the graph again a little later.
      window.setTimeout(() => {
        invalidate("/api/atlas/graph");
        invalidate("/api/atlas/clusters");
        setRecomputing(false);
      }, 2500);
    } catch (e) {
      toast(errorText(e));
      setRecomputing(false);
    }
  };
  const node = selection?.type === "node" ? nodesBySlug.get(selection.slug) ?? null : null;
  const edge = selection?.type === "edge" ? (data?.edges ?? []).find((e) => e.id === selection.id) ?? null : null;
  const inspector = adding ? (
    <AddEdge from={node} nodes={data?.nodes ?? []} onCancel={() => setAdding(false)} toast={toast} onDone={(made) => {
      setAdding(false);
      setSelection({ type: "edge", id: made.id });
    }} />
  ) : node ? (
    <NodeInspector node={node} edges={data?.edges ?? []} nodesBySlug={nodesBySlug} clusters={clusters} onSelect={select} onAdd={() => setAdding(true)} />
  ) : edge ? (
    <EdgeInspector edge={edge} nodesBySlug={nodesBySlug} onSelect={select} onDeleted={() => setSelection(null)} toast={toast} />
  ) : null;
  const focusTitle = focusSlug ? nodesBySlug.get(focusSlug)?.title ?? focusSlug : "";
  const subtitle = data ? t("atlas.graph.counts", { nodes: shown.nodes.length, edges: shown.edges.length }) : "";
  return (
    <>
      <PageHeader title={t("atlas.view.graph")} subtitle={subtitle}
        actions={wide ? <>
          <Button size="sm" icon="reload" busy={recomputing} onClick={() => void recompute()} data-action="recompute">{t("atlas.graph.recompute")}</Button>
          <Button size="sm" icon="plus" variant="primary" onClick={() => setAdding(true)} data-action="edge-new">{t("atlas.graph.addEdge")}</Button>
        </> : <>
          {/* A phone's top bar has room for its title and two named-by-tooltip buttons, not two labels. */}
          <IconButton icon="reload" label={t("atlas.graph.recompute")} onClick={() => void recompute()} />
          <IconButton icon="plus" label={t("atlas.graph.addEdge")} onClick={() => setAdding(true)} />
        </>} />
      <div className="screen page-full atlas-page atlas-graph" data-atlas-view="graph">
        <div className="atlas-graph-bar">
          <Segmented value={layout} onChange={setLayout} label={t("atlas.graph.layout")} options={[{ id: "force", label: t("atlas.graph.force") }, { id: "cluster", label: t("atlas.graph.byCluster") }]} />
          <Segmented value={mode} onChange={setMode} label={t("atlas.graph.show")} options={[{ id: "all", label: t("atlas.graph.all") }, { id: "contradictions", label: plural("atlas.graph.contradictions", counts.relations.get("contradicts") ?? 0) }]} />
          <form className="atlas-graph-search" role="search" onSubmit={(e) => {
            e.preventDefault();
            void search(query);
          }}>
            <Icon name="search" size={14} />
            <input className="field" value={query} onChange={(e) => setQuery(e.target.value)} placeholder={t("atlas.graph.search")} aria-label={t("atlas.graph.search")} list="atlas-graph-titles" />
            <datalist id="atlas-graph-titles">{shown.nodes.slice(0, 600).map((n) => <option key={n.slug} value={n.title} />)}</datalist>
          </form>
          <Button size="sm" icon="sliders" onClick={() => setShowFilters((v) => !v)} aria-expanded={showFilters} data-action="graph-filters">
            {t("atlas.graph.filters")}{filters.kinds.size + filters.relations.size + filters.clusters.size > 0 ? ` · ${filters.kinds.size + filters.relations.size + filters.clusters.size}` : ""}
          </Button>
          <Button size="sm" icon="list" onClick={() => setListView((v) => !v)} aria-pressed={listView} data-action="graph-list">{t("atlas.graph.list")}</Button>
        </div>
        {showFilters && <FilterPanel filters={filters} setFilters={setFilters} clusters={clusters} counts={counts} />}
        {focusSlug && (
          <div className="atlas-graph-focus" role="status">
            <Icon name="graph" size={14} />
            <span className="atlas-graph-focus-t">{t("atlas.graph.around", { title: focusTitle })}</span>
            <Select value={String(depth)} onChange={(v) => setDepth(Number(v))} label={t("atlas.graph.depth")} options={[1, 2, 3].map((d) => ({ id: String(d), label: plural("atlas.graph.steps", d) }))} />
            <a className="btn small" href={atlasPath("graph")} onClick={(e) => go(e, atlasPath("graph"))} data-action="whole-graph">{t("atlas.graph.whole")}</a>
          </div>
        )}
        {data?.truncated && !focusSlug && <div className="atlas-graph-note" role="note">{t("atlas.graph.truncated", { shown: data.nodes.length, total: data.total_nodes })}</div>}
        <div className={`atlas-graph-body ${inspector && wide ? "has-insp" : ""}`}>
          <div className="atlas-graph-stage">
            {error && !data && <EmptyState icon="alert" tone="bad" title={t("atlas.graph.error")} body={error} action={<Button onClick={() => void refresh()}>{t("common.retry")}</Button>} />}
            {!data && !error && <div className="atlas-graph-loading" role="status">{loading ? t("atlas.graph.loading") : ""}</div>}
            {data && shown.nodes.length === 0 && (
              <EmptyState icon="graph" title={mode === "contradictions" ? t("atlas.graph.noContradictions") : data.nodes.length ? t("atlas.graph.filteredOut") : t("atlas.graph.empty")}
                body={data.nodes.length ? undefined : t("atlas.graph.emptyBody")} />
            )}
            {data && shown.nodes.length > 0 && (
              <GraphCanvas nodes={shown.nodes} edges={shown.edges} clusters={clusters} layout={layout} selection={selection} flyTo={flyTo} onSelect={select} onVisible={setVisible} />
            )}
            {data && shown.nodes.length > 0 && (
              <div className="atlas-graph-legend" role="group" aria-label={t("atlas.graph.legend")}>
                {clusters.filter((c) => clusterCounts.get(c.id)).map((c) => (
                  <button key={c.id} type="button" className={`atlas-legend-row ${filters.clusters.has(c.id) ? "on" : ""}`} aria-pressed={filters.clusters.has(c.id)} title={c.summary || c.name} data-cluster={c.id}
                    onClick={() => setFilters({ ...filters, clusters: toggle(filters.clusters, c.id) })}>
                    <span className="atlas-swatch" style={{ background: clusterColour(c) }} aria-hidden />
                    <span className="atlas-legend-t">{c.name}</span>
                    <span className="num">{clusterCounts.get(c.id)}</span>
                  </button>
                ))}
                {mode === "contradictions" && <span className="atlas-legend-row"><span className="atlas-legend-dash" aria-hidden />{t("atlas.rel.contradicts")}</span>}
              </div>
            )}
            {listView && data && (
              <div className="atlas-graph-listview" role="region" aria-label={t("atlas.graph.listLabel")}>
                <div className="atlas-insp-sec">{t("atlas.graph.onScreen")}<span className="num">{visible.length}</span></div>
                <ul>
                  {visible.map((slug) => {
                    const n = nodesBySlug.get(slug);
                    if (!n) return null;
                    return (
                      <li key={slug}>
                        <button type="button" className={`atlas-listnode ${selection?.type === "node" && selection.slug === slug ? "on" : ""}`} onClick={() => {
                          setSelection({ type: "node", slug });
                          setFlyTo({ slug, at: Date.now() });
                        }} data-slug={slug}>
                          <span className="atlas-listnode-t">{n.title}</span>
                          <span className="atlas-listnode-m">{t(`atlas.kind.${n.kind}`)} · {plural("atlas.graph.links", n.degree)}</span>
                        </button>
                      </li>
                    );
                  })}
                </ul>
              </div>
            )}
          </div>
          {inspector && wide && (
            <aside className="atlas-graph-insp" aria-label={t("atlas.graph.inspector")}>
              <div className="atlas-insp-head">
                <span className="atlas-insp-label">{adding ? t("atlas.graph.newEdge") : node ? t("atlas.graph.nodeLabel") : t("atlas.graph.edgeLabel")}</span>
                <IconButton icon="close" label={t("common.close")} size={28} onClick={() => select(null)} />
              </div>
              {inspector}
            </aside>
          )}
          {!inspector && wide && data && shown.nodes.length > 0 && (
            <aside className="atlas-graph-insp quiet" aria-label={t("atlas.graph.inspector")}>
              <div className="atlas-insp-body">
                <h2 className="atlas-insp-h">{t("atlas.graph.everyEdge")}</h2>
                <p className="atlas-insp-text">{t("atlas.graph.hint")}</p>
                <dl className="atlas-insp-stats">
                  <dt>{t("atlas.graph.pages")}</dt><dd className="num">{data.total_nodes}</dd>
                  <dt>{t("atlas.graph.edgesTotal")}</dt><dd className="num">{data.total_edges}</dd>
                  <dt>{t("atlas.clusters")}</dt><dd className="num">{clusters.length}</dd>
                </dl>
              </div>
            </aside>
          )}
        </div>
      </div>
      {inspector && !wide && (
        <Sheet title={adding ? t("atlas.graph.newEdge") : node ? t("atlas.graph.nodeLabel") : t("atlas.graph.edgeLabel")} onClose={() => select(null)} size="md" className="atlas-graph-sheet">
          {inspector}
        </Sheet>
      )}
    </>
  );
}
