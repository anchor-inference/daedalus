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
            row = await db.fetchone("SELECT label, password_hash, policy, spent_usd, spent_weekly_pct FROM session_shares WHERE id = 'shr_1'")
            assert tuple(row) == ("", None, "{}", 0.0, 0.0)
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
