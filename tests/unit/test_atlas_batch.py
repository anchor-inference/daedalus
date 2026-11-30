"""Batch filing: an import's messages of one local day compiled together into a day episode and the few pages
worth keeping, with the trace saying what each was filed with, undo by the batch, a restart in the middle
resumed without a second call or a second page, and a dry run that writes nothing.

The compiler is the deterministic fake of ``tests/support/atlas_life_fake.py``: these tests prove the
mechanics, not how well a real model files a real day."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from daedalus.atlas import ingest as atlas_ingest
from daedalus.atlas import spend
from daedalus.atlas.extract import Extractors
from daedalus.atlas.ingest import AtlasIngest, ModelCompiler, batch_of, parse_batch
from daedalus.config import AtlasConfig, Settings
from daedalus.extensions import api_atlas, api_atlas_life
from daedalus.extensions.atlas import AtlasService
from daedalus.stores.atlas import AtlasStore
from daedalus.stores.database import Database
from tests.support.atlas_life_fake import FORGED, ScriptedAsk, message_texts

DAYS = [date(2026, 10, 6), date(2026, 10, 8), date(2026, 10, 13), date(2026, 10, 15), date(2026, 10, 20), date(2026, 10, 22)]


@pytest.fixture
async def store(db: Database, settings: Settings) -> AtlasStore:
    async def publish(_event: str, _payload: dict[str, Any]) -> None:
        return None

    return AtlasStore(db, settings.atlas_dir, publish=publish, index_interval=0.0)


def messages() -> list[tuple[datetime, str]]:
    """Sixty saved messages over three weeks of October, ten on each of six days, Russian and English mixed,
    one person who recurs, the rest passing thoughts and links of the kind Saved Messages are full of."""
    out = []
    for day_index, day in enumerate(DAYS):
        for n in range(10):
            when = datetime(day.year, day.month, day.day, 9 + n, 15, tzinfo=UTC)
            if n == 3:
                text = f"Созвон с Макс Петров про ремонт кухни, день {day_index + 1}: договорились о плитке"
            elif n == 7:
                text = f"https://example.org/article-{day_index}-{n} interesting read about sourdough"
            else:
                text = f"Мысль {day_index}-{n}: купить лампу в коридор и проверить счётчик воды до пятницы"
            out.append((when, text))
    return out


def build(store: AtlasStore, ask: ScriptedAsk, **config: Any) -> AtlasService:
    ingest = AtlasIngest(store, extractors=Extractors(), compiler=ModelCompiler(ask), today=lambda: date(2026, 11, 29))
    atlas = AtlasConfig(usd_per_day=0, usd_per_import=0, **config)
    choice = spend.Choice("fake", "Fake", "fake-model", "fake", "metered", 0.5, "setting")
    service = AtlasService(store, ingest, config=lambda: atlas, watch=False, concurrency=2, chooser=lambda: choice)
    service.timezone = UTC
    return service


async def imported(service: AtlasService, store: AtlasStore, items: list[tuple[datetime, str]]) -> str:
    job = await store.create_import_job(session_id=None, source_kind="tg_saved", chat_id="777", chat_title="Saved Messages", status="done")
    for index, (when, text) in enumerate(items):
        await service.submit_telegram(text, [], "tg", f"tg:777:{index + 1}", when, job["id"])
    return str(job["id"])


@pytest.fixture
async def filed(store: AtlasStore, db: Database) -> AsyncIterator[tuple[AtlasService, ScriptedAsk, str]]:
    ask = ScriptedAsk(db)
    service = build(store, ask)
    job = await imported(service, store, messages())
    await service.start()
    try:
        await asyncio.wait_for(service.drain(), 60)
        yield service, ask, job
    finally:
        await service.stop()


async def test_sixty_messages_become_six_calls_six_day_episodes_and_one_page(filed: tuple[AtlasService, ScriptedAsk, str], store: AtlasStore) -> None:
    service, ask, job = filed
    assert ask.calls["atlas.compile"] == 6, f"one call per day, not per message: {dict(ask.calls)}"
    drops = [d for d in await store.list_drops(limit=200) if d["trace"][0].get("import") == job]
    assert len(drops) == 60 and {d["status"] for d in drops} == {"done"}
    pages = await store.db.fetchall("SELECT slug, title, role FROM atlas_nodes WHERE deleted_at IS NULL")
    assert [p["title"] for p in pages if p["role"] == ""] == ["Макс Петров"], "only what lasts becomes a page; the rest is the chronicle's"
    episodes = [p for p in pages if p["role"] == "episode"]
    assert len(episodes) == 6
    rows = await store.db.fetchall("SELECT i.quote, r.extracted_text FROM atlas_episode_items i JOIN atlas_raw_items r ON r.id = i.raw_id"
                                   " WHERE i.level = 'day'")
    assert len(rows) == 60
    for row in rows:
        assert row["quote"] and " ".join(row["quote"].split()) in " ".join(row["extracted_text"].split()), "every quote is the message's own words"
    assert not any(FORGED in row["quote"] for row in rows), "a quote the message does not hold is replaced by its own first words"
    for drop in drops:
        done = drop["trace"][-1]
        assert done["step"] == "done" and done["filed_with"] == 9 and done["episode"] in {e["slug"] for e in episodes}
        assert drop["created_nodes"][-1] == done["episode"]
    person = next(p["slug"] for p in pages if p["title"] == "Макс Петров")
    cites = [d for d in drops if person in [n.removeprefix("patched:") for n in d["created_nodes"]]]
    assert len(cites) == 6
    for drop in cites:
        raw = await store.get_raw_item(drop["raw_id"], include_sensitive=True)
        assert raw is not None and "Макс Петров" in raw.extracted_text, "a page is cited by the messages it rests on, not by the whole day"
    shares = sum(float(d["trace"][-1]["spend"]["cost_usd"]) for d in drops)
    assert shares == pytest.approx(6 * 0.0005), "the import's spend is the calls' cost, shared among the messages"


async def test_undo_of_one_drop_undoes_its_batch_and_says_so(filed: tuple[AtlasService, ScriptedAsk, str], store: AtlasStore) -> None:
    service, _ask, job = filed
    drops = [d for d in await store.list_drops(limit=200) if d["trace"][0].get("import") == job]
    first_day = sorted(drops, key=lambda d: d["trace"][0]["at"])[:10]
    episode = first_day[0]["trace"][-1]["episode"]
    result = await service.undo_drop(first_day[4]["id"])
    assert result["batch"]["id"] == batch_of(first_day[4])["batch"] and len(result["batch"]["drops"]) == 10  # type: ignore[index]
    assert any(u["slug"] == episode and u["action"] == "archived" for u in result["undone"])
    for drop in first_day:
        after = await store.get_drop(drop["id"])
        assert after is not None and after["created_nodes"] == [] and after["trace"][-1]["step"] == "undo"
        assert after["trace"][-1]["with"] == 9 and after["trace"][-1]["asked_on"] == first_day[4]["id"]
    node = await store.get_node(episode, include_sensitive=True)
    assert node is not None and node["archived_at"], "the day episode is archived with its reason, not deleted"
    others = [d for d in drops if d not in first_day]
    for other in others:
        kept = await store.get_drop(other["id"])
        assert kept is not None and kept["created_nodes"], "the other days keep their filing"


async def test_a_restart_in_the_middle_of_a_batch_makes_no_second_call_and_no_second_page(store: AtlasStore, db: Database,
                                                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    ask = ScriptedAsk(db)
    service = build(store, ask)
    job = await imported(service, store, messages()[:10])
    ids = [d["id"] for d in sorted([d for d in await store.list_drops(limit=50) if d["trace"][0].get("import") == job], key=lambda d: d["trace"][0]["at"])]

    # The host is killed after the pages are written and before the episode is sealed.
    original = store.seal_episode
    calls = {"n": 0}

    async def killed(**kwargs: Any) -> Any:
        calls["n"] += 1
        raise asyncio.CancelledError

    monkeypatch.setattr(store, "seal_episode", killed)
    with pytest.raises(asyncio.CancelledError):
        await service.ingest.process_batch(ids)
    assert calls["n"] == 1 and ask.calls["atlas.compile"] == 1
    current = [await store.get_drop(i) for i in ids]
    assert {d["status"] for d in current if d is not None} == {"failed"}
    monkeypatch.setattr(store, "seal_episode", original)
    # The next start puts them back in the queue; the worker takes up exactly the batch they were in.
    assert await service.resume_drops() == 10
    resumed = [await store.get_drop(i) for i in ids]
    assert len({batch_of(d)["batch"] for d in resumed if d is not None}) == 1  # type: ignore[index]
    assert all(batch_of(d)["drops"] == ids for d in resumed if d is not None)  # type: ignore[index]
    ended = await service.ingest.process_batch(ids)
    assert {d["status"] for d in ended} == {"done"} and ask.calls["atlas.compile"] == 1, "the answer kept before the cut is used again"
    titles = [r["title"] for r in await store.db.fetchall("SELECT title FROM atlas_nodes WHERE deleted_at IS NULL AND role = ''")]
    assert titles == ["Макс Петров"], f"no second page: {titles}"
    sealed = await store.db.fetchone("SELECT count(DISTINCT episode_slug) n, count(*) items FROM atlas_episode_items WHERE level = 'day'")
    assert (sealed["n"], sealed["items"]) == (1, 10)  # type: ignore[index]


async def test_a_cut_in_the_middle_of_writing_the_pages_is_taken_back_before_writing_again(store: AtlasStore, db: Database,
                                                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    ask = ScriptedAsk(db, people=("Макс Петров", "проверить счётчик"))
    service = build(store, ask)
    job = await imported(service, store, messages()[:10])
    ids = [d["id"] for d in sorted([d for d in await store.list_drops(limit=50) if d["trace"][0].get("import") == job], key=lambda d: d["trace"][0]["at"])]

    # A hard kill: the first page is written, the second is not, and nothing tidies up (no take-back runs).
    async def nothing(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(atlas_ingest, "_take_back", nothing)
    original = store.create_node
    made = {"n": 0}

    async def second_dies(**kwargs: Any) -> Any:
        made["n"] += 1
        if made["n"] == 2:
            raise asyncio.CancelledError
        return await original(**kwargs)

    monkeypatch.setattr(store, "create_node", second_dies)
    with pytest.raises(asyncio.CancelledError):
        await service.ingest.process_batch(ids)
    monkeypatch.setattr(store, "create_node", original)
    assert len(await store.db.fetchall("SELECT 1 FROM atlas_nodes WHERE deleted_at IS NULL AND role = ''")) == 1, "the cut left half a batch"
    await service.resume_drops()
    await service.ingest.process_batch(ids)
    titles = sorted(r["title"] for r in await store.db.fetchall("SELECT title FROM atlas_nodes WHERE deleted_at IS NULL AND role = ''"))
    assert titles == ["Макс Петров", "проверить счётчик"], f"each page once: {titles}"
    assert ask.calls["atlas.compile"] == 1


async def test_the_dry_run_of_one_day_writes_nothing(filed: tuple[AtlasService, ScriptedAsk, str], store: AtlasStore) -> None:
    service, ask, job = filed

    async def counts() -> tuple[int, ...]:
        found = []
        for table in ("atlas_nodes", "atlas_revisions", "atlas_episode_items", "atlas_edges", "atlas_drops", "atlas_journal"):
            row = await store.db.fetchone(f"SELECT count(*) n FROM {table}")
            found.append(int(row["n"]))  # type: ignore[index]
        return tuple(found)

    before = await counts()
    drops_before = {d["id"]: d["trace"] for d in await store.list_drops(limit=200)}
    result = await service.dry_run_day(job, "2026-10-13")
    assert await counts() == before, "a dry run writes nothing"
    assert {d["id"]: d["trace"] for d in await store.list_drops(limit=200)} == drops_before
    assert result["day"] == "2026-10-13" and len(result["messages"]) == 10 and result["dry_run"] is True
    assert [p["title"] for p in result["pages"]] == ["Макс Петров"] and len(result["episode_only"]) == 9
    assert all(q["quote"] and q["quote"] != FORGED for q in result["episode"]["quotes"])
    assert result["spend"]["calls"] == 1 and ask.calls["atlas.compile"] == 7
    assert [d["day"] for d in result["days"]] == [d.isoformat() for d in DAYS]


def test_a_plain_proposal_still_files_the_whole_day() -> None:
    answer = {"summary": "s", "confidence": 0.9, "create": [{"ref": "n", "title": "Заметка", "kind": "thought"}]}
    parsed = parse_batch(answer, [], ["m1", "m2", "m3"])
    assert parsed.cites == {"n": ["m1", "m2", "m3"]} and parsed.episode_only == []
    only = parse_batch({"episode": {"title": "День"}}, [], ["m1", "m2"])
    assert only.proposal is None and only.episode_only == ["m1", "m2"]
    named = parse_batch({"create": [{"ref": "a", "items": ["m2", "m9"], "title": "T", "kind": "person"}], "episode_only": ["m1"]}, [], ["m1", "m2", "m3"])
    assert named.cites == {"a": ["m2"]} and named.episode_only == ["m1", "m3"], "a ref of no message is dropped; an unplaced message is the episode's"


async def test_a_day_is_split_past_the_batch_size(store: AtlasStore, db: Database) -> None:
    ask = ScriptedAsk(db)
    service = build(store, ask, batch_messages=4)
    await imported(service, store, messages()[:10])
    await service.start()
    try:
        await asyncio.wait_for(service.drain(), 60)
    finally:
        await service.stop()
    assert ask.calls["atlas.compile"] == 3, "ten messages at four a batch are three calls"
    sizes = await store.db.fetchall("SELECT count(*) n FROM atlas_episode_items WHERE level = 'day' GROUP BY episode_slug ORDER BY n DESC")
    assert [r["n"] for r in sizes] == [4, 4, 2]


async def test_hand_drops_are_still_filed_one_by_one(store: AtlasStore, db: Database) -> None:
    ask = ScriptedAsk(db)
    service = build(store, ask)
    await service.start()
    try:
        for text in ("Первая заметка", "Вторая заметка"):
            await service.submit_drop(text=text)
        await asyncio.wait_for(service.drain(), 30)
    finally:
        await service.stop()
    assert ask.calls["atlas.compile"] == 2
    assert not await store.db.fetchall("SELECT 1 FROM atlas_episode_items")


async def test_the_life_routes_journal_undo_runs_think_now_and_the_dry_run(filed: tuple[AtlasService, ScriptedAsk, str], store: AtlasStore,
                                                                           db: Database, settings: Settings) -> None:
    service, ask, job = filed
    api = FastAPI()
    app = SimpleNamespace(extensions={"atlas": service}, db=db, settings=settings)
    api_atlas.register(api, app, lambda: {})  # type: ignore[arg-type]
    api_atlas_life.register(api, app, lambda: {})  # type: ignore[arg-type]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="http://127.0.0.1") as client:
        days = (await client.get(f"/api/atlas/import/{job}/days")).json()["days"]
        assert [d["messages"] for d in days] == [10] * 6
        dry = await client.post(f"/api/atlas/import/{job}/dry-run", json={})
        assert dry.status_code == 200 and dry.json()["day"] == "2026-10-06" and dry.json()["dry_run"] is True
        twins = [(await store.create_node(title="Пётр Ковалёв", kind="person", body_md=b, frontmatter={"settled": False}))["slug"]
                 for b in ("Звонил про договор.", "Прислал счёт.")]
        started = await client.post("/api/atlas/life/run", json={"wake": "night"})
        assert started.status_code == 202 and started.json()["run_id"]
        for _ in range(200):
            runs = (await client.get("/api/atlas/runs")).json()
            if runs["running"] is None and not service.life.running and runs["runs"] and all(r["status"] != "running" for r in runs["runs"]):
                break
            await asyncio.sleep(0.05)
        assert {r["job"]: r["status"] for r in runs["runs"]}["settle"] == "done"
        assert runs["cap"]["usd"] == 0.25 and runs["spend_24h"]["by_purpose"]["atlas.life.settle"]["calls"] == 1
        entries = (await client.get("/api/atlas/journal")).json()["entries"]
        merge = next(e for e in entries if e["action"] == "merged")
        assert set(twins) <= set(merge["slugs"]) and merge["can_undo"]
        undone = await client.post(f"/api/atlas/journal/{merge['id']}/undo")
        assert undone.status_code == 200 and set(twins) <= set(undone.json()["reverted"])
        assert (await client.post(f"/api/atlas/journal/{merge['id']}/undo")).status_code == 409
        assert (await client.post("/api/atlas/life/run", json={"wake": "dates"})).status_code == 422
        drop = next(d for d in await store.list_drops(limit=200) if d["trace"][0].get("import") == job)
        trace = (await client.get(f"/api/atlas/drops/{drop['id']}")).json()["trace"]
        assert any("Filed with 9 others in [[" in step["text"] for step in trace)
        back = (await client.post(f"/api/atlas/drops/{drop['id']}/undo")).json()
        assert back["batch"] and len(back["batch"]["drops"]) == 10
    assert ask.calls["atlas.compile"] == 7


async def test_a_standing_wish_goes_to_the_profile_and_an_open_thread_to_its_page(store: AtlasStore, db: Database) -> None:
    ask = ScriptedAsk(db, wish="Звонить маме раз в неделю")
    service = build(store, ask)
    items = messages()[:10]
    items[5] = (items[5][0], "Звонить маме раз в неделю, не забывать")
    await imported(service, store, items)
    await service.start()
    try:
        await asyncio.wait_for(service.drain(), 30)
    finally:
        await service.stop()
    wishes = await store.db.fetchone("SELECT body_md, parent_slug FROM atlas_nodes WHERE role = 'profile' AND kind = 'wishes'")
    assert wishes is not None and "Звонить маме раз в неделю (every 7 days)" in wishes["body_md"] and wishes["parent_slug"]
    person = await store.db.fetchone("SELECT slug FROM atlas_nodes WHERE title = 'Макс Петров'")
    node = await store.get_node(person["slug"], include_sensitive=True)  # type: ignore[index]
    assert node is not None and node["frontmatter"]["thread"]["what"] == "договориться о плитке" and node["frontmatter"]["thread"]["open"] is True


async def test_a_hand_drop_marks_its_thread_and_wish_where_the_suggestions_read_them_and_files_its_reminder(store: AtlasStore, db: Database) -> None:
    """The suggestions read ``thread.open`` and ``wish.contact_every`` from a page's header and fire ``remind`` rows of
    their table; a drop saying so must end with exactly those."""
    friday = (datetime.now(UTC) + timedelta(days=3)).strftime("%Y-%m-%dT%H:%M")

    async def ask(messages: list[dict[str, str]]) -> str:
        return json.dumps({"summary": "мама", "sensitivity": "normal", "confidence": 0.95,
                           "create": [{"ref": "mum", "title": "Мама", "kind": "person", "body_md": "Мама."},
                                      {"ref": "visa", "title": "Виза в Японию", "kind": "project", "body_md": "Узнать про визу."}],
                           "threads": [{"page": "visa", "what": "узнать, нужна ли виза", "open": True}],
                           "wishes": [{"page": "mum", "what": "звонить маме каждую неделю", "contact_every": 7}],
                           "reminders": [{"what": "позвонить маме", "at": friday, "page": "mum"}]}, ensure_ascii=False)

    ingest = AtlasIngest(store, extractors=Extractors(), compiler=ModelCompiler(ask), today=lambda: date(2026, 11, 29))
    service = AtlasService(store, ingest, config=lambda: AtlasConfig(usd_per_day=0, usd_per_import=0), watch=False, concurrency=1)
    await service.start()
    try:
        await service.submit_drop(text="Напомни в пятницу позвонить маме. Звонить ей каждую неделю. Узнать про визу в Японию")
        await asyncio.wait_for(service.drain(), 30)
    finally:
        await service.stop()
    rows = {r["title"]: r for r in await store.db.fetchall(
        "SELECT title, json_extract(frontmatter_json, '$.thread.open') open, json_extract(frontmatter_json, '$.thread.what') what,"
        " json_extract(frontmatter_json, '$.wish.contact_every') every FROM atlas_nodes WHERE role = ''")}
    assert rows["Виза в Японию"]["open"] == 1 and rows["Виза в Японию"]["what"] == "узнать, нужна ли виза"
    assert rows["Мама"]["every"] == 7
    reminders = await store.db.fetchall("SELECT kind, title, status, due_at, pages_json FROM atlas_nudges")
    assert [(r["kind"], r["title"], r["status"]) for r in reminders] == [("remind", "позвонить маме", "queued")]
    assert "Мама" in reminders[0]["pages_json"] and reminders[0]["due_at"] > datetime.now(UTC).isoformat()
    wishes = await store.db.fetchone("SELECT body_md FROM atlas_nodes WHERE role = 'profile' AND kind = 'wishes'")
    assert wishes is not None and "(every 7 days)" in wishes["body_md"]


async def test_an_imported_remind_me_files_no_reminder(store: AtlasStore, db: Database) -> None:
    from daedalus.atlas.ingest import Proposal, note_marks

    page = await store.create_node(title="Мама", kind="person")
    proposal = Proposal(summary="", sensitivity="normal", confidence=0.9,
                        reminders=[{"what": "позвонить", "at": (datetime.now(UTC) + timedelta(days=1)).isoformat(), "page": page["slug"]}])
    await note_marks(store, proposal, {}, source="batch:x", today=date(2026, 11, 29), remind=False)
    assert not await store.db.fetchall("SELECT 1 FROM atlas_nudges")
    past = Proposal(summary="", sensitivity="normal", confidence=0.9, reminders=[{"what": "позвонить", "at": "2024-01-05T10:00", "page": ""}])
    await note_marks(store, past, {}, source="drop:y", today=date(2026, 11, 29), remind=True)
    assert not await store.db.fetchall("SELECT 1 FROM atlas_nudges"), "a moment gone is not filed"


class MixedDay(ScriptedAsk):
    """A day of three messages: a public repository, a passport number, and a private worry that only the episode
    tells. ``marks`` is the answer's ``item_sensitivity``; the day itself is called sensitive, as a real model did."""

    def __init__(self, db: Database, marks: dict[str, str] | None) -> None:
        super().__init__(db, forge_first_quote=False)
        self.marks = marks

    def batch(self, prompt: str) -> dict[str, Any]:
        texts = message_texts(prompt)
        refs = {next(ref for ref, text in texts.items() if word in text): word for word in ("nanoGPT", "паспорт", "волнуюсь")}
        by = {word: ref for ref, word in refs.items()}
        answer: dict[str, Any] = {
            "episode": {"title": "День", "summary_md": "Три заметки.", "quotes": [{"item": ref, "quote": texts[ref][:20]} for ref in texts]},
            "summary": "день", "sensitivity": "sensitive", "confidence": 0.95,
            "create": [{"ref": "repo", "items": [by["nanoGPT"]], "title": "nanoGPT", "kind": "project", "body_md": "Репозиторий."},
                       {"ref": "doc", "items": [by["паспорт"]], "title": "Паспорт", "kind": "document", "body_md": "Номер записан."}],
            "episode_only": [by["волнуюсь"]],
        }
        if self.marks is not None:
            answer["item_sensitivity"] = {by[word]: level for word, level in self.marks.items()}
        return answer


async def _file_mixed_day(store: AtlasStore, db: Database, marks: dict[str, str] | None) -> dict[str, dict[str, Any]]:
    service = build(store, MixedDay(db, marks))
    when = datetime(2026, 10, 6, 9, 0, tzinfo=UTC)
    await imported(service, store, [(when, "https://github.com/karpathy/nanoGPT"), (when + timedelta(hours=1), "паспорт 4510 123456 выдан 2015"),
                                    (when + timedelta(hours=2), "волнуюсь за маму, анализы в среду")])
    await service.start()
    try:
        await asyncio.wait_for(service.drain(), 30)
    finally:
        await service.stop()
    rows = await store.db.fetchall("SELECT title, role, sensitivity FROM atlas_nodes WHERE deleted_at IS NULL")
    return {("episode" if r["role"] == "episode" else r["title"]): dict(r) for r in rows}


async def test_a_page_of_a_mixed_day_is_as_sensitive_as_its_own_messages_not_the_whole_day(store: AtlasStore, db: Database) -> None:
    pages = await _file_mixed_day(store, db, {"паспорт": "sensitive", "волнуюсь": "private"})
    assert pages["nanoGPT"]["sensitivity"] == "normal", "a page about a public repository stays ordinary on a day that holds a passport"
    assert pages["Паспорт"]["sensitivity"] == "sensitive"
    assert pages["episode"]["sensitivity"] == "sensitive", "the episode retells every message, the passport too"
    outside = {n["title"] for n in await store.list_nodes(limit=50)}
    assert "nanoGPT" in outside and "Паспорт" not in outside and not any(t.startswith("День") for t in outside)
    hits = await store.search_any(["паспорт", "4510"], limit=20)
    assert not hits, "nothing of the passport reaches a reader outside the mode"


async def test_a_sensitive_message_only_the_episode_tells_makes_the_episode_sensitive(store: AtlasStore, db: Database) -> None:
    # Before, the episode took its level from the pages alone: a message no page cites was sealed into an
    # ordinary episode with its words quoted.
    pages = await _file_mixed_day(store, db, {"волнуюсь": "sensitive"})
    assert pages["episode"]["sensitivity"] == "sensitive"
    assert pages["nanoGPT"]["sensitivity"] == "normal" and pages["Паспорт"]["sensitivity"] == "normal", "the model's own word per message is kept"


async def test_a_model_that_marks_no_message_spreads_the_days_level_as_before(store: AtlasStore, db: Database) -> None:
    pages = await _file_mixed_day(store, db, None)
    assert {p["sensitivity"] for p in pages.values()} == {"sensitive"}, "in doubt, more sensitive"


def test_item_levels_read_an_unknown_word_as_the_strictest() -> None:
    parsed = parse_batch({"sensitivity": "private", "item_sensitivity": {"m1": "secret", "m9": "normal"}, "episode_only": ["m1", "m2"]},
                         [], ["m1", "m2"])
    assert parsed.levels == {"m1": "sensitive", "m2": "normal"} and parsed.level() == "sensitive"


async def test_a_message_someone_else_wrote_is_found_by_its_author_not_by_the_name_in_its_text(store: AtlasStore, db: Database) -> None:
    """Raw items did not record who wrote them, so the person filter and People could only find Masha where her
    name was written. The import now records the author's key; the page made for her binds it, and a message of
    hers that never names her is hers on the timeline and in People."""
    from daedalus.atlas.model import NodeFilter

    ask = ScriptedAsk(db, people=("Маша Иванова",), forge_first_quote=False)
    service = build(store, ask)
    job = await store.create_import_job(session_id=None, source_kind="tg_chat", chat_id="900", chat_title="Маша", status="done")
    masha = {"name": "Маша Иванова", "keys": [["telegram", "user_id", "4242"]]}
    first, later = datetime(2026, 10, 6, 9, 0, tzinfo=UTC), datetime(2026, 10, 9, 9, 0, tzinfo=UTC)
    await service.submit_telegram("Маша Иванова: завтра везу документы", [], "tg", "tg:900:1", first, job["id"], author=masha)
    await service.submit_telegram("Купи хлеб по дороге", [], "tg", "tg:900:2", later, job["id"], author=masha)
    await service.submit_telegram("Купи хлеб и молоко, это я себе", [], "tg", "tg:900:3", later + timedelta(hours=1), job["id"])
    await service.start()
    try:
        await asyncio.wait_for(service.drain(), 30)
    finally:
        await service.stop()
    page = await store.db.fetchone("SELECT slug FROM atlas_nodes WHERE title = 'Маша Иванова'")
    assert page is not None
    assert await store.keys_of(page["slug"]) == [{"provider": "telegram", "namespace": "user_id", "ext_id": "4242"}]
    raw = await store.db.fetchone("SELECT ocr_json FROM atlas_raw_items WHERE source_ref = 'tg:900:2'")
    assert json.loads(raw["ocr_json"])["author"]["keys"] == [["telegram", "user_id", "4242"]], "a reading of the message keeps who wrote it"
    found = await store.list_nodes_filtered(NodeFilter(role="episode", person=page["slug"], include_sensitive=True), limit=20)
    days = sorted(str(n["occurred_from"])[:10] for n in found["items"])
    assert days == ["2026-10-06", "2026-10-09"], "the day she only asked for bread is hers too"
    person = next(p for p in await store.people(include_sensitive=True) if p["slug"] == page["slug"])
    assert str(person["last_seen_at"]).startswith("2026-10-09"), "her last message is when she was last seen"


async def test_files_are_read_ahead_of_their_day_several_at_once_and_each_only_once(store: AtlasStore, db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every picture of an import was described in turn inside its day's batch, and the batches wait for one
    another: reading runs ahead of filing, several files at a time, and a batch that comes to a file being
    read waits for that reading rather than paying for a second."""
    from daedalus.atlas.extract import Extracted

    service = build(store, ScriptedAsk(db))
    raws = [await store.register_raw(f"картинка {n}".encode(), "tg", source_ref=f"tg:777:{n}", mime="image/png", filename=f"{n}.png") for n in range(6)]
    drops = [{"raw_id": raws[0].id, "trace": [{"files": [raws[1].id, raws[2].id]}]}, {"raw_id": raws[3].id, "trace": [{"files": [raws[4].id]}]},
             {"raw_id": raws[5].id, "trace": [{}]}]
    read: list[str] = []
    busy = {"now": 0, "most": 0}

    async def slow(raw: Any) -> tuple[Extracted, list[str]]:
        busy["now"] += 1
        busy["most"] = max(busy["most"], busy["now"])
        await asyncio.sleep(0.05)
        busy["now"] -= 1
        read.append(raw.id)
        return Extracted(f"прочитано {raw.id}", "image", "снимок"), [raw.path]

    monkeypatch.setattr(service.ingest, "_extract", slow)
    ahead = asyncio.create_task(service.ingest.read_ahead(drops, at_once=3))
    await asyncio.sleep(0.01)
    first, _ = await service.ingest.read_once(raws[0])  # the batch comes to a file while it is being read
    await ahead
    assert sorted(read) == sorted(r.id for r in raws), "each file read once"
    assert busy["most"] == 3
    again, refs = await service.ingest.read_once(raws[4])
    assert first.text == f"прочитано {raws[0].id}" and again.text == f"прочитано {raws[4].id}" and refs == [raws[4].path]
    assert len(read) == 6, "a reading kept on the item is not made again"
