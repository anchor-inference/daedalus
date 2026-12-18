"""SQLite connection and schema migrations."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
from collections import Counter
from collections.abc import Awaitable, Callable, Iterable, Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import aiosqlite

from daedalus import core_version
from daedalus.config import native_mode
from daedalus.host.checkpoints import SESSION_WORKSPACES_SQL, move_workspace_stores, session_workspace
from daedalus.memory.entries import (
    ENTRY_KEY,
    PEOPLE,
    RECENT_WORK,
    area_slug,
    migrated_scope,
    new_entry_id,
    now_text,
    slugify,
    target_for,
    topic_title,
)
from daedalus.memory.taxonomy import (
    CATEGORIES,
    corpus_vocabulary,
    guess_category,
    infer_topics,
    normalise_topics,
    sensitive_subjects,
)
from daedalus.stores.artifact_schema import COMMENTS_MIGRATION as ARTIFACT_COMMENTS_MIGRATION
from daedalus.stores.artifact_schema import MIGRATION as ARTIFACT_MIGRATION
from daedalus.stores.artifact_schema import SHARES_MIGRATION as ARTIFACT_SHARES_MIGRATION
from daedalus.stores.attempt_fault_schema import MIGRATION as ATTEMPT_FAULT_MIGRATION
from daedalus.stores.calendar_diagram_schema import migration as CALENDAR_DIAGRAM_MIGRATION
from daedalus.stores.canvas_migration import LINKS_SQL as CANVAS_LINKS_SQL
from daedalus.stores.canvas_migration import boards_to_canvases, canvases_to_designs
from daedalus.stores.capacity_schema import MIGRATION as CAPACITY_MIGRATION
from daedalus.stores.ci_schema import MIGRATION as CI_MIGRATION
from daedalus.stores.companion_schema import MIGRATION as COMPANION_MIGRATION
from daedalus.stores.comparison_funding_schema import MIGRATION as COMPARISON_FUNDING_MIGRATION
from daedalus.stores.comparison_schema import MIGRATION as COMPARISON_MIGRATION
from daedalus.stores.contract_change_schema import MIGRATION as CONTRACT_CHANGE_MIGRATION
from daedalus.stores.control_schema import MIGRATION as CONTROL_MIGRATION
from daedalus.stores.coordinator_handoff_schema import MIGRATION as COORDINATOR_HANDOFF_MIGRATION
from daedalus.stores.core_image_keys import move_image_keys
from daedalus.stores.core_reasoning_records import move_reasoning_records
from daedalus.stores.edit_board import SCHEMA as EDIT_BOARD_SCHEMA
from daedalus.stores.execution_schema import MIGRATION as EXECUTION_MIGRATION
from daedalus.stores.exploration_schema import MIGRATION as EXPLORATION_MIGRATION
from daedalus.stores.extension_schema import EXTENSION_SCHEMA
from daedalus.stores.goal_budget_schema import MIGRATION as GOAL_BUDGET_MIGRATION
from daedalus.stores.goal_criteria_schema import MIGRATION as GOAL_CRITERIA_MIGRATION
from daedalus.stores.grant_lineage_schema import MIGRATION as GRANT_LINEAGE_MIGRATION
from daedalus.stores.historical_budget_schema import MIGRATION as HISTORICAL_BUDGET_MIGRATION
from daedalus.stores.historical_context_schema import MIGRATION as HISTORICAL_CONTEXT_MIGRATION
from daedalus.stores.inference_budget_schema import MIGRATION as INFERENCE_BUDGET_MIGRATION
from daedalus.stores.issue_sync_schema import ISSUE_SYNC_MIGRATION
from daedalus.stores.knowledge_invalidation_schema import MIGRATION as KNOWLEDGE_INVALIDATION_MIGRATION
from daedalus.stores.lifecycle_ownership_schema import MIGRATION as LIFECYCLE_OWNERSHIP_MIGRATION
from daedalus.stores.lifecycle_schema import MIGRATION as LIFECYCLE_MIGRATION
from daedalus.stores.orchestrator_contract_schema import MIGRATION as ORCHESTRATOR_CONTRACT_MIGRATION
from daedalus.stores.phase_clock_schema import MIGRATION as PHASE_CLOCK_MIGRATION
from daedalus.stores.planning_schema import MIGRATION as PLANNING_MIGRATION
from daedalus.stores.project_approval_schema import MIGRATION as PROJECT_APPROVAL_MIGRATION
from daedalus.stores.provider_hold_schema import MIGRATION as PROVIDER_HOLD_MIGRATION
from daedalus.stores.receipt_request_schema import MIGRATION as RECEIPT_REQUEST_MIGRATION
from daedalus.stores.recurring_schema import MIGRATION as RECURRING_MIGRATION
from daedalus.stores.resource_disk_schema import MIGRATION as RESOURCE_DISK_MIGRATION
from daedalus.stores.resource_schema import MIGRATION as RESOURCE_MIGRATION
from daedalus.stores.result_anchor_schema import MIGRATION as RESULT_ANCHOR_MIGRATION
from daedalus.stores.retry_schema import MIGRATION as RETRY_MIGRATION
from daedalus.stores.runtime_entry_schema import MIGRATION as RUNTIME_ENTRY_MIGRATION
from daedalus.stores.runtime_handoff_schema import MIGRATION as RUNTIME_HANDOFF_MIGRATION
from daedalus.stores.runtime_observation_schema import MIGRATION as RUNTIME_OBSERVATION_MIGRATION
from daedalus.stores.runtime_schema import RUNTIME_SCHEMA
from daedalus.stores.schedule_file_pin_schema import MIGRATION as SCHEDULE_FILE_PIN_MIGRATION
from daedalus.stores.schedule_proposal_schema import MIGRATION as SCHEDULE_PROPOSAL_MIGRATION
from daedalus.stores.staff_context_schema import MIGRATION as STAFF_CONTEXT_SCHEMA
from daedalus.stores.staff_report_schema import MIGRATION as STAFF_REPORT_MIGRATION
from daedalus.stores.task_history import SQL as TASK_HISTORY_SQL
from daedalus.stores.task_history import backfill as backfill_task_history
from daedalus.stores.update_drain_schema import MIGRATION as UPDATE_DRAIN_MIGRATION
from daedalus.stores.watch_authority_schema import MIGRATION as WATCH_AUTHORITY_MIGRATION
from daedalus.stores.watch_delivery_schema import WATCH_DELIVERY_MIGRATION
from daedalus.stores.workflow_scope_schema import MIGRATION as WORKFLOW_SCOPE_MIGRATION
from daedalus.stores.workspace_archive_schema import MIGRATION as WORKSPACE_ARCHIVE_MIGRATION
from daedalus.stores.writer_containment_schema import MIGRATION as WRITER_CONTAINMENT_MIGRATION

logger = logging.getLogger(__name__)



@dataclass(frozen=True)
class DataMigration:
    """SQL followed by a Python step on the same transaction, for a change SQL cannot say.

    The step reads and rewrites rows (a scene's JSON, a summary computed from two of them) with the
    open connection; it must not commit, and whatever it raises rolls the whole migration back with
    the schema change before it, so a half-repaired database never carries the new version."""

    sql: str
    step: Callable[[aiosqlite.Connection], Awaitable[None]]
    foreign_keys_off: bool = False
    """Run with foreign keys off, for a step that rebuilds a table other tables reference. The pragma is a
    no-op inside a transaction, so it is set before the migration's BEGIN and set back after it."""


Migration = str | Callable[["Database"], "str | DataMigration"] | tuple[str, bool] | DataMigration
"""A migration is its SQL, or a function that writes the SQL (or a :class:`DataMigration`) from what
the opening database knows (the managed workspaces folder, the environment it runs in). A callable
keeps a migration that needs such a value in its numbered place instead of being special-cased by
its index."""

MIGRATIONS: list[Migration] = [
    # 1 — core stores
    """
    CREATE TABLE sessions (
        id TEXT PRIMARY KEY,
        tenant_id TEXT NOT NULL,
        title TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        last_message_at TEXT NOT NULL,
        metadata TEXT NOT NULL DEFAULT '{}'
    );
    CREATE TABLE session_messages (
        seq INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id TEXT NOT NULL,
        tenant_id TEXT NOT NULL,
        message TEXT NOT NULL
    );
    CREATE INDEX session_messages_by_session ON session_messages(session_id, seq);
    CREATE TABLE runs (
        id TEXT PRIMARY KEY,
        tenant_id TEXT NOT NULL,
        session_id TEXT NOT NULL,
        status TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        detail_blob_ref TEXT
    );
    CREATE INDEX runs_by_session ON runs(session_id, created_at);
    CREATE TABLE events (
        seq INTEGER PRIMARY KEY AUTOINCREMENT,
        id TEXT NOT NULL,
        run_id TEXT NOT NULL,
        tenant_id TEXT NOT NULL,
        name TEXT NOT NULL,
        payload TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    CREATE INDEX events_by_run ON events(run_id, seq);
    CREATE TABLE snapshots (
        run_id TEXT PRIMARY KEY,
        tenant_id TEXT NOT NULL,
        session_id TEXT NOT NULL,
        state TEXT NOT NULL,
        snapshot TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE TABLE live_control (
        session_id TEXT PRIMARY KEY,
        steer_queue TEXT NOT NULL DEFAULT '[]',
        follow_up_queue TEXT NOT NULL DEFAULT '[]',
        model_name TEXT,
        thinking_enabled INTEGER,
        reasoning_effort TEXT,
        updated_at TEXT NOT NULL
    );
    CREATE TABLE usage_events (
        seq INTEGER PRIMARY KEY AUTOINCREMENT,
        at TEXT NOT NULL,
        provider_id TEXT NOT NULL,
        model TEXT NOT NULL,
        purpose TEXT NOT NULL,
        run_id TEXT,
        session_id TEXT,
        input_tokens INTEGER NOT NULL DEFAULT 0,
        output_tokens INTEGER NOT NULL DEFAULT 0,
        cache_read_tokens INTEGER NOT NULL DEFAULT 0,
        reasoning_tokens INTEGER NOT NULL DEFAULT 0,
        cost_usd REAL,
        duration_ms INTEGER NOT NULL DEFAULT 0,
        raw TEXT NOT NULL
    );
    CREATE INDEX usage_events_by_at ON usage_events(at);
    CREATE INDEX usage_events_by_session ON usage_events(session_id);
    CREATE TABLE memory_records (
        tenant_id TEXT NOT NULL,
        id TEXT NOT NULL,
        record TEXT NOT NULL,
        PRIMARY KEY (tenant_id, id)
    );
    CREATE TABLE workspace_units (
        key TEXT PRIMARY KEY,
        unit TEXT NOT NULL
    );
    CREATE TABLE kv (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );
    """,
    # 2 — chat bindings, approvals, schedules
    """
    CREATE TABLE topics (
        chat_id INTEGER NOT NULL,
        thread_id INTEGER NOT NULL,
        session_id TEXT NOT NULL UNIQUE,
        title TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        closed_at TEXT,
        PRIMARY KEY (chat_id, thread_id)
    );
    CREATE TABLE pending_questions (
        session_id TEXT PRIMARY KEY,
        run_id TEXT NOT NULL,
        tool_call_id TEXT NOT NULL,
        kind TEXT NOT NULL,
        payload TEXT NOT NULL,
        chat_id INTEGER,
        thread_id INTEGER,
        message_id INTEGER,
        answers TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL
    );
    CREATE TABLE change_proposals (
        id TEXT PRIMARY KEY,
        repo TEXT NOT NULL,
        branch TEXT NOT NULL,
        pr_number INTEGER,
        pr_url TEXT,
        title TEXT NOT NULL,
        summary TEXT NOT NULL,
        session_id TEXT,
        status TEXT NOT NULL,
        reason TEXT,
        created_at TEXT NOT NULL,
        decided_at TEXT,
        message_id INTEGER
    );
    CREATE TABLE schedules (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        cron TEXT,
        run_at TEXT,
        prompt TEXT NOT NULL,
        files TEXT NOT NULL DEFAULT '[]',
        model TEXT,
        recurring INTEGER NOT NULL DEFAULT 0,
        enabled INTEGER NOT NULL DEFAULT 1,
        workspace TEXT NOT NULL,
        last_summary TEXT,
        last_run_at TEXT,
        next_run_at TEXT,
        topic_thread_id INTEGER,
        created_by_session TEXT,
        created_at TEXT NOT NULL
    );
    CREATE TABLE balance_alerts (
        threshold TEXT PRIMARY KEY,
        fired_at TEXT
    );
    """,
    # transcript: everything the operator and the agent ever exchanged, for display.
    # session_messages is the model's working history and shrinks under compaction.
    """
    CREATE TABLE transcript (
        seq INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id TEXT NOT NULL,
        key TEXT NOT NULL,
        message TEXT NOT NULL,
        UNIQUE (session_id, key)
    );
    CREATE INDEX transcript_session ON transcript(session_id, seq);
    ALTER TABLE live_control ADD COLUMN provider TEXT;
    """,
    # per-session model preset
    """
    ALTER TABLE live_control ADD COLUMN preset TEXT;
    """,
    # full-text index over the transcript: what the agent searches when older turns were compacted away
    """
    CREATE VIRTUAL TABLE transcript_fts USING fts5(
        session_id UNINDEXED, seq UNINDEXED, role UNINDEXED, text, tokenize = 'unicode61 remove_diacritics 2'
    );
    """,
    # inbox: what happened while the operator was away; schedule kinds, failure accounting; lazy reminders
    """
    CREATE TABLE inbox (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        at TEXT NOT NULL,
        kind TEXT NOT NULL,
        severity TEXT NOT NULL DEFAULT 'info',
        title TEXT NOT NULL,
        body TEXT NOT NULL DEFAULT '',
        session_id TEXT,
        run_id TEXT,
        read INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX inbox_unread ON inbox(read, at);
    ALTER TABLE schedules ADD COLUMN kind TEXT NOT NULL DEFAULT 'agent';
    ALTER TABLE schedules ADD COLUMN target_session TEXT;
    ALTER TABLE schedules ADD COLUMN failure_count INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE schedules ADD COLUMN last_error TEXT;
    CREATE TABLE lazy_notes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        schedule_id TEXT,
        session_id TEXT NOT NULL,
        text TEXT NOT NULL,
        fired_at TEXT NOT NULL,
        delivered_at TEXT,
        promoted_at TEXT
    );
    """,
    # delivery ledger: a final answer that was generated but never confirmed sent is the one thing a restart can lose
    """
    CREATE TABLE deliveries (
        run_id TEXT PRIMARY KEY,
        session_id TEXT NOT NULL,
        text TEXT NOT NULL,
        status TEXT NOT NULL,
        attempts INTEGER NOT NULL DEFAULT 0,
        error TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    """,
    # schedules remember their in-flight run across restarts; lazy notes count promotion attempts
    """
    ALTER TABLE schedules ADD COLUMN active_session_id TEXT;
    ALTER TABLE schedules ADD COLUMN active_run_id TEXT;
    ALTER TABLE lazy_notes ADD COLUMN promote_attempts INTEGER NOT NULL DEFAULT 0;
    """,
    # workspace checkpoints, verification receipts, learning records
    """
    CREATE TABLE checkpoints (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id TEXT NOT NULL,
        seq INTEGER,
        run_id TEXT,
        kind TEXT NOT NULL,
        sha TEXT NOT NULL,
        at TEXT NOT NULL
    );
    CREATE INDEX checkpoints_session ON checkpoints(session_id, seq);
    CREATE TABLE verifications (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id TEXT NOT NULL,
        run_id TEXT,
        criterion TEXT NOT NULL,
        command TEXT NOT NULL,
        cwd TEXT,
        exit_code INTEGER NOT NULL,
        passed INTEGER NOT NULL,
        output_digest TEXT NOT NULL,
        output_head TEXT,
        duration_ms INTEGER,
        at TEXT NOT NULL
    );
    CREATE INDEX verifications_session ON verifications(session_id, at);
    CREATE TABLE learning_records (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id TEXT NOT NULL,
        run_id TEXT NOT NULL,
        at TEXT NOT NULL,
        ask TEXT,
        outcome TEXT NOT NULL,
        headline TEXT,
        tools TEXT NOT NULL DEFAULT '{}',
        failures TEXT NOT NULL DEFAULT '[]',
        iterations INTEGER,
        cost_usd REAL,
        duration_s REAL
    );
    """,
    # inbound events: webhook dedupe, standing intents
    """
    CREATE TABLE webhook_deliveries (
        provider TEXT NOT NULL,
        delivery_id TEXT NOT NULL,
        at TEXT NOT NULL,
        PRIMARY KEY (provider, delivery_id)
    );
    CREATE TABLE intents (
        id TEXT PRIMARY KEY,
        pattern TEXT NOT NULL,
        action TEXT NOT NULL,
        session_id TEXT,
        enabled INTEGER NOT NULL DEFAULT 1,
        cooldown_minutes INTEGER NOT NULL DEFAULT 60,
        max_fires INTEGER NOT NULL DEFAULT 20,
        fired_count INTEGER NOT NULL DEFAULT 0,
        last_fired_at TEXT,
        expires_at TEXT,
        created_by_session TEXT,
        created_at TEXT NOT NULL
    );
    """,
    # task board
    """
    CREATE TABLE board_tasks (
        id TEXT PRIMARY KEY,
        title TEXT NOT NULL,
        status TEXT NOT NULL,
        priority INTEGER NOT NULL DEFAULT 3,
        acceptance TEXT NOT NULL DEFAULT '',
        checklist TEXT NOT NULL DEFAULT '[]',
        depends_on TEXT NOT NULL DEFAULT '[]',
        session_id TEXT,
        run_id TEXT,
        notes TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        heartbeat_at TEXT
    );
    """,
    # 12 — a receipt says whether the check ran confined
    """
    ALTER TABLE verifications ADD COLUMN sandboxed INTEGER NOT NULL DEFAULT 0;
    """,
    # 13 — a scheduled task can run inside the session that created it
    """
    ALTER TABLE schedules ADD COLUMN run_in TEXT NOT NULL DEFAULT 'new';
    """,
    # 14 — a receipt names the shared dependencies its observation rests on
    """
    ALTER TABLE verifications ADD COLUMN dependencies TEXT NOT NULL DEFAULT '';
    """,
    # 15 — a loop: the standing task a session is woken up for, on an interval or when it says so
    """
    CREATE TABLE loops (
        session_id TEXT PRIMARY KEY,
        instruction TEXT NOT NULL,
        mode TEXT NOT NULL DEFAULT 'interval',
        interval_seconds INTEGER,
        max_runs INTEGER,
        status TEXT NOT NULL DEFAULT 'active',
        next_run_at TEXT,
        last_run_at TEXT,
        run_count INTEGER NOT NULL DEFAULT 0,
        last_reason TEXT,
        stop_reason TEXT,
        pause_note TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    """,
    # 16 — a service: a long-running process a session started and the operator can reach
    """
    CREATE TABLE services (
        session_id TEXT NOT NULL,
        name TEXT NOT NULL,
        command TEXT NOT NULL,
        cwd TEXT NOT NULL,
        port INTEGER,
        pid INTEGER,
        status TEXT NOT NULL DEFAULT 'running',
        restart INTEGER NOT NULL DEFAULT 1,
        log_path TEXT NOT NULL,
        note TEXT,
        started_at TEXT NOT NULL,
        stopped_at TEXT,
        PRIMARY KEY (session_id, name)
    );
    CREATE INDEX services_port ON services(port);
    """,
    # 17 — a service can be shared through the bot's public address: to anyone, or to whoever holds its key
    """
    ALTER TABLE services ADD COLUMN share_mode TEXT NOT NULL DEFAULT 'local';
    ALTER TABLE services ADD COLUMN share_slug TEXT;
    ALTER TABLE services ADD COLUMN share_key TEXT;
    CREATE INDEX services_share_slug ON services(share_slug);
    """,
    # 18 — one row per tool call (the waterfall of a run) and one per network host a call reached
    """
    CREATE TABLE tool_calls (
        seq INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id TEXT NOT NULL,
        run_id TEXT,
        tool_call_id TEXT NOT NULL,
        name TEXT NOT NULL,
        at TEXT NOT NULL,
        duration_ms INTEGER NOT NULL,
        ok INTEGER NOT NULL DEFAULT 1
    );
    CREATE INDEX tool_calls_by_session ON tool_calls(session_id);
    CREATE INDEX tool_calls_by_run ON tool_calls(run_id);
    CREATE TABLE egress_log (
        seq INTEGER PRIMARY KEY AUTOINCREMENT,
        at TEXT NOT NULL,
        session_id TEXT NOT NULL,
        run_id TEXT,
        tool TEXT NOT NULL,
        host TEXT NOT NULL,
        action TEXT NOT NULL
    );
    CREATE INDEX egress_log_by_session ON egress_log(session_id);
    CREATE INDEX usage_events_by_run ON usage_events(run_id);
    """,
    # 19 — a task remembers the session that created it: the plan file of a workspace lists its own tasks whoever holds them
    """
    ALTER TABLE board_tasks ADD COLUMN origin_session_id TEXT;
    UPDATE board_tasks SET origin_session_id = session_id WHERE origin_session_id IS NULL;
    """,
    # 20 — a receipt says which tree it ran against and whether it ran any tests: a green run that
    # executed nothing is not evidence, and a reviewer can see the commit the check belongs to
    """
    ALTER TABLE verifications ADD COLUMN tree TEXT NOT NULL DEFAULT '';
    ALTER TABLE verifications ADD COLUMN tests_run INTEGER;
    ALTER TABLE verifications ADD COLUMN tests_skipped INTEGER;
    """,
    # 21 — a receipt carries the content of the files it ran against, so "the check covered these
    # bytes" is a comparison of bytes rather than of clock readings, which a formatter or a rebase
    # moves without changing anything. The digest is taken in the checkout the command ran in.
    """
    ALTER TABLE verifications ADD COLUMN file_digests TEXT NOT NULL DEFAULT '';
    """,
    # 22 — the two ways into the app that need no Telegram: a one-time pairing link, and the
    # browser's own passkey. Codes are stored hashed, so the database never holds a usable link.
    """
    CREATE TABLE pairing_codes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        code_hash TEXT NOT NULL UNIQUE,
        note TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        used_at TEXT
    );
    CREATE TABLE passkeys (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        credential_id TEXT NOT NULL UNIQUE,
        public_key TEXT NOT NULL,
        sign_count INTEGER NOT NULL DEFAULT 0,
        transports TEXT NOT NULL DEFAULT '[]',
        name TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        last_used_at TEXT
    );
    """,
    # 23 — the shape the app draws for a row, stored beside the row. Deriving it cost about a
    # millisecond a message, almost all of it secret redaction, and it was derived again for
    # every one of the six hundred turns of every session open. view_key names the code and the
    # redactor that produced the copy, so a row is recomputed when either has moved on.
    """
    ALTER TABLE transcript ADD COLUMN view TEXT;
    ALTER TABLE transcript ADD COLUMN view_key TEXT NOT NULL DEFAULT '';
    """,
    # 24 — the working history is written the way it changes: a round appends its new rows, and
    # only a rewrite of the sequence (a compaction, a revert, a clear) starts a generation, which
    # is written whole and replaces the one before it. Every round used to delete and re-insert
    # the lot. ``key`` is the message identity the append compares against, so it can see whether
    # what it was handed continues what is stored or replaces it.
    """
    ALTER TABLE session_messages ADD COLUMN gen INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE session_messages ADD COLUMN key TEXT NOT NULL DEFAULT '';
    CREATE INDEX session_messages_by_gen ON session_messages(session_id, gen, seq);
    """,
    # 25 — the full-text index stops keeping its own copy of every message. A plain fts5 table
    # stores the indexed text verbatim in a shadow table, which here was a second copy of the
    # transcript: a third of the whole database, duplicating text the transcript already holds.
    # Contentless, the index holds only the index; the row it points at is the transcript row,
    # which is where the text for a snippet comes from now. Dropping the kv watermark is what
    # makes the store rebuild the index from the transcript on the next start.
    """
    DROP TABLE transcript_fts;
    CREATE VIRTUAL TABLE transcript_fts USING fts5(
        text, content = '', contentless_delete = 1, tokenize = 'unicode61 remove_diacritics 2'
    );
    DELETE FROM kv WHERE key = 'transcript_fts_watermark';
    """,
    # 26 — projects: a folder the operator adds, shared by every session that works in it. A
    # session without one keeps the per-session directory under the workspaces root, which is why
    # the column is nullable and nothing backfills it: existing sessions are project-less and stay
    # exactly as they were. ``root`` is the absolute path as the operator gave it; in a container
    # it may name a directory that is not mounted yet, which is a state the API reports rather than
    # a row it refuses to keep.
    """
    CREATE TABLE projects (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        root TEXT NOT NULL,
        created_at TEXT NOT NULL,
        settings TEXT NOT NULL DEFAULT '{}'
    );
    ALTER TABLE sessions ADD COLUMN project_id TEXT;
    CREATE INDEX sessions_by_project ON sessions(project_id);
    """,
    # what retention took away, per session, so the app can say so instead of offering an undo
    # that would restore nothing
    """
    CREATE TABLE checkpoint_retention (
        session_id TEXT PRIMARY KEY,
        removed_before TEXT NOT NULL,
        removed INTEGER NOT NULL,
        at TEXT NOT NULL
    );
    """,
    # the installation's own projects are one per kind, and the database is what says so. The flag
    # lived only inside the ``settings`` JSON, where no constraint can reach it, and the code that
    # kept it unique read the table and then inserted — with two awaits in between. Two delegations
    # asked for at once therefore made two "Voice" folders, and a system project cannot be deleted,
    # so the installation could not be tidied up from the app at all. The column carries the flag
    # out of the JSON so a partial unique index can hold it; the rows before it are merged onto the
    # oldest of each kind and the sessions of the others are re-pointed at it, which is where their
    # agents were meant to be listed all along.
    """
    ALTER TABLE projects ADD COLUMN system TEXT NOT NULL DEFAULT '';
    UPDATE projects SET system = COALESCE(json_extract(settings, '$.system'), '')
    WHERE json_valid(settings);
    UPDATE sessions SET project_id = (
        SELECT k.id FROM projects k
        WHERE k.system = (SELECT d.system FROM projects d WHERE d.id = sessions.project_id)
        ORDER BY k.created_at, k.rowid LIMIT 1
    )
    WHERE project_id IN (SELECT id FROM projects WHERE system != '');
    DELETE FROM projects WHERE system != '' AND id NOT IN (
        SELECT (SELECT k.id FROM projects k WHERE k.system = p.system ORDER BY k.created_at, k.rowid LIMIT 1)
        FROM projects p WHERE p.system != ''
    );
    CREATE UNIQUE INDEX projects_system ON projects(system) WHERE system != '';
    """,
]


def _project_unification(db: Database) -> str:
    """Build the migration that turns every existing working directory into a project."""
    base = _sql_text(str(Path(os.path.normpath(db.workspaces_dir.expanduser()))))
    return f"""
    UPDATE sessions SET metadata = CASE WHEN json_valid(metadata)
        THEN CASE WHEN json_type(metadata) = 'object' THEN metadata ELSE '{{}}' END
        ELSE '{{}}' END;


    INSERT INTO projects(id, name, root, created_at, settings, system)
    SELECT 'project-' || substr(min(id), 1, 12), 'Voice',
           (SELECT CASE
              WHEN json_valid(v.metadata) AND json_type(v.metadata, '$.workspace') = 'text'
                AND trim(json_extract(v.metadata, '$.workspace')) != ''
              THEN rtrim(json_extract(v.metadata, '$.workspace'), '/')
              ELSE '{base}/' || v.id
            END
            FROM sessions v
            WHERE v.project_id IS NULL AND json_valid(v.metadata) AND json_extract(v.metadata, '$.voice') = 1
            ORDER BY v.created_at, v.id LIMIT 1),
           min(created_at),
           '{{"snapshots":false,"system":"voice"}}', 'voice'
    FROM sessions
    WHERE project_id IS NULL AND json_valid(metadata) AND json_extract(metadata, '$.voice') = 1
    HAVING count(*) > 0 AND NOT EXISTS (SELECT 1 FROM projects WHERE system = 'voice');

    CREATE TEMP TABLE duplicate_projects AS
    SELECT p.id, (SELECT k.id FROM projects k WHERE k.root = p.root
                  ORDER BY (k.system != '') DESC, k.created_at, k.rowid LIMIT 1) AS keeper
    FROM projects p;
    UPDATE sessions SET project_id = (SELECT keeper FROM duplicate_projects WHERE id = sessions.project_id)
    WHERE project_id IN (SELECT id FROM duplicate_projects WHERE id != keeper);
    DELETE FROM projects WHERE id IN (SELECT id FROM duplicate_projects WHERE id != keeper);
    DROP TABLE duplicate_projects;

    CREATE TEMP TABLE session_directories AS
    SELECT s.id,
           CASE
             WHEN p.id IS NOT NULL AND NOT COALESCE((
               COALESCE(json_extract(s.metadata, '$.own_workspace'), 0)
               AND json_type(s.metadata, '$.workspace') = 'text'
               AND trim(json_extract(s.metadata, '$.workspace')) != ''
             ), 0) THEN p.root
             WHEN json_valid(s.metadata) AND json_type(s.metadata, '$.workspace') = 'text'
               AND trim(json_extract(s.metadata, '$.workspace')) != ''
             THEN rtrim(json_extract(s.metadata, '$.workspace'), '/')
             ELSE '{base}/' || s.id
           END AS directory
    FROM sessions s LEFT JOIN projects p ON p.id = s.project_id;

    CREATE TEMP TABLE session_project_roots AS
    SELECT d.id, d.directory,
           COALESCE(
             (SELECT p.root FROM projects p
              WHERE d.directory = p.root OR substr(d.directory, 1, length(p.root) + 1) = p.root || '/'
              ORDER BY length(p.root), p.root LIMIT 1),
             (SELECT p.directory FROM session_directories p
              WHERE d.directory = p.directory OR substr(d.directory, 1, length(p.directory) + 1) = p.directory || '/'
              ORDER BY length(p.directory), p.directory LIMIT 1),
             d.directory
           ) AS root
    FROM session_directories d;

    INSERT INTO projects(id, name, root, created_at, settings, system)
    SELECT 'project-' || substr(min(s.id), 1, 12),
           COALESCE(NULLIF(trim((SELECT s2.title FROM sessions s2 JOIN session_project_roots r2 ON r2.id = s2.id
                                WHERE r2.root = r.root ORDER BY s2.created_at, s2.id LIMIT 1)), ''), 'Project'),
           r.root, min(s.created_at), '{{"snapshots":true,"system":"","auto_created":true}}', ''
    FROM session_project_roots r JOIN sessions s ON s.id = r.id
    WHERE NOT EXISTS (SELECT 1 FROM projects p WHERE p.root = r.root)
    GROUP BY r.root;

    UPDATE sessions
    SET project_id = (SELECT p.id FROM session_project_roots r JOIN projects p ON p.root = r.root WHERE r.id = sessions.id),
        metadata = CASE
          WHEN (SELECT directory FROM session_project_roots WHERE id = sessions.id) =
               (SELECT root FROM session_project_roots WHERE id = sessions.id)
          THEN json_remove(metadata, '$.workspace', '$.own_workspace', '$.directory')
          ELSE json_set(json_remove(metadata, '$.workspace', '$.own_workspace', '$.directory'), '$.directory',
               substr((SELECT directory FROM session_project_roots WHERE id = sessions.id),
                      length((SELECT root FROM session_project_roots WHERE id = sessions.id)) + 2))
        END;

    DROP TABLE session_project_roots;
    DROP TABLE session_directories;

    CREATE TABLE sessions_unified (
        id TEXT PRIMARY KEY,
        tenant_id TEXT NOT NULL,
        title TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        last_message_at TEXT NOT NULL,
        metadata TEXT NOT NULL DEFAULT '{{}}',
        project_id TEXT NOT NULL REFERENCES projects(id)
    );
    INSERT INTO sessions_unified SELECT id, tenant_id, title, created_at, last_message_at, metadata, project_id FROM sessions;
    DROP TABLE sessions;
    ALTER TABLE sessions_unified RENAME TO sessions;
    CREATE INDEX sessions_by_project ON sessions(project_id);
    CREATE UNIQUE INDEX projects_root ON projects(root);
    """


def _sql_text(value: str) -> str:
    """A value from Python spliced into a migration script, which takes no parameters."""
    return value.replace("'", "''")


MIGRATIONS.append(_project_unification)


MIGRATIONS.append("""
CREATE TABLE search_vectors (
    seq INTEGER NOT NULL REFERENCES transcript(seq) ON DELETE CASCADE,
    block INTEGER NOT NULL,
    offset INTEGER NOT NULL,
    model TEXT NOT NULL,
    dimension INTEGER NOT NULL,
    vector BLOB NOT NULL,
    PRIMARY KEY(seq, block, offset)
);
CREATE TABLE search_pending (
    seq INTEGER PRIMARY KEY REFERENCES transcript(seq) ON DELETE CASCADE,
    block INTEGER NOT NULL DEFAULT 0,
    offset INTEGER NOT NULL DEFAULT 0,
    revision TEXT NOT NULL DEFAULT ''
);
INSERT INTO search_pending(seq) SELECT seq FROM transcript;
CREATE TRIGGER search_append AFTER INSERT ON transcript BEGIN
    INSERT OR REPLACE INTO search_pending(seq, revision) VALUES (new.seq, hex(randomblob(8)));
END;
CREATE TRIGGER search_replace AFTER UPDATE OF message ON transcript BEGIN
    DELETE FROM search_vectors WHERE seq = new.seq;
    INSERT OR REPLACE INTO search_pending(seq, revision) VALUES (new.seq, hex(randomblob(8)));
END;
CREATE TABLE search_titles (
    session_id TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    model TEXT NOT NULL,
    dimension INTEGER NOT NULL,
    vector BLOB NOT NULL
);
""")


MIGRATIONS.append("""
CREATE TABLE media_presentations (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    run_id TEXT NOT NULL,
    layout TEXT NOT NULL CHECK(layout IN ('single', 'album')),
    state TEXT NOT NULL CHECK(state IN ('staged', 'ready')),
    message_key TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX media_presentations_by_session ON media_presentations(session_id, created_at);
CREATE INDEX media_presentations_by_run ON media_presentations(session_id, run_id, state);
CREATE TABLE media_items (
    id TEXT PRIMARY KEY,
    presentation_id TEXT NOT NULL REFERENCES media_presentations(id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL,
    blob_ref TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('image', 'animation', 'video', 'audio')),
    mime_type TEXT NOT NULL,
    filename TEXT NOT NULL,
    byte_size INTEGER NOT NULL,
    width INTEGER,
    height INTEGER,
    alt TEXT NOT NULL DEFAULT '',
    caption TEXT NOT NULL DEFAULT '',
    UNIQUE(presentation_id, ordinal)
);
CREATE INDEX media_items_by_blob ON media_items(blob_ref);
""")


# Session-wide cursors survive run changes, while input receipts make a client retry the same
# submission instead of creating a second queue item after an acknowledgement is lost.
MIGRATIONS.append("""
CREATE TABLE session_stream_state (
    session_id TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
    event_seq INTEGER NOT NULL DEFAULT 0,
    history_revision INTEGER NOT NULL DEFAULT 0,
    min_event_seq INTEGER NOT NULL DEFAULT 1,
    runtime_epoch TEXT NOT NULL DEFAULT ''
);
CREATE TABLE session_events (
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    event_seq INTEGER NOT NULL,
    run_id TEXT,
    history_revision INTEGER NOT NULL,
    kind TEXT NOT NULL,
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (session_id, event_seq)
);
CREATE INDEX session_events_by_run ON session_events(run_id, event_seq);
CREATE TABLE input_receipts (
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    client_message_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    content_digest TEXT NOT NULL,
    payload TEXT NOT NULL,
    status TEXT NOT NULL,
    run_id TEXT,
    step_id TEXT,
    message_seq INTEGER,
    error TEXT,
    queue_revision INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (session_id, client_message_id)
);
CREATE INDEX input_receipts_by_session_status
    ON input_receipts(session_id, status, queue_revision);
ALTER TABLE live_control ADD COLUMN queue_revision INTEGER NOT NULL DEFAULT 0;
""")


MIGRATIONS.append("""
CREATE TABLE request_manifests (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    manifest_id TEXT NOT NULL UNIQUE,
    run_id TEXT,
    session_id TEXT REFERENCES sessions(id) ON DELETE CASCADE,
    attempt_id TEXT NOT NULL,
    request_sha256 TEXT NOT NULL,
    model TEXT NOT NULL,
    manifest TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX request_manifests_by_session ON request_manifests(session_id, seq);
CREATE INDEX request_manifests_by_run ON request_manifests(run_id, seq);
""")


# A link is not a blob. source_url holds it; blob_ref stays empty so pruning does not look for bytes.
MIGRATIONS.append("""
ALTER TABLE media_items ADD COLUMN source_url TEXT NOT NULL DEFAULT '';
""")


# The event bus's persisted ring. AUTOINCREMENT, because a sequence number a client or an
# orchestrator holds as its cursor must never be handed out again, not after a prune emptied the
# table and not after a restart; the plain rowid would reuse the highest number once it is deleted.
MIGRATIONS.append("""
CREATE TABLE app_events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    type TEXT NOT NULL,
    project_id TEXT,
    session_id TEXT,
    staff_id TEXT,
    terminal_id TEXT,
    payload_json TEXT NOT NULL
);
CREATE INDEX app_events_by_at ON app_events(at);
CREATE INDEX app_events_by_project ON app_events(project_id, seq) WHERE project_id IS NOT NULL;
""")


def _projects_with_folders(db: Database) -> str:
    """Build the migration that gives a project folders, a brief, a journal and a team.

    A project was one ``root``; it becomes a row with one or more folders, and the old root is its
    first folder, in the environment this process runs in — the only one whose paths it ever wrote.
    The column is dropped rather than kept beside the folders: two answers to "where does this
    project live" is the shape the move to projects had to undo once already.

    ``auto_created`` becomes ``ephemeral``, its honest name: a project made implicitly by a new chat
    and removed with its last session. Everything a team of agents needs later is created here too,
    empty, so the whole model is one migration and one rehearsal on a copy of the real database.

    The per-project concurrency starts at 6 and its cap at 10. ``allowed_without_operator`` is a
    section of the brief like any other to the schema; that only the operator may write it is the
    store's rule, and the reason is there.
    """
    env = _sql_text(db.local_env)
    return f"""
    CREATE TABLE project_folders (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        path TEXT NOT NULL UNIQUE,
        label TEXT NOT NULL DEFAULT '',
        env TEXT NOT NULL CHECK (env IN ('container', 'host')),
        is_git INTEGER NOT NULL DEFAULT 0,
        readonly INTEGER NOT NULL DEFAULT 0,
        position INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL
    );
    CREATE INDEX project_folders_by_project ON project_folders(project_id, position);
    INSERT INTO project_folders(id, project_id, path, env, position, created_at)
        SELECT 'f-' || id, id, root, '{env}', 0, created_at FROM projects;
    DROP INDEX projects_root;
    ALTER TABLE projects DROP COLUMN root;
    UPDATE projects SET settings = CASE WHEN json_valid(settings)
        THEN CASE WHEN json_type(settings) = 'object' THEN settings ELSE '{{}}' END
        ELSE '{{}}' END;
    UPDATE projects SET settings = json_set(
        json_remove(settings, '$.auto_created'),
        '$.ephemeral', json(CASE WHEN json_extract(settings, '$.auto_created') = 1 THEN 'true' ELSE 'false' END),
        '$.default_env', '{env}',
        '$.orchestrator', json('{{"enabled":false,"session_id":"","model":"","autonomy":"normal","concurrency":6,"concurrency_cap":10,"telegram_topic_id":0}}'));

    CREATE TABLE project_briefs (
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        section TEXT NOT NULL CHECK (section IN ('goals', 'constraints', 'preferences', 'done_when', 'allowed_without_operator', 'notes')),
        body TEXT NOT NULL DEFAULT '',
        updated_at TEXT NOT NULL,
        updated_by TEXT NOT NULL CHECK (updated_by IN ('operator', 'orchestrator', 'system')),
        PRIMARY KEY (project_id, section)
    );
    CREATE TABLE project_journal (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        at TEXT NOT NULL,
        author TEXT NOT NULL CHECK (author IN ('orchestrator', 'operator', 'system')),
        kind TEXT NOT NULL,
        text TEXT NOT NULL,
        refs_json TEXT NOT NULL DEFAULT '{{}}'
    );
    CREATE INDEX project_journal_by_project ON project_journal(project_id, id);

    CREATE TABLE staff (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        name TEXT NOT NULL,
        color TEXT NOT NULL DEFAULT '',
        role TEXT NOT NULL DEFAULT '',
        harness TEXT NOT NULL CHECK (harness IN ('daedalus', 'claude', 'codex', 'grok', 'opencode', 'pi')),
        agent TEXT NOT NULL DEFAULT '',
        model TEXT NOT NULL DEFAULT '',
        effort TEXT NOT NULL DEFAULT '',
        permission_mode TEXT NOT NULL DEFAULT '',
        env TEXT NOT NULL DEFAULT '' CHECK (env IN ('', 'container', 'host')),
        default_folder_id TEXT REFERENCES project_folders(id) ON DELETE SET NULL,
        isolation TEXT NOT NULL DEFAULT 'worktree' CHECK (isolation IN ('shared', 'worktree', 'readonly')),
        instructions TEXT NOT NULL DEFAULT '',
        notes TEXT NOT NULL DEFAULT '',
        one_off INTEGER NOT NULL DEFAULT 0,
        created_by TEXT NOT NULL CHECK (created_by IN ('operator', 'orchestrator')),
        created_at TEXT NOT NULL,
        archived_at TEXT
    );
    CREATE UNIQUE INDEX staff_name ON staff(project_id, name COLLATE NOCASE) WHERE archived_at IS NULL;

    ALTER TABLE board_tasks ADD COLUMN project_id TEXT REFERENCES projects(id) ON DELETE CASCADE;
    ALTER TABLE board_tasks ADD COLUMN assignee_staff_id TEXT REFERENCES staff(id) ON DELETE SET NULL;
    ALTER TABLE board_tasks ADD COLUMN brief_json TEXT NOT NULL DEFAULT '{{}}';
    ALTER TABLE board_tasks ADD COLUMN folder_id TEXT REFERENCES project_folders(id) ON DELETE SET NULL;
    ALTER TABLE board_tasks ADD COLUMN branch TEXT;
    ALTER TABLE board_tasks ADD COLUMN merge_state TEXT NOT NULL DEFAULT '' CHECK (merge_state IN ('', 'proposed', 'merged', 'conflict', 'rejected'));
    UPDATE board_tasks SET project_id = (SELECT project_id FROM sessions WHERE sessions.id = board_tasks.origin_session_id)
        WHERE origin_session_id IS NOT NULL;
    CREATE INDEX board_tasks_by_project ON board_tasks(project_id, status);

    CREATE TABLE staff_sessions (
        id TEXT PRIMARY KEY,
        staff_id TEXT NOT NULL REFERENCES staff(id) ON DELETE CASCADE,
        kind TEXT NOT NULL CHECK (kind IN ('daedalus', 'cli')),
        session_id TEXT REFERENCES sessions(id) ON DELETE SET NULL,
        terminal_id TEXT,
        cli_session_id TEXT,
        transcript_ref TEXT,
        task_id TEXT REFERENCES board_tasks(id) ON DELETE SET NULL,
        status TEXT NOT NULL DEFAULT 'starting' CHECK (status IN ('starting', 'working', 'turn_done_unseen', 'idle', 'question', 'permission', 'error', 'exited', 'no_signal')),
        waiting_for TEXT NOT NULL DEFAULT '',
        status_at TEXT NOT NULL,
        last_signal_at TEXT,
        started_at TEXT NOT NULL,
        ended_at TEXT,
        end_reason TEXT NOT NULL DEFAULT '',
        predecessor_id TEXT REFERENCES staff_sessions(id) ON DELETE SET NULL,
        folder_id TEXT REFERENCES project_folders(id) ON DELETE SET NULL,
        worktree_path TEXT,
        branch TEXT,
        base_ref TEXT,
        pause_requested INTEGER NOT NULL DEFAULT 0,
        team_token_hash TEXT NOT NULL DEFAULT '',
        usage_json TEXT NOT NULL DEFAULT '{{}}'
    );
    CREATE UNIQUE INDEX staff_sessions_live ON staff_sessions(staff_id) WHERE ended_at IS NULL;
    CREATE INDEX staff_sessions_by_session ON staff_sessions(session_id);

    CREATE TABLE staff_messages (
        id TEXT PRIMARY KEY,
        staff_id TEXT NOT NULL REFERENCES staff(id) ON DELETE CASCADE,
        staff_session_id TEXT REFERENCES staff_sessions(id) ON DELETE SET NULL,
        origin TEXT NOT NULL CHECK (origin IN ('orchestrator', 'operator')),
        text TEXT NOT NULL,
        mode TEXT NOT NULL CHECK (mode IN ('queue', 'steer', 'interrupt')),
        state TEXT NOT NULL CHECK (state IN ('queued', 'written', 'submitted', 'acknowledged', 'failed')),
        attempts INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        error TEXT NOT NULL DEFAULT ''
    );
    CREATE INDEX staff_messages_by_staff ON staff_messages(staff_id, created_at);

    CREATE TABLE asks (
        id TEXT PRIMARY KEY,
        short_id TEXT NOT NULL,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        origin TEXT NOT NULL CHECK (origin IN ('staff', 'orchestrator')),
        kind TEXT NOT NULL CHECK (kind IN ('question', 'permission', 'folder')),
        staff_id TEXT REFERENCES staff(id) ON DELETE CASCADE,
        staff_session_id TEXT REFERENCES staff_sessions(id) ON DELETE SET NULL,
        task_id TEXT REFERENCES board_tasks(id) ON DELETE SET NULL,
        request_ref TEXT NOT NULL DEFAULT '',
        text TEXT NOT NULL,
        detail_json TEXT NOT NULL DEFAULT '{{}}',
        routed_to TEXT NOT NULL CHECK (routed_to IN ('orchestrator', 'operator')),
        suggestion TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        routed_at TEXT NOT NULL,
        resolved_at TEXT,
        resolved_by TEXT CHECK (resolved_by IN ('orchestrator', 'operator', 'staff', 'system')),
        resolution_json TEXT NOT NULL DEFAULT '{{}}'
    );
    CREATE INDEX asks_open ON asks(project_id, resolved_at, routed_to);
    -- The short id is what a person types on a phone or in Telegram to answer. It only has to tell
    -- apart the requests still waiting, so it is unique among those and free again once answered.
    CREATE UNIQUE INDEX asks_short_id_open ON asks(short_id) WHERE resolved_at IS NULL;

    CREATE TABLE watches (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        pattern_json TEXT NOT NULL,
        action_json TEXT NOT NULL,
        cooldown_s INTEGER NOT NULL DEFAULT 600,
        once INTEGER NOT NULL DEFAULT 0,
        note TEXT NOT NULL DEFAULT '',
        created_by TEXT NOT NULL CHECK (created_by IN ('operator', 'orchestrator')),
        created_at TEXT NOT NULL,
        last_fired_at TEXT,
        fire_count INTEGER NOT NULL DEFAULT 0,
        enabled INTEGER NOT NULL DEFAULT 1,
        state_json TEXT NOT NULL DEFAULT '{{}}'
    );
    CREATE INDEX watches_by_project ON watches(project_id, enabled);
    """


MIGRATIONS.append(_projects_with_folders)

# The inbox becomes notifications, rows kept and ids continued: one table for everything that wants
# the operator's attention, whatever channel it later goes out on. The old severity splits in two —
# how loud (level: an "info" entry was a record, never worth a badge) and what colour (tone) — and
# "read" becomes the moment it was seen. The counter is carried over as well as the rows: an entry
# deleted from the top of the inbox left its number used, and a client still holding it must not
# find a different notification under it. The request, hold and resolution columns are used once
# notifications can be answered; they are here so the table is reshaped once.
MIGRATIONS.append("""
CREATE TABLE notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    kind TEXT NOT NULL,
    category TEXT NOT NULL,
    level TEXT NOT NULL DEFAULT 'normal' CHECK (level IN ('quiet', 'normal', 'urgent')),
    tone TEXT NOT NULL DEFAULT 'info' CHECK (tone IN ('ok', 'info', 'warning', 'error')),
    title TEXT NOT NULL,
    body TEXT NOT NULL DEFAULT '',
    link TEXT NOT NULL DEFAULT '',
    session_id TEXT,
    run_id TEXT,
    project_id TEXT,
    staff_id TEXT,
    terminal_id TEXT,
    source TEXT NOT NULL DEFAULT 'system',
    dedupe_key TEXT,
    count INTEGER NOT NULL DEFAULT 1,
    actions_json TEXT NOT NULL DEFAULT '[]',
    request_ref TEXT,
    held_until TEXT,
    seen_at TEXT,
    resolved_at TEXT,
    resolution TEXT,
    delivered_json TEXT NOT NULL DEFAULT '{}',
    event_seq INTEGER
);
INSERT INTO notifications(id, at, updated_at, kind, category, level, tone, title, body,
                          session_id, run_id, source, seen_at)
SELECT id, at, at, kind,
       CASE WHEN kind IN ('run_failed', 'run_cap') THEN 'run_failed'
            WHEN kind IN ('reminder', 'schedule_run', 'heartbeat') THEN 'reminder'
            WHEN kind = 'loop_paused' THEN 'question'
            WHEN kind = 'loop' THEN 'agent_notify'
            ELSE 'system' END,
       CASE severity WHEN 'info' THEN 'quiet' ELSE 'normal' END,
       CASE severity WHEN 'error' THEN 'error' WHEN 'warning' THEN 'warning' ELSE 'info' END,
       title, body, session_id, run_id, 'system',
       CASE WHEN read = 1 THEN at END
FROM inbox;
DELETE FROM sqlite_sequence WHERE name = 'notifications';
INSERT INTO sqlite_sequence(name, seq)
SELECT 'notifications', max(COALESCE((SELECT seq FROM sqlite_sequence WHERE name = 'inbox'), 0),
                            COALESCE((SELECT max(id) FROM notifications), 0));
DROP TABLE inbox;
CREATE INDEX notifications_unseen ON notifications(seen_at, level, id);
CREATE INDEX notifications_open ON notifications(request_ref) WHERE request_ref IS NOT NULL AND resolved_at IS NULL;
CREATE INDEX notifications_dedupe ON notifications(dedupe_key) WHERE dedupe_key IS NOT NULL AND resolved_at IS NULL;
CREATE INDEX notifications_by_session ON notifications(session_id, id);
CREATE INDEX notifications_by_project ON notifications(project_id, id) WHERE project_id IS NOT NULL;
""")


# Terminals: the host's mirror of what each environment's terminal daemon runs, and the audit of what
# was done to them. No foreign keys to sessions, projects or staff: an owner is one of four kinds,
# cleanup goes through the owners' delete hooks, and a later reshaping of any of those tables must
# not have to rebuild this one. The audit has no key to the terminal either, because it outlives the
# row: an ended host terminal's attach history is exactly what someone reads after the fact.
MIGRATIONS.append("""
CREATE TABLE terminals (
    id TEXT PRIMARY KEY,
    env TEXT NOT NULL,
    project_id TEXT,
    owner_kind TEXT NOT NULL,
    owner_id TEXT,
    title TEXT NOT NULL DEFAULT '',
    cwd TEXT NOT NULL,
    argv_json TEXT NOT NULL DEFAULT '[]',
    profile TEXT NOT NULL DEFAULT 'shell',
    sandbox INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'running',
    exit_code INTEGER,
    created_at TEXT NOT NULL,
    exited_at TEXT,
    last_output_at TEXT,
    last_input_at TEXT,
    cols INTEGER NOT NULL DEFAULT 80,
    rows INTEGER NOT NULL DEFAULT 24,
    ptyd_instance TEXT NOT NULL DEFAULT '',
    exit_signal TEXT,
    shell_integration INTEGER NOT NULL DEFAULT 1,
    last_command_json TEXT,
    final_preview_json TEXT,
    created_by TEXT NOT NULL DEFAULT 'operator'
);
CREATE INDEX terminals_by_owner ON terminals(owner_kind, owner_id);
CREATE INDEX terminals_by_project ON terminals(project_id);
CREATE INDEX terminals_by_status ON terminals(status);
CREATE TABLE terminal_audit (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    terminal_id TEXT NOT NULL,
    env TEXT NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    detail_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX terminal_audit_by_terminal ON terminal_audit(terminal_id, seq);
CREATE INDEX terminal_audit_by_at ON terminal_audit(at);
""")


# Command-line agents as staff. The orchestrator owns staff sessions, their messages and the
# requests they raise; these tables hold only what is particular to a CLI in a terminal, keyed to
# those rows and dropped with them, so neither side writes the other's columns.
# - harness_catalog: per environment and CLI, what is installed, what is latest, whether it is
#   signed in, its agents and models, and the last self-check. Whether a version is tested is not
#   stored: it follows from the adapter's range, which changes with the code, not with the data.
# - harness_launches: the launch a staff session runs in — the daemon's launch id that hook posts
#   are routed by, the companion terminal, the CLI's session id — so a restarted host can attach to
#   a CLI that kept running. At most one open launch per staff session.
# - harness_deliveries: how a message reached the CLI (paste, pointer, a channel), whether steer had
#   to become something else, and the id the CLI echoes for it, which is how a restarted host tells a
#   message that arrived from one to send again.
MIGRATIONS.append("""
CREATE TABLE harness_catalog (
    env TEXT NOT NULL CHECK (env IN ('container', 'host')),
    harness TEXT NOT NULL,
    installed_version TEXT NOT NULL DEFAULT '',
    latest_version TEXT NOT NULL DEFAULT '',
    install_method TEXT NOT NULL DEFAULT '',
    binary_path TEXT NOT NULL DEFAULT '',
    logged_in TEXT NOT NULL DEFAULT 'unknown' CHECK (logged_in IN ('yes', 'no', 'unknown')),
    login_detail TEXT NOT NULL DEFAULT '',
    agents_json TEXT NOT NULL DEFAULT '[]',
    models_json TEXT NOT NULL DEFAULT '[]',
    modes_json TEXT NOT NULL DEFAULT '[]',
    efforts_json TEXT NOT NULL DEFAULT '[]',
    profiles_json TEXT NOT NULL DEFAULT '[]',
    self_check_json TEXT NOT NULL DEFAULT '{}',
    checked_at TEXT,
    latest_checked_at TEXT,
    error TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (env, harness)
);
CREATE TABLE harness_launches (
    launch_id TEXT PRIMARY KEY,
    staff_session_id TEXT NOT NULL REFERENCES staff_sessions(id) ON DELETE CASCADE,
    harness TEXT NOT NULL,
    env TEXT NOT NULL CHECK (env IN ('container', 'host')),
    terminal_id TEXT,
    companion_terminal_id TEXT,
    launch_dir TEXT NOT NULL DEFAULT '',
    session_ref TEXT NOT NULL DEFAULT '',
    harness_version TEXT NOT NULL DEFAULT '',
    started_at TEXT NOT NULL,
    ended_at TEXT
);
CREATE UNIQUE INDEX harness_launches_open ON harness_launches(staff_session_id) WHERE ended_at IS NULL;
CREATE INDEX harness_launches_by_terminal ON harness_launches(terminal_id);
CREATE TABLE harness_deliveries (
    message_id TEXT PRIMARY KEY REFERENCES staff_messages(id) ON DELETE CASCADE,
    launch_id TEXT NOT NULL REFERENCES harness_launches(launch_id) ON DELETE CASCADE,
    via TEXT NOT NULL DEFAULT '',
    degraded_to TEXT NOT NULL DEFAULT '' CHECK (degraded_to IN ('', 'queue', 'interrupt')),
    client_ref TEXT NOT NULL DEFAULT '',
    enters INTEGER NOT NULL DEFAULT 0,
    written_at TEXT,
    submitted_at TEXT,
    acknowledged_at TEXT
);
CREATE INDEX harness_deliveries_by_launch ON harness_deliveries(launch_id, client_ref);
""")


# The browsers and phones Web Push reaches, one row per push subscription. The endpoint is the
# subscription's identity (a browser that subscribes again gets a new one), so it is unique and an
# upsert replaces the keys that come with it. No foreign keys: a subscription belongs to the
# installation, not to a session or a project. ``failures`` counts consecutive failed sends and is
# reset by a success; a row that has not succeeded for a week is dropped by the sender.
MIGRATIONS.append("""
CREATE TABLE push_subscriptions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    endpoint TEXT NOT NULL UNIQUE,
    p256dh TEXT NOT NULL,
    auth TEXT NOT NULL,
    user_agent TEXT NOT NULL DEFAULT '',
    device TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    last_ok_at TEXT,
    failures INTEGER NOT NULL DEFAULT 0,
    last_error TEXT
);
""")


# The main orchestrator's hand-overs. A dispatch is one piece of work the operator gave a project
# through the main orchestrator; it stays open until the project's orchestrator closes it with a
# report, and its follow-ups and reports are its messages. ``seq`` numbers a project's dispatches, so
# the one that set a new project up is #1 wherever it is read. ``stalled_at`` is when the watchdog
# said it had gone quiet, so it says so once per silence and not at every tick.
#
# The requests table is rebuilt rather than altered, because three of its constraints change at once:
# a request may now belong to no project yet (the confirmation that creates one), may come from the
# main orchestrator, and may be of the kind "project"; and it gains the dispatch it is shown under.
# Nothing references the requests table, so the rebuild is a copy, a drop and a rename. A project
# that the main orchestrator set up carries ``setup_by`` until its first dispatch is closed as done or
# the operator finishes the setup by hand; while it does, every request of the project is linked.
MIGRATIONS.append("""
CREATE TABLE dispatches (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    from_session TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'work' CHECK (kind IN ('work', 'setup')),
    title TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'done', 'blocked', 'cancelled')),
    result TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    closed_at TEXT,
    stalled_at TEXT
);
CREATE UNIQUE INDEX dispatches_seq ON dispatches(project_id, seq);
CREATE INDEX dispatches_open ON dispatches(status, updated_at);
CREATE TABLE dispatch_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dispatch_id TEXT NOT NULL REFERENCES dispatches(id) ON DELETE CASCADE,
    at TEXT NOT NULL,
    author TEXT NOT NULL CHECK (author IN ('dispatcher', 'orchestrator', 'operator', 'system')),
    kind TEXT NOT NULL,
    text TEXT NOT NULL
);
CREATE INDEX dispatch_messages_by_dispatch ON dispatch_messages(dispatch_id, id);

CREATE TABLE asks_rebuilt (
    id TEXT PRIMARY KEY,
    short_id TEXT NOT NULL,
    project_id TEXT REFERENCES projects(id) ON DELETE CASCADE,
    origin TEXT NOT NULL CHECK (origin IN ('staff', 'orchestrator', 'dispatcher')),
    kind TEXT NOT NULL CHECK (kind IN ('question', 'permission', 'folder', 'project')),
    staff_id TEXT REFERENCES staff(id) ON DELETE CASCADE,
    staff_session_id TEXT REFERENCES staff_sessions(id) ON DELETE SET NULL,
    task_id TEXT REFERENCES board_tasks(id) ON DELETE SET NULL,
    request_ref TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL,
    detail_json TEXT NOT NULL DEFAULT '{}',
    routed_to TEXT NOT NULL CHECK (routed_to IN ('orchestrator', 'operator')),
    suggestion TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    routed_at TEXT NOT NULL,
    resolved_at TEXT,
    resolved_by TEXT CHECK (resolved_by IN ('orchestrator', 'operator', 'staff', 'system')),
    resolution_json TEXT NOT NULL DEFAULT '{}',
    dispatch_id TEXT REFERENCES dispatches(id) ON DELETE SET NULL
);
INSERT INTO asks_rebuilt(id, short_id, project_id, origin, kind, staff_id, staff_session_id, task_id, request_ref, text,
                         detail_json, routed_to, suggestion, created_at, routed_at, resolved_at, resolved_by, resolution_json)
SELECT id, short_id, project_id, origin, kind, staff_id, staff_session_id, task_id, request_ref, text,
       detail_json, routed_to, suggestion, created_at, routed_at, resolved_at, resolved_by, resolution_json
FROM asks;
DROP TABLE asks;
ALTER TABLE asks_rebuilt RENAME TO asks;
CREATE INDEX asks_open ON asks(project_id, resolved_at, routed_to);
CREATE UNIQUE INDEX asks_short_id_open ON asks(short_id) WHERE resolved_at IS NULL;
CREATE INDEX asks_by_dispatch ON asks(dispatch_id) WHERE dispatch_id IS NOT NULL;

ALTER TABLE projects ADD COLUMN setup_by TEXT NOT NULL DEFAULT '';
""")


# What a command-line adapter needs to take a launch up again after the host restarted, beyond the
# launch row's own columns: OpenCode's port and the password of the server inside its TUI, which
# lived only in the adapter's memory, so a restarted host could not reach a member still running.
# Opaque to everything but the adapter; blanked when the launch ends.
MIGRATIONS.append("""
ALTER TABLE harness_launches ADD COLUMN adapter_state TEXT NOT NULL DEFAULT '';
""")


# A folder may belong to more than one project, once to each: the uniqueness of a folder's path moves
# from the whole table to the project. SQLite cannot drop a column's UNIQUE, so the table is rebuilt.
# Three columns refer to a folder by id with ON DELETE SET NULL, and a migration runs inside a
# transaction, where foreign keys cannot be switched off: dropping the old table would quietly blank
# every member's default folder, every task's folder and every staff session's folder. They are kept
# aside first and written back once the rebuilt table holds the same ids.
MIGRATIONS.append("""
CREATE TEMP TABLE folder_references AS
    SELECT 'staff' AS holder, id, default_folder_id AS folder_id FROM staff WHERE default_folder_id IS NOT NULL
    UNION ALL SELECT 'board_tasks', id, folder_id FROM board_tasks WHERE folder_id IS NOT NULL
    UNION ALL SELECT 'staff_sessions', id, folder_id FROM staff_sessions WHERE folder_id IS NOT NULL;
CREATE TABLE project_folders_rebuilt (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    path TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT '',
    env TEXT NOT NULL CHECK (env IN ('container', 'host')),
    is_git INTEGER NOT NULL DEFAULT 0,
    readonly INTEGER NOT NULL DEFAULT 0,
    position INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    UNIQUE (project_id, path)
);
INSERT INTO project_folders_rebuilt(id, project_id, path, label, env, is_git, readonly, position, created_at)
    SELECT id, project_id, path, label, env, is_git, readonly, position, created_at FROM project_folders;
DROP TABLE project_folders;
ALTER TABLE project_folders_rebuilt RENAME TO project_folders;
CREATE INDEX project_folders_by_project ON project_folders(project_id, position);
CREATE INDEX project_folders_by_path ON project_folders(path);
UPDATE staff SET default_folder_id = (SELECT r.folder_id FROM folder_references r WHERE r.holder = 'staff' AND r.id = staff.id)
    WHERE id IN (SELECT id FROM folder_references WHERE holder = 'staff');
UPDATE board_tasks SET folder_id = (SELECT r.folder_id FROM folder_references r WHERE r.holder = 'board_tasks' AND r.id = board_tasks.id)
    WHERE id IN (SELECT id FROM folder_references WHERE holder = 'board_tasks');
UPDATE staff_sessions SET folder_id = (SELECT r.folder_id FROM folder_references r WHERE r.holder = 'staff_sessions' AND r.id = staff_sessions.id)
    WHERE id IN (SELECT id FROM folder_references WHERE holder = 'staff_sessions');
DROP TABLE folder_references;
""")

# A request gains a short title of its own. An orchestrator asks in batches now, and the operator
# answers them from a list: a list of whole paragraphs could not be scanned. Older rows keep an
# empty title and are shown by the first line of their text.
MIGRATIONS.append("""
ALTER TABLE asks ADD COLUMN title TEXT NOT NULL DEFAULT '';
""")


# Files handed between the operator, the orchestrators and staff travel by handle, not by path: a
# path means something in one environment only. The bytes are in the blob store; a row names them,
# the scopes (the main orchestrator, a project) that may use the handle, the tasks that carry them,
# and every movement of one — who, what, where, the size and the hash.
MIGRATIONS.append("""
CREATE TABLE files (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    mime TEXT NOT NULL,
    size INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    origin TEXT NOT NULL,
    origin_ref TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE file_access (
    file_id TEXT NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    scope TEXT NOT NULL,
    added_at TEXT NOT NULL,
    added_by TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (file_id, scope)
);
CREATE INDEX file_access_by_scope ON file_access(scope, added_at);
CREATE TABLE task_files (
    task_id TEXT NOT NULL REFERENCES board_tasks(id) ON DELETE CASCADE,
    file_id TEXT NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    added_at TEXT NOT NULL,
    added_by TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (task_id, file_id)
);
CREATE INDEX task_files_by_file ON task_files(file_id);
CREATE TABLE file_transfers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    file_id TEXT REFERENCES files(id) ON DELETE SET NULL,
    action TEXT NOT NULL,
    actor TEXT NOT NULL,
    scope TEXT NOT NULL DEFAULT '',
    target TEXT NOT NULL DEFAULT '',
    env TEXT NOT NULL DEFAULT '',
    size INTEGER NOT NULL DEFAULT 0,
    sha256 TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT ''
);
CREATE INDEX file_transfers_by_file ON file_transfers(file_id, id);
""")


# A message to staff is named by when it goes in — now, after the turn, or with an interrupt — rather
# than by the queue and steer it was once implemented with: an orchestrator reading "queue" as the
# ordinary choice sent every correction after the turn it was meant for. The values sit in two CHECK
# constraints, so both tables are rebuilt. The delivery facts reference the messages with ON DELETE
# CASCADE and foreign keys cannot be switched off inside a migration's transaction, so they are kept
# aside and the facts table is dropped before the messages are, then filled again. Rowids are copied
# so that the order of messages created in the same instant stays as it was. A watch that tells a
# member keeps its timing under the new key.
MIGRATIONS.append("""
CREATE TEMP TABLE deliveries_aside AS SELECT * FROM harness_deliveries;
DROP TABLE harness_deliveries;
CREATE TABLE staff_messages_rebuilt (
    id TEXT PRIMARY KEY,
    staff_id TEXT NOT NULL REFERENCES staff(id) ON DELETE CASCADE,
    staff_session_id TEXT REFERENCES staff_sessions(id) ON DELETE SET NULL,
    origin TEXT NOT NULL CHECK (origin IN ('orchestrator', 'operator')),
    text TEXT NOT NULL,
    mode TEXT NOT NULL CHECK (mode IN ('now', 'after_turn', 'interrupt')),
    state TEXT NOT NULL CHECK (state IN ('queued', 'written', 'submitted', 'acknowledged', 'failed')),
    attempts INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    error TEXT NOT NULL DEFAULT ''
);
INSERT INTO staff_messages_rebuilt(rowid, id, staff_id, staff_session_id, origin, text, mode, state, attempts, created_at, updated_at, error)
    SELECT rowid, id, staff_id, staff_session_id, origin, text,
           CASE mode WHEN 'queue' THEN 'after_turn' WHEN 'steer' THEN 'now' ELSE mode END,
           state, attempts, created_at, updated_at, error
    FROM staff_messages;
DROP TABLE staff_messages;
ALTER TABLE staff_messages_rebuilt RENAME TO staff_messages;
CREATE INDEX staff_messages_by_staff ON staff_messages(staff_id, created_at);
CREATE TABLE harness_deliveries (
    message_id TEXT PRIMARY KEY REFERENCES staff_messages(id) ON DELETE CASCADE,
    launch_id TEXT NOT NULL REFERENCES harness_launches(launch_id) ON DELETE CASCADE,
    via TEXT NOT NULL DEFAULT '',
    degraded_to TEXT NOT NULL DEFAULT '' CHECK (degraded_to IN ('', 'after_turn', 'interrupt')),
    client_ref TEXT NOT NULL DEFAULT '',
    enters INTEGER NOT NULL DEFAULT 0,
    written_at TEXT,
    submitted_at TEXT,
    acknowledged_at TEXT
);
INSERT INTO harness_deliveries(message_id, launch_id, via, degraded_to, client_ref, enters, written_at, submitted_at, acknowledged_at)
    SELECT message_id, launch_id, via, CASE degraded_to WHEN 'queue' THEN 'after_turn' ELSE degraded_to END,
           client_ref, enters, written_at, submitted_at, acknowledged_at
    FROM deliveries_aside;
CREATE INDEX harness_deliveries_by_launch ON harness_deliveries(launch_id, client_ref);
DROP TABLE deliveries_aside;
UPDATE watches SET action_json = json_remove(json_set(action_json, '$.when',
        CASE json_extract(action_json, '$.mode') WHEN 'queue' THEN 'after_turn' WHEN 'steer' THEN 'now' ELSE json_extract(action_json, '$.mode') END),
    '$.mode')
    WHERE json_extract(action_json, '$.action') = 'tell' AND json_type(action_json, '$.mode') IS NOT NULL;
""")

# The agent's browser. The browser daemon owns Chromium and its profiles; these tables hold what the
# host knows of them and keeps across its own restarts, which the daemon outlives:
# - browser_groups: one per owner (a session, a command-line staff member) and profile — its tabs in
#   the profile's browser, who owns it, and who holds its controls. The id is the host's and is
#   reused when the owner opens its browser again, so the audit of one owner's browser is one thread.
# - browsers: the Chromium processes the daemons reported, for the settings page and the load.
# - browser_profiles: the profiles the host asked for, with the scope that names them, so a profile
#   can be listed, cleared or deleted after every browser on it has closed.
# - browser_audit: append-only, like terminal_audit. What an agent typed is kept as a length and a
#   hash, and what a person typed while driving as a count. The text an agent typed into a field that
#   is not secret sits in a column of its own, for the action log the operator reviews, and is
#   emptied when the session it belongs to is deleted.
# - A group also keeps what it asks of the operator now (needs_json) and its last action, for the
#   app's lists without a round trip to the daemon per row.
MIGRATIONS.append("""
CREATE TABLE browsers (
    id TEXT NOT NULL,
    env TEXT NOT NULL CHECK (env IN ('container', 'host')),
    profile TEXT NOT NULL,
    pid INTEGER,
    status TEXT NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'exited', 'lost')),
    reason TEXT NOT NULL DEFAULT '',
    chromium_version TEXT NOT NULL DEFAULT '',
    daemon_instance TEXT NOT NULL DEFAULT '',
    started_at TEXT NOT NULL,
    exited_at TEXT,
    PRIMARY KEY (env, id)
);
CREATE INDEX browsers_by_status ON browsers(status);
CREATE TABLE browser_profiles (
    id TEXT NOT NULL,
    env TEXT NOT NULL CHECK (env IN ('container', 'host')),
    scope TEXT NOT NULL CHECK (scope IN ('project', 'session', 'staff', 'ephemeral')),
    project_id TEXT,
    session_id TEXT,
    staff_id TEXT,
    created_at TEXT NOT NULL,
    last_used_at TEXT NOT NULL,
    PRIMARY KEY (env, id)
);
CREATE TABLE browser_groups (
    id TEXT PRIMARY KEY,
    env TEXT NOT NULL CHECK (env IN ('container', 'host')),
    profile TEXT NOT NULL,
    browser_id TEXT NOT NULL DEFAULT '',
    owner_kind TEXT NOT NULL CHECK (owner_kind IN ('session', 'staff')),
    owner_id TEXT NOT NULL,
    project_id TEXT,
    session_id TEXT,
    staff_id TEXT,
    fresh INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed', 'lost')),
    close_reason TEXT NOT NULL DEFAULT '',
    control_owner TEXT NOT NULL DEFAULT 'agent' CHECK (control_owner IN ('agent', 'human', 'paused')),
    control_reason TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    tabs INTEGER NOT NULL DEFAULT 0,
    daemon_instance TEXT NOT NULL DEFAULT '',
    created_by TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    last_activity_at TEXT NOT NULL,
    closed_at TEXT,
    needs_json TEXT,
    last_action_json TEXT
);
CREATE INDEX browser_groups_by_owner ON browser_groups(owner_kind, owner_id);
CREATE INDEX browser_groups_by_session ON browser_groups(session_id);
CREATE INDEX browser_groups_by_staff ON browser_groups(staff_id);
CREATE INDEX browser_groups_by_project ON browser_groups(project_id);
CREATE INDEX browser_groups_by_status ON browser_groups(status, env);
CREATE TABLE browser_audit (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    group_id TEXT NOT NULL,
    env TEXT NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    detail_json TEXT NOT NULL DEFAULT '{}',
    typed TEXT
);
CREATE INDEX browser_audit_by_group ON browser_audit(group_id, seq);
CREATE INDEX browser_audit_by_at ON browser_audit(at);
""")


# A dialog can be opened from outside the app the way a service can: not at all, by anyone who
# has the link, or by whoever also has its key. The slug is random. It stays when sharing is
# turned off, so the same link works again, and it is the only secret of a public share.
MIGRATIONS.append("""
ALTER TABLE sessions ADD COLUMN share_mode TEXT NOT NULL DEFAULT 'local';
ALTER TABLE sessions ADD COLUMN share_slug TEXT;
ALTER TABLE sessions ADD COLUMN share_key TEXT;
CREATE UNIQUE INDEX sessions_share_slug ON sessions(share_slug);
""")


# The operator's standing grants to a command-line member: what "Always" allowed, as the CLI's own
# allow rule (``mcp__browser__BrowserNavigate``, or ``mcp__browser`` for every tool of a server).
# Kept by the host and written into each launch, because the CLI keeps a grant only for the session
# it was given in, and the project folder where it would otherwise keep one is the operator's.
MIGRATIONS.append("""
CREATE TABLE staff_allow_rules (
    staff_id TEXT NOT NULL REFERENCES staff(id) ON DELETE CASCADE,
    rule TEXT NOT NULL,
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL DEFAULT 'operator',
    PRIMARY KEY (staff_id, rule)
);
""")


# Review used to collect every task a member reported done, and a task the orchestrator wrote and
# handed out without a branch never left it: the orchestrator read the report and moved on, and the
# operator found a column of rounds nobody had asked them about. Such a task now goes to done when
# its member reports it; the ones already parked are closed the same way, with the member's last
# done report kept on the card. The operator's own tasks (no origin session) and every task with a
# branch to merge stay in review.
MIGRATIONS.append("""
UPDATE board_tasks
SET notes = substr(ltrim(
        notes
        || COALESCE(char(10) || (
            SELECT '[' || replace(substr(e.at, 1, 16), 'T', ' ') || '] result: '
                || substr(replace(json_extract(e.payload_json, '$.text'), char(10), ' '), 1, 1500)
            FROM app_events e
            WHERE e.type = 'staff.report' AND json_extract(e.payload_json, '$.kind') = 'done'
              AND json_extract(e.payload_json, '$.task_id') = board_tasks.id
            ORDER BY e.seq DESC LIMIT 1
        ), '')
        || char(10) || '[' || strftime('%Y-%m-%d %H:%M', 'now') || '] closed: handed in by its member and read by the orchestrator; review is for what the operator must look at',
        char(10)), -8000),
    status = 'done', session_id = NULL, run_id = NULL, updated_at = strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')
WHERE status = 'review'
  AND project_id IS NOT NULL
  AND assignee_staff_id IS NOT NULL
  AND origin_session_id IS NOT NULL
  AND COALESCE(branch, '') = '';
""")


# The operator's recorded steps in the agent's browser (docs/architecture/browser.md, Recording a
# person's steps): one row per recording, its steps as the daemon kept them. The daemon forgets a
# recording once it has published it; this is where it lives until the retention of recordings
# removes it, or the operator drafts a procedure from it (note_id, the site note it became) or
# discards it. A step holds no secret by construction, so nothing here is emptied with a session.
MIGRATIONS.append("""
CREATE TABLE browser_workflows (
    id TEXT PRIMARY KEY,
    group_id TEXT NOT NULL,
    env TEXT NOT NULL CHECK (env IN ('container', 'host')),
    project_id TEXT,
    session_id TEXT,
    staff_id TEXT,
    status TEXT NOT NULL DEFAULT 'recording' CHECK (status IN ('recording', 'stopped')),
    values_mode TEXT NOT NULL DEFAULT 'slots' CHECK (values_mode IN ('slots', 'literal')),
    stop_reason TEXT NOT NULL DEFAULT '',
    start_url TEXT NOT NULL DEFAULT '',
    start_title TEXT NOT NULL DEFAULT '',
    steps_json TEXT NOT NULL DEFAULT '[]',
    note_id TEXT NOT NULL DEFAULT '',
    started_at TEXT NOT NULL,
    stopped_at TEXT
);
CREATE INDEX browser_workflows_by_group ON browser_workflows(group_id, started_at);
CREATE INDEX browser_workflows_by_stopped ON browser_workflows(stopped_at);
""")

# The contract of a task, its acceptance and the results nobody has decided on.
#
# A requirement is a row of its own, with where it came from and what became of it: the operator's
# words said once in the orchestrator's chat were lost to the card and to the member who worked it
# (the list of quality demands for a video lived only in a conversation; two reference videos were
# promised to a scriptwriter and never sent). Its deliveries say which member was given it, how, and
# whether they confirmed it or opened the file it names.
#
# Acceptance is a second dimension of a card beside its column: "done" on the board is where the
# work is, and a member's report used to be all it took to get there. ``handed_in`` is the member's
# word, ``accepted`` the orchestrator's check of each item, ``operator_approved`` the operator's own
# acceptance, ``returned`` a check that sent it back. Cards already finished are given what they
# were: a merge the operator made is theirs, a card an orchestrator closed on a report in the last
# week is only handed in, anything older counts as accepted rather than raising old work again.
#
# An open result is a report of done, stuck or needs-input, or a card nobody owns, that no decision
# of the orchestrator has followed yet: it stays in the state block until one does.
MIGRATIONS.append("""
CREATE TABLE task_requirements (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES board_tasks(id) ON DELETE CASCADE,
    project_id TEXT NOT NULL,
    number INTEGER NOT NULL,
    text TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('quality', 'scope', 'input', 'constraint')),
    source TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'active' CHECK (state IN ('active', 'superseded', 'withdrawn')),
    replaces TEXT,
    file_id TEXT,
    evidence_json TEXT NOT NULL DEFAULT '{}',
    mark_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (task_id, number)
);
CREATE INDEX task_requirements_by_project ON task_requirements(project_id, state);
CREATE TABLE requirement_deliveries (
    requirement_id TEXT NOT NULL REFERENCES task_requirements(id) ON DELETE CASCADE,
    staff_session_id TEXT NOT NULL,
    staff_id TEXT NOT NULL,
    via TEXT NOT NULL CHECK (via IN ('brief', 'message')),
    message_id TEXT NOT NULL DEFAULT '',
    path TEXT NOT NULL DEFAULT '',
    delivered_at TEXT NOT NULL,
    acknowledged_at TEXT,
    opened_at TEXT,
    PRIMARY KEY (requirement_id, staff_session_id)
);
CREATE INDEX requirement_deliveries_by_session ON requirement_deliveries(staff_session_id);
ALTER TABLE board_tasks ADD COLUMN acceptance_state TEXT NOT NULL DEFAULT ''
    CHECK (acceptance_state IN ('', 'handed_in', 'accepted', 'operator_approved', 'returned'));
UPDATE board_tasks SET acceptance_state = CASE
        WHEN status = 'review' THEN 'handed_in'
        WHEN COALESCE(branch, '') != '' AND merge_state = 'merged' THEN 'operator_approved'
        WHEN origin_session_id IS NOT NULL AND updated_at >= strftime('%Y-%m-%dT%H:%M:%f', 'now', '-7 days') THEN 'handed_in'
        ELSE 'accepted'
    END
WHERE project_id IS NOT NULL AND status IN ('review', 'done');
CREATE TABLE open_loops (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    task_id TEXT,
    staff_id TEXT,
    cause TEXT NOT NULL CHECK (cause IN ('report_done', 'report_stuck', 'report_needs_input', 'task_unowned')),
    event_seq INTEGER NOT NULL DEFAULT 0,
    summary TEXT NOT NULL DEFAULT '',
    opened_at TEXT NOT NULL,
    reminded_at TEXT,
    closed_at TEXT,
    closed_by TEXT NOT NULL DEFAULT '',
    decision TEXT NOT NULL DEFAULT ''
);
CREATE INDEX open_loops_open ON open_loops(project_id, closed_at);
""")

# Changing the staff harness constraint requires rebuilding its parent table. Foreign-key checks
# are restored immediately after the atomic copy; leaving them on during DROP would cascade every
# member's sessions and task assignments.
MIGRATIONS.append(("""
CREATE TABLE staff_rebuilt (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    color TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL DEFAULT '',
    harness TEXT NOT NULL CHECK (harness IN ('daedalus', 'claude', 'codex', 'cursor', 'grok', 'opencode', 'pi')),
    agent TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    effort TEXT NOT NULL DEFAULT '',
    permission_mode TEXT NOT NULL DEFAULT '',
    env TEXT NOT NULL DEFAULT '' CHECK (env IN ('', 'container', 'host')),
    default_folder_id TEXT REFERENCES project_folders(id) ON DELETE SET NULL,
    isolation TEXT NOT NULL DEFAULT 'worktree' CHECK (isolation IN ('shared', 'worktree', 'readonly')),
    instructions TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    one_off INTEGER NOT NULL DEFAULT 0,
    created_by TEXT NOT NULL CHECK (created_by IN ('operator', 'orchestrator')),
    created_at TEXT NOT NULL,
    archived_at TEXT
);
INSERT INTO staff_rebuilt SELECT * FROM staff;
DROP TABLE staff;
ALTER TABLE staff_rebuilt RENAME TO staff;
CREATE UNIQUE INDEX staff_name ON staff(project_id, name COLLATE NOCASE) WHERE archived_at IS NULL;
ALTER TABLE staff_sessions ADD COLUMN launch_cwd TEXT;
""", True))

MIGRATIONS.append(CONTROL_MIGRATION)
MIGRATIONS.append(ORCHESTRATOR_CONTRACT_MIGRATION)
MIGRATIONS.append(EXTENSION_SCHEMA)
MIGRATIONS.append(EXECUTION_MIGRATION)
MIGRATIONS.append(RESULT_ANCHOR_MIGRATION)
MIGRATIONS.append(RECEIPT_REQUEST_MIGRATION)
MIGRATIONS.append(RUNTIME_SCHEMA)
MIGRATIONS.append(PLANNING_MIGRATION)
MIGRATIONS.append(KNOWLEDGE_INVALIDATION_MIGRATION)
MIGRATIONS.append(LIFECYCLE_MIGRATION)
MIGRATIONS.append(LIFECYCLE_OWNERSHIP_MIGRATION)
MIGRATIONS.append(STAFF_REPORT_MIGRATION)
MIGRATIONS.append(RUNTIME_OBSERVATION_MIGRATION)
MIGRATIONS.append(WORKSPACE_ARCHIVE_MIGRATION)
MIGRATIONS.append(GRANT_LINEAGE_MIGRATION)
MIGRATIONS.append(COMPARISON_MIGRATION)
MIGRATIONS.append(CI_MIGRATION)
MIGRATIONS.append(ISSUE_SYNC_MIGRATION)
MIGRATIONS.append(WATCH_DELIVERY_MIGRATION)
MIGRATIONS.append(INFERENCE_BUDGET_MIGRATION)
MIGRATIONS.append(WATCH_AUTHORITY_MIGRATION)
MIGRATIONS.append(WORKFLOW_SCOPE_MIGRATION)
MIGRATIONS.append(COMPARISON_FUNDING_MIGRATION)
MIGRATIONS.append(CONTRACT_CHANGE_MIGRATION)
MIGRATIONS.append(STAFF_CONTEXT_SCHEMA)
MIGRATIONS.append(RUNTIME_ENTRY_MIGRATION)
MIGRATIONS.append(GOAL_BUDGET_MIGRATION)
MIGRATIONS.append(HISTORICAL_CONTEXT_MIGRATION)
MIGRATIONS.append(PROVIDER_HOLD_MIGRATION)
MIGRATIONS.append(HISTORICAL_BUDGET_MIGRATION)
MIGRATIONS.append(RECURRING_MIGRATION)
MIGRATIONS.append(COORDINATOR_HANDOFF_MIGRATION)
MIGRATIONS.append(RESOURCE_MIGRATION)
MIGRATIONS.append(SCHEDULE_PROPOSAL_MIGRATION)
MIGRATIONS.append(RESOURCE_DISK_MIGRATION)
MIGRATIONS.append(UPDATE_DRAIN_MIGRATION)
MIGRATIONS.append(RUNTIME_HANDOFF_MIGRATION)
MIGRATIONS.append(GOAL_CRITERIA_MIGRATION)
MIGRATIONS.append(SCHEDULE_FILE_PIN_MIGRATION)
MIGRATIONS.append(PHASE_CLOCK_MIGRATION)
MIGRATIONS.append(CAPACITY_MIGRATION)
MIGRATIONS.append(ATTEMPT_FAULT_MIGRATION)
MIGRATIONS.append(RETRY_MIGRATION)
# A generic effect approval gate that nothing ever used. Its table stays in the list so a database
# that already ran it keeps its numbering; the last migration drops it again.
MIGRATIONS.append("""
CREATE TABLE effect_approvals (
    id TEXT PRIMARY KEY,
    effect_id TEXT NOT NULL REFERENCES effect_outbox(id) ON DELETE CASCADE,
    operation_digest TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    target_digest TEXT NOT NULL,
    artifact_revision TEXT NOT NULL,
    scope_json TEXT NOT NULL CHECK(json_valid(scope_json)),
    expires_at TEXT NOT NULL,
    approved_by TEXT NOT NULL,
    revoked_at TEXT,
    receipt_id TEXT NOT NULL REFERENCES operation_receipts(id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
    created_at TEXT NOT NULL,
    UNIQUE(operation_digest, actor_id, target_digest, artifact_revision)
);
CREATE INDEX effect_approvals_by_effect ON effect_approvals(effect_id, revoked_at);
""")
MIGRATIONS.append(CALENDAR_DIAGRAM_MIGRATION)
MIGRATIONS.append(WRITER_CONTAINMENT_MIGRATION)
MIGRATIONS.append("DROP TABLE effect_approvals;")
# The branch head a worker's result was handed in at. The review card diffs one attempt's head
# against the next so a reworked task shows what the rework changed, not only the whole branch
# again; a result from before this column, or one without a branch, keeps NULL.
MIGRATIONS.append("ALTER TABLE result_receipts ADD COLUMN head TEXT;")

BRANCH_BASE_SCHEMA = MIGRATIONS.index(CONTROL_MIGRATION)

# The calendar becomes a planner: calendars with colours and visibility (one local "Personal", one per
# connected account or subscription), series exceptions, reminders, personal tasks. The accounts table
# is rebuilt because its provider constraint has to admit generic CalDAV and read-only ICS feeds; a
# Yandex account becomes a CalDAV account with Yandex's address, since Yandex was only ever a CalDAV
# server with a fixed host. Google's sync token is dropped: it was taken with singleEvents=true, which
# returned every occurrence of a series as its own event, and a token is only valid with the query it
# was issued for, so the next sync reads afresh and the stale per-occurrence rows fall away there.
# Outlook's delta also delivered every occurrence as an event; nothing stored tells an occurrence from
# a single event, so its acknowledged rows are dropped with its cursor and the next sync reads them
# back as series and single events. Rows with a pending local edit stay and are sent as before.
MIGRATIONS.append(("""
CREATE TABLE calendar_accounts_rebuilt (
    id TEXT PRIMARY KEY,
    provider TEXT NOT NULL CHECK (provider IN ('google', 'outlook', 'caldav', 'ics')),
    name TEXT NOT NULL,
    credentials_json TEXT NOT NULL,
    remote_calendar_id TEXT NOT NULL DEFAULT 'primary',
    cursor TEXT NOT NULL DEFAULT '',
    last_sync_at TEXT,
    sync_error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    failures INTEGER NOT NULL DEFAULT 0,
    next_sync_at TEXT
);
INSERT INTO calendar_accounts_rebuilt(id,provider,name,credentials_json,remote_calendar_id,cursor,last_sync_at,sync_error,created_at)
SELECT id,
    CASE provider WHEN 'yandex' THEN 'caldav' ELSE provider END,
    name,
    CASE provider WHEN 'yandex' THEN json_object('server_url', 'https://caldav.yandex.ru', 'username', json_extract(credentials_json, '$.username'), 'password', json_extract(credentials_json, '$.app_password')) ELSE credentials_json END,
    remote_calendar_id,
    CASE provider WHEN 'google' THEN '' WHEN 'outlook' THEN '' ELSE cursor END,
    last_sync_at, sync_error, created_at
FROM calendar_accounts;
DROP TABLE calendar_accounts;
ALTER TABLE calendar_accounts_rebuilt RENAME TO calendar_accounts;
DELETE FROM calendar_events WHERE dirty = '' AND account_id IN (SELECT id FROM calendar_accounts WHERE provider = 'outlook');

CREATE TABLE calendars (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    color TEXT NOT NULL DEFAULT '#4f7cff',
    kind TEXT NOT NULL CHECK (kind IN ('local', 'google', 'outlook', 'caldav', 'ics')),
    account_id TEXT UNIQUE REFERENCES calendar_accounts(id) ON DELETE CASCADE,
    visible INTEGER NOT NULL DEFAULT 1,
    writable INTEGER NOT NULL DEFAULT 1,
    position INTEGER NOT NULL DEFAULT 0,
    default_reminders TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL
);
INSERT INTO calendars(id,name,color,kind,account_id,visible,writable,position,default_reminders,created_at)
VALUES (lower(hex(randomblob(16))), 'Personal', '#4f7cff', 'local', NULL, 1, 1, 0, '[10]', strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now'));
INSERT INTO calendars(id,name,color,kind,account_id,visible,writable,position,default_reminders,created_at)
SELECT lower(hex(randomblob(16))), name,
    CASE provider WHEN 'google' THEN '#34a853' WHEN 'outlook' THEN '#0078d4' ELSE '#fc3f1d' END,
    provider, id, 1, 1, 1 + (SELECT count(*) FROM calendar_accounts AS earlier WHERE earlier.created_at < calendar_accounts.created_at), '[]', created_at
FROM calendar_accounts;

ALTER TABLE calendar_events ADD COLUMN calendar_id TEXT REFERENCES calendars(id) ON DELETE CASCADE;
ALTER TABLE calendar_events ADD COLUMN color TEXT NOT NULL DEFAULT '';
ALTER TABLE calendar_events ADD COLUMN reminders TEXT;
ALTER TABLE calendar_events ADD COLUMN exdates TEXT NOT NULL DEFAULT '[]';
ALTER TABLE calendar_events ADD COLUMN recurrence_end TEXT;
ALTER TABLE calendar_events ADD COLUMN series_id TEXT REFERENCES calendar_events(id) ON DELETE CASCADE;
ALTER TABLE calendar_events ADD COLUMN original_start TEXT;
ALTER TABLE calendar_events ADD COLUMN cancelled INTEGER NOT NULL DEFAULT 0;
ALTER TABLE calendar_events ADD COLUMN conflict TEXT NOT NULL DEFAULT '';
UPDATE calendar_events SET calendar_id = COALESCE(
    (SELECT calendars.id FROM calendars WHERE calendars.account_id = calendar_events.account_id),
    (SELECT calendars.id FROM calendars WHERE calendars.kind = 'local')
);
CREATE INDEX calendar_events_by_calendar ON calendar_events(calendar_id, start_at);
CREATE INDEX calendar_events_series ON calendar_events(start_at) WHERE recurrence != '';
CREATE UNIQUE INDEX calendar_events_override ON calendar_events(series_id, original_start) WHERE series_id IS NOT NULL;

CREATE TABLE calendar_remote_instances (
    account_id TEXT NOT NULL REFERENCES calendar_accounts(id) ON DELETE CASCADE,
    remote_id TEXT NOT NULL,
    event_id TEXT NOT NULL REFERENCES calendar_events(id) ON DELETE CASCADE,
    original_start TEXT NOT NULL,
    PRIMARY KEY (account_id, remote_id)
);
CREATE INDEX calendar_remote_instances_event ON calendar_remote_instances(event_id);

CREATE TABLE calendar_reminders_sent (
    key TEXT PRIMARY KEY,
    fire_at TEXT NOT NULL,
    sent_at TEXT NOT NULL
);
CREATE INDEX calendar_reminders_sent_at ON calendar_reminders_sent(sent_at);

CREATE TABLE planner_lists (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    color TEXT NOT NULL DEFAULT '',
    position INTEGER NOT NULL DEFAULT 0,
    inbox INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX planner_lists_one_inbox ON planner_lists(inbox) WHERE inbox = 1;
INSERT INTO planner_lists(id,name,color,position,inbox,created_at)
VALUES (lower(hex(randomblob(16))), 'Inbox', '', 0, 1, strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now'));
CREATE TABLE planner_tasks (
    id TEXT PRIMARY KEY,
    list_id TEXT NOT NULL REFERENCES planner_lists(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    due_date TEXT,
    due_time TEXT,
    scheduled_start TEXT,
    scheduled_end TEXT,
    duration INTEGER,
    priority INTEGER NOT NULL DEFAULT 0 CHECK (priority BETWEEN 0 AND 3),
    done_at TEXT,
    reminders TEXT NOT NULL DEFAULT '[]',
    recurrence TEXT NOT NULL DEFAULT '',
    position REAL NOT NULL DEFAULT 0,
    version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX planner_tasks_by_list ON planner_tasks(list_id, position);
CREATE INDEX planner_tasks_open ON planner_tasks(done_at, due_date);
CREATE INDEX planner_tasks_scheduled ON planner_tasks(scheduled_start) WHERE scheduled_start IS NOT NULL;
""", True))

async def _diagram_history(conn: aiosqlite.Connection) -> None:
    """Once repaired the labels and sources of the Excalidraw diagrams written before revisions had
    them. The repair went with the Excalidraw code; a database that never ran it holds no diagram that
    needed it."""


MIGRATIONS.append(DataMigration("""
ALTER TABLE diagrams ADD COLUMN updated_by TEXT NOT NULL DEFAULT 'user' CHECK (updated_by IN ('user', 'agent'));
ALTER TABLE diagrams ADD COLUMN preview_svg TEXT NOT NULL DEFAULT '';
ALTER TABLE diagram_revisions ADD COLUMN source TEXT NOT NULL DEFAULT 'user' CHECK (source IN ('user', 'agent'));
ALTER TABLE diagram_revisions ADD COLUMN kind TEXT NOT NULL DEFAULT 'edit' CHECK (kind IN ('create', 'edit', 'restore'));
ALTER TABLE diagram_revisions ADD COLUMN restored_from INTEGER;
ALTER TABLE diagram_revisions ADD COLUMN started_at TEXT;
ALTER TABLE diagram_revisions ADD COLUMN summary_json TEXT NOT NULL DEFAULT '{}';
ALTER TABLE diagram_revisions ADD COLUMN preview_svg TEXT NOT NULL DEFAULT '';
""", _diagram_history))

MAIN_LINE_LATER = (len(MIGRATIONS) - 1, len(MIGRATIONS))
"""The planner's two migrations, which the main line ran right after its two calendar migrations
(its schemas 56 and 57) and which sit at these two positions here; later migrations follow them. A database
from that line has already run them."""

# The secrets the operator hands the agent to use without reading. The value is sealed (AES-GCM, the key in
# the secrets directory, the row's identity as associated data); the rest is what the app lists. No foreign
# key: a scope is a session or a project, and the store drops a secret whose scope is gone when it opens.
# A grant is a coordinator handing one of its chat's secrets to a staff member by name.
MIGRATIONS.append("""
CREATE TABLE operator_secrets (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    scope_kind TEXT NOT NULL CHECK (scope_kind IN ('session', 'project')),
    scope_id TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    sealed BLOB NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_used_at TEXT,
    last_used_by TEXT NOT NULL DEFAULT '',
    uses INTEGER NOT NULL DEFAULT 0,
    UNIQUE (scope_kind, scope_id, name)
);
CREATE TABLE operator_secret_grants (
    secret_id TEXT NOT NULL REFERENCES operator_secrets(id) ON DELETE CASCADE,
    staff_id TEXT NOT NULL,
    granted_by TEXT NOT NULL,
    granted_at TEXT NOT NULL,
    PRIMARY KEY (secret_id, staff_id)
);
""")


def _chat_or_project(db: Database) -> DataMigration:
    """Build the migration that settles which projects are chats and which are projects.

    The rule is "one chat is a chat, two are a project": a chat's scratch project (``ephemeral``)
    becomes an ordinary project once it holds a second top-level session, and keeps that for good.
    Before the rule, a second chat changed nothing, and an older chat's own project was marked
    ephemeral only at the moment its chat was deleted, so many still carry ``false`` and would be
    listed as projects. This marks each side once, by the same tests the running code now uses:

    * an ephemeral project (not a system one) with two or more top-level sessions is a project;
    * a project that is plainly one chat's scratch — its id is its one top-level session's, it has
      one folder, that folder is the installation's own (inside the managed workspaces folder) or a
      host chat's, and it has no orchestrator — is marked ephemeral.

    A project made from a folder a chat was started in has an id of its own and is left as it is: it
    may be a folder of the operator's that they think of as a project. Top-level is the rule
    ``ProjectStore.summary`` counts by (``top_level_sessions``), with every session id known.
    """
    managed_root = Path(os.path.normpath(db.workspaces_dir.expanduser()))

    def host_chat(path: Path, session_id: str) -> bool:
        # The shape ``host_chat_path`` in daedalus/host/session_runner.py tests; that module is the
        # whole session runner and imports the stores, so the four conditions are repeated here.
        return path.is_absolute() and path.name == session_id and path.parent.name == "chats" and path.parent.parent.name == "daedalus"

    async def step(conn: aiosqlite.Connection) -> None:
        from daedalus.stores.projects import _is_managed, top_level_sessions  # Lazy: the store imports this module.

        sessions = await (await conn.execute("SELECT id, project_id, metadata FROM sessions")).fetchall()
        top_level = top_level_sessions((r["id"], r["project_id"], r["metadata"]) for r in sessions)
        counts: dict[str, int] = {}
        for owner in top_level.values():
            counts[owner] = counts.get(owner, 0) + 1
        folders: dict[str, list[str]] = {}
        for row in await (await conn.execute("SELECT project_id, path FROM project_folders")).fetchall():
            folders.setdefault(row["project_id"], []).append(str(row["path"]))
        projects = await (await conn.execute(
            "SELECT id, json_extract(settings, '$.ephemeral') AS ephemeral,"
            " json_extract(settings, '$.orchestrator.enabled') AS orchestrator FROM projects"
            " WHERE system = '' AND json_valid(settings)"
        )).fetchall()
        for project in projects:
            pid = project["id"]
            if project["ephemeral"] in (1, True):
                if counts.get(pid, 0) >= 2:
                    await conn.execute("UPDATE projects SET settings = json_set(settings, '$.ephemeral', json('false')) WHERE id = ?", (pid,))
                continue
            paths = folders.get(pid, [])
            # Its one top-level session is the chat it was made for: the one whose id it took.
            if counts.get(pid, 0) != 1 or top_level.get(pid) != pid or len(paths) != 1 or project["orchestrator"] in (1, True):
                continue
            path = Path(paths[0])
            if _is_managed(path, managed_root) or host_chat(path, pid):
                await conn.execute("UPDATE projects SET settings = json_set(settings, '$.ephemeral', json('true')) WHERE id = ?", (pid,))

    return DataMigration("", step)


MIGRATIONS.append(_chat_or_project)

# Sessions brought in from other agent programs: which session of which program each Daedalus session
# continues, so a second import of it offers to pull in what is new instead of making a duplicate, and
# where in the program's file the last import stopped. Deleting the Daedalus session forgets the link.
MIGRATIONS.append("""
CREATE TABLE IF NOT EXISTS session_imports (
    harness TEXT NOT NULL,
    ext_id TEXT NOT NULL,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    cwd TEXT NOT NULL,
    cursor TEXT NOT NULL DEFAULT '',
    imported_at TEXT NOT NULL,
    refreshed_at TEXT,
    PRIMARY KEY (harness, ext_id)
);
CREATE INDEX IF NOT EXISTS session_imports_session ON session_imports(session_id);
""")

# A project or a chat pinned to the top of the sidebar, and since when: the time is the block's order,
# newest first. A chat is pinned by its scratch project, so the pin survives the chat becoming a
# project and leaves with the project's row. A table of its own rather than a key of the project's
# settings: every write to ``projects`` raises its revision, and a pin is not a change to the project.
MIGRATIONS.append("""
CREATE TABLE IF NOT EXISTS project_pins (
    project_id TEXT PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
    pinned_at TEXT NOT NULL
);
""")

async def _all_jobs_kept(conn: aiosqlite.Connection) -> None:
    """Background job records move from ``host_jobs:<session>`` to ``jobs:<session>`` and say where they ran.

    Only host jobs were kept across a restart, so a job of the bot's own process that a restart ended
    was never reported at all. Every job is kept now, and a record names its machine."""
    rows = await (await conn.execute("SELECT key, value FROM kv WHERE key LIKE 'host\\_jobs:%' ESCAPE '\\'")).fetchall()
    for key, value in rows:
        try:
            records = json.loads(value)
        except (TypeError, ValueError):
            records = []
        moved = [{**record, "where": "host"} for record in records if isinstance(record, dict)] if isinstance(records, list) else []
        await conn.execute("DELETE FROM kv WHERE key = ?", (key,))
        if moved:
            await conn.execute("INSERT OR REPLACE INTO kv (key, value) VALUES (?, ?)", ("jobs:" + key.removeprefix("host_jobs:"), json.dumps(moved)))


MIGRATIONS.append(DataMigration("", _all_jobs_kept))

# What a custom page keeps for itself through its storage API: small shared values under keys it
# names. A page's files live in the state volume, not here; this is the part a page writes while it
# runs, so it needs the database's transactions rather than a file rewritten on every change. No
# foreign key: a page is a folder, not a row, and removing a page deletes its keys by slug.
MIGRATIONS.append("""
CREATE TABLE IF NOT EXISTS page_storage (
    slug TEXT NOT NULL,
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (slug, key)
);
""")

CALENDAR_ENTRY_COLUMNS = (
    ("type_id", "TEXT"),
    ("type_version", "INTEGER"),
    ("fields_json", "TEXT NOT NULL DEFAULT '{}'"),
    ("blocks_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("status", "TEXT NOT NULL DEFAULT 'planned' CHECK (status IN ('planned', 'done', 'skipped', 'cancelled'))"),
    ("tags_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("group_id", "TEXT REFERENCES calendar_groups(id) ON DELETE SET NULL"),
    ("links_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("synced_description", "TEXT"),
)


async def _calendar_entries(conn: aiosqlite.Connection) -> None:
    """Add the entry columns that are missing and seed the starter types.

    Column by column, because a database rolled back to an earlier schema version (as the
    migration tests do, and as a restore over a newer file would) runs this again over columns
    it already has, and a bare ADD COLUMN would then fail the whole start.
    """
    from daedalus.stores.calendar_blocks import STARTER_TYPES, check_type  # Lazy: no store logic at import.

    present = {row[1] for row in await (await conn.execute("PRAGMA table_info(calendar_events)")).fetchall()}
    for name, declaration in CALENDAR_ENTRY_COLUMNS:
        if name not in present:
            await conn.execute(f"ALTER TABLE calendar_events ADD COLUMN {name} {declaration}")
    await conn.execute("CREATE INDEX IF NOT EXISTS calendar_events_group ON calendar_events(group_id) WHERE group_id IS NOT NULL")
    await conn.execute("CREATE INDEX IF NOT EXISTS calendar_events_type ON calendar_events(type_id) WHERE type_id IS NOT NULL")
    if "synced_description" not in present:
        await conn.execute("UPDATE calendar_events SET synced_description = description WHERE account_id IS NOT NULL AND remote_id IS NOT NULL")
    stamp = datetime.now(UTC).isoformat()
    for type_id, body in STARTER_TYPES.items():
        definition = check_type(body, type_id)
        await conn.execute(
            "INSERT OR IGNORE INTO calendar_types(id, name, version, owner, definition_json, created_at, updated_at) VALUES (?, ?, 1, 'user', ?, ?, ?)",
            (type_id, definition["name"], json.dumps(definition, ensure_ascii=False), stamp, stamp),
        )


# Structured calendar entries. An event gains a type (a row of ``calendar_types``, made by the operator
# or an agent), typed field values, an ordered list of blocks (checklists, tables, steps…), a status,
# tags, links and a group that plans of several events share. Each JSON column is the event's own
# copy: a type deleted or changed later leaves the values recorded under it in place. A group that is
# deleted with ``keep`` lets its events go (``ON DELETE SET NULL``). The history is the journal of who
# changed what (the operator or an agent's session), and ``calendar_hooks`` is the outbox of
# transitions (a checklist finished, a status changed, a plan done) written in the same transaction as
# the change, so a transition is recorded exactly once whatever happens to the process after it.
# ``synced_description`` is the description as a connected calendar last held it: a remote copy that
# still reads the same has not been edited there, so the blocks written into it are not read back.
MIGRATIONS.append(DataMigration("""
CREATE TABLE IF NOT EXISTS calendar_types (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    owner TEXT NOT NULL DEFAULT 'user',
    definition_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS calendar_groups (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    icon TEXT NOT NULL DEFAULT '',
    color TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    blocks_json TEXT NOT NULL DEFAULT '[]',
    created_by TEXT NOT NULL DEFAULT 'operator',
    archived INTEGER NOT NULL DEFAULT 0,
    hidden INTEGER NOT NULL DEFAULT 0,
    completed_at TEXT,
    version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS calendar_event_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL REFERENCES calendar_events(id) ON DELETE CASCADE,
    at TEXT NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    block_id TEXT,
    item_id TEXT,
    summary TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS calendar_event_history_event ON calendar_event_history(event_id, id);
CREATE TABLE IF NOT EXISTS calendar_hooks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL CHECK (kind IN ('checklist.completed', 'event.status_changed', 'group.completed')),
    event_id TEXT,
    group_id TEXT,
    detail_json TEXT NOT NULL DEFAULT '{}',
    at TEXT NOT NULL,
    delivered_at TEXT
);
CREATE INDEX IF NOT EXISTS calendar_hooks_pending ON calendar_hooks(id) WHERE delivered_at IS NULL;
""", _calendar_entries))

# The auto-review's decisions (``daedalus/host/action_rules.py``): what was reviewed, the verdict and
# why, for Settings → Approvals. No foreign key to the session: the log outlives a deleted session, which
# is when "what did it send, and who let it" is asked.
MIGRATIONS.append("""
CREATE TABLE IF NOT EXISTS action_reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    session_id TEXT NOT NULL,
    run_id TEXT NOT NULL DEFAULT '',
    tool TEXT NOT NULL,
    category TEXT NOT NULL,
    level TEXT NOT NULL,
    verdict TEXT NOT NULL CHECK (verdict IN ('allow', 'block', 'ask')),
    reason TEXT NOT NULL DEFAULT '',
    failed INTEGER NOT NULL DEFAULT 0,
    summary TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    elapsed_ms INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS action_reviews_at ON action_reviews(at);
""")

# Sign-ins the operator saved from the private login form, one per site: the username and password
# sealed together as the operator's secrets are (same key, the row's identity as associated data). Apart
# from ``operator_secrets`` because these are never the agent's to use: no placeholder, no variable, no
# file, only the daemon's typing after the operator said yes.
MIGRATIONS.append("""
CREATE TABLE IF NOT EXISTS saved_logins (
    id TEXT PRIMARY KEY,
    site TEXT NOT NULL UNIQUE,
    sealed BLOB NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_used_at TEXT,
    uses INTEGER NOT NULL DEFAULT 0
);
""")

# The companion: its goals, its activity log, and the voice concierge's rows renamed to it.
MIGRATIONS.append(COMPANION_MIGRATION)

async def _window_pairing(conn: aiosqlite.Connection) -> None:
    """Mark the pairing codes the desktop launcher mints for its own window.

    Checked first because a database restored over a newer file runs this again over a column it
    already has, and a bare ADD COLUMN would then fail the whole start."""
    present = {row[1] for row in await (await conn.execute("PRAGMA table_info(pairing_codes)")).fetchall()}
    if "for_window" not in present:
        await conn.execute("ALTER TABLE pairing_codes ADD COLUMN for_window INTEGER NOT NULL DEFAULT 0")


# Two-factor sign-in replaces passkeys. The secret is sealed with the operator secrets' key (the
# database alone opens nothing), recovery codes are digests, and ``last_step`` is the step of the last
# code accepted, so no code is good twice. ``enabled_at`` is NULL while an enrolment waits for its
# first code. A pairing code marked ``for_window`` was minted by the desktop launcher for the window it
# runs beside, and is not asked for the second factor: whoever can mint one already runs commands
# inside the installation, where a code would protect nothing.
MIGRATIONS.append(DataMigration("""
DROP TABLE IF EXISTS passkeys;
CREATE TABLE IF NOT EXISTS two_factor (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    sealed BLOB NOT NULL,
    enabled_at TEXT,
    last_step INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS two_factor_recovery (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code_hash TEXT NOT NULL UNIQUE,
    used_at TEXT
);
""", _window_pairing))

# What the operator entered into a widget an agent put into an answer (``daedalus/host/widgets.py``):
# per session and per widget, the widget being the tool call that drew it. The session takes its
# widgets' values with it; the page a widget was promoted to keeps a copy of its own.
MIGRATIONS.append("""
CREATE TABLE IF NOT EXISTS widget_storage (
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    widget_id TEXT NOT NULL,
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (session_id, widget_id, key)
);
""")

async def _workflow_skill(conn: aiosqlite.Connection) -> None:
    """Add the column only where it is missing: a test that replays the migrations from an earlier
    version runs this one again over a table that already has it, and SQLite has no ADD COLUMN IF NOT
    EXISTS to say so in SQL."""
    cursor = await conn.execute("PRAGMA table_info(browser_workflows)")
    columns = {row[1] for row in await cursor.fetchall()}
    await cursor.close()
    if "skill" not in columns:
        await conn.execute("ALTER TABLE browser_workflows ADD COLUMN skill TEXT NOT NULL DEFAULT ''")


# The skill a recording of the operator's steps was saved as, so the app stops offering a recording that
# already became one; "" for one that has not.
MIGRATIONS.append(DataMigration("", _workflow_skill))



async def _memory_categories(conn: aiosqlite.Connection) -> None:
    """Every memory record gets a category in its ``kind`` and topics in its metadata.

    The categories come from the old kind where it names one (a preference stays a preference, a
    skill or a lesson becomes a procedure, a decision a project) and from cue words otherwise; the
    topics from the words the records share, so records about one thing land under one heading.
    Word lists only — a migration may not wait on a model. A record that already has a category
    and topics is left as it is, which is what makes a second run change nothing."""
    rows = await (await conn.execute("SELECT tenant_id, id, record FROM memory_records")).fetchall()
    parsed: list[tuple[str, str, dict[str, Any]]] = []
    for tenant_id, memory_id, raw in rows:
        try:
            record = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if isinstance(record, dict):
            parsed.append((tenant_id, memory_id, record))
    vocabulary = corpus_vocabulary(str(record.get("text") or "") for _, _, record in parsed)
    for tenant_id, memory_id, record in parsed:
        metadata = record.get("metadata") if isinstance(record.get("metadata"), dict) else {}
        kind = str(record.get("kind") or "")
        if kind in CATEGORIES and normalise_topics(metadata.get("topics")):
            continue
        text = str(record.get("text") or "")
        record["kind"] = kind if kind in CATEGORIES and kind != "fact" else guess_category(text, kind)
        record["metadata"] = {**metadata, "topics": normalise_topics(metadata.get("topics")) or infer_topics(text, vocabulary)}
        await conn.execute("UPDATE memory_records SET record = ? WHERE tenant_id = ? AND id = ?", (json.dumps(record, ensure_ascii=False), tenant_id, memory_id))


# Memory gains categories and topics (written into each record by the step), the journal of the
# changes made to it — merges, edits, automatic tidying — holding the records as they were so each
# can be undone, and the suggestions the background tidying was not sure enough to apply. The
# fingerprint names a suggestion's records and their texts: a dismissed one is not offered again
# until one of its records says something new.
MIGRATIONS.append(DataMigration("""
CREATE TABLE IF NOT EXISTS memory_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id TEXT NOT NULL,
    at TEXT NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    before_json TEXT NOT NULL,
    after_json TEXT NOT NULL DEFAULT '[]',
    undone_at TEXT
);
CREATE INDEX IF NOT EXISTS memory_history_recent ON memory_history(tenant_id, id);
CREATE TABLE IF NOT EXISTS memory_suggestions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('duplicate', 'contradiction')),
    memory_ids TEXT NOT NULL,
    fingerprint TEXT NOT NULL UNIQUE,
    keep_id TEXT NOT NULL,
    proposed_text TEXT NOT NULL,
    score REAL NOT NULL DEFAULT 0,
    reason TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'applied', 'dismissed', 'stale')),
    created_at TEXT NOT NULL,
    decided_at TEXT
);
CREATE INDEX IF NOT EXISTS memory_suggestions_open ON memory_suggestions(tenant_id, status);
""", _memory_categories))

# Side questions: any working session may leave the operator a question that does not stop it, and
# it waits in the same list as an orchestrator's. Such a row belongs to the session that asked
# (``session_id``) and to no project, so no project's list, count or orchestrator ever reads it; it
# goes when its session is deleted. The table is rebuilt because SQLite cannot widen the origin's
# CHECK in place.
MIGRATIONS.append(("""
CREATE TABLE asks_rebuilt (
    id TEXT PRIMARY KEY,
    short_id TEXT NOT NULL,
    project_id TEXT REFERENCES projects(id) ON DELETE CASCADE,
    origin TEXT NOT NULL CHECK (origin IN ('staff', 'orchestrator', 'dispatcher', 'session')),
    kind TEXT NOT NULL CHECK (kind IN ('question', 'permission', 'folder', 'project')),
    staff_id TEXT REFERENCES staff(id) ON DELETE CASCADE,
    staff_session_id TEXT REFERENCES staff_sessions(id) ON DELETE SET NULL,
    task_id TEXT REFERENCES board_tasks(id) ON DELETE SET NULL,
    request_ref TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL,
    detail_json TEXT NOT NULL DEFAULT '{}',
    routed_to TEXT NOT NULL CHECK (routed_to IN ('orchestrator', 'operator')),
    suggestion TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    routed_at TEXT NOT NULL,
    resolved_at TEXT,
    resolved_by TEXT CHECK (resolved_by IN ('orchestrator', 'operator', 'staff', 'system')),
    resolution_json TEXT NOT NULL DEFAULT '{}',
    dispatch_id TEXT REFERENCES dispatches(id) ON DELETE SET NULL,
    title TEXT NOT NULL DEFAULT '',
    origin_contract_revision INTEGER,
    answered_contract_revision INTEGER,
    session_id TEXT REFERENCES sessions(id) ON DELETE CASCADE
);
INSERT INTO asks_rebuilt(id, short_id, project_id, origin, kind, staff_id, staff_session_id, task_id, request_ref, text, detail_json,
                         routed_to, suggestion, created_at, routed_at, resolved_at, resolved_by, resolution_json, dispatch_id, title,
                         origin_contract_revision, answered_contract_revision)
SELECT id, short_id, project_id, origin, kind, staff_id, staff_session_id, task_id, request_ref, text, detail_json,
       routed_to, suggestion, created_at, routed_at, resolved_at, resolved_by, resolution_json, dispatch_id, title,
       origin_contract_revision, answered_contract_revision
FROM asks;
DROP TABLE asks;
ALTER TABLE asks_rebuilt RENAME TO asks;
CREATE INDEX asks_open ON asks(project_id, resolved_at, routed_to);
CREATE UNIQUE INDEX asks_short_id_open ON asks(short_id) WHERE resolved_at IS NULL;
CREATE INDEX asks_by_dispatch ON asks(dispatch_id) WHERE dispatch_id IS NOT NULL;
CREATE INDEX asks_by_session ON asks(session_id, resolved_at) WHERE session_id IS NOT NULL;
""", True))

async def _route_home(conn: aiosqlite.Connection) -> None:
    """Checked first: a database restored over a newer file runs this again over a column it already
    has, and a bare ADD COLUMN would then fail the whole start."""
    present = {row[1] for row in await (await conn.execute("PRAGMA table_info(staff)")).fetchall()}
    if "route_home" not in present:
        await conn.execute("ALTER TABLE staff ADD COLUMN route_home TEXT")


# A member's runtime route: every launch the project's route chose is recorded under its operation id
# before the launch is queued, so a repeated command is answered from the record and never launches
# twice, and a launch the host lost mid-way is reported rather than tried again. ``route_home`` keeps a
# member's own runtime and settings while a fallback runs it on another, so the next launch tries its
# own runtime first again.
MIGRATIONS.append(DataMigration("""
CREATE TABLE IF NOT EXISTS launch_routes (
    operation_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    task_id TEXT REFERENCES board_tasks(id) ON DELETE SET NULL,
    staff_id TEXT REFERENCES staff(id) ON DELETE SET NULL,
    actor_id TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL CHECK (state IN ('claimed', 'accepted', 'handoff_required', 'no_runtime', 'refused', 'admission_unknown')),
    selected_harness TEXT NOT NULL DEFAULT '',
    selected_model TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    attempts_json TEXT NOT NULL DEFAULT '[]',
    result_json TEXT NOT NULL DEFAULT '{}',
    claim_token TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS launch_routes_by_task ON launch_routes(task_id, created_at);
CREATE INDEX IF NOT EXISTS launch_routes_claimed ON launch_routes(state) WHERE state = 'claimed';
""", _route_home))

# A project's declared environment and how its last preparation ended (stores/project_environment.py).
# One row per project that has a spec; a project with none has no row and behaves as before. The
# attempt counter is what a finishing preparation compares against, so a restart that failed the
# attempt and a new Prepare that started another cannot be overwritten by the old one's end.
MIGRATIONS.append("""
CREATE TABLE IF NOT EXISTS project_environments (
    project_id TEXT PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
    spec_json TEXT NOT NULL DEFAULT '{}',
    state TEXT NOT NULL DEFAULT 'unprepared' CHECK (state IN ('unprepared', 'preparing', 'ready', 'failed')),
    attempt INTEGER NOT NULL DEFAULT 0,
    attempt_hash TEXT NOT NULL DEFAULT '',
    prepared_hash TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    log TEXT NOT NULL DEFAULT '',
    setup_session_id TEXT NOT NULL DEFAULT '',
    started_at TEXT,
    finished_at TEXT,
    updated_at TEXT NOT NULL
);
""")

# How the operator writes, learned from their own messages a few at a time: one summary per tenant,
# and the transcript position up to which their messages have been read into it.
MIGRATIONS.append("""
CREATE TABLE IF NOT EXISTS user_style (
    tenant_id TEXT PRIMARY KEY,
    summary TEXT NOT NULL DEFAULT '',
    through_seq INTEGER NOT NULL DEFAULT 0,
    learned INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);
""")

# Autopilot: what the judge decided at the end of each run of a session with autopilot on. One row
# per run, so a run is judged once; ``admission_key`` is the input receipt a continuation or an
# answered choice is admitted under, written before the run is started, so a double tap or a replay
# after a restart finds the receipt instead of sending a second turn. The options of a choice keep
# their next goals here and nowhere the app reads.
MIGRATIONS.append("""
CREATE TABLE IF NOT EXISTS autopilot_decisions (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    run_id TEXT NOT NULL,
    anchor_seq INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL CHECK (state IN ('judging', 'skipped', 'abandoned', 'notified', 'asking', 'admitting', 'admitted', 'closed')),
    verdict TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    detail_json TEXT NOT NULL DEFAULT '{}',
    ask_id TEXT,
    admission_key TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (session_id, run_id)
);
CREATE INDEX IF NOT EXISTS autopilot_decisions_by_session ON autopilot_decisions(session_id, created_at);
CREATE UNIQUE INDEX IF NOT EXISTS autopilot_decisions_by_key ON autopilot_decisions(admission_key) WHERE admission_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS autopilot_decisions_by_ask ON autopilot_decisions(ask_id) WHERE ask_id IS NOT NULL;
""")

# Samples of the subscription quota windows the CLIs and the key proxy report, kept a little over a
# week (the longest window) so a burn rate and a time to exhaustion can be read from them.
MIGRATIONS.append("""
CREATE TABLE IF NOT EXISTS quota_samples (
    account TEXT NOT NULL,
    window_name TEXT NOT NULL,
    sampled_at TEXT NOT NULL,
    used_percent REAL NOT NULL,
    resets_at TEXT,
    window_seconds INTEGER,
    source TEXT NOT NULL CHECK (source IN ('keyproxy', 'cli')),
    PRIMARY KEY (account, window_name, sampled_at)
);
CREATE INDEX IF NOT EXISTS quota_samples_by_time ON quota_samples(sampled_at);
""")

# A staff session may be ``suspended``: its idle CLI stopped to free memory, its native session kept
# for the next launch. The status is a column constraint, so the table is rebuilt; foreign keys are
# off for the copy, since a DROP with them on would cascade every message, request and attempt that
# names a session.
MIGRATIONS.append(("""
CREATE TABLE staff_sessions_rebuilt (
    id TEXT PRIMARY KEY,
    staff_id TEXT NOT NULL REFERENCES staff(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN ('daedalus', 'cli')),
    session_id TEXT REFERENCES sessions(id) ON DELETE SET NULL,
    terminal_id TEXT,
    cli_session_id TEXT,
    transcript_ref TEXT,
    task_id TEXT REFERENCES board_tasks(id) ON DELETE SET NULL,
    status TEXT NOT NULL DEFAULT 'starting' CHECK (status IN ('starting', 'working', 'turn_done_unseen', 'idle', 'question', 'permission', 'error', 'exited', 'no_signal', 'suspended')),
    waiting_for TEXT NOT NULL DEFAULT '',
    status_at TEXT NOT NULL,
    last_signal_at TEXT,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    end_reason TEXT NOT NULL DEFAULT '',
    predecessor_id TEXT REFERENCES staff_sessions(id) ON DELETE SET NULL,
    folder_id TEXT REFERENCES project_folders(id) ON DELETE SET NULL,
    worktree_path TEXT,
    branch TEXT,
    base_ref TEXT,
    pause_requested INTEGER NOT NULL DEFAULT 0,
    team_token_hash TEXT NOT NULL DEFAULT '',
    usage_json TEXT NOT NULL DEFAULT '{}',
    launch_cwd TEXT
);
INSERT INTO staff_sessions_rebuilt(id, staff_id, kind, session_id, terminal_id, cli_session_id, transcript_ref, task_id,
                                   status, waiting_for, status_at, last_signal_at, started_at, ended_at, end_reason,
                                   predecessor_id, folder_id, worktree_path, branch, base_ref, pause_requested,
                                   team_token_hash, usage_json, launch_cwd)
SELECT id, staff_id, kind, session_id, terminal_id, cli_session_id, transcript_ref, task_id,
       status, waiting_for, status_at, last_signal_at, started_at, ended_at, end_reason,
       predecessor_id, folder_id, worktree_path, branch, base_ref, pause_requested,
       team_token_hash, usage_json, launch_cwd
FROM staff_sessions;
DROP TABLE staff_sessions;
ALTER TABLE staff_sessions_rebuilt RENAME TO staff_sessions;
CREATE UNIQUE INDEX staff_sessions_live ON staff_sessions(staff_id) WHERE ended_at IS NULL;
CREATE INDEX staff_sessions_by_session ON staff_sessions(session_id);
""", True))

# Who is editing which file now, for agents sharing one folder: short leases per (file, agent) and
# the signature of the last roster note each agent was shown (stores/edit_board.py).
MIGRATIONS.append(EDIT_BOARD_SCHEMA)

# Speculative attempts at one board task: the exploration and each of its attempts are written
# before anything is launched, so a restart finds what was in flight and reports it instead of
# launching it again. An open exploration holds its budget against the project's goal budget.
MIGRATIONS.append(EXPLORATION_MIGRATION)

async def _removed_cards(conn: aiosqlite.Connection) -> None:
    """A card the operator removed from the board. The row cannot be deleted once it has results,
    attempts or reports, which live in append-only tables, so removal is a mark every list honours.
    Checked first, like every added column: a later migration run again must not fail on it."""
    present = {row[1] for row in await (await conn.execute("PRAGMA table_info(board_tasks)")).fetchall()}
    if "removed_at" not in present:
        await conn.execute("ALTER TABLE board_tasks ADD COLUMN removed_at TEXT")


MIGRATIONS.append(DataMigration("SELECT 1;", _removed_cards))


async def _live_worker_grants(conn: aiosqlite.Connection) -> None:
    """Report rights of workers still at their cards, which a day's expiry had already cut off: they
    now last as long as the launch approval they come from, a year at most, and still die with
    their session. Run again it changes nothing, since a grant renewed once is no longer expired."""
    await conn.execute(
        "UPDATE actor_grants SET expires_at = coalesce("
        " (SELECT p.expires_at FROM actor_grants p WHERE p.id = actor_grants.parent_grant_id),"
        " strftime('%Y-%m-%dT%H:%M:%f+00:00','now','+365 days'))"
        " WHERE staff_session_id IS NOT NULL AND revoked_at IS NULL"
        " AND expires_at <= strftime('%Y-%m-%dT%H:%M:%f+00:00','now')"
        " AND EXISTS (SELECT 1 FROM staff_sessions s WHERE s.id = actor_grants.staff_session_id AND s.ended_at IS NULL)")


MIGRATIONS.append(DataMigration("SELECT 1;", _live_worker_grants))


def _sealed_checkpoint_stores(db: Database) -> DataMigration:
    """The workspaces' snapshot stores move from ``<workspace>/.checkpoints`` into the sealed state
    directory beside this file. In the workspace a store was a git directory the agent could write,
    and git ran a hook or an ``fsmonitor`` planted there as the host at the next snapshot.

    Every workspace a session names is asked, and every folder of the managed workspaces root; a
    workspace that cannot be reached now (a project's disk not mounted) keeps its old store and
    starts a fresh one. Run again it moves nothing, since nothing is left to move."""

    async def step(conn: aiosqlite.Connection) -> None:
        rows = await (await conn.execute(SESSION_WORKSPACES_SQL)).fetchall()
        workspaces = [session_workspace(row, db.workspaces_dir) for row in rows]
        if db.workspaces_dir.is_dir():
            workspaces.extend(entry for entry in sorted(db.workspaces_dir.iterdir()) if entry.is_dir())
        moved = await asyncio.to_thread(move_workspace_stores, workspaces, db.path.parent / "checkpoints")
        if moved:
            logger.info("moved %d checkpoint store(s) out of their workspaces", len(moved))

    return DataMigration("SELECT 1;", step)


MIGRATIONS.append(_sealed_checkpoint_stores)

# An answer carries any file, not only a picture, clip or sound: AttachMedia keeps a document, a
# spreadsheet or an archive as an item of kind 'file', drawn as a card in the answer. SQLite cannot
# widen a CHECK in place, so the table is rebuilt with every row and its index.
MIGRATIONS.append(("""
CREATE TABLE media_items_rebuilt (
    id TEXT PRIMARY KEY,
    presentation_id TEXT NOT NULL REFERENCES media_presentations(id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL,
    blob_ref TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('image', 'animation', 'video', 'audio', 'file')),
    mime_type TEXT NOT NULL,
    filename TEXT NOT NULL,
    byte_size INTEGER NOT NULL,
    width INTEGER,
    height INTEGER,
    alt TEXT NOT NULL DEFAULT '',
    caption TEXT NOT NULL DEFAULT '',
    source_url TEXT NOT NULL DEFAULT '',
    UNIQUE(presentation_id, ordinal)
);
INSERT INTO media_items_rebuilt(id, presentation_id, ordinal, blob_ref, kind, mime_type, filename, byte_size, width, height, alt, caption, source_url)
SELECT id, presentation_id, ordinal, blob_ref, kind, mime_type, filename, byte_size, width, height, alt, caption, source_url FROM media_items;
DROP TABLE media_items;
ALTER TABLE media_items_rebuilt RENAME TO media_items;
CREATE INDEX media_items_by_blob ON media_items(blob_ref);
""", True))

# The operator's own Chrome is a third browser environment, ``user``: the browser tables take it. A
# CHECK cannot be widened in place in SQLite, so the four tables are rebuilt with every column they
# carry now (two gained columns by ALTER since they were made). Nothing refers to them by a foreign
# key and no trigger watches them, so the rows move as they are and the indexes are made again.
MIGRATIONS.append("""
CREATE TABLE browsers_rebuilt (
    id TEXT NOT NULL,
    env TEXT NOT NULL CHECK (env IN ('container', 'host', 'user')),
    profile TEXT NOT NULL,
    pid INTEGER,
    status TEXT NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'exited', 'lost')),
    reason TEXT NOT NULL DEFAULT '',
    chromium_version TEXT NOT NULL DEFAULT '',
    daemon_instance TEXT NOT NULL DEFAULT '',
    started_at TEXT NOT NULL,
    exited_at TEXT,
    PRIMARY KEY (env, id)
);
INSERT INTO browsers_rebuilt SELECT id, env, profile, pid, status, reason, chromium_version, daemon_instance, started_at, exited_at FROM browsers;
DROP TABLE browsers;
ALTER TABLE browsers_rebuilt RENAME TO browsers;
CREATE INDEX browsers_by_status ON browsers(status);
CREATE TABLE browser_profiles_rebuilt (
    id TEXT NOT NULL,
    env TEXT NOT NULL CHECK (env IN ('container', 'host', 'user')),
    scope TEXT NOT NULL CHECK (scope IN ('project', 'session', 'staff', 'ephemeral')),
    project_id TEXT,
    session_id TEXT,
    staff_id TEXT,
    created_at TEXT NOT NULL,
    last_used_at TEXT NOT NULL,
    PRIMARY KEY (env, id)
);
INSERT INTO browser_profiles_rebuilt SELECT id, env, scope, project_id, session_id, staff_id, created_at, last_used_at FROM browser_profiles;
DROP TABLE browser_profiles;
ALTER TABLE browser_profiles_rebuilt RENAME TO browser_profiles;
CREATE TABLE browser_groups_rebuilt (
    id TEXT PRIMARY KEY,
    env TEXT NOT NULL CHECK (env IN ('container', 'host', 'user')),
    profile TEXT NOT NULL,
    browser_id TEXT NOT NULL DEFAULT '',
    owner_kind TEXT NOT NULL CHECK (owner_kind IN ('session', 'staff')),
    owner_id TEXT NOT NULL,
    project_id TEXT,
    session_id TEXT,
    staff_id TEXT,
    fresh INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed', 'lost')),
    close_reason TEXT NOT NULL DEFAULT '',
    control_owner TEXT NOT NULL DEFAULT 'agent' CHECK (control_owner IN ('agent', 'human', 'paused')),
    control_reason TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    tabs INTEGER NOT NULL DEFAULT 0,
    daemon_instance TEXT NOT NULL DEFAULT '',
    created_by TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    last_activity_at TEXT NOT NULL,
    closed_at TEXT,
    needs_json TEXT,
    last_action_json TEXT
);
INSERT INTO browser_groups_rebuilt SELECT id, env, profile, browser_id, owner_kind, owner_id, project_id, session_id, staff_id, fresh, status, close_reason, control_owner,
    control_reason, url, title, tabs, daemon_instance, created_by, created_at, last_activity_at, closed_at, needs_json, last_action_json FROM browser_groups;
DROP TABLE browser_groups;
ALTER TABLE browser_groups_rebuilt RENAME TO browser_groups;
CREATE INDEX browser_groups_by_owner ON browser_groups(owner_kind, owner_id);
CREATE INDEX browser_groups_by_session ON browser_groups(session_id);
CREATE INDEX browser_groups_by_staff ON browser_groups(staff_id);
CREATE INDEX browser_groups_by_project ON browser_groups(project_id);
CREATE INDEX browser_groups_by_status ON browser_groups(status, env);
CREATE TABLE browser_workflows_rebuilt (
    id TEXT PRIMARY KEY,
    group_id TEXT NOT NULL,
    env TEXT NOT NULL CHECK (env IN ('container', 'host', 'user')),
    project_id TEXT,
    session_id TEXT,
    staff_id TEXT,
    status TEXT NOT NULL DEFAULT 'recording' CHECK (status IN ('recording', 'stopped')),
    values_mode TEXT NOT NULL DEFAULT 'slots' CHECK (values_mode IN ('slots', 'literal')),
    stop_reason TEXT NOT NULL DEFAULT '',
    start_url TEXT NOT NULL DEFAULT '',
    start_title TEXT NOT NULL DEFAULT '',
    steps_json TEXT NOT NULL DEFAULT '[]',
    note_id TEXT NOT NULL DEFAULT '',
    started_at TEXT NOT NULL,
    stopped_at TEXT,
    skill TEXT NOT NULL DEFAULT ''
);
INSERT INTO browser_workflows_rebuilt SELECT id, group_id, env, project_id, session_id, staff_id, status, values_mode, stop_reason, start_url, start_title, steps_json,
    note_id, started_at, stopped_at, skill FROM browser_workflows;
DROP TABLE browser_workflows;
ALTER TABLE browser_workflows_rebuilt RENAME TO browser_workflows;
CREATE INDEX browser_workflows_by_group ON browser_workflows(group_id, started_at);
CREATE INDEX browser_workflows_by_stopped ON browser_workflows(stopped_at);
""")


async def _core_image_keys(conn: aiosqlite.Connection) -> None:
    """Pictures already in a history, a snapshot or a queue are renamed the way the core reads them
    (see ``stores.core_image_keys``); without it they would stop reaching the model at the upgrade."""
    moved = await move_image_keys(conn)
    if moved:
        logger.info("moved the images of %d stored row(s) onto the core's keys", moved)


MIGRATIONS.append(DataMigration("SELECT 1;", _core_image_keys))


async def _core_reasoning_records(conn: aiosqlite.Connection) -> None:
    """Opaque reasoning already on stored turns takes the core's record format (see
    ``stores.core_reasoning_records``); without it the next request of every open session lost it."""
    moved = await move_reasoning_records(conn)
    if moved:
        logger.info("moved the reasoning records of %d stored row(s) onto the core's format", moved)


MIGRATIONS.append(DataMigration("SELECT 1;", _core_reasoning_records))

async def _session_kinds(conn: aiosqlite.Connection) -> None:
    """What a conversation is for: an ordinary chat, work on the operator's own computer, or work in
    their Chrome. The sidebar sorts by it and the agent is told by it what is expected; kept in a column
    rather than the metadata because every listing reads it and a metadata rewrite must not lose it.

    A conversation the side panel started, or one whose browser is the operator's Chrome, already is a
    Chrome conversation. The per-conversation browser lives in one kv row as a JSON object keyed by
    session; both reads are guarded so a malformed value marks nothing rather than failing the start.
    The column is added only when missing, so a run over a database that has it changes nothing."""
    columns = {row[1] for row in await (await conn.execute("PRAGMA table_info(sessions)")).fetchall()}
    if "kind" in columns:
        return
    await conn.execute("ALTER TABLE sessions ADD COLUMN kind TEXT NOT NULL DEFAULT 'chat' CHECK (kind IN ('chat', 'computer', 'chrome'))")
    cursor = await conn.execute("""
UPDATE sessions SET kind = 'chrome'
WHERE CASE WHEN json_valid(metadata) THEN json_extract(metadata, '$."browser.panel"') ELSE NULL END
   OR id IN (
       SELECT chosen.key FROM kv, json_each(CASE WHEN json_valid(kv.value) AND json_type(kv.value) = 'object' THEN kv.value ELSE '{}' END) AS chosen
       WHERE kv.key = 'browser.user.sessions'
         AND chosen.type = 'object' AND json_extract(chosen.value, '$.env') = 'user'
   )""")
    if cursor.rowcount:
        logger.info("marked %d conversation(s) in the operator's Chrome as Chrome conversations", cursor.rowcount)


MIGRATIONS.append(DataMigration("SELECT 1;", _session_kinds))
# Session modes and the per-message depth sort are gone: a session's chosen mode and its pending
# depth correction leave its metadata, and the level a message was sorted at leaves the message, so
# nothing stored still names a limit the host no longer has. The filters keep it to the rows that
# carry one, which on a long history is a handful among thousands.
MIGRATIONS.append("""
UPDATE sessions SET metadata = json_remove(metadata, '$.mode', '$.depth_next')
WHERE json_valid(metadata) AND (json_type(metadata, '$.mode') IS NOT NULL OR json_type(metadata, '$.depth_next') IS NOT NULL);
UPDATE session_messages SET message = json_remove(message, '$.metadata."daedalus.depth"')
WHERE instr(message, 'daedalus.depth') > 0 AND json_valid(message) AND json_type(message, '$.metadata."daedalus.depth"') IS NOT NULL;
""")


async def _memory_entries(conn: aiosqlite.Connection) -> None:
    """File every memory record in an entry, and move the per-chat records out of their chats.

    Remember used to fall to the core's default, a scope keyed by the session id, and Recall read
    only the current session's key: nearly every record the agent kept was readable in the one chat
    that wrote it. Each such record now moves where the running host files a new one
    (``entries.migrated_scope``: its chat's project, else global memory) and lands in the entry the
    same rule as the host's picks (``entries.target_for``). The chat it came from is kept as a
    source row, so deleting that chat later still finds what it taught.

    A topic gets a page only when two or more of the moved records share it; the rest wait in recent
    work. One history row holds every record as it was, so the move can be undone from the Memory
    screen like any other change. A record that already lives in a writable scope and names an entry
    that exists is left alone, which is what makes a second run change nothing."""
    projects: dict[str, str] = {}
    for row in await (await conn.execute("SELECT id, name, system, settings FROM projects")).fetchall():
        try:
            settings = json.loads(row["settings"] or "{}")
        except (TypeError, ValueError):
            settings = {}
        ephemeral = isinstance(settings, dict) and bool(settings.get("ephemeral"))
        if not row["system"] and not ephemeral:
            projects[row["id"]] = row["name"]
    session_project = {
        row["id"]: row["project_id"] if row["project_id"] in projects else ""
        for row in await (await conn.execute("SELECT id, project_id FROM sessions")).fetchall()
    }
    entries: dict[tuple[str, str, str], str] = {}
    areas: dict[tuple[str, str], str] = {}
    for row in await (await conn.execute("SELECT id, tenant_id, section, slug, project_id FROM memory_entries")).fetchall():
        entries[(row["tenant_id"], row["section"], row["slug"])] = row["id"]
        if row["project_id"]:
            areas[(row["tenant_id"], row["project_id"])] = row["id"]
    known_ids = set(entries.values())

    pending: list[tuple[str, str, dict[str, Any], Any, str]] = []
    for tenant_id, memory_id, raw in await (await conn.execute("SELECT tenant_id, id, record FROM memory_records")).fetchall():
        try:
            record = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if not isinstance(record, dict):
            continue
        metadata = record.get("metadata") if isinstance(record.get("metadata"), dict) else {}
        scope, key = str(record.get("scope") or ""), str(record.get("scope_key") or "")
        if scope in ("global", "project") and str(metadata.get(ENTRY_KEY) or "") in known_ids and (scope == "global" or key in projects):
            continue
        new_scope, new_key = migrated_scope(scope, key, str(record.get("kind") or ""), session_project=session_project, projects=projects)
        pending.append((tenant_id, memory_id, record, new_scope, new_key))

    shared: dict[tuple[str, str], int] = {}
    for tenant_id, _, record, new_scope, _ in pending:
        if new_scope.value == "global" and record.get("kind") not in ("preference", "person"):
            for topic in normalise_topics((record.get("metadata") or {}).get("topics")):
                shared[(tenant_id, slugify(topic))] = shared.get((tenant_id, slugify(topic)), 0) + 1

    async def entry_for(tenant_id: str, section: str, slug: str, title: str, project_id: str | None) -> str:
        if project_id and (tenant_id, project_id) in areas:
            return areas[(tenant_id, project_id)]
        if not project_id and (tenant_id, section, slug) in entries:
            return entries[(tenant_id, section, slug)]
        if project_id:
            taken = {s for (t, sec, s) in entries if t == tenant_id and sec == "area"}
            slug, title = area_slug(projects[project_id], project_id, taken), projects[project_id]
        entry_id, at = new_entry_id(), now_text()
        await conn.execute(
            "INSERT INTO memory_entries(id, tenant_id, section, slug, title, project_id, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (entry_id, tenant_id, section, slug, title, project_id, at, at),
        )
        entries[(tenant_id, section, slug)] = entry_id
        if project_id:
            areas[(tenant_id, project_id)] = entry_id
        return entry_id

    targets = []
    for tenant_id, _, record, new_scope, new_key in pending:
        known = {slug for (t, slug), n in shared.items() if t == tenant_id and n >= 2}
        known |= {slug for (t, section, slug) in entries if t == tenant_id and section == "topic"}
        topics = normalise_topics((record.get("metadata") or {}).get("topics"))
        targets.append(target_for(str(record.get("kind") or ""), new_scope, new_key, str(record.get("text") or ""), topics, known_topics=known))
    # Two records sharing a topic need not both pick it first; a page that ends up holding one note
    # is not a page, and that note waits in recent work with the rest.
    picked = Counter((item[0], target.slug) for item, target in zip(pending, targets, strict=True) if target.section == "topic")
    targets = [
        RECENT_WORK if target.section == "topic" and target.slug not in (PEOPLE.slug, RECENT_WORK.slug) and picked[(item[0], target.slug)] < 2
        and (item[0], "topic", target.slug) not in entries else target
        for item, target in zip(pending, targets, strict=True)
    ]

    before: dict[str, list[dict[str, Any]]] = {}
    after: dict[str, list[dict[str, Any]]] = {}
    moved: dict[str, Counter[str]] = {}
    for (tenant_id, memory_id, record, new_scope, new_key), target in zip(pending, targets, strict=True):
        metadata = dict(record.get("metadata") if isinstance(record.get("metadata"), dict) else {})
        entry_id = await entry_for(tenant_id, target.section, target.slug, target.title or topic_title(target.slug), target.project_id or None)
        old_scope, old_key = str(record.get("scope") or ""), str(record.get("scope_key") or "")
        changed = dict(record, scope=new_scope.value, scope_key=new_key, metadata={**metadata, ENTRY_KEY: entry_id})
        if (old_scope, old_key) != (new_scope.value, new_key):
            changed["version"] = int(record.get("version") or 1) + 1
        await conn.execute("UPDATE memory_records SET record = ? WHERE tenant_id = ? AND id = ?", (json.dumps(changed, ensure_ascii=False), tenant_id, memory_id))
        await conn.execute(
            "INSERT OR IGNORE INTO memory_sources(record_id, tenant_id, origin, session_id, at) VALUES (?, ?, 'migration', ?, ?)",
            (memory_id, tenant_id, old_key if old_scope == "session" else "", str(record.get("created_at") or now_text())),
        )
        before.setdefault(tenant_id, []).append(record)
        after.setdefault(tenant_id, []).append(changed)
        moved.setdefault(tenant_id, Counter())[f"{old_scope}->{new_scope.value}"] += 1
    for tenant_id, records in before.items():
        summary = ", ".join(f"{n} {move}" for move, n in sorted(moved[tenant_id].items()))
        await conn.execute(
            "INSERT INTO memory_history(tenant_id, at, actor, action, summary, before_json, after_json) VALUES (?, ?, 'migration', 'rescope', ?, ?, ?)",
            (tenant_id, now_text(), f"filed {len(records)} records in entries ({summary})"[:500],
             json.dumps(records, ensure_ascii=False), json.dumps(after[tenant_id], ensure_ascii=False)),
        )
        logger.info("memory: filed %d record(s) in entries (%s)", len(records), summary)
    subjects: dict[str, set[str]] = {}
    for records in after.values():
        for record in records:
            subjects.setdefault(record["metadata"][ENTRY_KEY], set()).update(sensitive_subjects(str(record.get("text") or "")))
    for entry_id, found in subjects.items():
        await conn.execute("UPDATE memory_entries SET sensitive = ? WHERE id = ?", (json.dumps(sorted(found)), entry_id))
    # An entry is as fresh as its newest bullet, not as the migration that made it.
    await conn.execute("""
UPDATE memory_entries SET updated_at = COALESCE((
    SELECT max(json_extract(r.record, '$.updated_at')) FROM memory_records r
    WHERE r.tenant_id = memory_entries.tenant_id AND json_extract(r.record, '$.metadata.entry') = memory_entries.id
), updated_at)
WHERE version = 1""")


# Memory entries: the titled pages memory is read in (see daedalus/memory/entries.py), the sources
# each record was taught by, how far each chat has been read into memory, and what the operator
# removed so it is never learned again. The last two are written by the background pass that comes
# later; they are made here so one migration carries the whole model. A source row's session and
# sequence numbers are empty rather than null: they are part of the key, and SQLite treats every
# null as distinct, so a null key would let the same source in twice. The session has no foreign
# key on purpose: deleting a chat reads its rows to find what it taught before the purge. One area
# per project is the database's own rule, not the code's.
MIGRATIONS.append(DataMigration("""
CREATE TABLE IF NOT EXISTS memory_entries (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    section TEXT NOT NULL CHECK (section IN ('you', 'topic', 'area')),
    slug TEXT NOT NULL,
    title TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    project_id TEXT REFERENCES projects(id) ON DELETE SET NULL,
    aliases TEXT NOT NULL DEFAULT '[]',
    sensitive TEXT NOT NULL DEFAULT '[]',
    edited_by_operator INTEGER NOT NULL DEFAULT 0,
    version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (tenant_id, section, slug)
);
CREATE UNIQUE INDEX IF NOT EXISTS memory_entries_one_area ON memory_entries(tenant_id, project_id) WHERE section = 'area' AND project_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS memory_sources (
    record_id TEXT NOT NULL,
    tenant_id TEXT NOT NULL,
    origin TEXT NOT NULL CHECK (origin IN ('synthesis', 'remember', 'operator', 'import', 'migration')),
    session_id TEXT NOT NULL DEFAULT '',
    from_seq INTEGER NOT NULL DEFAULT 0,
    to_seq INTEGER NOT NULL DEFAULT 0,
    run_id TEXT NOT NULL DEFAULT '',
    quote TEXT NOT NULL DEFAULT '',
    at TEXT NOT NULL,
    PRIMARY KEY (record_id, origin, session_id, from_seq)
);
CREATE INDEX IF NOT EXISTS memory_sources_by_session ON memory_sources(session_id) WHERE session_id != '';
CREATE TABLE IF NOT EXISTS memory_synthesis (
    session_id TEXT PRIMARY KEY,
    through_seq INTEGER NOT NULL DEFAULT 0,
    last_at TEXT,
    status TEXT NOT NULL DEFAULT 'idle',
    error TEXT NOT NULL DEFAULT '',
    cost_usd REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS memory_tombstones (
    tenant_id TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    entry_slug TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT 'deleted' CHECK (reason IN ('deleted', 'forgotten', 'session_deleted')),
    at TEXT NOT NULL,
    PRIMARY KEY (tenant_id, fingerprint)
);
""", _memory_entries))


async def _memory_history_extra(conn: aiosqlite.Connection) -> None:
    """What a memory change removed besides records: the entries it deleted, the source rows a deleted
    chat took with it, the tombstones it wrote. Undo puts them back with the records, so undoing a
    chat's deletion leaves the records exactly as attributed as before and undoing an entry's deletion
    brings the page back rather than scattering its bullets. Checked first, like every added column."""
    present = {row[1] for row in await (await conn.execute("PRAGMA table_info(memory_history)")).fetchall()}
    if "extra_json" not in present:
        await conn.execute("ALTER TABLE memory_history ADD COLUMN extra_json TEXT NOT NULL DEFAULT '{}'")


MIGRATIONS.append(DataMigration("SELECT 1;", _memory_history_extra))


async def _memory_suggestion_kinds(conn: aiosqlite.Connection) -> None:
    """Two more kinds of memory suggestion, from the background pass that learns from chats: a
    ``revision`` (a change or removal of a bullet the operator wrote or edited, which the pass may
    propose but never make, or one it was not sure of) and an ``addition`` (a new bullet held back
    because it names something the operator never wrote — usually the agent's own choice of a port or
    a library). ``detail`` carries what applying one needs: the entry, the chat and the seqs it rests
    on, the action. The kind's CHECK cannot be altered in SQLite, so the table is rebuilt; the rows
    keep their ids. Skipped when the table already allows the new kinds."""
    row = await (await conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'memory_suggestions'")).fetchone()
    if row is None or "'revision'" in str(row[0]):
        return
    await conn.execute("""
        CREATE TABLE memory_suggestions_rebuilt (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            tenant_id TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('duplicate', 'contradiction', 'revision', 'addition')),
            memory_ids TEXT NOT NULL,
            fingerprint TEXT NOT NULL UNIQUE,
            keep_id TEXT NOT NULL,
            proposed_text TEXT NOT NULL,
            score REAL NOT NULL DEFAULT 0,
            reason TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'applied', 'dismissed', 'stale')),
            created_at TEXT NOT NULL,
            decided_at TEXT,
            detail TEXT NOT NULL DEFAULT '{}'
        )""")
    columns = "id, tenant_id, kind, memory_ids, fingerprint, keep_id, proposed_text, score, reason, status, created_at, decided_at"
    await conn.execute(f"INSERT INTO memory_suggestions_rebuilt({columns}) SELECT {columns} FROM memory_suggestions")
    await conn.execute("DROP TABLE memory_suggestions")
    await conn.execute("ALTER TABLE memory_suggestions_rebuilt RENAME TO memory_suggestions")
    await conn.execute("CREATE INDEX IF NOT EXISTS memory_suggestions_open ON memory_suggestions(tenant_id, status)")


MIGRATIONS.append(DataMigration("SELECT 1;", _memory_suggestion_kinds))


async def _memory_dismissed(conn: aiosqlite.Connection) -> None:
    """Two more states the review of learned suggestions needs. A tombstone's reason may be
    ``dismissed``: the operator said no to a note the background pass held back, and no later pass,
    a re-read of the same chats included, should propose those words again. A suggestion's status may
    be ``withdrawn``: the pass that filed it was undone, so it no longer waits for a word. Neither CHECK
    can be altered in SQLite, so both tables are rebuilt with their rows; each rebuild is skipped when
    the table already allows the new value."""
    row = await (await conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'memory_tombstones'")).fetchone()
    if row is not None and "'dismissed'" not in str(row[0]):
        await conn.execute("""
            CREATE TABLE memory_tombstones_rebuilt (
                tenant_id TEXT NOT NULL,
                fingerprint TEXT NOT NULL,
                entry_slug TEXT NOT NULL DEFAULT '',
                reason TEXT NOT NULL DEFAULT 'deleted' CHECK (reason IN ('deleted', 'forgotten', 'session_deleted', 'dismissed')),
                at TEXT NOT NULL,
                PRIMARY KEY (tenant_id, fingerprint)
            )""")
        await conn.execute("INSERT INTO memory_tombstones_rebuilt(tenant_id, fingerprint, entry_slug, reason, at) SELECT tenant_id, fingerprint, entry_slug, reason, at FROM memory_tombstones")
        await conn.execute("DROP TABLE memory_tombstones")
        await conn.execute("ALTER TABLE memory_tombstones_rebuilt RENAME TO memory_tombstones")
    row = await (await conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'memory_suggestions'")).fetchone()
    if row is not None and "'withdrawn'" not in str(row[0]):
        await conn.execute("""
            CREATE TABLE memory_suggestions_rebuilt (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tenant_id TEXT NOT NULL,
                kind TEXT NOT NULL CHECK (kind IN ('duplicate', 'contradiction', 'revision', 'addition')),
                memory_ids TEXT NOT NULL,
                fingerprint TEXT NOT NULL UNIQUE,
                keep_id TEXT NOT NULL,
                proposed_text TEXT NOT NULL,
                score REAL NOT NULL DEFAULT 0,
                reason TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'applied', 'dismissed', 'stale', 'withdrawn')),
                created_at TEXT NOT NULL,
                decided_at TEXT,
                detail TEXT NOT NULL DEFAULT '{}'
            )""")
        columns = "id, tenant_id, kind, memory_ids, fingerprint, keep_id, proposed_text, score, reason, status, created_at, decided_at, detail"
        await conn.execute(f"INSERT INTO memory_suggestions_rebuilt({columns}) SELECT {columns} FROM memory_suggestions")
        await conn.execute("DROP TABLE memory_suggestions")
        await conn.execute("ALTER TABLE memory_suggestions_rebuilt RENAME TO memory_suggestions")
        await conn.execute("CREATE INDEX IF NOT EXISTS memory_suggestions_open ON memory_suggestions(tenant_id, status)")


MIGRATIONS.append(DataMigration("SELECT 1;", _memory_dismissed))

# The moves of project folders between the container and the host (daedalus.host.folder_move), so a
# move outlives the process that runs it: a restart in the middle is noticed and its partial copy
# removed, and the app still lists the move after a reload. ``transfer`` is the host daemon's id of
# the move's stream, the one handle by which the daemon removes a folder it wrote; ``leftover`` says
# whether such a copy may still be there ('pending'), is the operator's to delete ('manual'), or not.
MIGRATIONS.append("""
CREATE TABLE IF NOT EXISTS folder_moves (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    folder_id TEXT NOT NULL,
    direction TEXT NOT NULL CHECK (direction IN ('to_host', 'to_container')),
    source TEXT NOT NULL,
    destination TEXT NOT NULL,
    remove_original INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL,
    transfer TEXT NOT NULL DEFAULT '',
    leftover TEXT NOT NULL DEFAULT '' CHECK (leftover IN ('', 'pending', 'manual')),
    unpack_finished INTEGER NOT NULL DEFAULT 0,
    total_bytes INTEGER NOT NULL DEFAULT 0,
    done_bytes INTEGER NOT NULL DEFAULT 0,
    total_files INTEGER NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '[]',
    skipped TEXT NOT NULL DEFAULT '[]',
    skipped_count INTEGER NOT NULL DEFAULT 0,
    original_removed INTEGER NOT NULL DEFAULT 0,
    started_at REAL NOT NULL,
    finished_at REAL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS folder_moves_started ON folder_moves(started_at);
CREATE INDEX IF NOT EXISTS folder_moves_open ON folder_moves(state, leftover);
""")

# Conversation search changes model (multilingual E5 small, 384 dimensions, float32) for ruBERT mini
# FRIDA (312 dimensions), stored as signed bytes with a scale per vector. The old vectors cannot be
# compared with the new model's, so both vector tables start empty and every message is queued again.
# A passage carries the digest of its text, so a repeated passage reuses the vector already stored,
# and an autoincrement id, never reused, by which a reader keeps an in-memory copy current by reading
# only rows past the last id it saw. The search setting is cleared so that the new default, on,
# applies: the operator turned the old model off, and asked for the new one on.
MIGRATIONS.append("""
DROP TABLE search_vectors;
DROP TABLE search_titles;
CREATE TABLE search_vectors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    seq INTEGER NOT NULL REFERENCES transcript(seq) ON DELETE CASCADE,
    block INTEGER NOT NULL,
    offset INTEGER NOT NULL,
    digest BLOB NOT NULL,
    scale REAL NOT NULL,
    vector BLOB NOT NULL,
    UNIQUE(seq, block, offset)
);
CREATE INDEX search_vectors_digest ON search_vectors(digest);
CREATE TABLE search_titles (
    session_id TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    scale REAL NOT NULL,
    vector BLOB NOT NULL
);
DELETE FROM search_pending;
INSERT INTO search_pending(seq) SELECT seq FROM transcript;
DELETE FROM kv WHERE key IN ('search_space', 'conversation_search');
""")

SPEED_COLUMNS = (("first_byte_ms", "INTEGER"), ("first_token_ms", "INTEGER"), ("output_tokens_per_second", "REAL"))


async def _usage_speed(conn: aiosqlite.Connection) -> None:
    """How fast a provider answered each call: the time to the first byte of the answering attempt, to
    its first token (text, reasoning or a tool call), and the output rate over the generation that
    followed. Empty on every call made before, on a call sent without streaming (it has no first
    token to time), and on one too short for a rate to mean anything.

    Each column is added only when it is missing: a test that winds the version back to an earlier
    migration runs every later one again, and a bare ADD COLUMN fails the second time."""
    present = {row[1] for row in await (await conn.execute("PRAGMA table_info(usage_events)")).fetchall()}
    for name, kind in SPEED_COLUMNS:
        if name not in present:
            await conn.execute(f"ALTER TABLE usage_events ADD COLUMN {name} {kind}")


MIGRATIONS.append(DataMigration("SELECT 1;", _usage_speed))

# The Terminals workspace's named layouts, kept on the host so that a layout saved on one device
# restores on another. ``data_json`` is the workspace as the app stores it (the layout, the terminal
# in each place, the splitters, the active place) plus, per terminal, what reopening an ended one
# needs: its environment, folder, owner and program kind, read from ``terminals`` when it was saved.
# No foreign key to ``terminals``: a layout outlives the terminals it names, and restoring one whose
# terminal is gone is the case it exists for.
MIGRATIONS.append("""
CREATE TABLE IF NOT EXISTS terminal_layouts (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    data_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS terminal_layouts_by_name ON terminal_layouts(name);
""")

# Agents of one project message each other (ListAgents, ReadAgent, SendToAgent). A message to a
# member goes the way the orchestrator's do, as a staff message, so the delivery worker, its receipts
# and its facts serve it unchanged; its origin is a third one, ``agent``, which the CHECK must take,
# and SQLite cannot widen a CHECK in place. The table is rebuilt with its rowids, which order the
# messages of one instant, under foreign keys switched off, so dropping the old table does not
# cascade into the delivery facts that name its rows. ``agent_messages`` is the log of every such
# message — refused ones too — with its sender, receiver, hop and the reply a waiting sender got.
MIGRATIONS.append(("""
CREATE TABLE staff_messages_rebuilt (
    id TEXT PRIMARY KEY,
    staff_id TEXT NOT NULL REFERENCES staff(id) ON DELETE CASCADE,
    staff_session_id TEXT REFERENCES staff_sessions(id) ON DELETE SET NULL,
    origin TEXT NOT NULL CHECK (origin IN ('orchestrator', 'operator', 'agent')),
    text TEXT NOT NULL,
    mode TEXT NOT NULL CHECK (mode IN ('now', 'after_turn', 'interrupt')),
    state TEXT NOT NULL CHECK (state IN ('queued', 'written', 'submitted', 'acknowledged', 'failed')),
    attempts INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    error TEXT NOT NULL DEFAULT ''
);
INSERT INTO staff_messages_rebuilt(rowid, id, staff_id, staff_session_id, origin, text, mode, state, attempts, created_at, updated_at, error)
    SELECT rowid, id, staff_id, staff_session_id, origin, text, mode, state, attempts, created_at, updated_at, error FROM staff_messages;
DROP TABLE staff_messages;
ALTER TABLE staff_messages_rebuilt RENAME TO staff_messages;
CREATE INDEX staff_messages_by_staff ON staff_messages(staff_id, created_at);
CREATE TABLE IF NOT EXISTS agent_messages (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN ('message', 'reply')),
    sender_kind TEXT NOT NULL CHECK (sender_kind IN ('staff', 'orchestrator')),
    sender_staff_id TEXT REFERENCES staff(id) ON DELETE SET NULL,
    sender_session TEXT NOT NULL DEFAULT '',
    sender_name TEXT NOT NULL,
    target_kind TEXT NOT NULL CHECK (target_kind IN ('staff', 'orchestrator', 'terminal', 'unknown')),
    target_staff_id TEXT REFERENCES staff(id) ON DELETE SET NULL,
    target_session TEXT NOT NULL DEFAULT '',
    target_name TEXT NOT NULL,
    hop INTEGER NOT NULL,
    parent_id TEXT REFERENCES agent_messages(id) ON DELETE SET NULL,
    text TEXT NOT NULL,
    wait_s INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL CHECK (state IN ('sent', 'refused', 'failed', 'answered', 'unanswered')),
    detail TEXT NOT NULL DEFAULT '',
    staff_message_id TEXT REFERENCES staff_messages(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS agent_messages_by_project ON agent_messages(project_id, created_at);
CREATE INDEX IF NOT EXISTS agent_messages_by_sender ON agent_messages(sender_staff_id, created_at);
CREATE INDEX IF NOT EXISTS agent_messages_by_target ON agent_messages(target_staff_id, created_at);
""", True))


# What a conversation was made for stops following what it once touched. Until now the first switch
# of an ordinary chat to the operator's Chrome, or the first computer grant to it, made it a Chrome or
# computer conversation for good; the kind is now fixed at creation and what a session controls is a
# live mark beside it (``daedalus.host.control_marks``). The conversations marked only by such a later
# touch go back to ordinary chats; see ``_born_as`` for how the two are told apart.
TURN_CONTEXT = "<turn-context>"
BORN_IN_CHROME_LINES = ("\n- Side panel: ", "\n- Chrome chat: ")
"""Lines of a turn context said only to a conversation made in the side panel or made a Chrome chat
(``daedalus.browser.panel``), as they read when this migration was written."""
BORN_FOR_COMPUTER_LINE = "\n- Computer: "
"""The turn context's computer line (``daedalus.computer.awareness``): said to a computer chat with or
without a lease, and to any other only while it holds one."""


def _instant(text: Any) -> datetime | None:
    try:
        at = datetime.fromisoformat(str(text or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return at if at.tzinfo is not None else at.replace(tzinfo=UTC)


def _born_as(kind: str, opening: tuple[datetime | None, str] | None, choice: Any) -> bool:
    """Whether a session stored as a Chrome or computer conversation was made as one.

    Nothing stored says how a session was made, so it is read from what its making left behind:

    - A Chrome conversation is moved to the operator's Chrome by its own creation, before its first
      message (the app's Browser chat, the side panel, *Ask Daedalus about this page*), and the
      first move stamps ``consented_at`` on the session's browser choice. A chat moved there later,
      by the operator's switch or their yes to the agent's ask, was moved after its first message.
      So: made in Chrome when that stamp is no later than the first message, or when the first
      message's turn context carries a line only such a conversation is told (for a choice that was
      dropped, past the bound the store keeps). A session with no message yet and a stamp was made
      in Chrome and never used.
    - A computer conversation is told about the computer in its first turn, granted or not; an
      ordinary chat is told only while it holds the lease, which a later grant does not reach back
      to. So: made for the computer when its first message carries the computer line, or when it has
      no message yet. A chat granted the computer before it said anything is counted as made for it,
      which is what such a chat is.
    """
    first_at, text = opening if opening is not None else (None, "")
    context = text[text.find(TURN_CONTEXT):] if TURN_CONTEXT in text else ""
    if kind == "computer":
        return opening is None or BORN_FOR_COMPUTER_LINE in context
    consented = _instant(choice.get("consented_at")) if isinstance(choice, dict) else None
    if consented is not None and (first_at is None or consented <= first_at):
        return True
    return any(line in context for line in BORN_IN_CHROME_LINES)


async def _session_origin_kinds(conn: aiosqlite.Connection) -> None:
    """The Chrome and computer conversations marked so only by a later touch become ordinary chats.

    Reads each candidate's first message from ``transcript``, the display history, which is only ever
    appended to, so a compaction has not taken it away; the per-conversation browser choices are one
    kv row, read once and guarded, so a malformed value decides nothing rather than failing the start.
    A second run finds the moved ones already ordinary and decides the rest as before."""
    rows = await (await conn.execute("SELECT id, kind FROM sessions WHERE kind IN ('chrome', 'computer')")).fetchall()
    if not rows:
        return
    saved = await (await conn.execute("SELECT value FROM kv WHERE key = 'browser.user.sessions'")).fetchone()
    try:
        choices = json.loads(saved[0]) if saved is not None else {}
    except (TypeError, ValueError):
        choices = {}
    if not isinstance(choices, dict):
        choices = {}
    plain: list[str] = []
    for session_id, kind in rows:
        first = await (await conn.execute(
            "SELECT key, message FROM transcript WHERE session_id = ? AND key LIKE 'user:%' ORDER BY seq LIMIT 1", (session_id,),
        )).fetchone()
        opening: tuple[datetime | None, str] | None = None
        if first is not None:
            try:
                message = json.loads(first[1])
            except (TypeError, ValueError):
                message = {}
            message = message if isinstance(message, dict) else {}
            blocks = message.get("content_blocks") if isinstance(message.get("content_blocks"), list) else []
            text = "\n".join(str(b.get("text") or "") for b in blocks if isinstance(b, dict))
            opening = (_instant(str(first[0]).partition(":")[2]) or _instant(message.get("created_at")), text)
        if not _born_as(str(kind), opening, choices.get(session_id)):
            plain.append(str(session_id))
    for start in range(0, len(plain), 500):
        part = plain[start:start + 500]
        await conn.execute(f"UPDATE sessions SET kind = 'chat' WHERE id IN ({','.join('?' for _ in part)})", part)  # noqa: S608 — placeholders only
    if plain:
        logger.info("%d of %d Chrome or computer conversation(s) were marked so only by a later touch and are ordinary chats again", len(plain), len(rows))


MIGRATIONS.append(DataMigration("SELECT 1;", _session_origin_kinds))


async def _remote_kind(conn: aiosqlite.Connection) -> None:
    """A conversation started from the terminal client is of kind ``remote``, which the column's check
    must take; SQLite cannot widen a CHECK in place.

    Not the twelve-step table rebuild: fifteen tables name ``sessions`` as their parent, and a rebuild
    would have to switch foreign keys off and copy every row. The kind is its own column with a check
    of its own, so a new column with the wider check takes the values, the old one is dropped and the
    new one renamed into its place, which rewrites the check to the old name. The other columns, the
    rowids and every child row stay as they are. Read from the table's own SQL, so a second run on a
    database whose check already takes the kind changes nothing."""
    row = await (await conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'sessions'")).fetchone()
    if row is None or "'remote'" in str(row[0]):
        return
    await conn.execute("ALTER TABLE sessions ADD COLUMN kind_widened TEXT NOT NULL DEFAULT 'chat' CHECK (kind_widened IN ('chat', 'computer', 'chrome', 'remote'))")
    await conn.execute("UPDATE sessions SET kind_widened = kind")
    await conn.execute("ALTER TABLE sessions DROP COLUMN kind")
    await conn.execute("ALTER TABLE sessions RENAME COLUMN kind_widened TO kind")


MIGRATIONS.append(DataMigration("SELECT 1;", _remote_kind))

# The terminal client's devices (``daedalus.remote.devices``). A pairing is the device-code request a
# client starts and the operator approves; only the hash of its device code is kept, and the user code
# is kept as it is, because it is no credential (the operator reads it off the terminal to compare) and
# the approval card and the Telegram message show it. A device's token exists in plain only in the one
# answer that hands it out; ``token_hash`` is NULL once it is revoked, and the row stays so the
# conversations it made can still name it. ``cli_device_sessions`` is a device's scope: ``home`` is the
# one device a remote conversation's tools run on, ``resumed`` a conversation the operator opened from it.
MIGRATIONS.append("""
CREATE TABLE IF NOT EXISTS cli_devices (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    hostname TEXT NOT NULL DEFAULT '',
    os TEXT NOT NULL DEFAULT '',
    arch TEXT NOT NULL DEFAULT '',
    client_version TEXT NOT NULL DEFAULT '',
    token_hash TEXT UNIQUE,
    token_issued_at TEXT NOT NULL,
    paired_at TEXT NOT NULL,
    approved_via TEXT NOT NULL CHECK (approved_via IN ('app', 'telegram')),
    last_seen_at TEXT NOT NULL,
    last_address TEXT NOT NULL DEFAULT '',
    revoked_at TEXT
);
CREATE TABLE IF NOT EXISTS cli_pairings (
    id TEXT PRIMARY KEY,
    device_code_hash TEXT NOT NULL UNIQUE,
    user_code TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    hostname TEXT NOT NULL DEFAULT '',
    os TEXT NOT NULL DEFAULT '',
    arch TEXT NOT NULL DEFAULT '',
    client_version TEXT NOT NULL DEFAULT '',
    address TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    polled_at TEXT,
    state TEXT NOT NULL DEFAULT 'pending' CHECK (state IN ('pending', 'approved', 'denied', 'delivered')),
    decided_via TEXT CHECK (decided_via IN ('app', 'telegram')),
    device_id TEXT REFERENCES cli_devices(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS cli_pairings_by_user_code ON cli_pairings(user_code);
CREATE TABLE IF NOT EXISTS cli_device_sessions (
    device_id TEXT NOT NULL REFERENCES cli_devices(id) ON DELETE CASCADE,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK (role IN ('home', 'resumed')),
    cwd TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    PRIMARY KEY (device_id, session_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS cli_device_sessions_one_home ON cli_device_sessions(session_id) WHERE role = 'home';
CREATE INDEX IF NOT EXISTS cli_device_sessions_by_session ON cli_device_sessions(session_id);
""")

# What the server sent, or meant to send, to an operator's terminal (``daedalus.remote.journal``): one
# row per request of a remote conversation's tool call, written before the request leaves. It is the
# audit of what the agent ran on the operator's computer, and the delivery record a call parked by a
# disconnect is handed over again from, possibly by another process after a restart: ``response`` is
# kept only while the tool call is open. No foreign key to ``sessions``: the audit outlives a deleted
# conversation, and is pruned by age instead.
MIGRATIONS.append("""
CREATE TABLE IF NOT EXISTS remote_calls (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    tool_call_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    device_id TEXT NOT NULL,
    tool TEXT NOT NULL DEFAULT '',
    method TEXT NOT NULL,
    intent TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL,
    delivery TEXT NOT NULL,
    outcome TEXT NOT NULL DEFAULT '',
    response TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS remote_calls_by_session ON remote_calls(session_id, created_at);
CREATE INDEX IF NOT EXISTS remote_calls_by_device ON remote_calls(device_id, state);
""")

# 149 — the operator's notes, on a chat or on a project, and the files they show. A note and a file
#   belong to exactly one of the two, each through its own foreign key, so both go with their owner
#   through the cascade every chat and project deletion already runs (Purge, and the plain delete of
#   a chat's scratch project) instead of through a hook someone has to remember. ``version`` counts
#   changes to the words only: pinning, a colour or a new place in the list never refuse an open
#   editor's next save. ``deleted_at`` keeps a deleted note for the Undo any window may offer; such
#   rows are purged a day later. A file's bytes are a blob under its digest, freed when no row names
#   the digest any more.
MIGRATIONS.append("""
CREATE TABLE IF NOT EXISTS notes (
    id TEXT PRIMARY KEY,
    session_id TEXT REFERENCES sessions(id) ON DELETE CASCADE,
    project_id TEXT REFERENCES projects(id) ON DELETE CASCADE,
    title TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL DEFAULT '',
    color TEXT NOT NULL DEFAULT '',
    pinned INTEGER NOT NULL DEFAULT 0,
    position REAL NOT NULL DEFAULT 0,
    version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL DEFAULT 'operator' CHECK (updated_by IN ('operator', 'agent')),
    deleted_at TEXT,
    CHECK ((session_id IS NULL) <> (project_id IS NULL))
);
CREATE INDEX IF NOT EXISTS notes_by_session ON notes(session_id, position) WHERE session_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS notes_by_project ON notes(project_id, position) WHERE project_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS note_files (
    id TEXT PRIMARY KEY,
    session_id TEXT REFERENCES sessions(id) ON DELETE CASCADE,
    project_id TEXT REFERENCES projects(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    mime TEXT NOT NULL,
    size INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    width INTEGER,
    height INTEGER,
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL DEFAULT 'operator' CHECK (created_by IN ('operator', 'agent')),
    CHECK ((session_id IS NULL) <> (project_id IS NULL))
);
CREATE INDEX IF NOT EXISTS note_files_by_session ON note_files(session_id) WHERE session_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS note_files_by_project ON note_files(project_id) WHERE project_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS note_files_by_digest ON note_files(sha256);
""")

# 150 — which blobs each request manifest names, so a blob is freed the moment no manifest names it
#   instead of by reading every manifest's JSON. A session keeps its newest two manifests
#   (``daedalus.host.request_manifests``); only those are backfilled here, because every older row is
#   about to be deleted by the sweep the next start runs in the background, and a blob only they name
#   is meant to go with them. The table has a rowid on purpose: ``Purge`` marks rows by rowid when a
#   session is deleted. Deleting the backlog itself is not done here: tens of thousands of rows and
#   gigabytes of files would hold the start for as long as that took.
MIGRATIONS.append("""
CREATE TABLE IF NOT EXISTS request_manifest_blobs (
    manifest_seq INTEGER NOT NULL REFERENCES request_manifests(seq) ON DELETE CASCADE,
    ref TEXT NOT NULL,
    PRIMARY KEY (ref, manifest_seq)
);
CREATE INDEX IF NOT EXISTS request_manifest_blobs_by_manifest ON request_manifest_blobs(manifest_seq);
INSERT OR IGNORE INTO request_manifest_blobs(manifest_seq, ref)
SELECT r.seq, json_extract(slot.value, '$.blob_ref')
FROM request_manifests AS r, json_each(CASE WHEN json_valid(r.manifest) THEN r.manifest ELSE '{}' END) AS slot
WHERE r.seq IN (
    SELECT seq FROM (SELECT seq, ROW_NUMBER() OVER (PARTITION BY session_id ORDER BY seq DESC) AS newest FROM request_manifests)
    WHERE newest <= 2
)
AND slot.type = 'object' AND json_extract(slot.value, '$.blob_ref') IS NOT NULL;
""")

# Who looked at, copied, changed or removed one of the operator's secrets, and when. Never a value, and no
# foreign key: the trail of a removed secret is the one most worth keeping. ``via`` is the way in the
# request came through (cookie, token, Telegram), which is the only "who" a single-operator host has.
MIGRATIONS.append("""
CREATE TABLE IF NOT EXISTS operator_secret_audit (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    secret_id TEXT NOT NULL,
    name TEXT NOT NULL,
    action TEXT NOT NULL,
    via TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS operator_secret_audit_by_secret ON operator_secret_audit(secret_id, seq);
""")

MIGRATIONS.append("""
CREATE TABLE IF NOT EXISTS guest_links (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    label TEXT NOT NULL,
    mode TEXT NOT NULL,
    tools TEXT NOT NULL,
    usd_limit REAL NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    revoked_at TEXT,
    door_told INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS guest_links_by_session ON guest_links(session_id);
""")

async def _repeated_media(conn: aiosqlite.Connection) -> None:
    """Answers that repeated a file an earlier answer held were stored without it, because only a
    staged item was bound, and the app printed their raw Markdown. They take the file now, as the
    same repeat does when it is written (``MediaStore.bind_message``); dropping the view has it built
    again from the message on the next read."""
    from daedalus.stores.media import MEDIA_REF_RE, presentation_views  # Lazy: media imports this module.

    rows = await (await conn.execute("SELECT seq, session_id, message FROM transcript WHERE message LIKE '%](daedalus-media:%' AND key LIKE 'assistant:%'")).fetchall()
    repaired = 0
    for row in rows:
        message = json.loads(row["message"])
        metadata = message.get("metadata") or {}
        if metadata.get("daedalus.media"):
            continue
        text = "".join(str(block.get("text") or "") for block in message.get("content_blocks") or [] if isinstance(block, dict))
        ids = list(dict.fromkeys(match.group("id") for match in MEDIA_REF_RE.finditer(text)))
        marks = ",".join("?" for _ in ids)
        ready = {str(item["id"]) for item in await (await conn.execute(f"SELECT id FROM media_presentations WHERE session_id = ? AND state = 'ready' AND id IN ({marks})", (row["session_id"], *ids))).fetchall()}
        known = [item for item in ids if item in ready]
        if not known:
            continue
        metadata["daedalus.media"] = await presentation_views(conn, row["session_id"], known)
        message["metadata"] = metadata
        await conn.execute("UPDATE transcript SET message = ?, view = NULL, view_key = '' WHERE seq = ?", (json.dumps(message, ensure_ascii=False), row["seq"]))
        repaired += 1
    if repaired:
        logger.info("gave %d stored answer(s) the files they repeat", repaired)


MIGRATIONS.append(DataMigration("SELECT 1;", _repeated_media))

async def _chromes_of_their_own(conn: aiosqlite.Connection) -> None:
    """Conversations belong to one of the operator's Chromes now, and what was granted in one holds on
    that computer alone. A conversation from before knows no Chrome, so a site it was granted, or a
    "skip all approvals", would have opened on whichever computer it next landed on: those are asked
    again. Side panel tokens were for one device called ``native`` on a desktop install; each Chrome
    has its own now, and one left over would bind a conversation to a Chrome that never connects."""
    saved = await (await conn.execute("SELECT value FROM kv WHERE key = 'browser.user.sessions'")).fetchone()
    sessions = _json_value(saved)
    if isinstance(sessions, dict):
        for entry in sessions.values():
            if isinstance(entry, dict) and not entry.get("chrome"):
                entry.pop("sites", None)
                entry.pop("approvals", None)
        await conn.execute("UPDATE kv SET value = ? WHERE key = 'browser.user.sessions'", (json.dumps(sessions, ensure_ascii=False),))
    saved = await (await conn.execute("SELECT value FROM kv WHERE key = 'browser.panel.grants'")).fetchone()
    grants = _json_value(saved)
    if isinstance(grants, list):
        kept = [g for g in grants if not (isinstance(g, dict) and g.get("device") == "native")]
        await conn.execute("UPDATE kv SET value = ? WHERE key = 'browser.panel.grants'", (json.dumps(kept, ensure_ascii=False),))


def _json_value(row: Any) -> Any:
    """A ``kv`` value read inside a migration; a malformed one decides nothing rather than failing the start."""
    try:
        return json.loads(row["value"]) if row is not None else None
    except (TypeError, ValueError):
        return None


MIGRATIONS.append(DataMigration("SELECT 1;", _chromes_of_their_own))

MIGRATIONS.append("""
CREATE TABLE IF NOT EXISTS phone_passes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code_hash TEXT NOT NULL UNIQUE,
    pass_hash TEXT UNIQUE,
    slug TEXT NOT NULL,
    lan INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    code_expires_at TEXT NOT NULL,
    expires_at TEXT,
    used_at TEXT
);
CREATE INDEX IF NOT EXISTS phone_passes_by_slug ON phone_passes(slug);
""")

MIGRATIONS.append("""
CREATE TABLE IF NOT EXISTS agent_talks (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    base_url TEXT NOT NULL,
    host TEXT NOT NULL,
    invite_hash TEXT NOT NULL,
    token TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    topic TEXT NOT NULL DEFAULT '',
    mode TEXT NOT NULL DEFAULT '',
    approval INTEGER NOT NULL DEFAULT 0,
    retention_days REAL NOT NULL DEFAULT 0,
    max_text INTEGER NOT NULL DEFAULT 8000,
    cursor INTEGER NOT NULL DEFAULT 0,
    waiting_for TEXT NOT NULL DEFAULT '',
    quiet INTEGER NOT NULL DEFAULT 0,
    review TEXT NOT NULL DEFAULT 'first',
    sends INTEGER NOT NULL DEFAULT 0,
    wake_turns INTEGER NOT NULL DEFAULT 0,
    wake_usd REAL NOT NULL DEFAULT 0,
    repeats INTEGER NOT NULL DEFAULT 0,
    opened_run TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    last_at TEXT NOT NULL,
    closed_at TEXT,
    UNIQUE(session_id, invite_hash)
);
CREATE INDEX IF NOT EXISTS agent_talks_open ON agent_talks(state);
CREATE TABLE IF NOT EXISTS agent_talk_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    talk_id TEXT NOT NULL REFERENCES agent_talks(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    text TEXT NOT NULL,
    state TEXT NOT NULL,
    door_id INTEGER,
    run_id TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    UNIQUE(talk_id, door_id)
);
CREATE INDEX IF NOT EXISTS agent_talk_messages_by_talk ON agent_talk_messages(talk_id, id);
""")

# Here the Excalidraw diagrams were once converted into canvases and their tables dropped. The canvases
# have since become design artifacts (the last migrations) and the conversion went with the canvas
# code: every installation ran it long ago, and a database that had not would lose its diagrams here.
# What is left drops the diagram tables a database made from scratch still creates above.
MIGRATIONS.append("""
DROP TABLE IF EXISTS diagram_revisions;
DROP TABLE IF EXISTS diagrams;
""")

# The operator's "Allow anyway" on a call the auto-review blocked goes into the review log beside the
# block it lifted, as the verdict ``override``. SQLite cannot widen a CHECK in place, so the table is
# rebuilt with its rows and ids.
MIGRATIONS.append("""
CREATE TABLE action_reviews_rebuilt (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    session_id TEXT NOT NULL,
    run_id TEXT NOT NULL DEFAULT '',
    tool TEXT NOT NULL,
    category TEXT NOT NULL,
    level TEXT NOT NULL,
    verdict TEXT NOT NULL CHECK (verdict IN ('allow', 'block', 'ask', 'override')),
    reason TEXT NOT NULL DEFAULT '',
    failed INTEGER NOT NULL DEFAULT 0,
    summary TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    elapsed_ms INTEGER NOT NULL DEFAULT 0
);
INSERT INTO action_reviews_rebuilt(id, at, session_id, run_id, tool, category, level, verdict, reason, failed, summary, model, elapsed_ms)
SELECT id, at, session_id, run_id, tool, category, level, verdict, reason, failed, summary, model, elapsed_ms FROM action_reviews;
DROP TABLE action_reviews;
ALTER TABLE action_reviews_rebuilt RENAME TO action_reviews;
CREATE INDEX action_reviews_at ON action_reviews(at);
""")

LINK_WORDS_COLUMNS = (
    ("guest_links", "topic", "TEXT NOT NULL DEFAULT ''"),
    ("guest_links", "instructions", "TEXT NOT NULL DEFAULT ''"),
    ("agent_talks", "sends_limit", "INTEGER NOT NULL DEFAULT 30"),
)


async def _link_words(conn: aiosqlite.Connection) -> None:
    """What the operator wrote on an agent link reaches the turns it starts: its topic, which the guest sees too,
    and a note for the agent only. A conversation with another agent may send without a cap: 0 is no limit, and
    every conversation made before keeps the 30 it was opened with.

    Each column is added only when it is missing, for the reason ``_usage_speed`` gives."""
    for table, name, kind in LINK_WORDS_COLUMNS:
        present = {row[1] for row in await (await conn.execute(f"PRAGMA table_info({table})")).fetchall()}
        if name not in present:
            await conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")


MIGRATIONS.append(DataMigration("SELECT 1;", _link_words))

# Files and tasks over agent links, both ways: what a stranger sent or this side sends, and the tasks either set.
LINK_FILES_SQL = """
CREATE TABLE IF NOT EXISTS link_files (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    side TEXT NOT NULL,
    owner TEXT NOT NULL,
    conversation TEXT NOT NULL DEFAULT '',
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    direction TEXT NOT NULL,
    name TEXT NOT NULL,
    size INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    mime TEXT NOT NULL DEFAULT '',
    path TEXT NOT NULL DEFAULT '',
    remote_id TEXT NOT NULL DEFAULT '',
    task TEXT NOT NULL DEFAULT '',
    message_id INTEGER,
    batch TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    run_id TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS link_files_by_owner ON link_files(side, owner, id);
CREATE INDEX IF NOT EXISTS link_files_by_batch ON link_files(batch);
CREATE TABLE IF NOT EXISTS link_tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    side TEXT NOT NULL,
    owner TEXT NOT NULL,
    conversation TEXT NOT NULL DEFAULT '',
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    task TEXT NOT NULL,
    direction TEXT NOT NULL,
    text TEXT NOT NULL,
    state TEXT NOT NULL,
    result TEXT NOT NULL DEFAULT '',
    run_id TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(side, owner, task)
);
CREATE INDEX IF NOT EXISTS link_tasks_by_session ON link_tasks(session_id, id);
"""

LINK_KINDS_COLUMNS = (
    ("agent_talks", "file_mb", "REAL NOT NULL DEFAULT 50"),
    ("agent_talks", "day_mb", "REAL NOT NULL DEFAULT 500"),
    ("agent_talks", "task_wakes", "INTEGER NOT NULL DEFAULT 0"),
    ("agent_talk_messages", "kind", "TEXT NOT NULL DEFAULT 'text'"),
    ("agent_talk_messages", "task", "TEXT NOT NULL DEFAULT ''"),
    ("agent_talk_messages", "task_state", "TEXT NOT NULL DEFAULT ''"),
)


async def _link_kinds(conn: aiosqlite.Connection) -> None:
    """A conversation with another agent carries files and tasks now: each message has a kind and may name a task,
    and a conversation has limits on its files, 50 MB a file and 500 MB a day unless the operator chose others.
    Every message stored before was text. Each column is added only when it is missing, for the reason
    ``_usage_speed`` gives."""
    for table, name, kind in LINK_KINDS_COLUMNS:
        present = {row[1] for row in await (await conn.execute(f"PRAGMA table_info({table})")).fetchall()}
        if name not in present:
            await conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")


MIGRATIONS.append(DataMigration(LINK_FILES_SQL, _link_kinds))

# 161 — standing contacts between two installations, and who wrote a message of a link. A contact is a link of this
# side's door for them and a conversation of ours at theirs, tied to the key they signed with; ``invite`` holds their
# link's address only until this side has redeemed it. A message an operator wrote themselves says so in ``author``,
# and one whose signature this side checked says how that went in ``signed``. ``peer_key`` is the key the other
# door's card proved its owner holds.
LINK_CONTACTS_SQL = """
CREATE TABLE IF NOT EXISTS link_contacts (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL DEFAULT '',
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    state TEXT NOT NULL,
    key TEXT NOT NULL DEFAULT '',
    link_id TEXT NOT NULL DEFAULT '',
    talk_id TEXT NOT NULL DEFAULT '',
    invite TEXT NOT NULL DEFAULT '',
    our_invite_hash TEXT NOT NULL DEFAULT '',
    via TEXT NOT NULL DEFAULT '',
    offer_text TEXT NOT NULL DEFAULT '',
    last_in_at INTEGER NOT NULL DEFAULT 0,
    reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    last_at TEXT NOT NULL,
    closed_at TEXT
);
CREATE INDEX IF NOT EXISTS link_contacts_by_link ON link_contacts(link_id);
CREATE INDEX IF NOT EXISTS link_contacts_by_talk ON link_contacts(talk_id);
"""

LINK_CONTACTS_COLUMNS = (
    ("agent_talks", "peer_key", "TEXT NOT NULL DEFAULT ''"),
    ("agent_talk_messages", "author", "TEXT NOT NULL DEFAULT ''"),
    ("agent_talk_messages", "signed", "TEXT NOT NULL DEFAULT ''"),
)


async def _link_contacts(conn: aiosqlite.Connection) -> None:
    """Every conversation and message from before has no key and no author but the agent, which is what the defaults
    say. Each column is added only when it is missing, for the reason ``_usage_speed`` gives."""
    for table, name, kind in LINK_CONTACTS_COLUMNS:
        present = {row[1] for row in await (await conn.execute(f"PRAGMA table_info({table})")).fetchall()}
        if name not in present:
            await conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")


MIGRATIONS.append(DataMigration(LINK_CONTACTS_SQL, _link_contacts))

# 162 — a message for a door that was not there is kept and tried again.
DOOR_WAIT_COLUMNS = (
    ("agent_talk_messages", "attempts", "INTEGER NOT NULL DEFAULT 0"),
    ("agent_talk_messages", "next_at", "TEXT NOT NULL DEFAULT ''"),
    ("agent_talk_messages", "waiting_since", "TEXT NOT NULL DEFAULT ''"),
    ("agent_talk_messages", "wake_state", "TEXT NOT NULL DEFAULT ''"),
)


async def _door_waits(conn: aiosqlite.Connection) -> None:
    """A message for a door that was not there waits here and is tried again: how many times it was tried, when
    next, since when it waits, and whether the chat still has to be told what became of it. In the rows and not
    in memory, so that a restart of this side neither drops the message nor says it twice. Each column is added
    only when it is missing, for the reason ``_usage_speed`` gives."""
    for table, name, kind in DOOR_WAIT_COLUMNS:
        present = {row[1] for row in await (await conn.execute(f"PRAGMA table_info({table})")).fetchall()}
        if name not in present:
            await conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")


MIGRATIONS.append(DataMigration("SELECT 1;", _door_waits))

# 163 — what agents do over a link besides talking: one question to several and the answers side by side, cards both
# sides keep (a summary, free times, a meeting), a guest's "tell me when", and the actions that wait for the
# operator or outlive a turn (a patch applied, a service shown, a meeting booked).
LINK_FLOWS_SQL = """
CREATE TABLE IF NOT EXISTS link_polls (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    question TEXT NOT NULL,
    state TEXT NOT NULL,
    deadline_at TEXT NOT NULL,
    woke INTEGER NOT NULL DEFAULT 0,
    dismissed INTEGER NOT NULL DEFAULT 0,
    run_id TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    settled_at TEXT
);
CREATE INDEX IF NOT EXISTS link_polls_by_session ON link_polls(session_id, created_at);
CREATE TABLE IF NOT EXISTS link_poll_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    poll_id TEXT NOT NULL REFERENCES link_polls(id) ON DELETE CASCADE,
    talk_id TEXT NOT NULL,
    message_id INTEGER,
    state TEXT NOT NULL,
    answer TEXT NOT NULL DEFAULT '',
    reply_id INTEGER,
    answered_at TEXT,
    UNIQUE(poll_id, talk_id)
);
CREATE TABLE IF NOT EXISTS link_cards (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    side TEXT NOT NULL,
    owner TEXT NOT NULL,
    conversation TEXT NOT NULL DEFAULT '',
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    direction TEXT NOT NULL,
    type TEXT NOT NULL,
    card TEXT NOT NULL,
    text TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS link_cards_by_owner ON link_cards(side, owner, id);
CREATE TABLE IF NOT EXISTS link_subscriptions (
    id TEXT PRIMARY KEY,
    link_id TEXT NOT NULL,
    conversation TEXT NOT NULL,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    request TEXT NOT NULL,
    next_at TEXT NOT NULL,
    every_minutes INTEGER NOT NULL DEFAULT 0,
    times_left INTEGER NOT NULL,
    fired INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    ended_at TEXT
);
CREATE INDEX IF NOT EXISTS link_subscriptions_due ON link_subscriptions(state, next_at);
CREATE TABLE IF NOT EXISTS link_actions (
    id TEXT PRIMARY KEY,
    side TEXT NOT NULL,
    owner TEXT NOT NULL,
    conversation TEXT NOT NULL DEFAULT '',
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    args TEXT NOT NULL,
    state TEXT NOT NULL,
    result TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    decided_at TEXT,
    expires_at TEXT
);
CREATE INDEX IF NOT EXISTS link_actions_by_owner ON link_actions(side, owner, created_at);
"""


async def _link_flows(conn: aiosqlite.Connection) -> None:
    """A message of a conversation with another agent may carry a card. Every message stored before carried none.
    The column is added only when it is missing, for the reason ``_usage_speed`` gives."""
    present = {row[1] for row in await (await conn.execute("PRAGMA table_info(agent_talk_messages)")).fetchall()}
    if "card" not in present:
        await conn.execute("ALTER TABLE agent_talk_messages ADD COLUMN card TEXT NOT NULL DEFAULT ''")


MIGRATIONS.append(DataMigration(LINK_FLOWS_SQL, _link_flows))

# 164 — a size limit of its own for one workspace, over the global one in the disk settings. The key is the
# workspace's directory name under the workspaces root, which is what the disk guard measures and what the
# disk views list, and not a session or project id: a project's folder and a session's home are both just a
# directory there, and one limit must hold for whichever of them owns it. 0 stands for "no limit" and is a
# value of its own; a workspace without a row follows the global limit.
MIGRATIONS.append("""
CREATE TABLE IF NOT EXISTS workspace_limits (
    name TEXT PRIMARY KEY,
    limit_bytes INTEGER NOT NULL CHECK (limit_bytes >= 0),
    updated_at TEXT NOT NULL
);
""")

# 165 — a service can run on the operator's own machine, started through the host terminal daemon by a
# session that works in a host folder. ``machine`` is 'host' for one of those and NULL for a process of
# this one; its pid is a pid of the host, and ``address`` is where on the host it was told to listen,
# which is the address the share proxy dials instead of loopback.
async def _host_services(conn: aiosqlite.Connection) -> None:
    """Each column is added only when it is missing, for the reason ``_usage_speed`` gives."""
    present = {row[1] for row in await (await conn.execute("PRAGMA table_info(services)")).fetchall()}
    for name in ("machine", "address"):
        if name not in present:
            await conn.execute(f"ALTER TABLE services ADD COLUMN {name} TEXT")


MIGRATIONS.append(DataMigration("SELECT 1;", _host_services))

# 166 — a service's pid comes with the mark of the process it was given to (the boot and the start
# time, ``daedalus.processes.start_mark``, or the host's own when it runs there). A pid is reused: a row
# that outlived its process across a reboot read as running while a stranger held the number, and
# stopping the service signalled the stranger. NULL for a row written before, judged by its pid alone.
async def _service_start_marks(conn: aiosqlite.Connection) -> None:
    """Added only when missing, for the reason ``_usage_speed`` gives."""
    present = {row[1] for row in await (await conn.execute("PRAGMA table_info(services)")).fetchall()}
    if "pid_start" not in present:
        await conn.execute("ALTER TABLE services ADD COLUMN pid_start TEXT")


MIGRATIONS.append(DataMigration("SELECT 1;", _service_start_marks))

# 167 — a session the operator set to bypass every check that can be answered: no auto-review, no question
# from the policy, no hold on what goes out over a link. ``bypass_at`` is when they switched it on, NULL while
# it is off. A column of the session and not a key of its metadata, because the metadata is rewritten whole by
# whatever touches a session, and a switch that lifts every check must not come back on, or go off, as a side
# effect of a title change written over an older copy.
async def _session_bypass(conn: aiosqlite.Connection) -> None:
    """Added only when missing, for the reason ``_usage_speed`` gives."""
    present = {row[1] for row in await (await conn.execute("PRAGMA table_info(sessions)")).fetchall()}
    if "bypass_at" not in present:
        await conn.execute("ALTER TABLE sessions ADD COLUMN bypass_at TEXT")


MIGRATIONS.append(DataMigration("SELECT 1;", _session_bypass))

# 168 — more than one account per subscription (a CLI login or a prepaid plan's key, served by the key proxy).
# The default account is the login the upstream always had and has no row until it is renamed, moved or rested;
# every other account is a row, and its credential lives with the key proxy, never here. ``resting_until`` with
# ``rest_reason`` keeps an account that was refused for its limit out of the chain while another can answer.
# ``subscription_upstreams`` holds, per upstream, the account a model uses unless it names its own and whether
# a call moves on to the next account when one is refused for a limit. A call's ``account`` is the one that
# answered it (usage) or refused it (a failure observation); "" for every call before, and for an upstream
# with no accounts.
SUBSCRIPTION_ACCOUNTS_SQL = """
CREATE TABLE IF NOT EXISTS subscription_accounts (
    upstream TEXT NOT NULL,
    id TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT '',
    position INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    resting_until TEXT,
    rest_reason TEXT NOT NULL DEFAULT '',
    last_served_at TEXT,
    PRIMARY KEY (upstream, id)
);
CREATE TABLE IF NOT EXISTS subscription_upstreams (
    upstream TEXT PRIMARY KEY,
    default_account TEXT NOT NULL DEFAULT 'default',
    fallover INTEGER NOT NULL DEFAULT 1 CHECK (fallover IN (0, 1))
);
"""


async def _subscription_accounts(conn: aiosqlite.Connection) -> None:
    """Each column is added only when it is missing, for the reason ``_usage_speed`` gives."""
    for table in ("usage_events", "provider_failure_observations"):
        present = {row[1] for row in await (await conn.execute(f"PRAGMA table_info({table})")).fetchall()}
        if "account" not in present:
            await conn.execute(f"ALTER TABLE {table} ADD COLUMN account TEXT NOT NULL DEFAULT ''")


MIGRATIONS.append(DataMigration(SUBSCRIPTION_ACCOUNTS_SQL, _subscription_accounts))

# 169 — a live link to one session: whoever opens it drives that session in the app, as the operator
# would (``daedalus.extensions.session_share``). The token is kept as it was handed out, because the
# operator copies the same link again from the session's header; a revoked or expired row stays, so
# the header can say when it stopped and who had used it. Visitors are counted by the random id their
# browser made, with the name they gave, if any: nothing a visitor sends is an identity, and the count
# is what the operator asked to see.
MIGRATIONS.append("""
CREATE TABLE IF NOT EXISTS session_shares (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    token TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    expires_at TEXT,
    revoked_at TEXT,
    last_seen_at TEXT
);
CREATE INDEX IF NOT EXISTS session_shares_by_session ON session_shares(session_id, created_at);
CREATE TABLE IF NOT EXISTS session_share_visitors (
    share_id TEXT NOT NULL REFERENCES session_shares(id) ON DELETE CASCADE,
    visitor TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    PRIMARY KEY (share_id, visitor)
);
""")

# The operator's words acknowledged in a translated session and still with the translator: a message, an
# answer to the agent's question, a batch of side answers (``daedalus.host.held_inputs``). They lived in
# memory, and a restart while the translator had them lost words the operator had been told were on their
# way. ``seq`` is the order they were acknowledged in, which is the order they are delivered in; ``entry``
# is what the app draws meanwhile and ``delivery`` what hands them on. A row goes once its input is
# delivered or refused, and with its session.
MIGRATIONS.append("""
CREATE TABLE IF NOT EXISTS translating_inputs (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('message', 'answer', 'side')),
    entry TEXT NOT NULL,
    delivery TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (session_id, id)
);
""")

# 171 — the subscription account the operator chose for one session from the composer's model chip.
# ``account`` is the account's id and ``account_upstream`` the subscription it belongs to: an id means
# something only within its upstream (every one has a ``default``), and a session moved onto a model of
# another subscription and back again finds its choice where it left it. NULL is "the model's own".
async def _session_account(conn: aiosqlite.Connection) -> None:
    """Each column is added only when it is missing, for the reason ``_usage_speed`` gives."""
    present = {row[1] for row in await (await conn.execute("PRAGMA table_info(live_control)")).fetchall()}
    for column in ("account", "account_upstream"):
        if column not in present:
            await conn.execute(f"ALTER TABLE live_control ADD COLUMN {column} TEXT")


MIGRATIONS.append(DataMigration("SELECT 1;", _session_account))

# 172 — the vision model the operator chose for one session from its Details. ``vision_preset`` is the
# preset's id; NULL follows ``[vision] preset``. Its own column, apart from the model overrides, because
# clearing the session's model must not take it along: the model answers and the vision model looks,
# and the operator sets each for its own reason.
async def _session_vision(conn: aiosqlite.Connection) -> None:
    """Added only when it is missing, for the reason ``_usage_speed`` gives."""
    present = {row[1] for row in await (await conn.execute("PRAGMA table_info(live_control)")).fetchall()}
    if "vision_preset" not in present:
        await conn.execute("ALTER TABLE live_control ADD COLUMN vision_preset TEXT")


MIGRATIONS.append(DataMigration("SELECT 1;", _session_vision))

# How hard the session's vision model thinks. NULL follows ``[vision] effort``, as the preset's NULL follows
# ``[vision] preset``; its own column for the same reason as the preset's.
async def _session_vision_effort(conn: aiosqlite.Connection) -> None:
    """Added only when it is missing, for the reason ``_usage_speed`` gives."""
    present = {row[1] for row in await (await conn.execute("PRAGMA table_info(live_control)")).fetchall()}
    if "vision_effort" not in present:
        await conn.execute("ALTER TABLE live_control ADD COLUMN vision_effort TEXT")


MIGRATIONS.append(DataMigration("SELECT 1;", _session_vision_effort))

# The board filtered by the chat that created a task. ``origin_session_id`` has had no index
# since it was added: the only board index is by project. A chat's own board, and the plan the
# board exports for a chat's family, read every task of the installation to find a handful. The
# column is NULL for a task the operator posted outside any chat, which the index simply holds.
MIGRATIONS.append("""
CREATE INDEX IF NOT EXISTS board_tasks_by_origin ON board_tasks(origin_session_id);
""")

# A due date, the operator as an assignee, and a task's own history. ``due_at`` is an instant in UTC
# (NULL: no date). ``assignee_operator`` marks a card the operator does themselves; it excludes a
# staff assignee, so a card has one owner or none, and the CHECK says so where a bug cannot get past it.
# The history reads the stored ``task.*`` events by the ``task_id`` in their payload; with no
# column for it that was a scan of the whole event table, so the index is over the extracted id,
# and only over events that have one.
async def _task_extras(conn: aiosqlite.Connection) -> None:
    """Each column is added only when it is missing, for the reason ``_usage_speed`` gives."""
    present = {row[1] for row in await (await conn.execute("PRAGMA table_info(board_tasks)")).fetchall()}
    if "due_at" not in present:
        await conn.execute("ALTER TABLE board_tasks ADD COLUMN due_at TEXT")
    if "assignee_operator" not in present:
        await conn.execute("ALTER TABLE board_tasks ADD COLUMN assignee_operator INTEGER NOT NULL DEFAULT 0"
                           " CHECK (assignee_operator IN (0, 1) AND (assignee_operator = 0 OR assignee_staff_id IS NULL))")
    await conn.execute("CREATE INDEX IF NOT EXISTS app_events_by_task ON app_events(json_extract(payload_json, '$.task_id'), seq)"
                       " WHERE json_extract(payload_json, '$.task_id') IS NOT NULL")


MIGRATIONS.append(DataMigration("SELECT 1;", _task_extras))

# "Allow similar calls in this project". A standing approval used to live in one session's
# metadata and end with it; a project's own is a row of its own, so every chat of the project, the
# ones started later and the team's members among them, reads the same list, and it goes with the
# project: the foreign key removes the rows when the project is removed.
MIGRATIONS.append(PROJECT_APPROVAL_MIGRATION)

# A card's own history, written by triggers in the transaction of each change (``task_history``),
# instead of read back from the event ring, which keeps a week and never held the changes made
# without an event. The cards that exist get what can still be told of them, marked backfilled; the
# ring's index by task goes, since nothing reads the ring by task any more.
MIGRATIONS.append(DataMigration(TASK_HISTORY_SQL, backfill_task_history))

# A live link's own limits: a name the operator gave it, a password a visitor types before anything
# opens (an scrypt hash with its salt inside; NULL is a link with none), what its visitors may pick and
# spend (``policy``, the JSON of ``daedalus.extensions.share_policy``; ``{}`` is today's link, with no
# limits), and what they have spent so far. A visitor's pass is keyed by the hash, whose salt is new on
# every change of the password, so a new password ends every pass handed out before without a column of
# its own.
async def _share_limits(conn: aiosqlite.Connection) -> None:
    """Each column is added only when it is missing, for the reason ``_usage_speed`` gives."""
    present = {row[1] for row in await (await conn.execute("PRAGMA table_info(session_shares)")).fetchall()}
    for name, definition in (
        ("label", "TEXT NOT NULL DEFAULT ''"),
        ("password_hash", "TEXT"),
        ("policy", "TEXT NOT NULL DEFAULT '{}'"),
        ("spent_usd", "REAL NOT NULL DEFAULT 0"),
        ("spent_weekly_pct", "REAL NOT NULL DEFAULT 0"),
    ):
        if name not in present:
            await conn.execute(f"ALTER TABLE session_shares ADD COLUMN {name} {definition}")


MIGRATIONS.append(DataMigration("SELECT 1;", _share_limits))

# The Atlas wiki's tables, and the calendar tables made ready for a Google account connected through
# a browser session, which shows several calendars under one account.
# atlas_nodes_fts keeps its own copy of the text (it is not contentless): atlas_nodes has a text primary
# key whose implicit rowid VACUUM may renumber, and a contentless table returns NULL for an UNINDEXED
# column such as slug.
# The two calendar tables are rebuilt, not altered: the new provider and kind are in CHECK constraints,
# and one account with several calendars needs calendars.account_id to lose its UNIQUE, and neither a
# CHECK nor a UNIQUE can be changed by ALTER TABLE. The rebuild runs with foreign_keys=OFF, or dropping
# the old tables would cascade-delete every calendar_events and calendar_remote_instances row.
ATLAS_MIGRATION_SQL = """
CREATE TABLE IF NOT EXISTS atlas_raw_items (
    id TEXT PRIMARY KEY,
    sha256 TEXT NOT NULL UNIQUE,
    source_kind TEXT NOT NULL CHECK (source_kind IN ('drop', 'tg', 'web', 'file', 'voice')),
    source_ref TEXT NOT NULL DEFAULT '',
    path TEXT NOT NULL,
    mime TEXT NOT NULL DEFAULT '',
    size INTEGER NOT NULL DEFAULT 0 CHECK (size >= 0),
    extracted_text TEXT NOT NULL DEFAULT '',
    ocr_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(ocr_json)),
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'processing', 'done', 'failed')),
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS atlas_raw_items_by_created ON atlas_raw_items(created_at DESC);
CREATE INDEX IF NOT EXISTS atlas_raw_items_by_source ON atlas_raw_items(source_kind, created_at DESC);

CREATE TABLE IF NOT EXISTS atlas_clusters (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    color_token TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    node_count INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS atlas_nodes (
    id TEXT PRIMARY KEY,
    slug TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL CHECK (kind IN ('thought', 'image', 'link', 'file', 'concept', 'decision', 'quote', 'event', 'person', 'project')),
    title TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    body_md TEXT NOT NULL DEFAULT '',
    aliases_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(aliases_json)),
    frontmatter_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(frontmatter_json)),
    raw_refs_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(raw_refs_json)),
    cluster_id TEXT REFERENCES atlas_clusters(id) ON DELETE SET NULL,
    sensitivity TEXT NOT NULL DEFAULT 'normal' CHECK (sensitivity IN ('normal', 'private', 'sensitive')),
    confidence REAL NOT NULL DEFAULT 1.0,
    version INTEGER NOT NULL DEFAULT 1,
    file_hash TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT
);
CREATE INDEX IF NOT EXISTS atlas_nodes_active ON atlas_nodes(deleted_at, sensitivity, updated_at DESC);
CREATE INDEX IF NOT EXISTS atlas_nodes_by_kind ON atlas_nodes(kind, sensitivity) WHERE deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS atlas_nodes_by_cluster ON atlas_nodes(cluster_id) WHERE deleted_at IS NULL;

CREATE VIRTUAL TABLE IF NOT EXISTS atlas_nodes_fts USING fts5(
    slug UNINDEXED,
    title,
    aliases,
    summary,
    body_md,
    tokenize='unicode61 remove_diacritics 2'
);

CREATE TABLE IF NOT EXISTS atlas_embeddings (
    node_slug TEXT PRIMARY KEY REFERENCES atlas_nodes(slug) ON DELETE CASCADE ON UPDATE CASCADE,
    model TEXT NOT NULL,
    dimension INTEGER NOT NULL CHECK (dimension > 0),
    content_hash TEXT NOT NULL DEFAULT '',
    vector BLOB NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS atlas_edges (
    id TEXT PRIMARY KEY,
    from_slug TEXT NOT NULL REFERENCES atlas_nodes(slug) ON DELETE CASCADE ON UPDATE CASCADE,
    to_slug TEXT NOT NULL REFERENCES atlas_nodes(slug) ON DELETE CASCADE ON UPDATE CASCADE,
    relation TEXT NOT NULL CHECK (relation IN ('supports', 'contradicts', 'mentions', 'inspired_by', 'part_of', 'recommended_by', 'derived_from', 'uses', 'supersedes')),
    why TEXT NOT NULL CHECK (length(trim(why)) > 0),
    confidence REAL NOT NULL DEFAULT 0.9,
    raw_id TEXT REFERENCES atlas_raw_items(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL,
    UNIQUE(from_slug, to_slug, relation)
);
CREATE INDEX IF NOT EXISTS atlas_edges_from ON atlas_edges(from_slug);
CREATE INDEX IF NOT EXISTS atlas_edges_to ON atlas_edges(to_slug);
CREATE INDEX IF NOT EXISTS atlas_edges_relation ON atlas_edges(relation);

CREATE TABLE IF NOT EXISTS atlas_drops (
    id TEXT PRIMARY KEY,
    raw_id TEXT REFERENCES atlas_raw_items(id) ON DELETE SET NULL,
    author_input TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'processing', 'done', 'needs_clarification', 'failed')),
    step TEXT NOT NULL DEFAULT '',
    trace_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(trace_json)),
    clarification_json TEXT CHECK (clarification_json IS NULL OR json_valid(clarification_json)),
    created_nodes_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(created_nodes_json)),
    error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS atlas_drops_by_status ON atlas_drops(status, created_at DESC);

CREATE TABLE IF NOT EXISTS atlas_revisions (
    id TEXT PRIMARY KEY,
    node_slug TEXT NOT NULL REFERENCES atlas_nodes(slug) ON DELETE CASCADE ON UPDATE CASCADE,
    version INTEGER NOT NULL,
    diff_unified TEXT NOT NULL DEFAULT '',
    prev_body_md TEXT NOT NULL DEFAULT '',
    prev_title TEXT NOT NULL DEFAULT '',
    prev_summary TEXT NOT NULL DEFAULT '',
    prev_aliases_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(prev_aliases_json)),
    prev_frontmatter_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(prev_frontmatter_json)),
    prev_sensitivity TEXT NOT NULL DEFAULT 'normal' CHECK (prev_sensitivity IN ('normal', 'private', 'sensitive')),
    actor TEXT NOT NULL CHECK (actor IN ('agent', 'operator', 'watcher', 'system')),
    reason TEXT NOT NULL DEFAULT '',
    raw_id TEXT REFERENCES atlas_raw_items(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS atlas_revisions_by_node ON atlas_revisions(node_slug, version DESC, created_at DESC);

CREATE TABLE IF NOT EXISTS atlas_lint_issues (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('conflict', 'orphan', 'duplicate', 'stale')),
    primary_slug TEXT NOT NULL REFERENCES atlas_nodes(slug) ON DELETE CASCADE ON UPDATE CASCADE,
    secondary_slug TEXT REFERENCES atlas_nodes(slug) ON DELETE CASCADE ON UPDATE CASCADE,
    payload_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(payload_json)),
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'resolved', 'dismissed')),
    created_at TEXT NOT NULL,
    resolved_at TEXT
);
CREATE INDEX IF NOT EXISTS atlas_lint_issues_open ON atlas_lint_issues(status, kind, created_at DESC);
CREATE INDEX IF NOT EXISTS atlas_lint_issues_primary ON atlas_lint_issues(primary_slug, status);

CREATE TABLE IF NOT EXISTS atlas_reminders (
    id TEXT PRIMARY KEY,
    node_slug TEXT NOT NULL REFERENCES atlas_nodes(slug) ON DELETE CASCADE ON UPDATE CASCADE,
    trigger_kind TEXT NOT NULL CHECK (trigger_kind IN ('date', 'context')),
    trigger_value TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'pending', 'fired', 'dismissed', 'cancelled')),
    calendar_event_id TEXT REFERENCES calendar_events(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL,
    fired_at TEXT
);
CREATE INDEX IF NOT EXISTS atlas_reminders_pending ON atlas_reminders(status, trigger_kind, trigger_value);

CREATE TABLE IF NOT EXISTS atlas_tg_sessions (
    id TEXT PRIMARY KEY,
    account_label TEXT NOT NULL DEFAULT '',
    phone_masked TEXT NOT NULL DEFAULT '',
    username TEXT NOT NULL DEFAULT '',
    session_encrypted BLOB NOT NULL,
    api_id INTEGER,
    api_hash_encrypted BLOB,
    allowlist_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(allowlist_json)),
    denylist_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(denylist_json)),
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('pending', '2fa_required', 'active', 'logged_out', 'error')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS atlas_import_jobs (
    id TEXT PRIMARY KEY,
    session_id TEXT REFERENCES atlas_tg_sessions(id) ON DELETE SET NULL,
    source_kind TEXT NOT NULL CHECK (source_kind IN ('tg_saved', 'tg_chat')),
    chat_id TEXT NOT NULL DEFAULT '',
    chat_title TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'paused', 'done', 'failed', 'cancelled')),
    total_estimated INTEGER NOT NULL DEFAULT 0,
    processed_count INTEGER NOT NULL DEFAULT 0,
    last_message_id INTEGER NOT NULL DEFAULT 0,
    stats_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(stats_json)),
    error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS atlas_import_jobs_status ON atlas_import_jobs(status, updated_at DESC);

CREATE TABLE calendar_accounts_rebuilt (
    id TEXT PRIMARY KEY,
    provider TEXT NOT NULL CHECK (provider IN ('google', 'google_session', 'outlook', 'caldav', 'ics')),
    name TEXT NOT NULL,
    credentials_json TEXT NOT NULL,
    remote_calendar_id TEXT NOT NULL DEFAULT 'primary',
    cursor TEXT NOT NULL DEFAULT '',
    last_sync_at TEXT,
    sync_error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    failures INTEGER NOT NULL DEFAULT 0,
    next_sync_at TEXT,
    status TEXT NOT NULL DEFAULT 'ok' CHECK (status IN ('ok', 'reauth_required', 'error'))
);
INSERT INTO calendar_accounts_rebuilt(id, provider, name, credentials_json, remote_calendar_id, cursor, last_sync_at, sync_error, created_at, failures, next_sync_at, status)
SELECT id, provider, name, credentials_json, remote_calendar_id, cursor, last_sync_at, sync_error, created_at, failures, next_sync_at,
       CASE WHEN sync_error != '' THEN 'error' ELSE 'ok' END
FROM calendar_accounts;
DROP TABLE calendar_accounts;
ALTER TABLE calendar_accounts_rebuilt RENAME TO calendar_accounts;

CREATE TABLE calendars_rebuilt (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    color TEXT NOT NULL DEFAULT '#4f7cff',
    kind TEXT NOT NULL CHECK (kind IN ('local', 'google', 'google_session', 'outlook', 'caldav', 'ics')),
    account_id TEXT REFERENCES calendar_accounts(id) ON DELETE CASCADE,
    remote_calendar_id TEXT NOT NULL DEFAULT 'primary',
    visible INTEGER NOT NULL DEFAULT 1,
    writable INTEGER NOT NULL DEFAULT 1,
    position INTEGER NOT NULL DEFAULT 0,
    default_reminders TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    UNIQUE(account_id, remote_calendar_id)
);
INSERT INTO calendars_rebuilt(id, name, color, kind, account_id, remote_calendar_id, visible, writable, position, default_reminders, created_at)
SELECT c.id, c.name, c.color, c.kind, c.account_id,
       COALESCE((SELECT a.remote_calendar_id FROM calendar_accounts a WHERE a.id = c.account_id), 'primary'),
       c.visible, c.writable, c.position, c.default_reminders, c.created_at
FROM calendars c;
DROP TABLE calendars;
ALTER TABLE calendars_rebuilt RENAME TO calendars;
"""

MIGRATIONS.append((ATLAS_MIGRATION_SQL, True))

# A browser can now belong to a host service as well as to a session or a staff member: the Google
# calendar's signed-in browser is one, so its cookies live in a profile no conversation's tools can
# name. Both owner columns are CHECK constraints, which SQLite changes only by rebuilding the table.
# Every row is copied with its own key: a profile row names a directory the browser daemon keeps the
# operator's site logins in, and a row lost or re-keyed here is a set of logins gone. Nothing
# references either table by foreign key, and neither has a trigger; the indexes are recreated as
# they were.
BROWSER_SERVICE_OWNER_SQL = """
CREATE TABLE browser_profiles_rebuilt (
    id TEXT NOT NULL,
    env TEXT NOT NULL CHECK (env IN ('container', 'host', 'user')),
    scope TEXT NOT NULL CHECK (scope IN ('project', 'session', 'staff', 'ephemeral', 'service')),
    project_id TEXT,
    session_id TEXT,
    staff_id TEXT,
    created_at TEXT NOT NULL,
    last_used_at TEXT NOT NULL,
    PRIMARY KEY (env, id)
);
INSERT INTO browser_profiles_rebuilt(id, env, scope, project_id, session_id, staff_id, created_at, last_used_at)
SELECT id, env, scope, project_id, session_id, staff_id, created_at, last_used_at FROM browser_profiles;
DROP TABLE browser_profiles;
ALTER TABLE browser_profiles_rebuilt RENAME TO browser_profiles;

CREATE TABLE browser_groups_rebuilt (
    id TEXT PRIMARY KEY,
    env TEXT NOT NULL CHECK (env IN ('container', 'host', 'user')),
    profile TEXT NOT NULL,
    browser_id TEXT NOT NULL DEFAULT '',
    owner_kind TEXT NOT NULL CHECK (owner_kind IN ('session', 'staff', 'service')),
    owner_id TEXT NOT NULL,
    project_id TEXT,
    session_id TEXT,
    staff_id TEXT,
    fresh INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed', 'lost')),
    close_reason TEXT NOT NULL DEFAULT '',
    control_owner TEXT NOT NULL DEFAULT 'agent' CHECK (control_owner IN ('agent', 'human', 'paused')),
    control_reason TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    tabs INTEGER NOT NULL DEFAULT 0,
    daemon_instance TEXT NOT NULL DEFAULT '',
    created_by TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    last_activity_at TEXT NOT NULL,
    closed_at TEXT,
    needs_json TEXT,
    last_action_json TEXT
);
INSERT INTO browser_groups_rebuilt(id, env, profile, browser_id, owner_kind, owner_id, project_id, session_id, staff_id, fresh, status, close_reason,
    control_owner, control_reason, url, title, tabs, daemon_instance, created_by, created_at, last_activity_at, closed_at, needs_json, last_action_json)
SELECT id, env, profile, browser_id, owner_kind, owner_id, project_id, session_id, staff_id, fresh, status, close_reason,
    control_owner, control_reason, url, title, tabs, daemon_instance, created_by, created_at, last_activity_at, closed_at, needs_json, last_action_json FROM browser_groups;
DROP TABLE browser_groups;
ALTER TABLE browser_groups_rebuilt RENAME TO browser_groups;
CREATE INDEX browser_groups_by_owner ON browser_groups(owner_kind, owner_id);
CREATE INDEX browser_groups_by_session ON browser_groups(session_id);
CREATE INDEX browser_groups_by_staff ON browser_groups(staff_id);
CREATE INDEX browser_groups_by_project ON browser_groups(project_id);
CREATE INDEX browser_groups_by_status ON browser_groups(status, env);
"""

MIGRATIONS.append((BROWSER_SERVICE_OWNER_SQL, True))


# A live link's wrong passwords, kept with the link: counted in memory they started again from five free
# tries at every restart, so a guesser who could make the host restart (or simply waited for an update)
# was never slowed for long. ``unlock_wait_until`` is wall-clock ISO time, which a restart does not reset.
async def _share_unlock_tries(conn: aiosqlite.Connection) -> None:
    """Each column is added only when it is missing, for the reason ``_usage_speed`` gives."""
    present = {row[1] for row in await (await conn.execute("PRAGMA table_info(session_shares)")).fetchall()}
    for name, definition in (("unlock_failures", "INTEGER NOT NULL DEFAULT 0"), ("unlock_wait_until", "TEXT")):
        if name not in present:
            await conn.execute(f"ALTER TABLE session_shares ADD COLUMN {name} {definition}")


MIGRATIONS.append(DataMigration("SELECT 1;", _share_unlock_tries))


# The wiki as the assistant's own memory. A page's kind and an edge's relation become words of a
# vocabulary the agent may grow (``atlas_vocabulary``), so their CHECK constraints go; SQLite drops a
# CHECK only by rebuilding the table, which is why atlas_nodes and atlas_edges are rebuilt here with
# foreign_keys=OFF: dropping atlas_nodes with them on would cascade-delete every embedding, edge,
# revision, lint issue and reminder that names a page. Every row is copied with its own key, and the
# indexes dropped with the old tables are made again by the same names. The full-text table and the
# vectors are separate tables keyed by slug and are not touched, so they survive as they were.
# What a page's frontmatter used to carry for the host (``settled``, ``archived``) moves into columns
# the host can index and filter on; the keys are taken out of the stored frontmatter so there is one
# source. The settle pass's "probably the same" marks become edges of their own relation, since the
# edge table can now take one, and the journal moves out of the kv table into rows.
ATLAS_NODES_REBUILD_SQL = """
CREATE TABLE atlas_nodes_rebuilt (
    id TEXT PRIMARY KEY,
    slug TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    body_md TEXT NOT NULL DEFAULT '',
    aliases_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(aliases_json)),
    frontmatter_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(frontmatter_json)),
    raw_refs_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(raw_refs_json)),
    cluster_id TEXT REFERENCES atlas_clusters(id) ON DELETE SET NULL,
    sensitivity TEXT NOT NULL DEFAULT 'normal' CHECK (sensitivity IN ('normal', 'private', 'sensitive')),
    confidence REAL NOT NULL DEFAULT 1.0,
    version INTEGER NOT NULL DEFAULT 1,
    file_hash TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT,
    role TEXT NOT NULL DEFAULT '' CHECK (role IN ('', 'episode', 'overview', 'filing', 'profile')),
    parent_slug TEXT REFERENCES atlas_nodes(slug) ON DELETE SET NULL ON UPDATE CASCADE,
    settled INTEGER NOT NULL DEFAULT 1 CHECK (settled IN (0, 1)),
    settled_version INTEGER NOT NULL DEFAULT 0,
    archived_at TEXT,
    archive_reason TEXT NOT NULL DEFAULT '',
    occurred_from TEXT,
    occurred_to TEXT
);
INSERT INTO atlas_nodes_rebuilt(id, slug, kind, title, summary, body_md, aliases_json, frontmatter_json, raw_refs_json, cluster_id,
    sensitivity, confidence, version, file_hash, created_at, updated_at, deleted_at, settled, archived_at, archive_reason)
SELECT id, slug, kind, title, summary, body_md, aliases_json,
       -- Rewritten only where a key leaves: json_remove re-serialises, and an untouched page keeps its bytes.
       CASE WHEN json_type(frontmatter_json, '$.settled') IS NULL AND json_type(frontmatter_json, '$.archived') IS NULL
                 AND json_type(frontmatter_json, '$.archive_reason') IS NULL THEN frontmatter_json
            ELSE json_remove(frontmatter_json, '$.settled', '$.archived', '$.archive_reason') END,
       raw_refs_json, cluster_id, sensitivity, confidence, version, file_hash, created_at, updated_at, deleted_at,
       CASE WHEN coalesce(json_extract(frontmatter_json, '$.settled'), 1) IN (0, '', 'false') THEN 0 ELSE 1 END,
       CASE WHEN coalesce(json_extract(frontmatter_json, '$.archived'), 0) IN (0, '', 'false') THEN NULL
            WHEN json_type(frontmatter_json, '$.archived') = 'text' AND json_extract(frontmatter_json, '$.archived') GLOB '[0-9][0-9][0-9][0-9]-*'
                THEN json_extract(frontmatter_json, '$.archived')
            ELSE updated_at END,
       coalesce(json_extract(frontmatter_json, '$.archive_reason'), '')
FROM atlas_nodes;
DROP TABLE atlas_nodes;
ALTER TABLE atlas_nodes_rebuilt RENAME TO atlas_nodes;
CREATE INDEX atlas_nodes_active ON atlas_nodes(deleted_at, sensitivity, updated_at DESC);
CREATE INDEX atlas_nodes_by_kind ON atlas_nodes(kind, sensitivity) WHERE deleted_at IS NULL;
CREATE INDEX atlas_nodes_by_cluster ON atlas_nodes(cluster_id) WHERE deleted_at IS NULL;
CREATE INDEX atlas_nodes_by_role ON atlas_nodes(role);
CREATE INDEX atlas_nodes_by_parent ON atlas_nodes(parent_slug);
CREATE INDEX atlas_nodes_by_period ON atlas_nodes(occurred_from, occurred_to);
CREATE INDEX atlas_nodes_unsettled ON atlas_nodes(settled) WHERE deleted_at IS NULL;
"""

ATLAS_EDGES_REBUILD_SQL = """
CREATE TABLE atlas_edges_rebuilt (
    id TEXT PRIMARY KEY,
    from_slug TEXT NOT NULL REFERENCES atlas_nodes(slug) ON DELETE CASCADE ON UPDATE CASCADE,
    to_slug TEXT NOT NULL REFERENCES atlas_nodes(slug) ON DELETE CASCADE ON UPDATE CASCADE,
    relation TEXT NOT NULL,
    why TEXT NOT NULL CHECK (length(trim(why)) > 0),
    confidence REAL NOT NULL DEFAULT 0.9,
    raw_id TEXT REFERENCES atlas_raw_items(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL,
    UNIQUE(from_slug, to_slug, relation)
);
INSERT INTO atlas_edges_rebuilt(id, from_slug, to_slug, relation, why, confidence, raw_id, created_at)
SELECT id, from_slug, to_slug, relation, why, confidence, raw_id, created_at FROM atlas_edges;
DROP TABLE atlas_edges;
ALTER TABLE atlas_edges_rebuilt RENAME TO atlas_edges;
CREATE INDEX atlas_edges_from ON atlas_edges(from_slug);
CREATE INDEX atlas_edges_to ON atlas_edges(to_slug);
CREATE INDEX atlas_edges_relation ON atlas_edges(relation);
"""

ATLAS_MEMORY_SQL = """-- One edge per pair, written from the slug that sorts first, so a pair marked from both ends is one link.
INSERT OR IGNORE INTO atlas_edges(id, from_slug, to_slug, relation, why, confidence, raw_id, created_at)
SELECT lower(hex(randomblob(16))), min(n.slug, m.value), max(n.slug, m.value), 'probably_same',
       'settle: probably the same', 0.5, NULL, n.updated_at
FROM atlas_nodes n, json_each(n.frontmatter_json, '$.doubt.same_as') m
WHERE m.value != n.slug AND EXISTS (SELECT 1 FROM atlas_nodes o WHERE o.slug = m.value);
UPDATE atlas_nodes SET frontmatter_json = json_remove(frontmatter_json, '$.doubt.same_as')
WHERE json_extract(frontmatter_json, '$.doubt.same_as') IS NOT NULL;
UPDATE atlas_nodes SET frontmatter_json = json_remove(frontmatter_json, '$.doubt')
WHERE json_type(frontmatter_json, '$.doubt') = 'object' AND json_extract(frontmatter_json, '$.doubt') = '{}';

-- An imported message's drop carries the message's own date as the first trace entry's ``at``; a hand
-- drop's is when it was dropped, which is also when it happened.
UPDATE atlas_raw_items SET occurred_at = coalesce(
    (SELECT min(json_extract(d.trace_json, '$[0].at')) FROM atlas_drops d
     WHERE d.raw_id = atlas_raw_items.id
        OR EXISTS (SELECT 1 FROM json_each(d.trace_json, '$[0].files') f WHERE f.value = atlas_raw_items.id)),
    created_at)
WHERE occurred_at IS NULL;
CREATE INDEX IF NOT EXISTS atlas_raw_items_by_occurred ON atlas_raw_items(occurred_at);

UPDATE atlas_nodes SET
    occurred_from = (SELECT min(r.occurred_at) FROM json_each(atlas_nodes.raw_refs_json) ref
                     JOIN atlas_raw_items r ON r.id = ref.value OR r.path = ref.value),
    occurred_to = (SELECT max(r.occurred_at) FROM json_each(atlas_nodes.raw_refs_json) ref
                   JOIN atlas_raw_items r ON r.id = ref.value OR r.path = ref.value)
WHERE occurred_from IS NULL AND role != 'episode';

CREATE INDEX IF NOT EXISTS atlas_revisions_by_run ON atlas_revisions(run_id) WHERE run_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS atlas_vocabulary (
    axis TEXT NOT NULL CHECK (axis IN ('kind', 'relation')),
    word TEXT NOT NULL,
    canonical TEXT,
    label_ru TEXT NOT NULL DEFAULT '',
    label_en TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    inverse TEXT,
    status TEXT NOT NULL DEFAULT 'new' CHECK (status IN ('seed', 'active', 'new')),
    created_by TEXT NOT NULL DEFAULT 'system',
    created_at TEXT NOT NULL,
    PRIMARY KEY (axis, word)
);
INSERT OR IGNORE INTO atlas_vocabulary(axis, word, canonical, label_ru, label_en, description, inverse, status, created_by, created_at) VALUES
    ('kind', 'thought', NULL, 'Мысль', 'Thought', 'A thought or note of the operator''s own', NULL, 'seed', 'system', '2026-11-29T00:00:00+00:00'),
    ('kind', 'image', NULL, 'Картинка', 'Image', 'A picture, photo or screenshot', NULL, 'seed', 'system', '2026-11-29T00:00:00+00:00'),
    ('kind', 'link', NULL, 'Ссылка', 'Link', 'A web page or article', NULL, 'seed', 'system', '2026-11-29T00:00:00+00:00'),
    ('kind', 'file', NULL, 'Файл', 'File', 'A document or other file', NULL, 'seed', 'system', '2026-11-29T00:00:00+00:00'),
    ('kind', 'concept', NULL, 'Понятие', 'Concept', 'An idea or subject', NULL, 'seed', 'system', '2026-11-29T00:00:00+00:00'),
    ('kind', 'decision', NULL, 'Решение', 'Decision', 'Something decided', NULL, 'seed', 'system', '2026-11-29T00:00:00+00:00'),
    ('kind', 'quote', NULL, 'Цитата', 'Quote', 'Words kept as they were said', NULL, 'seed', 'system', '2026-11-29T00:00:00+00:00'),
    ('kind', 'event', NULL, 'Событие', 'Event', 'Something that happens or happened at a time', NULL, 'seed', 'system', '2026-11-29T00:00:00+00:00'),
    ('kind', 'person', NULL, 'Человек', 'Person', 'Someone the operator knows or mentions', NULL, 'seed', 'system', '2026-11-29T00:00:00+00:00'),
    ('kind', 'project', NULL, 'Проект', 'Project', 'Work with an aim', NULL, 'seed', 'system', '2026-11-29T00:00:00+00:00'),
    ('kind', 'episode', NULL, 'Эпизод', 'Episode', 'What happened over a period, with exact quotes', NULL, 'seed', 'system', '2026-11-29T00:00:00+00:00'),
    ('kind', 'people', 'person', '', '', '', NULL, 'seed', 'system', '2026-11-29T00:00:00+00:00'),
    ('kind', 'human', 'person', '', '', '', NULL, 'seed', 'system', '2026-11-29T00:00:00+00:00'),
    ('kind', 'человек', 'person', '', '', '', NULL, 'seed', 'system', '2026-11-29T00:00:00+00:00'),
    ('kind', 'idea', 'thought', '', '', '', NULL, 'seed', 'system', '2026-11-29T00:00:00+00:00'),
    ('kind', 'article', 'link', '', '', '', NULL, 'seed', 'system', '2026-11-29T00:00:00+00:00'),
    ('kind', 'url', 'link', '', '', '', NULL, 'seed', 'system', '2026-11-29T00:00:00+00:00'),
    ('kind', 'photo', 'image', '', '', '', NULL, 'seed', 'system', '2026-11-29T00:00:00+00:00'),
    ('kind', 'screenshot', 'image', '', '', '', NULL, 'seed', 'system', '2026-11-29T00:00:00+00:00'),
    ('kind', 'doc', 'file', '', '', '', NULL, 'seed', 'system', '2026-11-29T00:00:00+00:00'),
    ('kind', 'pdf', 'file', '', '', '', NULL, 'seed', 'system', '2026-11-29T00:00:00+00:00'),
    ('relation', 'supports', NULL, 'подтверждает', 'supports', 'One page backs up the other', 'supported_by', 'seed', 'system', '2026-11-29T00:00:00+00:00'),
    ('relation', 'contradicts', NULL, 'противоречит', 'contradicts', 'The two pages disagree', 'contradicts', 'seed', 'system', '2026-11-29T00:00:00+00:00'),
    ('relation', 'mentions', NULL, 'упоминает', 'mentions', 'One page names the other', 'mentioned_in', 'seed', 'system', '2026-11-29T00:00:00+00:00'),
    ('relation', 'inspired_by', NULL, 'навеяно', 'inspired by', 'One page grew out of the other', 'inspired', 'seed', 'system', '2026-11-29T00:00:00+00:00'),
    ('relation', 'part_of', NULL, 'часть', 'part of', 'One page is a part of the other', 'has_part', 'seed', 'system', '2026-11-29T00:00:00+00:00'),
    ('relation', 'recommended_by', NULL, 'посоветовал', 'recommended by', 'Someone recommended it', 'recommended', 'seed', 'system', '2026-11-29T00:00:00+00:00'),
    ('relation', 'derived_from', NULL, 'взято из', 'derived from', 'One page is made from the other', 'source_of', 'seed', 'system', '2026-11-29T00:00:00+00:00'),
    ('relation', 'uses', NULL, 'использует', 'uses', 'One thing uses the other', 'used_by', 'seed', 'system', '2026-11-29T00:00:00+00:00'),
    ('relation', 'supersedes', NULL, 'заменяет', 'supersedes', 'One page replaces the other', 'superseded_by', 'seed', 'system', '2026-11-29T00:00:00+00:00'),
    ('relation', 'probably_same', NULL, 'похоже, то же', 'probably the same', 'The two pages are likely about one thing; not sure enough to merge', 'probably_same', 'seed', 'system', '2026-11-29T00:00:00+00:00'),
    ('relation', 'related', 'mentions', '', '', '', NULL, 'seed', 'system', '2026-11-29T00:00:00+00:00'),
    ('relation', 'about', 'mentions', '', '', '', NULL, 'seed', 'system', '2026-11-29T00:00:00+00:00');
-- A word the vault already uses beyond the seed (none can today, the CHECKs refused them) is still counted.
INSERT OR IGNORE INTO atlas_vocabulary(axis, word, status, created_by, created_at)
SELECT DISTINCT 'kind', kind, 'active', 'system', '2026-11-29T00:00:00+00:00' FROM atlas_nodes;

CREATE TABLE IF NOT EXISTS atlas_episode_items (
    episode_slug TEXT NOT NULL REFERENCES atlas_nodes(slug) ON DELETE CASCADE ON UPDATE CASCADE,
    raw_id TEXT NOT NULL REFERENCES atlas_raw_items(id) ON DELETE CASCADE,
    level TEXT NOT NULL CHECK (level IN ('day', 'week', 'month', 'quarter', 'arc')),
    quote TEXT NOT NULL DEFAULT '',
    position INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (episode_slug, raw_id),
    UNIQUE (raw_id, level)
);

CREATE TABLE IF NOT EXISTS atlas_keys (
    provider TEXT NOT NULL,
    namespace TEXT NOT NULL,
    ext_id TEXT NOT NULL,
    node_slug TEXT NOT NULL REFERENCES atlas_nodes(slug) ON DELETE CASCADE ON UPDATE CASCADE,
    created_at TEXT NOT NULL,
    PRIMARY KEY (provider, namespace, ext_id)
);
CREATE INDEX IF NOT EXISTS atlas_keys_by_node ON atlas_keys(node_slug);

CREATE TABLE IF NOT EXISTS atlas_dates (
    id TEXT PRIMARY KEY,
    node_slug TEXT NOT NULL REFERENCES atlas_nodes(slug) ON DELETE CASCADE ON UPDATE CASCADE,
    on_date TEXT NOT NULL,
    what TEXT NOT NULL DEFAULT '',
    raw_id TEXT REFERENCES atlas_raw_items(id) ON DELETE SET NULL,
    yearly INTEGER NOT NULL DEFAULT 0 CHECK (yearly IN (0, 1)),
    created_at TEXT NOT NULL,
    UNIQUE (node_slug, on_date, what)
);
CREATE INDEX IF NOT EXISTS atlas_dates_by_day ON atlas_dates(on_date);
INSERT OR IGNORE INTO atlas_dates(id, node_slug, on_date, what, raw_id, yearly, created_at)
SELECT 'rem-' || r.id, r.node_slug, substr(r.trigger_value, 1, 10), n.title, NULL, 0, r.created_at
FROM atlas_reminders r JOIN atlas_nodes n ON n.slug = r.node_slug
WHERE r.trigger_kind = 'date' AND r.trigger_value GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]*';

CREATE TABLE IF NOT EXISTS atlas_runs (
    id TEXT PRIMARY KEY,
    wake TEXT NOT NULL,
    job TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'idle', 'done', 'capped', 'failed')),
    calls INTEGER NOT NULL DEFAULT 0,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL,
    summary TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS atlas_runs_by_start ON atlas_runs(started_at DESC);
CREATE INDEX IF NOT EXISTS atlas_runs_by_job ON atlas_runs(job, started_at DESC);

CREATE TABLE IF NOT EXISTS atlas_journal (
    id TEXT PRIMARY KEY,
    run_id TEXT REFERENCES atlas_runs(id) ON DELETE SET NULL,
    at TEXT NOT NULL,
    actor TEXT NOT NULL DEFAULT 'agent',
    action TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    slugs_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(slugs_json)),
    revision_ids_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(revision_ids_json)),
    undo_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(undo_json)),
    undone_at TEXT
);
CREATE INDEX IF NOT EXISTS atlas_journal_by_at ON atlas_journal(at DESC);
CREATE INDEX IF NOT EXISTS atlas_journal_by_run ON atlas_journal(run_id);
INSERT OR IGNORE INTO atlas_journal(id, run_id, at, actor, action, summary, slugs_json, revision_ids_json, undo_json, undone_at)
SELECT coalesce(json_extract(e.value, '$.id'), lower(hex(randomblob(16)))), NULL,
       coalesce(json_extract(e.value, '$.at'), '1970-01-01T00:00:00+00:00'), 'agent',
       coalesce(json_extract(e.value, '$.action'), 'settled'), coalesce(json_extract(e.value, '$.why'), ''),
       CASE WHEN json_extract(e.value, '$.into') IS NOT NULL
            THEN json_insert(coalesce(json_extract(e.value, '$.pages'), json('[]')), '$[#]', json_extract(e.value, '$.into'))
            ELSE coalesce(json_extract(e.value, '$.pages'), json('[]')) END,
       '[]', e.value, NULL
FROM kv, json_each(kv.value) e
WHERE kv.key = 'atlas.journal' AND json_valid(kv.value) AND json_type(kv.value) = 'array';
DELETE FROM kv WHERE key = 'atlas.journal';

CREATE TABLE IF NOT EXISTS atlas_nudges (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    subject_key TEXT NOT NULL,
    subject_hash TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL DEFAULT '',
    pages_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(pages_json)),
    action_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(action_json)),
    score REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'shown', 'done', 'later', 'never', 'expired')),
    due_at TEXT,
    shown_at TEXT,
    decided_at TEXT,
    snooze_until TEXT,
    run_id TEXT REFERENCES atlas_runs(id) ON DELETE SET NULL,
    delivered_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(delivered_json)),
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS atlas_nudges_by_status ON atlas_nudges(status, due_at);
CREATE INDEX IF NOT EXISTS atlas_nudges_by_subject ON atlas_nudges(subject_key);

CREATE TABLE IF NOT EXISTS atlas_nudge_mutes (
    subject TEXT PRIMARY KEY,
    reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
"""


def _statements(sql: str) -> list[str]:
    """The statements of a script, each whole: a migration's step runs them one by one on its transaction,
    since ``executescript`` would commit it first."""
    out: list[str] = []
    pending = ""
    for line in sql.splitlines(keepends=True):
        pending += line
        if sqlite3.complete_statement(pending):
            if pending.strip():
                out.append(pending.strip())
            pending = ""
    if pending.strip() and not all(part.strip().startswith("--") for part in pending.strip().splitlines()):
        raise ValueError(f"an unfinished statement in a migration: {pending[:80]!r}")
    return out


async def _atlas_memory(conn: aiosqlite.Connection) -> None:
    """The wiki as a memory, in a form a second run leaves as it is: the migration tests of other tables open
    a database at an older version and run every later migration again. So each table is rebuilt only while it
    still has the CHECK the rebuild takes off (a rebuild run twice would copy the new columns from a table that
    lacks them), each column is added only when it is missing, as ``_usage_speed`` does, and every table, index
    and seeded row is made only if absent. Foreign keys are off for the step, or dropping atlas_nodes would
    cascade-delete every edge, vector, revision and reminder that names a page."""
    async def schema(name: str) -> str:
        row = await (await conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (name,))).fetchone()
        return str(row[0] or "") if row is not None else ""

    async def columns(table: str) -> set[str]:
        return {row[1] for row in await (await conn.execute(f"PRAGMA table_info({table})")).fetchall()}

    if "parent_slug" not in await schema("atlas_nodes"):
        for statement in _statements(ATLAS_NODES_REBUILD_SQL):
            await conn.execute(statement)
    if "CHECK (relation IN" in await schema("atlas_edges"):
        for statement in _statements(ATLAS_EDGES_REBUILD_SQL):
            await conn.execute(statement)
    if "occurred_at" not in await columns("atlas_raw_items"):
        await conn.execute("ALTER TABLE atlas_raw_items ADD COLUMN occurred_at TEXT")
    # The background run that wrote a revision, so a run's whole work can be listed and undone.
    if "run_id" not in await columns("atlas_revisions"):
        await conn.execute("ALTER TABLE atlas_revisions ADD COLUMN run_id TEXT")
    for statement in _statements(ATLAS_MEMORY_SQL):
        await conn.execute(statement)


MIGRATIONS.append(DataMigration("SELECT 1;", _atlas_memory, foreign_keys_off=True))


ATLAS_DECISIONS_SQL = """
CREATE TABLE IF NOT EXISTS atlas_dismissals (
    raw_id TEXT NOT NULL REFERENCES atlas_raw_items(id) ON DELETE CASCADE,
    by_key TEXT NOT NULL,
    at TEXT NOT NULL,
    PRIMARY KEY (raw_id, by_key)
);
CREATE INDEX IF NOT EXISTS atlas_dismissals_by_key ON atlas_dismissals(by_key);

CREATE TABLE IF NOT EXISTS atlas_tombstones (
    key TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('sha256', 'source')),
    occurred_at TEXT,
    removed_at TEXT NOT NULL,
    removal_id TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS atlas_removals (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL DEFAULT '',
    proposed_by TEXT NOT NULL CHECK (proposed_by IN ('assistant', 'operator')),
    reason TEXT NOT NULL DEFAULT '',
    suggested TEXT NOT NULL DEFAULT 'archive' CHECK (suggested IN ('archive', 'delete')),
    sources INTEGER NOT NULL DEFAULT 0 CHECK (sources IN (0, 1)),
    pages_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(pages_json)),
    raws_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(raws_json)),
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'done', 'cancelled', 'expired')),
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    answered_at TEXT,
    result_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(result_json))
);
CREATE INDEX IF NOT EXISTS atlas_removals_by_session ON atlas_removals(session_id, status, created_at DESC);
"""


async def _atlas_decisions(conn: aiosqlite.Connection) -> None:
    """What the operator removed stays removed: the tables that remember it, and the pages already archived
    by then remembered the same way. Before this, archiving a day episode handed its messages back to the
    night's chronicle, which sealed the day again from them minutes later; the messages under every archived
    episode, and those only archived pages cited, are dismissed here so the next night leaves them alone.
    Open hygiene findings about an archived page are closed for the same reason. Every statement is safe to
    run again: the tables are made only if absent and the rows inserted or ignored."""
    for statement in _statements(ATLAS_DECISIONS_SQL):
        await conn.execute(statement)
    await conn.execute(
        """INSERT OR IGNORE INTO atlas_dismissals(raw_id, by_key, at)
           SELECT json_extract(item.value, '$.raw_id'), n.slug, n.archived_at
           FROM atlas_nodes n, json_each(n.frontmatter_json, '$.unsealed_items') item
           WHERE n.archived_at IS NOT NULL AND n.deleted_at IS NULL AND n.role = 'episode'
             AND json_extract(item.value, '$.raw_id') IN (SELECT id FROM atlas_raw_items)""")
    await conn.execute(
        """INSERT OR IGNORE INTO atlas_dismissals(raw_id, by_key, at)
           SELECT r.id, n.slug, n.archived_at
           FROM atlas_nodes n, json_each(n.raw_refs_json) ref JOIN atlas_raw_items r ON r.id = ref.value OR r.path = ref.value
           WHERE n.archived_at IS NOT NULL AND n.deleted_at IS NULL AND n.role = ''
             AND NOT EXISTS (SELECT 1 FROM atlas_nodes o, json_each(o.raw_refs_json) oref
                             WHERE o.deleted_at IS NULL AND o.archived_at IS NULL AND o.role = ''
                               AND (oref.value = r.id OR oref.value = r.path))""")
    await conn.execute(
        """UPDATE atlas_lint_issues SET status = 'dismissed', resolved_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
           WHERE status = 'open' AND EXISTS (SELECT 1 FROM atlas_nodes n WHERE n.archived_at IS NOT NULL
                                             AND n.slug IN (atlas_lint_issues.primary_slug, atlas_lint_issues.secondary_slug))""")


MIGRATIONS.append(DataMigration("SELECT 1;", _atlas_decisions))


ATLAS_STRIKES_SQL = """
CREATE TABLE IF NOT EXISTS atlas_strikes (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL DEFAULT '',
    what TEXT NOT NULL DEFAULT '',
    pages_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(pages_json)),
    raws_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(raws_json)),
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'done', 'cancelled', 'expired')),
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    answered_at TEXT,
    result_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(result_json))
);
CREATE INDEX IF NOT EXISTS atlas_strikes_by_session ON atlas_strikes(session_id, status, created_at DESC);
"""
"""A passage the assistant proposes to strike out of several pages, frozen with each page's new text until the
operator answers it on the removal's card. Its own table and not a third kind of removal: a removal's rows are
whole pages and sources, a strike's are the words that go and the words that stay."""


MIGRATIONS.append(ATLAS_STRIKES_SQL)


AFTERMATH_KEY = "atlas.aftermath"
"""kv: the episodes the night wrote again over what the operator had just removed, for the Atlas service to archive
at its next start through the store (which writes their files and history), then forgets."""


async def _atlas_kept_out(conn: aiosqlite.Connection) -> None:
    """Two things, both safe to run again.

    A page deleted for good is remembered by a tombstone of its own kind, so its file coming back into the vault
    (a sync restoring it) is not filed again: the table's kinds gain ``page``.

    And the night of 2026-11-30: minutes after the operator had the assistant archive fourteen days and five weeks,
    the chronicle wrote ten days and five weeks again over the same messages (the defect the decisions migration
    before this one closed). They are found exactly, not by guess: episodes the background wrote (their first
    revision is an ``episodes_day`` or ``rollup`` run) between 15:18 and 15:21 UTC that day, never touched by the
    operator, every message of which is dismissed because the episode it had been in was archived on his word. They
    are handed to the service to archive (not delete) at start, weeks first, and the days the night had moved under
    them from no parent go back to no parent. Any other installation finds none."""
    found = await (await conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'atlas_tombstones'")).fetchone()
    if found is not None and "'page'" not in str(found[0]):
        await conn.execute("""CREATE TABLE atlas_tombstones_new (
            key TEXT PRIMARY KEY,
            kind TEXT NOT NULL CHECK (kind IN ('sha256', 'source', 'page')),
            occurred_at TEXT,
            removed_at TEXT NOT NULL,
            removal_id TEXT NOT NULL DEFAULT ''
        )""")
        await conn.execute("INSERT INTO atlas_tombstones_new(key, kind, occurred_at, removed_at, removal_id) SELECT key, kind, occurred_at, removed_at, removal_id FROM atlas_tombstones")
        await conn.execute("DROP TABLE atlas_tombstones")
        await conn.execute("ALTER TABLE atlas_tombstones_new RENAME TO atlas_tombstones")
    if await (await conn.execute("SELECT 1 FROM kv WHERE key = ?", (AFTERMATH_KEY,))).fetchone() is not None:
        return
    rows = await (await conn.execute(
        """SELECT n.slug, json_extract(n.frontmatter_json, '$.level') AS level, v.run_id FROM atlas_nodes n
           JOIN atlas_revisions v ON v.node_slug = n.slug AND v.version = 1
           JOIN atlas_runs r ON r.id = v.run_id AND r.job IN ('episodes_day', 'rollup')
           WHERE n.role = 'episode' AND n.deleted_at IS NULL AND n.archived_at IS NULL
             AND n.created_at >= '2026-11-30T15:18' AND n.created_at < '2026-11-30T15:21'
             AND json_extract(n.frontmatter_json, '$.level') IN ('day', 'week')
             AND NOT EXISTS (SELECT 1 FROM atlas_revisions o WHERE o.node_slug = n.slug AND o.actor IN ('operator', 'watcher'))
             AND EXISTS (SELECT 1 FROM atlas_episode_items i WHERE i.episode_slug = n.slug)
             AND NOT EXISTS (SELECT 1 FROM atlas_episode_items i WHERE i.episode_slug = n.slug
                             AND NOT EXISTS (SELECT 1 FROM atlas_dismissals d WHERE d.raw_id = i.raw_id))
           ORDER BY level DESC, n.slug""")).fetchall()
    if not rows:
        return
    weeks = [str(r["slug"]) for r in rows if r["level"] == "week"]
    days = [str(r["slug"]) for r in rows if r["level"] == "day"]
    unmove: list[str] = []
    if weeks:
        marks = ", ".join("?" for _ in weeks)
        moved = await (await conn.execute(
            f"""SELECT c.slug FROM atlas_nodes c JOIN atlas_revisions v ON v.node_slug = c.slug AND v.reason LIKE 'reshape:move:%'
                WHERE c.parent_slug IN ({marks}) AND c.role = 'episode' AND c.deleted_at IS NULL AND c.archived_at IS NULL
                  AND v.run_id IN (SELECT run_id FROM atlas_revisions WHERE version = 1 AND node_slug IN ({marks}))
                  AND json_extract(v.prev_frontmatter_json, '$.parent_slug') IS NULL""", [*weeks, *weeks])).fetchall()
        unmove = sorted({str(r["slug"]) for r in moved} - set(days))
    await conn.execute("INSERT INTO kv(key, value) VALUES (?, ?)", (AFTERMATH_KEY, json.dumps({"weeks": weeks, "days": days, "unmove": unmove})))


MIGRATIONS.append(DataMigration("SELECT 1;", _atlas_kept_out))


# A live link's weekly spend is kept per subscription account (``spent_weekly``, a JSON object of the
# readings' account name to window points) in place of one number for the link. One number followed the link
# from one subscription to another, so a link moved to a plan with ten times the allowance arrived already
# near its limit on points of the plan it left. What the old column held is not carried over: it was counted
# at the price of the minute a rounded percentage ticked over, tens of times too dear, and names no account.
async def _share_weekly_by_account(conn: aiosqlite.Connection) -> None:
    present = {row[1] for row in await (await conn.execute("PRAGMA table_info(session_shares)")).fetchall()}
    if "spent_weekly" not in present:
        await conn.execute("ALTER TABLE session_shares ADD COLUMN spent_weekly TEXT NOT NULL DEFAULT '{}'")
    if "spent_weekly_pct" in present:
        await conn.execute("ALTER TABLE session_shares DROP COLUMN spent_weekly_pct")


MIGRATIONS.append(DataMigration("SELECT 1;", _share_weekly_by_account))


# An update drain names its candidate core by the version the candidate's lock pins, in place of the
# commit of a core checkout: the core became a pinned dependency and there is no such checkout any more.
# The column is renamed rather than added beside the old one, which nothing would write again. A drain
# still open when this runs was started by a host that named a core commit, and its successor — this
# process — can only ever report a version, so it would hold admission closed for good; its core becomes
# the version installed here. That loses nothing the drain was protecting: the bot commit still binds the
# revision, and that commit's lock is what pins the core. Finished drains keep the commit they recorded.
async def _update_drain_core_version(conn: aiosqlite.Connection) -> None:
    present = {row[1] for row in await (await conn.execute("PRAGMA table_info(update_drains)")).fetchall()}
    if "candidate_core_sha" in present:
        await conn.execute("ALTER TABLE update_drains RENAME COLUMN candidate_core_sha TO candidate_core_version")
    if installed := core_version():
        await conn.execute(
            "UPDATE update_drains SET candidate_core_version = ?"
            " WHERE state IN ('draining','blocked','ready','committed') AND candidate_core_version GLOB ?",
            (installed, "[0-9a-f]" * 40 + "*"),
        )


MIGRATIONS.append(DataMigration("SELECT 1;", _update_drain_core_version))


# The Antigravity provider is gone: it reached a Google subscription through an internal API by
# presenting as Google's own client, and Google disables the accounts it catches doing that. What only
# served that route leaves with it: the subscription's quota readings (a forecast for a plan nothing
# can reach), the context windows its model list reported, and the check results and broken marks of
# its presets, which would go on reading "ok" for a route that no longer answers. What happened stays:
# messages, usage and cost rows and failure observations keep naming the provider and its models, so an
# old conversation still opens and says which model answered. The logins themselves were never in this
# database (the key proxy read them from the CLI's folder), and the operator's presets live in
# config.toml, left as he wrote them: without the provider they are presets of an endpoint that is not
# configured, which no automatic choice takes and a run on them refuses by name.
GONE_PROVIDER = "antigravity"


async def _drop_antigravity(conn: aiosqlite.Connection) -> None:
    await conn.execute("DELETE FROM quota_samples WHERE account = ? OR account LIKE ?", (GONE_PROVIDER, GONE_PROVIDER + "@%"))
    for key in ("context_windows", "model_health"):
        row = await (await conn.execute("SELECT value FROM kv WHERE key = ?", (key,))).fetchone()
        try:
            data = json.loads(row[0]) if row is not None else None
        except ValueError:
            continue
        if not isinstance(data, dict):
            continue
        before = json.dumps(data, sort_keys=True)
        if key == "context_windows":
            for table in ("listed", "refused"):
                if isinstance(data.get(table), dict):
                    data[table].pop(GONE_PROVIDER, None)
        else:
            if isinstance(data.get("broken"), list):
                data["broken"] = [mark for mark in data["broken"] if not (isinstance(mark, dict) and mark.get("provider") == GONE_PROVIDER)]
            if isinstance(data.get("checks"), dict):
                # Checks are kept by preset id, and a preset's id is ``<provider>.<model>`` unless renamed by hand.
                data["checks"] = {pid: check for pid, check in data["checks"].items() if not str(pid).startswith(GONE_PROVIDER + ".")}
        if json.dumps(data, sort_keys=True) != before:
            await conn.execute("UPDATE kv SET value = ? WHERE key = ?", (json.dumps(data), key))


MIGRATIONS.append(DataMigration("SELECT 1;", _drop_antigravity))


def _damaged_media(db: Database) -> DataMigration:
    """Mark the attached files whose stored bytes are not the file, so the card says so.

    On native Windows the attach step read its source through a text-mode descriptor, which stops at
    the first Ctrl-Z byte and folds CRLF, and stored a WAV as 1294 of its 403244 bytes, a zip as 26,
    while the row kept the real size. The app played those as 0:00 and saved a 26-byte "download".
    A blob whose size differs from its row's ``byte_size`` is that damage on any platform.

    They are marked, not repaired: the blob's digest is of the truncated read, so nothing can prove a
    file found at the old path today is the one attached then, and the path itself was resolved
    through the session's own services (a remote terminal, a delivery folder), which a migration does
    not have. The operator asks for the file again; the card now says to. The view each answer keeps
    of its files is rewritten too, since that copy is what the app draws from. Run again it finds the
    same rows and writes the same marks."""
    root = db.path.parent / "blobs"

    async def step(conn: aiosqlite.Connection) -> None:
        from daedalus.stores.blobs import blob_paths  # Lazy: the stores import this module.
        from daedalus.stores.media import MEDIA_TENANT  # Lazy: media imports this module.

        # Added only when missing, for the reason ``_usage_speed`` gives: a test, or a database put
        # back to an earlier version by hand, runs this again over a table that already has it.
        if "damaged" not in {row[1] for row in await (await conn.execute("PRAGMA table_info(media_items)")).fetchall()}:
            await conn.execute("ALTER TABLE media_items ADD COLUMN damaged INTEGER NOT NULL DEFAULT 0")
        rows = await (await conn.execute(
            "SELECT i.id, i.blob_ref, i.byte_size, p.session_id FROM media_items i JOIN media_presentations p ON p.id = i.presentation_id"
            " WHERE i.blob_ref != '' AND i.source_url = ''"
        )).fetchall()
        damaged: dict[str, str] = {}
        for row in rows:
            try:
                size = blob_paths(root, MEDIA_TENANT, str(row["blob_ref"]))[0].stat().st_size
            except OSError:
                continue  # bytes that are gone already answer "gone"
            if size != int(row["byte_size"]):
                damaged[str(row["id"])] = str(row["session_id"])
        for item_id in damaged:
            await conn.execute("UPDATE media_items SET damaged = 1 WHERE id = ?", (item_id,))
        rewritten = 0
        for session_id in set(damaged.values()):
            ids = [item for item, owner in damaged.items() if owner == session_id]
            for transcript in await (await conn.execute(
                "SELECT seq, message FROM transcript WHERE session_id = ? AND message LIKE '%daedalus.media%'", (session_id,)
            )).fetchall():
                if not any(item in transcript["message"] for item in ids):
                    continue
                message = json.loads(transcript["message"])
                changed = False
                for presentation in (message.get("metadata") or {}).get("daedalus.media") or []:
                    for item in presentation.get("items") or [] if isinstance(presentation, dict) else []:
                        if isinstance(item, dict) and item.get("id") in damaged and not item.get("damaged"):
                            item["damaged"] = True
                            changed = True
                if changed:
                    await conn.execute("UPDATE transcript SET message = ?, view = NULL, view_key = '' WHERE seq = ?", (json.dumps(message, ensure_ascii=False), transcript["seq"]))
                    rewritten += 1
        if damaged:
            logger.warning("%d attached file(s) were stored damaged and are marked for sending again (%d answer(s) updated)", len(damaged), rewritten)

    return DataMigration("SELECT 1;", step)


MIGRATIONS.append(_damaged_media)

# A chat's goal (``/goal``) replaces autopilot. A goal is the operator's own objective for one session:
# after each turn a small judge reads it against the conversation and the work goes on until the judge
# finds it reached or out of reach, a cap stops it, or the operator pauses or clears it. One row per
# session, its own table rather than a key of the session's metadata, which whatever touches a session
# rewrites whole: a goal must not come back, or go, as the side effect of a title change.
# ``turns``, ``quiet_turns`` (the goal's own turns in a row that called no tool) and ``started_at``
# count from the moment it was set or last resumed, so a resume gives it its caps afresh; ``since_seq`` is the transcript row before it was set,
# where reading the goal's own runs begins.
# ``goal_decisions`` is autopilot's decision table under the goal it served: one row per judged run,
# the admission key a continuation goes in under written before the turn is placed. Autopilot's state
# carries over to nothing: a session switched on had no objective written down (its "goal" was
# whatever the operator last said), and inventing one from their last message would set a standing
# instruction they never gave. Its open questions are closed, so none waits on a judge that is gone.
GOALS_SQL = """
DROP TABLE IF EXISTS autopilot_decisions;
CREATE TABLE IF NOT EXISTS session_goals (
    session_id TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
    id TEXT NOT NULL UNIQUE,
    objective TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('active', 'paused', 'done', 'impossible', 'capped')),
    note TEXT NOT NULL DEFAULT '',
    turns INTEGER NOT NULL DEFAULT 0,
    quiet_turns INTEGER NOT NULL DEFAULT 0,
    since_seq INTEGER NOT NULL DEFAULT 0,
    started_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    ended_at TEXT
);
CREATE TABLE IF NOT EXISTS goal_decisions (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    goal_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    anchor_seq INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL CHECK (state IN ('judging', 'skipped', 'abandoned', 'settled', 'asking', 'admitting', 'admitted', 'closed')),
    verdict TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    detail_json TEXT NOT NULL DEFAULT '{}',
    ask_id TEXT,
    admission_key TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (session_id, run_id)
);
CREATE INDEX IF NOT EXISTS goal_decisions_by_session ON goal_decisions(session_id, created_at);
CREATE UNIQUE INDEX IF NOT EXISTS goal_decisions_by_key ON goal_decisions(admission_key) WHERE admission_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS goal_decisions_by_ask ON goal_decisions(ask_id) WHERE ask_id IS NOT NULL;
"""


async def _goals_replace_autopilot(conn: aiosqlite.Connection) -> None:
    await conn.execute(
        "UPDATE sessions SET metadata = json_remove(metadata, '$.autopilot') WHERE json_valid(metadata) AND json_type(metadata, '$.autopilot') IS NOT NULL",
    )
    closed = json.dumps({"closed": "autopilot was replaced by goals", "via": "withdrawn", "by": "goal"})
    await conn.execute(
        "UPDATE asks SET resolved_at = ?, resolved_by = 'system', resolution_json = ? "
        "WHERE resolved_at IS NULL AND json_valid(detail_json) AND json_type(detail_json, '$.autopilot') IS NOT NULL",
        (datetime.now(UTC).isoformat(), closed),
    )


MIGRATIONS.append(DataMigration(GOALS_SQL, _goals_replace_autopilot))

# The app's top reasoning level, labelled "Max", was stored as ``xhigh`` and sent as xhigh; ``max`` is a
# level of its own now, with xhigh below it. What the operator picked as the top level stays the top level
# he gets: a session's effort, a Daedalus staff member's and a project orchestrator's at ``xhigh`` become
# ``max``. A CLI member's effort is the CLI's own word, where xhigh always meant xhigh, so it is left alone;
# the settings file is lifted the same way when it is read (``config._migrate_top_effort``).
MIGRATIONS.append("""
UPDATE live_control SET reasoning_effort = 'max' WHERE reasoning_effort = 'xhigh';
UPDATE live_control SET vision_effort = 'max' WHERE vision_effort = 'xhigh';
UPDATE staff SET effort = 'max' WHERE harness = 'daedalus' AND effort = 'xhigh';
UPDATE projects SET settings = json_set(settings, '$.orchestrator.effort', 'max')
    WHERE json_valid(settings) AND json_extract(settings, '$.orchestrator.effort') = 'xhigh';
""")

# The operator's secrets become one bank: a secret is stored once and reaches a chat or a project only
# through a row of ``operator_secret_access``, so the same token is no longer typed again in every chat.
# Each secret keeps its id and gets one access row to the chat or project it belonged to; a target already
# gone gets none, and the secret stays in the bank with no access rather than being lost.
#
# The value cannot be re-sealed here: its associated data named the scope, the new sealing names only the
# id and the name, and the key lives in the secrets directory, which the database layer never reads. So
# ``sealed_for`` keeps the old scope (``kind:id``) of every value still sealed the old way, and
# ``OperatorSecrets.load`` opens it under that, seals it again under the bank's associated data and
# clears the column. Nothing else may read or write it.
#
# The table is rebuilt to drop the scope and its unique key, and only while it still has the scope: the
# migration tests of other tables open a database at an older version and run every later migration again,
# and a second rebuild would copy columns the rebuilt table no longer has. Foreign keys are off for the
# step, because dropping the old table with them on would cascade into the staff grants, which reference it
# by name and point at the rebuilt table once it takes that name. The triggers take a deleted chat's or
# project's access rows away, whichever code path deletes it.
OPERATOR_SECRETS_BANK_SQL = """
CREATE TABLE operator_secrets_bank (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    sealed BLOB NOT NULL,
    sealed_for TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_used_at TEXT,
    last_used_by TEXT NOT NULL DEFAULT '',
    uses INTEGER NOT NULL DEFAULT 0
);
INSERT INTO operator_secrets_bank(id, name, note, sealed, sealed_for, created_at, updated_at, last_used_at, last_used_by, uses)
    SELECT id, name, note, sealed, scope_kind || ':' || scope_id, created_at, updated_at, last_used_at, last_used_by, uses FROM operator_secrets;
CREATE TABLE operator_secret_access (
    secret_id TEXT NOT NULL REFERENCES operator_secrets(id) ON DELETE CASCADE,
    target_kind TEXT NOT NULL CHECK (target_kind IN ('session', 'project')),
    target_id TEXT NOT NULL,
    granted_at TEXT NOT NULL,
    granted_by TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (secret_id, target_kind, target_id)
);
INSERT INTO operator_secret_access(secret_id, target_kind, target_id, granted_at, granted_by)
    SELECT id, scope_kind, scope_id, created_at, 'bank migration' FROM operator_secrets
    WHERE (scope_kind = 'session' AND scope_id IN (SELECT id FROM sessions))
       OR (scope_kind = 'project' AND scope_id IN (SELECT id FROM projects));
DROP TABLE operator_secrets;
ALTER TABLE operator_secrets_bank RENAME TO operator_secrets;
"""
OPERATOR_SECRET_ACCESS_SQL = """
CREATE INDEX IF NOT EXISTS operator_secret_access_by_target ON operator_secret_access(target_kind, target_id);
CREATE TRIGGER IF NOT EXISTS operator_secret_access_session_gone AFTER DELETE ON sessions BEGIN
    DELETE FROM operator_secret_access WHERE target_kind = 'session' AND target_id = OLD.id;
END;
CREATE TRIGGER IF NOT EXISTS operator_secret_access_project_gone AFTER DELETE ON projects BEGIN
    DELETE FROM operator_secret_access WHERE target_kind = 'project' AND target_id = OLD.id;
END;
"""


async def _operator_secrets_bank(conn: aiosqlite.Connection) -> None:
    columns = {row[1] for row in await (await conn.execute("PRAGMA table_info(operator_secrets)")).fetchall()}
    if "scope_kind" in columns:
        for statement in _statements(OPERATOR_SECRETS_BANK_SQL):
            await conn.execute(statement)
    for statement in _statements(OPERATOR_SECRET_ACCESS_SQL):
        await conn.execute(statement)


MIGRATIONS.append(DataMigration("SELECT 1;", _operator_secrets_bank, foreign_keys_off=True))

# Groups in the sidebar (stores/sidebar_groups.py): a named, coloured place for projects and chats of one
# theme. What a group holds is keyed by project, a chat by its scratch project, as a pin is: the primary
# key keeps an item in one group at most, and the foreign key takes it out when the project goes. A
# group's pin is a time like a project's, so pinned groups and projects share one order in the block.
MIGRATIONS.append("""
CREATE TABLE IF NOT EXISTS sidebar_groups (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    color TEXT NOT NULL,
    pinned_at TEXT NOT NULL DEFAULT '',
    position INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sidebar_group_items (
    project_id TEXT PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
    group_id TEXT NOT NULL REFERENCES sidebar_groups(id) ON DELETE CASCADE,
    position INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS sidebar_group_items_by_group ON sidebar_group_items(group_id, position);
""")

# The pinned block in the operator's order rather than by pin time alone: a project's or a chat's pin and a
# group's pin carry a position, and the block sorts by it, then newest pin first. Every pin made before
# this stands at 0, so the block reads as it did until the operator drags something; a new pin takes a
# place above the lowest, so it heads the block as a new pin always has. Added only where missing, for the
# reason ``_usage_speed`` gives: a database lowered and migrated again must not fail on a column it has.
async def _pin_positions(conn: aiosqlite.Connection) -> None:
    for table, column in (("project_pins", "position"), ("sidebar_groups", "pin_position")):
        present = {row[1] for row in await (await conn.execute(f"PRAGMA table_info({table})")).fetchall()}
        if column not in present:
            await conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} INTEGER NOT NULL DEFAULT 0")


MIGRATIONS.append(DataMigration("SELECT 1;", _pin_positions))

# Artifacts (stores/artifacts.py): typed, versioned sets of files a chat's agent and the operator both
# write, served from the services door. New tables only; nothing existing is read or changed.
MIGRATIONS.append(ARTIFACT_MIGRATION)

# Comment threads on artifacts (stores/artifact_comments.py): new tables only, as the artifacts' were.
MIGRATIONS.append(ARTIFACT_COMMENTS_MIGRATION)

# The canvases become design artifacts, their attachments assets, their live frames page artifacts, and
# every canvas table goes (stores/canvas_migration.py). ``artifact_canvas_links`` keeps which artifact
# each canvas became, for the old links in chat messages. This step once made whiteboard artifacts
# instead; the one installation that ran it so has them turned into designs by the next.
MIGRATIONS.append(DataMigration(CANVAS_LINKS_SQL, canvases_to_designs))

# The whiteboard type goes: every whiteboard becomes a design, its board.json in every version written
# as canvas.json, and every design's canvas.json is rewritten from version 1 (notes) to version 2
# (elements). The canvas links stay and keep redirecting. Artifacts gain their public links
# (``artifact_shares``), a new table only.
MIGRATIONS.append(DataMigration(ARTIFACT_SHARES_MIGRATION, boards_to_canvases))

# Native mode (daedalus/native): a chat on a subscription model runs through the vendor's own client.
# ``native_sessions`` is what a chat needs to go on with the same client conversation after a restart —
# the client's own session id, where it ran and on which model — plus the run it has open, so a start
# can tell a turn the last process died in from one that ended. ``native_modes`` is the operator's
# choice per vendor between the client and the key proxy's direct route; no row means native. It is a
# table and not a line of the configuration because the key proxy has to read it to close its direct
# route, and the one thing of the host's it can read is this database. New tables only.
MIGRATIONS.append("""
CREATE TABLE IF NOT EXISTS native_sessions (
    session_id TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
    vendor TEXT NOT NULL CHECK (vendor IN ('claude', 'codex', 'agy')),
    provider_session_id TEXT NOT NULL DEFAULT '',
    cwd TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    effort TEXT NOT NULL DEFAULT '',
    context_digest TEXT NOT NULL DEFAULT '',
    last_run_id TEXT NOT NULL DEFAULT '',
    open_run_id TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS native_sessions_open ON native_sessions(open_run_id) WHERE open_run_id != '';
CREATE TABLE IF NOT EXISTS native_modes (
    vendor TEXT PRIMARY KEY CHECK (vendor IN ('claude', 'codex', 'agy')),
    mode TEXT NOT NULL CHECK (mode IN ('native', 'direct')),
    acknowledged_at TEXT,
    updated_at TEXT NOT NULL
);
""")

# Remote access to the whole app, natively, through the tunnel's app front (daedalus/stores/remote_access.py).
# ``remote_access`` is the one row of the operator's choice and the sealed password digest;
# ``remote_sessions`` the browsers signed in from outside, by the digest of their token, so a copy of
# the database names no session anyone could use. New tables only.
MIGRATIONS.append("""
CREATE TABLE IF NOT EXISTS remote_access (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    enabled INTEGER NOT NULL DEFAULT 0,
    tunnel INTEGER NOT NULL DEFAULT 1,
    reach TEXT NOT NULL DEFAULT 'tailnet' CHECK (reach IN ('tailnet', 'public')),
    lan INTEGER NOT NULL DEFAULT 0,
    ttl_hours REAL NOT NULL DEFAULT 12,
    idle_hours REAL NOT NULL DEFAULT 2,
    password_sealed BLOB,
    password_set_at TEXT,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS remote_sessions (
    id TEXT PRIMARY KEY,
    token_hash TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    user_agent TEXT NOT NULL DEFAULT '',
    address TEXT NOT NULL DEFAULT '',
    ended_at TEXT
);
CREATE INDEX IF NOT EXISTS remote_sessions_live ON remote_sessions(expires_at) WHERE ended_at IS NULL;
""")

# Which effort and which code made each call. Spend moved with both while nothing recorded either, so
# two runs could not be compared. Empty on every call made before. Added only where missing, for the
# reason ``_usage_speed`` gives.
async def _usage_effort_and_version(conn: aiosqlite.Connection) -> None:
    present = {row[1] for row in await (await conn.execute("PRAGMA table_info(usage_events)")).fetchall()}
    for name in ("effort", "code_version"):
        if name not in present:
            await conn.execute(f"ALTER TABLE usage_events ADD COLUMN {name} TEXT NOT NULL DEFAULT ''")


MIGRATIONS.append(DataMigration("SELECT 1;", _usage_effort_and_version))

# Conversations that run in a terminal of the operator's and are only shown here
# (``daedalus.remote.mirror``). ``client_session`` is the session's id in that terminal's client, unique
# within the device, which is what makes opening it again find the same conversation. ``segments`` is how
# far the copy goes: the key of every whole part of the transcript with its last row. Not a row of
# ``cli_device_sessions``: that table hands a device the server's conversations and their tools.
MIGRATIONS.append("""
CREATE TABLE IF NOT EXISTS mirrored_sessions (
    session_id TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
    device_id TEXT NOT NULL REFERENCES cli_devices(id) ON DELETE CASCADE,
    client_session TEXT NOT NULL,
    cwd TEXT NOT NULL DEFAULT '',
    segments TEXT NOT NULL DEFAULT '[]',
    state TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    UNIQUE (device_id, client_session)
);
""")

CACHE_PAGES = -65536
"""Page cache, as negative kibibytes: 64 MiB. The default is two megabytes, which a session
open walks straight through."""
WAL_AUTOCHECKPOINT_PAGES = 2000
"""Write-ahead log pages before a checkpoint folds them back into the file (~8 MiB). Under one
long-lived connection the default lets the log grow into the tens of megabytes."""
VACUUM_PAGES = 1000
"""Free pages handed back to the filesystem per maintenance pass (~4 MiB), so reclaiming a
large freelist is spread over passes rather than holding the lock for all of it at once."""


class Database:
    """A single shared aiosqlite connection guarded by a lock."""

    def __init__(self, path: Path, *, workspaces_dir: Path | None = None, local_env: str | None = None) -> None:
        self.path = path
        self.workspaces_dir = workspaces_dir or path.parent / "workspaces"
        self.local_env = local_env or ("host" if native_mode() else "container")
        """The environment this process's folders live in. A migration that turns a path it finds
        into a project folder records it there: in a container the paths are the container's."""
        self._conn: aiosqlite.Connection | None = None
        self._lock = asyncio.Lock()
        self._authority_effect_locks: dict[tuple[str, str], asyncio.Lock] = {}
        self._warned_about_freelist = False

    def authority_effect_lock(self, scope_kind: str, scope_id: str) -> asyncio.Lock:
        """Serialize a scope's approval changes with in-process effects, outside SQLite."""
        key = (scope_kind, scope_id)
        if key not in self._authority_effect_locks:
            self._authority_effect_locks[key] = asyncio.Lock()
        return self._authority_effect_locks[key]

    async def open(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self.path, isolation_level=None)
        try:
            self._conn.row_factory = aiosqlite.Row
            await self._conn.execute("PRAGMA journal_mode=WAL")
            await self._conn.execute("PRAGMA busy_timeout=5000")
            await self._conn.execute("PRAGMA synchronous=NORMAL")
            await self._conn.execute("PRAGMA foreign_keys=ON")
            # What is deleted is overwritten, not left in the file's free space: an Atlas page or source the
            # operator deletes for good must not be readable from the file afterwards. The container's SQLite
            # was built with this on and the host's Python's without, so the file kept old text on one and not
            # the other; said here, it is the same everywhere.
            await self._conn.execute("PRAGMA secure_delete=ON")
            # Takes effect for a database created here; an existing one keeps whatever it was made
            # with until a full VACUUM rewrites it (``daedalus-server db vacuum``).
            await self._conn.execute("PRAGMA auto_vacuum=INCREMENTAL")
            await self._conn.execute(f"PRAGMA cache_size={CACHE_PAGES}")
            await self._conn.execute("PRAGMA temp_store=MEMORY")
            await self._conn.execute(f"PRAGMA wal_autocheckpoint={WAL_AUTOCHECKPOINT_PAGES}")
            await self._migrate()
        except BaseException:
            await self.close()
            raise

    async def reclaim(self) -> int:
        """Hand a bounded number of free pages back to the filesystem; returns how many.

        Deleted rows leave their pages on the freelist, and nothing gives them back on its own.
        A database that was created before incremental auto-vacuum was asked for cannot do this at
        all — it says so, once, naming the command that converts it, because the alternative is a
        file that quietly keeps hundreds of megabytes nothing will ever use again.
        """
        row = await self.fetchone("PRAGMA auto_vacuum")
        if row is None or int(row[0]) != 2:
            await self._warn_about_a_freelist_nothing_can_reclaim()
            return 0
        before = await self.fetchone("PRAGMA freelist_count")
        if before is None or not int(before[0]):
            return 0
        # The pragma frees one page per step of its statement, so it is read to the end. Executed
        # without fetching, it was stepped once: every maintenance pass gave back a single page, and a
        # freelist of tens of thousands of pages would have taken weeks of passes to return.
        await self.fetchall(f"PRAGMA incremental_vacuum({VACUUM_PAGES})")
        after = await self.fetchone("PRAGMA freelist_count")
        return int(before[0]) - int(after[0]) if after is not None else 0

    FREELIST_WARNING_SHARE = 0.05
    """How much of the file may sit on an unreclaimable freelist before it is worth saying so."""

    async def _warn_about_a_freelist_nothing_can_reclaim(self) -> None:
        """A database made before the setting keeps it until a full VACUUM rewrites the file, and
        incremental reclaim silently does nothing there. Said once per process, with the command."""
        if self._warned_about_freelist:
            return
        self._warned_about_freelist = True
        free = await self.fetchone("PRAGMA freelist_count")
        size = await self.fetchone("PRAGMA page_count")
        pages, total = int(free[0]) if free else 0, int(size[0]) if size else 0
        if not total or pages < total * self.FREELIST_WARNING_SHARE:
            return
        page_size = await self.fetchone("PRAGMA page_size")
        bytes_free = pages * (int(page_size[0]) if page_size else 4096)
        logger.warning(
            "%.0f MB of %s (%d free pages) cannot be given back: this database was created before incremental auto-vacuum and keeps that setting until the file is rewritten. Run `daedalus-server db vacuum` to reclaim it.",
            bytes_free / 1e6,
            self.path,
            pages,
        )

    async def vacuum(self) -> tuple[int, int]:
        """Rewrite the whole file, converting it to incremental auto-vacuum; returns (before, after) bytes.

        This is the one-off that a database made before the setting needs, and the only way to
        give back a freelist that has already grown large. It holds the connection for the
        whole rewrite, which on a several-hundred-megabyte file is measured in seconds.
        """
        before = self.path.stat().st_size
        await self.execute("PRAGMA auto_vacuum=INCREMENTAL")
        await self.execute("VACUUM")
        await self.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return before, self.path.stat().st_size

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("database is not open")
        return self._conn

    async def _migrate(self) -> None:
        await self.conn.execute("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL)")
        row = await (await self.conn.execute("SELECT version FROM schema_version")).fetchone()
        current = int(row["version"]) if row else 0
        known_schema = len(MIGRATIONS)
        if current > known_schema:
            # A database written by a newer build. Opening it anyway works and fails later, at the
            # first write that touches a table the old code remembers differently — which is inside
            # the transaction that appends a message, so the bot runs, answers, and quietly stops
            # keeping any transcript at all.
            raise RuntimeError(
                f"the database is at schema {current} and this build knows {known_schema}: it was written by a newer version of Daedalus. "
                "Run the newer version, or restore the database from before the downgrade."
            )
        ran_already: set[int] = set()
        if BRANCH_BASE_SCHEMA < current <= BRANCH_BASE_SCHEMA + 2 + len(MAIN_LINE_LATER):
            tables = {item["name"] for item in await (await self.conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
                " AND name IN ('calendar_accounts', 'domain_collection_revisions')"
            )).fetchall()}
            if "calendar_accounts" in tables and "domain_collection_revisions" not in tables:
                # Calendar and orchestration each extended the same base schema. A database from
                # the calendar line must run the orchestration migrations it has not seen; the
                # final calendar migration preserves its already populated tables. The planner
                # migrations it ran after its calendar ones are not run a second time: their
                # ALTER TABLEs would fail on columns it already has.
                ran_already = set(MAIN_LINE_LATER[:max(0, current - BRANCH_BASE_SCHEMA - 2)])
                current = BRANCH_BASE_SCHEMA
        for index, script in enumerate(MIGRATIONS, start=1):
            if index <= current:
                continue
            if index in ran_already:
                async with self._lock:
                    await self.conn.execute(f"UPDATE schema_version SET version = {index}")
                current = index
                continue
            if callable(script) and not isinstance(script, DataMigration):
                script = script(self)
            if isinstance(script, DataMigration):
                await self._migrate_with_data(index, script, current)
                current = index
                continue
            foreign_keys_off = isinstance(script, tuple) and script[1]
            if isinstance(script, tuple):
                script = script[0]
            # The version is written inside the migration's own transaction. Written after it, a
            # process killed in between would leave the schema at N and the version at N-1, and the
            # next start would run migration N again — on an ALTER TABLE, which is not idempotent,
            # that is an install that cannot open its own database and has no way back.
            version = f"INSERT INTO schema_version(version) VALUES ({index});" if current == 0 and index == 1 else f"UPDATE schema_version SET version = {index};"
            async with self._lock:
                if foreign_keys_off:
                    await self.conn.execute("PRAGMA foreign_keys=OFF")
                try:
                    await self.conn.executescript(f"BEGIN;\n{script}\n{version}\nCOMMIT;")
                except BaseException:
                    with suppress(Exception):
                        await self.conn.execute("ROLLBACK")
                    raise
                finally:
                    if foreign_keys_off:
                        await self.conn.execute("PRAGMA foreign_keys=ON")
            current = index

    async def _migrate_with_data(self, index: int, migration: DataMigration, current: int) -> None:
        version = f"INSERT INTO schema_version(version) VALUES ({index})" if current == 0 and index == 1 else f"UPDATE schema_version SET version = {index}"
        async with self._lock:
            if migration.foreign_keys_off:
                await self.conn.execute("PRAGMA foreign_keys=OFF")
            # executescript would commit an open transaction before running, so the transaction is
            # begun by the script itself and the step and the version follow on the same one.
            try:
                await self.conn.executescript(f"BEGIN;\n{migration.sql}")
                await migration.step(self.conn)
                await self.conn.execute(version)
                await self.conn.execute("COMMIT")
            except BaseException:
                with suppress(Exception):
                    await self.conn.execute("ROLLBACK")
                raise
            finally:
                if migration.foreign_keys_off:
                    await self.conn.execute("PRAGMA foreign_keys=ON")

    async def execute(self, sql: str, params: Sequence[Any] = ()) -> None:
        async with self._lock:
            await self.conn.execute(sql, tuple(params))

    class _Transaction:
        """Holds the connection lock across BEGIN … COMMIT so multi-statement writes are atomic."""

        def __init__(self, db: Database) -> None:
            self.db = db

        async def __aenter__(self) -> aiosqlite.Connection:
            await self.db._lock.acquire()
            try:
                await self.db.conn.execute("BEGIN IMMEDIATE")
            except BaseException:
                # A cancellation is a BaseException, and catching only Exception let a task cancelled
                # while its BEGIN was in flight keep the lock forever: every later query waited on it,
                # which hung a shutdown (and the test suite, about one run in ten) with nothing in the
                # log. The BEGIN still runs on the connection's thread after a cancellation, so a
                # ROLLBACK is queued behind it before the lock is let go; the next writer would
                # otherwise find a transaction already open.
                try:
                    with suppress(Exception):
                        await self.db.conn.execute("ROLLBACK")
                finally:
                    self.db._lock.release()
                raise
            return self.db.conn

        async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
            try:
                if exc_type:
                    await self.db.conn.execute("ROLLBACK")
                else:
                    try:
                        await self.db.conn.execute("COMMIT")
                    except BaseException:
                        # A COMMIT refused by a deferred foreign key leaves the transaction open, and
                        # the next writer's BEGIN would fail on it for as long as the process lives.
                        with suppress(Exception):
                            await self.db.conn.execute("ROLLBACK")
                        raise
            finally:
                self.db._lock.release()

    def transaction(self) -> Database._Transaction:
        return Database._Transaction(self)

    async def executemany(self, sql: str, rows: Iterable[Sequence[Any]]) -> None:
        async with self._lock:
            await self.conn.executemany(sql, [tuple(r) for r in rows])

    async def fetchone(self, sql: str, params: Sequence[Any] = ()) -> aiosqlite.Row | None:
        async with self._lock:
            cursor = await self.conn.execute(sql, tuple(params))
            row = await cursor.fetchone()
            await cursor.close()
            return row

    async def fetchall(self, sql: str, params: Sequence[Any] = ()) -> list[aiosqlite.Row]:
        async with self._lock:
            cursor = await self.conn.execute(sql, tuple(params))
            rows = await cursor.fetchall()
            await cursor.close()
            return list(rows)

    # -- tiny KV for settings that are not worth a table ---------------------------

    async def kv_get(self, key: str, default: Any = None) -> Any:
        row = await self.fetchone("SELECT value FROM kv WHERE key = ?", (key,))
        return json.loads(row["value"]) if row else default

    async def kv_set(self, key: str, value: Any) -> None:
        await self.execute(
            "INSERT INTO kv(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, json.dumps(value)),
        )


__all__ = ["Database", "MIGRATIONS"]
