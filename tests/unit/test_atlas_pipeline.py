"""The wiki's ingest: a drop kept, read, resolved against the pages it is about, compiled and written —
or held for the operator — and the graph and hygiene built on top. Against fakes for every model,
transcriber and network; the pages are hundreds, in Russian and English, as the operator's are."""

from __future__ import annotations

import asyncio
import io
import json
import math
import random
import wave
import zlib
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from PIL import Image

from daedalus.atlas import embeddings as atlas_embeddings
from daedalus.atlas import graph as atlas_graph
from daedalus.atlas import lint as atlas_lint
from daedalus.atlas.extract import (
    ExtractionError,
    Extractors,
    PublicWebFetcher,
    clean_transcript,
    downscale_picture,
    html_to_markdown,
    split_picture_answer,
)
from daedalus.atlas.ingest import (
    AtlasIngest,
    CompileRequest,
    DropRefused,
    ModelCompiler,
    Proposal,
    ProposalInvalid,
    RuleCompiler,
    Source,
    apply_proposal,
    capture,
    compile_prompt,
    find_candidates,
    parse_proposal,
    validate_for_tools,
)
from daedalus.config import RuntimeConfig, Settings
from daedalus.stores.atlas import AtlasConflict, AtlasStore
from daedalus.stores.database import Database

# -- fakes ----------------------------------------------------------------------------------------


class Events:
    def __init__(self) -> None:
        self.seen: list[tuple[str, dict[str, Any]]] = []

    async def __call__(self, event_type: str, payload: dict[str, Any]) -> None:
        self.seen.append((event_type, dict(payload)))

    def names(self) -> list[str]:
        return [name for name, _ in self.seen]


AXES = {
    "япон": 0, "токио": 0, "tokyo": 0, "japan": 0, "киото": 0,
    "бюджет": 1, "деньг": 1, "budget": 1, "money": 1,
    "петров": 2, "саша": 2, "sasha": 2, "petrov": 2,
    "граф": 3, "graph": 3, "wiki": 3, "вики": 3,
}


class FakeEmbedder:
    """Meaning as a handful of axes: words of one topic point the same way, whatever the language,
    so a test can show a page found by meaning with no word in common."""

    model_id = "fake-axes"

    def __init__(self) -> None:
        self.calls = 0

    async def vectors(self, texts: list[str], *, query: bool = False) -> list[list[float]] | None:
        self.calls += len(texts)
        out = []
        for text in texts:
            vector = [0.0] * 24
            lowered = text.casefold()
            for stem, axis in AXES.items():
                vector[axis] += lowered.count(stem)
            for word in lowered.split():
                noise = random.Random(zlib.crc32(word.encode()))
                for dimension in range(8, 24):
                    vector[dimension] += noise.uniform(-0.04, 0.04)
            vector[7] = 0.05
            norm = math.sqrt(sum(v * v for v in vector))
            out.append([v / norm for v in vector])
        return out


class Scripted:
    """A compiler that answers with the proposals it was given, one per call, and records what it was asked."""

    def __init__(self, *answers: Mapping[str, Any] | Exception) -> None:
        self.answers = list(answers)
        self.requests: list[CompileRequest] = []

    async def compile(self, request: CompileRequest) -> Proposal:
        self.requests.append(request)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        # Every slug the answer names counts as known here: the fake stands in for a model that named
        # a real page the search missed, and the write itself still refuses a page that is not there.
        named = [str(p.get("slug")) for p in answer.get("patch") or []] + [str(c.get("page")) for c in answer.get("conflicts") or []]
        named += [str(e.get(k)) for e in answer.get("edges") or [] for k in ("from", "to")]
        refs = {str(c.get("ref")) for c in answer.get("create") or []}
        return parse_proposal(answer, [c.slug for c in request.candidates] + [n for n in named if n not in refs])


class FakeVision:
    def __init__(self, answer: str = "DESCRIPTION: a receipt from a cafe\nTEXT: Кофе 350 ₽, 2026-11-20") -> None:
        self.answer = answer
        self.sizes: list[tuple[int, int]] = []

    async def read(self, data: bytes, mime: str) -> tuple[str, str]:
        with Image.open(io.BytesIO(data)) as picture:
            self.sizes.append(picture.size)
        return split_picture_answer(self.answer)


class FakeSpeech:
    def __init__(self, heard: str) -> None:
        self.heard = heard
        self.paths: list[Path] = []

    async def transcribe(self, path: Path) -> str:
        self.paths.append(path)
        assert path.exists()
        return self.heard


def png(width: int, height: int, colour: tuple[int, int, int] = (200, 30, 30)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), colour).save(buffer, format="PNG")
    return buffer.getvalue()


def voice_note() -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(16000)
        out.writeframes(b"\x00\x01" * 16000)
    return buffer.getvalue()


def pdf(pages: list[str]) -> bytes:
    """A real PDF with a text layer, written by hand: pypdf reads text but does not draw it."""
    objects: list[bytes] = []
    kids = " ".join(f"{3 + 2 * i} 0 R" for i in range(len(pages)))
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objects.append(f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>".encode())
    font_id = 3 + 2 * len(pages)
    for index, text in enumerate(pages):
        content_id = 4 + 2 * index
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 {font_id} 0 R >> >> /Contents {content_id} 0 R >>".encode())
        stream = f"BT /F1 14 Tf 72 720 Td ({text}) Tj ET".encode()
        objects.append(b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream")
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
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


@pytest.fixture
def events() -> Events:
    return Events()


@pytest.fixture
async def store(db: Database, settings: Settings, events: Events) -> AtlasStore:
    return AtlasStore(db, settings.atlas_dir, publish=events)


def pipeline(store: AtlasStore, compiler: Any, **kwargs: Any) -> AtlasIngest:
    extractors = kwargs.pop("extractors", None) or Extractors(pictures=kwargs.pop("vision", None), speech=kwargs.pop("speech", None), pages=kwargs.pop("pages", None))
    return AtlasIngest(store, extractors=extractors, compiler=compiler, today=lambda: date(2026, 11, 28), **kwargs)


CITIES = ["Москве", "Казани", "Berlin", "Lisbon", "Токио", "Новосибирске", "Tbilisi", "Ереване"]
TOPICS = ["личной вики", "переезда", "налоговой декларации", "graph databases", "marathon training", "ремонта кухни", "reading list", "отпуска"]


async def big_wiki(store: AtlasStore, *, count: int = 300) -> dict[str, str]:
    """Several hundred pages of the operator's shape: long Russian titles, English ones, aliases that
    collide, one person under three names, a sensitive page. Returns the named pages' slugs."""
    named: dict[str, str] = {}
    person = await store.create_node(title="Александр Петров", kind="person", aliases=["Саша Петров", "Sasha Petrov"],
                                     summary="Друг, архитектор, помогает с поездкой в Японию", body_md="Работает в бюро в Москве.")
    named["petrov"] = person["slug"]
    for title, slug_key in (("Максим Орлов", "max1"), ("Max Weber (colleague)", "max2")):
        node = await store.create_node(title=title, kind="person", aliases=["Макс"], summary="коллега")
        named[slug_key] = node["slug"]
    trip = await store.create_node(title="Поездка в Токио весной 2027 года с остановкой в Киото и Осаке", kind="event", aliases=["Токио 2027"],
                                   summary="План путешествия", body_md="Вылет 2027-04-02, бюджет 300000 ₽.")
    named["trip"] = trip["slug"]
    secret = await store.create_node(title="Паспорт и ДМС", kind="file", sensitivity="sensitive", aliases=["паспорт"],
                                     summary="Номер паспорта 4510 123456", body_md="Полис ДМС до 2027-01-31.")
    named["secret"] = secret["slug"]
    for index in range(count):
        topic, city = TOPICS[index % len(TOPICS)], CITIES[index % len(CITIES)]
        if index % 2:
            title = f"Заметка №{index} о подготовке {topic} и обсуждении деталей с командой в {city}"
        else:
            title = f"Note {index}: thoughts on {topic} after the meetup in {city}"
        await store.create_node(title=title, kind=("thought", "concept", "decision", "quote")[index % 4], summary=f"{topic} / {city}",
                                body_md=f"Текст заметки {index}. See also {topic}.")
    return named


def propose(**fields: Any) -> dict[str, Any]:
    base: dict[str, Any] = {"summary": "drop", "sensitivity": "normal", "confidence": 0.95, "patch": [], "create": [], "edges": [], "dates": [], "conflicts": []}
    base.update(fields)
    return base


# -- capture --------------------------------------------------------------------------------------


async def test_a_note_is_kept_and_its_drop_opened_before_anything_slow(store: AtlasStore, events: Events) -> None:
    captured = await capture(store, text="Идея: вести вики по паттерну LLM Wiki")
    assert captured.drop["status"] == "queued" and captured.drop["raw_id"] == captured.raw.id
    assert (store.vault_dir / captured.raw.path).read_text(encoding="utf-8") == "Идея: вести вики по паттерну LLM Wiki"
    assert events.names() == ["atlas.drop.updated"]
    assert events.seen[0][1] == {"drop_id": captured.drop["id"], "status": "queued", "step": "queued", "created_nodes": []}


async def test_a_file_over_the_limit_is_refused_before_anything_is_written(store: AtlasStore, tmp_path: Path) -> None:
    with pytest.raises(DropRefused, match="past the 1000"):
        await capture(store, data=b"x" * 1001, filename="big.bin", max_bytes=1000)
    big = tmp_path / "big.pdf"
    big.write_bytes(b"%PDF" + b"0" * 2000)
    with pytest.raises(DropRefused):
        await capture(store, path=big, max_bytes=1000)
    with pytest.raises(DropRefused, match="empty"):
        await capture(store, text="   ")
    with pytest.raises(DropRefused, match="one file"):
        await capture(store, data=b"a", url="https://example.org")
    with pytest.raises(DropRefused, match="http"):
        await capture(store, url="file:///etc/passwd")
    assert tuple(await store.db.fetchone("SELECT COUNT(*) AS c FROM atlas_raw_items")) == (0,)
    assert tuple(await store.db.fetchone("SELECT COUNT(*) AS c FROM atlas_drops")) == (0,)


async def test_the_same_bytes_dropped_twice_keep_one_original_and_make_pages_once(store: AtlasStore) -> None:
    compiler = Scripted(propose(create=[{"ref": "new1", "title": "Чек из кафе", "kind": "image"}]))
    ingest = pipeline(store, compiler, vision=FakeVision("DESCRIPTION: a receipt\nTEXT: none"))
    picture = png(40, 40)
    first = await ingest.run(data=picture, filename="receipt.png", mime="image/png")
    second_capture = await ingest.submit(data=picture, filename="receipt-again.png", mime="image/png")
    assert second_capture.raw.deduplicated and second_capture.raw.id == first["raw_id"]
    assert second_capture.duplicate_of == first["id"]
    second = await ingest.process(second_capture.drop["id"])
    assert second["status"] == "done" and second["created_nodes"] == first["created_nodes"]
    assert len(compiler.requests) == 1, "the second drop of the same bytes is not compiled again"
    assert tuple(await store.db.fetchone("SELECT COUNT(*) FROM atlas_nodes")) == (1,)
    assert tuple(await store.db.fetchone("SELECT COUNT(*) FROM atlas_raw_items")) == (1,)


# -- reading --------------------------------------------------------------------------------------


async def test_a_picture_is_scaled_down_read_by_the_vision_model_and_compiled(store: AtlasStore) -> None:
    vision = FakeVision()
    compiler = Scripted(propose(create=[{"ref": "new1", "title": "Кофе в кафе", "kind": "image"}], confidence=0.9))
    drop = await pipeline(store, compiler, vision=vision).run(data=png(3000, 2000), filename="IMG_0001.png", mime="image/png", text="чек")
    assert drop["status"] == "done", drop["error"]
    assert vision.sizes == [(2048, 1365)]
    request = compiler.requests[0]
    assert request.form == "picture" and request.description == "a receipt from a cafe"
    assert request.text.startswith("чек") and "Кофе 350 ₽" in request.text
    raw = await store.get_raw_item(drop["raw_id"])
    assert raw is not None and raw.ocr_json["width"] == 3000 and raw.ocr_json["sent_width"] == 2048
    assert (store.vault_dir / raw.path).stat().st_size == len(png(3000, 2000)), "the original stays untouched"


async def test_a_picture_without_a_vision_model_is_filed_with_its_doubt(store: AtlasStore) -> None:
    drop = await pipeline(store, RuleCompiler()).run(data=png(50, 50), filename="screen.png", mime="image/png", text="скрин ошибки")
    assert drop["status"] == "done" and drop["clarification"] is None, "the rule compiler's unsure page is filed, not asked about"
    page = await store.get_node(drop["created_nodes"][0], include_sensitive=True)
    assert page is not None and page["kind"] == "image"
    assert page["frontmatter"]["settled"] is False and page["frontmatter"]["doubt"]["confidence"] == 0.5
    reading = next(t for t in drop["trace"] if t["step"] == "resolving")["reading"]
    assert "no vision model" in reading["note"]


async def test_a_corrupt_picture_is_kept_unread_with_its_original(store: AtlasStore) -> None:
    drop = await pipeline(store, Scripted(propose()), vision=FakeVision()).run(data=b"\x89PNG not really", filename="x.png", mime="image/png")
    assert drop["status"] == "done" and drop["step"] == "kept" and "picture could not be read" in drop["trace"][-1]["error"]
    assert tuple(await store.db.fetchone("SELECT kind FROM atlas_nodes")) == ("image",), "one page holds the picture, nothing compiled"
    assert tuple(await store.db.fetchone("SELECT COUNT(*) FROM atlas_raw_items")) == (1,)


def test_a_huge_picture_is_refused_as_a_bomb() -> None:
    with pytest.raises(ExtractionError):
        downscale_picture(b"GIF89a" + b"\x00" * 10, 2048)


async def test_a_voice_note_is_transcribed_and_its_fillers_removed(store: AtlasStore) -> None:
    speech = FakeSpeech("Эээ, ну, типа нужно купить билеты в Токио, короче, до 2027-03-01")
    compiler = Scripted(propose(create=[{"ref": "new1", "title": "Билеты в Токио", "kind": "thought"}]))
    drop = await pipeline(store, compiler, speech=speech).run(data=voice_note(), filename="voice-1640.ogg", mime="audio/ogg", source=Source("voice", "tg:1640"))
    assert drop["status"] == "done", drop["error"]
    assert speech.paths and speech.paths[0].suffix == ".ogg"
    assert compiler.requests[0].text == "Нужно купить билеты в Токио до 2027-03-01"
    assert compiler.requests[0].form == "voice"


def test_the_filler_clean_up_is_light() -> None:
    assert clean_transcript("Ну и что, он придёт?") == "Ну и что, он придёт?", "'ну' that carries meaning stays"
    assert clean_transcript("uh, I mean, the budget is like, 300") == "The budget is 300"
    assert clean_transcript("э-э-э мы, мм, решили") == "Мы решили"


async def test_a_pdf_is_read_page_by_page(store: AtlasStore) -> None:
    compiler = Scripted(propose(create=[{"ref": "new1", "title": "Contract", "kind": "file"}]))
    document = pdf(["Lease contract for the flat", "Rent is due on 2026-12-05", "Signed by both parties"])
    drop = await pipeline(store, compiler).run(data=document, filename="contract.pdf", mime="application/pdf")
    assert drop["status"] == "done", drop["error"]
    text = compiler.requests[0].text
    assert "## Page 1" in text and "Lease contract" in text and "## Page 3" in text
    assert compiler.requests[0].form == "pdf" and compiler.requests[0].description == "PDF, 3 pages"


async def test_other_documents_are_read_when_trivial_and_kept_with_a_note_otherwise(store: AtlasStore) -> None:
    compiler = Scripted(propose(create=[{"ref": "new1", "title": "Список", "kind": "file"}]))
    ingest = pipeline(store, compiler)
    done = await ingest.run(data="купить: молоко, хлеб".encode("cp1251"), filename="list.txt", mime="text/plain")
    assert done["status"] == "done" and compiler.requests[-1].text == "купить: молоко, хлеб"
    kept = await ingest.run(data=b"\x00\x01binary", filename="sheet.xlsx", mime="application/vnd.ms-excel", text="таблица расходов")
    assert kept["status"] == "done"
    assert "kept as it is" in compiler.requests[-1].note and compiler.requests[-1].form == "binary"


# -- links ----------------------------------------------------------------------------------------


PUBLIC = {"example.org": "93.184.216.34", "redirect.example": "93.184.216.35", "inside.example": "10.0.0.5",
          "metadata.example": "169.254.169.254", "home.example": "127.0.0.1", "mapped.example": "::ffff:192.168.1.1"}

PAGE = """<!doctype html><html><head><title>LLM Wiki pattern</title><meta name="description" content="Karpathy's idea">
<script>alert(1)</script></head><body><nav>Home | About</nav><article><h1>LLM Wiki</h1><p>Compile, do not retrieve. <a href="/more">More</a></p>
<pre><code class="language-python">def hi():
    return 1</code></pre><ul><li>raw/</li><li>wiki/</li></ul></article><footer>©</footer></body></html>"""


@pytest.fixture
def resolver(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    asked: list[str] = []

    async def getaddrinfo(_loop: Any, host: str, port: int, **__: Any) -> list[Any]:
        asked.append(host)
        if host not in PUBLIC:
            raise OSError("no such name")
        address = PUBLIC[host]
        return [(10 if ":" in address else 2, 1, 6, "", (address, port))]

    monkeypatch.setattr(asyncio.BaseEventLoop, "getaddrinfo", getaddrinfo)
    return asked


def fake_web(hits: list[str]) -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        hits.append(f"{request.headers['host']}{request.url.path}")
        if request.headers["host"] == "redirect.example":
            return httpx.Response(302, headers={"location": "http://metadata.example/latest/meta-data/"})
        if request.headers["host"] == "example.org":
            return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"}, content=PAGE.encode())
        return httpx.Response(200, text="should never be read")

    return httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False)


async def test_a_link_is_copied_as_clean_markdown_into_raw(store: AtlasStore, resolver: list[str]) -> None:
    hits: list[str] = []
    compiler = Scripted(propose(create=[{"ref": "new1", "title": "LLM Wiki", "kind": "link"}]))
    ingest = pipeline(store, compiler, pages=PublicWebFetcher(user_agent="test", client=fake_web(hits)))
    drop = await ingest.run(url="https://example.org/llm-wiki", text="прочитать")
    assert drop["status"] == "done", drop["error"]
    assert hits == ["example.org/llm-wiki"]
    clip_raw = await store.db.fetchone("SELECT path, extracted_text FROM atlas_raw_items WHERE mime = 'text/markdown'")
    copy = (store.vault_dir / clip_raw["path"]).read_text(encoding="utf-8")
    assert copy.startswith("# LLM Wiki pattern\n\nSource: <https://example.org/llm-wiki>")
    assert "```python\ndef hi():\n    return 1\n```" in copy and "[More](https://example.org/more)" in copy
    assert "alert(1)" not in copy and "Home | About" not in copy and "- raw/" in copy
    page = await store.get_node(drop["created_nodes"][0])
    assert page is not None and clip_raw["path"] in page["raw_refs"]
    assert compiler.requests[0].form == "link" and compiler.requests[0].description == "LLM Wiki pattern"


@pytest.mark.parametrize("host", ["home.example", "inside.example", "metadata.example", "mapped.example", "redirect.example"])
async def test_a_link_to_a_private_address_is_never_fetched(store: AtlasStore, resolver: list[str], host: str) -> None:
    hits: list[str] = []
    ingest = pipeline(store, Scripted(propose()), pages=PublicWebFetcher(user_agent="test", client=fake_web(hits)))
    drop = await ingest.run(url=f"http://{host}/admin")
    assert drop["status"] == "done" and drop["step"] == "kept" and "not on the public internet" in drop["trace"][-1]["error"]
    assert drop["trace"][-1]["reason"] == "link_unreachable"
    assert hits == (["redirect.example/admin"] if host == "redirect.example" else []), "the redirect's private target is never dialled"
    # The link is kept as a link page holding its address; nothing was copied from the private side.
    assert tuple(await store.db.fetchone("SELECT kind FROM atlas_nodes")) == ("link",)
    assert tuple(await store.db.fetchone("SELECT COUNT(*) FROM atlas_raw_items WHERE mime = 'text/markdown'")) == (0,)


async def test_a_page_over_the_size_limit_is_not_copied(resolver: list[str]) -> None:
    fetcher = PublicWebFetcher(user_agent="test", max_bytes=100, client=fake_web([]))
    with pytest.raises(ExtractionError, match="past the 100|larger than"):
        await fetcher.fetch("https://example.org/big")


def test_html_to_markdown_keeps_tables_quotes_and_code() -> None:
    markdown, meta = html_to_markdown("<main><h2>Итоги</h2><blockquote>Цитата</blockquote><table><tr><th>a</th><th>b</th></tr><tr><td>1</td><td>2</td></tr></table></main>", "https://x.org")
    assert "## Итоги" in markdown and "> Цитата" in markdown and "| a | b |\n| --- | --- |\n| 1 | 2 |" in markdown
    assert meta == {}


# -- finding the pages ----------------------------------------------------------------------------


async def test_candidates_come_from_aliases_words_and_meaning_and_hide_sensitive_pages(store: AtlasStore) -> None:
    named = await big_wiki(store)
    embedder = FakeEmbedder()
    for slug in named.values():
        await atlas_embeddings.refresh_page(store, slug, embedder)

    by_alias = await find_candidates(store, "Обедали с Sasha Petrov, обсуждали маршрут")
    assert by_alias[0].slug == named["petrov"] and "alias:Sasha Petrov" in by_alias[0].signals

    by_words = await find_candidates(store, "позвонить Петрову насчёт чертежей")
    assert named["petrov"] in [c.slug for c in by_words]

    by_meaning = await find_candidates(store, "japan japan japan", embedder=embedder)
    assert by_meaning[0].slug == named["trip"] and "meaning" in by_meaning[0].signals

    shared = await find_candidates(store, "Макс прислал отчёт")
    max_pages = {c.slug: c for c in shared if c.slug in (named["max1"], named["max2"])}
    assert len(max_pages) == 2 and all("shared-name" in c.signals for c in max_pages.values())

    hidden = await find_candidates(store, "где паспорт? номер 4510", embedder=embedder)
    assert named["secret"] not in [c.slug for c in hidden]
    inside = await find_candidates(store, "где паспорт? номер 4510", embedder=embedder, include_sensitive=True)
    assert inside[0].slug == named["secret"]


async def test_a_link_copy_finds_its_page_by_the_article_words_after_the_address_and_site_title(store: AtlasStore) -> None:
    named = await big_wiki(store)
    # The shape of a dropped link's copy: the address, the site's own words, then the article.
    copy = ("Source: <https://blog.example.org/2026/11/notes-about-travel-planning-and-other-things>\n\n"
            "> Personal blog about software, travel, books, coffee, cameras and everything else worth writing\n\n"
            "# Notes from the road\n\nWe finally sat down and wrote the whole itinerary for the trip, and then "
            "позвонить Петрову насчёт чертежей.")
    assert named["petrov"] in [c.slug for c in await find_candidates(store, copy)]


async def test_the_compiler_prompt_shows_a_sensitive_page_by_name_only(store: AtlasStore) -> None:
    named = await big_wiki(store, count=0)
    candidates = await find_candidates(store, "паспорт", include_sensitive=True)
    prompt = compile_prompt(CompileRequest("паспорт продлить", "text", "", candidates, "2026-11-28"))
    assert named["secret"] in prompt and "4510" not in prompt and "ДМС до" not in prompt


# -- compiling and writing ------------------------------------------------------------------------


async def test_a_dated_drop_is_written_at_once_and_only_asks_about_the_calendar(store: AtlasStore, events: Events) -> None:
    named = await big_wiki(store, count=20)
    events.seen.clear()
    compiler = Scripted(propose(
        summary="Саша советует рёкан в Киото", confidence=0.92,
        patch=[{"slug": named["trip"], "append_md": "- Рёкан в Киото по совету Саши", "aliases_add": ["Япония 2027"], "reason": "новая рекомендация"}],
        create=[{"ref": "ryokan", "title": "Рёкан Hoshinoya Kyoto", "kind": "concept", "body_md": "Бронировать за 3 месяца", "aliases": ["Hoshinoya"]}],
        edges=[{"from": "ryokan", "to": named["trip"], "relation": "part_of", "why": "Ночёвка в Киото входит в поездку"},
               {"from": "ryokan", "to": named["petrov"], "relation": "recommended_by", "why": "Саша посоветовал его за обедом", "confidence": 0.8}],
        dates=[{"date": "2027-01-02", "what": "забронировать рёкан", "page": "ryokan"}],
    ))
    ingest = pipeline(store, compiler, embedder=FakeEmbedder())
    drop = await ingest.run(text="Саша Петров советует рёкан Hoshinoya в Киото, бронировать до 2027-01-02")
    # The pages are written before anything is asked: the one open question is whether the date also
    # becomes a calendar event, an act outside the wiki.
    assert drop["status"] == "needs_clarification" and drop["clarification"]["reasons"] == ["date"] and drop["clarification"]["filed"] is True
    assert drop["clarification"]["options"] == ["calendar", "wiki"]
    assert "2027-01-02" in drop["clarification"]["question"] and "unless you" in drop["clarification"]["question"], "it says what was done"
    ryokan = next(s for s in drop["created_nodes"] if s != named["trip"])
    trip = await store.get_node(named["trip"])
    assert trip is not None and trip["body_md"].endswith("- Рёкан в Киото по совету Саши") and "Япония 2027" in trip["aliases"]
    assert trip["version"] == 2 and drop["created_nodes"] == [ryokan, named["trip"]]
    edges = await store.db.fetchall("SELECT relation, why FROM atlas_edges WHERE from_slug = ? ORDER BY relation", (ryokan,))
    assert [tuple(e) for e in edges] == [("part_of", "Ночёвка в Киото входит в поездку"), ("recommended_by", "Саша посоветовал его за обедом")]
    reminders = await store.list_reminders(node_slug=ryokan)
    assert [(r["trigger_kind"], r["trigger_value"]) for r in reminders] == [("date", "2027-01-02")]
    assert tuple(await store.db.fetchone("SELECT COUNT(*) FROM atlas_embeddings WHERE node_slug IN (?, ?)", (ryokan, named["trip"]))) == (2,)

    done = await ingest.answer(drop["id"], {"action": "apply"})
    assert done["status"] == "done" and done["clarification"] is None
    assert tuple(await store.db.fetchone("SELECT COUNT(*) FROM atlas_nodes WHERE title LIKE 'Рёкан%'")) == (1,), "answering writes no page twice"
    names = events.names()
    assert {"atlas.drop.updated", "atlas.node.changed", "atlas.graph.changed"} <= set(names)
    changed = [p for n, p in events.seen if n == "atlas.node.changed"]
    assert {(p["slug"], p["action"]) for p in changed} == {(ryokan, "created"), (named["trip"], "updated")}
    with pytest.raises(AtlasConflict):
        await ingest.answer(drop["id"], {"action": "apply"})


async def test_a_date_already_gone_by_asks_nothing(store: AtlasStore) -> None:
    ingest = pipeline(store, Scripted(propose(confidence=0.9, create=[{"ref": "n", "title": "Рейс в августе", "kind": "event"}],
                                              dates=[{"date": "2026-08-31", "what": "рейс", "page": "n"}])))
    drop = await ingest.run(text="Посадочный на 31.08.2026")
    assert drop["status"] == "done" and drop["clarification"] is None


async def test_two_answers_at_once_settle_the_question_once(store: AtlasStore) -> None:
    ingest = pipeline(store, Scripted(propose(confidence=0.9, create=[{"ref": "n", "title": "Встреча", "kind": "event"}],
                                              dates=[{"date": "2027-03-01", "what": "встреча", "page": "n"}])))
    drop = await ingest.run(text="встреча 2027-03-01")
    results = await asyncio.gather(ingest.answer(drop["id"], {"action": "apply"}), ingest.answer(drop["id"], {"action": "apply"}), return_exceptions=True)
    assert sum(isinstance(r, AtlasConflict) for r in results) == 1
    assert tuple(await store.db.fetchone("SELECT COUNT(*) FROM atlas_nodes")) == (1,)


async def test_an_unsure_drop_is_filed_with_its_doubt_and_the_wiki_answer_cancels_the_reminder(store: AtlasStore) -> None:
    other = await store.create_node(title="Марафон в Казани", kind="event")
    compiler = Scripted(propose(confidence=0.4, create=[{"ref": "n", "title": "Непонятно", "kind": "thought"}],
                                question="Это про марафон?"))
    ingest = pipeline(store, compiler)
    first = await ingest.run(text="готовиться к марафону?")
    assert first["status"] == "done", "doubt is a property of the record, not a reason to stop"
    page = await store.get_node(first["created_nodes"][0], include_sensitive=True)
    assert page is not None and page["frontmatter"]["settled"] is False
    doubt = page["frontmatter"]["doubt"]
    assert doubt["question"] == "Это про марафон?" and doubt["drop"] == first["id"] and other["slug"] in doubt.get("alternatives", [])

    compiler.answers = [propose(confidence=0.9, create=[{"ref": "n", "title": "Забег", "kind": "event"}], dates=[{"date": "2027-04-10", "what": "забег", "page": "n"}])]
    dated = await ingest.run(text="забег 2027-04-10")
    assert dated["status"] == "needs_clarification"
    kept = await ingest.answer(dated["id"], {"action": "apply", "remind": False, "note": "только в вики"})
    assert kept["status"] == "done"
    slug = kept["created_nodes"][0]
    assert [r["status"] for r in await store.list_reminders(node_slug=slug)] == ["cancelled"]
    assert (await store.get_node(slug))["body_md"].endswith("только в вики")  # type: ignore[index]


async def test_a_model_answer_that_is_not_json_is_retried_once_then_keeps_the_drop_unread(store: AtlasStore) -> None:
    answers = ["Sure! Here is what I think: the wiki should grow.", json.dumps(propose(create=[{"ref": "n", "title": "Рост вики", "kind": "thought"}]))]
    asked: list[list[dict[str, str]]] = []

    async def ask(messages: list[dict[str, str]]) -> str:
        asked.append(messages)
        return answers.pop(0)

    drop = await pipeline(store, ModelCompiler(ask)).run(text="вики растёт")
    assert drop["status"] == "done", drop["error"]
    assert len(asked) == 2 and "not a valid proposal" in asked[1][-1]["content"] and "no JSON object" in asked[1][-1]["content"]

    async def never(messages: list[dict[str, str]]) -> str:
        return "{not json"

    kept = await pipeline(store, ModelCompiler(never)).run(text="другое")
    assert kept["status"] == "done" and kept["step"] == "kept" and "not valid JSON" in kept["trace"][-1]["error"]
    assert kept["trace"][-1]["reason"] == "model_failed"
    assert tuple(await store.db.fetchone("SELECT COUNT(*) FROM atlas_nodes")) == (2,), "the note is kept as its own page, unread"


async def test_a_proposal_naming_a_missing_page_or_an_edge_without_why_writes_nothing(store: AtlasStore) -> None:
    await store.create_node(title="Есть такая", kind="thought")
    missing = await pipeline(store, Scripted(propose(patch=[{"slug": "net-takoi", "append_md": "x"}]))).run(text="патч")
    assert missing["status"] == "failed" and "net-takoi" in missing["error"]
    with pytest.raises(ProposalInvalid, match="'net-takoi', which does not exist"):
        parse_proposal(propose(patch=[{"slug": "net-takoi", "append_md": "x"}]), ["est-takaia"])
    no_why = await pipeline(store, Scripted(propose(create=[{"ref": "a", "title": "A", "kind": "thought"}, {"ref": "b", "title": "B", "kind": "thought"}],
                                                    edges=[{"from": "a", "to": "b", "relation": "supports", "why": "  "}]))).run(text="рёбра")
    # A proposal the compiler could not make valid keeps the drop as its own unread page, and writes none of itself.
    assert no_why["step"] == "kept" and "has no 'why'" in no_why["trace"][-1]["error"]
    # A kind is an open word: a new one is filed as itself and joins the vocabulary as new.
    new_kind = await pipeline(store, Scripted(propose(create=[{"ref": "a", "title": "A", "kind": "essay"}]))).run(text="вид")
    assert new_kind["step"] == "done" and (await store.get_node(new_kind["created_nodes"][0], include_sensitive=True))["kind"] == "essay"  # type: ignore[index]
    assert {w["word"]: w["status"] for w in await store.vocabulary("kind")}["essay"] == "new"
    titles = {row[0] for row in await store.db.fetchall("SELECT title FROM atlas_nodes")}
    assert titles == {"Есть такая", "рёбра", "A"}
    with pytest.raises(ProposalInvalid, match="between 0 and 1"):
        parse_proposal(propose(confidence=1.5, create=[{"title": "x", "kind": "thought"}]), [])


async def test_a_failure_halfway_takes_back_every_page_already_written(store: AtlasStore, monkeypatch: pytest.MonkeyPatch) -> None:
    base = await store.create_node(title="Ремонт кухни", kind="project", body_md="Исходный текст")

    async def broken(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("disk full")

    monkeypatch.setattr(store, "link_nodes", broken)
    compiler = Scripted(propose(
        patch=[{"slug": base["slug"], "append_md": "Плитка выбрана", "reason": "r"}],
        create=[{"ref": "a", "title": "Плитка", "kind": "concept"}, {"ref": "b", "title": "Мастер Олег", "kind": "person"}],
        edges=[{"from": "a", "to": base["slug"], "relation": "part_of", "why": "Плитка для кухни"}],
    ))
    drop = await pipeline(store, compiler).run(text="плитка выбрана, мастер Олег")
    assert drop["status"] == "failed" and "disk full" in drop["error"]
    live = await store.db.fetchall("SELECT slug FROM atlas_nodes WHERE deleted_at IS NULL")
    assert [r["slug"] for r in live] == [base["slug"]]
    restored = await store.get_node(base["slug"])
    assert restored is not None and restored["body_md"] == "Исходный текст"
    assert not (store.wiki_dir / "plitka.md").exists()


async def test_a_drop_cancelled_while_compiling_or_writing_leaves_no_page(store: AtlasStore, monkeypatch: pytest.MonkeyPatch) -> None:
    started = asyncio.Event()

    class Slow:
        async def compile(self, request: CompileRequest) -> Proposal:
            started.set()
            await asyncio.Event().wait()
            raise AssertionError

    ingest = pipeline(store, Slow())
    captured = await ingest.submit(text="долгая мысль")
    task = asyncio.create_task(ingest.process(captured.drop["id"]))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    drop = await store.get_drop(captured.drop["id"])
    assert drop is not None and drop["status"] == "failed" and drop["error"] == "cancelled"

    linking = asyncio.Event()
    original = store.link_nodes

    async def hang(*args: Any, **kwargs: Any) -> dict[str, Any]:
        linking.set()
        await asyncio.Event().wait()
        return await original(*args, **kwargs)

    monkeypatch.setattr(store, "link_nodes", hang)
    ingest = pipeline(store, Scripted(propose(create=[{"ref": "a", "title": "Один", "kind": "thought"}, {"ref": "b", "title": "Два", "kind": "thought"}],
                                              edges=[{"from": "a", "to": "b", "relation": "supports", "why": "так"}])))
    captured = await ingest.submit(text="два узла")
    task = asyncio.create_task(ingest.process(captured.drop["id"]))
    await linking.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert tuple(await store.db.fetchone("SELECT COUNT(*) FROM atlas_nodes WHERE deleted_at IS NULL")) == (0,)
    retried_drop = await store.get_drop(captured.drop["id"])
    assert retried_drop is not None and retried_drop["status"] == "failed"


async def test_a_sensitive_drop_makes_the_page_it_patches_sensitive(store: AtlasStore) -> None:
    person = await store.create_node(title="Мама", kind="person")
    compiler = Scripted(propose(sensitivity="sensitive", patch=[{"slug": person["slug"], "append_md": "Полис ОМС 1234 5678 9012 3456", "reason": "полис"}]))
    drop = await pipeline(store, compiler).run(text="полис мамы")
    assert drop["status"] == "done"
    assert await store.get_node(person["slug"]) is None, "outside the mode the page is gone"
    assert (await store.get_node(person["slug"], include_sensitive=True))["sensitivity"] == "sensitive"


async def test_a_conflict_with_a_page_is_filed_in_doubt_and_kept_as_a_lint_issue(store: AtlasStore) -> None:
    trip = await store.create_node(title="Поездка в Токио", kind="event", body_md="Вылет весной")
    compiler = Scripted(propose(confidence=0.95, create=[{"ref": "n", "title": "Перенос поездки", "kind": "decision"}],
                                edges=[{"from": "n", "to": trip["slug"], "relation": "supersedes", "why": "Поездку перенесли на осень"}],
                                conflicts=[{"page": trip["slug"], "existing": "весной", "incoming": "осенью"}]))
    ingest = pipeline(store, compiler)
    done = await ingest.run(text="Токио переносим на осень")
    assert done["status"] == "done" and done["clarification"] is None
    issues = await store.list_lint_issues()
    assert [(i["kind"], i["primary_slug"], i["payload"]["source"]) for i in issues] == [("conflict", trip["slug"], "compiler")]
    assert issues[0]["secondary_slug"] == done["created_nodes"][0]
    made = await store.get_node(done["created_nodes"][0])
    assert made is not None and made["frontmatter"]["settled"] is False and made["frontmatter"]["doubt"]["reasons"] == ["conflict"]
    await atlas_lint.run_lint(store)
    assert len(await store.list_lint_issues()) == 1, "a compiler's conflict stays in the journal"


async def test_a_compiler_that_wants_to_ask_about_every_drop_leaves_at_most_the_budget_open(store: AtlasStore) -> None:
    """500 drops, each with a question and a future date: all 500 are filed, at most the budget waits."""
    compiler = Scripted(propose(confidence=0.3, question="Что это такое?", create=[{"ref": "n", "title": "Заметка", "kind": "thought"}],
                                dates=[{"date": "2027-05-01", "what": "что-то", "page": "n"}]))
    ingest = pipeline(store, compiler)
    ingest.questions_open, ingest.question_every = 5, 100
    for n in range(500):
        await ingest.run(text=f"заметка {n} без смысла")
    counts = await store.count_drops()
    assert counts.get("needs_clarification", 0) <= 5
    assert counts.get("needs_clarification", 0) >= 1, "the budget allows a question, so one is asked"
    assert tuple(await store.db.fetchone("SELECT COUNT(*) FROM atlas_nodes WHERE deleted_at IS NULL")) == (500,), "every drop is filed"


async def test_an_imported_message_never_asks_even_with_a_future_date(store: AtlasStore) -> None:
    compiler = Scripted(propose(confidence=0.3, question="Чей это билет?", create=[{"ref": "n", "title": "Билет", "kind": "file"}],
                                dates=[{"date": "2027-05-01", "what": "рейс", "page": "n"}]))
    ingest = pipeline(store, compiler)
    note = await store.register_raw("Билет на рейс 2027-05-01".encode(), "tg", "tg:1:5", "text/plain", "message.txt", ocr_json={"form": "text"},
                                    extracted_text="Билет на рейс 2027-05-01")
    drop = await store.create_drop(raw_id=note.id, status="queued", step="queued",
                                   trace=[{"step": "queued", "files": [], "source": "tg:1:5", "untrusted": "tg", "import": "job-1", "at": "2025-05-01T00:00:00+00:00"}])
    done = await ingest.process(drop["id"])
    assert done["status"] == "done" and done["clarification"] is None
    page = await store.get_node(done["created_nodes"][0], include_sensitive=True)
    assert page is not None and page["frontmatter"]["settled"] is False and page["frontmatter"]["doubt"]["question"] == "Чей это билет?"
    assert await store.list_reminders(node_slug=page["slug"]) == [], "an old message's date is noted on the page, not turned into reminders"


async def test_the_tools_path_uses_the_same_validation_and_writing(store: AtlasStore) -> None:
    page = await store.create_node(title="Чтение", kind="concept")
    proposal = await validate_for_tools(store, json.dumps(propose(patch=[{"slug": page["slug"], "append_md": "- Godel, Escher, Bach"}])))
    applied = await apply_proposal(store, proposal, actor="agent", reason="Archivist")
    assert applied.patched == [page["slug"]]
    with pytest.raises(ProposalInvalid, match="does not exist"):
        await validate_for_tools(store, propose(patch=[{"slug": "nope", "append_md": "x"}]))


# -- embeddings -----------------------------------------------------------------------------------


async def test_a_vector_is_recomputed_only_when_the_page_text_changes(store: AtlasStore) -> None:
    embedder = FakeEmbedder()
    page = await store.create_node(title="Граф знаний", kind="concept", summary="graph of the wiki")
    assert await atlas_embeddings.refresh_page(store, page["slug"], embedder)
    assert not await atlas_embeddings.refresh_page(store, page["slug"], embedder)
    await store.patch_node(page["slug"], summary="graph, graph", reason="edit")
    assert await atlas_embeddings.refresh_page(store, page["slug"], embedder)
    assert embedder.calls == 2
    assert await atlas_embeddings.refresh_stale(store, embedder) == 0
    secret = await store.create_node(title="graph secret", kind="file", sensitivity="sensitive")
    await atlas_embeddings.refresh_page(store, secret["slug"], embedder)
    near = await atlas_embeddings.nearest_pages(store, "graph", embedder)
    assert [s for s, _ in near] == [page["slug"]]
    assert secret["slug"] in [s for s, _ in await atlas_embeddings.nearest_pages(store, "graph", embedder, include_sensitive=True)]
    assert await atlas_embeddings.refresh_page(store, page["slug"], None) is False


# -- graph ----------------------------------------------------------------------------------------


async def two_topics(store: AtlasStore) -> tuple[list[str], list[str], dict[str, Any]]:
    travel = [(await store.create_node(title=t, kind="event")) ["slug"] for t in ("Токио", "Киото", "Осака", "JR Pass")]
    build = [(await store.create_node(title=t, kind="project")) ["slug"] for t in ("Ремонт", "Плитка", "Электрика", "Смета")]
    for group in (travel, build):
        for i, a in enumerate(group):
            for b in group[i + 1:]:
                await store.link_nodes(a, b, "part_of", "одна тема", 0.9)
    bridge = await store.link_nodes(travel[0], build[3], "mentions", "смета включает отпуск", 0.4)
    return travel, build, bridge


async def test_clusters_are_deterministic_named_and_keep_their_ids(store: AtlasStore) -> None:
    travel, build, _ = await two_topics(store)
    first = await atlas_graph.recompute_communities(store)
    second = await atlas_graph.recompute_communities(store)
    assert [c["id"] for c in first["clusters"]] == [c["id"] for c in second["clusters"]]
    assert len(first["clusters"]) == 2 and sorted(c["node_count"] for c in first["clusters"]) == [4, 4]
    assert {c["color_token"] for c in first["clusters"]} <= set(atlas_graph.CLUSTER_COLOURS)
    assert [b["slug"] for b in first["bridges"]] == sorted([travel[0], build[3]])
    labels = atlas_graph.detect_communities(travel + build, (await atlas_graph.load_graph(store)).edges)
    assert labels == atlas_graph.detect_communities(list(reversed(travel + build)), (await atlas_graph.load_graph(store)).edges)

    extra = await store.create_node(title="Нара", kind="event")
    await store.link_nodes(extra["slug"], travel[1], "part_of", "одна тема", 0.9)
    await store.link_nodes(extra["slug"], travel[2], "part_of", "одна тема", 0.9)
    third = await atlas_graph.recompute_communities(store)
    assert {c["id"] for c in third["clusters"]} == {c["id"] for c in first["clusters"]}, "a cluster that grew keeps its id"
    grown = next(c for c in third["clusters"] if c["node_count"] == 5)
    assert (await store.get_node(extra["slug"]))["cluster_id"] == grown["id"]


async def test_a_cluster_is_never_named_after_a_sensitive_page(store: AtlasStore) -> None:
    a = await store.create_node(title="Диагноз", kind="file", sensitivity="sensitive")
    b = await store.create_node(title="Анализы", kind="file", sensitivity="sensitive")
    await store.link_nodes(a["slug"], b["slug"], "supports", "один врач")
    c = await store.create_node(title="Бег", kind="project")
    d = await store.create_node(title="Кроссовки", kind="thought")
    await store.link_nodes(c["slug"], d["slug"], "uses", "для бега")
    result = await atlas_graph.recompute_communities(store)
    names = sorted(cl["name"] for cl in result["clusters"])
    assert "Private pages" in names and not any("Диагноз" in n or "Анализы" in n for n in names)
    outside = await atlas_graph.communities(store)
    assert [cl["name"] for cl in outside["clusters"]] != names and all(cl["name"] != "Private pages" for cl in outside["clusters"])
    index = (store.vault_dir / "index.md").read_text(encoding="utf-8")
    assert "Private pages" in index


async def test_a_neighbourhood_has_distances_filters_and_a_cap(store: AtlasStore) -> None:
    travel, build, _ = await two_topics(store)
    near = await atlas_graph.neighbourhood(store, travel[0], depth=1, relations=["mentions"])
    assert [(n["slug"], n["distance"]) for n in near["nodes"]] == [(travel[0], 0), (build[3], 1)]
    wide = await atlas_graph.neighbourhood(store, travel[0], depth=2, max_nodes=3)
    assert wide["truncated"] and len(wide["nodes"]) == 3 and wide["nodes"][0]["distance"] == 0
    with pytest.raises(Exception, match="Unknown relation"):
        await atlas_graph.neighbourhood(store, travel[0], relations=["likes"])
    assert await atlas_graph.unlink(store, travel[0], build[3], "mentions")


# -- hygiene --------------------------------------------------------------------------------------


async def age(store: AtlasStore, slug: str, days: int) -> None:
    when = (datetime.now(UTC) - timedelta(days=days)).isoformat(timespec="milliseconds")
    await store.db.execute("UPDATE atlas_nodes SET updated_at = ? WHERE slug = ?", (when, slug))


async def test_the_four_checks_open_each_issue_once_and_close_what_was_fixed(store: AtlasStore, events: Events) -> None:
    named = await big_wiki(store, count=40)
    a = await store.create_node(title="Кофе вреден", kind="concept")
    b = await store.create_node(title="Кофе полезен", kind="concept")
    await store.link_nodes(a["slug"], b["slug"], "contradicts", "Разные исследования")
    twin = await store.create_node(title="Sasha Petrov", kind="person")
    event = await store.create_node(title="Концерт", kind="event", body_md="Концерт 2026-10-01 в клубе")
    await age(store, event["slug"], 90)
    old = await store.create_node(title="Старая идея", kind="concept")
    active = await store.create_node(title="Новый проект", kind="project")
    await store.link_nodes(active["slug"], old["slug"], "uses", "идея легла в основу")
    await age(store, old["slug"], 400)

    first = await atlas_lint.run_lint(store, stale_days=180)
    kinds = {(i["kind"], i["primary_slug"], i["secondary_slug"]) for i in first["created"]}
    assert ("conflict", *sorted([a["slug"], b["slug"]])) in kinds
    assert ("duplicate", *sorted([named["petrov"], twin["slug"]])) in kinds, "a title that is another page's alias"
    assert ("stale", event["slug"], None) in kinds and ("stale", old["slug"], None) in kinds
    assert ("orphan", named["trip"], None) in kinds and ("orphan", a["slug"], None) not in kinds
    assert first["counts"]["open_count"] == len(first["created"]) > 40

    second = await atlas_lint.run_lint(store, stale_days=180)
    assert second["created"] == [] and second["resolved"] == []

    orphan_issue = next(i for i in first["created"] if i["kind"] == "orphan" and i["primary_slug"] == named["trip"])
    await store.link_nodes(named["trip"], named["petrov"], "recommended_by", "Саша помогает с поездкой")
    dup = next(i for i in first["created"] if i["kind"] == "duplicate")
    await store.resolve_lint_issue(dup["id"], status="dismissed")
    third = await atlas_lint.run_lint(store, stale_days=180)
    assert orphan_issue["id"] in third["resolved"]
    assert not [i for i in third["created"] if i["kind"] == "duplicate"], "a dismissed duplicate is not raised again"


async def test_duplicates_by_vector_and_by_near_identical_title(store: AtlasStore) -> None:
    embedder = FakeEmbedder()
    one = await store.create_node(title="Japan budget", kind="concept", summary="money for japan")
    two = await store.create_node(title="Бюджет на Японию", kind="concept", summary="деньги, япония")
    three = await store.create_node(title="Подготовка к марафону весной 2027", kind="project")
    four = await store.create_node(title="Подготовка к марафону весной 2028", kind="project")
    for page in (one, two):
        await atlas_embeddings.refresh_page(store, page["slug"], embedder)
    result = await atlas_lint.run_lint(store, checks=["duplicate"], embedder=embedder)
    pairs = {(i["primary_slug"], i["secondary_slug"]): i["payload"]["signal"] for i in result["created"]}
    assert pairs[tuple(sorted([one["slug"], two["slug"]]))] == "vector"
    assert pairs[tuple(sorted([three["slug"], four["slug"]]))] == "title"


async def test_serendipity_brings_back_a_forgotten_related_page_but_never_a_sensitive_one(store: AtlasStore) -> None:
    embedder = FakeEmbedder()
    fresh = await store.create_node(title="Маршрут по Японии", kind="event", summary="tokyo japan")
    forgotten = await store.create_node(title="Japan rail notes", kind="thought", summary="tokyo by train")
    secret = await store.create_node(title="Japan visa scan", kind="file", sensitivity="sensitive", summary="tokyo japan")
    unrelated = await store.create_node(title="Рецепт борща", kind="thought")
    for page in (fresh, forgotten, secret, unrelated):
        await atlas_embeddings.refresh_page(store, page["slug"], embedder)
    for page in (forgotten, secret, unrelated):
        await age(store, page["slug"], 200)
    picked = await atlas_lint.serendipity(store, embedder=embedder)
    assert [p["slug"] for p in picked] == [forgotten["slug"]]
    assert picked[0]["related_to"] == fresh["slug"] and "Маршрут по Японии" in picked[0]["why"]
    by_words = await atlas_lint.serendipity(store)
    assert secret["slug"] not in [p["slug"] for p in by_words]


async def test_the_nightly_pass_returns_its_summary_and_announces_it(store: AtlasStore, events: Events) -> None:
    await two_topics(store)
    await store.create_node(title="Одинокая заметка", kind="thought")
    events.seen.clear()
    summary = await atlas_lint.nightly(store, embedder=FakeEmbedder())
    assert summary["errors"] == [] and summary["clusters"] == 2 and summary["orphans"] == 1 and summary["vectors"] == 9
    ready = [p for n, p in events.seen if n == "atlas.lint.ready"]
    assert ready == [{key: summary[key] for key in ("open_count", "conflicts", "orphans", "duplicates", "stale")}]
    assert summary["open_count"] == summary["orphans"] + summary["duplicates"] and summary["created"] == summary["open_count"]
    assert atlas_lint.next_run(datetime(2026, 11, 28, 2, 59, tzinfo=UTC), 3) == datetime(2026, 11, 28, 3, 0, tzinfo=UTC)
    assert atlas_lint.next_run(datetime(2026, 11, 28, 3, 0, tzinfo=UTC), 3) == datetime(2026, 11, 29, 3, 0, tzinfo=UTC)


def test_the_atlas_settings_have_their_defaults() -> None:
    atlas = RuntimeConfig().atlas
    assert (atlas.max_file_mb, atlas.clarify_below, atlas.nightly, atlas.nightly_hour) == (25, 0.80, True, 3)
    assert RuntimeConfig.model_validate({"atlas": {"compile_preset": "cheap", "compile_effort": "low"}}).atlas.compile_effort == "low"
