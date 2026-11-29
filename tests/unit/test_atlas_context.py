"""The Atlas assistant's context block: its sections and budgets, and the rule that it is told once and then
only what changed, again in full once the history lost it."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from daedalus.atlas.context import BUDGETS, FULL_OPEN, HARD_CAP_TOKENS, _cut, assistant_context, delta, tokens_of
from daedalus.atlas.ingest import RuleCompiler
from daedalus.atlas.model import ContextBlock
from daedalus.config import AtlasConfig, Settings
from daedalus.extensions import api_atlas_chat
from daedalus.extensions.atlas import AtlasService
from daedalus.stores.atlas import AtlasStore
from daedalus.stores.database import Database
from tests.unit.test_atlas_pipeline import pipeline

NOW = datetime(2026, 11, 29, 9, 0, tzinfo=UTC)


@pytest.fixture
async def service(db: Database, settings: Settings) -> AtlasService:
    store = AtlasStore(db, settings.atlas_dir, index_interval=0.0)
    store.ensure_ready()
    return AtlasService(store, pipeline(store, RuleCompiler()), config=lambda: AtlasConfig(), watch=False)


async def _seed(service: AtlasService) -> dict[str, Any]:
    store = service.store
    you = await store.create_node(title="О вас", slug="you", kind="profile", role="profile",
                                  body_md="Живу в Казани, работаю инженером.\n\n## Детали\n\nдлинное", sensitivity="private")
    await store.create_node(title="Пожелания", kind="wishes", role="profile", parent=you["slug"], body_md="- звонить маме раз в неделю")
    await store.create_node(title="Обзор", kind="overview", role="overview", body_md="Главное: квартира, работа, поездка в Японию.")
    await store.create_node(title="Как я раскладываю", kind="filing", role="filing", body_md="Люди — person, заголовок — полное имя.")
    mum = await store.create_node(title="Мама", kind="person", summary="мама")
    await store.put_date(mum["slug"], "1960-12-02", "день рождения мамы", yearly=True)
    await store.create_node(title="Ремонт кухни", kind="project", summary="плитка и мебель",
                            frontmatter={"thread": {"open": True, "what": "выбрать плитку", "since": "2026-11-01"}})
    (service.vault_dir / "schema.md").write_text("# Мои правила\nЛюди — kind person.\n", encoding="utf-8")
    return {"mum": mum}


async def test_every_section_is_there_within_its_budget(service: AtlasService) -> None:
    await _seed(service)
    block = await assistant_context(service, now=NOW)
    assert list(block.sections) == ["state", "overview", "filing", "schema", "profile", "agenda", "threads"]
    for name, body in block.sections.items():
        assert tokens_of(body) <= BUDGETS[name], name
    assert "Главное: квартира" in block.sections["overview"]
    assert "Люди — person" in block.sections["filing"] and "Kinds in use:" in block.sections["filing"]
    assert "Мои правила" in block.sections["schema"]
    profile = block.sections["profile"]
    assert "Живу в Казани" in profile and "длинное" not in profile and "звонить маме" in profile and "Мама" in profile and "Ремонт кухни" in profile
    assert "2026-12-02" in block.sections["agenda"] and "every year" in block.sections["agenda"]
    assert "выбрать плитку" in block.sections["threads"]


async def test_a_long_section_is_cut_from_its_own_bottom_and_the_whole_stays_under_the_cap(service: AtlasService) -> None:
    await _seed(service)
    (service.vault_dir / "schema.md").write_text("\n".join(f"Правило {i}: " + "слово " * 20 for i in range(400)), encoding="utf-8")
    block = await assistant_context(service, now=NOW)
    schema = block.sections["schema"]
    assert "Правило 0:" in schema and "Правило 399" not in schema and schema.endswith("WikiRead has the rest)")
    assert "2026-12-02" in block.sections["agenda"], "a long schema does not push the agenda out"
    assert sum(tokens_of(b) for b in block.sections.values()) <= HARD_CAP_TOKENS


def test_a_russian_section_is_cut_to_its_budget_by_the_cores_own_count() -> None:
    """Three characters a token let Cyrillic run past its budget (it is about two and a half): 300 tokens of
    Russian were 900 characters, about 360 tokens. The cut now counts each script at its own ratio."""
    russian = "\n".join(f"Строка {i}: заметка о ремонте кухни и плитке у Петровича" for i in range(200))
    cut = _cut(russian, 300)
    assert tokens_of(cut) <= 300 and cut.endswith("WikiRead has the rest)")
    assert len(cut) < 300 * 3, "fewer characters of Russian than of English fit the same tokens"
    english = "\n".join(f"Line {i}: a note about the kitchen tiles and the builder" for i in range(200))
    assert len(_cut(english, 300)) > len(cut)


def test_delta_tells_everything_once_then_only_what_moved() -> None:
    first = ContextBlock({"state": "3 pages", "agenda": "- 2026-12-02 мама"})
    text, told = delta({}, first)
    assert text.startswith(FULL_OPEN) and "<atlas-state>" in text and "<atlas-agenda>" in text
    assert delta(told, first) == ("", told)
    moved = ContextBlock({"state": "4 pages", "agenda": "- 2026-12-02 мама"})
    text, again = delta(told, moved)
    assert "changed since you were last told: state" in text and "4 pages" in text and "agenda" not in text and FULL_OPEN not in text
    text, _ = delta(again, ContextBlock({"state": "4 pages"}))
    assert text == "- Atlas changed since you were last told: agenda is now empty"


class _Sessions:
    def __init__(self) -> None:
        self.saved: list[dict[str, Any]] = []

    async def update_metadata(self, session_id: str, metadata: dict[str, Any]) -> None:
        self.saved.append(dict(metadata))


async def test_the_turn_carries_the_block_once_and_again_after_a_compaction(service: AtlasService, monkeypatch: pytest.MonkeyPatch) -> None:
    await _seed(service)
    history: list[Any] = []

    async def working(_state: Any) -> list[Any]:
        return history

    manager = SimpleNamespace(sessions=_Sessions(), _working_history=working, atlas_telegram=object(), db=service.store.db)
    app = SimpleNamespace(manager=manager, extensions={"atlas": service})
    office = api_atlas_chat.Archivist(app)  # type: ignore[arg-type]
    metadata: dict[str, Any] = {api_atlas_chat.ROLE_KEY: True}
    state = SimpleNamespace(metadata=metadata, session=SimpleNamespace(id="s1", metadata=metadata))

    first = await office.turn_notes(state)  # type: ignore[arg-type]
    assert first is not None and FULL_OPEN in first and "Мои правила" in first
    history.append(SimpleNamespace(content_blocks=[SimpleNamespace(text="question" + first)]))
    assert await office.turn_notes(state) == "", "nothing changed: the second turn carries nothing"  # type: ignore[arg-type]
    (service.vault_dir / "schema.md").write_text("# Мои правила\nНовое правило.\n", encoding="utf-8")
    changed = await office.turn_notes(state)  # type: ignore[arg-type]
    assert changed is not None and "Новое правило" in changed and FULL_OPEN not in changed and "<atlas-overview>" not in changed
    history.clear()  # a compaction summarised the message that carried the block
    again = await office.turn_notes(state)  # type: ignore[arg-type]
    assert again is not None and FULL_OPEN in again
    assert manager.sessions.saved[-1][api_atlas_chat.CONTEXT_KEY] == metadata[api_atlas_chat.CONTEXT_KEY]
