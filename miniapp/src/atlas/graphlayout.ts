// The graph's pure machinery: which nodes and edges a filter keeps, a force simulation that runs in
// bounded steps, where a cluster sits in the cluster layout, which labels fit without overlapping, and
// what a point on the canvas hits. Nothing here touches the DOM, so the tests answer it without one.
//
// The simulation is hand-written rather than a library: the whole of it is a Barnes–Hut repulsion over
// a quadtree, springs along the edges and a pull towards the centre (or towards the node's cluster in
// the cluster layout). The page calls `tick` as many times as fit in a few milliseconds of a frame and
// draws in between, so three thousand nodes settle over a second or two and the page never stops
// answering.

import type { GraphAnswer, GraphNode, Kind, Relation } from "./types";

export type GraphEdge = GraphAnswer["edges"][number];

export type GraphFilter = {
  kinds: ReadonlySet<Kind>;
  relations: ReadonlySet<Relation>;
  /** Cluster ids to keep; "none" keeps the nodes without one. Empty keeps every cluster. */
  clusters: ReadonlySet<string>;
  /** Only `contradicts` edges and the nodes at their ends. */
  contradictions: boolean;
};

/** What a filter leaves of the answer. An empty kind or relation set means "all": a filter that
 *  starts empty is the whole graph, not an empty page. */
export function filterGraph(nodes: GraphNode[], edges: GraphEdge[], filter: GraphFilter): { nodes: GraphNode[]; edges: GraphEdge[] } {
  const keepNode = (n: GraphNode) =>
    (filter.kinds.size === 0 || filter.kinds.has(n.kind)) && (filter.clusters.size === 0 || filter.clusters.has(n.cluster_id ?? "none"));
  const kept = new Map<string, GraphNode>();
  for (const n of nodes) if (keepNode(n)) kept.set(n.slug, n);
  let keptEdges = edges.filter((e) => kept.has(e.from_slug) && kept.has(e.to_slug));
  if (filter.contradictions) {
    keptEdges = keptEdges.filter((e) => e.relation === "contradicts");
    const ends = new Set<string>();
    for (const e of keptEdges) {
      ends.add(e.from_slug);
      ends.add(e.to_slug);
    }
    return { nodes: [...kept.values()].filter((n) => ends.has(n.slug)), edges: keptEdges };
  }
  if (filter.relations.size > 0) keptEdges = keptEdges.filter((e) => filter.relations.has(e.relation));
  return { nodes: [...kept.values()], edges: keptEdges };
}

/** A node's radius by its degree: a hub is visibly bigger, but a hub of three hundred links does not
 *  cover its neighbours (the square root keeps the growth slow, the cap keeps it bounded). */
export function radiusOf(degree: number): number {
  return Math.min(18, 3 + Math.sqrt(Math.max(0, degree)) * 1.6);
}

export type SimNode = { slug: string; x: number; y: number; vx: number; vy: number; r: number; group: number; fixed: boolean };
export type SimLink = { s: number; t: number };

/** Where cluster number `index` of `count` is anchored in the cluster layout: on a ring wide enough
 *  that the groups do not overlap, the biggest first. */
export function clusterAnchor(index: number, count: number, spread: number): { x: number; y: number } {
  if (count <= 1) return { x: 0, y: 0 };
  const angle = (index / count) * Math.PI * 2 - Math.PI / 2;
  return { x: Math.cos(angle) * spread, y: Math.sin(angle) * spread };
}

type Quad = { x0: number; y0: number; size: number; mass: number; cx: number; cy: number; body: number; kids: (Quad | null)[] | null };

function quad(x0: number, y0: number, size: number): Quad {
  return { x0, y0, size, mass: 0, cx: 0, cy: 0, body: -1, kids: null };
}

function insert(q: Quad, i: number, nodes: SimNode[], depth: number): void {
  const n = nodes[i];
  if (q.mass === 0 && q.kids === null) {
    q.body = i;
    q.mass = 1;
    q.cx = n.x;
    q.cy = n.y;
    return;
  }
  q.cx = (q.cx * q.mass + n.x) / (q.mass + 1);
  q.cy = (q.cy * q.mass + n.y) / (q.mass + 1);
  q.mass += 1;
  // Two nodes on the very same point would split the square for ever: past a depth they share it.
  if (depth > 24) return;
  if (q.kids === null) {
    q.kids = [null, null, null, null];
    const old = q.body;
    q.body = -1;
    if (old >= 0) place(q, old, nodes, depth);
  }
  place(q, i, nodes, depth);
}

function place(q: Quad, i: number, nodes: SimNode[], depth: number): void {
  const half = q.size / 2;
  const n = nodes[i];
  const east = n.x >= q.x0 + half ? 1 : 0;
  const south = n.y >= q.y0 + half ? 1 : 0;
  const k = south * 2 + east;
  let kid = q.kids![k];
  if (!kid) kid = q.kids![k] = quad(q.x0 + east * half, q.y0 + south * half, half);
  insert(kid, i, nodes, depth + 1);
}

export type SimOptions = { layout: "force" | "cluster"; anchors: { x: number; y: number }[] };

/** The simulation's state; `tick` advances it by one step and cools it. */
export class ForceSim {
  nodes: SimNode[];
  links: SimLink[];
  alpha = 1;
  layout: "force" | "cluster";
  anchors: { x: number; y: number }[];
  private degree: Int32Array;

  constructor(nodes: SimNode[], links: SimLink[], options: SimOptions) {
    this.nodes = nodes;
    this.links = links;
    this.layout = options.layout;
    this.anchors = options.anchors;
    this.degree = new Int32Array(nodes.length);
    for (const l of links) {
      this.degree[l.s] += 1;
      this.degree[l.t] += 1;
    }
  }

  get settled(): boolean {
    return this.alpha < 0.004;
  }

  /** Warms the simulation again after a drag or a change of layout, without throwing it apart. */
  reheat(to = 0.5): void {
    this.alpha = Math.max(this.alpha, to);
  }

  tick(): void {
    const nodes = this.nodes;
    const count = nodes.length;
    if (count === 0) {
      this.alpha = 0;
      return;
    }
    const alpha = this.alpha;
    // Repulsion, Barnes–Hut: a far square acts as one body at its centre of mass.
    let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
    for (const n of nodes) {
      if (n.x < minX) minX = n.x;
      if (n.y < minY) minY = n.y;
      if (n.x > maxX) maxX = n.x;
      if (n.y > maxY) maxY = n.y;
    }
    const size = Math.max(maxX - minX, maxY - minY, 1) + 1;
    const root = quad(minX, minY, size);
    for (let i = 0; i < count; i++) insert(root, i, nodes, 0);
    const strength = -38 * alpha;
    const theta2 = 0.81;
    const stack: Quad[] = [];
    for (let i = 0; i < count; i++) {
      const n = nodes[i];
      stack.length = 0;
      stack.push(root);
      while (stack.length) {
        const q = stack.pop()!;
        if (q.mass === 0) continue;
        const dx = q.cx - n.x;
        const dy = q.cy - n.y;
        let d2 = dx * dx + dy * dy;
        if (q.kids === null || (q.size * q.size) / Math.max(d2, 1e-6) < theta2) {
          if (q.body === i && q.kids === null) continue;
          if (d2 < 1) d2 = 1;
          const f = (strength * q.mass) / d2;
          n.vx += dx * f;
          n.vy += dy * f;
          continue;
        }
        for (const kid of q.kids) if (kid) stack.push(kid);
      }
    }
    // Springs along the edges, weaker at a hub so a hub does not pull its whole cluster into a knot, and
    // much weaker across clusters than within one: a bridge stays a visible line between two groups
    // instead of dragging them into one tangle.
    const cluster = this.layout === "cluster";
    const rest = cluster ? 22 : 30;
    for (const l of this.links) {
      const a = nodes[l.s];
      const b = nodes[l.t];
      const dx = b.x + b.vx - a.x - a.vx || 0.01;
      const dy = b.y + b.vy - a.y - a.vy || 0.01;
      const d = Math.sqrt(dx * dx + dy * dy);
      const sameGroup = a.group === b.group;
      const k = (sameGroup ? 0.3 : cluster ? 0.02 : 0.05) / Math.min(this.degree[l.s], this.degree[l.t]);
      const f = ((d - rest) / d) * alpha * k;
      const bias = this.degree[l.s] / (this.degree[l.s] + this.degree[l.t]);
      b.vx -= dx * f * bias;
      b.vy -= dy * f * bias;
      a.vx += dx * f * (1 - bias);
      a.vy += dy * f * (1 - bias);
    }
    // Gravity. The cluster layout pins each group to its place on a ring. The force layout lets the
    // groups find their own places but still holds each together: every node is pulled towards its
    // group's centre of mass, and lightly towards the group's place on the ring, which keeps twelve
    // groups apart without fixing them where the ring says. Colour alone never has to tell them apart.
    const groups = this.anchors.length;
    const sumX = new Float64Array(groups + 1), sumY = new Float64Array(groups + 1), members = new Float64Array(groups + 1);
    for (const n of nodes) {
      const g = Math.min(n.group, groups);
      sumX[g] += n.x;
      sumY[g] += n.y;
      members[g] += 1;
    }
    const pull = cluster ? 0.08 : 0.03;
    const together = cluster ? 0 : 0.1;
    for (const n of nodes) {
      const anchor = this.anchors[n.group] ?? { x: 0, y: 0 };
      n.vx += (anchor.x - n.x) * pull * alpha;
      n.vy += (anchor.y - n.y) * pull * alpha;
      const g = Math.min(n.group, groups);
      if (together && members[g] > 1) {
        n.vx += (sumX[g] / members[g] - n.x) * together * alpha;
        n.vy += (sumY[g] / members[g] - n.y) * together * alpha;
      }
    }
    for (const n of nodes) {
      if (n.fixed) {
        n.vx = 0;
        n.vy = 0;
        continue;
      }
      n.vx *= 0.6;
      n.vy *= 0.6;
      n.x += n.vx;
      n.y += n.vy;
    }
    this.alpha += (0 - this.alpha) * 0.0228;
  }
}

/** The starting places: each cluster's nodes around its anchor on a sunflower spiral, so the first
 *  frame already shows the groups and the simulation has less to undo. */
export function seedPositions(nodes: SimNode[], anchors: { x: number; y: number }[]): void {
  const seen = new Map<number, number>();
  for (const n of nodes) {
    const k = seen.get(n.group) ?? 0;
    seen.set(n.group, k + 1);
    const anchor = anchors[n.group] ?? { x: 0, y: 0 };
    const radius = 6 * Math.sqrt(k + 0.5);
    const angle = k * 2.399963;
    n.x = anchor.x * 0.6 + Math.cos(angle) * radius;
    n.y = anchor.y * 0.6 + Math.sin(angle) * radius;
  }
}

export type View = { x: number; y: number; k: number };

/** A point of the canvas (CSS pixels) in the graph's own coordinates. */
export function toWorld(view: View, px: number, py: number): { x: number; y: number } {
  return { x: (px - view.x) / view.k, y: (py - view.y) / view.k };
}

/** The view zoomed by `factor` around a fixed point of the canvas, within the zoom's limits. */
export function zoomAt(view: View, px: number, py: number, factor: number): View {
  const k = Math.min(8, Math.max(0.05, view.k * factor));
  const world = toWorld(view, px, py);
  return { k, x: px - world.x * k, y: py - world.y * k };
}

/** The view that shows every node inside a box of `width`×`height` with a margin. */
export function fitView(nodes: { x: number; y: number }[], width: number, height: number, margin = 40): View {
  if (nodes.length === 0) return { x: width / 2, y: height / 2, k: 1 };
  let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
  for (const n of nodes) {
    minX = Math.min(minX, n.x);
    minY = Math.min(minY, n.y);
    maxX = Math.max(maxX, n.x);
    maxY = Math.max(maxY, n.y);
  }
  const k = Math.min(2.5, Math.max(0.05, Math.min((width - margin * 2) / Math.max(maxX - minX, 1), (height - margin * 2) / Math.max(maxY - minY, 1))));
  return { k, x: width / 2 - ((minX + maxX) / 2) * k, y: height / 2 - ((minY + maxY) / 2) * k };
}

/** The node under a point of the world, the nearest within its radius plus a few pixels of slack. */
export function hitNode(nodes: SimNode[], x: number, y: number, slack: number): number {
  let best = -1;
  let bestD = Infinity;
  for (let i = 0; i < nodes.length; i++) {
    const n = nodes[i];
    const dx = n.x - x;
    const dy = n.y - y;
    const d = dx * dx + dy * dy;
    const reach = n.r + slack;
    if (d <= reach * reach && d < bestD) {
      best = i;
      bestD = d;
    }
  }
  return best;
}

/** The edge under a point: the nearest segment within `slack` of it. */
export function hitEdge(nodes: SimNode[], links: SimLink[], x: number, y: number, slack: number): number {
  let best = -1;
  let bestD = slack * slack;
  for (let i = 0; i < links.length; i++) {
    const a = nodes[links[i].s];
    const b = nodes[links[i].t];
    const dx = b.x - a.x;
    const dy = b.y - a.y;
    const len = dx * dx + dy * dy || 1;
    const u = Math.max(0, Math.min(1, ((x - a.x) * dx + (y - a.y) * dy) / len));
    const px = a.x + u * dx - x;
    const py = a.y + u * dy - y;
    const d = px * px + py * py;
    if (d < bestD) {
      best = i;
      bestD = d;
    }
  }
  return best;
}

export type LabelCandidate = { index: number; x: number; y: number; width: number; height: number; priority: number };
export type LabelObstacle = { index: number; x: number; y: number; r: number; priority: number };

/** Which labels are drawn: the most important first, each only where it overlaps no label already
 *  placed and no node more important than its own (a hub's dot is never written over by a leaf's
 *  name), so a dense corner shows its hubs' names rather than a smear of letters. A coarse grid of
 *  buckets keeps both tests cheap for thousands of candidates. */
export function placeLabels(candidates: LabelCandidate[], obstacles: LabelObstacle[] = [], cell = 64): number[] {
  const sorted = [...candidates].sort((a, b) => b.priority - a.priority);
  const grid = new Map<string, { x: number; y: number; width: number; height: number }[]>();
  const dots = new Map<string, LabelObstacle[]>();
  for (const o of obstacles) {
    for (let gx = Math.floor((o.x - o.r) / cell); gx <= Math.floor((o.x + o.r) / cell); gx++) {
      for (let gy = Math.floor((o.y - o.r) / cell); gy <= Math.floor((o.y + o.r) / cell); gy++) {
        const key = `${gx}:${gy}`;
        const list = dots.get(key);
        if (list) list.push(o);
        else dots.set(key, [o]);
      }
    }
  }
  const placed: number[] = [];
  for (const c of sorted) {
    const x0 = Math.floor(c.x / cell), x1 = Math.floor((c.x + c.width) / cell);
    const y0 = Math.floor(c.y / cell), y1 = Math.floor((c.y + c.height) / cell);
    let clash = false;
    for (let gx = x0; gx <= x1 && !clash; gx++) {
      for (let gy = y0; gy <= y1 && !clash; gy++) {
        for (const box of grid.get(`${gx}:${gy}`) ?? []) {
          if (c.x < box.x + box.width && c.x + c.width > box.x && c.y < box.y + box.height && c.y + c.height > box.y) {
            clash = true;
            break;
          }
        }
        if (clash) break;
        for (const o of dots.get(`${gx}:${gy}`) ?? []) {
          if (o.index === c.index || o.priority <= c.priority) continue;
          const nx = Math.max(c.x, Math.min(o.x, c.x + c.width));
          const ny = Math.max(c.y, Math.min(o.y, c.y + c.height));
          if ((nx - o.x) ** 2 + (ny - o.y) ** 2 < o.r * o.r) {
            clash = true;
            break;
          }
        }
      }
    }
    if (clash) continue;
    placed.push(c.index);
    const box = { x: c.x, y: c.y, width: c.width, height: c.height };
    for (let gx = x0; gx <= x1; gx++) {
      for (let gy = y0; gy <= y1; gy++) {
        const key = `${gx}:${gy}`;
        const list = grid.get(key);
        if (list) list.push(box);
        else grid.set(key, [box]);
      }
    }
  }
  return placed;
}

/** How many names each cluster may show at a zoom: its two or three hubs when the whole graph is in
 *  view, more as the reader zooms in, and every one once a corner fills the screen. The overlap rule
 *  above still applies to all of them. */
export function labelsPerCluster(k: number): number {
  if (k >= 2.2) return Infinity;
  if (k >= 1.4) return 12;
  if (k >= 0.9) return 6;
  if (k >= 0.5) return 3;
  return 2;
}
