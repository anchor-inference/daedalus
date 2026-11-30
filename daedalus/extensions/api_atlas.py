"""The routes of the Atlas mode: drops, the wiki, the raw bytes, the graph, the hygiene and the sidebar's status.

Every route here is the mode itself, used by the operator, so every read passes ``include_sensitive=True``:
the Sensitive Shield is for every *other* caller (the ``@atlas`` bridge, a shared session, an export
without the flag). None of these routes is on a live link's or the side panel's route list, so neither
door can reach them.

The shapes are the app's contract (``miniapp/src/atlas/types.ts``, and the browser stub that answers like
this module). The store's dictionaries are sent as the store returns them; a list drops the heavy fields.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import io
import logging
import re
from collections.abc import AsyncIterator, Callable, Iterator, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from PIL import Image, ImageOps
from pydantic import BaseModel, ConfigDict, Field

from daedalus.atlas.ingest import DropRefused
from daedalus.atlas.markdown import WIKILINK_RE, MarkdownError, ensure_vault_layout
from daedalus.atlas.model import NodeFilter, SplitPart
from daedalus.extensions.api_atlas_telegram import telegram_services
from daedalus.extensions.atlas import CLARIFY_LABELS, AtlasService, DropFile, atlas_service
from daedalus.host.filesystem import write_untranslated
from daedalus.stores.atlas import AtlasConflict, AtlasError, AtlasNotFound, RawItemResult, raw_name

if TYPE_CHECKING:
    from daedalus.app import Application

logger = logging.getLogger(__name__)

NODE_ROW_DROP = ("body_md", "frontmatter", "file_hash", "deleted_at")
REVISION_LIST_DROP = ("prev_body_md", "prev_frontmatter")
GRAPH_LIMIT = 3000
THUMB_EDGE = 480
LOG_ENTRIES = 400
DROP_SOURCES = ("app", "quick", "desk")
"""Where a drop was made: the drops page, the in-app quick capture, the desktop Quick Drop window."""

STEP_VIEW = {
    "queued": ("store", "RawStore", "Kept in raw/"),
    "extracting": ("extract", "MediaAnalyze", "Reading the drop"),
    "resolving": ("resolve", "WikiSearch", "Looking for the pages it is about"),
    "compiling": ("compile", "WikiCreate", "Writing the pages"),
    "applying": ("link", "GraphLink", "Writing pages and links"),
    "done": ("index", "WikiPatch", "Done"),
    "clarify": ("clarify", "BridgeCalendar", "A question for you"),
    "answered": ("clarify", "", "Answered"),
    "retry": ("retry", "", "Tried again"),
    "undo": ("undo", "", "Changes of this drop undone"),
    "batched": ("compile", "WikiCreate", "Filed together with the day's other messages"),
    "failed": ("failed", "", "Failed"),
    "kept": ("kept", "RawStore", "Kept unread"),
}
"""How the pipeline's own steps are shown in the drop's trace. The pipeline records what it did in its
terms (``extracting``, ``compiling``); the page draws a tool chip and a sentence per step."""


def refusal(status: int, code: str, reason: str) -> HTTPException:
    """An Atlas route's refusal: a stable ``code`` the app words in the operator's language, and the host's own
    ``reason`` for a log or a developer. The reason was what the page showed — "Atlas node not found: <slug>"."""
    return HTTPException(status, {"code": code, "reason": reason})


def refused(exc: Exception) -> HTTPException:
    if isinstance(exc, DropRefused):
        return refusal(413, "atlas.too_large", str(exc))
    if isinstance(exc, AtlasError):
        return refusal(exc.status, exc.code, str(exc))
    return refusal(400, "atlas.refused", str(exc))


@contextlib.contextmanager
def _answering() -> Iterator[None]:
    """Map the store's errors to statuses: absent 404, conflict 409, too large 413, any other refusal 400."""
    try:
        yield
    except (AtlasError, MarkdownError) as exc:
        raise refused(exc) from None


def node_row(node: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in node.items() if k not in NODE_ROW_DROP}


def lite(node: Mapping[str, Any]) -> dict[str, Any]:
    return {"slug": node["slug"], "title": node["title"], "kind": node["kind"], "sensitivity": node["sensitivity"]}


def raw_view(raw: RawItemResult, *, full: bool = False) -> dict[str, Any]:
    """A raw item with the two fields the app reads beside the store's: the original name and its URL."""
    out = raw.to_dict()
    out["name"] = raw_name(raw.path)
    out["url"] = f"/api/atlas/raw/{raw.id}"
    if not full:
        out["extracted_text"] = raw.extracted_text[:400]
        out.pop("ocr_json", None)
    return out


def trace_view(drop: Mapping[str, Any]) -> list[dict[str, Any]]:
    entries = [e for e in drop.get("trace") or [] if isinstance(e, Mapping)]
    out = []
    running = drop.get("status") in ("queued", "processing")
    for index, entry in enumerate(entries):
        step = str(entry.get("step") or "")
        shown, tool, text = STEP_VIEW.get(step, (step, "", step))
        if step == "extracting" and isinstance(entry.get("reading"), Mapping) and entry["reading"].get("form") == "link":
            tool = "WebClip"
        if step == "failed" and entry.get("error"):
            text = str(entry["error"])
        if step == "compiling" and isinstance(entry.get("candidates"), list):
            text = f"Found {len(entry['candidates'])} related pages; writing"
        if step == "done" and entry.get("batch") and entry.get("episode"):
            text = f"Filed with {entry.get('filed_with', 0)} others in [[{entry['episode']}]]"
        if step == "undo" and entry.get("batch"):
            text = f"Undone with its batch of {int(entry.get('with') or 0) + 1}"
        last = index == len(entries) - 1
        status = "failed" if step == "failed" else "running" if last and running else "done"
        # A kept step names its page too, but its line is the app's own sentence, not the page's title.
        slug = entry.get("episode") if step == "done" and entry.get("batch") else entry.get("slug") if step != "kept" else None
        out.append({"step": shown, "tool": tool, "status": status, "text": text, "slug": slug,
                    "at": entry.get("at"), "ms": entry.get("ms")})
    return out


def clarification_view(drop: Mapping[str, Any]) -> dict[str, Any] | None:
    waiting = drop.get("clarification")
    if not isinstance(waiting, Mapping):
        return None
    reasons = list(waiting.get("reasons") or [])
    proposal = waiting.get("proposal") if isinstance(waiting.get("proposal"), Mapping) else {}
    dates = [d for d in proposal.get("dates") or [] if isinstance(d, Mapping)]
    if waiting.get("filed"):
        # Filed already: only whether the date also goes into the calendar is open.
        ids = ["calendar", "wiki"]
    elif "date" in reasons:
        ids = ["calendar", "wiki", "discard"]
    else:
        ids = ["apply", "discard"]
    return {
        "question": str(waiting.get("question") or ""),
        "options": [{"id": i, "label": CLARIFY_LABELS[i]} for i in ids],
        "free_text": True,
        "default": ids[0],
        "context": {"date": str(dates[0].get("date"))} if dates else {},
        "answered": waiting.get("answered"),
        "reasons": reasons,
    }


def _small_text(path: Path, limit: int = 4096) -> str:
    try:
        with path.open("rb") as handle:
            return handle.read(limit).decode("utf-8", "replace").strip()
    except OSError:
        return ""


async def drop_view(service: AtlasService, drop: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(drop)
    out["trace"] = trace_view(drop)
    out["clarification"] = clarification_view(drop)
    # A typed note and a dropped link are kept as raw items (``note.txt``, ``link.url``) so the pipeline
    # reads every drop the same way, but they are the operator's words, not files: the card showed a
    # "note.txt, 53 B" tile and no text at all. They come back as the drop's words instead.
    words = str(drop.get("author_input") or "")
    raws = []
    for raw in await service.drop_raws(drop, include_sensitive=True):
        if (raw.ocr_json or {}).get("form") == "text" or raw.mime == "text/uri-list":
            if not words:
                # A link's own file is its address; its extracted text is the copy of the page it points at.
                words = _small_text(service.vault_dir / raw.path) if raw.mime == "text/uri-list" else raw.extracted_text
            continue
        raws.append(raw_view(raw))
    out["author_input"] = words
    out["raws"] = raws
    entries = list(drop.get("created_nodes") or [])
    slugs = [e.removeprefix("patched:") for e in entries]
    found = await service.store.node_lites(slugs, include_sensitive=True)
    nodes = []
    versions = {}
    for slug in slugs:
        if slug in found:
            node = await service.store.get_node(slug, include_sensitive=True)
            versions[slug] = node["version"] if node else 0
    for entry, slug in zip(entries, slugs, strict=True):
        action = "patched" if entry.startswith("patched:") else "created"
        if slug in found:
            nodes.append({"slug": slug, "title": found[slug]["title"], "kind": found[slug]["kind"], "action": action, "version": versions.get(slug, 0)})
        else:
            nodes.append({"slug": slug, "title": slug, "kind": "thought", "action": action, "version": 0, "deleted": True})
    out["nodes"] = nodes
    out["created_nodes"] = slugs
    # Why a drop was kept as a page without being read, for the card's note and its "Read again"; the app
    # words it from ``reason`` in the operator's language, ``detail`` is the reader's own message.
    kept = next((e for e in reversed(drop.get("trace") or []) if isinstance(e, Mapping) and e.get("step") == "kept"), None)
    out["unread"] = ({"reason": str(kept.get("reason") or ""), "detail": str(kept.get("error") or ""), "slug": kept.get("slug")}
                     if kept is not None and drop.get("step") == "kept" else None)
    # Which model read the drop and what that cost, for the card's quiet line; summed by the pipeline from
    # the calls themselves, the same rows Usage books under ``atlas.*``.
    spent = next((e.get("spend") for e in reversed(drop.get("trace") or []) if isinstance(e, Mapping) and isinstance(e.get("spend"), Mapping)), None)
    out["spend"] = dict(spent) if spent else None
    # His own drop of something he had deleted for good: filed again, with when he had deleted it for a quiet note.
    first = (drop.get("trace") or [{}])[0] if drop.get("trace") else {}
    out["revived"] = str(first.get("revived") or "") if isinstance(first, Mapping) else ""
    out["imported"] = bool((drop.get("trace") or [{}])[0].get("import") or (drop.get("trace") or [{}])[0].get("untrusted")) if drop.get("trace") else False
    return out


def _excerpt(body: str, limit: int = 280) -> str:
    text = WIKILINK_RE.sub(lambda m: (m.group(3) or m.group(1)).strip(), body)
    text = re.sub(r"[`*_>#~]+", "", text)
    return " ".join(line.strip(" -") for line in text.splitlines() if line.strip())[:limit]


def _snippet(node: Mapping[str, Any], query: str) -> str:
    """The words around the first query word found, bracketed for the app to bold."""
    words = [w for w in re.findall(r"\w+", query.lower()) if w]
    for field in ("title", "summary", "body_md"):
        text = _excerpt(str(node.get(field) or ""), 100_000) if field == "body_md" else str(node.get(field) or "")
        folded = text.lower()
        for word in words:
            at = folded.find(word)
            if at >= 0:
                start = max(0, at - 40)
                end = min(len(text), at + len(word) + 60)
                return ("…" if start else "") + text[start:at] + "[" + text[at:at + len(word)] + "]" + text[at + len(word):end] + ("…" if end < len(text) else "")
    return str(node.get("summary") or "")[:120]


# -- bodies ---------------------------------------------------------------------------------------


class ClarifyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    option: str | None = None
    text: str = Field(default="", max_length=20_000)


class NewNode(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=300)
    kind: str = "thought"
    body_md: str = ""
    summary: str = ""
    aliases: list[str] = Field(default_factory=list)
    cluster_id: str | None = None
    sensitivity: str = "normal"
    raw_refs: list[str] = Field(default_factory=list)


class NodePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int
    reason: str = "edited by the operator"
    title: str | None = None
    kind: str | None = None
    body_md: str | None = None
    summary: str | None = None
    aliases: list[str] | None = None
    cluster_id: str | None = None
    sensitivity: str | None = None
    confidence: float | None = Field(default=None, ge=0, le=1)
    frontmatter: dict[str, Any] | None = None


class ReshapePart(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=300)
    kind: str = ""
    summary: str = ""
    body_md: str = ""
    sections: list[str] = Field(default_factory=list)


class EnrichBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slugs: list[str] = Field(default_factory=list, max_length=200)
    limit: int = Field(default=20, ge=1, le=200)


class ReshapeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    op: Literal["rename", "move", "set_kind", "split", "archive", "restore"]
    reason: str = Field(min_length=1, max_length=2000)
    title: str | None = None
    parent: str | None = None
    kind: str | None = None
    parts: list[ReshapePart] = Field(default_factory=list)
    expected_version: int | None = None


class UndoBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revision_id: str | None = None


class MergeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target: str = Field(min_length=1)
    reason: str = "merged by the operator"


class SchemaBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    body: str = Field(max_length=1_000_000)


class EdgeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    from_slug: str
    to_slug: str
    relation: str
    why: str
    confidence: float = Field(default=0.9, ge=0, le=1)


class ResolveBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["keep_old", "accept_new", "keep_both", "merge", "link", "delete", "confirm", "archive", "dismiss"] = "dismiss"
    status: Literal["resolved", "dismissed"] = "resolved"
    target: str | None = None
    relation: str | None = None
    why: str = Field(default="", max_length=2000)


# -- the routes -----------------------------------------------------------------------------------


def register(api: FastAPI, app: Application, auth: Callable[..., Any]) -> None:
    def service() -> AtlasService:
        found = atlas_service(app)
        if found is None:
            raise refusal(404, "atlas.off", "The Atlas mode is switched off")
        return found

    # -- status

    @api.get("/api/atlas/status")
    async def atlas_status(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        s = service()
        counts = await s.store.counts(include_sensitive=True)
        drops = await s.store.count_drops()
        lint = await s.store.list_lint_page(status="open", limit=100_000)
        compiling = drops.get("queued", 0) + drops.get("processing", 0)
        asking = drops.get("needs_clarification", 0)
        # Only a real question needs the operator; a conflict the wiki found is an entry of its journal.
        needs = asking
        failed_recent = await s.store.list_drops(status="failed", limit=1)
        state = "needs_you" if needs else "compiling" if compiling else "idle"
        recent, _total = await s.store.list_node_page(include_sensitive=True, limit=8)
        clusters = await s.store.list_clusters()
        return {
            "counts": {"nodes": counts["nodes"], "edges": counts["edges"], "raws": counts["raws"], "drops_open": compiling + asking,
                       "needs_you": needs, "lint_open": len(lint), "clusters": counts["clusters"]},
            "kinds": counts["kinds"],
            "archivist": {"state": state, "compiling": compiling, "needs_you": needs,
                          "detail": failed_recent[0]["error"] if state == "idle" and failed_recent and failed_recent[0]["error"] else ""},
            "clusters": clusters[:12],
            "recent": [{**lite(n), "updated_at": n["updated_at"]} for n in recent],
            "sources": {"telegram": await _telegram_state(app), "calendar": await _calendar_state(app)},
            "compile": await s.compile_view(),
        }

    # -- compiling: its models, its spend, its queue

    @api.get("/api/atlas/compile")
    async def atlas_compile(job: str = "", _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        return await service().compile_view(job=job)

    @api.post("/api/atlas/compile/pause")
    async def atlas_compile_pause(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        return await service().pause_compiling()

    @api.post("/api/atlas/compile/continue")
    async def atlas_compile_continue(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        return await service().continue_compiling()

    @api.get("/api/atlas/compile/estimate")
    async def atlas_compile_estimate(messages: int = Query(0, ge=0, le=10_000_000), _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        return await service().estimate(messages)

    @api.post("/api/atlas/settle", status_code=202)
    async def atlas_settle(job: str = "", _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Start the settle pass over one import's pages, or over the pages filed in doubt; the journal says what it did."""
        s = service()
        s.in_background(s.settle(job=job), "settle")
        return {"started": True}

    @api.post("/api/atlas/nodes/retitle")
    async def atlas_nodes_retitle(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Re-read titles: every page titled by a stored file's path gets the name of what the file is."""
        return {"changed": await service().retitle()}

    @api.post("/api/atlas/drops/file-all")
    async def atlas_drops_file_all(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Every drop waiting on a question filed as proposed, each page marked to be confirmed."""
        return {"filed": await service().file_waiting()}

    # -- drops

    @api.get("/api/atlas/drops")
    async def atlas_drops(status: str | None = None, limit: int = Query(50, ge=1, le=200), before: str | None = None,
                          _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        s = service()
        rows = await s.list_drops(status=status or None, limit=limit + 1, before=before or None)
        page = rows[:limit]
        return {"items": [await drop_view(s, d) for d in page], "next": page[-1]["created_at"] if len(rows) > limit else None}

    @api.post("/api/atlas/drops", status_code=201)
    async def atlas_drop_post(request: Request, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        s = service()
        config = s.config
        per_file = config.max_file_mb * 1024 * 1024
        total_limit = config.max_drop_mb * 1024 * 1024
        declared = request.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > total_limit + 64 * 1024:
            raise HTTPException(413, f"A drop takes at most {config.max_drop_mb} MB in all")
        text, client_id, source = "", "", "app"
        files: list[DropFile] = []
        kind = request.headers.get("content-type", "")
        if kind.startswith("multipart/form-data"):
            form = await request.form(max_files=64, max_fields=16, max_part_size=1024 * 1024)
            total = 0
            for name, value in form.multi_items():
                if isinstance(value, str):
                    if name == "text":
                        text = value
                    elif name == "client_id":
                        client_id = value[:120]
                    elif name == "source":
                        source = value
                    continue
                if name != "files":
                    continue
                data = await value.read()
                total += len(data)
                if len(data) > per_file:
                    raise HTTPException(413, f"{value.filename or 'A file'} is larger than {config.max_file_mb} MB")
                if total > total_limit:
                    raise HTTPException(413, f"A drop takes at most {config.max_drop_mb} MB in all")
                files.append(DropFile(value.filename or "file", value.content_type or "application/octet-stream", data))
        else:
            with contextlib.suppress(Exception):
                body = await request.json()
                if isinstance(body, Mapping):
                    text = str(body.get("text") or "")
                    client_id = str(body.get("client_id") or "")[:120]
                    source = str(body.get("source") or "app")
        if source not in DROP_SOURCES:
            raise HTTPException(400, f"source must be one of {', '.join(DROP_SOURCES)}, not {source[:40]!r}")
        # A browser's multipart encoding sends a text field with CRLF line ends; kept as they came, every
        # line break of a multi-line drop was doubled in its page.
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        if not text.strip() and not files:
            raise HTTPException(400, "A drop needs text or a file")
        with _answering():
            drop_id = await s.submit_drop(text=text, files=files, source=source)
        drop = await s.get_drop(drop_id)
        assert drop is not None
        return {"drop": await drop_view(s, drop), "client_id": client_id}

    @api.get("/api/atlas/drops/{drop_id}")
    async def atlas_drop(drop_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        s = service()
        drop = await s.get_drop(drop_id)
        if drop is None:
            raise refusal(404, "atlas.not_found", "Drop not found")
        return await drop_view(s, drop)

    @api.post("/api/atlas/drops/{drop_id}/clarify")
    async def atlas_drop_clarify(drop_id: str, body: ClarifyBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        s = service()
        with _answering():
            drop = await s.answer_clarification(drop_id, option=body.option, text=body.text)
        answered = drop.get("answered")
        view = await drop_view(s, drop)
        if view["clarification"] is None and answered:
            view["clarification"] = {"question": "", "options": [], "free_text": False, "default": None, "context": {}, "answered": answered}
        elif view["clarification"] is not None:
            view["clarification"]["answered"] = answered
        return view

    @api.post("/api/atlas/drops/{drop_id}/read-again")
    async def atlas_drop_read_again(drop_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        s = service()
        with _answering():
            drop = await s.read_again(drop_id)
        return await drop_view(s, drop)

    @api.post("/api/atlas/drops/{drop_id}/retry")
    async def atlas_drop_retry(drop_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        s = service()
        with _answering():
            drop = await s.retry_drop(drop_id)
        return await drop_view(s, drop)

    @api.post("/api/atlas/drops/{drop_id}/undo")
    async def atlas_drop_undo(drop_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        s = service()
        with _answering():
            result = await s.undo_drop(drop_id)
        # A drop filed in a batch is undone with its batch; ``batch`` names the others, so the page can say so.
        return {"drop": await drop_view(s, result["drop"]), "undone": result["undone"], "batch": result.get("batch")}

    # -- nodes

    @api.get("/api/atlas/vocabulary")
    async def atlas_vocabulary(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """The kinds and relations in use, most used first; a synonym is listed with the word it stands for."""
        words = await service().store.vocabulary()
        return {
            "kinds": [{k: w[k] for k in ("word", "label_ru", "label_en", "count", "canonical", "status")} for w in words if w["axis"] == "kind"],
            "relations": [{k: w[k] for k in ("word", "label_ru", "label_en", "inverse", "count", "canonical", "status")}
                          for w in words if w["axis"] == "relation"],
        }

    @api.get("/api/atlas/nodes")
    async def atlas_nodes(kind: list[str] | None = Query(None), cluster: str | None = None, sensitivity: str | None = None,
                          q: str = "", sort: Literal["updated", "title"] = "updated", since: str | None = None,
                          limit: int = Query(200, ge=1, le=1000), offset: int = Query(0, ge=0), archived: int = 0,
                          role: Literal["", "episode", "overview", "filing", "profile"] | None = None, settled: int | None = None,
                          parent: str | None = None, period_from: str | None = None, period_to: str | None = None,
                          person: str | None = None, cursor: str | None = None,
                          _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        s = service()
        if any(v is not None for v in (role, settled, parent, period_from, period_to, person, cursor)):
            # The memory's own filters list newest first by cursor; the older listing keeps its offset and sort.
            f = NodeFilter(kinds=kind or None, role=role, parent=parent or None, settled=None if settled is None else bool(settled),
                           archived=bool(archived), period_from=period_from or None, period_to=period_to or None,
                           person=person or None, include_sensitive=True)
            page = await s.store.list_nodes_filtered(f, limit=limit, cursor=cursor or None)
            return {"items": [node_row(n) for n in page["items"]], "next": page["next"], "limit": limit}
        items, total = await s.store.list_node_page(kinds=kind or None, cluster_id=cluster or None, sensitivity=sensitivity or None,
                                                    title_filter=q, since=since or None, sort=sort, include_sensitive=True,
                                                    archived=bool(archived), limit=limit, offset=offset)
        return {"items": [node_row(n) for n in items], "total": total, "offset": offset, "limit": limit}

    @api.post("/api/atlas/nodes/{slug}/enrich")
    async def atlas_node_enrich(slug: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Look up again what a page filed before the lookups points at, and patch it (one compile call)."""
        with _answering():
            return await service().enrich_page(slug)

    @api.post("/api/atlas/enrich")
    async def atlas_enrich_many(body: EnrichBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """"Look these up" for several pages: the ones named, or the link-only pages, up to ``limit``, one after another."""
        s = service()
        slugs = body.slugs or await s.link_only_pages(body.limit)
        done = []
        for slug in slugs[: body.limit]:
            with contextlib.suppress(AtlasNotFound, AtlasConflict):
                done.append(await s.enrich_page(slug))
        return {"pages": done, "asked": len(slugs[: body.limit])}

    @api.post("/api/atlas/nodes/{slug}/reshape")
    async def atlas_node_reshape(slug: str, body: ReshapeBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Rename, move under a parent, re-label, split, archive with a reason or restore; 409 when the page
        changed since ``expected_version``."""
        s = service()
        with _answering():
            if body.op == "split":
                made = await s.store.split_node(slug, [SplitPart(title=p.title, kind=p.kind, body_md=p.body_md, summary=p.summary,
                                                                 sections=p.sections) for p in body.parts],
                                                actor="operator", reason=body.reason)
                node = await s.store.get_node(slug, include_sensitive=True)
                return {"node": node, "created": made}
            node = await s.store.reshape_node(slug, body.op, actor="operator", reason=body.reason, expected_version=body.expected_version,
                                              title=body.title, parent=body.parent, kind=body.kind)
        return {"node": node}

    @api.get("/api/atlas/people")
    async def atlas_people(query: str = "", cursor: str | None = None, limit: int = Query(50, ge=1, le=200),
                           _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """The person pages, the most recently mentioned first, each with a one-line summary and counts."""
        offset = int(cursor) if cursor and cursor.isdigit() else 0
        people = await service().store.people(query, include_sensitive=True)
        page = people[offset:offset + limit]
        return {"people": page, "next": str(offset + limit) if offset + limit < len(people) else None}

    @api.get("/api/atlas/timeline")
    async def atlas_timeline(from_: str = Query("0001-01-01", alias="from"), to: str = "9999-12-31",
                             level: Literal["day", "week", "month", "quarter", "arc"] | None = None, person: str | None = None,
                             _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """The episodes overlapping the window, earliest first."""
        found = await service().store.episodes(period_from=from_, period_to=to, level=level, person=person or None, include_sensitive=True)
        return {"episodes": [{k: v for k, v in e.items() if k != "sensitivity"} for e in found]}

    @api.post("/api/atlas/nodes/{slug}/restore")
    async def atlas_node_restore(slug: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Bring an archived page back into the listings, the search and the graph."""
        s = service()
        with _answering():
            return await s.restore_page(slug)

    @api.post("/api/atlas/nodes", status_code=201)
    async def atlas_node_create(body: NewNode, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        s = service()
        with _answering():
            return await s.create_page(title=body.title, kind=body.kind, body_md=body.body_md, summary=body.summary, aliases=body.aliases,
                                       cluster_id=body.cluster_id, sensitivity=body.sensitivity, raw_refs=body.raw_refs)

    @api.get("/api/atlas/nodes/{slug}")
    async def atlas_node(slug: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        s = service()
        with _answering():
            node = await s.read_page(slug, include_sensitive=True)
        if node is None:
            raise refusal(404, "atlas.not_found", f"Atlas node not found: {slug}")
        back, out = await s.store.edges_touching(slug, include_sensitive=True)
        others = [e["from_slug"] for e in back] + [e["to_slug"] for e in out]
        found = await s.store.node_lites([o for o in others if o != slug], include_sensitive=True)
        raws = []
        for ref in node["raw_refs"]:
            raw = await s.store.raw_by_ref(ref, include_sensitive=True)
            if raw is not None:
                raws.append(raw_view(raw))
        cluster = await s.store.get_cluster(node["cluster_id"]) if node["cluster_id"] else None
        return {"node": node, "backlinks": back, "outgoing": out, "neighbours": [lite(found[k]) for k in sorted(found)],
                "raws": raws, "cluster": cluster}

    @api.get("/api/atlas/nodes/{slug}/preview")
    async def atlas_node_preview(slug: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        s = service()
        with _answering():
            node = await s.read_page(slug, include_sensitive=True)
        if node is None:
            raise refusal(404, "atlas.not_found", f"Atlas node not found: {slug}")
        return {"slug": node["slug"], "title": node["title"], "kind": node["kind"], "summary": node["summary"],
                "cluster_id": node["cluster_id"], "sensitivity": node["sensitivity"], "updated_at": node["updated_at"],
                "excerpt": _excerpt(node["body_md"])}

    @api.patch("/api/atlas/nodes/{slug}")
    async def atlas_node_patch(slug: str, body: NodePatch, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        s = service()
        fields = body.model_dump(exclude_unset=True, exclude={"expected_version", "reason"})
        with _answering():
            return await s.edit_page(slug, expected_version=body.expected_version, reason=body.reason, **fields)

    @api.delete("/api/atlas/nodes/{slug}")
    async def atlas_node_delete(slug: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        with _answering():
            return await service().delete_page(slug)

    @api.post("/api/atlas/nodes/{slug}/undo")
    async def atlas_node_undo(slug: str, body: UndoBody | None = None, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        with _answering():
            return await service().undo_page(slug, body.revision_id if body else None)

    @api.get("/api/atlas/nodes/{slug}/revisions")
    async def atlas_node_revisions(slug: str, limit: int = Query(50, ge=1, le=500), _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        s = service()
        with _answering():
            items = await s.store.list_revisions(slug, limit=limit, include_sensitive=True)
        return {"items": [{k: v for k, v in r.items() if k not in REVISION_LIST_DROP} for r in items], "total": len(items)}

    @api.post("/api/atlas/nodes/{source}/merge")
    async def atlas_node_merge(source: str, body: MergeBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        with _answering():
            return await service().merge_pages(source, body.target, reason=body.reason)

    # -- vault files

    def _vault_file(s: AtlasService, name: str) -> Path:
        paths = ensure_vault_layout(s.vault_dir)
        return {"index.md": paths.index_path, "log.md": paths.log_path, "schema.md": paths.schema_path}[name]

    async def _file_answer(s: AtlasService, name: str) -> dict[str, Any]:
        path = _vault_file(s, name)
        updated = datetime.fromtimestamp(path.stat().st_mtime, UTC).isoformat(timespec="milliseconds") if path.exists() else None
        if name == "index.md":
            await s.store.refresh_index()
            return {"name": name, "body": await s.store.read_index_md(include_sensitive=True), "updated_at": updated, "editable": False}
        if name == "log.md":
            text = await s.store.read_log_md(include_sensitive=True)
            entries = [line for line in text.splitlines() if line.startswith("- ")]
            newest = list(reversed(entries))[:LOG_ENTRIES]
            return {"name": name, "body": "# Atlas Log\n\n" + "\n".join(newest), "updated_at": updated, "editable": False,
                    "truncated": len(entries) > LOG_ENTRIES}
        body = await asyncio.to_thread(path.read_text, encoding="utf-8")
        return {"name": name, "body": body, "updated_at": updated, "editable": True}

    @api.get("/api/atlas/files/{name}")
    async def atlas_file(name: Literal["index.md", "log.md", "schema.md"], _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        return await _file_answer(service(), name)

    @api.put("/api/atlas/files/{name}")
    async def atlas_file_put(name: Literal["index.md", "log.md", "schema.md"], body: SchemaBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        s = service()
        if name != "schema.md":
            raise HTTPException(405, f"{name} is written by the assistant")
        await asyncio.to_thread(write_untranslated, _vault_file(s, name), body.body)
        return await _file_answer(s, name)

    # -- export and the vault

    @api.get("/api/atlas/export")
    async def atlas_export(include_sensitive: int = 0, _: dict[str, Any] = Depends(auth)) -> StreamingResponse:
        s = service()
        data = await s.store.export_vault_zip(include_sensitive=bool(include_sensitive))

        async def chunks() -> AsyncIterator[bytes]:
            view = memoryview(data)
            for start in range(0, len(view), 256 * 1024):
                yield bytes(view[start:start + 256 * 1024])

        stamp = datetime.now(UTC).strftime("%Y-%m-%d")
        return StreamingResponse(chunks(), media_type="application/zip", headers={
            "Content-Disposition": f'attachment; filename="atlas-{stamp}.zip"', "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff", "Content-Length": str(len(data))})

    @api.get("/api/atlas/vault")
    async def atlas_vault(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        s = service()
        counts = await s.store.counts(include_sensitive=True)
        return {"path": str(s.vault_dir), "pages": counts["nodes"], "raws": counts["raws"], "bytes": counts["raw_bytes"]}

    # -- search and links

    @api.get("/api/atlas/search")
    async def atlas_search(q: str = "", kind: list[str] | None = Query(None), cluster: str | None = None,
                           limit: int = Query(12, ge=1, le=100), _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        s = service()
        if not q.strip():
            return {"items": [], "q": q}
        hits = await s.search(q, include_sensitive=True, kinds=kind or None, cluster_id=cluster or None, limit=limit)
        items = [{**node_row(n), "score": n.get("score"), "snippet": _snippet(n, q)} for n in hits]
        if len(items) < limit:
            # A half-typed word: FTS matches whole tokens, so a prefix of a title or alias is added after
            # the ranked hits.
            seen = {i["slug"] for i in items}
            needle = q.strip().lower().replace("ё", "е")
            for target in await s.store.link_targets(include_sensitive=True, with_archived=True):
                if len(items) >= limit:
                    break
                if target["slug"] in seen or (kind and target["kind"] not in kind):
                    continue
                names = [target["title"], *target["aliases"]]
                if any(n.lower().replace("ё", "е").startswith(needle) for n in names):
                    node = await s.store.get_node(target["slug"], include_sensitive=True)
                    if node is not None:
                        items.append({**node_row(node), "score": 0.0, "snippet": _snippet(node, q)})
        return {"items": items, "q": q}

    @api.get("/api/atlas/links")
    async def atlas_links(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        s = service()
        targets = await s.store.link_targets(include_sensitive=True, with_archived=True)
        newest = max((t["updated_at"] for t in targets), default="")
        version = hashlib.sha1(f"{newest}:{len(targets)}".encode()).hexdigest()[:16]
        return {"items": [{k: t[k] for k in ("slug", "title", "aliases", "kind", "sensitivity")} for t in targets], "version": version}

    # -- raw items

    @api.get("/api/atlas/raw")
    async def atlas_raws(source_kind: str | None = None, mime: Literal["image", "audio", "pdf", "other"] | None = None,
                         limit: int = Query(60, ge=1, le=500), offset: int = Query(0, ge=0),
                         _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        s = service()
        items, total = await s.store.list_raw_page(source_kind=source_kind or None, mime_group=mime, include_sensitive=True, limit=limit, offset=offset)
        return {"items": [raw_view(r) for r in items], "total": total, "offset": offset, "limit": limit}

    @api.get("/api/atlas/raw/{raw_id}/meta")
    async def atlas_raw_meta(raw_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        s = service()
        raw = await s.store.get_raw_item(raw_id, include_sensitive=True)
        if raw is None:
            raise HTTPException(404, "no such raw item")
        return {**raw_view(raw, full=True), "nodes": await s.store.nodes_citing_raw(raw, include_sensitive=True)}

    @api.get("/api/atlas/raw/{raw_id}", response_model=None)
    async def atlas_raw(raw_id: str, variant: Literal["thumb"] | None = None, download: int = 0,
                        _: dict[str, Any] = Depends(auth)) -> Response:
        s = service()
        raw = await s.store.get_raw_item(raw_id, include_sensitive=True)
        if raw is None:
            raise HTTPException(404, "no such raw item")
        # The path is the store's, never the client's: resolved and checked to stay inside the vault.
        vault = s.vault_dir.resolve()
        path = (vault / raw.path).resolve()
        if not path.is_relative_to(vault) or not path.is_file():
            raise HTTPException(404, "the file is gone from the vault")
        sensitive = await s.store.raw_is_sensitive_only(raw.id)
        headers = {"X-Content-Type-Options": "nosniff",
                   "Cache-Control": "no-store" if sensitive else "private, max-age=86400, immutable"}
        if sensitive:
            headers["X-Atlas-Sensitive"] = "1"
        name = raw_view(raw)["name"]
        if variant == "thumb":
            if not raw.mime.startswith("image/"):
                raise HTTPException(404, "no thumbnail for this kind of file")
            thumb = await asyncio.to_thread(_thumbnail, vault, raw.id, path)
            if thumb is None:
                raise HTTPException(404, "the picture could not be read")
            return FileResponse(thumb, media_type="image/jpeg", headers=headers)
        disposition = "attachment" if download else "inline"
        return FileResponse(path, media_type=raw.mime or "application/octet-stream", headers=headers,
                            content_disposition_type=disposition, filename=name)

    # -- graph

    @api.get("/api/atlas/graph")
    async def atlas_graph(mode: Literal["overview", "neighbourhood"] = "overview", focus: str | None = None,
                          depth: int = Query(2, ge=1, le=3), cluster: str | None = None, kind: list[str] | None = Query(None),
                          relation: list[str] | None = Query(None), limit: int = Query(1500, ge=1),
                          _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        s = service()
        cap = min(limit, GRAPH_LIMIT)
        only = None
        if mode == "neighbourhood":
            if not focus:
                raise HTTPException(400, "a neighbourhood needs a focus")
            with _answering():
                if await s.read_page(focus, include_sensitive=True) is None:
                    raise refusal(404, "atlas.not_found", f"Atlas node not found: {focus}")
                around = await s.neighbourhood(focus, include_sensitive=True, depth=depth, relations=relation or None, max_nodes=cap)
            ordered = sorted(around["nodes"], key=lambda n: n.get("distance", 0))
            only = [n["slug"] for n in ordered]
        view = await s.store.graph_view(kinds=kind or None, cluster_id=cluster or None, relations=relation or None, only=only,
                                        include_sensitive=True, limit=cap)
        view["edges"] = [{k: e[k] for k in ("id", "from_slug", "to_slug", "relation", "why", "confidence")} for e in view["edges"]]
        view["clusters"] = await s.store.list_clusters()
        view["focus"] = focus if mode == "neighbourhood" else None
        if mode == "neighbourhood":
            view["truncated"] = bool(around.get("truncated")) or view["truncated"]
        return view

    @api.post("/api/atlas/edges", status_code=201)
    async def atlas_edge_create(body: EdgeBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        with _answering():
            return await service().link(body.from_slug, body.to_slug, body.relation, body.why, confidence=body.confidence)

    @api.delete("/api/atlas/edges/{edge_id}")
    async def atlas_edge_delete(edge_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        s = service()
        edge = await s.store.get_edge(edge_id)
        if edge is None:
            raise refusal(404, "atlas.not_found", "no such edge")
        return {"deleted": await s.unlink(edge["from_slug"], edge["to_slug"], edge["relation"])}

    @api.post("/api/atlas/clusters/recompute", status_code=202)
    async def atlas_clusters_recompute(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        s = service()
        s.in_background(s.recompute_clusters(), "clusters")
        return {"started": True}

    @api.get("/api/atlas/clusters")
    async def atlas_clusters(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        return {"items": await service().store.list_clusters()}

    # -- hygiene

    async def issue_view(s: AtlasService, issue: dict[str, Any]) -> dict[str, Any]:
        """The issue with the payload the screen reads (the contract's names beside the checks' own)."""
        payload = dict(issue["payload"] or {})
        primary = await s.store.get_node(issue["primary_slug"], include_sensitive=True)
        secondary = await s.store.get_node(issue["secondary_slug"], include_sensitive=True) if issue["secondary_slug"] else None
        if issue["kind"] == "conflict":
            payload.setdefault("claim_a", payload.get("existing") or (primary or {}).get("summary") or "")
            payload.setdefault("claim_b", payload.get("incoming") or (secondary or {}).get("summary") or payload.get("why") or "")
        elif issue["kind"] == "stale":
            payload.setdefault("fact", (primary or {}).get("summary") or (primary or {}).get("title") or "")
            payload.setdefault("as_of", payload.get("date") or ((primary or {}).get("updated_at") or "")[:10])
        elif issue["kind"] == "orphan" and issue["status"] == "open" and "suggested" not in payload:
            payload["suggested"] = await s.suggest_links(issue["primary_slug"])
        elif issue["kind"] == "duplicate":
            payload.setdefault("similarity", 1.0 if payload.get("signal") == "title" and "same" in str(payload.get("reason")) else payload.get("similarity", 0))
            payload.setdefault("shared_aliases", sorted(set((primary or {}).get("aliases") or []) & set((secondary or {}).get("aliases") or [])))
        return {**issue, "payload": payload}

    @api.get("/api/atlas/lint")
    async def atlas_lint(status: Literal["open", "resolved", "dismissed", "all"] = "open", kind: str | None = None,
                         limit: int = Query(100, ge=1, le=1000), _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        s = service()
        items = await s.store.list_lint_page(status=None if status == "all" else status, kind=kind or None, limit=limit)
        open_counts = await s.store.open_lint_counts()
        counts = {"open": sum(open_counts.values()), **{k: open_counts.get(k, 0) for k in ("conflict", "orphan", "duplicate", "stale")}}
        return {"items": [await issue_view(s, i) for i in items], "counts": counts, "run": dict(s.lint_run)}

    @api.post("/api/atlas/lint/run", status_code=202)
    async def atlas_lint_run(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        s = service()
        if not s.lint_run["running"]:
            s.in_background(s.run_lint(), "lint")
        return {"started": True}

    @api.post("/api/atlas/lint/{issue_id}/resolve")
    async def atlas_lint_resolve(issue_id: str, body: ResolveBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        s = service()
        with _answering():
            result = await s.resolve_issue(issue_id, action=body.action, status=body.status, target=body.target, relation=body.relation, why=body.why)
        issue = result["issue"]
        names = await s.store.node_lites([n for n in (issue["primary_slug"], issue["secondary_slug"]) if n], include_sensitive=True)
        issue = {**issue, "primary_title": names.get(issue["primary_slug"], {}).get("title", issue["primary_slug"]),
                 "secondary_title": names.get(issue["secondary_slug"], {}).get("title", issue["secondary_slug"]) if issue["secondary_slug"] else None}
        return {"issue": issue, "changed": result["changed"]}

    @api.post("/api/atlas/vault/reindex", status_code=202)
    async def atlas_vault_reindex(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        s = service()
        s.in_background(s.reindex(), "reindex")
        return {"started": True}

    @api.get("/api/atlas/serendipity")
    async def atlas_serendipity(limit: int = Query(2, ge=1, le=10), _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        s = service()
        picks = await s.serendipity(include_sensitive=True, count=limit)
        items = []
        for pick in picks:
            node = await s.store.get_node(str(pick.get("slug") or ""), include_sensitive=True)
            if node is None:
                continue
            related_slug = pick.get("related_to")
            related = await s.store.get_node(str(related_slug), include_sensitive=True) if related_slug else None
            items.append({"node": node_row(node), "because": str(pick.get("why") or ""),
                          "related": lite(related) if related else None})
        return {"items": items}

    # The Archivist's chat (``/api/atlas/chat``) is registered by the Archivist's own module.


def _thumbnail(vault: Path, raw_id: str, source: Path) -> Path | None:
    """A JPEG no wider than :data:`THUMB_EDGE`, made once and kept beside the raw items."""
    target = vault / "raw" / ".thumbs" / f"{raw_id}.jpg"
    if target.is_file():
        return target
    try:

        with Image.open(source) as image:
            image = ImageOps.exif_transpose(image)
            image.thumbnail((THUMB_EDGE, THUMB_EDGE * 4))
            if image.mode not in ("RGB", "L"):
                image = image.convert("RGB")
            buffer = io.BytesIO()
            image.save(buffer, "JPEG", quality=82)
    except Exception:  # noqa: BLE001 — a picture Pillow cannot read gets the file tile instead
        logger.info("no thumbnail for raw item %s", raw_id, exc_info=True)
        return None
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    tmp.write_bytes(buffer.getvalue())
    tmp.replace(target)
    return target


async def _telegram_state(app: Application) -> str:
    try:
        services = telegram_services(app)
        row = await services.account.session_row()
    except Exception:  # noqa: BLE001 — the sidebar shows the source as off rather than failing the status
        return "off"
    if row is None:
        return "off"
    if row.get("status") == "error":
        return "error"
    return "importing" if services.importer.running_job_id() else "active"


async def _calendar_state(app: Application) -> str:
    try:
        row = await app.db.fetchone("SELECT status FROM calendar_accounts WHERE kind = 'google_session' ORDER BY created_at DESC LIMIT 1")
    except Exception:  # noqa: BLE001 — an older calendar schema or none: the source is off
        return "off"
    if row is None:
        return "off"
    return "ok" if row["status"] == "ok" else "reauth_required"


__all__ = ["drop_view", "node_row", "raw_view", "register"]
