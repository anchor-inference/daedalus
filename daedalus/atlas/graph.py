"""The wiki as a graph: a page's neighbourhood, the topic clusters, and the pages that bridge them.

Clusters come from label propagation over the edges, written out plainly so nothing heavy is added:
each page takes the label most of its neighbours carry, weighted by the edges' confidence, until no
page changes. The order pages are visited in is shuffled by a fixed seed, and every tie is broken by
the smaller label, so the same graph always gives the same clusters.

A cluster keeps its id across recomputes when most of its pages are the same as before: the id is
inherited from the earlier cluster it overlaps most, and only a genuinely new cluster gets a new one
(a hash of its members). Without that, adding one page to a topic would rename it, and everything
that pointed at the old id — a filter in the app, a page's frontmatter — would lose it.
"""

from __future__ import annotations

import hashlib
import random
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from daedalus.atlas.markdown import VALID_RELATIONS
from daedalus.stores.atlas import AtlasError, AtlasStore

CLUSTER_COLOURS: tuple[str, ...] = (
    "--staff-blue",
    "--staff-green",
    "--staff-amber",
    "--staff-violet",
    "--staff-rose",
    "--staff-teal",
    "--staff-orange",
    "--staff-slate",
)
"""The design tokens a cluster is drawn in; the same palette the staff board uses, defined in both themes."""

SEED = 20261128
MAX_PASSES = 60
INHERIT_OVERLAP = 0.5
"""The share of members (Jaccard) a new cluster must have in common with an old one to keep its id."""


@dataclass(slots=True)
class Graph:
    nodes: dict[str, dict[str, Any]]
    edges: list[dict[str, Any]]


async def load_graph(store: AtlasStore, *, include_sensitive: bool = False) -> Graph:
    """Every live page and every edge between two live pages; sensitive ones only when asked for, in SQL."""
    shield = "" if include_sensitive else " AND sensitivity != 'sensitive'"
    node_rows = await store.db.fetchall(
        f"SELECT slug, kind, title, summary, sensitivity, cluster_id, updated_at FROM atlas_nodes WHERE deleted_at IS NULL{shield}"
    )
    edge_shield = "" if include_sensitive else " AND nf.sensitivity != 'sensitive' AND nt.sensitivity != 'sensitive'"
    edge_rows = await store.db.fetchall(
        f"""
        SELECT e.id, e.from_slug, e.to_slug, e.relation, e.why, e.confidence
        FROM atlas_edges e
        JOIN atlas_nodes nf ON nf.slug = e.from_slug
        JOIN atlas_nodes nt ON nt.slug = e.to_slug
        WHERE nf.deleted_at IS NULL AND nt.deleted_at IS NULL{edge_shield}
        ORDER BY e.id
        """
    )
    nodes = {str(r["slug"]): dict(r) for r in node_rows}
    edges = [dict(r) for r in edge_rows]
    return Graph(nodes, edges)


async def neighbourhood(
    store: AtlasStore,
    slug: str,
    *,
    depth: int = 2,
    relations: Sequence[str] | None = None,
    include_sensitive: bool = False,
    max_nodes: int = 200,
) -> dict[str, Any]:
    """The pages within ``depth`` edges of ``slug``, each with its distance, for synthesis.

    On top of :meth:`AtlasStore.neighbors`: an unknown relation is an error rather than silently
    ignored (a typo would otherwise return the root alone and look like a lonely page), each page
    carries how far it is, and the result is capped nearest first with ``truncated`` saying so."""
    if relations is not None:
        unknown = [r for r in relations if r not in VALID_RELATIONS]
        if unknown:
            raise AtlasError(f"Unknown relation(s): {', '.join(unknown)}")
    sub = await store.neighbors(slug, depth=depth, relations=relations, include_sensitive=include_sensitive)
    if not sub["nodes"]:
        return {"root": slug, "nodes": [], "edges": [], "truncated": False}
    adjacency: dict[str, set[str]] = defaultdict(set)
    for edge in sub["edges"]:
        adjacency[edge["from_slug"]].add(edge["to_slug"])
        adjacency[edge["to_slug"]].add(edge["from_slug"])
    present = {n["slug"] for n in sub["nodes"]}
    distance = {slug: 0}
    frontier = [slug]
    while frontier:
        following: list[str] = []
        for here in frontier:
            for there in sorted(adjacency[here]):
                if there in present and there not in distance:
                    distance[there] = distance[here] + 1
                    following.append(there)
        frontier = following
    nodes = sorted((dict(n, distance=distance.get(n["slug"], depth)) for n in sub["nodes"]), key=lambda n: (n["distance"], n["slug"]))
    kept = nodes[: max(1, max_nodes)]
    allowed = {n["slug"] for n in kept}
    edges = [e for e in sub["edges"] if e["from_slug"] in allowed and e["to_slug"] in allowed]
    return {"root": slug, "nodes": kept, "edges": edges, "truncated": len(nodes) > len(kept)}


def detect_communities(slugs: Sequence[str], edges: Sequence[Mapping[str, Any]], *, seed: int = SEED) -> dict[str, str]:
    """Each connected page's community label (a member slug); pages without edges get none.

    Weighted label propagation, updated in place, visiting pages in an order shuffled once per pass
    by ``seed``. A tie between labels goes to the smaller, and a page keeps its label when it is
    among the best, which is what makes the passes settle instead of flipping between two answers."""
    weight: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for edge in edges:
        a, b = str(edge["from_slug"]), str(edge["to_slug"])
        if a == b:
            continue
        w = max(0.05, float(edge.get("confidence") or 0.0))
        weight[a][b] += w
        weight[b][a] += w
    connected = sorted(s for s in set(slugs) if weight.get(s))
    label = {s: s for s in connected}
    rng = random.Random(seed)
    for _ in range(MAX_PASSES):
        order = list(connected)
        rng.shuffle(order)
        changed = False
        for page in order:
            totals: dict[str, float] = defaultdict(float)
            for neighbour, w in weight[page].items():
                if neighbour in label:
                    totals[label[neighbour]] += w
            if not totals:
                continue
            best = max(totals.values())
            winners = sorted(lab for lab, total in totals.items() if abs(total - best) <= 1e-9)
            if label[page] in winners:
                continue
            label[page] = winners[0]
            changed = True
        if not changed:
            break
    return label


def _group(labels: Mapping[str, str]) -> list[list[str]]:
    groups: dict[str, list[str]] = defaultdict(list)
    for slug, lab in labels.items():
        groups[lab].append(slug)
    return sorted((sorted(members) for members in groups.values() if len(members) >= 2), key=lambda m: (-len(m), m[0]))


def _hub(members: Sequence[str], graph: Graph) -> dict[str, Any] | None:
    """The cluster's best-connected page that is not sensitive: the one the cluster is named after."""
    inside = set(members)
    degree: dict[str, float] = defaultdict(float)
    for edge in graph.edges:
        a, b = edge["from_slug"], edge["to_slug"]
        if a in inside and b in inside:
            degree[a] += float(edge["confidence"])
            degree[b] += float(edge["confidence"])
    candidates = [graph.nodes[s] for s in members if graph.nodes[s]["sensitivity"] != "sensitive"]
    if not candidates:
        return None
    return sorted(candidates, key=lambda n: (-degree[n["slug"]], -len(str(n["summary"] or "")), n["slug"]))[0]


def name_clusters(groups: Sequence[Sequence[str]], graph: Graph, previous: Mapping[str, Sequence[str]]) -> list[dict[str, Any]]:
    """Clusters as ``replace_clusters`` takes them: a stable id, a name, a colour, a summary and the members.

    A cluster is named after its hub page and never after a sensitive page: the cluster names land in
    ``index.md`` and in exports that hide sensitive pages, and a name is a title by another route. A
    cluster of sensitive pages alone is called "Private pages"."""
    taken: set[str] = set()
    out: list[dict[str, Any]] = []
    old_sets = {cid: set(members) for cid, members in previous.items()}
    for index, members in enumerate(groups):
        member_set = set(members)
        best_id, best_overlap = "", 0.0
        for cid in sorted(old_sets):
            if cid in taken:
                continue
            old = old_sets[cid]
            overlap = len(old & member_set) / len(old | member_set)
            if overlap > best_overlap + 1e-12:
                best_id, best_overlap = cid, overlap
        if best_id and best_overlap >= INHERIT_OVERLAP:
            cid = best_id
        else:
            cid = "cl_" + hashlib.sha1("|".join(members).encode("utf-8")).hexdigest()[:12]
        taken.add(cid)
        hub = _hub(members, graph)
        if hub is None:
            name, summary = "Private pages", f"{len(members)} sensitive pages"
        else:
            title = str(hub["title"])
            name = title if len(title) <= 60 else title[:59].rstrip() + "…"
            visible = sum(1 for s in members if graph.nodes[s]["sensitivity"] != "sensitive")
            summary = f"{visible} pages around {title}"
        out.append({
            "id": cid,
            "name": name,
            "color_token": CLUSTER_COLOURS[index % len(CLUSTER_COLOURS)],
            "summary": summary,
            "node_slugs": list(members),
        })
    return out


def find_bridges(clusters: Sequence[Mapping[str, Any]], edges: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The pages with edges into another cluster, most connecting first: where two topics meet."""
    owner = {slug: str(c["id"]) for c in clusters for slug in c["node_slugs"]}
    score: dict[str, dict[str, Any]] = {}
    for edge in edges:
        a, b = str(edge["from_slug"]), str(edge["to_slug"])
        ca, cb = owner.get(a), owner.get(b)
        if ca is None or cb is None or ca == cb:
            continue
        for page, other in ((a, cb), (b, ca)):
            item = score.setdefault(page, {"slug": page, "cluster_id": owner[page], "cross_edges": 0, "weight": 0.0, "clusters": set()})
            item["cross_edges"] += 1
            item["weight"] += float(edge.get("confidence") or 0.0)
            item["clusters"].add(other)
    bridges = [dict(item, clusters=sorted(item["clusters"]), weight=round(item["weight"], 4)) for item in score.values()]
    return sorted(bridges, key=lambda b: (-b["cross_edges"], -b["weight"], b["slug"]))


async def recompute_communities(store: AtlasStore, *, seed: int = SEED) -> dict[str, Any]:
    """Find the clusters over every page and edge, write them with ``replace_clusters``, and return them with the bridges.

    Sensitive pages are clustered like any other — the operator's own view needs them in their topic
    — but no cluster is named after one (:func:`name_clusters`), and the read side hides them
    (:func:`communities`)."""
    graph = await load_graph(store, include_sensitive=True)
    previous: dict[str, list[str]] = defaultdict(list)
    for slug, node in graph.nodes.items():
        if node.get("cluster_id"):
            previous[str(node["cluster_id"])].append(slug)
    labels = detect_communities(list(graph.nodes), graph.edges, seed=seed)
    clusters = name_clusters(_group(labels), graph, previous)
    await store.replace_clusters(clusters)
    return {
        "clusters": [{k: v for k, v in c.items() if k != "node_slugs"} | {"node_count": len(c["node_slugs"])} for c in clusters],
        "bridges": find_bridges(clusters, graph.edges),
        "unclustered": len(graph.nodes) - sum(len(c["node_slugs"]) for c in clusters),
    }


async def communities(store: AtlasStore, *, include_sensitive: bool = False) -> dict[str, Any]:
    """The clusters as stored, with the bridges between them, without recomputing.

    Outside the mode the counts are of the pages the caller may see, and a cluster of sensitive
    pages alone is left out entirely."""
    graph = await load_graph(store, include_sensitive=include_sensitive)
    members: dict[str, list[str]] = defaultdict(list)
    for slug, node in sorted(graph.nodes.items()):
        if node.get("cluster_id"):
            members[str(node["cluster_id"])].append(slug)
    clusters = []
    for cluster in await store.list_clusters():
        slugs = members.get(cluster["id"], [])
        if not slugs and not include_sensitive:
            continue
        clusters.append(dict(cluster, node_count=len(slugs), node_slugs=slugs))
    return {
        "clusters": [{k: v for k, v in c.items() if k != "node_slugs"} for c in clusters],
        "bridges": find_bridges(clusters, graph.edges),
        "unclustered": len(graph.nodes) - sum(len(c["node_slugs"]) for c in clusters),
    }


async def unlink(store: AtlasStore, from_slug: str, to_slug: str, relation: str) -> bool:
    """Remove an edge and announce the change, which :meth:`AtlasStore.unlink_nodes` does not."""
    if relation not in VALID_RELATIONS:
        raise AtlasError(f"Unknown relation: {relation}")
    removed = await store.unlink_nodes(from_slug, to_slug, relation)
    if removed:
        edge_row = await store.db.fetchone("SELECT COUNT(*) AS c FROM atlas_edges")
        cluster_row = await store.db.fetchone("SELECT COUNT(*) AS c FROM atlas_clusters")
        await store._announce(
            "atlas.graph.changed",
            {"edge_count": int(edge_row["c"]) if edge_row else 0, "cluster_count": int(cluster_row["c"]) if cluster_row else 0, "reason": f"unlink:{relation}"},
        )
    return removed


__all__ = [
    "CLUSTER_COLOURS",
    "SEED",
    "Graph",
    "communities",
    "detect_communities",
    "find_bridges",
    "load_graph",
    "name_clusters",
    "neighbourhood",
    "recompute_communities",
    "unlink",
]
