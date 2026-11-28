"""The Atlas mode in the running host: one :class:`AtlasService` that the routes and the Archivist's tools share.

There is exactly one store per application, because the store's vault lock is what keeps two writers from
interleaving a page file and its row; a second store over the same vault (an importer that built its own,
a tool that opened one) would race the first. Everything Atlas does in the host goes through the service
held at ``app.extensions["atlas"]``.

The service owns the drop queue. A drop is kept at once (the caller waits only for the bytes to be on disk)
and compiled by a small pool of workers: an import of ten thousand Telegram messages queues ten thousand
drops and still makes at most ``[atlas] concurrent_drops`` model calls at a time.

With ``[atlas] enabled = false`` nothing is started and :func:`atlas_service` answers None, so the routes
answer 404 and the tools are not offered. With no model configured the pipeline falls back to its rule
compiler: each drop becomes one page that waits for the operator to confirm it.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import secrets
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from daedalus.atlas import graph as atlas_graph
from daedalus.atlas import lint as atlas_lint
from daedalus.atlas.crypto import AtlasCipher, key_path_for
from daedalus.atlas.embeddings import refresh_page
from daedalus.atlas.ingest import AtlasIngest, DropRefused, Source
from daedalus.atlas.markdown import reconcile_vault, watch_vault
from daedalus.stores.atlas import AtlasConflict, AtlasError, AtlasNotFound, AtlasStore, RawItemResult

if TYPE_CHECKING:
    from daedalus.app import Application
    from daedalus.config import AtlasConfig

logger = logging.getLogger(__name__)

HOOK = "atlas"

AUDIO_PREFIX = "audio/"
_LONE_URL = re.compile(r"^https?://\S+$", re.IGNORECASE)

CLARIFY_LABELS = {
    "apply": "Apply as proposed",
    "calendar": "Yes, remind me",
    "wiki": "Only in the wiki",
    "recompile": "Think again with my note",
    "discard": "Discard",
}
"""Labels of the answers a waiting drop offers. The app translates by ``id`` and shows the label only for
an id it does not know."""


@dataclass(frozen=True, slots=True)
class DropFile:
    """One file of a drop as the caller received it: the bytes, the name the operator gave it and its type."""

    name: str
    mime: str
    data: bytes


def drop_files_of(drop: Mapping[str, Any]) -> list[str]:
    """Every raw item id a drop is made of, its first file first. The store keeps one ``raw_id``; the rest
    are named by the drop's first trace entry, which the service writes when it keeps the drop."""
    ids: list[str] = [drop["raw_id"]] if drop.get("raw_id") else []
    trace = drop.get("trace") or []
    if trace and isinstance(trace[0], Mapping):
        ids += [str(i) for i in trace[0].get("files") or [] if i]
    return list(dict.fromkeys(ids))


class AtlasService:
    """The mode's one entry point: drops, the wiki, the graph and the hygiene, for routes and tools alike.

    Every read takes ``include_sensitive`` explicitly and has no default, so a caller outside the mode
    cannot forget the shield by omission: the routes of the mode pass True, the ``@atlas`` bridge False."""

    def __init__(
        self,
        store: AtlasStore,
        ingest: AtlasIngest,
        *,
        config: Callable[[], AtlasConfig],
        cipher: AtlasCipher | None = None,
        concurrency: int = 2,
        watch: bool = True,
    ) -> None:
        self.store = store
        self.ingest = ingest
        self.cipher = cipher
        self._config = config
        self.concurrency = max(1, concurrency)
        self.watch = watch
        self._queue: asyncio.Queue[str] = asyncio.Queue()
        self._queued: set[str] = set()
        self._compiling: set[str] = set()
        self._workers: list[asyncio.Task[None]] = []
        self._watcher: asyncio.Task[None] | None = None
        self._stop_watch = asyncio.Event()
        self._nightly: asyncio.Task[Any] | None = None
        self._background: set[asyncio.Task[Any]] = set()
        self._next_nightly: datetime | None = None
        self.last_nightly: dict[str, Any] | None = None

    @property
    def config(self) -> AtlasConfig:
        return self._config()

    @property
    def vault_dir(self) -> Path:
        return self.store.vault_dir

    # -- lifecycle --------------------------------------------------------------------------------

    async def start(self) -> None:
        """Lay out the vault, carry hand edits made while the host was down into the index, start the
        watcher and the workers, and queue every drop a restart interrupted."""
        await asyncio.to_thread(self.store.ensure_ready)
        try:
            stats = await reconcile_vault(self.store)
            logger.info("atlas vault reconciled: %s", stats)
        except Exception:  # noqa: BLE001 — a broken page file must not keep the mode from starting
            logger.warning("atlas vault could not be reconciled at start", exc_info=True)
        for _ in range(self.concurrency):
            self._workers.append(asyncio.create_task(self._work(), name="atlas-drop-worker"))
        if self.watch:
            self._stop_watch.clear()
            self._watcher = asyncio.create_task(self._watch(), name="atlas-vault-watch")
        await self.resume_drops()

    async def stop(self) -> None:
        """Stop the watcher, the workers and the nightly pass. A drop cut off mid-compile is marked failed
        by the pipeline and picked up again on the next start."""
        self._stop_watch.set()
        tasks = [*self._workers, *self._background]
        if self._nightly is not None:
            tasks.append(self._nightly)
        for task in tasks:
            task.cancel()
        if self._watcher is not None:
            with contextlib.suppress(asyncio.TimeoutError, asyncio.CancelledError):
                await asyncio.wait_for(asyncio.shield(self._watcher), timeout=3)
            if not self._watcher.done():
                self._watcher.cancel()
            tasks.append(self._watcher)
        await asyncio.gather(*tasks, return_exceptions=True)
        self._workers.clear()
        await self.store.refresh_index()

    async def _watch(self) -> None:
        try:
            await watch_vault(self.store, stop_event=self._stop_watch)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — without the watcher hand edits wait for the next start's reconcile
            logger.warning("atlas vault watcher stopped", exc_info=True)

    async def resume_drops(self) -> int:
        """Queue the drops left ``queued`` or ``processing`` (a restart cut them off). Returns how many."""
        rows = await self.store.list_interrupted_drops()
        for drop_id in rows:
            drop = await self.store.get_drop(drop_id)
            if drop is not None and drop["status"] in ("processing", "failed"):
                # The pipeline takes up only a queued or failed drop (so two workers never compile one
                # twice); a drop a restart cut off mid-compile is put back in the queue first, or it
                # would stay "processing" for ever.
                trace = [*drop["trace"], {"step": "retry", "reason": "restart", "at": datetime.now(UTC).isoformat(timespec="milliseconds")}]
                await self.store.update_drop(drop_id, status="queued", step="queued", trace=trace)
            self._enqueue(drop_id)
        return len(rows)

    def _enqueue(self, drop_id: str) -> None:
        if drop_id in self._queued:
            return
        self._queued.add(drop_id)
        self._queue.put_nowait(drop_id)

    async def _work(self) -> None:
        while True:
            drop_id = await self._queue.get()
            self._queued.discard(drop_id)
            self._compiling.add(drop_id)
            try:
                await self.ingest.process(drop_id)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 — one drop failing must not end the worker
                logger.warning("atlas drop %s could not be processed", drop_id, exc_info=True)
            finally:
                self._compiling.discard(drop_id)
                self._queue.task_done()

    async def drain(self) -> None:
        """Wait until every queued drop has been handled. For tests and the importer's end."""
        await self._queue.join()

    @property
    def compiling(self) -> int:
        """Drops waiting for a worker or being compiled now."""
        return len(self._queued) + len(self._compiling)

    # -- drops ------------------------------------------------------------------------------------

    async def submit_drop(self, *, text: str = "", files: Sequence[DropFile] = (), source: str = "app") -> str:
        """Keep a drop (a note, a link, one or several files with the operator's words) and queue it.
        Returns the drop id at once; the pages follow as ``atlas.drop.updated`` events."""
        clean = text.strip()
        if not files:
            if not clean:
                raise DropRefused("the drop is empty")
            url = clean if _LONE_URL.match(clean) else ""
            captured = await self.ingest.submit(text="" if url else clean, url=url, source=Source("drop", source))
            drop_id = str(captured.drop["id"])
        else:
            limit = self.ingest.max_bytes
            for item in files:
                if not item.data:
                    raise DropRefused(f"{item.name or 'the file'} is empty")
                if len(item.data) > limit:
                    raise DropRefused(f"{item.name or 'the file'} is {len(item.data)} bytes, past the {limit} a drop takes")
            drop_id = secrets.token_hex(6)
            raws: list[RawItemResult] = []
            for item in files:
                kind = "voice" if item.mime.startswith(AUDIO_PREFIX) else "drop"
                raws.append(await self.store.register_raw(item.data, kind, f"drop:{drop_id}", item.mime, item.name or "file"))
            await self.store.create_drop(
                drop_id=drop_id, raw_id=raws[0].id, author_input=clean, status="queued", step="queued",
                trace=[{"step": "queued", "files": [r.id for r in raws[1:]], "source": source,
                        "at": datetime.now(UTC).isoformat(timespec="milliseconds")}],
            )
        self._enqueue(drop_id)
        return drop_id

    async def submit_telegram(self, text: str, files: list[RawItemResult], source_kind: str, source_ref: str, when: datetime) -> str:
        """The Telegram importer's ``submit``: the files are already in the vault. The text is other
        people's words, so the drop is marked untrusted and the pipeline fences it before a model reads it;
        the stored drop keeps the original."""
        if not files and not text.strip():
            raise DropRefused("the message is empty")
        raw_id = files[0].id if files else None
        if raw_id is None:
            note = await self.store.register_raw(text.strip().encode("utf-8"), "tg", source_ref, "text/plain", "message.txt",
                                                 ocr_json={"form": "text"}, extracted_text=text.strip())
            raw_id = note.id
        drop = await self.store.create_drop(
            raw_id=raw_id, author_input=text.strip() if files else "", status="queued", step="queued",
            trace=[{"step": "queued", "files": [f.id for f in files[1:]], "source": source_ref, "untrusted": source_kind,
                    "at": when.isoformat()}],
        )
        self._enqueue(str(drop["id"]))
        return str(drop["id"])

    async def get_drop(self, drop_id: str) -> dict[str, Any] | None:
        """The drop as the store keeps it, or None."""
        return await self.store.get_drop(drop_id)

    async def list_drops(self, *, status: str | None = None, limit: int = 50, before: str | None = None) -> list[dict[str, Any]]:
        """Newest first; ``before`` is a ``created_at`` cursor."""
        return await self.store.list_drops(status=status, limit=limit, before=before)

    async def drop_raws(self, drop: Mapping[str, Any], *, include_sensitive: bool) -> list[RawItemResult]:
        """Every raw item a drop is made of, in the order it was dropped."""
        found: dict[str, RawItemResult] = {}
        for raw_id in drop_files_of(drop):
            raw = await self.store.get_raw_item(raw_id, include_sensitive=include_sensitive)
            if raw is not None:
                found[raw.id] = raw
        for raw in await self.store.list_raw_items(source_ref=f"drop:{drop['id']}", include_sensitive=include_sensitive):
            found.setdefault(raw.id, raw)
        return sorted(found.values(), key=lambda r: r.created_at)

    async def answer_clarification(self, drop_id: str, *, option: str | None = None, text: str = "") -> dict[str, Any]:
        """Answer a drop's question by one of its offered option ids, or by words (which compile it again
        with the words as the operator's note). 409 when the drop is not waiting."""
        note = text.strip()
        if option in (None, "") and note:
            answer: dict[str, Any] = {"action": "recompile", "note": note}
        elif option in ("apply", "calendar", None, ""):
            answer = {"action": "apply", "remind": True}
        elif option == "wiki":
            answer = {"action": "apply", "remind": False}
        elif option == "recompile":
            answer = {"action": "recompile", "note": note}
        elif option == "discard":
            answer = {"action": "discard"}
        else:
            raise AtlasError(f"unknown answer {option!r}")
        drop = await self.store.get_drop(drop_id)
        if drop is None:
            raise AtlasNotFound(f"Drop not found: {drop_id}")
        if drop["status"] != "needs_clarification":
            raise AtlasConflict(f"drop {drop_id} is {drop['status']}, not waiting for an answer")
        answered = {"option": option or None, "text": note, "at": datetime.now(UTC).isoformat(timespec="milliseconds")}
        task = asyncio.create_task(self.ingest.answer(drop_id, answer), name=f"atlas-answer-{drop_id}")
        self._background.add(task)
        task.add_done_callback(self._background.discard)
        # The answer is applied in the background (a recompile is a model call); the caller sees the drop
        # moving on with the answer recorded, as the contract's answer shape says.
        await asyncio.sleep(0)
        current = await self.store.get_drop(drop_id) or drop
        return {**current, "answered": answered}

    async def retry_drop(self, drop_id: str) -> dict[str, Any]:
        """Queue a failed drop again. 409 unless it failed."""
        drop = await self.store.get_drop(drop_id)
        if drop is None:
            raise AtlasNotFound(f"Drop not found: {drop_id}")
        if drop["status"] != "failed":
            raise AtlasConflict(f"drop {drop_id} is {drop['status']}; only a failed drop is retried")
        trace = [*drop["trace"], {"step": "retry", "at": datetime.now(UTC).isoformat(timespec="milliseconds")}]
        updated = await self.store.update_drop(drop_id, status="queued", step="queued", trace=trace, error="")
        self._enqueue(drop_id)
        return updated

    async def undo_drop(self, drop_id: str) -> dict[str, Any]:
        """Take back everything a drop changed: its new pages deleted, its patches undone to the revision
        before it, its edges unlinked. Returns ``{"drop", "undone": [{slug, action, version}]}``."""
        drop = await self.store.get_drop(drop_id)
        if drop is None:
            raise AtlasNotFound(f"Drop not found: {drop_id}")
        if drop["status"] in ("processing",) or drop_id in self._compiling:
            raise AtlasConflict(f"drop {drop_id} is still being compiled")
        raw_ids = drop_files_of(drop)
        undone: list[dict[str, Any]] = []
        for entry in drop["created_nodes"]:
            patched = entry.startswith("patched:")
            slug = entry.split(":", 1)[1] if patched else entry
            node = await self.store.get_node(slug, include_sensitive=True)
            if node is None:
                continue
            if patched:
                revision = await self.store.first_revision_of_raws(slug, raw_ids)
                if revision is None:
                    continue
                node = await self.store.undo_node(slug, revision)
                undone.append({"slug": slug, "action": "reverted", "version": node["version"]})
            else:
                node = await self.store.soft_delete_node(slug, actor="operator", reason=f"undo of drop {drop_id}")
                undone.append({"slug": slug, "action": "deleted", "version": node["version"]})
        for edge in await self.store.edges_of_raws(raw_ids):
            await atlas_graph.unlink(self.store, edge["from_slug"], edge["to_slug"], edge["relation"])
        trace = [*drop["trace"], {"step": "undo", "at": datetime.now(UTC).isoformat(timespec="milliseconds"), "undone": undone}]
        updated = await self.store.update_drop(drop_id, trace=trace, created_nodes=[])
        return {"drop": updated, "undone": undone}

    # -- the wiki ---------------------------------------------------------------------------------

    async def search(self, query: str, *, include_sensitive: bool, kinds: Sequence[str] | None = None,
                     cluster_id: str | None = None, limit: int = 12) -> list[dict[str, Any]]:
        """Ranked pages for a query: the store's hybrid search (words, aliases and, when the encoder is
        idle, meaning). Each result is a node dict plus ``score`` (higher is better)."""
        vector = None
        embedder = self.ingest.embedder
        if embedder is not None and query.strip():
            with contextlib.suppress(Exception):
                found = await embedder.vectors([query], query=True)
                vector = found[0] if found else None
        model = getattr(embedder, "model_id", None) if vector is not None else None
        return await self.store.search_hybrid(query, query_vector=vector, model=model, kinds=kinds, cluster_id=cluster_id,
                                              include_sensitive=include_sensitive, limit=limit)

    async def read_page(self, slug: str, *, include_sensitive: bool) -> dict[str, Any] | None:
        """One live page, or None (absent, deleted, or sensitive outside the mode)."""
        return await self.store.get_node(slug, include_sensitive=include_sensitive)

    async def create_page(self, *, title: str, kind: str = "thought", body_md: str = "", actor: str = "operator",
                          reason: str = "created by the operator", **fields: Any) -> dict[str, Any]:
        """A new page; ``fields`` are the store's ``create_node`` keywords."""
        node = await self.store.create_node(title=title, kind=kind, body_md=body_md, actor=actor, reason=reason, **fields)
        await self._embed(node["slug"])
        return node

    async def edit_page(self, slug: str, *, expected_version: int | None, actor: str = "operator",
                        reason: str = "edited by the operator", **fields: Any) -> dict[str, Any]:
        """Change a page; 409 when ``expected_version`` is not the current one."""
        node = await self.store.patch_node(slug, expected_version=expected_version, actor=actor, reason=reason, **fields)
        await self._embed(slug)
        return node

    async def delete_page(self, slug: str, *, actor: str = "operator", reason: str = "deleted by the operator") -> dict[str, Any]:
        """Soft-delete a page (its last revision undoes it)."""
        return await self.store.soft_delete_node(slug, actor=actor, reason=reason)

    async def undo_page(self, slug: str, revision_id: str | None = None) -> dict[str, Any]:
        """Undo a page's last change, or back to ``revision_id``."""
        return await self.store.undo_node(slug, revision_id)

    async def merge_pages(self, source: str, target: str, *, reason: str, actor: str = "operator") -> dict[str, Any]:
        """Merge ``source`` into ``target``; returns the target."""
        return await self.store.merge_nodes(source, target, reason, actor=actor)

    async def link(self, from_slug: str, to_slug: str, relation: str, why: str, *, confidence: float = 0.9) -> dict[str, Any]:
        """An edge between two pages, with the sentence that says why."""
        if not why.strip():
            raise AtlasError("a link says why it exists")
        return await self.store.link_nodes(from_slug, to_slug, relation, why.strip(), confidence)

    async def unlink(self, from_slug: str, to_slug: str, relation: str) -> bool:
        """Remove an edge; announces the graph change."""
        return await atlas_graph.unlink(self.store, from_slug, to_slug, relation)

    async def _embed(self, slug: str) -> None:
        with contextlib.suppress(Exception):
            await refresh_page(self.store, slug, self.ingest.embedder)

    # -- graph and hygiene ------------------------------------------------------------------------

    async def neighbourhood(self, slug: str, *, include_sensitive: bool, depth: int = 2,
                            relations: Sequence[str] | None = None, max_nodes: int = 200) -> dict[str, Any]:
        """The pages around one page: ``{root, nodes (with distance), edges, truncated}``."""
        return await atlas_graph.neighbourhood(self.store, slug, depth=depth, relations=relations,
                                               include_sensitive=include_sensitive, max_nodes=max_nodes)

    async def recompute_clusters(self) -> dict[str, Any]:
        """Recompute the communities; announces ``atlas.graph.changed`` with reason ``clusters``."""
        return await atlas_graph.recompute_communities(self.store)

    async def run_lint(self) -> dict[str, Any]:
        """The four checks now; announces ``atlas.lint.ready``."""
        result = await atlas_lint.run_lint(self.store, stale_days=self.config.stale_days, embedder=self.ingest.embedder)
        await self.store._announce("atlas.lint.ready", await atlas_lint.open_counts(self.store))
        return result

    async def resolve_issue(self, issue_id: str, *, action: str = "dismiss", status: str = "resolved") -> dict[str, Any]:
        """Act on a hygiene issue and close it: ``merge`` folds the second page into the first, ``link``
        writes the suggested edge, ``accept_new``/``keep_both``/``dismiss`` only close it. Returns
        ``{"issue", "changed": [{slug, action, version}]}``; the changes are ordinary revisions."""
        issue = await self.store.get_lint_issue(issue_id)
        if issue is None:
            raise AtlasNotFound(f"Lint issue not found: {issue_id}")
        changed: list[dict[str, Any]] = []
        primary, secondary = issue["primary_slug"], issue["secondary_slug"]
        if action == "merge":
            if not secondary:
                raise AtlasError("this issue names one page; there is nothing to merge")
            target = await self.store.merge_nodes(secondary, primary, f"merged from hygiene issue {issue_id}", actor="operator")
            changed.append({"slug": target["slug"], "action": "merged", "version": target["version"]})
        elif action == "link":
            suggested = [s for s in (issue["payload"].get("suggested") or []) if isinstance(s, Mapping)]
            to_slug = secondary or (str(suggested[0].get("slug")) if suggested else "")
            if not to_slug:
                raise AtlasError("this issue suggests no page to link to")
            relation = str(suggested[0].get("relation") or "mentions") if suggested else "mentions"
            why = str(suggested[0].get("why") or "") if suggested else ""
            edge = await self.store.link_nodes(primary, to_slug, relation, why or "Linked by the operator from the hygiene screen.")
            changed.append({"slug": edge["from_slug"], "action": "linked", "version": 0})
        resolved = await self.store.resolve_lint_issue(issue_id, status="dismissed" if action == "dismiss" else status)
        return {"issue": resolved, "changed": changed}

    async def serendipity(self, *, include_sensitive: bool, count: int = 2) -> list[dict[str, Any]]:
        """Forgotten pages worth seeing again, each with why."""
        return await atlas_lint.serendipity(self.store, count=count, include_sensitive=include_sensitive, embedder=self.ingest.embedder)

    async def nightly(self, now: datetime | None = None) -> dict[str, Any]:
        """The nightly hygiene in full: vectors, checks, clusters, serendipity. Returns its summary."""
        config = self.config
        summary = await atlas_lint.nightly(self.store, stale_days=config.stale_days, serendipity_count=config.serendipity_count,
                                           embedder=self.ingest.embedder, now=now)
        self.last_nightly = summary
        return summary

    async def tick(self, now: datetime) -> None:
        """Called by the scheduler's tick: start the nightly pass once its hour has come, never twice at once."""
        config = self.config
        if not config.nightly:
            self._next_nightly = None
            return
        local = now.astimezone()
        if self._next_nightly is None:
            self._next_nightly = atlas_lint.next_run(local, config.nightly_hour)
            return
        if local < self._next_nightly or (self._nightly is not None and not self._nightly.done()):
            return
        self._next_nightly = atlas_lint.next_run(local, config.nightly_hour)
        self._nightly = asyncio.create_task(self._run_nightly(), name="atlas-nightly")

    async def _run_nightly(self) -> None:
        try:
            await self.nightly()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — the next night tries again
            logger.warning("atlas nightly hygiene failed", exc_info=True)

    def in_background(self, work: Awaitable[Any], name: str) -> None:
        """Run a long operation (clusters, lint) after the route answered 202."""
        async def guarded() -> None:
            try:
                await work
            except Exception:  # noqa: BLE001 — the page learns of the end from the event, or of nothing
                logger.warning("atlas %s failed", name, exc_info=True)

        task = asyncio.create_task(guarded(), name=f"atlas-{name}")
        self._background.add(task)
        task.add_done_callback(self._background.discard)


def atlas_service(app: Application) -> AtlasService | None:
    """The application's Atlas service, or None when the mode is off or did not start."""
    found = app.extensions.get(HOOK)
    return found if isinstance(found, AtlasService) else None


def build_service(app: Application) -> AtlasService:
    """The service wired to the host: the bus's publish, the vault, the cipher, vision, speech, fetch, the
    conversation index's encoder and the compiling model of ``[atlas]``."""
    manager = app.manager
    assert manager is not None

    async def publish(event_type: str, payload: dict[str, Any]) -> None:
        await manager.bus.publish(event_type, payload)

    store = AtlasStore(app.db, app.settings.atlas_dir, publish=publish)
    ingest = AtlasIngest.for_host(store, manager, speech=app.speech, search=app.search)
    return AtlasService(
        store, ingest, config=lambda: app.config.atlas,
        cipher=AtlasCipher(key_path_for(app.settings.secrets_dir)),
        concurrency=app.config.atlas.concurrent_drops,
    )


async def install(app: Application) -> list[asyncio.Task[None]]:
    if not app.config.atlas.enabled:
        logger.info("atlas mode is switched off in the configuration")
        return []
    service = build_service(app)
    app.extensions[HOOK] = service
    await service.start()
    app.atlas_submit = service.submit_telegram  # type: ignore[attr-defined]
    scheduler = app.extensions.get("scheduler")
    periodic = getattr(scheduler, "periodic", None)
    if isinstance(periodic, list):
        periodic.append(service.tick)

    async def keeper() -> None:
        try:
            await asyncio.Event().wait()
        finally:
            await service.stop()

    return [asyncio.get_running_loop().create_task(keeper(), name="atlas")]


__all__ = ["HOOK", "AtlasService", "DropFile", "atlas_service", "build_service", "drop_files_of", "install"]
