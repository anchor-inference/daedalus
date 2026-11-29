"""A drop is never lost because something could not read it.

The operator drops a thing so that it is kept. A voice note with no transcriber, a picture the vision
model cannot read, a scan with no text layer, a link that does not answer, a file of a kind nothing
reads, a model that is missing or talks nonsense: each ends the drop ``done`` with a page of its kind
that holds the original, whatever could be read, and an ``unread`` mark saying why. "Read again" and
the nightly pass read it once the missing reader is there. Only a fault of the vault itself fails a drop.
"""

from __future__ import annotations

import asyncio
import io
import time
import wave
from collections.abc import AsyncIterator
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from PIL import Image

from daedalus.atlas.extract import ExtractionError, Extractors
from daedalus.atlas.ingest import AtlasIngest, CompileRequest, CompilerUnavailable, Proposal, parse_proposal
from daedalus.config import AtlasConfig, Settings
from daedalus.extensions import api_atlas
from daedalus.extensions.atlas import AtlasService
from daedalus.stores.atlas import AtlasStore
from daedalus.stores.database import Database


class Confident:
    def __init__(self) -> None:
        self.requests: list[CompileRequest] = []

    async def compile(self, request: CompileRequest) -> Proposal:
        self.requests.append(request)
        own = next((c.slug for c in request.candidates if "own-page" in c.signals), None)
        if own:
            return parse_proposal({"summary": "прочитано", "confidence": 0.95, "patch": [{"slug": own, "append_md": "Разобрано моделью.", "reason": "read"}]}, [own])
        return parse_proposal({"summary": "x", "confidence": 0.95, "create": [{"ref": "n", "title": request.text[:40] or "Заметка", "kind": "thought"}]}, [])


class Broken:
    def __init__(self, exc: Exception) -> None:
        self.exc = exc

    async def compile(self, request: CompileRequest) -> Proposal:
        raise self.exc


class Deaf:
    async def transcribe(self, path: Path) -> str:
        raise ExtractionError("the engine is not installed", "transcription_failed")


class Hears:
    async def transcribe(self, path: Path) -> str:
        return "Купить билеты в Казань на пятницу"


class Blind:
    async def read(self, data: bytes, mime: str) -> tuple[str, str]:
        raise ExtractionError("no vision model is configured", "no_vision")


def png() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (40, 30), (10, 200, 10)).save(buffer, "PNG")
    return buffer.getvalue()


def voice() -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(16000)
        out.writeframes(b"\x00\x01" * 1600)
    return buffer.getvalue()


def scan() -> bytes:
    """A one-page PDF with no text layer at all, as a scanner writes it (here without even the picture)."""
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] >>"]
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(f"{number} 0 obj\n".encode() + body + b"\nendobj\n")
    xref = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        out.write(f"{offset:010d} 00000 n \n".encode())
    out.write(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return out.getvalue()


class Unreachable:
    async def fetch(self, url: str) -> Any:
        raise ExtractionError("the page could not be fetched: connection refused", "link_unreachable")


@pytest.fixture
async def store(db: Database, settings: Settings) -> AtlasStore:
    async def publish(event_type: str, payload: dict[str, Any]) -> None:
        return None

    return AtlasStore(db, settings.atlas_dir, publish=publish, index_interval=0.0)


def ingest(store: AtlasStore, compiler: Any = None, **readers: Any) -> AtlasIngest:
    return AtlasIngest(store, extractors=Extractors(**readers), compiler=compiler or Confident(), today=lambda: date(2026, 11, 29))


CASES = [
    ("voice, no transcriber", {"data": voice(), "filename": "voice-1640.ogg", "mime": "audio/ogg"}, {}, "no_transcriber", "thought"),
    ("voice, transcriber broken", {"data": voice(), "filename": "voice-1641.ogg", "mime": "audio/ogg"}, {"speech": Deaf()}, "transcription_failed", "thought"),
    ("picture, no vision model", {"data": png(), "filename": "IMG_2041.png", "mime": "image/png"}, {}, "no_vision", "image"),
    ("picture, vision refuses", {"data": png(), "filename": "IMG_2042.png", "mime": "image/png"}, {"pictures": Blind()}, "no_vision", "image"),
    ("picture, not a picture", {"data": b"\x89PNG not really", "filename": "broken.png", "mime": "image/png"}, {}, "bad_picture", "image"),
    ("scan with no text layer", {"data": scan(), "filename": "скан договора.pdf", "mime": "application/pdf"}, {}, "pdf_no_text", "file"),
    ("not a PDF at all", {"data": b"%PDF-1.4 garbage", "filename": "broken.pdf", "mime": "application/pdf"}, {}, "pdf_unreadable", "file"),
    ("link that does not answer", {"url": "https://example.org/статья"}, {"pages": Unreachable()}, "link_unreachable", "link"),
    ("link with no fetcher", {"url": "https://example.org/other"}, {}, "link_unreachable", "link"),
    ("a file nothing reads", {"data": b"\x00\x01\x02binary", "filename": "model.bin", "mime": "application/octet-stream"}, {}, "unknown_type", "file"),
]


@pytest.mark.parametrize(("label", "drop", "readers", "reason", "kind"), CASES, ids=[c[0] for c in CASES])
async def test_an_unreadable_drop_is_kept_as_a_page_of_its_kind_with_why(store: AtlasStore, label: str, drop: dict[str, Any], readers: dict[str, Any],
                                                                          reason: str, kind: str) -> None:
    compiler = Confident()
    done = await ingest(store, compiler, **readers).run(**drop)
    assert done["status"] == "done" and done["step"] == "kept", (label, done["error"], done["trace"][-1])
    assert done["error"] == "" and compiler.requests == [], "nothing is compiled from nothing"
    [slug] = done["created_nodes"]
    page = await store.get_node(slug, include_sensitive=True)
    assert page is not None and page["kind"] == kind
    assert page["frontmatter"]["unread"]["reason"] == reason and page["frontmatter"]["unread"]["drop"] == done["id"]
    raw = await store.get_raw_item(done["raw_id"], include_sensitive=True)
    assert raw is not None and raw.path in page["raw_refs"], "the page holds the original"
    assert (store.vault_dir / raw.path).is_file()
    kept = done["trace"][-1]
    assert kept["step"] == "kept" and kept["reason"] == reason and kept["slug"] == slug and kept["error"]


async def test_a_kept_drop_is_named_by_the_operator_or_its_file(store: AtlasStore) -> None:
    named = await ingest(store).run(data=voice(), filename="voice-1.ogg", mime="audio/ogg", text="Голосовое про ремонт кухни")
    # With the operator's words there is something to compile: the picture or recording unread is a note to the compiler.
    assert named["status"] == "done" and named["step"] == "done"
    bare = await ingest(store).run(data=voice() + b"\0", filename="voice-2.ogg", mime="audio/ogg")
    page = await store.get_node(bare["created_nodes"][0], include_sensitive=True)
    assert page is not None and page["title"] == "voice-2.ogg"


@pytest.mark.parametrize(("exc", "reason"), [(CompilerUnavailable("no model answers for the preset 'mid'"), "no_model"),
                                             (RuntimeError("401 Unauthorized"), "model_failed")])
async def test_a_model_that_is_missing_or_fails_keeps_the_drop(store: AtlasStore, exc: Exception, reason: str) -> None:
    done = await ingest(store, Broken(exc)).run(text="Мысль про переезд в Тбилиси весной")
    assert done["status"] == "done" and done["step"] == "kept"
    page = await store.get_node(done["created_nodes"][0], include_sensitive=True)
    assert page is not None and page["kind"] == "thought" and page["title"] == "Мысль про переезд в Тбилиси весной"
    assert page["frontmatter"]["unread"]["reason"] == reason and "Мысль про переезд" in page["body_md"]


async def test_a_fault_of_the_vault_still_fails_the_drop(store: AtlasStore) -> None:
    pipeline = ingest(store)
    captured = await pipeline.submit(data=voice(), filename="voice.ogg", mime="audio/ogg")
    (store.vault_dir / captured.raw.path).unlink()
    failed = await pipeline.process(captured.drop["id"])
    assert failed["status"] == "failed" and "FileNotFoundError" in failed["error"]
    assert (await store.counts(include_sensitive=True))["nodes"] == 0


# -- read again, by the operator and by the night ---------------------------------------------------


@pytest.fixture
async def service(store: AtlasStore) -> AsyncIterator[AtlasService]:
    found = AtlasService(store, ingest(store), config=lambda: AtlasConfig(), concurrency=1, watch=False)
    await found.start()
    yield found
    await found.stop()


@pytest.fixture
async def client(service: AtlasService, db: Database, settings: Settings) -> AsyncIterator[httpx.AsyncClient]:
    api = FastAPI()
    app = SimpleNamespace(extensions={"atlas": service}, db=db, settings=settings)
    api_atlas.register(api, app, lambda: {})  # type: ignore[arg-type]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="http://127.0.0.1") as found:
        yield found


async def settle(client: httpx.AsyncClient, drop_id: str, *steps: str) -> dict[str, Any]:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        drop = (await client.get(f"/api/atlas/drops/{drop_id}")).json()
        if drop["status"] in ("done", "failed", "needs_clarification") and (not steps or drop["step"] in steps):
            return drop
        await asyncio.sleep(0.05)
    raise AssertionError(f"drop {drop_id} did not settle")


async def test_read_again_reads_the_kept_page_once_a_transcriber_appears(service: AtlasService, client: httpx.AsyncClient) -> None:
    sent = await client.post("/api/atlas/drops", files={"files": ("voice-77.ogg", voice(), "audio/ogg")})
    assert sent.status_code == 201, sent.text
    drop = await settle(client, sent.json()["drop"]["id"])
    assert drop["status"] == "done" and drop["unread"]["reason"] == "no_transcriber", drop
    assert drop["trace"][-1]["step"] == "kept" and drop["trace"][-1]["status"] == "done"
    slug = drop["unread"]["slug"]
    page = (await client.get(f"/api/atlas/nodes/{slug}")).json()["node"]
    assert page["frontmatter"]["unread"]["reason"] == "no_transcriber" and page["kind"] == "thought"

    assert (await client.post(f"/api/atlas/drops/{drop['id']}/retry")).status_code == 409, "a kept drop did not fail"
    service.ingest.extractors.speech = Hears()
    again = await client.post(f"/api/atlas/drops/{drop['id']}/read-again")
    assert again.status_code == 200, again.text
    read = await settle(client, drop["id"], "done")
    assert read["unread"] is None and read["created_nodes"][0] == slug, "the kept page is the drop's page, not a second one"
    page = (await client.get(f"/api/atlas/nodes/{slug}")).json()["node"]
    assert "unread" not in page["frontmatter"]
    assert "Купить билеты в Казань" in page["body_md"] and "Разобрано моделью." in page["body_md"]
    assert (await service.store.counts(include_sensitive=True))["nodes"] == 1
    assert (await client.post(f"/api/atlas/drops/{drop['id']}/read-again")).status_code == 409, "a read drop is not read again"


async def test_the_nightly_pass_reads_again_what_may_now_be_read_and_leaves_a_scan(service: AtlasService, client: httpx.AsyncClient) -> None:
    voice_drop = await settle(client, (await client.post("/api/atlas/drops", files={"files": ("v.ogg", voice(), "audio/ogg")})).json()["drop"]["id"])
    scan_drop = await settle(client, (await client.post("/api/atlas/drops", files={"files": ("scan.pdf", scan(), "application/pdf")})).json()["drop"]["id"])
    assert voice_drop["unread"]["reason"] == "no_transcriber" and scan_drop["unread"]["reason"] == "pdf_no_text"
    service.ingest.extractors.speech = Hears()
    summary = await service.nightly()
    assert summary["read_again"] == 1
    assert (await settle(client, voice_drop["id"], "done"))["unread"] is None
    assert (await client.get(f"/api/atlas/drops/{scan_drop['id']}")).json()["unread"]["reason"] == "pdf_no_text"


async def test_read_again_that_still_cannot_read_keeps_one_page(service: AtlasService, client: httpx.AsyncClient) -> None:
    drop = await settle(client, (await client.post("/api/atlas/drops", files={"files": ("v.ogg", voice(), "audio/ogg")})).json()["drop"]["id"])
    await client.post(f"/api/atlas/drops/{drop['id']}/read-again")
    await asyncio.sleep(0.1)
    again = await settle(client, drop["id"], "kept")
    assert again["unread"]["slug"] == drop["unread"]["slug"] and (await service.store.counts(include_sensitive=True))["nodes"] == 1


async def test_the_hosts_transcriber_says_none_is_set_up_rather_than_that_it_failed(store: AtlasStore, settings: Settings) -> None:
    """The host always hands the pipeline its transcriber; with nothing configured to hear, the reason is
    that none is set up (which the operator can fix), not that a transcription failed."""
    from daedalus.atlas.extract import HostSpeech
    from daedalus.config import RuntimeConfig
    from daedalus.speech.service import LocalSpeech

    config = RuntimeConfig()
    speech = HostSpeech(LocalSpeech(settings.state_dir, config), config, SimpleNamespace(config=config))
    done = await ingest(store, speech=speech).run(data=voice() + b"host", filename="voice-9.ogg", mime="audio/ogg")
    assert done["step"] == "kept" and done["trace"][-1]["reason"] == "no_transcriber", done["trace"][-1]
