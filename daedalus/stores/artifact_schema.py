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

__all__ = ["MIGRATION"]
