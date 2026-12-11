"""The artifact tables: an artifact, its versions, the content-addressed bytes they share, its assets.

A version holds its whole file set as JSON (path to hash, size and type) rather than rows of a file
table: a version is read and written as one thing, the per-file conflict rule compares two such sets,
and a version is a few kilobytes however many versions came before. The bytes live once in
``artifact_blobs`` under their hash, so a version that changes one file of fifty stores one file.

A version records the chat whose agent wrote it without a foreign key: the chat may be deleted later,
and the history still says which run that was. Nothing references a blob by key either (the hashes
sit inside the JSON and in the assets), so a blob nobody names any more is found and dropped by
``ArtifactStore.collect``, not by a cascade.

The type is checked by the store, not by the table: a new type is a new word in the code, and a CHECK
here would make it a table rebuild.
"""

from __future__ import annotations

MIGRATION = """
CREATE TABLE IF NOT EXISTS artifacts (
    id TEXT PRIMARY KEY,
    type TEXT NOT NULL,
    title TEXT NOT NULL,
    session_id TEXT REFERENCES sessions(id) ON DELETE CASCADE,
    project_id TEXT REFERENCES projects(id) ON DELETE CASCADE,
    version INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT,
    CHECK ((session_id IS NULL) <> (project_id IS NULL))
);
CREATE INDEX IF NOT EXISTS artifacts_by_session ON artifacts(session_id, updated_at) WHERE session_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS artifacts_by_project ON artifacts(project_id, updated_at) WHERE project_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS artifact_versions (
    artifact_id TEXT NOT NULL REFERENCES artifacts(id) ON DELETE CASCADE,
    n INTEGER NOT NULL,
    files_json TEXT NOT NULL,
    author TEXT NOT NULL CHECK (author IN ('agent', 'operator')),
    session_id TEXT,
    label TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY (artifact_id, n)
);
CREATE TABLE IF NOT EXISTS artifact_blobs (
    sha256 TEXT PRIMARY KEY,
    data BLOB NOT NULL,
    size INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS artifact_assets (
    id TEXT PRIMARY KEY,
    artifact_id TEXT NOT NULL REFERENCES artifacts(id) ON DELETE CASCADE,
    sha256 TEXT NOT NULL,
    content_type TEXT NOT NULL,
    name TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS artifact_assets_by_artifact ON artifact_assets(artifact_id, created_at);
"""

COMMENTS_MIGRATION = """
CREATE TABLE IF NOT EXISTS artifact_threads (
    id TEXT PRIMARY KEY,
    artifact_id TEXT NOT NULL REFERENCES artifacts(id) ON DELETE CASCADE,
    anchor_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'resolved')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS artifact_threads_by_artifact ON artifact_threads(artifact_id, created_at);
CREATE TABLE IF NOT EXISTS artifact_comments (
    id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL REFERENCES artifact_threads(id) ON DELETE CASCADE,
    author TEXT NOT NULL CHECK (author IN ('agent', 'operator')),
    text TEXT NOT NULL,
    sent_to_agent INTEGER NOT NULL DEFAULT 0,
    session_id TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS artifact_comments_by_thread ON artifact_comments(thread_id, created_at);
"""
"""Comment threads pinned to an artifact, and their messages.

The anchor is kept as the app gave it, JSON with the version it was made on: an element address names
a node of that version's source, and after newer versions it may name another node or none. The app
then draws the thread as a free pin where it was; rewriting anchors on every write would need the
host to follow elements through edits it cannot see the intent of.

A message's ``session_id`` is the chat it went to (an operator's message sent to the agent) or the chat
whose agent wrote it, without a foreign key for the reason a version's is: the chat may go and the
thread still says where its words went."""

SHARES_MIGRATION = """
CREATE TABLE IF NOT EXISTS artifact_shares (
    token TEXT PRIMARY KEY,
    artifact_id TEXT NOT NULL REFERENCES artifacts(id) ON DELETE CASCADE,
    version INTEGER CHECK (version IS NULL OR version > 0),
    created_at TEXT NOT NULL,
    revoked_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS artifact_shares_active ON artifact_shares(artifact_id) WHERE revoked_at IS NULL;
"""
"""The public links of artifacts. The token is the whole credential: anyone holding the address reads
the artifact, at ``version`` or, when it is NULL, at whatever is live. An artifact has at most one link
in force; a revoked one stays as a row, so a revoked address keeps answering 404 rather than one day
naming something else, and sharing again mints a new token."""

__all__ = ["COMMENTS_MIGRATION", "MIGRATION", "SHARES_MIGRATION"]
