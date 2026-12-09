"""A database that already carries the vision model's effort column opens with every migration after it.

The vision effort column and the board's origin index, the task extras and the project approvals were
written at the same time on two lines of work, each appended where the list ended. An installation
upgraded with the vision effort first stands at that column's number; had the others kept the place
they were written in, the one written at that same number would have been taken as applied and never
run. So the column comes first, and this test opens a file left there and asks for what came after.
Each migration is found by what it makes, never by its number, since more are appended after these.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest

from daedalus.stores import database as database_module
from daedalus.stores.database import MIGRATIONS, PROJECT_APPROVAL_MIGRATION, Database


def _step(name: str) -> int:
    return next(i for i, step in enumerate(MIGRATIONS) if getattr(getattr(step, "step", None), "__name__", "") == name)


def _sql(fragment: str) -> int:
    return next(i for i, step in enumerate(MIGRATIONS) if isinstance(step, str) and fragment in step)


VISION_EFFORT = _step("_session_vision_effort")
ORIGIN_INDEX = _sql("board_tasks_by_origin")
TASK_EXTRAS = _step("_task_extras")
APPROVALS = next(i for i, step in enumerate(MIGRATIONS) if step is PROJECT_APPROVAL_MIGRATION)
ATLAS = next(i for i, step in enumerate(MIGRATIONS) if isinstance(step, tuple) and "atlas_nodes_fts" in step[0])
SERVICE_OWNER = next(i for i, step in enumerate(MIGRATIONS) if isinstance(step, tuple) and "owner_kind IN ('session', 'staff', 'service')" in step[0])


def test_the_vision_effort_column_comes_before_the_board_and_the_approvals() -> None:
    assert VISION_EFFORT < ORIGIN_INDEX < TASK_EXTRAS < APPROVALS


async def _schema(db: Database) -> list[tuple[str, str]]:
    return [(r["name"], r["sql"] or "") for r in await db.fetchall("SELECT name, sql FROM sqlite_master ORDER BY name")]


async def test_a_file_at_the_vision_effort_gets_the_board_and_the_approvals(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "state.sqlite"
    with monkeypatch.context() as patch:
        patch.setattr(database_module, "MIGRATIONS", MIGRATIONS[:VISION_EFFORT + 1])
        db = Database(path, local_env="container")
        await db.open()
        try:
            assert int((await db.fetchone("SELECT version FROM schema_version"))["version"]) == VISION_EFFORT + 1
            assert "vision_effort" in {r["name"] for r in await db.fetchall("PRAGMA table_info(live_control)")}
            assert not await db.fetchall("SELECT 1 FROM sqlite_master WHERE name IN ('board_tasks_by_origin', 'app_events_by_task', 'project_approval_rules')")
            await db.execute("INSERT INTO board_tasks(id, title, status, priority, created_at, updated_at) VALUES ('t1', 'kept', 'todo', 3, 't', 't')")
        finally:
            await db.close()

    db = Database(path, local_env="container")
    await db.open()
    try:
        assert int((await db.fetchone("SELECT version FROM schema_version"))["version"]) == len(MIGRATIONS)
        names = {r["name"] for r in await db.fetchall("SELECT name FROM sqlite_master")}
        # The events' index by task is made by one of these migrations and dropped by the history's,
        # which reads its own table instead; what stands at the end is the history table.
        assert {"board_tasks_by_origin", "board_task_history", "project_approval_rules"} <= names
        assert "app_events_by_task" not in names
        columns = {r["name"] for r in await db.fetchall("PRAGMA table_info(board_tasks)")}
        assert {"due_at", "assignee_operator"} <= columns
        assert [r["id"] for r in await db.fetchall("SELECT id FROM board_tasks")] == ["t1"]
        assert [r[0] for r in await db.fetchall("PRAGMA integrity_check")] == ["ok"]
        assert await db.fetchall("PRAGMA foreign_key_check") == []
        schema = await _schema(db)
    finally:
        await db.close()

    again = Database(path, local_env="container")  # a second start runs nothing and changes nothing
    await again.open()
    try:
        assert int((await again.fetchone("SELECT version FROM schema_version"))["version"]) == len(MIGRATIONS)
        assert await _schema(again) == schema
    finally:
        await again.close()


async def test_a_live_link_made_before_its_limits_keeps_working_with_none(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    limits = _step("_share_limits")
    path = tmp_path / "state.sqlite"
    with monkeypatch.context() as patch:
        patch.setattr(database_module, "MIGRATIONS", MIGRATIONS[:limits])
        db = Database(path, local_env="container")
        await db.open()
        try:
            # Rows of the link alone: the session it names is not what this migration is about.
            await db.execute("PRAGMA foreign_keys = OFF")
            await db.execute("INSERT INTO session_shares(id, session_id, token, created_at) VALUES ('shr_1', 's1', 'tok', 't')")
        finally:
            await db.close()
    for _ in range(2):  # the second start finds the columns there and adds nothing
        db = Database(path, local_env="container")
        await db.open()
        try:
            row = await db.fetchone("SELECT label, password_hash, policy, spent_usd, spent_weekly FROM session_shares WHERE id = 'shr_1'")
            assert tuple(row) == ("", None, "{}", 0.0, "{}")
            assert [r[0] for r in await db.fetchall("PRAGMA integrity_check")] == ["ok"]
        finally:
            await db.close()


async def test_the_atlas_migration_keeps_calendar_rows_and_allows_several_calendars_per_account(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "before-atlas.sqlite"
    all_migrations = MIGRATIONS
    monkeypatch.setattr(database_module, "MIGRATIONS", all_migrations[:ATLAS])

    pre_db = Database(db_path, local_env="container")
    await pre_db.open()
    await pre_db.execute(
        """
        INSERT INTO calendar_accounts(id, provider, name, credentials_json, remote_calendar_id, created_at)
        VALUES ('acc-google', 'google', 'Work', '{}', 'work-cal', '2026-01-01T00:00:00Z')
        """
    )
    await pre_db.execute(
        """
        INSERT INTO calendars(id, name, color, kind, account_id, created_at)
        VALUES ('cal-work', 'Work', '#34a853', 'google', 'acc-google', '2026-01-01T00:00:00Z')
        """
    )
    await pre_db.execute(
        """
        INSERT INTO calendar_events(id, account_id, calendar_id, title, start_at, end_at, updated_at)
        VALUES ('evt-1', 'acc-google', 'cal-work', 'Planning', '2026-02-01T10:00:00Z', '2026-02-01T11:00:00Z', '2026-01-01T00:00:00Z')
        """
    )
    await pre_db.execute(
        """
        INSERT INTO calendar_remote_instances(account_id, remote_id, event_id, original_start)
        VALUES ('acc-google', 'rem-1', 'evt-1', '2026-02-01T10:00:00Z')
        """
    )
    await pre_db.close()

    monkeypatch.setattr(database_module, "MIGRATIONS", all_migrations)
    migrated = Database(db_path, local_env="container")
    await migrated.open()
    assert (await migrated.fetchone("SELECT version FROM schema_version"))["version"] == len(all_migrations)
    assert [tuple(r) for r in await migrated.fetchall("PRAGMA integrity_check")] == [("ok",)]
    assert await migrated.fetchall("PRAGMA foreign_key_check") == []

    assert (await migrated.fetchone("SELECT COUNT(*) AS c FROM calendar_accounts"))["c"] == 1
    account_columns = {r["name"] for r in await migrated.fetchall("PRAGMA table_info(calendar_accounts)")}
    assert {"id", "provider", "name", "credentials_json", "remote_calendar_id", "cursor", "last_sync_at", "sync_error",
            "created_at", "failures", "next_sync_at", "status"} <= account_columns
    calendar_columns = {r["name"] for r in await migrated.fetchall("PRAGMA table_info(calendars)")}
    assert {"id", "name", "color", "kind", "account_id", "remote_calendar_id", "visible", "writable", "position",
            "default_reminders", "created_at"} <= calendar_columns
    account = await migrated.fetchone("SELECT * FROM calendar_accounts WHERE id = 'acc-google'")
    assert (account["provider"], account["remote_calendar_id"], account["status"]) == ("google", "work-cal", "ok")
    assert (await migrated.fetchone("SELECT remote_calendar_id FROM calendars WHERE id = 'cal-work'"))["remote_calendar_id"] == "work-cal"
    assert (await migrated.fetchone("SELECT COUNT(*) AS c FROM calendar_events"))["c"] == 1
    assert (await migrated.fetchone("SELECT COUNT(*) AS c FROM calendar_remote_instances"))["c"] == 1

    # Multiple calendars per google_session account and multiple local calendars (account_id=NULL) are allowed.
    await migrated.execute(
        """
        INSERT INTO calendar_accounts(id, provider, name, credentials_json, status, created_at)
        VALUES ('acc-gs', 'google_session', 'Browser Google', '{}', 'reauth_required', '2026-11-28T00:00:00Z')
        """
    )
    await migrated.execute(
        """
        INSERT INTO calendars(id, name, kind, account_id, remote_calendar_id, created_at)
        VALUES ('cal-gs-1', 'Primary', 'google_session', 'acc-gs', 'primary', '2026-11-28T00:00:00Z'),
               ('cal-gs-2', 'Family', 'google_session', 'acc-gs', 'family@group', '2026-11-28T00:00:00Z'),
               ('cal-local-2', 'Atlas Local', 'local', NULL, 'primary', '2026-11-28T00:00:00Z')
        """
    )
    with pytest.raises(sqlite3.IntegrityError):
        await migrated.execute(
            """
            INSERT INTO calendars(id, name, kind, account_id, remote_calendar_id, created_at)
            VALUES ('cal-gs-dup', 'Dup', 'google_session', 'acc-gs', 'primary', '2026-11-28T00:00:00Z')
            """
        )

    for table_name in (
        "atlas_raw_items",
        "atlas_clusters",
        "atlas_nodes",
        "atlas_nodes_fts",
        "atlas_embeddings",
        "atlas_edges",
        "atlas_drops",
        "atlas_revisions",
        "atlas_lint_issues",
        "atlas_reminders",
        "atlas_tg_sessions",
        "atlas_import_jobs",
    ):
        assert await migrated.fetchone("SELECT name FROM sqlite_master WHERE name = ?", (table_name,)) is not None

    await migrated.close()

    # Re-opening is idempotent.
    reopened = Database(db_path, local_env="container")
    await reopened.open()
    assert (await reopened.fetchone("SELECT version FROM schema_version"))["version"] == len(all_migrations)
    assert [tuple(r) for r in await reopened.fetchall("PRAGMA integrity_check")] == [("ok",)]
    assert await reopened.fetchall("PRAGMA foreign_key_check") == []
    await reopened.close()


def _shape(path: Path) -> dict[str, object]:
    """Everything about the two browser tables but their CHECKs: columns, indexes, triggers, keys."""
    connection = sqlite3.connect(path)
    try:
        shape: dict[str, object] = {}
        for table in ("browser_groups", "browser_profiles"):
            shape[f"{table} columns"] = [row[1:] for row in connection.execute(f"PRAGMA table_info({table})")]
            shape[f"{table} indexes"] = sorted((row[1], row[2], row[3]) for row in connection.execute(f"PRAGMA index_list({table})"))
            shape[f"{table} index sql"] = sorted(row[0] or "" for row in connection.execute("SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name=?", (table,)))
            shape[f"{table} triggers"] = sorted(row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name=?", (table,)))
            shape[f"{table} foreign keys"] = list(connection.execute(f"PRAGMA foreign_key_list({table})"))
        shape["referencing"] = sorted(
            (name, row[2]) for (name,) in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
            for row in connection.execute(f"PRAGMA foreign_key_list('{name}')") if row[2] in ("browser_groups", "browser_profiles")
        )
        return shape
    finally:
        connection.close()


async def test_a_live_link_s_wrong_passwords_are_counted_on_its_row_from_none(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tries = _step("_share_unlock_tries")
    assert tries > _step("_share_limits") and tries > SERVICE_OWNER
    path = tmp_path / "tries.sqlite"
    with monkeypatch.context() as patch:
        patch.setattr(database_module, "MIGRATIONS", MIGRATIONS[:tries])
        db = Database(path, local_env="container")
        await db.open()
        try:
            await db.execute("PRAGMA foreign_keys = OFF")
            await db.execute("INSERT INTO session_shares(id, session_id, token, created_at, policy) VALUES ('shr_1', 's1', 'tok', 't', '{\"budget_usd\": 5}')")
        finally:
            await db.close()
    for _ in range(2):  # the second start finds the columns there and adds nothing
        db = Database(path, local_env="container")
        await db.open()
        try:
            row = await db.fetchone("SELECT policy, unlock_failures, unlock_wait_until FROM session_shares WHERE id = 'shr_1'")
            assert tuple(row) == ('{"budget_usd": 5}', 0, None)
            assert [r[0] for r in await db.fetchall("PRAGMA integrity_check")] == ["ok"]
        finally:
            await db.close()


async def test_a_browser_may_belong_to_a_service_and_every_browser_row_survives(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert SERVICE_OWNER > ATLAS
    path = tmp_path / "browsers.sqlite"
    with monkeypatch.context() as patch:
        patch.setattr(database_module, "MIGRATIONS", MIGRATIONS[:SERVICE_OWNER])
        db = Database(path, local_env="container")
        await db.open()
        try:
            for n in range(40):
                env = ("container", "host", "user")[n % 3]
                scope = ("project", "session", "staff", "ephemeral")[n % 4]
                await db.execute(
                    "INSERT INTO browser_profiles(id, env, scope, project_id, session_id, staff_id, created_at, last_used_at) VALUES (?,?,?,?,?,?,?,?)",
                    (f"profile-{n}", env, scope, f"p{n}" if scope == "project" else None, f"s{n}", None, "2026-11-01T00:00:00Z", f"2026-11-{n % 28 + 1:02d}T00:00:00Z"),
                )
                await db.execute(
                    "INSERT INTO browser_groups(id, env, profile, browser_id, owner_kind, owner_id, project_id, session_id, staff_id, fresh, status, close_reason, control_owner,"
                    " control_reason, url, title, tabs, daemon_instance, created_by, created_at, last_activity_at, closed_at, needs_json, last_action_json)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (f"s-{n}", env, f"profile-{n}", f"b{n}", ("session", "staff")[n % 2], f"o{n}", None, f"s{n}", None, n % 2, ("open", "closed", "lost")[n % 3], "",
                     ("agent", "human", "paused")[n % 3], "", f"https://example.org/{n}", f"Страница {n}", n, "d1", "operator", "2026-11-01T00:00:00Z", "2026-11-02T00:00:00Z",
                     None, '{"login": {"site": "example.org"}}' if n % 5 == 0 else None, '{"action": "click"}'),
                )
            before = {table: await db.fetchall(f"SELECT * FROM {table} ORDER BY rowid") for table in ("browser_groups", "browser_profiles")}
            before = {table: [tuple(row) for row in rows] for table, rows in before.items()}
        finally:
            await db.close()
    shape_before = _shape(path)

    db = Database(path, local_env="container")
    await db.open()
    try:
        after = {table: [tuple(row) for row in await db.fetchall(f"SELECT * FROM {table} ORDER BY rowid")] for table in ("browser_groups", "browser_profiles")}
        assert after == before
        await db.execute("INSERT INTO browser_profiles(id, env, scope, created_at, last_used_at) VALUES ('service-google', 'container', 'service', 't', 't')")
        await db.execute(
            "INSERT INTO browser_groups(id, env, profile, owner_kind, owner_id, created_at, last_activity_at) VALUES ('v-google', 'container', 'service-google', 'service', 'google', 't', 't')"
        )
        assert [r[0] for r in await db.fetchall("PRAGMA integrity_check")] == ["ok"]
        assert await db.fetchall("PRAGMA foreign_key_check") == []
        with pytest.raises(sqlite3.IntegrityError):
            await db.execute("INSERT INTO browser_groups(id, env, profile, owner_kind, owner_id, created_at, last_activity_at) VALUES ('x', 'container', 'p', 'visitor', 'v', 't', 't')")
    finally:
        await db.close()
    assert _shape(path) == shape_before

    # Opening again runs nothing: the version says it is done.
    db = Database(path, local_env="container")
    await db.open()
    try:
        assert int((await db.fetchone("SELECT version FROM schema_version"))["version"]) == len(MIGRATIONS)
        assert len(await db.fetchall("SELECT * FROM browser_groups")) == 41
    finally:
        await db.close()


MEMORY = _step("_atlas_memory")
_ATLAS_REFERENCING = ("atlas_embeddings", "atlas_edges", "atlas_revisions", "atlas_lint_issues", "atlas_reminders")


def _atlas_shape(path: Path) -> dict[str, object]:
    """The indexes, triggers and foreign keys of every atlas table, by name and SQL."""
    connection = sqlite3.connect(path)
    try:
        return {
            "indexes": sorted(connection.execute(
                "SELECT name, tbl_name, coalesce(sql, '') FROM sqlite_master WHERE type = 'index' AND tbl_name LIKE 'atlas%'")),
            "triggers": sorted(connection.execute("SELECT name, coalesce(sql, '') FROM sqlite_master WHERE type = 'trigger' AND tbl_name LIKE 'atlas%'")),
            "references": sorted(
                (name, row[2], row[3], row[4], row[5], row[6]) for name in _ATLAS_REFERENCING
                for row in connection.execute(f"PRAGMA foreign_key_list('{name}')")),
        }
    finally:
        connection.close()


def _rows(path: Path, sql: str) -> list[tuple]:
    connection = sqlite3.connect(path)
    try:
        return list(connection.execute(sql))
    finally:
        connection.close()


_NODE_COLUMNS = ("id, slug, kind, title, summary, body_md, aliases_json, raw_refs_json, cluster_id, sensitivity, confidence, "
                 "version, file_hash, created_at, updated_at, deleted_at")


async def _vault_before_memory(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A vault as the import left it: pages in doubt, one archived from Hygiene, a "probably the same" pair,
    an imported message dated by its trace, a reminder with a date, the settle journal in the kv table."""
    with monkeypatch.context() as patch:
        patch.setattr(database_module, "MIGRATIONS", MIGRATIONS[:MEMORY])
        db = Database(path, local_env="container")
        await db.open()
        try:
            for i, (slug, frontmatter) in enumerate((
                ("max", '{"settled": false, "doubt": {"confidence": 0.6, "same_as": ["maksim"]}}'),
                ("maksim", '{"settled": false, "doubt": {"same_as": ["max"]}}'),
                ("old-note", '{"archived": "2026-11-20T10:00:00+00:00", "archive_reason": "empty"}'),
                ("plain", '{"color": "green"}'),
                ("flagged", '{"archived": true}'),
            )):
                await db.execute(
                    "INSERT INTO atlas_nodes(id, slug, kind, title, body_md, frontmatter_json, raw_refs_json, created_at, updated_at) "
                    "VALUES (?, ?, 'person', ?, 'Тело страницы', ?, ?, '2026-11-01T00:00:00+00:00', '2026-11-02T00:00:00+00:00')",
                    (f"n{i}", slug, slug.title(), frontmatter, '["raw/2026-07-01/a.txt"]' if slug == "plain" else "[]"))
                await db.execute("INSERT INTO atlas_nodes_fts(slug, title, aliases, summary, body_md) VALUES (?, ?, '', '', 'Тело страницы')",
                                 (slug, slug.title()))
            await db.execute("INSERT INTO atlas_raw_items(id, sha256, source_kind, path, created_at) "
                             "VALUES ('r1', 'h1', 'tg', 'raw/2026-07-01/a.txt', '2026-11-29T09:00:00+00:00'), "
                             "('r2', 'h2', 'drop', 'raw/2026-11-29/b.txt', '2026-11-29T09:30:00+00:00')")
            await db.execute("INSERT INTO atlas_drops(id, raw_id, trace_json, created_at, updated_at) "
                             "VALUES ('d1', 'r1', '[{\"at\": \"2025-07-01T07:11:21+00:00\", \"files\": [\"r1\"]}]', 't', 't')")
            await db.execute("INSERT INTO atlas_edges(id, from_slug, to_slug, relation, why, created_at) "
                             "VALUES ('e1', 'plain', 'max', 'mentions', 'names him', 't')")
            await db.execute("INSERT INTO atlas_embeddings(node_slug, model, dimension, vector, updated_at) VALUES ('plain', 'm', 2, x'00000000', 't')")
            await db.execute("INSERT INTO atlas_revisions(id, node_slug, version, actor, created_at) VALUES ('v1', 'plain', 1, 'agent', 't')")
            await db.execute("INSERT INTO atlas_lint_issues(id, kind, primary_slug, created_at) VALUES ('l1', 'orphan', 'plain', 't')")
            await db.execute("INSERT INTO atlas_reminders(id, node_slug, trigger_kind, trigger_value, created_at) "
                             "VALUES ('m1', 'plain', 'date', '2026-12-24', 't'), ('m2', 'plain', 'context', 'at the shop', 't')")
            await db.kv_set("atlas.journal", [{"id": "g1:merge", "at": "2026-11-28T03:00:00+00:00", "action": "merged", "into": "max",
                                               "pages": ["mx"], "confidence": 0.95, "why": "one person"}])
        finally:
            await db.close()


async def test_the_memory_migration_opens_kinds_and_relations_and_keeps_every_atlas_row(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "vault.sqlite"
    await _vault_before_memory(path, monkeypatch)
    before = _atlas_shape(path)
    kept = {
        "nodes": f"SELECT {_NODE_COLUMNS} FROM atlas_nodes ORDER BY id",
        "edges": "SELECT * FROM atlas_edges ORDER BY id",
        "fts": "SELECT slug, title, aliases, summary, body_md FROM atlas_nodes_fts ORDER BY slug",
        "embeddings": "SELECT * FROM atlas_embeddings",
        "revisions": "SELECT id, node_slug, version, diff_unified, prev_body_md, prev_title, prev_summary, prev_aliases_json, "
                     "prev_frontmatter_json, prev_sensitivity, actor, reason, raw_id, created_at FROM atlas_revisions",
        "lint": "SELECT * FROM atlas_lint_issues",
        "reminders": "SELECT * FROM atlas_reminders ORDER BY id",
        "raws": "SELECT id, sha256, source_kind, path, created_at FROM atlas_raw_items ORDER BY id",
        "drops": "SELECT * FROM atlas_drops",
    }
    rows_before = {name: _rows(path, sql) for name, sql in kept.items()}

    db = Database(path, local_env="container")
    await db.open()
    try:
        assert int((await db.fetchone("SELECT version FROM schema_version"))["version"]) == len(MIGRATIONS)
        assert [r[0] for r in await db.fetchall("PRAGMA integrity_check")] == ["ok"]
        assert await db.fetchall("PRAGMA foreign_key_check") == []
        nodes = {r["slug"]: r for r in await db.fetchall("SELECT * FROM atlas_nodes")}
        # A kind and a relation outside the old lists are taken now.
        await db.execute("UPDATE atlas_nodes SET kind = 'recipe' WHERE slug = 'plain'")
        await db.execute("INSERT INTO atlas_edges(id, from_slug, to_slug, relation, why, created_at) VALUES ('e9', 'plain', 'max', 'cooked_by', 'his', 't')")
        await db.execute("DELETE FROM atlas_edges WHERE id = 'e9'")
        await db.execute("UPDATE atlas_nodes SET kind = 'person' WHERE slug = 'plain'")
        same = [tuple(r) for r in await db.fetchall("SELECT from_slug, to_slug, relation FROM atlas_edges WHERE relation = 'probably_same'")]
        await db.execute("DELETE FROM atlas_edges WHERE relation = 'probably_same'")
        dates = [tuple(r) for r in await db.fetchall("SELECT node_slug, on_date, yearly FROM atlas_dates")]
        journal = [tuple(r) for r in await db.fetchall("SELECT id, action, summary, slugs_json FROM atlas_journal")]
        assert await db.kv_get("atlas.journal") is None
        occurred = {r["id"]: r["occurred_at"] for r in await db.fetchall("SELECT id, occurred_at FROM atlas_raw_items")}
        words = {(r["axis"], r["word"]): r["canonical"] for r in await db.fetchall("SELECT axis, word, canonical FROM atlas_vocabulary")}
    finally:
        await db.close()

    assert {name: _rows(path, sql) for name, sql in kept.items()} == rows_before
    # Every index of the old tables is back under its own name and SQL, and no trigger or reference changed.
    after = _atlas_shape(path)
    assert set(before["indexes"]) <= set(after["indexes"])
    assert {name for name, *_ in set(after["indexes"]) - set(before["indexes"])} == {
        "atlas_nodes_by_role", "atlas_nodes_by_parent", "atlas_nodes_by_period", "atlas_nodes_unsettled",
        "atlas_raw_items_by_occurred", "atlas_revisions_by_run", "sqlite_autoindex_atlas_vocabulary_1",
        "sqlite_autoindex_atlas_episode_items_1", "sqlite_autoindex_atlas_episode_items_2", "sqlite_autoindex_atlas_keys_1",
        "atlas_keys_by_node", "sqlite_autoindex_atlas_dates_1", "sqlite_autoindex_atlas_dates_2", "atlas_dates_by_day",
        "sqlite_autoindex_atlas_runs_1", "atlas_runs_by_start", "atlas_runs_by_job", "sqlite_autoindex_atlas_journal_1",
        "atlas_journal_by_at", "atlas_journal_by_run", "sqlite_autoindex_atlas_nudges_1", "atlas_nudges_by_status",
        "atlas_nudges_by_subject", "sqlite_autoindex_atlas_nudge_mutes_1",
        "sqlite_autoindex_atlas_dismissals_1", "atlas_dismissals_by_key", "sqlite_autoindex_atlas_tombstones_1",
        "sqlite_autoindex_atlas_removals_1", "atlas_removals_by_session", "sqlite_autoindex_atlas_strikes_1",
        "atlas_strikes_by_session",
    }
    assert after["triggers"] == before["triggers"]
    assert after["references"] == before["references"]

    # What the frontmatter carried for the host is in columns now, and only there.
    assert (nodes["max"]["settled"], nodes["plain"]["settled"]) == (0, 1)
    assert nodes["old-note"]["archived_at"] == "2026-11-20T10:00:00+00:00" and nodes["old-note"]["archive_reason"] == "empty"
    assert nodes["flagged"]["archived_at"] == nodes["flagged"]["updated_at"] and nodes["plain"]["archived_at"] is None
    assert nodes["max"]["frontmatter_json"] == '{"doubt":{"confidence":0.6}}'
    assert nodes["maksim"]["frontmatter_json"] == "{}" and nodes["old-note"]["frontmatter_json"] == "{}"
    assert nodes["plain"]["frontmatter_json"] == '{"color": "green"}'
    assert same == [("maksim", "max", "probably_same")]
    assert occurred == {"r1": "2025-07-01T07:11:21+00:00", "r2": "2026-11-29T09:30:00+00:00"}
    assert (nodes["plain"]["occurred_from"], nodes["plain"]["occurred_to"]) == ("2025-07-01T07:11:21+00:00",) * 2
    assert dates == [("plain", "2026-12-24", 0)]
    assert journal == [("g1:merge", "merged", "one person", '["mx","max"]')]
    assert words[("kind", "человек")] == "person" and words[("relation", "related")] == "mentions"
    assert words[("relation", "probably_same")] is None

    # A second start runs nothing and changes nothing.
    schema = _rows(path, "SELECT name, sql FROM sqlite_master ORDER BY name")
    content = {name: _rows(path, sql) for name, sql in {**kept, "all nodes": "SELECT * FROM atlas_nodes ORDER BY id"}.items()}
    again = Database(path, local_env="container")
    await again.open()
    await again.close()
    assert _rows(path, "SELECT name, sql FROM sqlite_master ORDER BY name") == schema
    assert {name: _rows(path, sql) for name, sql in {**kept, "all nodes": "SELECT * FROM atlas_nodes ORDER BY id"}.items()} == content


async def test_a_memory_migration_that_raises_leaves_the_vault_as_it_was_and_closes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "vault.sqlite"
    await _vault_before_memory(path, monkeypatch)
    schema = _rows(path, "SELECT name, sql FROM sqlite_master ORDER BY name")
    real = MIGRATIONS[MEMORY]

    async def breaks_after(conn: Any) -> None:
        await real.step(conn)  # type: ignore[union-attr]
        await conn.execute("SELECT no_such_function()")

    broken = database_module.DataMigration("SELECT 1;", breaks_after, foreign_keys_off=True)
    monkeypatch.setattr(database_module, "MIGRATIONS", [*MIGRATIONS[:MEMORY], broken])
    db = Database(path, local_env="container")
    with pytest.raises(sqlite3.OperationalError):
        await db.open()
    assert db._conn is None
    assert _rows(path, "SELECT name, sql FROM sqlite_master ORDER BY name") == schema
    assert _rows(path, "SELECT version FROM schema_version") == [(MEMORY,)]


async def test_the_memory_migration_run_again_over_itself_changes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Other tables' migration tests lower the version of a whole database and run every later migration again;
    this one must then neither fail nor lose a column's value (a rebuild repeated would copy from a table it
    already rebuilt)."""
    path = tmp_path / "vault.sqlite"
    await _vault_before_memory(path, monkeypatch)
    db = Database(path, local_env="container")
    await db.open()
    try:
        await db.execute("UPDATE atlas_nodes SET role = 'episode', parent_slug = 'max', occurred_from = '2025-01-01' WHERE slug = 'plain'")
        await db.execute("UPDATE schema_version SET version = ?", (MEMORY,))
    finally:
        await db.close()
    before = _rows(path, "SELECT * FROM atlas_nodes ORDER BY id")
    edges = _rows(path, "SELECT * FROM atlas_edges ORDER BY id")
    words = _rows(path, "SELECT * FROM atlas_vocabulary ORDER BY axis, word")
    schema = _rows(path, "SELECT name, sql FROM sqlite_master ORDER BY name")
    again = Database(path, local_env="container")
    await again.open()
    try:
        assert int((await again.fetchone("SELECT version FROM schema_version"))["version"]) == len(MIGRATIONS)
        assert [r[0] for r in await again.fetchall("PRAGMA integrity_check")] == ["ok"]
        assert await again.fetchall("PRAGMA foreign_key_check") == []
    finally:
        await again.close()
    assert _rows(path, "SELECT * FROM atlas_nodes ORDER BY id") == before
    assert _rows(path, "SELECT * FROM atlas_edges ORDER BY id") == edges
    assert _rows(path, "SELECT * FROM atlas_vocabulary ORDER BY axis, word") == words
    assert _rows(path, "SELECT name, sql FROM sqlite_master ORDER BY name") == schema
