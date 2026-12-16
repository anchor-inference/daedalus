"""Every call in the usage ledger names the effort it asked for and the code that made it, and the
migration that adds the two columns keeps every earlier row."""

from __future__ import annotations

from pathlib import Path

from daedalus.host.git_branch import commit_of
from daedalus.providers.openai_compat import UsageRecord, requested_effort
from daedalus.stores.database import MIGRATIONS, Database, DataMigration, _usage_effort_and_version
from daedalus.stores.sqlite import SqliteUsageSink, code_version

BEFORE = next(index for index, migration in enumerate(MIGRATIONS) if isinstance(migration, DataMigration) and migration.step is _usage_effort_and_version)
"""The schema this migration upgrades from, found by what it does rather than by its number."""

COMMIT = "0123456789abcdef0123456789abcdef01234567"


async def test_migration_keeps_rows_and_runs_twice(tmp_path: Path) -> None:
    path = tmp_path / "state.sqlite"
    db = Database(path, local_env="container")
    await db.open()
    try:
        await db.execute("ALTER TABLE usage_events DROP COLUMN effort")
        await db.execute("ALTER TABLE usage_events DROP COLUMN code_version")
        for n in range(3):
            await db.execute("INSERT INTO usage_events(at, provider_id, model, purpose, input_tokens, output_tokens, raw)"
                             " VALUES ('2026-12-16', 'p', 'm', 'stream', ?, 1, '{}')", (n,))
        await db.execute("UPDATE schema_version SET version = ?", (BEFORE,))
    finally:
        await db.close()

    for _ in range(2):
        db = Database(path, local_env="container")
        await db.open()
        try:
            assert int((await db.fetchone("SELECT version FROM schema_version"))["version"]) == len(MIGRATIONS)
            rows = await db.fetchall("SELECT input_tokens, effort, code_version FROM usage_events ORDER BY input_tokens")
            assert [(r["input_tokens"], r["effort"], r["code_version"]) for r in rows] == [(0, "", ""), (1, "", ""), (2, "", "")]
            # A database wound back one step meets the columns it already has.
            await db.execute("UPDATE schema_version SET version = ?", (BEFORE,))
        finally:
            await db.close()


async def test_a_recorded_call_names_its_effort_and_code(db) -> None:
    sink = SqliteUsageSink(db)
    await sink.record(UsageRecord(provider_id="p", model="m", purpose="research.worker", raw={}, normalized={"input_tokens": 10},
                                  cost_usd=0.0, duration_ms=1, run_id=None, session_id=None, effort="high"))
    row = await db.fetchone("SELECT effort, code_version FROM usage_events")
    assert row["effort"] == "high" and row["code_version"] == code_version() != ""


def test_requested_effort_reads_the_body_options() -> None:
    assert requested_effort({"reasoning_effort": "low"}) == "low"
    assert requested_effort({"thinking_off": True, "reasoning_effort": "low"}) == "off"
    assert requested_effort({"enable_thinking": False}) == "off"
    assert requested_effort({}) == ""


def test_commit_is_read_through_a_worktree_and_packed_refs(tmp_path: Path) -> None:
    main = tmp_path / "main" / ".git"
    (main / "worktrees" / "side").mkdir(parents=True)
    (main / "packed-refs").write_text(f"# pack-refs with: peeled\n{COMMIT} refs/heads/side\n")
    side = tmp_path / "side"
    side.mkdir()
    (side / ".git").write_text(f"gitdir: {main / 'worktrees' / 'side'}\n")
    (main / "worktrees" / "side" / "HEAD").write_text("ref: refs/heads/side\n")
    (main / "worktrees" / "side" / "commondir").write_text("../..\n")
    assert commit_of(side) == COMMIT
    (main / "refs" / "heads").mkdir(parents=True)
    (main / "refs" / "heads" / "side").write_text(COMMIT.replace("0", "f") + "\n")
    assert commit_of(side) == COMMIT.replace("0", "f")
    assert commit_of(tmp_path / "nowhere") is None
