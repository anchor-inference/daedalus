"""The background import of a Telegram chat (Saved Messages by default) into Atlas.

A job walks one readable chat oldest first, in batches of :data:`BATCH_SIZE`, and hands every logical
message to the ingest engine through one injected ``submit`` callable. An album (messages sharing a
``grouped_id``) is one logical message: its captions become one text and its pictures one list of files.

What the job promises:

- **Exact resumption.** ``last_message_id`` is written after every logical message, before the next one
  is read, and the next read starts strictly after it. Pause, cancel, a dropped connection and a host
  restart all resume from there; an album is never cut, because the trailing album of a full batch is put
  back and read whole with the next batch. A later job of the same chat starts where the last one stopped,
  so a second run fetches only what is new.
- **Back-pressure.** One job runs at a time and it awaits ``submit`` before reading on, so ten thousand
  messages are ten thousand calls one after another, never ten thousand queued at once.
- **Flood waits are slept, not failed.** Telegram's ``FLOOD_WAIT`` sleeps ``seconds + 2`` (the two
  seconds keep the retry clear of the edge of the window) and the progress says when it ends; pause and
  cancel interrupt the sleep.
- **Files within a limit.** Media is downloaded into the vault's ``raw/`` up to ``max_file_mb``; a larger
  file, and any self-destructing one, is recorded as skipped and named in the drop's text instead.

A job found ``running`` when the host starts is resumed if the account is still logged in, and paused
with ``not_logged_in`` otherwise: the operator asked for the import and a restart is not a reason to drop
it, while a job that cannot read would only fail again.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from daedalus.atlas.enrich import TELEGRAM_PACE
from daedalus.atlas.telegram_client import (
    ChatNotAllowed,
    FloodWait,
    MediaSelfDestructing,
    MediaTooLarge,
    NotLoggedIn,
    ReadOnlyTelegramBridge,
    SessionRevoked,
    TelegramError,
    TelegramUnavailable,
    TgMessage,
)
from daedalus.stores.atlas import AtlasRemoved, AtlasStore, RawItemResult

logger = logging.getLogger(__name__)

BATCH_SIZE = 25
DEFAULT_MAX_FILE_MB = 25
FLOOD_MARGIN_SECONDS = 2
RETRY_DELAYS: tuple[float, ...] = (2, 5, 15, 30, 60)
"""Waits between attempts after a dropped connection; past the last the job pauses with the error, so a
long outage does not spin."""
SKIPPED_KEPT = 200
"""How many skipped files a job lists by message id; the counts go on past it."""

FINISHED = ("done", "failed", "cancelled")


class Submit(Protocol):
    async def __call__(self, text: str, files: list[RawItemResult], source_kind: str, source_ref: str, when: datetime, job: str = "",
                       forward: dict[str, Any] | None = None, author: dict[str, Any] | None = None) -> str: ...


def author_of(message: TgMessage) -> dict[str, Any] | None:
    """Who wrote a message, as exact keys a person page can be bound to: ``{name, keys: [[provider, namespace, id]]}``.

    A forward is its original author's (their public username); a message someone else sent in a chat the operator
    allowed is its sender's (their user id). The operator's own message has no author recorded: the person filter
    is about other people. Before, nothing was recorded, so "messages from Masha" could only be found by her name
    written in the text."""
    if message.forward_user:
        return {"name": message.forwarded_from, "keys": [["telegram", "username", message.forward_user.lower()]]}
    if not message.outgoing and message.sender_id and not message.forwarded_from:
        return {"name": message.sender_name, "keys": [["telegram", "user_id", message.sender_id]]}
    return None


Publish = Callable[[str, dict[str, Any]], Awaitable[Any]]
BridgeSource = Callable[[], Awaitable[ReadOnlyTelegramBridge]]
Sleep = Callable[[float], Awaitable[Any]]


class ImportRunning(TelegramError):
    code = "import_running"
    status = 409


class JobNotFound(TelegramError):
    code = "job_not_found"
    status = 404


class JobFinished(TelegramError):
    code = "job_finished"
    status = 409


class _Stopped(Exception):
    """Raised inside a job when the operator paused or cancelled it, to leave by the one exit."""


def empty_stats() -> dict[str, int]:
    return {"messages": 0, "drops": 0, "files": 0, "albums": 0, "skipped_large": 0,
            "skipped_self_destructing": 0, "skipped_service": 0, "skipped_empty": 0, "skipped_removed": 0, "failed_media": 0}


def logical_groups(batch: Sequence[TgMessage], *, hold_trailing_album: bool) -> list[list[TgMessage]]:
    """``batch`` as logical messages: consecutive messages of one album together, every other alone. With
    ``hold_trailing_album`` an album at the end of the batch is left out, because its other half may be the
    first messages of the next batch."""
    groups: list[list[TgMessage]] = []
    for message in batch:
        if groups and message.grouped_id is not None and groups[-1][0].grouped_id == message.grouped_id:
            groups[-1].append(message)
        else:
            groups.append([message])
    if hold_trailing_album and len(groups) > 1 and groups[-1][0].grouped_id is not None:
        groups.pop()
    return groups


def _size_words(size: int) -> str:
    return f"{size / (1 << 20):.1f} MB" if size >= 1 << 20 else f"{max(1, size // 1024)} KB"


@dataclass
class _Control:
    stop: str = ""
    """``pause`` or ``cancel`` once the operator asked; the job leaves at the next safe point."""
    wake: asyncio.Event = field(default_factory=asyncio.Event)


COUNT_WALK_PAGE = 100
COUNT_WALK_MAX = 3000
"""How far a range is walked to be counted: thirty requests of a hundred messages. A longer range is announced
without a number rather than paid for with a minute of requests before the import has begun."""
COUNT_KEPT_SECONDS = 300.0

@dataclass(frozen=True)
class Covered:
    """What one earlier import read: the messages after ``first`` up to ``last``, from ``since`` on (all when None)."""

    since: datetime | None
    first: int
    last: int

    def holds(self, message: TgMessage) -> bool:
        return self.first < message.id <= self.last and (self.since is None or message.date >= self.since)


def _instant(raw: str | None) -> datetime | None:
    if not raw:
        return None
    parsed = datetime.fromisoformat(raw)
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def covered_ranges(jobs: list[dict[str, Any]]) -> list[Covered]:
    """What the chat's earlier imports read, oldest job first, no message twice. A job lists the runs of
    messages it handed over; one that lists none is from when a job began at the newest message any earlier
    job had reached and read on from its date, so that is its one range."""
    ranges: list[Covered] = []
    reached = 0
    for job in sorted(jobs, key=lambda j: j["created_at"]):
        options = dict((job.get("stats") or {}).get("options") or {})
        last = int(job["last_message_id"])
        if "read" in options:
            ranges += [Covered(None, int(first), int(end)) for first, end in options["read"]]
        elif last > reached:
            ranges.append(Covered(_instant(options.get("since_date")), reached, last))
        reached = max(reached, last)
    return ranges


class TelegramImporter:
    """Runs the import jobs of one account, one at a time."""

    def __init__(
        self,
        store: AtlasStore,
        bridge: BridgeSource,
        submit: Submit,
        *,
        publish: Publish | None = None,
        sleep: Sleep = asyncio.sleep,
        batch_size: int = BATCH_SIZE,
        retry_delays: Sequence[float] = RETRY_DELAYS,
        session_id: Callable[[], Awaitable[str | None]] | None = None,
    ) -> None:
        self.store = store
        self._bridge = bridge
        self._submit = submit
        self._publish = publish
        self._sleep = sleep
        self.batch_size = max(2, min(int(batch_size), 100))
        self._retry_delays = tuple(retry_delays)
        self._titles: dict[str, str] | None = None
        self._counts: dict[tuple[Any, ...], tuple[float, int | None]] = {}
        """The account's dialogs by id, read once when a forward has no name of its own."""
        self._session_id = session_id
        self._task: asyncio.Task[None] | None = None
        self._job_id: str | None = None
        self._control = _Control()

    # views

    @staticmethod
    def view(job: dict[str, Any]) -> dict[str, Any]:
        stats = dict(job.get("stats") or {})
        options = stats.pop("options", {}) or {}
        flood_until = stats.pop("flood_wait_until", None)
        flood_seconds = int(stats.pop("flood_wait_seconds", 0) or 0)
        counts = {**empty_stats(), **{k: v for k, v in stats.items() if isinstance(v, int)}}
        return {
            "id": job["id"],
            "chat_id": job["chat_id"],
            "chat_title": job["chat_title"],
            "source_kind": job["source_kind"],
            "status": job["status"],
            "total_estimated": job["total_estimated"],
            "processed_count": job["processed_count"],
            "last_message_id": job["last_message_id"],
            "flood_wait_seconds": flood_seconds if job["status"] == "running" else 0,
            "flood_wait_until": flood_until if job["status"] == "running" else None,
            "include_media": bool(options.get("include_media", True)),
            "max_file_mb": options.get("max_file_mb", DEFAULT_MAX_FILE_MB),
            "since_date": options.get("since_date"),
            # Whether ``total_estimated`` is a count of the chosen range; when it is not, the page says "N so far".
            "total_known": bool(options.get("total_known", True)) or job["status"] == "done",
            "first_message_at": options.get("first_message_at"),
            "last_message_at": options.get("last_message_at"),
            "stats": counts,
            "skipped": list(stats.get("skipped", [])) if isinstance(stats.get("skipped"), list) else [],
            "error": job["error"],
            "created_at": job["created_at"],
            "updated_at": job["updated_at"],
        }

    async def get(self, job_id: str) -> dict[str, Any]:
        job = await self.store.get_import_job(job_id)
        if job is None:
            raise JobNotFound(f"no import job {job_id}")
        return self.view(job)

    async def list(self, limit: int = 50) -> list[dict[str, Any]]:
        return [self.view(job) for job in await self.store.list_import_jobs(limit=limit)]

    def running_job_id(self) -> str | None:
        return self._job_id if self._task is not None and not self._task.done() else None

    async def _announce(self, job: dict[str, Any]) -> None:
        if self._publish is None:
            return
        view = self.view(job)
        payload = {key: view[key] for key in ("status", "processed_count", "total_estimated", "total_known", "last_message_id",
                                               "flood_wait_seconds", "flood_wait_until", "chat_id", "chat_title",
                                               "stats", "error")}
        try:
            await self._publish("atlas.import.progress", {"job_id": job["id"], **payload})
        except Exception as exc:  # noqa: BLE001 - progress is advisory; the job is the record
            logger.debug("atlas.import.progress not published: %s", type(exc).__name__)

    # control

    async def pending(self, chat_id: str = "saved", since_date: datetime | None = None) -> int | None:
        """How many messages a new import of ``chat_id`` would read: those on or after ``since_date`` (all of
        them without one) that no earlier import read. Asked before an import starts, so the page can say
        what compiling them will cost; None when the range is too long to count."""
        bridge = await self._bridge()
        chat = await bridge.describe_chat(chat_id)
        jobs = [job for job in await self.store.list_import_jobs(limit=500) if job["chat_id"] == chat.id]
        return await self._range_count(bridge, chat.id, since_date, jobs)

    async def _range_count(self, bridge: ReadOnlyTelegramBridge, chat_id: str, since: datetime | None, jobs: list[dict[str, Any]]) -> int | None:
        """The messages an import from ``since`` will read. Without a date it is the chat's count less what
        earlier jobs read. With one the range is walked as the import will walk it, stepping over earlier
        imports, because Telegram counts no part of a chat: asked through a search with a lower date it gave
        the whole chat's count, and every range read "4657". A walk past ``COUNT_WALK_MAX`` gives None, and
        an answer is kept a few minutes, since the page asks again at every change of the date."""
        covered = covered_ranges(jobs)
        key = (chat_id, since, tuple(covered))
        kept = self._counts.get(key)
        if kept is not None and kept[0] > asyncio.get_running_loop().time():
            return kept[1]
        try:
            if since is None:
                counted: int | None = max(await bridge.count_messages(chat_id) - sum(int(job["processed_count"]) for job in jobs), 0)
            else:
                counted, checkpoint = 0, 0
                while counted is not None:
                    batch = [m async for m in bridge.iter_messages(chat_id, limit=COUNT_WALK_PAGE, after_id=checkpoint, since_date=since, oldest_first=True)]
                    if not batch:
                        break
                    for message in batch:
                        block = next((b for b in covered if b.holds(message)), None)
                        if block is not None:
                            checkpoint = max(checkpoint, block.last)
                            break
                        counted, checkpoint = counted + 1, message.id
                    if counted > COUNT_WALK_MAX:
                        counted = None
        except TelegramError:
            return None
        self._counts = {key: (asyncio.get_running_loop().time() + COUNT_KEPT_SECONDS, counted)}
        return counted

    async def start(
        self,
        *,
        chat_id: str = "saved",
        since_date: datetime | None = None,
        include_media: bool = True,
        max_file_mb: float = DEFAULT_MAX_FILE_MB,
    ) -> dict[str, Any]:
        """A new job for ``chat_id``, or the paused job of that chat resumed. Refused while another runs
        and before any message is read when the chat is not readable."""
        if self.running_job_id() is not None:
            raise ImportRunning("an import is already running; pause or cancel it first")
        bridge = await self._bridge()
        chat = await bridge.describe_chat(chat_id)
        jobs = [job for job in await self.store.list_import_jobs(limit=500) if job["chat_id"] == chat.id]
        for job in jobs:
            if job["status"] == "paused":
                return await self.resume(job["id"])
        # Every job reads from the chat's first message and steps over what earlier jobs read. A job once began
        # at the newest message any earlier job had reached, so after an import of the last three days an
        # import "since October" read nothing: all of October lay before that point.
        covered = covered_ranges(jobs)
        total = await self._range_count(bridge, chat.id, since_date, jobs)
        session_id = await self._session_id() if self._session_id is not None else None
        job = await self.store.create_import_job(
            session_id=session_id,
            source_kind="tg_saved" if chat.kind == "saved" else "tg_chat",
            chat_id=chat.id,
            chat_title=chat.title,
            total_estimated=total or 0,
            status="running",
        )
        options = {"include_media": bool(include_media), "max_file_mb": float(max_file_mb),
                   "since_date": since_date.isoformat() if since_date else None, "total_known": total is not None,
                   "first_message_at": None, "last_message_at": None, "read": [],
                   "covered": [[block.since.isoformat() if block.since else None, block.first, block.last] for block in covered]}
        job = await self.store.update_import_job(job["id"], last_message_id=0,
                                                 stats={**empty_stats(), "options": options, "skipped": []})
        self._launch(job["id"])
        await self._announce(job)
        return self.view(job)

    def _launch(self, job_id: str) -> None:
        self._control = _Control()
        self._job_id = job_id
        self._task = asyncio.get_running_loop().create_task(self._run(job_id), name=f"atlas-telegram-import-{job_id}")

    async def pause(self, job_id: str) -> dict[str, Any]:
        return await self._stop(job_id, "pause")

    async def cancel(self, job_id: str) -> dict[str, Any]:
        return await self._stop(job_id, "cancel")

    async def _stop(self, job_id: str, how: str) -> dict[str, Any]:
        job = await self.store.get_import_job(job_id)
        if job is None:
            raise JobNotFound(f"no import job {job_id}")
        if job["status"] in FINISHED:
            raise JobFinished(f"the import is already {job['status']}")
        if self.running_job_id() == job_id:
            self._control.stop = how
            self._control.wake.set()
            # The job leaves after the message in hand is handed over; waiting for it here makes the
            # answer say what the job now is rather than what it was a moment ago.
            with contextlib.suppress(asyncio.TimeoutError, asyncio.CancelledError):
                await asyncio.wait_for(asyncio.shield(self._task), timeout=5)  # type: ignore[arg-type]
            return await self.get(job_id)
        status = "paused" if how == "pause" else "cancelled"
        if job["status"] == status:
            return self.view(job)
        updated = await self.store.update_import_job(job_id, status=status)
        await self._announce(updated)
        return self.view(updated)

    async def resume(self, job_id: str) -> dict[str, Any]:
        job = await self.store.get_import_job(job_id)
        if job is None:
            raise JobNotFound(f"no import job {job_id}")
        if job["status"] in FINISHED:
            raise JobFinished(f"the import is already {job['status']}")
        running = self.running_job_id()
        if running == job_id:
            return self.view(job)
        if running is not None:
            raise ImportRunning("another import is running; pause or cancel it first")
        job = await self.store.update_import_job(job_id, status="running", error="")
        self._launch(job_id)
        await self._announce(job)
        return self.view(job)

    async def start_up(self) -> None:
        """Pick up the job the last run of the host left running (see the module docstring)."""
        running = await self.store.list_import_jobs(status="running", limit=50)
        if not running:
            return
        try:
            await self._bridge()
            usable = True
        except TelegramError:
            usable = False
        for index, job in enumerate(sorted(running, key=lambda j: j["updated_at"], reverse=True)):
            if usable and index == 0:
                self._launch(job["id"])
                continue
            updated = await self.store.update_import_job(
                job["id"], status="paused", error="" if usable else "not_logged_in")
            await self._announce(updated)

    async def close(self, grace: float = 10.0) -> None:
        """Stop for shutdown. The job stays ``running`` in the table, so the next start resumes it.

        The message in hand is let finish first: cancelling inside ``submit`` would leave a drop made but
        not checkpointed, and the resumed job would make it a second time. Only a ``submit`` that outlasts
        ``grace`` is cancelled, and that one message may then come twice.
        """
        task = self._task
        if task is None or task.done():
            return
        self._control.stop = "shutdown"
        self._control.wake.set()
        with contextlib.suppress(asyncio.TimeoutError, asyncio.CancelledError, Exception):
            await asyncio.wait_for(asyncio.shield(task), timeout=grace)
        if not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    # the job

    async def _patch(self, job_id: str, **changes: Any) -> dict[str, Any]:
        return await self.store.update_import_job(job_id, **changes)

    async def _stats_patch(self, job: dict[str, Any], stats: dict[str, Any], **changes: Any) -> dict[str, Any]:
        return await self._patch(job["id"], stats=stats, **changes)

    async def _wait(self, seconds: float) -> None:
        """Sleep ``seconds`` unless the operator pauses or cancels first."""
        if self._control.stop:
            raise _Stopped
        sleeper = asyncio.ensure_future(self._sleep(seconds))
        waker = asyncio.ensure_future(self._control.wake.wait())
        try:
            await asyncio.wait({sleeper, waker}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for future in (sleeper, waker):
                future.cancel()
        if self._control.stop:
            raise _Stopped

    async def _patient(self, job: dict[str, Any], stats: dict[str, Any], call: Callable[[], Awaitable[Any]]) -> Any:
        """``call`` through flood waits and dropped connections. A flood wait is slept in full and shown;
        a dropped connection is retried after the :data:`RETRY_DELAYS`, then given up as
        :class:`TelegramUnavailable`."""
        attempt = 0
        while True:
            if self._control.stop:
                raise _Stopped
            try:
                return await call()
            except FloodWait as exc:
                seconds = exc.seconds + FLOOD_MARGIN_SECONDS
                # The lookups before filing knock on the same account: they keep off until the wait is over.
                TELEGRAM_PACE.hold(seconds)
                until = (datetime.now(UTC) + timedelta(seconds=seconds)).isoformat()
                flood = {**stats, "flood_wait_seconds": seconds, "flood_wait_until": until}
                await self._announce(await self._stats_patch(job, flood))
                await self._wait(seconds)
                await self._announce(await self._stats_patch(job, {**stats, "flood_wait_seconds": 0, "flood_wait_until": None}))
            except TelegramUnavailable:
                if attempt >= len(self._retry_delays):
                    raise
                await self._wait(self._retry_delays[attempt])
                attempt += 1

    async def _run(self, job_id: str) -> None:
        job = await self.store.get_import_job(job_id)
        if job is None:
            return
        stats: dict[str, Any] = dict(job["stats"] or {})
        options = dict(stats.get("options") or {})
        stats.setdefault("skipped", [])
        for key, value in empty_stats().items():
            stats.setdefault(key, value)
        since_raw = options.get("since_date")
        since = datetime.fromisoformat(since_raw) if since_raw else None
        if since is not None and since.tzinfo is None:
            since = since.replace(tzinfo=UTC)
        include_media = bool(options.get("include_media", True))
        max_bytes = int(float(options.get("max_file_mb", DEFAULT_MAX_FILE_MB)) * (1 << 20))
        checkpoint = int(job["last_message_id"])
        processed = int(job["processed_count"])
        covered = [Covered(_instant(raw_since), int(first), int(last)) for raw_since, first, last in options.get("covered") or []]
        try:
            bridge = await self._bridge()
            while True:
                if self._control.stop:
                    raise _Stopped
                batch: list[TgMessage] = await self._patient(job, stats, lambda after=checkpoint, chat=job["chat_id"]: self._read(bridge, chat, after, since))
                if not batch:
                    # Finished, the count is what was read: an estimate that was off is not left standing.
                    stats["options"] = {**options, "total_known": True}
                    job = await self._stats_patch(job, stats, status="done", total_estimated=processed)
                    await self._announce(job)
                    return
                full = len(batch) >= self.batch_size
                groups = logical_groups(batch, hold_trailing_album=full)
                for group in groups:
                    if self._control.stop:
                        raise _Stopped
                    block = next((b for b in covered if b.holds(group[0])), None)
                    if block is not None:
                        # An earlier import read this message and everything up to its own last one: go on
                        # from there, with nothing handed over twice.
                        checkpoint = max(checkpoint, block.last)
                        job = await self._stats_patch(job, stats, last_message_id=checkpoint)
                        break
                    await self._hand_over(bridge, job, stats, group, include_media, max_bytes)
                    # The run of messages this job read, for a later import to step over: one more message
                    # on the run it was on, or a new run after a date or an earlier import was stepped over.
                    runs = [list(run) for run in options.get("read") or []]
                    if runs and runs[-1][1] == checkpoint:
                        runs[-1][1] = group[-1].id
                    else:
                        runs.append([group[0].id - 1, group[-1].id])
                    options["read"] = runs
                    checkpoint = group[-1].id
                    processed += len(group)
                    # The range the import covered, for "Earlier imports" to name in words.
                    options["first_message_at"] = options.get("first_message_at") or group[0].date.isoformat()
                    options["last_message_at"] = group[-1].date.isoformat()
                    stats["options"] = options
                    job = await self._stats_patch(job, stats, last_message_id=checkpoint, processed_count=processed)
                await self._announce(job)
        except _Stopped:
            if self._control.stop == "shutdown":
                await self._stats_patch(job, {**stats, "flood_wait_seconds": 0, "flood_wait_until": None})
                return
            status = "paused" if self._control.stop == "pause" else "cancelled"
            job = await self._stats_patch(job, {**stats, "flood_wait_seconds": 0, "flood_wait_until": None}, status=status)
            await self._announce(job)
        except asyncio.CancelledError:
            raise
        except (ChatNotAllowed, NotLoggedIn, SessionRevoked, TelegramUnavailable) as exc:
            # Each of these can be put right by the operator (allow the chat again, log in, wait for the
            # network), so the job waits for them, paused at its checkpoint, rather than failing.
            job = await self._stats_patch(job, {**stats, "flood_wait_seconds": 0, "flood_wait_until": None},
                                          status="paused", error=exc.code)
            await self._announce(job)
        except Exception as exc:  # noqa: BLE001 - the job records why it stopped
            logger.exception("Telegram import %s failed", job_id)
            reason = exc.code if isinstance(exc, TelegramError) else type(exc).__name__
            job = await self._stats_patch(job, stats, status="failed", error=reason)
            await self._announce(job)
        finally:
            if self._job_id == job_id:
                self._job_id = None

    async def _read(self, bridge: ReadOnlyTelegramBridge, chat_id: str, after: int, since: datetime | None) -> list[TgMessage]:
        return [m async for m in bridge.iter_messages(chat_id, limit=self.batch_size, after_id=after, since_date=since, oldest_first=True)]

    async def _hand_over(
        self,
        bridge: ReadOnlyTelegramBridge,
        job: dict[str, Any],
        stats: dict[str, Any],
        group: list[TgMessage],
        include_media: bool,
        max_bytes: int,
    ) -> None:
        """One logical message to ``submit``: its text, the files it carries, and a note for each file left out."""
        stats["messages"] += len(group)
        real = [m for m in group if not m.service]
        if not real:
            stats["skipped_service"] += len(group)
            return
        first = real[0]
        album = f"tg:{first.chat_id}:{first.id}" + (f"-{real[-1].id}" if len(real) > 1 else "")
        if await self.store.removed_sources([album, *(f"tg:{m.chat_id}:{m.id}" for m in real)]):
            # The operator removed this message (and what was made of it) before: an import never brings it back.
            stats["skipped_removed"] = int(stats.get("skipped_removed") or 0) + len(group)
            return
        texts: list[str] = []
        if first.forwarded_from or first.forwarded_peer:
            origin = first.forwarded_from or await self._chat_title(bridge, first.forwarded_peer)
            texts.append(f"Forwarded from {origin}" if origin else "Forwarded message")
        texts += [m.text for m in real if m.text.strip()]
        files: list[RawItemResult] = []
        for message in real:
            media = message.media
            if media is None:
                continue
            if media.description:
                texts.append(f"[{media.kind}: {media.description}]")
            if media.self_destructing:
                stats["skipped_self_destructing"] += 1
                self._skip(stats, message, "self_destructing")
                texts.append(f"[a self-destructing {media.kind} was not kept]")
                continue
            if not media.downloadable or not include_media:
                continue
            if media.size > max_bytes:
                stats["skipped_large"] += 1
                self._skip(stats, message, "too_large")
                texts.append(f"[a {_size_words(media.size)} {media.kind} was not downloaded: over the {_size_words(max_bytes)} limit]")
                continue
            try:
                download = await self._patient(job, stats, lambda m=message: bridge.download_media(m.chat_id, m.id, max_bytes=max_bytes))
            except (MediaTooLarge, MediaSelfDestructing) as exc:
                key = "skipped_large" if isinstance(exc, MediaTooLarge) else "skipped_self_destructing"
                stats[key] += 1
                self._skip(stats, message, exc.code)
                continue
            except (TelegramUnavailable, SessionRevoked, NotLoggedIn, ChatNotAllowed):
                raise
            except TelegramError as exc:
                stats["failed_media"] += 1
                self._skip(stats, message, exc.code)
                continue
            try:
                raw = await self.store.register_raw(
                    download.data, "tg", source_ref=f"tg:{message.chat_id}:{message.id}", mime=download.mime, filename=download.file_name, way="import")
            except AtlasRemoved:
                # The same picture the operator deleted, sent again in another message: kept out with the rest.
                stats["skipped_removed"] = int(stats.get("skipped_removed") or 0) + 1
                continue
            files.append(raw)
            stats["files"] += 1
        text = "\n\n".join(texts).strip()
        if not text and not files:
            stats["skipped_empty"] += len(group)
            return
        if len(real) > 1:
            stats["albums"] += 1
        source_ref = f"tg:{first.chat_id}:{first.id}" + (f"-{real[-1].id}" if len(real) > 1 else "")
        # Where a forward came from, when that is a public channel: the lookup before filing reads the original
        # post and its continuation by this, and by nothing else (a person or a group gives no channel here).
        forward = {"channel": first.forward_channel, "post": first.forward_post} if first.forward_channel else None
        if first.forward_user:
            # A person's public name: a key for their page, never something a lookup reads.
            forward = {**(forward or {}), "user": first.forward_user}
        try:
            await self._submit(text, files, "tg", source_ref, first.date, job["id"], forward=forward, author=author_of(first))
        except AtlasRemoved:
            stats["skipped_removed"] = int(stats.get("skipped_removed") or 0) + len(group)
            return
        stats["drops"] += 1

    async def _chat_title(self, bridge: ReadOnlyTelegramBridge, peer: str) -> str:
        """A forward's origin by its title, from the account's own list of dialogs (a listing reads no
        message, so it stays within the read-only bridge); '' when the account has no such dialog."""
        if not peer or peer == "unknown":
            return ""
        titles = self._titles
        if titles is None:
            titles = {}
            try:
                async for dialog in bridge.iter_dialogs(limit=5000):
                    titles[str(dialog.id)] = dialog.title
            except TelegramError:
                logger.info("atlas telegram: dialogs not listed; forwards are named without their origin")
            self._titles = titles
        return titles.get(peer, "")

    @staticmethod
    def _skip(stats: dict[str, Any], message: TgMessage, reason: str) -> None:
        skipped = stats.setdefault("skipped", [])
        if len(skipped) < SKIPPED_KEPT:
            media = message.media
            skipped.append({"message_id": message.id, "kind": media.kind if media else "", "size": media.size if media else 0, "reason": reason})


def queued_drop_submit(store: AtlasStore) -> Submit:
    """A ``submit`` that only queues a drop in the store, for an installation whose ingest engine has not
    registered its own: the message is kept, and the engine picks the queued drops up when it arrives."""

    async def submit(text: str, files: list[RawItemResult], source_kind: str, source_ref: str, when: datetime, job: str = "",
                     forward: dict[str, Any] | None = None, author: dict[str, Any] | None = None) -> str:
        # Marked as the engine marks it, so the engine taking it up later fences it and files it without asking.
        drop = await store.create_drop(raw_id=files[0].id if files else None, author_input=text, status="queued",
                                       trace=[{"source": source_ref, "files": [f.id for f in files], "untrusted": source_kind, "import": job or None,
                                               "at": when.isoformat(), "forward": forward, **({"author": author} if author else {})}])
        if author and files:
            await store.set_raw_author([f.id for f in files], author)
        return str(drop["id"])

    return submit


__all__ = [
    "BATCH_SIZE",
    "DEFAULT_MAX_FILE_MB",
    "ImportRunning",
    "JobFinished",
    "JobNotFound",
    "Submit",
    "TelegramImporter",
    "author_of",
    "logical_groups",
    "queued_drop_submit",
]


@dataclass
class AtlasTelegram:
    """What the routes and the tools share: the account, its importer and the store they write to. The
    application builds one (``daedalus.extensions.api_atlas_telegram.telegram_services``); a session that
    should have the Telegram tools carries it in its services as ``extra["atlas_telegram"]``."""

    account: Any
    importer: TelegramImporter
    store: AtlasStore
