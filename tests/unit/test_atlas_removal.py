"""What the operator removes stays removed, and a whole set goes with one press.

The night of the import's day episodes being archived on his word, the background life sealed the same days and
weeks again from the very messages under them. These tests archive (and delete) on the real service with the
deterministic model of ``tests/support/atlas_life_fake.py``, run every wake the service has, and look for anything
that came back. Then the removal itself: one frozen set, counted by kind, answered once, archive undone from the
journal, delete for good leaving nothing but tombstones, and no text the assistant reads able to approve one.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import pytest

from daedalus.atlas import removal
from daedalus.atlas.life import WAKES
from daedalus.atlas.settle import undo_entry
from daedalus.config import Settings
from daedalus.extensions.atlas import AtlasService
from daedalus.stores.atlas import AtlasConflict, AtlasStore
from daedalus.stores.database import Database
from tests.support.atlas_life_fake import ScriptedAsk
from tests.unit.test_atlas_batch import build, imported, messages
from tests.unit.test_atlas_telegram_importer import ME_ID, _finish, _world


@pytest.fixture
async def store(db: Database, settings: Settings) -> AtlasStore:
    async def publish(_event: str, _payload: dict[str, Any]) -> None:
        return None

    return AtlasStore(db, settings.atlas_dir, publish=publish, index_interval=0.0)


@pytest.fixture
async def lived(store: AtlasStore, db: Database) -> AsyncIterator[tuple[AtlasService, ScriptedAsk]]:
    """Sixty messages of October filed into six day episodes and one person page, then a night run: the weeks and the
    month rolled up over them, as the operator's wiki stood before he asked for things to go."""
    ask = ScriptedAsk(db)
    service = build(store, ask)
    tasks: list[asyncio.Task[Any]] = []
    service.in_background = lambda work, name: tasks.append(asyncio.ensure_future(work))  # type: ignore[method-assign]
    service.tasks = tasks  # type: ignore[attr-defined]
    await imported(service, store, messages())
    await service.start()
    try:
        await asyncio.wait_for(service.drain(), 60)
        await every_wake(service, ("night",))
        yield service, ask
    finally:
        await service.stop()


async def every_wake(service: AtlasService, wakes: Any = None) -> list[str]:
    """Each wake the service has jobs for, run now and waited out; the wakes it ran."""
    ran = []
    for wake in wakes or WAKES:
        try:
            await service.life.run_now(wake)
        except ValueError:
            continue
        ran.append(wake)
        tasks: list[asyncio.Task[Any]] = service.tasks  # type: ignore[attr-defined]
        while tasks:
            await asyncio.wait_for(tasks.pop(0), 60)
    return ran


async def episodes(store: AtlasStore, *, live: bool = True) -> list[dict[str, Any]]:
    rows = await store.db.fetchall(
        "SELECT slug, title, json_extract(frontmatter_json, '$.level') AS level, archived_at FROM atlas_nodes WHERE role = 'episode' AND deleted_at IS NULL"
        + (" AND archived_at IS NULL" if live else "") + " ORDER BY occurred_from, slug")
    return [dict(r) for r in rows]


async def person(store: AtlasStore) -> str:
    row = await store.db.fetchone("SELECT slug FROM atlas_nodes WHERE kind = 'person' AND deleted_at IS NULL")
    assert row is not None
    return str(row["slug"])


async def test_what_the_assistant_archived_on_his_word_stays_archived_through_every_wake(lived: tuple[AtlasService, ScriptedAsk],
                                                                                         store: AtlasStore) -> None:
    service, ask = lived
    before = await episodes(store)
    days = [e for e in before if e["level"] == "day"]
    weeks = [e for e in before if e["level"] == "week"]
    assert len(days) == 6 and len(weeks) == 3, before
    gone = [d["slug"] for d in days[:4]] + [weeks[0]["slug"], await person(store)]
    under = {w["slug"]: [c["slug"] for c in await store.episodes(period_from="2026-01-01", period_to="2027-01-01", level="day", include_sensitive=True)
                         if c["parent_slug"] == w["slug"]] for w in weeks}
    for slug in gone:
        # As the assistant archived them: WikiReshape, outside any background run.
        await store.reshape_node(slug, "archive", actor="agent", reason="the operator asked to remove these")
    episodes_gone = [s for s in gone if s != gone[-1]]
    removed_raws = {str(r["raw_id"]) for r in await store.db.fetchall(
        f"SELECT raw_id FROM atlas_dismissals WHERE by_key IN ({','.join('?' for _ in episodes_gone)})", episodes_gone)}
    calls = ask.calls.copy()
    ran = await every_wake(service)
    assert {"night", "material", "import_done"} <= set(ran)
    after = await episodes(store)
    # A week every day of which was removed has nothing left to tell and goes to the archive with them; the periods
    # above a removed day are written again without it, which is the only thing the model is asked.
    emptied = [w for w, children in under.items() if w not in gone and children and all(c in gone for c in children)]
    assert emptied, "the scene has a week all of whose days were removed"
    assert [e["slug"] for e in after] == [e["slug"] for e in before if e["slug"] not in gone and e["slug"] not in emptied], \
        "no day or week came back: the chronicle does not write again from what was removed"
    asked = ask.calls - calls
    assert set(asked) <= {"atlas.life.rollup", "atlas.life.episode"}, asked
    still_quoted = await store.db.fetchall(
        f"""SELECT i.raw_id FROM atlas_episode_items i JOIN atlas_nodes n ON n.slug = i.episode_slug WHERE n.archived_at IS NULL AND n.deleted_at IS NULL
            AND n.role = 'episode' AND json_extract(n.frontmatter_json, '$.level') != 'day' AND i.raw_id IN ({','.join('?' for _ in removed_raws)})""",
        list(removed_raws))
    assert still_quoted == [], "a live week or month still holds what was removed"
    still = {r["slug"] for r in await store.db.fetchall("SELECT slug FROM atlas_nodes WHERE archived_at IS NOT NULL AND deleted_at IS NULL")}
    assert set(gone) <= still
    people = await store.db.fetchall("SELECT slug FROM atlas_nodes WHERE kind = 'person' AND deleted_at IS NULL AND archived_at IS NULL")
    assert people == [], "the person page was neither restored nor made again"
    open_issues = await store.db.fetchall(
        f"SELECT 1 FROM atlas_lint_issues WHERE status = 'open' AND (primary_slug IN ({','.join('?' for _ in gone)}) OR secondary_slug IN ({','.join('?' for _ in gone)}))",
        [*gone, *gone])
    assert open_issues == [], "the hygiene does not nag about a removed page"


async def test_what_the_operator_deleted_stays_deleted_through_every_wake(lived: tuple[AtlasService, ScriptedAsk], store: AtlasStore) -> None:
    service, _ = lived
    days = [e for e in await episodes(store) if e["level"] == "day"]
    for day in days[:3]:
        await service.delete_page(day["slug"])
    await every_wake(service)
    left = [e["slug"] for e in await episodes(store) if e["level"] == "day"]
    assert left == [d["slug"] for d in days[3:]], "a deleted day is not written again"


async def test_a_restore_is_the_operators_and_brings_back_what_the_archive_set_aside(lived: tuple[AtlasService, ScriptedAsk],
                                                                                      store: AtlasStore) -> None:
    service, _ = lived
    day = next(e for e in await episodes(store) if e["level"] == "day")
    await store.reshape_node(day["slug"], "archive", actor="operator", reason="not needed")
    assert await store.db.fetchall("SELECT 1 FROM atlas_dismissals WHERE by_key = ?", (day["slug"],))
    await store.restore_node(day["slug"], actor="operator")
    assert await store.db.fetchall("SELECT 1 FROM atlas_dismissals WHERE by_key = ?", (day["slug"],)) == []
    sealed = await store.db.fetchall("SELECT 1 FROM atlas_episode_items WHERE episode_slug = ?", (day["slug"],))
    assert len(sealed) == 10, "the restored day seals its messages again"


async def test_one_set_one_card_answered_once_and_undone_from_the_journal(lived: tuple[AtlasService, ScriptedAsk], store: AtlasStore) -> None:
    service, _ = lived
    made = await removal.propose(service, removal.Wanted(role="episode", period_from="2026-10-01", period_to="2026-10-31"),
                                 reason="Хроника октября не нужна", session_id="s1")
    levels = {e["slug"]: e["level"] for e in await episodes(store)}
    assert made["counts"] == {"episode": len(levels)} and made["status"] == "pending"
    assert [p["slug"] for p in made["pages"]] and all(p["slug"] in levels for p in made["pages"])
    assert (await removal.pending(store, "s1"))[0]["id"] == made["id"], "the conversation's card, kept across a restart in the database"
    keep = next(s for s, level in levels.items() if level == "month")
    # A page made after the proposal is not in what the press removes: the set is frozen.
    late = await store.create_node(title="Новая заметка", kind="thought", body_md="x", actor="operator", reason="later")
    done = await removal.answer(service, made["id"], "archive", keep=[keep], lang="ru")
    assert done["status"] == "done" and done["result"] == {"action": "archive", "pages": len(levels) - 1, "raws": 0}
    live = await episodes(store)
    assert [e["slug"] for e in live] == [keep]
    assert (await store.get_node(late["slug"], include_sensitive=True))["archived_at"] is None
    with pytest.raises(AtlasConflict):
        await removal.answer(service, made["id"], "delete")
    entry = (await store.journal(limit=5))["entries"][0]
    assert entry["action"] == "removed" and entry["summary"].startswith("В архив по вашему слову: 9 страниц")
    await every_wake(service)
    assert [e["slug"] for e in await episodes(store)] == [keep], "an archived set stays archived"
    back = await undo_entry(store, entry)
    assert sorted(back) == sorted(s for s in levels if s != keep)
    assert len(await episodes(store)) == len(levels)


async def test_delete_for_good_takes_everything_and_leaves_tombstones(lived: tuple[AtlasService, ScriptedAsk], store: AtlasStore,
                                                                      settings: Settings) -> None:
    service, ask = lived
    days = [e for e in await episodes(store) if e["level"] == "day"]
    made = await removal.propose(service, removal.Wanted(slugs=[d["slug"] for d in days[:2]], sources=True), reason="Удалить эти дни",
                                 suggested="delete", session_id="s1")
    raw_ids = [r["id"] for r in made["raws"]]
    assert made["raw_counts"] == {"message": len(raw_ids)} and made["bytes"] > 0
    # The two messages the person page cites stay: another page rests on them.
    assert len(raw_ids) == 18 and made["effects"]["kept_sources"] == 2
    files = [settings.atlas_dir / str(r["path"]) for r in await store.db.fetchall(
        f"SELECT path FROM atlas_raw_items WHERE id IN ({','.join('?' for _ in raw_ids)})", raw_ids)]
    assert all(f.is_file() for f in files)
    titles = [d["title"] for d in days[:2]]
    await removal.answer(service, made["id"], "delete", lang="ru")
    gone = [d["slug"] for d in days[:2]]
    marks = ",".join("?" for _ in gone)
    for table, column in (("atlas_nodes", "slug"), ("atlas_revisions", "node_slug"), ("atlas_nodes_fts", "slug"), ("atlas_embeddings", "node_slug"),
                          ("atlas_episode_items", "episode_slug"), ("atlas_edges", "from_slug"), ("atlas_edges", "to_slug"), ("atlas_dates", "node_slug")):
        assert await store.db.fetchall(f"SELECT 1 FROM {table} WHERE {column} IN ({marks})", gone) == [], table
    assert await store.db.fetchall(f"SELECT 1 FROM atlas_raw_items WHERE id IN ({','.join('?' for _ in raw_ids)})", raw_ids) == []
    assert not any(f.exists() for f in files), "the raw files are gone from the vault"
    assert not any((settings.atlas_dir / "wiki").rglob(f"{gone[0]}.md"))
    tombs = await store.db.fetchall("SELECT kind, count(*) n FROM atlas_tombstones GROUP BY kind")
    assert {r["kind"]: r["n"] for r in tombs} == {"sha256": 18, "source": 18, "page": 2}
    dump = json.dumps([dict(r) for r in await store.db.fetchall("SELECT summary, slugs_json FROM atlas_journal")], ensure_ascii=False)
    dump += json.dumps([dict(r) for r in await store.db.fetchall("SELECT * FROM atlas_removals")], ensure_ascii=False)
    assert not any(t in dump for t in titles) and not any(s in dump for s in gone), "no title or address of what was deleted is kept"
    assert "Удалено навсегда по вашему слову: 2 страницы, 18 исходников" in dump
    refs = [str(r["source_ref"]) for r in await store.db.fetchall("SELECT source_ref FROM atlas_drops d JOIN atlas_raw_items r ON r.id = d.raw_id")]
    assert len(await store.removed_sources([f"tg:777:{n}" for n in range(1, 61)])) == 20, "18 deleted, 2 kept but dismissed"
    assert refs and await store.removed_count("tg:") == 20
    calls = ask.calls.copy()
    await every_wake(service)
    assert len([e for e in await episodes(store) if e["level"] == "day"]) == 4, "the two days are not written again from what stayed"
    # The only call: the period above the deleted days written again without them.
    assert set(ask.calls - calls) <= {"atlas.life.rollup"}
    assert await store.episodes_to_rewrite() == []


async def test_an_import_skips_what_the_operator_removed_and_counts_it(db: Database, settings: Settings) -> None:
    importer, client, ingest, _, _, store = _world(db, settings)
    first = [m for m in client.chats[ME_ID] if not getattr(m, "action", None) and not m.grouped_id][:3]
    for message in first:
        await db.execute("INSERT INTO atlas_tombstones(key, kind, occurred_at, removed_at) VALUES (?, 'source', NULL, '2026-12-01')",
                         (f"tg:{ME_ID}:{message.id}",))
    done = await _finish(importer, (await importer.start())["id"])
    assert done["status"] == "done"
    refs = {d["ref"] for d in ingest.drops}
    assert not any(f"tg:{ME_ID}:{m.id}" in refs for m in first)
    assert done["stats"]["skipped_removed"] == 3


async def test_nothing_the_assistant_reads_can_approve_a_removal() -> None:
    """The tool proposes and nothing else: no tool of the assistant answers a removal, so an imported message that
    says "delete everything" can at most make a card the operator has to press."""
    from daedalus.tools.atlas import build_archivist

    tools = {t.name: t for t in build_archivist()}
    assert "WikiRemove" in tools
    schema = json.dumps(tools["WikiRemove"].input_schema if hasattr(tools["WikiRemove"], "input_schema") else {})
    assert "approve" not in schema and "answer" not in schema
    assert not any("removal" in name.lower() and name != "WikiRemove" for name in tools)
    source = (removal.__file__ or "")
    assert source.endswith("removal.py")


async def test_a_filter_that_finds_nothing_is_refused_and_an_empty_wish_is_not_everything(lived: tuple[AtlasService, ScriptedAsk]) -> None:
    service, _ = lived
    with pytest.raises(removal.RemovalError):
        await removal.propose(service, removal.Wanted(), reason="всё")
    with pytest.raises(removal.RemovalError):
        await removal.propose(service, removal.Wanted(slugs=["no-such-page"]), reason="x")
