"""Pages are titled by what a file is, and a forward names where it came from.

On the first real import pages were titled by the stored file's path with its id in front
("d02188…-received_file.xls", "e80d73…-video_note-305390735-330553.mp4"), and a forwarded message began
"Forwarded from peer -1002040323909"."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from telethon.tl.types import PeerChannel, PeerUser

from daedalus.atlas.extract import Extractors
from daedalus.atlas.ingest import AtlasIngest, CompileRequest, Proposal, file_title, parse_proposal
from daedalus.atlas.telegram_client import ChatPolicy, ReadOnlyTelegramBridge
from daedalus.atlas.telegram_importer import TelegramImporter
from daedalus.config import Settings
from daedalus.extensions.atlas import AtlasService
from daedalus.stores.atlas import AtlasStore, raw_name, without_stored_id
from daedalus.stores.database import Database
from tests.support.fake_telegram import ME_ID, PERSON_ID, FakeMessage, FakeTelegramClient, Forward

STORED = "d0218849690e87acc6879b2e-"


@pytest.fixture
async def store(db: Database, settings: Settings) -> AtlasStore:
    return AtlasStore(db, settings.atlas_dir)


class EchoesTheName:
    """A compiler that titles the page by whatever file name it was shown, as a model did."""

    def __init__(self) -> None:
        self.requests: list[CompileRequest] = []

    async def compile(self, request: CompileRequest) -> Proposal:
        self.requests.append(request)
        return parse_proposal({"summary": "файл", "sensitivity": "normal", "confidence": 0.9,
                               "create": [{"ref": "n", "title": f"{STORED}received_file.xls", "kind": "file", "body_md": request.text}]}, [])


def test_the_stored_id_is_taken_off_a_name() -> None:
    assert raw_name(f"raw/2026/11/29/{STORED}received_file.xls") == "received_file.xls"
    assert raw_name("raw/2026/11/29/plain-name.pdf") == "plain-name.pdf", "a name with a dash of its own keeps it"
    assert without_stored_id(f"{STORED}Отчёт за май") == "Отчёт за май"


async def test_a_page_made_from_a_file_is_not_titled_by_the_stored_path(store: AtlasStore) -> None:
    compiler = EchoesTheName()
    ingest = AtlasIngest(store, extractors=Extractors(), compiler=compiler, today=lambda: date(2026, 11, 29))
    drop = await ingest.run(data="Отчёт по сделкам за май\n".encode(), filename="received_file.txt", mime="text/plain", text="таблица из чата")
    page = await store.get_node(drop["created_nodes"][0], include_sensitive=True)
    assert page is not None and page["title"] == "received_file.xls"
    raw = await store.get_raw_item(drop["raw_id"])
    assert raw is not None and raw.path.rsplit("/", 1)[-1].startswith(raw.id), "the raw file keeps its id"


async def test_a_telegram_made_up_name_is_said_as_what_the_file_is(store: AtlasStore) -> None:
    raw = await store.register_raw(b"\x00\x00\x00\x18ftypmp42", "tg", "tg:1:2", "video/mp4", "video_note-305390735-330553.mp4")
    assert file_title(raw, "2025-05-08T10:00:00+00:00") == "Video note, 2025-05-08"
    other = await store.register_raw("%PDF-1.4 договор".encode(), "tg", "tg:1:3", "application/pdf", "договор аренды.pdf")
    assert file_title(other) == "договор аренды.pdf"


async def test_re_reading_titles_fixes_the_old_pages_once_and_can_be_undone(store: AtlasStore) -> None:
    service = AtlasService(store, AtlasIngest(store, extractors=Extractors(), compiler=EchoesTheName()), config=lambda: None, watch=False)
    table = await store.create_node(title=f"{STORED}received_file.xls", kind="file", body_md="таблица")
    note = await store.create_node(title="e80d73c9812ca90bc3fd7055-video_note-305390735-330553.mp4", kind="file")
    forward = await store.create_node(title="Пост о нейросетях", kind="thought", body_md="Forwarded from peer -1002040323909\n\nТекст поста")
    fine = await store.create_node(title="Поездка в Казань", kind="event")
    changed = await service.retitle()
    assert {c["slug"] for c in changed} == {table["slug"], note["slug"], forward["slug"]}
    assert (await store.get_node(table["slug"]))["title"] == "received_file.xls"  # type: ignore[index]
    renamed = await store.get_node(note["slug"])
    assert renamed is not None and renamed["title"].startswith("Video note, ") and note["title"] in renamed["aliases"], "the old title stays findable"
    body = (await store.get_node(forward["slug"]))["body_md"]  # type: ignore[index]
    assert "peer" not in body and body.startswith("Forwarded message")
    assert (await store.get_node(fine["slug"]))["version"] == fine["version"]  # type: ignore[index]
    assert await service.retitle() == [], "a second pass changes nothing"
    await store.undo_node(table["slug"])
    assert (await store.get_node(table["slug"]))["title"] == f"{STORED}received_file.xls"  # type: ignore[index]


class Drops:
    def __init__(self) -> None:
        self.texts: list[str] = []

    async def __call__(self, text: str, files: list[Any], source_kind: str, source_ref: str, when: datetime, job: str = "", forward: Any = None, author: Any = None) -> str:
        self.texts.append(text)
        return f"drop-{len(self.texts)}"


async def test_a_forward_names_its_origin_by_title_and_never_by_its_id(db: Database, settings: Settings) -> None:
    client = FakeTelegramClient()
    base = datetime(2025, 3, 1, tzinfo=UTC)
    client.chats[ME_ID] = [
        FakeMessage(ME_ID, 1, base, text="пост про модели", out=False, fwd_from=Forward(from_id=PeerUser(PERSON_ID))),
        FakeMessage(ME_ID, 2, base + timedelta(minutes=1), text="пост из закрытого канала", out=False, fwd_from=Forward(from_id=PeerChannel(1999999))),
        FakeMessage(ME_ID, 3, base + timedelta(minutes=2), text="с подписью", out=False, fwd_from=Forward(from_name="Канал «Полезное»")),
    ]
    store = AtlasStore(db, settings.atlas_dir)

    async def policy() -> ChatPolicy:
        return ChatPolicy(frozenset())

    bridge = ReadOnlyTelegramBridge(client, policy)

    async def source() -> ReadOnlyTelegramBridge:
        return bridge

    drops = Drops()

    async def publish(_event: str, _payload: dict[str, Any]) -> None:
        return None

    async def no_sleep(_seconds: float) -> None:
        return None

    importer = TelegramImporter(store, source, drops, publish=publish, sleep=no_sleep, retry_delays=(0.0,))
    job = await importer.start(chat_id="saved")
    for _ in range(500):
        if importer.running_job_id() != job["id"]:
            break
        await asyncio.sleep(0.01)
    assert len(drops.texts) == 3, drops.texts
    assert drops.texts[0].startswith("Forwarded from Мария Иванова"), drops.texts[0]
    assert drops.texts[1].startswith("Forwarded message") and "1999999" not in drops.texts[1] and "peer" not in drops.texts[1]
    assert drops.texts[2].startswith("Forwarded from Канал «Полезное»")


async def test_a_round_video_note_is_kept_and_says_it_is_not_watched(store: AtlasStore) -> None:
    ingest = AtlasIngest(store, extractors=Extractors(), compiler=EchoesTheName(), today=lambda: date(2026, 11, 29))
    drop = await ingest.run(data=b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64, filename="video_note-305390735-330553.mp4", mime="video/mp4")
    assert drop["status"] == "done" and drop["step"] == "kept" and drop["trace"][-1]["reason"] == "video_not_read"
    page = await store.get_node(drop["created_nodes"][0], include_sensitive=True)
    assert page is not None and page["title"].startswith("Video note, ") and page["frontmatter"]["unread"]["reason"] == "video_not_read"
