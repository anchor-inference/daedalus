"""Importing Saved Messages: albums as one drop, files within the limit, exact resumption, flood waits, back-pressure."""

from __future__ import annotations

import asyncio
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from telethon.tl import functions

from daedalus.atlas.telegram_client import ChatNotAllowed, ChatPolicy, NotLoggedIn, ReadOnlyTelegramBridge
from daedalus.atlas.telegram_importer import ImportRunning, JobFinished, TelegramImporter, logical_groups
from daedalus.config import Settings
from daedalus.stores.atlas import AtlasStore, RawItemResult
from daedalus.stores.database import Database
from tests.support.fake_telegram import CHANNEL_ID, ME_ID, PERSON_ID, FakeMessage, FakeTelegramClient, File, Media


@pytest.fixture(autouse=True)
def fresh_pace() -> Any:
    """The account's flood wait is one object for the whole process, as it is for the host's one account. A test
    here that meets a flood wait held it for the tests after it, and the lookups of the next module's tests then
    filed a forwarded post "from its own words" without reading it, failing only when this module ran first."""
    from daedalus.atlas.enrich import TELEGRAM_PACE

    before = TELEGRAM_PACE.until
    yield
    TELEGRAM_PACE.until = before


class Ingest:
    """The fake ingest engine: records every drop, can be slow, and checks it is never called twice at once."""

    def __init__(self, delay: float = 0.0) -> None:
        self.drops: list[dict[str, Any]] = []
        self.delay = delay
        self.in_flight = 0
        self.most_in_flight = 0
        self.after: dict[int, Any] = {}

    async def __call__(self, text: str, files: list[RawItemResult], source_kind: str, source_ref: str, when: datetime, job: str = "", forward: Any = None, author: Any = None) -> str:
        self.in_flight += 1
        self.most_in_flight = max(self.most_in_flight, self.in_flight)
        try:
            if self.delay:
                await asyncio.sleep(self.delay)
            self.drops.append({"text": text, "files": list(files), "kind": source_kind, "ref": source_ref, "when": when})
            hook = self.after.pop(len(self.drops), None)
            if hook is not None:
                await hook()
            return f"drop-{len(self.drops)}"
        finally:
            self.in_flight -= 1


class Events:
    def __init__(self) -> None:
        self.seen: list[dict[str, Any]] = []

    async def __call__(self, event_type: str, payload: dict[str, Any]) -> None:
        assert event_type == "atlas.import.progress"
        self.seen.append(payload)


class Sleeps:
    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


def _world(db: Database, settings: Settings, client: FakeTelegramClient | None = None, *, allow: set[str] = frozenset(),  # type: ignore[assignment]
           batch_size: int = 25, ingest: Ingest | None = None, logged_in: bool = True,
           retry_delays: tuple[float, ...] = (0.0, 0.0)) -> tuple[TelegramImporter, FakeTelegramClient, Ingest, Events, Sleeps, AtlasStore]:
    client = client or FakeTelegramClient()
    store = AtlasStore(db, settings.atlas_dir)

    async def policy() -> ChatPolicy:
        return ChatPolicy(frozenset(allow))

    bridge = ReadOnlyTelegramBridge(client, policy)

    async def source() -> ReadOnlyTelegramBridge:
        if not logged_in:
            raise NotLoggedIn("no Telegram account is logged in")
        return bridge

    ingest = ingest or Ingest()
    events = Events()
    sleeps = Sleeps()
    importer = TelegramImporter(store, source, ingest, publish=events, sleep=sleeps, batch_size=batch_size, retry_delays=retry_delays)
    return importer, client, ingest, events, sleeps, store


async def _finish(importer: TelegramImporter, job_id: str, timeout: float = 120) -> dict[str, Any]:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if importer.running_job_id() != job_id:
            return await importer.get(job_id)
        await asyncio.sleep(0.01)
    raise AssertionError("the import never stopped")


async def _drops(importer: TelegramImporter, ingest: Ingest, job_id: str, count: int, timeout: float = 60) -> None:
    """Wait until the engine has ``count`` drops. These waits were open-ended loops: an import that stopped
    early (failed, paused) left the test polling for ever, and a run of these tests once sat for hours with
    no output. Now it fails, saying what the job had become."""
    deadline = asyncio.get_running_loop().time() + timeout
    while len(ingest.drops) < count:
        if importer.running_job_id() != job_id or asyncio.get_running_loop().time() > deadline:
            job = await importer.get(job_id)
            raise AssertionError(f"the import stopped at {len(ingest.drops)} drops: {job['status']} {job.get('error')!r}")
        await asyncio.sleep(0.005)


def _expected(client: FakeTelegramClient, include_media: bool = True) -> tuple[int, int]:
    """Logical drops and albums an import of Saved Messages should produce, worked out from the fake's own data:
    a group makes a drop when something of it is worth keeping (text, a forward, a file, a note about a file)."""
    groups = logical_groups([_plain(m) for m in client.chats[ME_ID]], hold_trailing_album=False)
    drops = albums = 0
    for group in groups:
        real = [m for m in group if not m.service]
        if not real:
            continue
        kept = any(m.text.strip() or m.forwarded_from for m in real) or any(
            m.media is not None and (m.media.description or m.media.self_destructing or (include_media and m.media.downloadable))
            for m in real)
        if kept:
            drops += 1
            albums += len(real) > 1
    return drops, albums


def _plain(message: FakeMessage) -> Any:
    from daedalus.atlas.telegram_client import _message_of

    return _message_of(message, str(ME_ID))


async def test_saved_messages_import_whole_with_albums_as_one_drop(db: Database, settings: Settings) -> None:
    importer, client, ingest, events, _, store = _world(db, settings)
    job = await importer.start()
    assert job["source_kind"] == "tg_saved" and job["chat_title"] == "Saved Messages" and job["total_estimated"] == len(client.chats[ME_ID])
    done = await _finish(importer, job["id"])
    assert done["status"] == "done", done
    drops, albums = _expected(client)
    assert len(ingest.drops) == drops and done["stats"]["albums"] == albums > 50
    assert done["last_message_id"] == client.chats[ME_ID][-1].id
    assert done["processed_count"] == len(client.chats[ME_ID]) == done["stats"]["messages"]
    album_drops = [d for d in ingest.drops if "альбом" in d["text"]]
    assert len(album_drops) == albums and all(len(d["files"]) == 3 and d["ref"].count("-") == 1 for d in album_drops)
    assert len({d["ref"] for d in ingest.drops}) == len(ingest.drops)
    stats = done["stats"]
    assert stats["skipped_large"] == sum(1 for m in client.chats[ME_ID] if m.file and m.file.size > 25 << 20) > 0
    assert stats["skipped_self_destructing"] == 1 and stats["skipped_service"] > 0
    large = [d for d in ingest.drops if "talk" in d["text"] or "видео с конференции" in d["text"]]
    assert large and all(not d["files"] and "over the 25.0 MB limit" in d["text"] for d in large)
    assert any("self-destructing photo was not kept" in d["text"] for d in ingest.drops)
    assert any(d["text"].startswith("Forwarded from Канал «Полезное»") for d in ingest.drops)
    voice = next(d for d in ingest.drops if d["files"] and d["files"][0].mime == "audio/ogg")
    assert voice["kind"] == "tg" and (settings.atlas_dir / voice["files"][0].path).is_file()
    assert ingest.most_in_flight == 1
    history = Counter(client.requests)[functions.messages.GetHistoryRequest]
    assert len(client.chats[ME_ID]) / 25 <= history <= len(client.chats[ME_ID]) / 22 + 2
    assert events.seen[-1]["status"] == "done" and events.seen[-1]["job_id"] == job["id"]
    assert set(events.seen[0]) >= {"job_id", "status", "processed_count", "total_estimated", "last_message_id", "flood_wait_seconds"}
    raws = await store.list_raw_items(source_kind="tg", limit=5000)
    assert len(raws) == stats["files"]


async def test_an_album_cut_by_the_batch_edge_is_still_one_drop(db: Database, settings: Settings) -> None:
    client = FakeTelegramClient()
    client.chats[ME_ID] = client.chats[ME_ID][:400]
    importer, client, ingest, _, _, _ = _world(db, settings, client, batch_size=7)
    done = await _finish(importer, (await importer.start(include_media=False))["id"])
    assert done["status"] == "done"
    albums = [d for d in ingest.drops if "альбом" in d["text"]]
    groups = {m.grouped_id for m in client.chats[ME_ID] if m.grouped_id}
    assert len(albums) == len(groups) == done["stats"]["albums"]
    assert all(d["files"] == [] for d in ingest.drops)
    assert functions.upload.GetFileRequest not in client.requests


async def test_pause_and_resume_take_every_message_exactly_once(db: Database, settings: Settings) -> None:
    client = FakeTelegramClient()
    client.chats[ME_ID] = client.chats[ME_ID][:600]
    importer, client, ingest, events, _, _ = _world(db, settings, client)
    job_id = ""

    async def pause() -> None:
        asyncio.get_running_loop().create_task(importer.pause(job_id))

    ingest.after[137] = pause
    job_id = (await importer.start(include_media=False))["id"]
    paused = await _finish(importer, job_id)
    assert paused["status"] == "paused" and len(ingest.drops) in (137, 138)
    await importer.resume(job_id)
    with pytest.raises(ImportRunning):
        await importer.start()
    done = await _finish(importer, job_id)
    assert done["status"] == "done"
    refs = [d["ref"] for d in ingest.drops]
    assert len(refs) == len(set(refs)) == _expected(client, include_media=False)[0]


async def test_a_shutdown_mid_import_is_resumed_at_start_up_without_a_gap_or_a_repeat(db: Database, settings: Settings) -> None:
    client = FakeTelegramClient()
    client.chats[ME_ID] = client.chats[ME_ID][:500]
    ingest = Ingest(delay=0.002)
    importer, client, ingest, _, _, store = _world(db, settings, client, ingest=ingest)
    job_id = (await importer.start(include_media=False))["id"]
    await _drops(importer, ingest, job_id, 100)
    await importer.close()
    stored = await store.get_import_job(job_id)
    assert stored is not None and stored["status"] == "running" and stored["last_message_id"] > 0
    restarted, _, _, _, _, _ = _world(db, settings, client, ingest=ingest)
    await restarted.start_up()
    assert restarted.running_job_id() == job_id
    done = await _finish(restarted, job_id)
    assert done["status"] == "done"
    refs = [d["ref"] for d in ingest.drops]
    assert len(refs) == len(set(refs)) == _expected(client, include_media=False)[0]


async def test_a_running_job_is_paused_at_start_up_when_the_account_is_gone(db: Database, settings: Settings) -> None:
    store = AtlasStore(db, settings.atlas_dir)
    job = await store.create_import_job(session_id=None, source_kind="tg_saved", chat_id=str(ME_ID), chat_title="Saved Messages")
    importer, *_ = _world(db, settings, logged_in=False)
    await importer.start_up()
    after = await importer.get(job["id"])
    assert after["status"] == "paused" and after["error"] == "not_logged_in"


async def test_a_flood_wait_sleeps_its_seconds_and_two_more_and_shows_them(db: Database, settings: Settings) -> None:
    client = FakeTelegramClient()
    client.chats[ME_ID] = client.chats[ME_ID][:120]
    client.flood[functions.messages.GetHistoryRequest] = [30]
    client.flood[functions.upload.GetFileRequest] = [5]
    importer, client, ingest, events, sleeps, _ = _world(db, settings, client)
    done = await _finish(importer, (await importer.start())["id"])
    assert done["status"] == "done" and sleeps.calls == [32, 7]
    shown = [e for e in events.seen if e["flood_wait_seconds"]]
    assert [e["flood_wait_seconds"] for e in shown] == [32, 7] and all(e["flood_wait_until"] for e in shown)
    assert done["flood_wait_seconds"] == 0
    assert len({d["ref"] for d in ingest.drops}) == len(ingest.drops) == _expected(client)[0]


async def test_a_dropped_connection_is_retried_then_paused_and_resumed(db: Database, settings: Settings) -> None:
    client = FakeTelegramClient()
    client.chats[ME_ID] = client.chats[ME_ID][:200]
    client.drop[functions.messages.GetHistoryRequest] = 2
    importer, client, ingest, _, _, _ = _world(db, settings, client)
    done = await _finish(importer, (await importer.start(include_media=False))["id"])
    assert done["status"] == "done"
    first = len(ingest.drops)
    client.chats[ME_ID] += [FakeMessage(ME_ID, 900_000 + k, datetime(2030, 1, 1, tzinfo=UTC) + timedelta(minutes=k), text=f"новое {k}")
                            for k in range(60)]
    client.drop[functions.messages.GetHistoryRequest] = 1
    job = await importer.start(include_media=False)
    client.drop[functions.messages.GetHistoryRequest] = 50
    paused = await _finish(importer, job["id"])
    assert paused["status"] == "paused" and paused["error"] == "telegram_unavailable"
    client.drop.clear()
    resumed = await importer.start(include_media=False)  # the paused job of the chat is resumed, not doubled
    assert resumed["id"] == job["id"]
    finished = await _finish(importer, job["id"])
    assert finished["status"] == "done"
    assert len(ingest.drops) == first + 60 and len({d["ref"] for d in ingest.drops}) == len(ingest.drops)


async def test_an_import_from_an_earlier_date_reads_what_lies_before_the_last_one(db: Database, settings: Settings) -> None:
    """After an import of the last few days, one "since" a month before read nothing: it began where the
    first had ended. It reads the older part, steps over what the first read, and counts only its own."""
    client = FakeTelegramClient()
    client.chats[ME_ID] = saved = client.chats[ME_ID][:120]
    importer, client, ingest, _, _, _ = _world(db, settings, client)
    late, early = saved[-10].date - timedelta(seconds=1), saved[-60].date - timedelta(seconds=1)
    assert await importer.pending(since_date=late) == 10
    recent = await _finish(importer, (await importer.start(since_date=late, include_media=False))["id"])
    assert recent["status"] == "done" and recent["processed_count"] == 10
    assert await importer.pending(since_date=early) == 50
    assert await importer.pending() == 110
    job = await importer.start(since_date=early, include_media=False)
    assert job["total_estimated"] == 50
    older = await _finish(importer, job["id"])
    assert older["status"] == "done" and older["processed_count"] == 50
    assert len({d["ref"] for d in ingest.drops}) == len(ingest.drops), "nothing was handed over twice"
    client.chats[ME_ID] += [FakeMessage(ME_ID, 900_000, datetime(2030, 1, 1, tzinfo=UTC), text="новое")]
    assert await importer.pending(since_date=early) == 1
    assert await importer.pending() == 61
    rest = await _finish(importer, (await importer.start(include_media=False))["id"])
    assert rest["processed_count"] == 61 and len({d["ref"] for d in ingest.drops}) == len(ingest.drops)
    assert await importer.pending() == 0


async def test_a_second_run_reads_only_what_is_new(db: Database, settings: Settings) -> None:
    client = FakeTelegramClient()
    client.chats[ME_ID] = client.chats[ME_ID][:90]
    importer, client, ingest, _, _, _ = _world(db, settings, client)
    first = await _finish(importer, (await importer.start(include_media=False))["id"])
    before = len(ingest.drops)
    again = await _finish(importer, (await importer.start(include_media=False))["id"])
    assert again["status"] == "done" and len(ingest.drops) == before and again["processed_count"] == 0
    assert again["last_message_id"] == first["last_message_id"]


async def test_since_date_skips_older_messages(db: Database, settings: Settings) -> None:
    client = FakeTelegramClient()
    importer, client, ingest, _, _, _ = _world(db, settings, client)
    cut = client.chats[ME_ID][2500].date
    done = await _finish(importer, (await importer.start(since_date=cut, include_media=False))["id"])
    assert done["status"] == "done" and ingest.drops and all(d["when"] > cut for d in ingest.drops)


async def test_a_chat_that_was_not_allowed_cannot_be_imported(db: Database, settings: Settings) -> None:
    importer, client, ingest, _, _, store = _world(db, settings, allow={str(CHANNEL_ID)})
    with pytest.raises(ChatNotAllowed):
        await importer.start(chat_id=str(PERSON_ID))
    assert functions.messages.GetHistoryRequest not in client.requests and await store.list_import_jobs() == []
    job = await importer.start(chat_id=str(CHANNEL_ID))
    assert job["source_kind"] == "tg_chat"
    done = await _finish(importer, job["id"])
    assert done["status"] == "done" and len(ingest.drops) == 120


async def test_cancel_stops_for_good_and_controls_answer_finished_jobs(db: Database, settings: Settings) -> None:
    client = FakeTelegramClient()
    client.chats[ME_ID] = client.chats[ME_ID][:300]
    importer, client, ingest, _, _, _ = _world(db, settings, client, ingest=Ingest(delay=0.002))
    job = await importer.start(include_media=False)
    await _drops(importer, ingest, job["id"], 20)
    cancelled = await importer.cancel(job["id"])
    assert cancelled["status"] == "cancelled"
    for control in (importer.pause, importer.resume, importer.cancel):
        with pytest.raises(JobFinished):
            await control(job["id"])


async def test_an_import_waits_for_the_ingest_engine(db: Database, settings: Settings) -> None:
    """Back-pressure: with a slow engine the import is never more than one message ahead of it."""
    client = FakeTelegramClient()
    client.chats[ME_ID] = client.chats[ME_ID][:80]
    importer, client, ingest, _, _, store = _world(db, settings, client, ingest=Ingest(delay=0.01))
    job = await importer.start(include_media=False)
    await asyncio.sleep(0.2)
    stored = await store.get_import_job(job["id"])
    assert stored is not None
    taken = {int(d["ref"].split(":")[2].split("-")[0]) for d in ingest.drops}
    assert stored["last_message_id"] <= max(taken | {0}) + 30
    await importer.pause(job["id"])
    assert ingest.most_in_flight == 1


def test_a_self_destructing_media_message_is_never_downloadable() -> None:
    message = FakeMessage(ME_ID, 1, datetime.now(UTC), media=Media(ttl_seconds=5), photo=object(), file=File(10, "image/jpeg"))
    plain = _plain(message)
    assert plain.media is not None and plain.media.self_destructing and not plain.media.downloadable


def test_the_author_of_a_message_is_its_forwards_origin_or_someone_elses_sender_never_the_operator() -> None:
    from daedalus.atlas.telegram_client import TgMessage
    from daedalus.atlas.telegram_importer import author_of

    def message(**fields: Any) -> TgMessage:
        base: dict[str, Any] = {"id": 1, "chat_id": "900", "date": datetime(2026, 10, 6, tzinfo=UTC), "text": "т", "sender_id": "4242",
                                "sender_name": "Маша", "outgoing": False, "grouped_id": None, "reply_to_id": None, "forwarded_from": "",
                                "service": "", "media": None}
        return TgMessage(**(base | fields))

    assert author_of(message()) == {"name": "Маша", "keys": [["telegram", "user_id", "4242"]]}
    assert author_of(message(outgoing=True)) is None, "the operator's own message names no author"
    assert author_of(message(outgoing=True, forwarded_from="Пётр", forward_user="Petr_K")) == {"name": "Пётр", "keys": [["telegram", "username", "petr_k"]]}
    assert author_of(message(forwarded_from="Канал")) is None, "a forward from a channel or a hidden sender has no person to bind"
