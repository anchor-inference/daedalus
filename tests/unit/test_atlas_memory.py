"""The wiki as the assistant's memory: hierarchy, archive, split, unmerge, episodes with exact quotes, keys,
dates, the filters, the stamp a pass leaves, the frontmatter the watcher maps, and the journal's rows."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from daedalus.atlas.markdown import parse_frontmatter, reconcile_vault, wiki_path_for
from daedalus.atlas.model import EpisodeItem, JobResult, NodeFilter, SplitPart
from daedalus.config import Settings
from daedalus.stores.atlas import AlreadySealed, AtlasConflict, AtlasError, AtlasNotFound, AtlasStore, QuoteNotFound
from daedalus.stores.database import Database


@pytest.fixture
def store(db: Database, settings: Settings) -> AtlasStore:
    store = AtlasStore(db, settings.atlas_dir, index_interval=0.0)
    store.ensure_ready()
    return store


async def _raw(store: AtlasStore, text: str, at: str, name: str = "message.txt") -> str:
    raw = await store.register_raw(text.encode("utf-8"), "tg", f"tg:saved:{abs(hash(text))}", "text/plain", name, extracted_text=text, status="done")
    await store.db.execute("UPDATE atlas_raw_items SET occurred_at = ? WHERE id = ?", (at, raw.id))
    return raw.id


def _file_header(store: AtlasStore, slug: str) -> dict:
    header, _body = parse_frontmatter(wiki_path_for(store.vault_dir, slug).read_text(encoding="utf-8"))
    return header


async def test_a_page_moves_under_a_parent_without_cycles_and_its_file_names_the_parent(store: AtlasStore) -> None:
    flat = await store.create_node(title="Квартира", kind="project")
    kitchen = await store.create_node(title="Ремонт кухни", kind="project")
    tiles = await store.create_node(title="Плитка для фартука", kind="concept")
    moved = await store.reshape_node(kitchen["slug"], "move", actor="operator", reason="часть квартиры", parent=flat["slug"])
    assert moved["parent_slug"] == flat["slug"] and moved["frontmatter"]["parent"] == f"[[{flat['slug']}]]"
    assert _file_header(store, kitchen["slug"])["parent"] == f"[[{flat['slug']}]]"
    await store.reshape_node(tiles["slug"], "move", actor="operator", reason="для кухни", parent=kitchen["slug"])
    with pytest.raises(AtlasError, match="cycle"):
        await store.reshape_node(flat["slug"], "move", actor="operator", reason="по кругу", parent=tiles["slug"])
    with pytest.raises(AtlasError):
        await store.reshape_node(flat["slug"], "move", actor="operator", reason="сам в себя", parent=flat["slug"])
    with pytest.raises(AtlasNotFound):
        await store.reshape_node(flat["slug"], "move", actor="operator", reason="в никуда", parent="net-takoi")
    children = await store.list_nodes_filtered(NodeFilter(parent=kitchen["slug"], include_sensitive=True))
    assert [n["slug"] for n in children["items"]] == [tiles["slug"]]
    # Out from under it, and the undo puts it back.
    out = await store.reshape_node(tiles["slug"], "move", actor="operator", reason="сама по себе", parent=None)
    assert out["parent_slug"] is None and "parent" not in _file_header(store, tiles["slug"])
    back = await store.undo_node(tiles["slug"])
    assert back["parent_slug"] == kitchen["slug"]


async def test_rename_keeps_the_slug_and_the_old_title_as_an_alias(store: AtlasStore) -> None:
    page = await store.create_node(title="1f3a9c0b2d4e5f6a7b8c9d0e-photo", kind="image")
    renamed = await store.reshape_node(page["slug"], "rename", actor="agent", reason="по содержимому", title="Чек из магазина")
    assert renamed["slug"] == page["slug"] and renamed["title"] == "Чек из магазина" and page["title"] in renamed["aliases"]
    with pytest.raises(AtlasConflict):
        await store.reshape_node(page["slug"], "rename", actor="agent", reason="ещё раз", title="Другое", expected_version=1)


async def test_set_kind_takes_a_new_word_and_folds_a_synonym(store: AtlasStore) -> None:
    page = await store.create_node(title="Борщ бабушки", kind="thought")
    recipe = await store.reshape_node(page["slug"], "set_kind", actor="agent", reason="это рецепт", kind="Recipe")
    assert recipe["kind"] == "recipe"
    person = await store.reshape_node(page["slug"], "set_kind", actor="agent", reason="ошибка", kind="человек")
    assert person["kind"] == "person"


async def test_archive_with_a_reason_hides_the_page_outside_and_restore_brings_it_back(store: AtlasStore) -> None:
    page = await store.create_node(title="Старый пароль от роутера", kind="thought")
    with pytest.raises(AtlasError):
        await store.archive_node(page["slug"], reason="  ", actor="operator")
    archived = await store.archive_node(page["slug"], reason="больше не нужен", actor="operator")
    assert archived["archived_at"] and archived["archive_reason"] == "больше не нужен"
    header = _file_header(store, page["slug"])
    assert header["archived"] == archived["archived_at"] and header["archive_reason"] == "больше не нужен"
    assert await store.get_node(page["slug"]) is None
    assert await store.get_node(page["slug"], include_sensitive=True) is not None
    assert page["slug"] not in {n["slug"] for n in (await store.graph_view(include_sensitive=True))["nodes"]}
    listed = await store.list_nodes_filtered(NodeFilter(archived=True, include_sensitive=True))
    assert [n["slug"] for n in listed["items"]] == [page["slug"]]
    with pytest.raises(AtlasConflict):
        await store.archive_node(page["slug"], reason="ещё раз", actor="operator")
    restored = await store.restore_node(page["slug"], actor="operator")
    assert restored["archived_at"] is None and "archived" not in _file_header(store, page["slug"])


async def test_split_makes_the_source_a_hub_with_its_parts_under_it(store: AtlasStore) -> None:
    body = "Всё о поездке.\n\n## Билеты\n\nРейс SU 262.\n\n## Жильё\n\nРёкан в Киото.\n\n## Еда\n\nРамен."
    trip = await store.create_node(title="Япония", kind="project", body_md=body)
    other = await store.create_node(title="Саша", kind="person")
    await store.link_nodes(other["slug"], trip["slug"], "mentions", "едет с нами")
    parts = await store.split_node(trip["slug"], [SplitPart("Билеты в Японию", "event", "", "Рейс", ["Билеты"]),
                                                  SplitPart("Жильё в Японии", "concept", "", "Рёкан", ["Жильё"])],
                                   actor="agent", reason="страница выросла")
    assert [p["parent_slug"] for p in parts] == [trip["slug"]] * 2
    assert "Рейс SU 262." in parts[0]["body_md"] and "Рёкан" in parts[1]["body_md"]
    hub = await store.get_node(trip["slug"], include_sensitive=True)
    assert hub is not None and hub["body_md"].startswith("Всё о поездке.")
    assert "## Еда" in hub["body_md"] and "Рейс SU 262." not in hub["body_md"]
    assert all(f"[[{p['slug']}|" in hub["body_md"] for p in parts)
    back, _out = await store.edges_touching(trip["slug"], include_sensitive=True)
    assert [e["from_slug"] for e in back] == [other["slug"]], "the edges stay on the source"


async def test_unmerge_brings_the_merged_page_back_and_the_survivor_as_it_was(store: AtlasStore) -> None:
    kept = await store.create_node(title="Максим Орлов", kind="person", body_md="Коллега.")
    twin = await store.create_node(title="Макс", kind="person", body_md="Играет на гитаре.")
    friend = await store.create_node(title="Гитара", kind="concept")
    await store.link_nodes(friend["slug"], twin["slug"], "mentions", "его гитара")
    await store.merge_nodes(twin["slug"], kept["slug"], "одно лицо", actor="agent")
    assert await store.get_node(twin["slug"], include_sensitive=True) is None
    undone = await store.unmerge(twin["slug"], actor="operator")
    assert undone["revived"]["slug"] == twin["slug"] and undone["revived"]["body_md"] == "Играет на гитаре."
    assert "гитаре" not in undone["survivor"]["body_md"]
    back, _out = await store.edges_touching(twin["slug"], include_sensitive=True)
    assert [e["from_slug"] for e in back] == [friend["slug"]]
    with pytest.raises(AtlasConflict):
        await store.unmerge(twin["slug"], actor="operator")


async def test_an_episode_seals_exact_quotes_and_refuses_a_forged_one(store: AtlasStore) -> None:
    first = await _raw(store, "Решил:  брать квартиру\nна Ленина, а не в центре.", "2025-03-03T09:00:00+00:00")
    second = await _raw(store, "Позвонить риелтору в пятницу", "2025-03-05T18:00:00+00:00")
    later = await _raw(store, "Мысль про отпуск", "2025-04-02T10:00:00+00:00")
    forged = [EpisodeItem(first, "брать квартиру в центре")]
    with pytest.raises(QuoteNotFound):
        await store.seal_episode(title="Неделя квартиры", level="week", period_from="2025-03-03", period_to="2025-03-09",
                                 summary_md="Выбор квартиры.", items=forged, actor="agent")
    assert not await store.db.fetchall("SELECT 1 FROM atlas_nodes WHERE role = 'episode'"), "a refused episode writes nothing"
    month = await store.seal_episode(title="Март 2025", level="month", period_from="2025-03-01", period_to="2025-03-31",
                                     summary_md="Квартира.", items=[EpisodeItem(first), EpisodeItem(second)], actor="agent")
    week = await store.seal_episode(title="Неделя квартиры", level="week", period_from="2025-03-03", period_to="2025-03-09",
                                    summary_md="Выбор квартиры.", items=[EpisodeItem(first, "брать квартиру на Ленина"), EpisodeItem(second)],
                                    parent_slug=month["slug"], actor="agent", run_id="run-1")
    assert (week["role"], week["kind"], week["parent_slug"]) == ("episode", "episode", month["slug"])
    assert (week["occurred_from"], week["occurred_to"]) == ("2025-03-03", "2025-03-09")
    assert "> брать квартиру на Ленина" in week["body_md"]
    with pytest.raises(AlreadySealed):
        await store.seal_episode(title="Ещё неделя", level="week", period_from="2025-03-03", period_to="2025-03-09",
                                 summary_md="Дубль.", items=[EpisodeItem(second)], actor="agent")
    timeline = await store.episodes(period_from="2025-03-01", period_to="2025-03-31", include_sensitive=True)
    assert [(e["slug"], e["level"], e["raw_count"]) for e in timeline] == [(month["slug"], "month", 2), (week["slug"], "week", 2)]
    assert timeline[0]["children"] == [week["slug"]]
    assert await store.episodes(period_from="2025-05-01", period_to="2025-05-31", include_sensitive=True) == []
    assert [r.id for r in await store.unsealed_raws(level="week", before="2026-01-01")] == [later]
    items = await store.episode_items(week["slug"], include_sensitive=True)
    assert [(i["raw_id"], i["quote"]) for i in items] == [(first, "брать квартиру на Ленина"), (second, "")]
    # Archiving on the operator's word is a decision: its raws are not handed back to be sealed again (they were,
    # and the night wrote the removed week again minutes later); a restore seals them back.
    await store.archive_node(week["slug"], reason="переделать", actor="agent")
    assert [r.id for r in await store.unsealed_raws(level="week", before="2026-01-01")] == [later]
    assert not await store.db.fetchall("SELECT 1 FROM atlas_episode_items WHERE episode_slug = ?", (week["slug"],))
    await store.restore_node(week["slug"], actor="operator")
    assert [r.id for r in await store.unsealed_raws(level="week", before="2026-01-01")] == [later]


async def test_an_episode_over_a_sensitive_raw_is_sensitive(store: AtlasStore) -> None:
    secret = await _raw(store, "Пароль от банка 1234", "2025-03-03T09:00:00+00:00")
    await store.create_node(title="Банк", kind="thought", raw_refs=[secret], sensitivity="sensitive")
    episode = await store.seal_episode(title="День", level="day", period_from="2025-03-03", period_to="2025-03-03",
                                       summary_md="Банк.", items=[EpisodeItem(secret, "Пароль от банка")], actor="agent")
    assert episode["sensitivity"] == "sensitive"
    assert await store.episodes(period_from="2025-03-01", period_to="2025-03-31", include_sensitive=False) == []


async def test_the_filters_find_pages_by_period_person_episode_import_and_doubt(store: AtlasStore) -> None:
    march = await _raw(store, "Встреча с Машей про дизайн", "2025-03-10T10:00:00+00:00")
    june = await _raw(store, "Отпуск в июне", "2025-06-10T10:00:00+00:00")
    masha = await store.create_node(title="Мария", kind="person")
    design = await store.create_node(title="Дизайн кухни", kind="project", raw_refs=[march])
    rest = await store.create_node(title="Отпуск", kind="event", raw_refs=[june], frontmatter={"settled": False, "doubt": {"confidence": 0.5}})
    await store.link_nodes(design["slug"], masha["slug"], "mentions", "дизайн с ней")
    assert rest["settled"] is False and "settled" not in await _stored_header(store, rest["slug"])
    spring = await store.list_nodes_filtered(NodeFilter(period_from="2025-03-01", period_to="2025-03-31", include_sensitive=True))
    assert [n["slug"] for n in spring["items"]] == [design["slug"]]
    by_person = await store.list_nodes_filtered(NodeFilter(person=masha["slug"], include_sensitive=True))
    assert [n["slug"] for n in by_person["items"]] == [design["slug"]]
    unsure = await store.list_nodes_filtered(NodeFilter(settled=False, include_sensitive=True))
    assert [n["slug"] for n in unsure["items"]] == [rest["slug"]]
    week = await store.seal_episode(title="Неделя", level="week", period_from="2025-03-10", period_to="2025-03-16", summary_md="Дизайн.",
                                    items=[EpisodeItem(march)], actor="agent")
    of_week = await store.list_nodes_filtered(NodeFilter(episode=week["slug"], include_sensitive=True))
    assert [n["slug"] for n in of_week["items"]] == [design["slug"]]
    with_person = await store.episodes(period_from="2025-01-01", period_to="2025-12-31", person=masha["slug"], include_sensitive=True)
    assert [e["slug"] for e in with_person] == [week["slug"]]
    found = await store.search_hybrid("дизайн", f=NodeFilter(kinds=["project"], period_from="2025-03-01", include_sensitive=True), limit=5)
    assert [n["slug"] for n in found] == [design["slug"]]
    paged = await store.list_nodes_filtered(NodeFilter(include_sensitive=True), limit=2)
    rest_of = await store.list_nodes_filtered(NodeFilter(include_sensitive=True), limit=10, cursor=paged["next"])
    every = [n["slug"] for n in paged["items"]] + [n["slug"] for n in rest_of["items"]]
    assert len(every) == len(set(every)) == 4 and rest_of["next"] is None


async def _stored_header(store: AtlasStore, slug: str) -> dict:
    import json

    row = await store.db.fetchone("SELECT frontmatter_json FROM atlas_nodes WHERE slug = ?", (slug,))
    return json.loads(row["frontmatter_json"])


async def test_a_pass_reshapes_a_page_once_until_something_moves_and_never_a_fourth_time_in_a_month(store: AtlasStore) -> None:
    page = await store.create_node(title="Заметка", kind="thought")
    first = await store.reshape_node(page["slug"], "set_kind", actor="agent", reason="понятие", kind="concept", run_id="run-1")
    assert first["settled_version"] == first["version"]
    with pytest.raises(AtlasConflict, match="not changed"):
        await store.reshape_node(page["slug"], "set_kind", actor="agent", reason="снова", kind="decision", run_id="run-2")
    await store.patch_node(page["slug"], body_md="новый текст", reason="правка", actor="operator")
    await store.reshape_node(page["slug"], "set_kind", actor="agent", reason="решение", kind="decision", run_id="run-2")
    await store.patch_node(page["slug"], body_md="ещё", reason="правка", actor="operator")
    await store.reshape_node(page["slug"], "set_kind", actor="agent", reason="мысль", kind="thought", run_id="run-3")
    await store.patch_node(page["slug"], body_md="и ещё", reason="правка", actor="operator")
    with pytest.raises(AtlasConflict, match="3 times"):
        await store.reshape_node(page["slug"], "set_kind", actor="agent", reason="опять", kind="concept", run_id="run-4")
    # The operator is never held by it.
    assert (await store.reshape_node(page["slug"], "set_kind", actor="operator", reason="моё", kind="concept"))["kind"] == "concept"
    assert {r["run_id"] for r in await store.db.fetchall("SELECT run_id FROM atlas_revisions WHERE node_slug = ?", (page["slug"],))} >= {"run-1", "run-2", "run-3"}


async def test_keys_bind_exactly_and_a_rebinding_leaves_a_revision(store: AtlasStore) -> None:
    max_page = await store.create_node(title="Максим", kind="person")
    other = await store.create_node(title="Макс из спортзала", kind="person")
    await store.put_key("telegram", "user", "777001", other["slug"])
    assert await store.page_by_key("telegram", "user", "777001") == other["slug"]
    await store.put_key("telegram", "user", "777001", max_page["slug"])
    assert await store.page_by_key("telegram", "user", "777001") == max_page["slug"]
    assert (await store.list_revisions(other["slug"], include_sensitive=True))[0]["reason"].startswith("key telegram:user:777001 moved")
    assert await store.page_by_key("telegram", "user", "nobody") is None


async def test_dates_are_found_in_a_window_and_a_yearly_one_every_year(store: AtlasStore) -> None:
    mum = await store.create_node(title="Мама", kind="person")
    secret = await store.create_node(title="Врач", kind="event", sensitivity="sensitive")
    await store.put_date(mum["slug"], "1960-12-02", "день рождения мамы", yearly=True)
    await store.put_date(mum["slug"], "2026-12-01", "позвонить")
    await store.put_date(mum["slug"], "2026-12-01", "позвонить")
    await store.put_date(secret["slug"], "2026-12-01", "приём")
    found = await store.dates_between("2026-11-29", "2026-12-06", include_sensitive=False)
    assert [(d["on"], d["what"]) for d in found] == [("2026-12-01", "позвонить"), ("2026-12-02", "день рождения мамы")]
    across = await store.dates_between("2026-12-30", "2027-01-05", include_sensitive=True)
    assert across == []
    assert len(await store.dates_between("2026-11-29", "2026-12-06", include_sensitive=True)) == 3
    with pytest.raises(AtlasError):
        await store.put_date(mum["slug"], "завтра", "что-то")


async def test_the_watcher_maps_parent_role_settled_and_archive_from_the_file(store: AtlasStore) -> None:
    hub = await store.create_node(title="Работа", kind="project")
    page = await store.create_node(title="Отчёт", kind="thought", frontmatter={"settled": False, "doubt": {"confidence": 0.4}})
    path = wiki_path_for(store.vault_dir, page["slug"])
    text = path.read_text(encoding="utf-8")
    assert "settled: false" in text
    text = text.replace("kind: thought", f"kind: Meeting Notes\nparent: '[[{hub['slug']}]]'\narchived: '2026-11-20T10:00:00+00:00'\narchive_reason: done")
    path.write_text(text.replace("settled: false\n", ""), encoding="utf-8")
    await reconcile_vault(store)
    edited = await store.get_node(page["slug"], include_sensitive=True)
    assert edited is not None
    assert (edited["kind"], edited["parent_slug"], edited["archived_at"], edited["archive_reason"]) == (
        "meeting_notes", hub["slug"], "2026-11-20T10:00:00+00:00", "done")
    assert edited["settled"] is True and "doubt" not in edited["frontmatter"], "the operator's own edit settles the page"
    # A word the vocabulary cannot take stays in the file as written; the page is a thought in doubt.
    text = re.sub(r"(?m)^kind: .*$", "kind: Протокол встречи!", path.read_text(encoding="utf-8"))
    path.write_text(text, encoding="utf-8")
    await reconcile_vault(store)
    odd = await store.get_node(page["slug"], include_sensitive=True)
    assert odd is not None and odd["kind"] == "thought" and odd["settled"] is False and odd["frontmatter"]["doubt"]["kind"] == "Протокол встречи!"
    assert _file_header(store, page["slug"])["kind"] == "Протокол встречи!"


async def test_the_journal_and_the_runs_are_rows(store: AtlasStore) -> None:
    run = await store.run_start("night", "settle")
    entry = await store.journal_add({"run_id": run, "action": "merged", "summary": "одно лицо", "slugs": ["a", "b"], "undo": {"merge": "a"}})
    await store.run_finish(run, JobResult("done", "свёл 2 страницы"), {"calls": 1, "input_tokens": 900, "output_tokens": 100, "cost_usd": 0.0004})
    row = await store.db.fetchone("SELECT status, calls, cost_usd, summary FROM atlas_runs WHERE id = ?", (run,))
    assert tuple(row) == ("done", 1, 0.0004, "свёл 2 страницы")
    page = await store.journal(run_id=run)
    assert [(e["id"], e["slugs"], e["undo"]) for e in page["entries"]] == [(entry, ["a", "b"], {"merge": "a"})] and page["next"] is None


def test_the_vault_files_stay_flat(tmp_path: Path) -> None:
    assert wiki_path_for(tmp_path, "a-b").parent == tmp_path / "wiki"


async def test_the_operators_own_edit_settles_a_page_and_its_doubt_stays_in_the_history(store: AtlasStore) -> None:
    page = await store.create_node(title="Отпуск", kind="event", frontmatter={"settled": False, "doubt": {"question": "когда?"}})
    edited = await store.patch_node(page["slug"], body_md="В июле.", reason="уточнил", actor="operator")
    assert edited["settled"] is True and "doubt" not in edited["frontmatter"]
    history = await store.list_revisions(page["slug"], include_sensitive=True)
    assert history[0]["prev_frontmatter"]["frontmatter"]["doubt"] == {"question": "когда?"}
    # An agent's patch leaves the doubt where it is.
    other = await store.create_node(title="Поход", kind="event", frontmatter={"settled": False, "doubt": {"question": "куда?"}})
    assert (await store.patch_node(other["slug"], body_md="В горы.", reason="дописал", actor="agent"))["settled"] is False
