"""The outside shield: every read of the store made for a caller outside the mode carries ``OUTSIDE_SQL``, and an
ordinary chat's ``@atlas`` finds an ordinary page and never the profile, the maps, a sensitive or an archived page."""

from __future__ import annotations

import io
import re
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from protocore.contracts.tools import ToolContext

from daedalus.atlas.ingest import RuleCompiler
from daedalus.config import AtlasConfig, Settings
from daedalus.extensions.atlas import AtlasService
from daedalus.stores import atlas as store_module
from daedalus.stores.atlas import OUTSIDE_SQL, AtlasStore
from daedalus.stores.database import Database
from daedalus.tools import atlas as tools
from tests.unit.test_atlas_pipeline import pipeline

SOURCE = Path(store_module.__file__).read_text(encoding="utf-8")
SHIELDS = ("_OUT", "outside(", "_SENSITIVE_RAW_SQL")


def test_the_fragment_keeps_out_sensitive_pages_the_profile_the_maps_and_the_archive() -> None:
    assert "sensitivity != 'sensitive'" in OUTSIDE_SQL
    assert "role NOT IN ('profile', 'overview', 'filing')" in OUTSIDE_SQL
    assert "archived_at IS NULL" in OUTSIDE_SQL


def test_no_query_in_the_store_tests_sensitivity_alone() -> None:
    bare = [line.strip() for line in SOURCE.splitlines()
            if re.search(r"(?<![\w.])(\w+\.)?sensitivity != 'sensitive'", line) and not line.startswith("OUTSIDE_SQL")]
    assert bare == [], "a reader outside the mode must use OUTSIDE_SQL, not the bare sensitivity test"


def test_every_branch_on_include_sensitive_takes_the_shield() -> None:
    lines = SOURCE.splitlines()
    unshielded = []
    for index, line in enumerate(lines):
        if "include_sensitive else" in line or re.search(r"if not include_sensitive\b.*else", line):
            if not any(mark in line for mark in SHIELDS):
                unshielded.append(line.strip())
        elif line.strip() == "if not include_sensitive:":
            if not any(mark in lines[index + 1] for mark in SHIELDS):
                unshielded.append(f"{line.strip()} {lines[index + 1].strip()}")
    assert unshielded == []


@pytest.fixture
async def service(db: Database, settings: Settings) -> AtlasService:
    store = AtlasStore(db, settings.atlas_dir, index_interval=0.0)
    store.ensure_ready()
    return AtlasService(store, pipeline(store, RuleCompiler()), config=lambda: AtlasConfig(), watch=False)


def _chat(monkeypatch: pytest.MonkeyPatch, service: AtlasService) -> ToolContext:
    manager = SimpleNamespace(service_hooks={tools.HOOK: (lambda: service)})
    fake = SimpleNamespace(max_tool_output_chars=60_000, extra={"manager": manager})
    monkeypatch.setattr("daedalus.tools._common.services_for", lambda _: fake)
    monkeypatch.setattr(tools, "services_for", lambda _: fake)
    return ToolContext(tenant_id="operator", run_id="run", session_id="ordinary-chat", metadata={"tool_call_id": "call-1"})


async def _ask(context: ToolContext, **args: Any) -> Any:
    return await tools.atlas_ask().invoke(context, args)


async def test_atlas_ask_from_an_ordinary_chat_sees_only_what_may_leave_the_mode(service: AtlasService, monkeypatch: pytest.MonkeyPatch) -> None:
    store = service.store
    normal = await store.create_node(title="Плитка Калейдоскоп для кухни", kind="concept", body_md="Плитка выбрана: Калейдоскоп.")
    profile = await store.create_node(title="Калейдоскоп привычек", slug="you", kind="profile", role="profile", body_md="Плитка — моя слабость.")
    overview = await store.create_node(title="Обзор: плитка и Калейдоскоп", kind="overview", role="overview", body_md="Плитка, Калейдоскоп.")
    secret = await store.create_node(title="Плитка и Калейдоскоп: долг", kind="thought", body_md="Должен за плитку.", sensitivity="sensitive")
    old = await store.create_node(title="Старая плитка Калейдоскоп", kind="thought", body_md="Плитка, которую не взяли.")
    await store.archive_node(old["slug"], reason="передумал", actor="operator")
    # Days from now, not days of a calendar: a search shows the dates still ahead, and the fixed days
    # this was first written with passed, after which the test failed for a reason that was not its own.
    ahead = datetime.now(UTC).date() + timedelta(days=30)
    await store.put_date(normal["slug"], ahead.isoformat(), "привезут плитку")
    await store.put_date(secret["slug"], (ahead + timedelta(days=1)).isoformat(), "отдать долг")
    context = _chat(monkeypatch, service)

    found = await _ask(context, query="плитка Калейдоскоп")
    assert not found.is_error and f"[[{normal['slug']}]]" in found.content
    for hidden in (profile, overview, secret, old):
        assert f"[[{hidden['slug']}]]" not in found.content and hidden["body_md"] not in found.content
    assert "привезут плитку" in found.content and "отдать долг" not in found.content
    for hidden in (profile, overview, secret, old):
        assert (await _ask(context, slug=hidden["slug"])).is_error
    assert not (await _ask(context, slug=normal["slug"])).is_error

    # Inside the mode every one of them is found.
    inside = {n["slug"] for n in await service.search("плитка Калейдоскоп", include_sensitive=True, limit=10)}
    assert {normal["slug"], profile["slug"], overview["slug"], secret["slug"]} <= inside


async def test_the_export_without_the_box_leaves_out_the_profile_and_the_maps(service: AtlasService) -> None:
    store = service.store
    await store.create_node(title="Обычная", kind="thought")
    await store.create_node(title="О вас", slug="you", kind="profile", role="profile")
    await store.create_node(title="Как я раскладываю", kind="filing", role="filing")
    names = zipfile.ZipFile(io.BytesIO(await store.export_vault_zip(include_sensitive=False))).namelist()
    pages = {n for n in names if n.startswith("wiki/")}
    assert pages == {"wiki/обычная.md"}
