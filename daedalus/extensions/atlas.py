"""The Atlas mode in the running host: one :class:`AtlasService` that the routes and the Archivist's tools share.

There is exactly one store per application, because the store's vault lock is what keeps two writers from
interleaving a page file and its row; a second store over the same vault (an importer that built its own,
a tool that opened one) would race the first. Everything Atlas does in the host goes through the service
held at ``app.extensions["atlas"]``.

The service owns the drop queue. A drop is kept at once (the caller waits only for the bytes to be on disk)
and compiled by a small pool of workers: an import of ten thousand Telegram messages queues ten thousand
drops and still makes at most ``[atlas] concurrent_drops`` model calls at a time.

With ``[atlas] enabled = false`` nothing is started and :func:`atlas_service` answers None, so the routes
answer 404 and the tools are not offered; :class:`AtlasSwitch` starts and stops the mode as the setting
changes, without a restart. With no model configured the pipeline falls back to its rule
compiler: each drop becomes one page that waits for the operator to confirm it.
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import json
import logging
import re
import secrets
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from daedalus.atlas import budget as atlas_budget
from daedalus.atlas import enrich as atlas_enrich
from daedalus.atlas import graph as atlas_graph
from daedalus.atlas import lint as atlas_lint
from daedalus.atlas import settle as atlas_settle
from daedalus.atlas import spend as atlas_spend
from daedalus.atlas.background import register_jobs
from daedalus.atlas.crypto import AtlasCipher, key_path_for
from daedalus.atlas.embeddings import refresh_page, refresh_stale
from daedalus.atlas.extract import LASTING_REASONS
from daedalus.atlas.ingest import (
    TELEGRAM_NAMES,
    AtlasIngest,
    Candidate,
    CompileRequest,
    DropRefused,
    Source,
    _live_slugs,
    _named_slugs,
    apply_proposal,
    batch_of,
    doubt_of,
    find_candidates,
    kinds_in_use,
    mark_unsettled,
    parse_proposal,
)
from daedalus.atlas.life import Life
from daedalus.atlas.markdown import reconcile_vault, watch_vault
from daedalus.atlas.model import NodeFilter
from daedalus.atlas.words import say
from daedalus.stores.atlas import AtlasConflict, AtlasError, AtlasNotFound, AtlasStore, RawItemResult, without_stored_id
from daedalus.stores.calendar import CalendarStore
from daedalus.stores.database import AFTERMATH_KEY

if TYPE_CHECKING:
    from daedalus.app import Application
    from daedalus.config import AtlasConfig

logger = logging.getLogger(__name__)

HOOK = "atlas"
STORE_KEY = "atlas_store"

AUDIO_PREFIX = "audio/"
ENRICH_PER_PASS = 10
"""Pages one settle pass looks up by itself; the Sources button asks for more at once when the operator wants it."""
OFFERED_KEY = "atlas.offered."
"""kv ``atlas.offered.<session id>``: the buttons under the assistant's latest answer in that conversation."""
ENRICH_TRIED_KEY = "atlas.enrich.tried"
"""kv: slug to the page's version when its lookups last read nothing, so an unreadable address is not fetched nightly."""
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


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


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
        chooser: Callable[[], Any] | None = None,
        vision: Callable[[], Any] | None = None,
    ) -> None:
        self.store = store
        self.ingest = ingest
        store.language = self.language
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
        self._background: set[asyncio.Task[Any]] = set()
        self.last_nightly: dict[str, Any] | None = None
        self._chooser = chooser
        self._vision = vision
        self._wake = asyncio.Event()
        self.life = Life(self, publish=self.store._announce)
        """The background jobs, registered by name by each part of the assistant that owns one."""
        register_jobs(self.life)
        self.timezone: Any = None
        """The operator's zone for "a day" and "the night"; None is the machine's, as the nightly hour always was."""
        self.presence: Callable[[], tuple[bool, str | None]] | None = None
        """Whether the operator is here now and since when he was away, for the morning's early brief."""
        self.host_budget_exceeded: Callable[[], bool] = lambda: False
        """The host's own daily cap (``BUDGET_EXCEEDED``), above every cap of the mode."""
        self.memory: Callable[[], Any] | None = None
        """The chats' long-term memory entries, read only by the profile job; None when there is none."""
        self.memory_paused: Callable[[], bool] = lambda: False
        self._batching = asyncio.Lock()
        self._claimed: set[str] = set()
        self._job_locks: dict[str, asyncio.Lock] = {}
        self._reading_ahead: dict[str, asyncio.Task[None]] = {}
        self._jobs_of: dict[str, str] = {}
        """The import job of each drop in a batch being formed or filed, for the job's lock."""
        self.pause: dict[str, Any] | None = None
        """Why compiling waits now (``operator``, ``no_model``, ``daily_cap``, ``import_cap``), or None while it runs."""
        self._finished: collections.deque[float] = collections.deque(maxlen=30)
        self._import_spent: dict[str, float] = {}
        self.lint_run: dict[str, Any] = {"running": False, "started_at": None, "checked": 0, "total": 0, "last_finished_at": None, "last_trigger": None}
        """The hygiene pass as the screen shows it: whether one runs, and when and why the last one ended."""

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
        try:
            await self.settle_aftermath()
        except Exception:  # noqa: BLE001 — what is left in kv is tried again at the next start
            logger.warning("atlas: the episodes written again over removed messages were not archived", exc_info=True)
        for _ in range(self.concurrency):
            self._workers.append(asyncio.create_task(self._work(), name="atlas-drop-worker"))
        if self.watch:
            self._stop_watch.clear()
            self._watcher = asyncio.create_task(self._watch(), name="atlas-vault-watch")
        try:
            converted = await self.file_waiting(blocking_only=True)
            if converted:
                logger.info("atlas: %d drops that waited on a question were filed in doubt", converted)
        except Exception:  # noqa: BLE001 — they stay waiting, and "file all without asking" still offers the way out
            logger.warning("atlas: imported questions not converted at start", exc_info=True)
        await self.resume_drops()

    async def settle_aftermath(self) -> dict[str, int]:
        """Archive what the migration found written again over messages the operator had removed (see
        ``AFTERMATH_KEY`` in the database module), through the store so each page's file, history and the
        decision are written as for any archive: the weeks first, then the days, and the days the night had
        moved under those weeks back under no parent. Forgets the list when done; a page he archived or
        changed meanwhile is passed over."""
        found = await self.store.kv_get(AFTERMATH_KEY)
        if not isinstance(found, dict):
            return {"archived": 0, "unmoved": 0}
        reason = say(self.language(), "archive.aftermath")
        done = {"archived": 0, "unmoved": 0}
        for slug in [str(s) for s in found.get("unmove") or []]:
            node = await self.store.get_node(slug, include_sensitive=True)
            if node is not None and not node["archived_at"] and node["parent_slug"] in (found.get("weeks") or []):
                await self.store.patch_node(slug, parent=None, reason="out from under a week written again over removed messages", actor="agent",
                                            expected_version=node["version"])
                done["unmoved"] += 1
        for slug in [*[str(s) for s in found.get("weeks") or []], *[str(s) for s in found.get("days") or []]]:
            node = await self.store.get_node(slug, include_sensitive=True)
            if node is None or node["archived_at"]:
                continue
            with contextlib.suppress(AtlasConflict, AtlasNotFound):
                await self.store.archive_node(slug, reason=reason, actor="operator")
                done["archived"] += 1
        await self.store.db.execute("DELETE FROM kv WHERE key = ?", (AFTERMATH_KEY,))
        logger.info("atlas: episodes written again over removed messages: %s", done)
        return done

    async def stop(self) -> None:
        """Stop the watcher, the workers and the nightly pass. A drop cut off mid-compile is marked failed
        by the pipeline and picked up again on the next start."""
        self._stop_watch.set()
        tasks = [*self._workers, *self._background]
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
            try:
                # The drop stays queued (and counted as waiting) while compiling is held: by the operator,
                # by a spend cap, or because no model may be used. Nothing is marked failed for it.
                await self._gate(drop_id)
                batch = await self._batch_for(drop_id)
            except asyncio.CancelledError:
                self._queue.task_done()
                raise
            except Exception:  # noqa: BLE001 — a batch that cannot be formed leaves the drop to be filed alone
                logger.warning("atlas drop %s: no batch formed", drop_id, exc_info=True)
                batch = None
            self._queued.discard(drop_id)
            if batch == []:
                # Another worker's batch holds this drop; it is filed there.
                self._queue.task_done()
                continue
            ids = batch or [drop_id]
            self._compiling.update(ids)
            try:
                if batch:
                    self._read_ahead_of(batch[0])
                    # One import's days are filed one after another, oldest first, so a person met on Monday is
                    # a candidate page on Tuesday: two days filed at once each wrote the person anew.
                    async with self._import_lock(batch[0]):
                        for ended in await self.ingest.process_batch(batch):
                            self._count_finished(ended)
                    head = await self.store.get_drop(drop_id)
                    if head is not None and head["status"] == "queued":
                        # Left for the day's next batch, or put back by this one (no model could be used): the
                        # queue takes it up again.
                        self._queued.discard(drop_id)
                        self._enqueue(drop_id)
                else:
                    ended = await self.ingest.process(drop_id)
                    self._count_finished(ended)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 — one drop failing must not end the worker
                logger.warning("atlas drop %s could not be processed", drop_id, exc_info=True)
            finally:
                self._compiling.difference_update(ids)
                self._claimed.difference_update(ids)
                for found in ids:
                    self._jobs_of.pop(found, None)
                self._queue.task_done()

    # -- batch filing: an import's messages of one local day compiled together ------------------------

    READ_AHEAD = 4
    """How many files of an import are read at once ahead of their day's turn."""

    def _read_ahead_of(self, drop_id: str) -> None:
        """Start reading the files of the import's waiting drops, once per import at a time. Filing stays one
        day after another; reading a picture or a voice note depends on no other day, so it does not wait."""
        job = self._jobs_of.get(drop_id, "")
        if not job or job in self._reading_ahead:
            return

        async def run() -> None:
            try:
                drops = [await self.store.get_drop(row["id"]) for row in await self._job_drops(job)]
                await self.ingest.read_ahead([d for d in drops if d is not None], at_once=self.READ_AHEAD)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 — reading ahead is a head start, never a reason to fail an import
                logger.warning("atlas import %s: reading ahead stopped", job, exc_info=True)
            finally:
                self._reading_ahead.pop(job, None)

        self._reading_ahead[job] = task = asyncio.get_running_loop().create_task(run(), name=f"atlas-read-ahead-{job}")
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    def _import_lock(self, drop_id: str) -> asyncio.Lock:
        # Keyed by the import job, read from the drop's first trace entry when it was queued.
        job = self._jobs_of.get(drop_id, "")
        return self._job_locks.setdefault(job, asyncio.Lock())

    BATCH_WAIT_SECONDS = 30.0
    """How long a batch waits for more messages of its day while the import still reads and none arrives."""

    def _local_day(self, moment: str) -> str:
        at = datetime.fromisoformat(moment)
        if at.tzinfo is None:
            at = at.replace(tzinfo=UTC)
        return (at.astimezone(self.timezone) if self.timezone is not None else at.astimezone()).date().isoformat()

    async def _job_drops(self, job: str, *, status: str | None = "queued") -> list[dict[str, Any]]:
        """An import's drops, oldest message first, with the length of what they say."""
        where = "AND d.status = ?" if status else ""
        rows = await self.store.db.fetchall(
            "SELECT d.id, d.status, d.trace_json, d.created_at, length(d.author_input) + coalesce(length(r.extracted_text), 600) chars"
            " FROM atlas_drops d LEFT JOIN atlas_raw_items r ON r.id = d.raw_id"
            f" WHERE json_extract(d.trace_json, '$[0].import') = ? {where}"
            " ORDER BY coalesce(json_extract(d.trace_json, '$[0].at'), d.created_at), d.created_at", (job, status) if status else (job,))
        out = []
        for row in rows:
            at = str(json.loads(row["trace_json"])[0].get("at") or row["created_at"])
            out.append({"id": str(row["id"]), "status": str(row["status"]), "at": at, "day": self._local_day(at), "chars": int(row["chars"] or 0)})
        return out

    async def _batch_for(self, drop_id: str) -> list[str] | None:
        """The drops to file together with ``drop_id``: the queued messages of its import and its local day, up
        to ``batch_messages`` and ``batch_chars``; None for a drop filed alone (by hand, or with no model that
        can write a batch), [] for one another worker's batch already holds. A batch is closed once its day is complete: a message of a later day of the same
        import has arrived (the importer reads oldest first), the import stopped, or nothing came for a while."""
        if getattr(self.ingest.compiler, "ask", None) is None:
            return None
        if drop_id in self._claimed:
            return []
        drop = await self.store.get_drop(drop_id)
        if drop is None or drop["status"] != "queued" or not (job := _import_of(drop)):
            return None
        earlier = batch_of(drop)
        if earlier is not None:
            # Taken up again after a restart: exactly the batch it was in, so nothing is filed twice.
            members = [d for d in earlier["drops"] if d not in self._claimed]
            self._claimed.update(members)
            self._jobs_of.update(dict.fromkeys(members, job))
            return members
        config = self.config
        day = self._local_day(str(drop["trace"][0].get("at") or drop["created_at"]))
        waited, last_count = 0.0, -1
        while True:
            queued = [d for d in await self._job_drops(job) if d["day"] == day and d["id"] not in self._claimed]
            chars = sum(d["chars"] for d in queued)
            later = any(d["day"] > day for d in await self._job_drops(job, status=None))
            running = (await self.store.get_import_job(job) or {}).get("status") in ("running", "queued")
            if len(queued) >= config.batch_messages or chars >= config.batch_chars or later or not running or waited >= self.BATCH_WAIT_SECONDS:
                break
            if len(queued) != last_count:
                waited, last_count = 0.0, len(queued)
            await asyncio.sleep(1.0)
            waited += 1.0
        async with self._batching:
            members, chars = [], 0
            for found in [d for d in await self._job_drops(job) if d["day"] == day and d["id"] not in self._claimed]:
                if members and (len(members) >= config.batch_messages or chars + found["chars"] > config.batch_chars):
                    break
                members.append(found["id"])
                chars += found["chars"]
            if drop_id in self._claimed:
                # Another worker took this drop's day while this one waited; the drop is filed with that batch.
                return []
            # The oldest messages of the day go first; a drop past this batch's size stays queued and is put
            # back by the worker, to lead the day's next batch.
            self._claimed.update(members)
            self._jobs_of.update(dict.fromkeys(members, job))
            return members

    # -- what compiling costs, and when it waits ----------------------------------------------------

    def wake(self) -> None:
        """Look again at whether compiling may go on: after a save of the settings, a continue, a new day."""
        self._wake.set()

    def compiler(self) -> atlas_spend.Choice | None:
        return self._chooser() if self._chooser is not None else None

    def reader(self) -> atlas_spend.Choice | None:
        return self._vision() if self._vision is not None else None

    async def _held(self) -> dict[str, Any]:
        return await self.store.kv_get("atlas.compiling") or {"paused": False, "allow": {}}

    async def pause_reason(self, drop: Mapping[str, Any] | None) -> dict[str, Any] | None:
        """Why the next drop may not be compiled now, or None. Checked before every drop, so a cap reached
        stops the next call rather than the one after the import ends."""
        held = await self._held()
        if held.get("paused"):
            return {"reason": "operator"}
        if self._chooser is not None and self.compiler() is None:
            return {"reason": "no_model"}
        config = self.config
        allow = held.get("allow") or {}
        day = atlas_spend.midnight_utc()[:10]
        if config.usd_per_day > 0:
            spent = (await self.store.atlas_spend_since(atlas_spend.midnight_utc()))["usd"]
            cap = config.usd_per_day + float(allow.get(f"day:{day}") or 0.0)
            if spent >= cap:
                return {"reason": "daily_cap", "spent_usd": round(spent, 4), "cap_usd": round(cap, 4)}
        job = _import_of(drop) if drop is not None else ""
        if job and config.usd_per_import > 0:
            spent = await self._import_spend(job)
            cap = config.usd_per_import + float(allow.get(f"import:{job}") or 0.0)
            if spent >= cap:
                return {"reason": "import_cap", "job": job, "spent_usd": round(spent, 4), "cap_usd": round(cap, 4)}
        return None

    async def _gate(self, drop_id: str) -> None:
        while True:
            drop = await self.store.get_drop(drop_id)
            if drop is None or drop["status"] != "queued":
                self.pause = None
                return
            reason = await self.pause_reason(drop)
            if reason is None:
                self.pause = None
                return
            if self.pause != reason:
                self.pause = reason
                # The page reads the queue's state from the status again; this only tells it to look.
                await self.store._announce("atlas.drop.updated", {"drop_id": drop_id, "status": "queued", "step": "queued", "created_nodes": []})
            self._wake.clear()
            # Woken by a continue or a save; otherwise looked at again each minute, as a new UTC day lifts the daily cap.
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), timeout=60)

    async def _import_spend(self, job: str) -> float:
        if job not in self._import_spent:
            self._import_spent[job] = (await self.store.import_drops_spend(job))["usd"]
        return self._import_spent[job]

    def _count_finished(self, drop: Mapping[str, Any] | None) -> None:
        if not drop or drop.get("status") == "queued":
            return
        self._finished.append(time.monotonic())
        job = _import_of(drop)
        spent = next((e.get("spend") for e in reversed(drop.get("trace") or []) if isinstance(e, Mapping) and isinstance(e.get("spend"), Mapping)), None)
        if job and spent and job in self._import_spent:
            self._import_spent[job] += float(spent.get("cost_usd") or 0.0)

    async def pause_compiling(self) -> dict[str, Any]:
        """The operator holds compiling; the import (if one runs) goes on reading and queueing."""
        held = await self._held()
        await self.store.kv_set("atlas.compiling", {**held, "paused": True})
        self.wake()
        return await self.compile_view()

    async def continue_compiling(self) -> dict[str, Any]:
        """Lift the operator's hold, and a cap that was reached by one more cap's worth from what is spent:
        "continue" past a daily cap of $1 lets another $1 be spent today, never an unbounded amount."""
        held = await self._held()
        allow = dict(held.get("allow") or {})
        reason = await self.pause_reason(None) if not held.get("paused") else None
        current = self.pause or reason or {}
        config = self.config
        # One more cap's worth from what is spent now, so a cap lowered below today's spend still lets the
        # next drops through, and never more than one cap's worth at a time.
        if current.get("reason") == "daily_cap":
            key = f"day:{atlas_spend.midnight_utc()[:10]}"
            allow[key] = max(0.0, float(current.get("spent_usd") or 0.0) - config.usd_per_day) + config.usd_per_day
        elif current.get("reason") == "import_cap" and current.get("job"):
            key = f"import:{current['job']}"
            allow[key] = max(0.0, float(current.get("spent_usd") or 0.0) - config.usd_per_import) + config.usd_per_import
        today = atlas_spend.midnight_utc()[:10]
        allow = {k: v for k, v in allow.items() if not k.startswith("day:") or k >= f"day:{today}"}
        await self.store.kv_set("atlas.compiling", {"paused": False, "allow": allow})
        self.pause = None
        self.wake()
        return await self.compile_view()

    async def measured(self) -> dict[str, Any]:
        """The cost of a drop and the pace, measured on the drops compiled last with the current model."""
        choice = self.compiler()
        recent = await self.store.recent_drop_spend(limit=40)
        same = [r for r in recent if choice is None or r.get("preset") in (choice.preset, "")] or recent
        priced = [float(r["cost_usd"]) for r in same if r.get("cost_usd") is not None]
        tokens = [int(r.get("input_tokens") or 0) + int(r.get("output_tokens") or 0) for r in same]
        if priced:
            per_drop, measured = sum(priced) / len(priced), True
        elif choice is not None and choice.billing != "metered":
            per_drop, measured = 0.0, bool(same)
        else:
            per_drop, measured = atlas_spend.DEFAULT_COST_PER_DROP, False
        rate = None
        if len(self._finished) >= 2:
            span = self._finished[-1] - self._finished[0]
            if span > 0:
                rate = (len(self._finished) - 1) / span * 60
        return {"usd_per_drop": round(per_drop, 6), "tokens_per_drop": int(sum(tokens) / len(tokens)) if tokens else None,
                "measured": measured, "drops_per_minute": round(rate, 2) if rate else None}

    async def compile_view(self, *, job: str = "") -> dict[str, Any]:
        """Everything the Drops page and Sources say about compiling: the models, the spend, the queue."""
        choice, reader = self.compiler(), self.reader()
        drops = await self.store.count_drops()
        waiting = drops.get("queued", 0)
        measure = await self.measured()
        held = await self._held()
        pause = {"reason": "operator"} if held.get("paused") else self.pause
        if pause is None and waiting:
            pause = await self.pause_reason(None)
        rate = measure["drops_per_minute"]
        config = self.config
        today = await self.store.atlas_spend_since(atlas_spend.midnight_utc())
        view: dict[str, Any] = {
            "compiler": choice.to_dict() if choice is not None else None,
            "vision": reader.to_dict() if reader is not None else None,
            "today": today,
            "caps": {"usd_per_day": config.usd_per_day, "usd_per_import": config.usd_per_import, "confirm_import_usd": config.confirm_import_usd},
            "queue": {"waiting": waiting, "compiling": len(self._compiling), "concurrency": self.concurrency,
                      "eta_seconds": int(waiting / rate * 60) if rate and waiting else None},
            "measured": measure,
            "paused": pause,
        }
        if job:
            view["import"] = {"job": job, **await self.store.import_drops_spend(job)}
        return view

    async def estimate(self, messages: int) -> dict[str, Any]:
        """What compiling ``messages`` more drops would cost on the current model, and whether to confirm it."""
        measure = await self.measured()
        choice = self.compiler()
        usd = round(measure["usd_per_drop"] * max(0, messages), 4)
        tokens = measure["tokens_per_drop"] * messages if measure["tokens_per_drop"] else None
        rate = measure["drops_per_minute"] or (self.concurrency * 6.0)
        paid = choice is not None and choice.billing == "metered"
        return {"messages": messages, "compiler": choice.to_dict() if choice is not None else None, "usd": usd if paid else 0.0,
                "tokens": tokens, "measured": measure["measured"], "usd_per_drop": measure["usd_per_drop"],
                "minutes": int(messages / rate) if rate else None,
                "confirm": bool(paid and usd > self.config.confirm_import_usd), "threshold_usd": self.config.confirm_import_usd}

    async def close_moot_questions(self, today: date | None = None) -> int:
        """Close the wiki's own calendar questions whose dates have all gone by, as "only in the wiki": the
        answer can no longer change anything, so the question should not wait for one."""
        day = (today or datetime.now(UTC).date()).isoformat()
        closed = 0
        for drop in await self.store.list_drops(status="needs_clarification", limit=1000):
            waiting = drop.get("clarification") or {}
            dates = [str(d.get("date") or "")[:10] for d in (waiting.get("proposal") or {}).get("dates") or [] if isinstance(d, Mapping)]
            if waiting.get("filed") and dates and all(d < day for d in dates):
                with contextlib.suppress(AtlasConflict):
                    await self.ingest.answer(drop["id"], {"action": "apply", "remind": False})
                    closed += 1
        return closed

    async def unsettled_pages(self, *, limit: int = 500) -> list[str]:
        """The pages filed in doubt, oldest change first; episodes, the maps and the profile are not filed, so not settled."""
        rows = await self.store.db.fetchall(
            "SELECT slug FROM atlas_nodes WHERE settled = 0 AND role = '' AND deleted_at IS NULL AND archived_at IS NULL ORDER BY updated_at ASC LIMIT ?",
            (limit,))
        return [str(r["slug"]) for r in rows]

    async def import_pages(self, job: str) -> list[str]:
        """The pages one import made (its episodes left out: they are sealed, not settled)."""
        slugs = []
        for drop in await self.store.list_drops(limit=100_000):
            if _import_of(drop) == job:
                slugs += [str(s).removeprefix("patched:") for s in drop["created_nodes"]]
        slugs = list(dict.fromkeys(slugs))
        if not slugs:
            return []
        rows = await self.store.db.fetchall(
            f"SELECT slug FROM atlas_nodes WHERE role = '' AND deleted_at IS NULL AND archived_at IS NULL AND slug IN ({','.join('?' for _ in slugs)})",
            tuple(slugs))
        live = {str(r["slug"]) for r in rows}
        return [s for s in slugs if s in live]

    async def finished_imports(self) -> list[str]:
        return [str(j["id"]) for j in await self.store.list_import_jobs(status="done", limit=50)]

    async def import_digest(self, job: str) -> dict[str, Any]:
        """What an import became, counted: messages, the day episodes it was filed into, its pages, the merges."""
        found = await self.store.get_import_job(job) or {}
        drops = [d for d in await self.store.list_drops(limit=100_000) if _import_of(d) == job]
        episodes: list[str] = []
        for drop in drops:
            entry = next((e for e in reversed(drop["trace"]) if isinstance(e, Mapping) and e.get("episode")), None)
            if entry is not None:
                episodes.append(str(entry["episode"]))
        episodes = list(dict.fromkeys(episodes))
        pages = await self.import_pages(job)
        title = str(found.get("chat_title") or found.get("chat_id") or job)
        summary = say(self.language(), "journal.digest", title=title, messages=len(drops), episodes=len(episodes), pages=len(pages))
        return {"summary": summary, "title": title, "messages": len(drops), "episodes": episodes, "pages": pages}

    def language(self) -> str:
        """The operator's language setting, what the wiki's own sentences about itself are worded in."""
        return str(self.ingest.language() or "")

    def background_ask(self) -> Any:
        """The call every background job makes: the compiling model's, booked under the purpose the job's
        budget names (``atlas.life.*``); None with no model."""
        return getattr(self.ingest.compiler, "ask", None)

    async def settle(self, *, job: str = "", limit: int = 50, run_id: str | None = None, budget: Any = None,
                     report: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        """The settle pass over one import's pages, or over the pages filed in doubt: grouped, judged by the
        compiling model, applied by itself (a merge only when sure), written to the journal. Bounded by
        ``limit`` groups; every call is booked as background work and asked of the life's budget first."""
        ask = self.background_ask()
        if ask is None:
            if report is not None:
                report.update(groups=0, calls=0, stopped=False)
            return []
        gate = budget if budget is not None else self.life.budget
        slugs = await self.import_pages(job) if job else await self.unsettled_pages()

        async def may_call() -> bool:
            return await gate.allow(atlas_budget.PURPOSE_SETTLE, 0.003)

        with gate.booked(atlas_budget.PURPOSE_SETTLE):
            return await atlas_settle.settle(self.store, atlas_settle.ModelJudge(ask), slugs, embedder=self.ingest.embedder, limit=limit,
                                             before_call=may_call, run_id=run_id, report=report, lang=self.language())

    async def split_oversized(self, *, run_id: str | None = None, budget: Any = None, report: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        """Pages that grew into several things cut into parts when the judge is sure; each call asked of the
        background budget first and booked as settling (see :func:`daedalus.atlas.settle.split_oversized`)."""
        ask = self.background_ask()
        if ask is None:
            if report is not None:
                report.update(calls=0, stopped=False)
            return []
        gate = budget if budget is not None else self.life.budget

        async def may_call() -> bool:
            return await gate.allow(atlas_budget.PURPOSE_SETTLE, 0.003)

        with gate.booked(atlas_budget.PURPOSE_SETTLE):
            return await atlas_settle.split_oversized(self.store, ask, before_call=may_call, run_id=run_id, report=report, lang=self.language())

    async def undo_journal(self, entry_id: str) -> dict[str, Any]:
        """Undo one journal entry; 409 (``UndoRefused`` with the revisions in the way) when its pages changed since."""
        row = await self.store.db.fetchone("SELECT * FROM atlas_journal WHERE id = ?", (entry_id,))
        if row is None:
            raise AtlasNotFound(f"no journal entry {entry_id}")
        entry = journal_row(row)
        if entry["undone_at"]:
            raise AtlasConflict(f"journal entry {entry_id} is already undone")
        reverted = await atlas_settle.undo_entry(self.store, entry)
        at = datetime.now(UTC).isoformat(timespec="seconds")
        await self.store.db.execute("UPDATE atlas_journal SET undone_at = ? WHERE id = ?", (at, entry_id))
        return {"entry": {**entry, "undone_at": at, "can_undo": False}, "reverted": reverted}

    async def retitle(self) -> list[dict[str, Any]]:
        """Give every page titled by a stored file's path (``d02188…-received_file.xls``) the name of what the
        file is, and take a raw "Forwarded from peer -100…" out of its text. Each change is an ordinary
        revision, so Undo on the page takes it back; a title that is already a name is left alone. Run by
        the operator rather than guessed in a migration: it changes words a person may have kept on purpose."""
        changed: list[dict[str, Any]] = []
        rows, _total = await self.store.list_node_page(include_sensitive=True, limit=100_000)
        for row in rows:
            title = str(row["title"])
            better = without_stored_id(title)
            if better != title:
                for pattern, kind in _TELEGRAM_FILE_NAMES:
                    if pattern.match(better):
                        better = f"{kind}, {str(row['created_at'])[:10]}"
                        break
            node = await self.store.get_node(row["slug"], include_sensitive=True)
            if node is None:
                continue
            body = _PEER_FORWARD.sub("Forwarded message", node["body_md"])
            if better == title and body == node["body_md"]:
                continue
            fields: dict[str, Any] = {}
            if better != title:
                fields |= {"title": better, "aliases": list(dict.fromkeys([*node["aliases"], title]))[:20]}
            if body != node["body_md"]:
                fields["body_md"] = body
            updated = await self.store.patch_node(row["slug"], expected_version=node["version"], actor="operator", reason="titles read again", **fields)
            changed.append({"slug": row["slug"], "before": title, "title": updated["title"], "version": updated["version"]})
        return changed

    async def file_waiting(self, *, blocking_only: bool = False) -> int:
        """File every drop that waits on a question as its proposal stands, without asking, each page marked
        filed in doubt (``settled: false``) with the question kept on it. At start for every drop a question
        held back (``blocking_only``; nothing is held back now, so this is once), and for the operator's "file
        all without asking", which also settles the few calendar questions under the budget."""
        drops = await self.store.list_drops(status="needs_clarification", limit=100_000)
        filed = 0
        for drop in drops:
            waiting = drop.get("clarification") or {}
            if blocking_only and waiting.get("filed"):
                # Filed already, asking only about the calendar under the question budget: that one may wait.
                continue
            source = waiting.get("proposal") or {}
            try:
                proposal = parse_proposal(source, await _live_slugs(self.store, _named_slugs(source)))
            except AtlasError:
                continue
            mark = doubt_of(drop["id"], proposal, list(waiting.get("reasons") or []))
            if waiting.get("question"):
                mark["question"] = str(waiting["question"])[:600]
            try:
                await self.ingest.answer(drop["id"], {"action": "apply", "remind": False})
            except AtlasConflict:
                continue
            settled = await self.store.get_drop(drop["id"])
            if settled is None or settled["status"] != "done":
                continue
            await mark_unsettled(self.store, [str(r).removeprefix("patched:") for r in settled["created_nodes"]], mark, raw_id=settled["raw_id"])
            filed += 1
        return filed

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
            captured = await self.ingest.submit(text="" if url else clean, url=url, source=Source("drop", source), removed="lift")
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
                raws.append(await self.store.register_raw(item.data, kind, f"drop:{drop_id}", item.mime, item.name or "file", removed="lift", way="drop"))
            revived = max((r.revived for r in raws), default="")
            await self.store.create_drop(
                drop_id=drop_id, raw_id=raws[0].id, author_input=clean, status="queued", step="queued",
                trace=[{"step": "queued", "files": [r.id for r in raws[1:]], "source": source,
                        "at": datetime.now(UTC).isoformat(timespec="milliseconds"), **({"revived": revived} if revived else {})}],
            )
        self._enqueue(drop_id)
        return drop_id

    async def submit_telegram(self, text: str, files: list[RawItemResult], source_kind: str, source_ref: str, when: datetime, job: str = "",
                              forward: Mapping[str, Any] | None = None, author: Mapping[str, Any] | None = None) -> str:
        """The Telegram importer's ``submit``: the files are already in the vault. The text is other
        people's words, so the drop is marked untrusted and the pipeline fences it before a model reads it;
        the stored drop keeps the original."""
        if not files and not text.strip():
            raise DropRefused("the message is empty")
        raw_id = files[0].id if files else None
        if raw_id is None:
            note = await self.store.register_raw(text.strip().encode("utf-8"), "tg", source_ref, "text/plain", "message.txt",
                                                 ocr_json={"form": "text"}, extracted_text=text.strip(), way="import")
            raw_id = note.id
        drop = await self.store.create_drop(
            raw_id=raw_id, author_input=text.strip() if files else "", status="queued", step="queued",
            trace=[{"step": "queued", "files": [f.id for f in files[1:]], "source": source_ref, "untrusted": source_kind,
                    "import": job or None, "at": when.isoformat(), **({"forward": dict(forward)} if forward else {})}],
        )
        # A saved message happened when it was sent, not when the import read it: the chronicle files it under
        # that day, and an import of three years would otherwise be one day's episode.
        ids = [raw_id, *[f.id for f in files[1:]]]
        await self.store.db.execute(f"UPDATE atlas_raw_items SET occurred_at = ? WHERE occurred_at IS NULL AND id IN ({','.join('?' for _ in ids)})",
                                    (when.isoformat(), *ids))
        if author:
            await self.store.set_raw_author(ids, author)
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
        async def answer_and_book() -> None:
            settled = await self.ingest.answer(drop_id, answer)
            # "Add to calendar" is a promise of an event, not of a reminder row: the pipeline writes the
            # date's reminder, and here each reminder of the pages the drop made becomes the event.
            if option == "calendar" and settled.get("status") == "done":
                await self.book_drop_dates(settled)

        task = asyncio.create_task(answer_and_book(), name=f"atlas-answer-{drop_id}")
        self._background.add(task)
        task.add_done_callback(self._background.discard)
        # The answer is applied in the background (a recompile is a model call); the caller sees the drop
        # moving on with the answer recorded, as the contract's answer shape says.
        await asyncio.sleep(0)
        current = await self.store.get_drop(drop_id) or drop
        return {**current, "answered": answered}

    async def book_date(self, slug: str, *, start_at: str, title: str = "", end_at: str = "", all_day: bool = False,
                        reminders: list[int] | None = None, actor: str = "operator", reminder_id: str | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
        """A date of a page put into the operator's calendar, through the calendar's own store so the event
        is versioned and synced like one made by hand; returns ``(event, reminder)``.

        The event's description links back to the page as an ordinary Markdown link to the app's address,
        because the calendar's own links name events, tasks, files and web addresses but not wiki pages,
        and the Calendar screen draws a description as Markdown, so the link is followed from there. The slug
        is percent-encoded: the Markdown reader ends an address at its first letter outside ASCII, and a
        Russian slug's link opened the wiki's front page."""
        node = await self.read_page(slug, include_sensitive=True)
        if node is None:
            raise AtlasNotFound(f"no page {slug!r}; the event links back to a page, so name one that exists")
        store = CalendarStore(self.store.db)
        body: dict[str, Any] = {"title": title or node["title"], "start_at": start_at, "end_at": end_at or start_at, "all_day": all_day,
                                "timezone": (await store.settings())["timezone"],
                                "description": f"From the Atlas page [{node['title']}](/app/atlas/memory/pages/{quote(node['slug'])})."}
        if all_day and len(start_at) == 10:
            # A bare date (what a drop's date is) has no offset, and the calendar refuses a start without
            # one: an all-day event is named by its dates, the end being the day after the last.
            last = date.fromisoformat((end_at or start_at)[:10])
            body |= {"start_date": start_at, "end_date": (last + timedelta(days=1)).isoformat() if not end_at or end_at[:10] == start_at else end_at[:10]}
        if reminders is not None:
            body["reminders"] = reminders
        event = await store.create(body, actor)
        if reminder_id is None:
            reminder = await self.store.create_reminder(node_slug=node["slug"], trigger_kind="date", trigger_value=start_at,
                                                        calendar_event_id=str(event["event_id"]))
        else:
            reminder = await self.store.attach_reminder_event(reminder_id, str(event["event_id"]))
        return event, reminder

    async def book_drop_dates(self, drop: Mapping[str, Any]) -> list[dict[str, Any]]:
        """Every date reminder of the pages a drop made that has no event yet, booked as an all-day event."""
        booked = []
        for ref in drop.get("created_nodes") or []:
            slug = str(ref).removeprefix("patched:")
            for reminder in await self.store.list_reminders(node_slug=slug):
                if reminder["trigger_kind"] != "date" or reminder["calendar_event_id"]:
                    continue
                day = reminder["trigger_value"]
                all_day = len(day) == 10
                event, _ = await self.book_date(slug, start_at=day, all_day=all_day, actor="atlas", reminder_id=reminder["id"])
                booked.append(event)
        return booked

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

    async def read_again(self, drop_id: str, *, reason: str = "operator") -> dict[str, Any]:
        """Queue a drop that was kept unread to be read and compiled again (a transcriber or a model may
        have appeared since). 409 unless it was kept unread."""
        drop = await self.store.get_drop(drop_id)
        if drop is None:
            raise AtlasNotFound(f"Drop not found: {drop_id}")
        if drop["status"] != "done" or drop["step"] != "kept":
            raise AtlasConflict(f"drop {drop_id} is {drop['status']} ({drop['step']}); only a drop kept unread is read again")
        trace = [*drop["trace"], {"step": "retry", "reason": f"read_again:{reason}", "at": datetime.now(UTC).isoformat(timespec="milliseconds")}]
        updated = await self.store.update_drop(drop_id, status="queued", step="queued", trace=trace, error="")
        self._enqueue(drop_id)
        return updated

    async def read_unread_again(self, *, limit: int = 50) -> int:
        """The nightly pass's share of the drops: every drop kept unread for a reason that may since have gone
        (no transcriber, no model, a site that did not answer) is queued to be read again. A scan with no
        text layer or a file of an unknown type is not: trying again reads the same nothing."""
        queued = 0
        for drop in await self.store.unread_drops(limit=limit):
            entry = next((e for e in reversed(drop["trace"]) if isinstance(e, Mapping) and e.get("step") == "kept"), {})
            if str(entry.get("reason") or "") in LASTING_REASONS:
                continue
            with contextlib.suppress(AtlasConflict):
                await self.read_again(drop["id"], reason="nightly")
                queued += 1
        return queued

    async def undo_drop(self, drop_id: str) -> dict[str, Any]:
        """Take back everything a drop changed: its new pages deleted, its patches undone to the revision
        before it, its edges unlinked. Returns ``{"drop", "undone": [{slug, action, version}]}``."""
        drop = await self.store.get_drop(drop_id)
        if drop is None:
            raise AtlasNotFound(f"Drop not found: {drop_id}")
        if drop["status"] in ("processing",) or drop_id in self._compiling:
            raise AtlasConflict(f"drop {drop_id} is still being compiled")
        if (batch := batch_of(drop)) is not None and any(isinstance(e, Mapping) and e.get("batch") and e.get("step") == "done" for e in drop["trace"]):
            return await self._undo_batch(drop, batch)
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

    async def _undo_batch(self, drop: Mapping[str, Any], batch: Mapping[str, Any]) -> dict[str, Any]:
        """A drop filed in a batch shares its pages and its day episode with the batch's other messages, so its
        undo is the batch's: every page the batch created deleted, every patch reverted, its edges removed,
        its day episode archived with the reason (which unseals its messages), and every drop of the batch
        told in its trace. The answer names the batch, so the page can say the others went with it."""
        members = [d for d in [await self.store.get_drop(i) for i in batch["drops"]] if d is not None]
        if any(d["status"] == "processing" or d["id"] in self._compiling for d in members):
            raise AtlasConflict(f"the batch of drop {drop['id']} is still being filed")
        raw_ids = list(dict.fromkeys(r for d in members for r in drop_files_of(d)))
        undone: list[dict[str, Any]] = []
        seen: set[str] = set()
        episodes: set[str] = set()
        for member in members:
            for entry in member["trace"]:
                if isinstance(entry, Mapping) and entry.get("episode"):
                    episodes.add(str(entry["episode"]))
            for ref in member["created_nodes"]:
                patched = ref.startswith("patched:")
                slug = ref.split(":", 1)[1] if patched else ref
                if slug in seen or slug in episodes:
                    continue
                seen.add(slug)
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
                    node = await self.store.soft_delete_node(slug, actor="operator", reason=f"undo of the batch {batch['batch']}")
                    undone.append({"slug": slug, "action": "deleted", "version": node["version"]})
        for edge in await self.store.edges_of_raws(raw_ids):
            await atlas_graph.unlink(self.store, edge["from_slug"], edge["to_slug"], edge["relation"])
        for slug in sorted(episodes):
            if await self.store.get_node(slug, include_sensitive=True) is not None:
                node = await self.store.archive_node(slug, reason=f"undo of the batch {batch['batch']}", actor="operator")
                undone.append({"slug": slug, "action": "archived", "version": node["version"]})
        at = datetime.now(UTC).isoformat(timespec="milliseconds")
        updated: dict[str, Any] = dict(drop)
        for member in members:
            trace = [*member["trace"], {"step": "undo", "at": at, "undone": undone, "batch": batch["batch"], "with": len(members) - 1,
                                        "asked_on": drop["id"]}]
            changed = await self.store.update_drop(member["id"], trace=trace, created_nodes=[])
            if member["id"] == drop["id"]:
                updated = changed
        return {"drop": updated, "undone": undone, "batch": {"id": batch["batch"], "drops": [m["id"] for m in members]}}

    async def import_days(self, job: str) -> list[dict[str, Any]]:
        """An import's local days with how many messages each holds, oldest first: what a dry run can be asked for."""
        days: dict[str, int] = {}
        for found in await self._job_drops(job, status=None):
            days[found["day"]] = days.get(found["day"], 0) + 1
        return [{"day": d, "messages": n} for d, n in sorted(days.items())]

    async def dry_run_day(self, job: str, day: str = "") -> dict[str, Any]:
        """One day of an import filed as a batch would be, written nowhere: which pages, which episode, which
        quotes, at what cost. The day is the first of the import when none is named. It makes one compile
        call (booked like any) and changes nothing in the wiki, whether or not the day was filed already."""
        if self.background_ask() is None:
            raise AtlasConflict("no model is chosen to compile with; a dry run needs one")
        pause = await self.pause_reason(None)
        if pause is not None and pause.get("reason") != "operator":
            raise AtlasConflict(f"compiling is held ({pause['reason']}); a dry run is a compile call and waits with it")
        found = await self._job_drops(job, status=None)
        if not found:
            raise AtlasNotFound(f"import {job} has no messages")
        chosen = day or found[0]["day"]
        config = self.config
        members, chars = [], 0
        for item in [f for f in found if f["day"] == chosen]:
            if members and (len(members) >= config.batch_messages or chars + item["chars"] > config.batch_chars):
                break
            members.append(item["id"])
            chars += item["chars"]
        if not members:
            raise AtlasNotFound(f"import {job} has no messages on {chosen}")
        drops = [d for d in [await self.store.get_drop(i) for i in members] if d is not None]
        result = await self.ingest.dry_run_batch(drops)
        return {"job": job, "day": chosen, "days": await self.import_days(job), "of_day": sum(1 for f in found if f["day"] == chosen),
                "dry_run": True, **result}

    async def offered(self, session_id: str) -> dict[str, Any] | None:
        """What the assistant offered under its latest answer in a conversation (``SuggestNext``):
        ``{actions, at}``, or None. Kept in the database with the conversation: the buttons were in memory and a
        restart took them from under the answer they belonged to."""
        found = await self.store.kv_get(OFFERED_KEY + session_id)
        return dict(found) if isinstance(found, Mapping) else None

    async def offer(self, session_id: str, offered: Mapping[str, Any]) -> None:
        await self.store.kv_set(OFFERED_KEY + session_id, dict(offered))

    async def withdraw_offer(self, session_id: str) -> None:
        """A new turn starts with no buttons: they belong to the answer above them, not to the next one."""
        await self.store.db.execute("DELETE FROM kv WHERE key = ?", (OFFERED_KEY + session_id,))

    async def enrich_in_background(self, budget: Any, *, limit: int = ENRICH_PER_PASS) -> dict[str, Any]:
        """The settle pass's own lookups: link-only pages, and pages filed in doubt that hold an address nobody read,
        looked up and patched as the Sources button does, at most ``limit`` pages a pass (each within the
        per-message lookup caps) and every compile call asked of the background budget first and booked as
        settling. A page whose lookups read nothing is remembered at its version, so the next night neither
        fetches it nor calls the model again until the page changes: nothing new, nothing spent.
        Returns ``{looked, patched, calls, stopped}``."""
        report = {"looked": 0, "patched": 0, "calls": 0, "stopped": False}
        if self.ingest.enricher is None or not self.config.enrich:
            return report
        tried: dict[str, int] = dict(await self.store.kv_get(ENRICH_TRIED_KEY) or {})
        candidates = list(dict.fromkeys([*await self.link_only_pages(limit * 3), *await self._unsettled_with_links(limit * 3)]))
        for slug in candidates:
            if report["looked"] >= limit:
                break
            node = await self.store.get_node(slug, include_sensitive=True)
            if node is None or tried.get(slug) == node["version"]:
                continue
            if not await budget.allow(atlas_budget.PURPOSE_SETTLE, 0.003):
                report["stopped"] = True
                break
            try:
                with budget.booked(atlas_budget.PURPOSE_SETTLE):
                    result = await self.enrich_page(slug, purpose=atlas_budget.PURPOSE_SETTLE)
            except AtlasConflict:
                # Compiling is held (a cap or a pause): the lookups wait with it, as the button's would.
                report["stopped"] = True
                break
            except AtlasError:
                continue
            report["looked"] += 1
            report["calls"] += int(result.get("called", False))
            if result["patched"]:
                report["patched"] += 1
                tried.pop(slug, None)
            else:
                after = await self.store.get_node(slug, include_sensitive=True)
                tried[slug] = (after or node)["version"]
        # Remembered only for live pages, so the record cannot grow past the wiki.
        live = {r["slug"] for r in await self.store.db.fetchall("SELECT slug FROM atlas_nodes WHERE deleted_at IS NULL")}
        await self.store.kv_set(ENRICH_TRIED_KEY, {k: v for k, v in tried.items() if k in live})
        return report

    async def _unsettled_with_links(self, limit: int) -> list[str]:
        out = []
        for slug in await self.unsettled_pages(limit=limit * 4):
            node = await self.store.get_node(slug, include_sensitive=True)
            if node is not None and atlas_enrich.links_in(node["body_md"]) and not await self._looked_up(slug):
                out.append(slug)
            if len(out) >= limit:
                break
        return out

    async def _looked_up(self, slug: str) -> bool:
        """Whether a page already cites a source read for it (a raw item with ``looked_up``)."""
        return await self.store.db.fetchone(
            "SELECT 1 FROM atlas_raw_items r, json_each((SELECT raw_refs_json FROM atlas_nodes WHERE slug = ?)) j"
            " WHERE r.path = j.value AND json_extract(r.ocr_json, '$.looked_up') IS NOT NULL", (slug,)) is not None

    async def enrich_page(self, slug: str, *, purpose: str = atlas_spend.PURPOSE_ENRICH) -> dict[str, Any]:
        """Look up again what a page filed before the lookups existed points at, and patch it with what was found.

        The page's own text and the text of the raw items it cites are searched for links (a page made from a bare
        "https://t.me/…" holds that address), the lookups run as for a hand drop, every source read is kept as a raw
        item, and one compile call (booked ``atlas.enrich``, held by the compile caps) patches the page. Returns
        ``{slug, looked_up, patched}``; nothing is patched when nothing could be read."""
        node = await self.store.get_node(slug, include_sensitive=True)
        if node is None:
            raise AtlasNotFound(f"no page {slug!r}")
        enricher = self.ingest.enricher
        if enricher is None:
            raise AtlasConflict("looking things up is switched off")
        texts = [node["title"], node["body_md"]]
        for ref in node.get("raw_refs") or []:
            raw = await self.store.raw_by_ref(str(ref), include_sensitive=True)
            if raw is not None and raw.extracted_text and raw.ocr_json.get("looked_up") is None:
                texts.append(raw.extracted_text[:4000])
        found = await enricher.look_up("\n".join(texts), imported=False)
        if not any(f.status == "read" for f in found):
            return {"slug": slug, "looked_up": [f.view() for f in found], "patched": False, "called": False}
        for item in found:
            if item.status == "read" and item.text:
                with contextlib.suppress(AtlasError, ValueError, OSError):
                    raw = await self.store.register_raw(item.text.encode("utf-8"), item.origin, item.url, "text/markdown", "source.md",
                                                        extracted_text=item.text, ocr_json={"form": "link", "looked_up": item.kind, "url": item.url,
                                                                                            "title": item.title[:200]}, status="done", way="lookup")
                    item.raw_path = raw.path
        await self._gate_enrich()
        own = Candidate(slug=slug, title=node["title"], kind=node["kind"], sensitivity=node["sensitivity"], aliases=node["aliases"],
                        summary=node["summary"], excerpt=node["body_md"][:400], score=2.0, signals=["own-page"])
        request = CompileRequest(f"{node['body_md'][:4000]}\n\n{atlas_enrich.render(found)}", "link", node["title"], [own],
                                 self.ingest.today().isoformat(),
                                 f"This is the page [[{slug}]], filed before its links were read. Patch that page with what the sources say "
                                 "about the thing it is about; create no other page.", language=self.ingest.language(),
                                 kinds=await kinds_in_use(self.store))
        with atlas_spend.booked_as(purpose):
            proposal = await self.ingest.compiler.compile(request)
        proposal.creates = []
        refs = [f.raw_path for f in found if f.raw_path]
        for patch in proposal.patches:
            patch.raw_refs = refs
        applied = await apply_proposal(self.store, proposal, raw_refs=refs, reason=f"looked up again: {proposal.summary}"[:200], actor="agent",
                                       embedder=self.ingest.embedder, remind=False)
        return {"slug": slug, "looked_up": [f.view() for f in found], "patched": slug in applied.patched, "called": True}

    async def _gate_enrich(self) -> None:
        pause = await self.pause_reason(None)
        if pause is not None:
            raise AtlasConflict(f"compiling is held ({pause['reason']}); looking a page up again is a compile call and waits with it")

    async def link_only_pages(self, limit: int = 50) -> list[str]:
        """Pages whose whole body is little more than an address: what a link-only message became before the
        lookups, and what "look these up" in Sources and the settle pass go through."""
        rows = await self.store.db.fetchall(
            "SELECT slug, body_md FROM atlas_nodes WHERE deleted_at IS NULL AND role = '' AND archived_at IS NULL AND body_md LIKE '%http%'"
            " AND length(body_md) < 700 ORDER BY updated_at DESC LIMIT ?", (limit * 4,))
        out = []
        for row in rows:
            if atlas_enrich.links_in(row["body_md"]) and not await self._looked_up(str(row["slug"])):
                out.append(str(row["slug"]))
            if len(out) >= limit:
                break
        return out

    # -- the wiki ---------------------------------------------------------------------------------

    async def search(self, query: str, *, include_sensitive: bool, kinds: Sequence[str] | None = None,
                     cluster_id: str | None = None, limit: int = 12, f: NodeFilter | None = None) -> list[dict[str, Any]]:
        """Ranked pages for a query: the store's hybrid search (words, aliases and, when the encoder is
        idle, meaning). Each result is a node dict plus ``score`` (higher is better). With ``f`` its fields
        are the filter, the shield among them."""
        vector = None
        embedder = self.ingest.embedder
        if embedder is not None and query.strip():
            with contextlib.suppress(Exception):
                found = await embedder.vectors([query], query=True)
                vector = found[0] if found else None
        model = getattr(embedder, "model_id", None) if vector is not None else None
        return await self.store.search_hybrid(query, query_vector=vector, model=model, kinds=kinds, cluster_id=cluster_id,
                                              include_sensitive=include_sensitive, limit=limit, f=f)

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
        """Soft-delete a page (its last revision undoes it). The operator's delete is a decision the background
        life respects: nothing it rested on is filed or sealed into the chronicle again."""
        return await self.store.soft_delete_node(slug, actor=actor, reason=reason, decided=True)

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
        return await atlas_graph.recompute_communities(self.store, lang=self.language())

    async def run_lint(self, *, trigger: str = "manual") -> dict[str, Any]:
        """The four checks now; announces ``atlas.lint.ready``. ``lint_run`` says while it runs."""
        total = (await self.store.counts(include_sensitive=True))["nodes"]
        self.lint_run.update(running=True, started_at=_now(), checked=0, total=total)
        try:
            result = await atlas_lint.run_lint(self.store, stale_days=self.config.stale_days, embedder=self.ingest.embedder)
            await self.store._announce("atlas.lint.ready", await atlas_lint.open_counts(self.store))
        finally:
            self.lint_run.update(running=False, checked=total, last_finished_at=_now(), last_trigger=trigger)
        return result

    async def reindex(self) -> dict[str, Any]:
        """Read the whole vault again: hand edits carried in, the index rewritten, missing vectors made."""
        stats = await reconcile_vault(self.store)
        await self.store.refresh_index()
        vectors = await refresh_stale(self.store, self.ingest.embedder, limit=5000)
        return {"reconciled": str(stats), "vectors": vectors}

    async def suggest_links(self, slug: str, *, limit: int = 3) -> list[dict[str, Any]]:
        """Pages an orphan could link to: the candidate search over its own title and summary."""
        node = await self.store.get_node(slug, include_sensitive=True)
        if node is None:
            return []
        found = await find_candidates(self.store, f"{node['title']}\n{node['summary']}\n{node['body_md'][:2000]}",
                                      embedder=self.ingest.embedder, include_sensitive=True, limit=limit + 1)
        return [{"slug": c.slug, "title": c.title, "relation": "mentions", "why": f"Shares {', '.join(c.signals) or 'words'} with this page."}
                for c in found if c.slug != slug][:limit]

    async def resolve_issue(self, issue_id: str, *, action: str = "dismiss", status: str = "resolved", target: str | None = None,
                            relation: str | None = None, why: str = "") -> dict[str, Any]:
        """Apply a hygiene decision to the pages through the store, then close the issue.

        Every change is an ordinary revision, so the page's Undo takes it back:
        ``keep_old`` / ``accept_new`` settle a conflict for the first or the second claim (an edge
        conflict becomes ``supersedes`` from the kept page; a conflict the compiler found has the losing
        sentence taken out of the page or the new one put in place of the old), ``keep_both`` keeps both
        and marks each page ``disputed`` with the other, ``merge`` folds one page into ``target`` (the first
        page when not named), ``link`` writes an edge to ``target`` (the first suggestion when not named),
        ``delete`` deletes the orphan, ``confirm`` stamps a stale page ``verified`` today, ``archive`` marks it
        archived, ``dismiss`` changes nothing. Returns ``{"issue", "changed": [{slug, action, version}]}``."""
        issue = await self.store.get_lint_issue(issue_id)
        if issue is None:
            raise AtlasNotFound(f"Lint issue not found: {issue_id}")
        if issue["status"] != "open":
            raise AtlasConflict(f"issue {issue_id} is already {issue['status']}")
        changed: list[dict[str, Any]] = []
        primary, secondary = issue["primary_slug"], issue["secondary_slug"]
        payload = issue["payload"] or {}
        reason = f"hygiene: {action} on {issue['kind']} {issue_id}"

        async def stamp(slug: str, **extra: Any) -> None:
            node = await self.store.get_node(slug, include_sensitive=True)
            if node is None:
                return
            updated = await self.store.patch_node(slug, frontmatter={**node["frontmatter"], **extra}, reason=reason, actor="operator",
                                                  expected_version=node["version"])
            changed.append({"slug": slug, "action": "updated", "version": updated["version"]})

        if action in ("keep_old", "accept_new") and issue["kind"] == "conflict":
            if payload.get("source") == "compiler":
                node = await self.store.get_node(primary, include_sensitive=True)
                old, new = str(payload.get("existing") or ""), str(payload.get("incoming") or "")
                if node is not None:
                    body = node["body_md"]
                    if action == "keep_old":
                        body = body.replace(new, "").rstrip() + "\n" if new and new in body else body
                    else:
                        body = body.replace(old, new) if old and old in body else f"{body.rstrip()}\n\n{new}\n"
                    if body != node["body_md"]:
                        updated = await self.store.patch_node(primary, body_md=body, reason=reason, actor="operator", expected_version=node["version"])
                        changed.append({"slug": primary, "action": "updated", "version": updated["version"]})
            elif secondary:
                kept, dropped = (primary, secondary) if action == "keep_old" else (secondary, primary)
                for a, b in ((primary, secondary), (secondary, primary)):
                    await self.store.unlink_nodes(a, b, "contradicts")
                edge = await self.store.link_nodes(kept, dropped, "supersedes", why or "The operator kept this page's claim over the other's.")
                changed.append({"slug": edge["from_slug"], "action": "linked", "version": 0})
        elif action == "keep_both":
            # A mark in the frontmatter alone was invisible on the page: both claims stand, so each page says
            # in its own text that it is disputed and links to the other, where the operator reads it.
            others = [s for s in (primary, secondary) if s]
            for slug in others:
                other = next((o for o in others if o != slug), None)
                node = await self.store.get_node(slug, include_sensitive=True)
                if node is None:
                    continue
                claim = str(payload.get("incoming") if slug == primary else payload.get("existing") or "").strip()
                note = "> Disputed" + (f" with [[{other}]]" if other else "") + (f": {claim}" if claim else "") + " (kept both from the hygiene screen)"
                body = f"{node['body_md'].rstrip()}\n\n{note}\n" if note not in node["body_md"] else node["body_md"]
                updated = await self.store.patch_node(slug, body_md=body, frontmatter={**node["frontmatter"], "disputed": [other] if other else True},
                                                      reason=reason, actor="operator", expected_version=node["version"])
                changed.append({"slug": slug, "action": "updated", "version": updated["version"]})
        elif action == "merge":
            if not secondary:
                raise AtlasError("this issue names one page; there is nothing to merge")
            into = target or primary
            if into not in (primary, secondary):
                raise AtlasError(f"{into} is not one of this issue's pages")
            source = secondary if into == primary else primary
            kept = await self.store.merge_nodes(source, into, reason, actor="operator")
            changed += [{"slug": into, "action": "merged", "version": kept["version"]}, {"slug": source, "action": "deleted", "version": 0}]
        elif action == "link":
            to_slug = target or secondary
            if not to_slug:
                suggested = await self.suggest_links(primary, limit=1)
                to_slug = suggested[0]["slug"] if suggested else ""
            if not to_slug:
                raise AtlasError("there is no page to link to")
            edge = await self.store.link_nodes(primary, to_slug, relation or "mentions", why.strip() or "Linked by the operator from the hygiene screen.")
            changed.append({"slug": edge["from_slug"], "action": "linked", "version": 0})
        elif action == "delete":
            gone = await self.store.soft_delete_node(primary, actor="operator", reason=reason)
            changed.append({"slug": primary, "action": "deleted", "version": gone["version"]})
        elif action == "confirm":
            await stamp(primary, verified=_now()[:10])
        elif action == "archive":
            archived = await self.store.archive_node(primary, reason=why.strip() or f"{issue['kind']}: {issue['payload'].get('reason') or 'archived from hygiene'}",
                                                     actor="operator")
            changed.append({"slug": primary, "action": "updated", "version": archived["version"]})
        elif action != "dismiss":
            raise AtlasError(f"unknown decision {action!r}")
        closing = "dismissed" if action == "dismiss" else status
        if await self.store.get_lint_issue(issue_id) is None:
            # A merge deletes the issues between the two pages it joins: the issue is settled by the change
            # itself, and the answer says so with the row as it was.
            resolved = {**issue, "status": closing, "resolved_at": _now()}
        else:
            resolved = await self.store.resolve_lint_issue(issue_id, status=closing)
        await self.store._announce("atlas.lint.ready", await atlas_lint.open_counts(self.store))
        return {"issue": resolved, "changed": changed}

    async def restore_page(self, slug: str) -> dict[str, Any]:
        """Take an archived page out of the archive (an ordinary revision, so Undo archives it again)."""
        return await self.store.restore_node(slug, actor="operator")

    async def serendipity(self, *, include_sensitive: bool, count: int = 2) -> list[dict[str, Any]]:
        """Forgotten pages worth seeing again, each with why."""
        return await atlas_lint.serendipity(self.store, count=count, include_sensitive=include_sensitive, embedder=self.ingest.embedder)

    async def hygiene(self, now: datetime | None = None) -> dict[str, Any]:
        """The nightly hygiene: vectors, checks, clusters, serendipity, unread drops read again, moot questions
        closed. The first job of the night's wake; code and the local encoder only. Returns its summary."""
        config = self.config
        total = (await self.store.counts(include_sensitive=True))["nodes"]
        self.lint_run.update(running=True, started_at=_now(), checked=0, total=total)
        try:
            summary = await atlas_lint.nightly(self.store, stale_days=config.stale_days, serendipity_count=config.serendipity_count,
                                               embedder=self.ingest.embedder, now=now, lang=self.language())
        finally:
            self.lint_run.update(running=False, checked=total, last_finished_at=_now(), last_trigger="nightly")
        try:
            summary = {**summary, "read_again": await self.read_unread_again()}
        except Exception:  # noqa: BLE001 — the hygiene is done; the unread drops wait for the next night
            logger.warning("atlas: unread drops not queued again", exc_info=True)
        try:
            summary = {**summary, "closed_questions": await self.close_moot_questions()}
        except Exception:  # noqa: BLE001 — they stay asked until the next night
            logger.warning("atlas: moot questions not closed", exc_info=True)
        self.last_nightly = summary
        return summary

    async def tick(self, now: datetime) -> None:
        """Called by the scheduler's tick, the one clock: the background life starts what has come (the night's
        hygiene among it), never two runs at once."""
        try:
            await self.life.tick(now)
        except Exception:  # noqa: BLE001 — the next tick looks again
            logger.warning("atlas: the background life's tick failed", exc_info=True)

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


_PEER_FORWARD = re.compile(r"Forwarded from peer -?\d+")
"""What the importer wrote before it named a forward's origin: an id the operator cannot read."""

_TELEGRAM_FILE_NAMES = TELEGRAM_NAMES


def journal_row(row: Mapping[str, Any]) -> dict[str, Any]:
    """A journal row as the routes and the undo read it."""
    return {"id": str(row["id"]), "run_id": row["run_id"], "at": row["at"], "actor": row["actor"], "action": row["action"],
            "summary": row["summary"], "slugs": json.loads(row["slugs_json"] or "[]"), "revision_ids": json.loads(row["revision_ids_json"] or "[]"),
            "undo": json.loads(row["undo_json"] or "{}"), "undone_at": row["undone_at"]}


def _import_of(drop: Mapping[str, Any]) -> str:
    """The import job a drop came from, '' for one dropped by hand."""
    trace = drop.get("trace") or []
    if trace and isinstance(trace[0], Mapping):
        return str(trace[0].get("import") or "")
    return ""


def atlas_service(app: Application) -> AtlasService | None:
    """The application's Atlas service, or None when the mode is off or did not start.

    "Off" is read from the live settings, not only at start: switching the mode off in Settings left
    every route answering and every tool reading the wiki until the next restart. A service stays built
    while it is off (its queue finishes what was already dropped), so switching it on again is at once."""
    found = app.extensions.get(HOOK)
    if not isinstance(found, AtlasService):
        return None
    try:
        enabled = found.config.enabled
    except Exception:  # noqa: BLE001 — a config that cannot be read leaves the mode as it started
        enabled = True
    return found if enabled else None


def store_of(app: Application) -> AtlasStore:
    """The application's one store over the vault, whether the mode runs or not.

    One per application because its vault lock is what keeps two writers from interleaving a page file
    and its row: the Telegram holder is built at the start even with the mode off, and once the mode was
    switched on in Settings it would otherwise write through a second store beside the service's."""
    running = app.extensions.get(HOOK)
    if isinstance(running, AtlasService):
        return running.store
    found = app.extensions.get(STORE_KEY)
    if not isinstance(found, AtlasStore):
        async def publish(event_type: str, payload: dict[str, Any]) -> None:
            if app.manager is not None:
                await app.manager.bus.publish(event_type, payload)

        found = app.extensions[STORE_KEY] = AtlasStore(app.db, app.settings.atlas_dir, publish=publish)
        # The vault is written in the operator's language from the store's first write, before any service exists.
        found.language = lambda: str(getattr(getattr(app.config, "translation", None), "operator_language", "") or "")
    return found


def build_service(app: Application) -> AtlasService:
    """The service wired to the host: the bus's publish, the vault, the cipher, vision, speech, fetch, the
    conversation index's encoder and the compiling model of ``[atlas]``."""
    manager = app.manager
    assert manager is not None
    store = store_of(app)
    ingest = AtlasIngest.for_host(store, manager, speech=app.speech, search=app.search)
    service = AtlasService(
        store, ingest, config=lambda: app.config.atlas,
        cipher=AtlasCipher(key_path_for(app.settings.secrets_dir)),
        concurrency=app.config.atlas.concurrent_drops,
        chooser=lambda: atlas_spend.compiler_choice(manager) if manager.config.presets else atlas_spend.RULES,
        vision=lambda: atlas_spend.vision_choice(manager),
    )
    # The background life reads the chats' long-term memory (read only, and only the records about the
    # operator and people) and stops for the host's own daily cap like every other caller of a model.
    service.memory = lambda: getattr(manager, "memory_entries", None)
    service.memory_paused = lambda: bool(manager.config.memory.paused)
    service.host_budget_exceeded = lambda: bool(manager.budget_exceeded())
    seen: dict[str, datetime | None] = {"last": None}

    def presence() -> tuple[bool, str | None]:
        # Presence keeps no history, so the time the operator was last seen is kept here, tick by tick: on the
        # tick he is back, it is how long he was away (a restart forgets it, and the brief then waits for its time).
        here = bool(getattr(manager, "presence", None) is not None and manager.presence.present())
        now, last = datetime.now(UTC), seen["last"]
        if here:
            seen["last"] = now
        return here, last.isoformat() if here and last is not None else None

    service.presence = presence
    if ingest.enricher is not None:
        ingest.enricher.telegram = _telegram_bridge(app)
        ingest.enricher.search = _web_search(app)
    return service


def _telegram_bridge(app: Application) -> Callable[[], Awaitable[Any]]:
    """The signed-in account's read-only bridge for the lookups, found when a lookup asks: the account may be
    signed in long after the mode started."""

    async def bridge() -> Any:
        from daedalus.extensions.api_atlas_telegram import telegram_services  # Lazy: telethon loads on a lookup

        return await telegram_services(app).account.bridge()

    return bridge


def _web_search(app: Application) -> Callable[[str], Awaitable[list[dict[str, str]]]]:
    """One query through the host's own web search chain (the backends Settings → Web search names)."""

    async def search(query: str) -> list[dict[str, str]]:
        from daedalus.tools import websearch  # Lazy: the search backends load only when a bare name is looked up

        outcome = await websearch.search(websearch.SearchQuery(text=query, limit=3), app.config.tools.web)
        return [{"title": hit.title, "url": hit.url, "snippet": hit.snippet} for hit in outcome.hits]

    return search


class AtlasSwitch:
    """Starts the mode when ``[atlas] enabled`` turns on and stops it when it turns off, at start and after
    every save of the settings.

    A host started with the mode off used to need a restart before switching it on did anything: the
    vault, the reconcile, the watcher, the drop queue and the nightly registration were made only at
    install. Now they are made here, whenever the setting and the running state disagree, and taken down
    the same way: a drop cut off by the stop is marked and taken up again by the next start."""

    def __init__(self, app: Application) -> None:
        self.app = app
        self.service: AtlasService | None = None
        self._lock = asyncio.Lock()

    def _periodic(self) -> list[Any] | None:
        periodic = getattr(self.app.extensions.get("scheduler"), "periodic", None)
        return periodic if isinstance(periodic, list) else None

    async def apply(self) -> None:
        async with self._lock:
            wanted = bool(self.app.config.atlas.enabled)
            if wanted and self.service is None:
                service = build_service(self.app)
                await service.start()
                self.service = service
                self.app.extensions[HOOK] = service
                self.app.atlas_submit = service.submit_telegram  # type: ignore[attr-defined]
                if (periodic := self._periodic()) is not None:
                    periodic.append(service.tick)
                logger.info("atlas mode started")
            elif wanted and self.service is not None:
                # A saved setting may have chosen a model or raised a cap: a held queue looks again.
                self.service.wake()
            elif not wanted and self.service is not None:
                await self._stop()
                logger.info("atlas mode stopped: switched off in the settings")

    async def _stop(self) -> None:
        service, self.service = self.service, None
        if service is None:
            return
        if self.app.extensions.get(HOOK) is service:
            del self.app.extensions[HOOK]
        if getattr(self.app, "atlas_submit", None) == service.submit_telegram:
            # Without the engine a Telegram message is kept as a queued drop, which the next start takes up.
            self.app.atlas_submit = None  # type: ignore[attr-defined]
        if (periodic := self._periodic()) is not None and service.tick in periodic:
            periodic.remove(service.tick)
        await service.stop()

    async def close(self) -> None:
        async with self._lock:
            await self._stop()


async def install(app: Application) -> list[asyncio.Task[None]]:
    switch = AtlasSwitch(app)
    app.extensions["atlas_switch"] = switch
    if not app.config.atlas.enabled:
        logger.info("atlas mode is switched off in the configuration; switching it on in Settings starts it")
    await switch.apply()

    async def follow() -> None:
        try:
            await switch.apply()
        except Exception:  # noqa: BLE001 — the setting is saved; the mode follows it at the next save or start
            logger.warning("atlas mode did not follow the settings", exc_info=True)

    app.config_listeners.append(follow)

    async def keeper() -> None:
        try:
            await asyncio.Event().wait()
        finally:
            await switch.close()

    return [asyncio.get_running_loop().create_task(keeper(), name="atlas")]


__all__ = ["HOOK", "AtlasService", "AtlasSwitch", "DropFile", "atlas_service", "build_service", "drop_files_of", "install", "store_of"]
