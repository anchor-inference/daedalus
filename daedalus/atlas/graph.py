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
import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from daedalus.atlas.markdown import VALID_RELATIONS
from daedalus.atlas.words import say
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
    nodes, edges = await store.graph_rows(include_sensitive=include_sensitive)
    return Graph({str(n["slug"]): n for n in nodes}, edges)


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
        known = {w["word"] for w in await store.vocabulary("relation")}
        unknown = [r for r in relations if r not in known]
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


_URL = re.compile(r"<?https?://\S+>?|\bwww\.\S+", re.IGNORECASE)
_WRAPPER = re.compile(r"^\s*(source|forwarded from|переслано от|пересланное от|источник|ссылка|link|заметка|note|фото|photo|picture|"
                      r"screenshot|скриншот|video|видео|voice note|голосовое)\s*[:\-—]?\s*", re.IGNORECASE)
_HEAD = re.compile(r"\s*(?::|—|–|\s-\s|\||\(|\[)\s*")
_TOPIC_WORD = re.compile(r"[^\W\d_][\w'-]{2,}", re.UNICODE)
_STOP = frozenset((
    "the and for with from about into that this what how why your you are was were not new one two "
    "и в во на с со по о об от до за из к ко у для про что как это эта этот эти или но не ни же ли бы "
    "заметка заметки note notes page страница источник source ссылка link"
).split())
TOPIC_WORDS = 3
"""A cluster's name is a short topic: at most this many words."""


def _head(title: str) -> str:
    """A title without addresses and wrapper words, cut at its first separator: "Ремонт ванной: заметка 1" → "Ремонт ванной"."""
    text = _WRAPPER.sub("", _URL.sub(" ", title)).strip(" <>\"'«»")
    head = _HEAD.split(text, maxsplit=1)[0].strip() if text else ""
    return head or text


def _words(text: str) -> list[str]:
    return [w for w in _TOPIC_WORD.findall(text) if w.lower() not in _STOP]


def topic_name(titles: Sequence[str], hub: str, lang: str) -> str:
    """A short topic for pages with these titles: the words most of them share, in the hub's order, at most
    :data:`TOPIC_WORDS`; else the hub's head; never an address, a wrapper word ("Source:") or a whole long title.
    Cluster names used to be the hub page's title as it was, so the sidebar read "Source: <https://wiki.example.or…"
    and five topics in a row "Ремонт ванной: заметка 1 о пли…"."""
    heads = [_head(t) for t in titles]
    counts: dict[str, int] = defaultdict(int)
    for head in heads:
        for word in {w.lower() for w in _words(head)}:
            counts[word] += 1
    need = max(2, (len(heads) + 1) // 2)
    order = _words(_head(hub)) + [w for head in heads for w in _words(head)]
    shared: list[str] = []
    for word in order:
        if counts[word.lower()] >= need and word.lower() not in {s.lower() for s in shared}:
            shared.append(word)
    chosen = shared[:TOPIC_WORDS] or _words(_head(hub))[:TOPIC_WORDS]
    if not chosen:
        return say(lang, "cluster.unnamed")
    name = " ".join(chosen)
    return name[:1].upper() + name[1:]


def name_clusters(groups: Sequence[Sequence[str]], graph: Graph, previous: Mapping[str, Sequence[str]], *, lang: str = "") -> list[dict[str, Any]]:
    """Clusters as ``replace_clusters`` takes them: a stable id, a name, a colour, a summary and the members.

    A cluster is named after its hub page and never after a sensitive page: the cluster names land in
    ``index.md`` and in exports that hide sensitive pages, and a name is a title by another route. A
    cluster of sensitive pages alone is called "Private pages"."""
    taken: set[str] = set()
    named: set[str] = set()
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
            name, summary = say(lang, "cluster.private"), say(lang, "cluster.private.summary", n=len(members))
        else:
            title = str(hub["title"])
            # Named from the pages a reader outside may see: a sensitive title is never a name by another route.
            visible = [str(graph.nodes[s]["title"]) for s in members if graph.nodes[s]["sensitivity"] != "sensitive"]
            name = topic_name(visible, title, lang)
            if name.lower() in named:
                # Two topics of one name read as one in the sidebar: the hub's next own word tells them apart.
                extra = [w for w in _words(_WRAPPER.sub("", _URL.sub(" ", title))) if w.lower() not in name.lower().split() and not w.isdigit()]
                base = name
                name = f"{base} {extra[0]}" if extra else base
                count = 2
                while name.lower() in named:
                    name, count = f"{base} · {count}", count + 1
            named.add(name.lower())
            summary = say(lang, "cluster.summary", n=len(visible), title=name)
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


async def recompute_communities(store: AtlasStore, *, seed: int = SEED, lang: str = "") -> dict[str, Any]:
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
    clusters = name_clusters(_group(labels), graph, previous, lang=lang)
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
        edge_count, cluster_count = await store.graph_totals()
        await store._announce("atlas.graph.changed", {"edge_count": edge_count, "cluster_count": cluster_count, "reason": f"unlink:{relation}"})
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
