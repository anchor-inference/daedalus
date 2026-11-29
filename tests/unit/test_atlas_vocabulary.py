"""Kinds and relations as a vocabulary: normalised on every write, open to new words within caps, folded by review."""

from __future__ import annotations

import pytest

from daedalus.atlas.markdown import VALID_KINDS, VALID_RELATIONS
from daedalus.config import Settings
from daedalus.stores.atlas import WORD_CAPS, AtlasStore, VocabularyRefused
from daedalus.stores.database import Database


@pytest.fixture
def store(db: Database, settings: Settings) -> AtlasStore:
    store = AtlasStore(db, settings.atlas_dir, index_interval=0.0)
    store.ensure_ready()
    return store


async def test_the_seed_holds_the_built_in_words_with_labels_in_both_languages(store: AtlasStore) -> None:
    words = {(w["axis"], w["word"]): w for w in await store.vocabulary()}
    for kind in VALID_KINDS:
        assert words[("kind", kind)]["status"] == "seed" and words[("kind", kind)]["label_ru"] and words[("kind", kind)]["label_en"]
    for relation in VALID_RELATIONS:
        assert words[("relation", relation)]["inverse"]
    assert words[("relation", "part_of")]["inverse"] == "has_part"
    assert words[("relation", "probably_same")]["canonical"] is None


@pytest.mark.parametrize(("axis", "written", "word"), [
    ("kind", "Person", "person"), ("kind", "people", "person"), ("kind", "человек", "person"), ("kind", "idea", "thought"),
    ("kind", "URL", "link"), ("kind", "screenshot", "image"), ("kind", "PDF", "file"), ("kind", "meeting notes", "meeting_notes"),
    ("kind", "to-do", "to_do"), ("relation", "related", "mentions"), ("relation", "About", "mentions"), ("relation", "part-of", "part_of"),
])
async def test_a_word_is_normalised_to_its_canonical_form(store: AtlasStore, axis: str, written: str, word: str) -> None:
    assert await store.normalise_word(axis, written, actor="agent") == word  # type: ignore[arg-type]


async def test_a_new_word_is_taken_as_new_and_an_ill_formed_one_is_refused_with_the_nearest(store: AtlasStore) -> None:
    assert await store.normalise_word("kind", "recipe", actor="agent", label_ru="Рецепт", label_en="Recipe") == "recipe"
    recipe = next(w for w in await store.vocabulary("kind") if w["word"] == "recipe")
    assert (recipe["status"], recipe["label_ru"], recipe["created_by"]) == ("new", "Рецепт", "agent")
    with pytest.raises(VocabularyRefused, match="nearest: person"):
        await store.normalise_word("kind", "persn!", actor="agent")
    with pytest.raises(VocabularyRefused):
        await store.normalise_word("kind", "x", actor="agent")
    with pytest.raises(VocabularyRefused):
        await store.normalise_word("colour", "red", actor="agent")  # type: ignore[arg-type]


async def test_no_new_word_past_the_cap(store: AtlasStore) -> None:
    have = len([w for w in await store.vocabulary("relation") if w["canonical"] is None])
    for index in range(WORD_CAPS["relation"] - have):
        await store.normalise_word("relation", f"rel_{index:02d}", actor="agent")
    with pytest.raises(VocabularyRefused, match="past 30"):
        await store.normalise_word("relation", "one_more", actor="agent")
    assert await store.normalise_word("relation", "related", actor="agent") == "mentions", "a known word still passes"


async def test_counts_follow_the_pages_and_edges(store: AtlasStore) -> None:
    a = await store.create_node(title="Борщ", kind="recipe")
    b = await store.create_node(title="Бабушка", kind="person")
    await store.link_nodes(a["slug"], b["slug"], "related", "её рецепт")
    words = {(w["axis"], w["word"]): w["count"] for w in await store.vocabulary()}
    assert words[("kind", "recipe")] == 1 and words[("relation", "mentions")] == 1 and words[("relation", "related")] == 0


async def test_folding_a_word_into_another_relabels_its_pages_with_revisions(store: AtlasStore) -> None:
    page = await store.create_node(title="Пирог", kind="dish")
    await store.normalise_word("kind", "receipt", actor="agent")
    await store.put_word("kind", "recipe", label_ru="Рецепт", label_en="Recipe", actor="agent")
    folded = await store.put_word("kind", "dish", canonical="recipe", label_ru="", label_en="", actor="agent")
    assert folded["canonical"] == "recipe"
    node = await store.get_node(page["slug"], include_sensitive=True)
    assert node is not None and node["kind"] == "recipe"
    assert (await store.list_revisions(page["slug"], include_sensitive=True))[0]["reason"] == "kind dish folded into recipe"
    assert await store.normalise_word("kind", "dish", actor="agent") == "recipe"
    # A synonym of a word folded later follows it.
    await store.put_word("kind", "receipt", canonical="dish", label_ru="", label_en="", actor="agent")
    assert await store.normalise_word("kind", "receipt", actor="agent") == "recipe"
    with pytest.raises(VocabularyRefused):
        await store.put_word("kind", "recipe", canonical="recipe", label_ru="", label_en="", actor="agent")


async def test_folding_a_relation_moves_its_edges(store: AtlasStore) -> None:
    a = await store.create_node(title="A", kind="thought")
    b = await store.create_node(title="B", kind="thought")
    await store.link_nodes(a["slug"], b["slug"], "inspires", "одно навеяло другое")
    await store.put_word("relation", "inspires", canonical="inspired_by", label_ru="", label_en="", actor="agent")
    assert await store.edge_exists(a["slug"], b["slug"], "inspired_by") and not await store.edge_exists(a["slug"], b["slug"], "inspires")
