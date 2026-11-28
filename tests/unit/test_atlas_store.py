"""Unit tests for Atlas crypto, Markdown vault sync, AtlasStore, Sensitive Shield, and Migration #179."""

from __future__ import annotations

import asyncio
import concurrent.futures
import io
import sqlite3
import stat
import zipfile
from pathlib import Path

import pytest

from daedalus.atlas.crypto import (
    AtlasCipher,
    AtlasCryptoError,
    key_path_for,
    load_fernet_key,
    seal_bytes,
    seal_text,
    unseal_bytes,
    unseal_text,
)
from daedalus.atlas.markdown import (
    VALID_RELATIONS,
    MarkdownError,
    content_sha256,
    ensure_vault_layout,
    extract_wikilinks,
    parse_frontmatter,
    reconcile_vault,
    render_node_markdown,
    rewrite_wikilinks,
    watch_vault,
    wiki_path_for,
)
from daedalus.config import Settings
from daedalus.stores import database as schema
from daedalus.stores.atlas import AtlasConflict, AtlasError, AtlasStore
from daedalus.stores.database import Database


def test_crypto_key_creation_permissions_and_roundtrip(settings: Settings) -> None:
    key_path = key_path_for(settings.secrets_dir)
    assert not key_path.exists()

    ciphertext = seal_text("секретная строка / token-123", key_path)
    assert key_path.exists()
    assert stat.S_IMODE(key_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(key_path.parent.stat().st_mode) == 0o700
    assert unseal_text(ciphertext, key_path) == "секретная строка / token-123"

    raw_cipher = seal_bytes(b"\x00\x01\xffatlas-bytes", key_path)
    assert unseal_bytes(raw_cipher, key_path) == b"\x00\x01\xffatlas-bytes"

    cipher = AtlasCipher(key_path)
    with pytest.raises(AtlasCryptoError):
        cipher.unseal_text("not-a-valid-fernet-token")


def test_crypto_rejects_corrupt_key_without_overwriting(tmp_path: Path) -> None:
    corrupt_path = tmp_path / "secrets" / "atlas-fernet.key"
    corrupt_path.parent.mkdir(parents=True)
    corrupt_path.write_bytes(b"corrupt-non-fernet-data")

    with pytest.raises(AtlasCryptoError):
        load_fernet_key(corrupt_path)
    assert corrupt_path.read_bytes() == b"corrupt-non-fernet-data"

    empty_path = tmp_path / "secrets" / "empty.key"
    empty_path.write_bytes(b"")
    with pytest.raises(AtlasCryptoError):
        load_fernet_key(empty_path)
    assert empty_path.read_bytes() == b""


def test_crypto_concurrent_key_initialization_is_race_free(tmp_path: Path) -> None:
    key_path = tmp_path / "secrets" / "atlas-fernet.key"
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        keys = list(pool.map(lambda _: load_fernet_key(key_path), range(8)))
    assert len(set(keys)) == 1
    assert stat.S_IMODE(key_path.stat().st_mode) == 0o600


def test_vault_layout_preserves_operator_schema_and_rejects_traversal(tmp_path: Path) -> None:
    vault = tmp_path / "atlas"
    paths = ensure_vault_layout(vault)
    assert paths.raw_dir.is_dir()
    assert paths.wiki_dir.is_dir()
    assert paths.index_path.is_file()
    assert paths.log_path.is_file()
    assert paths.schema_path.is_file()

    custom_schema = "# Custom Operator Schema\n- keep-me\n"
    paths.schema_path.write_text(custom_schema, encoding="utf-8")
    ensure_vault_layout(vault)
    assert paths.schema_path.read_text(encoding="utf-8") == custom_schema

    for bad_slug in ("", "../escape", "sub/dir", ".hidden", "-leading", "UpperCase"):
        with pytest.raises(MarkdownError):
            wiki_path_for(vault, bad_slug)


def test_yaml_frontmatter_roundtrip_and_wikilinks() -> None:
    fm = {
        "id": "node-1",
        "slug": "поездка-в-токио",
        "kind": "event",
        "title": "Поездка в Токио",
        "aliases": ["Tokyo Trip", "Токио 2027"],
        "sensitivity": "private",
        "confidence": 0.95,
        "raw_refs": ["raw-1", "raw-2"],
        "version": 3,
        "updated_at": "2026-11-28T10:00:00Z",
    }
    body = (
        "See [[alpha-note|Alpha]] and [[beta-note#Section]] plus [[gamma-note]].\n\n"
        "Ignore embed ![[photo.png]] and code `[[not-a-link]]`.\n\n"
        "```markdown\n[[also-ignored]]\n```"
    )
    rendered = render_node_markdown(fm, body)
    parsed_fm, parsed_body = parse_frontmatter(rendered)
    assert parsed_fm["title"] == "Поездка в Токио"
    assert parsed_fm["aliases"] == ["Tokyo Trip", "Токио 2027"]
    assert parsed_fm["raw_refs"] == ["raw-1", "raw-2"]
    assert parsed_fm["version"] == 3
    assert parsed_body == body
    assert content_sha256(rendered) == content_sha256(render_node_markdown(parsed_fm, parsed_body))

    links = extract_wikilinks(body)
    assert [(link.target, link.alias) for link in links] == [
        ("alpha-note", "Alpha"),
        ("beta-note", None),
        ("gamma-note", None),
    ]

    rewritten = rewrite_wikilinks(body, ("alpha-note", "beta-note"), "merged-target")
    assert "[[merged-target|Alpha]]" in rewritten
    assert "[[merged-target#Section]]" in rewritten
    assert "![[photo.png]]" in rewritten
    assert "`[[not-a-link]]`" in rewritten
    assert "[[also-ignored]]" in rewritten


async def test_raw_deduplication_and_file_recovery(db: Database, settings: Settings) -> None:
    store = AtlasStore(db, settings.atlas_dir)
    first = await store.register_raw(b"hello atlas raw", "drop", source_ref="tg:1", filename="note.txt")
    assert not first.deduplicated
    assert first.path.startswith("raw/")
    raw_file = settings.atlas_dir / first.path
    assert raw_file.is_file()

    second = await store.register_raw(b"hello atlas raw", "file", source_ref="upload", filename="copy.txt")
    assert second.deduplicated
    assert second.id == first.id
    assert second.path == first.path

    raw_file.unlink()
    third = await store.register_raw(b"hello atlas raw", "drop")
    assert third.deduplicated
    assert raw_file.is_file()


async def test_node_crud_patch_undo_merge_and_search(db: Database, settings: Settings) -> None:
    events: list[tuple[str, dict]] = []

    async def capture(event_type: str, payload: dict) -> None:
        events.append((event_type, payload))

    store = AtlasStore(db, settings.atlas_dir, publish=capture)
    cluster = await store.upsert_cluster(name="Architecture", color_token="--accent", summary="Core design")

    node = await store.create_node(
        title="Vector Search Engine",
        kind="concept",
        summary="Initial summary",
        body_md="Local ONNX embeddings plus FTS5.",
        aliases=["VSE", "Поиск"],
        cluster_id=cluster["id"],
        sensitivity="normal",
        raw_refs=["raw-a"],
    )
    assert node["version"] == 1
    assert (settings.atlas_dir / "wiki" / f"{node['slug']}.md").is_file()

    with pytest.raises(AtlasConflict):
        await store.patch_node(node["slug"], title="Stale Edit", reason="stale", expected_version=99)

    patched = await store.patch_node(
        node["slug"],
        title="Hybrid Search Engine",
        summary="Updated summary",
        body_md="Updated body with BM25 and vector blend.",
        aliases=["HSE"],
        sensitivity="private",
        reason="refined architecture",
        raw_ref="raw-b",
        expected_version=1,
    )
    assert patched["version"] == 2
    assert patched["title"] == "Hybrid Search Engine"
    assert patched["sensitivity"] == "private"
    assert patched["raw_refs"] == ["raw-a", "raw-b"]

    undone = await store.undo_node(node["slug"])
    assert undone["version"] == 3
    assert undone["title"] == "Vector Search Engine"
    assert undone["summary"] == "Initial summary"
    assert undone["body_md"] == "Local ONNX embeddings plus FTS5."
    assert undone["aliases"] == ["VSE", "Поиск"]
    assert undone["sensitivity"] == "normal"
    assert undone["raw_refs"] == ["raw-a"]

    revs = await store.list_revisions(node["slug"])
    assert len(revs) == 3
    undo_back = await store.undo_node(node["slug"], revision_id=revs[0]["id"])
    assert undo_back["title"] == "Hybrid Search Engine"
    assert undo_back["version"] == 4

    # Merge source into target, verifying edge remapping and wikilink rewriting.
    dup = await store.create_node(
        title="Search Duplicate",
        kind="concept",
        body_md="Extra insights on latency.",
        aliases=["DupAlias"],
        sensitivity="private",
        raw_refs=["raw-dup"],
    )
    referrer = await store.create_node(
        title="Referrer Note",
        kind="thought",
        body_md=f"Points to [[{dup['slug']}|Search]] and [[{node['slug']}]].",
    )
    await store.link_nodes(referrer["slug"], dup["slug"], "mentions", "references duplicate")
    await store.link_nodes(dup["slug"], node["slug"], "supports", "would become self-loop")
    await store.link_nodes(referrer["slug"], node["slug"], "mentions", "already mentions target")

    merged = await store.merge_nodes(dup["slug"], node["slug"], "deduplicate concepts")
    assert merged["sensitivity"] == "private"
    assert "DupAlias" in merged["aliases"]
    assert "Search Duplicate" in merged["aliases"]
    assert "Extra insights on latency." in merged["body_md"]
    assert "raw-dup" in merged["raw_refs"]
    assert await store.get_node(dup["slug"], include_sensitive=True) is None
    assert not (settings.atlas_dir / "wiki" / f"{dup['slug']}.md").exists()

    refreshed_referrer = await store.get_node(referrer["slug"])
    assert refreshed_referrer is not None
    assert f"[[{node['slug']}|Search]]" in refreshed_referrer["body_md"]
    assert f"[[{dup['slug']}|" not in refreshed_referrer["body_md"]

    # Search BM25 + safe escaping of FTS5 punctuation/operators.
    hits = await store.search_nodes("Hybrid Search", kinds=["concept"])
    assert hits and hits[0]["slug"] == node["slug"]
    assert await store.search_nodes('C++ foo:bar AND OR "unclosed ???') == []
    assert any(ev[0] == "atlas.node.changed" for ev in events)


async def test_links_and_all_nine_relations(db: Database, settings: Settings) -> None:
    store = AtlasStore(db, settings.atlas_dir)
    hub = await store.create_node(title="Hub Node", kind="concept")

    with pytest.raises(AtlasError):
        await store.link_nodes(hub["slug"], hub["slug"], "supports", "no self loops")

    for index, relation in enumerate(VALID_RELATIONS):
        target = await store.create_node(title=f"Target {index}", kind="thought")
        with pytest.raises(ValueError):
            await store.link_nodes(hub["slug"], target["slug"], relation, "   ")
        edge = await store.link_nodes(hub["slug"], target["slug"], relation, f"valid why for {relation}")
        assert edge["relation"] == relation

    with pytest.raises(ValueError):
        await store.link_nodes(hub["slug"], "target-0", "invalid_rel", "why")

    graph = await store.neighbors(hub["slug"], depth=1, relations=["supports", "contradicts"])
    assert len(graph["edges"]) == 2
    assert {e["relation"] for e in graph["edges"]} == {"supports", "contradicts"}


async def test_sensitive_shield_sql_isolation(db: Database, settings: Settings) -> None:
    store = AtlasStore(db, settings.atlas_dir)
    shared_raw = await store.register_raw(b"shared attachment", "file", filename="shared.txt")
    secret_raw = await store.register_raw(b"secret attachment", "file", filename="secret.txt")

    public_a = await store.create_node(
        title="Public Entry",
        kind="thought",
        body_md="Quarterly review notes and shared plan.",
        raw_refs=[shared_raw.id],
    )
    sensitive_bridge = await store.create_node(
        title="Medical Secret Vault",
        kind="thought",
        body_md="Quarterly secret diagnosis details.",
        sensitivity="sensitive",
        raw_refs=[shared_raw.id, secret_raw.id],
    )
    behind_bridge = await store.create_node(
        title="Behind Sensitive Bridge",
        kind="thought",
        body_md="Only connected through sensitive bridge.",
    )
    await store.link_nodes(public_a["slug"], sensitive_bridge["slug"], "mentions", "confidential link reason")
    await store.link_nodes(sensitive_bridge["slug"], behind_bridge["slug"], "supports", "bridge hop")

    # get_node & list_nodes
    assert await store.get_node(sensitive_bridge["slug"], include_sensitive=False) is None
    assert await store.get_node(sensitive_bridge["slug"], include_sensitive=True) is not None
    assert all(n["sensitivity"] != "sensitive" for n in await store.list_nodes(include_sensitive=False))
    assert await store.list_nodes(sensitivity="sensitive", include_sensitive=False) == []
    assert len(await store.list_nodes(sensitivity="sensitive", include_sensitive=True)) == 1

    # search_nodes (even with limit=1 matching keyword)
    assert await store.search_nodes("diagnosis", include_sensitive=False) == []
    search_hits = await store.search_nodes("Quarterly", include_sensitive=False, limit=1)
    assert [n["slug"] for n in search_hits] == [public_a["slug"]]
    assert len(await store.search_nodes("diagnosis", include_sensitive=True)) == 1

    # neighbors: blocks sensitive nodes, edges touching sensitive nodes, and traversal through sensitive bridge
    safe_graph = await store.neighbors(public_a["slug"], depth=3, include_sensitive=False)
    assert [n["slug"] for n in safe_graph["nodes"]] == [public_a["slug"]]
    assert safe_graph["edges"] == []
    assert await store.neighbors(sensitive_bridge["slug"], depth=2, include_sensitive=False) == {
        "nodes": [],
        "edges": [],
    }
    full_graph = await store.neighbors(public_a["slug"], depth=3, include_sensitive=True)
    assert {n["slug"] for n in full_graph["nodes"]} == {
        public_a["slug"],
        sensitive_bridge["slug"],
        behind_bridge["slug"],
    }
    assert len(full_graph["edges"]) == 2

    # export_vault_zip: strips sensitive wiki/*.md, index.md/log.md entries, and sensitive-only raw/
    safe_zip_bytes = await store.export_vault_zip(include_sensitive=False)
    with zipfile.ZipFile(io.BytesIO(safe_zip_bytes)) as zf:
        names = set(zf.namelist())
        assert f"wiki/{public_a['slug']}.md" in names
        assert f"wiki/{sensitive_bridge['slug']}.md" not in names
        assert shared_raw.path in names
        assert secret_raw.path not in names
        assert sensitive_bridge["slug"] not in zf.read("index.md").decode("utf-8")
        assert sensitive_bridge["slug"] not in zf.read("log.md").decode("utf-8")

    full_zip_bytes = await store.export_vault_zip(include_sensitive=True)
    with zipfile.ZipFile(io.BytesIO(full_zip_bytes)) as zf:
        names = set(zf.namelist())
        assert f"wiki/{sensitive_bridge['slug']}.md" in names
        assert secret_raw.path in names


async def test_reconcile_and_watch_vault_sync(db: Database, settings: Settings) -> None:
    store = AtlasStore(db, settings.atlas_dir)
    node = await store.create_node(title="Synced Note", kind="thought", body_md="Original content")
    wiki_file = wiki_path_for(settings.atlas_dir, node["slug"])

    # Unchanged disk hash is skipped without bumping version.
    stats_noop = await reconcile_vault(store)
    assert stats_noop.updated == 0
    assert stats_noop.skipped >= 1
    assert (await store.get_node(node["slug"]))["version"] == 1

    # Simulate manual Obsidian edit on disk.
    fm, _ = parse_frontmatter(wiki_file.read_text(encoding="utf-8"))
    fm["title"] = "Obsidian Edited Title"
    wiki_file.write_text(render_node_markdown(fm, "Edited manually in Obsidian"), encoding="utf-8")

    stats_edit = await reconcile_vault(store)
    assert stats_edit.updated == 1
    updated = await store.get_node(node["slug"])
    assert updated is not None
    assert updated["version"] == 2
    assert updated["title"] == "Obsidian Edited Title"
    assert updated["body_md"] == "Edited manually in Obsidian"
    revs = await store.list_revisions(node["slug"])
    assert revs[0]["actor"] == "operator"
    assert revs[0]["reason"] == "obsidian_sync"
    assert await store.search_nodes("Obsidian")

    # Live watch_vault detects new manual markdown file and stops cleanly.
    stop_event = asyncio.Event()
    watcher_task = asyncio.create_task(
        watch_vault(store, stop_event=stop_event, debounce_ms=50, force_polling=True)
    )
    try:
        await asyncio.sleep(0.15)
        manual_file = settings.atlas_dir / "wiki" / "manual-obsidian-note.md"
        manual_file.write_text("# Manual Note\n\nCreated directly in wiki folder.\n", encoding="utf-8")
        for _ in range(40):
            found = await store.get_node("manual-obsidian-note")
            if found is not None:
                break
            await asyncio.sleep(0.05)
        assert await store.get_node("manual-obsidian-note") is not None
    finally:
        stop_event.set()
        await asyncio.wait_for(watcher_task, timeout=5.0)


async def test_supporting_tables_crud(db: Database, settings: Settings) -> None:
    store = AtlasStore(db, settings.atlas_dir)
    node = await store.create_node(title="Support Node", kind="decision")

    drop = await store.create_drop(
        author_input="save this thought",
        status="needs_clarification",
        step="entity_resolve",
        clarification={"question": "Merge with Support Node?"},
    )
    assert drop["clarification"] == {"question": "Merge with Support Node?"}
    drop2 = await store.update_drop(drop["id"], status="done", clarification=None, created_nodes=[node["slug"]])
    assert drop2["status"] == "done"
    assert drop2["clarification"] is None

    issue = await store.create_lint_issue(kind="orphan", primary_slug=node["slug"], payload={"score": 1})
    assert len(await store.list_lint_issues(status="open")) == 1
    resolved = await store.resolve_lint_issue(issue["id"], status="resolved")
    assert resolved["status"] == "resolved"
    assert resolved["resolved_at"] is not None

    reminder = await store.create_reminder(node_slug=node["slug"], trigger_kind="date", trigger_value="2026-12-01")
    assert reminder["status"] == "active"
    fired = await store.update_reminder_status(reminder["id"], "fired")
    assert fired["status"] == "fired"
    assert fired["fired_at"] is not None

    cipher = AtlasCipher(key_path_for(settings.secrets_dir))
    sess = await store.save_tg_session(
        account_label="Personal",
        phone_masked="+1***00",
        username="operator",
        session_encrypted=cipher.seal_bytes(b"session-string"),
        api_id=12345,
        api_hash_encrypted=cipher.seal_bytes(b"api-hash"),
        allowlist=["me"],
    )
    assert cipher.unseal_bytes(sess["session_encrypted"]) == b"session-string"
    sess2 = await store.update_tg_session_policy(sess["id"], allowlist=["me", "chat-1"], denylist=["spam"])
    assert sess2["allowlist"] == ["me", "chat-1"]

    job = await store.create_import_job(
        session_id=sess["id"],
        source_kind="tg_saved",
        chat_id="me",
        chat_title="Saved Messages",
        total_estimated=42,
    )
    job2 = await store.update_import_job(job["id"], processed_count=20, last_message_id=9001, status="paused")
    assert job2["processed_count"] == 20
    assert job2["last_message_id"] == 9001
    assert job2["status"] == "paused"


async def test_migration_179_preserves_calendar_data_and_supports_multi_calendar(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "pre-179.sqlite"
    all_migrations = schema.MIGRATIONS
    monkeypatch.setattr(schema, "MIGRATIONS", all_migrations[:178])

    pre_db = Database(db_path)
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

    monkeypatch.setattr(schema, "MIGRATIONS", all_migrations)
    migrated = Database(db_path)
    await migrated.open()
    assert (await migrated.fetchone("SELECT version FROM schema_version"))["version"] == len(all_migrations)
    assert [tuple(r) for r in await migrated.fetchall("PRAGMA integrity_check")] == [("ok",)]
    assert await migrated.fetchall("PRAGMA foreign_key_check") == []

    assert (await migrated.fetchone("SELECT COUNT(*) AS c FROM calendar_accounts"))["c"] == 1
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
    reopened = Database(db_path)
    await reopened.open()
    assert [tuple(r) for r in await reopened.fetchall("PRAGMA integrity_check")] == [("ok",)]
    assert await reopened.fetchall("PRAGMA foreign_key_check") == []
    await reopened.close()


async def test_export_vault_zip_shields_deleted_merged_downgraded_sensitive_and_unreferenced_raw(
    db: Database,
    settings: Settings,
) -> None:
    store = AtlasStore(db, settings.atlas_dir)
    public_raw = await store.register_raw(b"public raw bytes", "file", filename="public.txt")
    deleted_sens_raw = await store.register_raw(b"deleted secret raw", "file", filename="deleted-secret.txt")
    orphan_raw = await store.register_raw(b"orphan unreferenced raw", "drop", filename="orphan.txt")

    public_node = await store.create_node(
        title="Public Export Note",
        kind="thought",
        body_md="Visible note",
        raw_refs=[public_raw.id],
    )

    # Soft-deleted sensitive node with an exclusive raw attachment.
    deleted_sens = await store.create_node(
        title="Deleted Secret Entry",
        kind="thought",
        body_md="Will be soft-deleted",
        sensitivity="sensitive",
        raw_refs=[deleted_sens_raw.id],
    )
    await store.soft_delete_node(deleted_sens["slug"], reason="cleanup")

    # Sensitive source merged into an initially normal target node.
    sens_merge_src = await store.create_node(
        title="Secret Merge Source",
        kind="thought",
        body_md="Secret source content",
        sensitivity="sensitive",
    )
    norm_merge_tgt = await store.create_node(
        title="Normal Merge Target",
        kind="thought",
        body_md="Target content",
        sensitivity="normal",
    )
    await store.merge_nodes(sens_merge_src["slug"], norm_merge_tgt["slug"], "consolidate")

    # Node created as sensitive, downgraded to normal, then soft-deleted.
    downgraded = await store.create_node(
        title="Previously Sensitive Entry",
        kind="thought",
        body_md="Was sensitive before downgrade",
        sensitivity="sensitive",
    )
    await store.patch_node(downgraded["slug"], sensitivity="normal", reason="downgrade")
    await store.soft_delete_node(downgraded["slug"], reason="remove")

    safe_zip_bytes = await store.export_vault_zip(include_sensitive=False)
    with zipfile.ZipFile(io.BytesIO(safe_zip_bytes)) as zf:
        names = set(zf.namelist())
        assert f"wiki/{public_node['slug']}.md" in names
        assert public_raw.path in names
        assert deleted_sens_raw.path not in names
        assert orphan_raw.path not in names

        index_md = zf.read("index.md").decode("utf-8")
        log_md = zf.read("log.md").decode("utf-8")
        for forbidden_slug, forbidden_title in (
            (deleted_sens["slug"], "Deleted Secret Entry"),
            (sens_merge_src["slug"], "Secret Merge Source"),
            (norm_merge_tgt["slug"], "Normal Merge Target"),
            (downgraded["slug"], "Previously Sensitive Entry"),
        ):
            assert forbidden_slug not in index_md
            assert forbidden_title not in index_md
            assert forbidden_slug not in log_md
            assert forbidden_title not in log_md

    full_zip_bytes = await store.export_vault_zip(include_sensitive=True)
    with zipfile.ZipFile(io.BytesIO(full_zip_bytes)) as zf:
        full_names = set(zf.namelist())
        assert deleted_sens_raw.path in full_names
        assert orphan_raw.path in full_names
        assert f"wiki/{norm_merge_tgt['slug']}.md" in full_names


async def test_parse_frontmatter_rejects_non_finite_confidence_and_reconcile_skips(
    db: Database,
    settings: Settings,
) -> None:
    for bad_conf in (".nan", ".inf", "-.inf"):
        doc = f"---\ntitle: Bad Confidence\nconfidence: {bad_conf}\n---\n\nBody\n"
        with pytest.raises(MarkdownError, match="confidence must be a finite number"):
            parse_frontmatter(doc)

    store = AtlasStore(db, settings.atlas_dir)
    store.ensure_ready()
    bad_file = settings.atlas_dir / "wiki" / "bad-confidence-note.md"
    bad_file.write_text("---\ntitle: Bad Confidence\nconfidence: .nan\n---\n\nIgnored body\n", encoding="utf-8")
    good_file = settings.atlas_dir / "wiki" / "good-note.md"
    good_file.write_text("---\ntitle: Good Note\nconfidence: 0.85\n---\n\nValid body\n", encoding="utf-8")

    stats = await reconcile_vault(store)
    assert stats.checked == 2
    assert stats.ingested == 1
    assert await store.get_node("bad-confidence-note") is None
    good = await store.get_node("good-note")
    assert good is not None
    assert good["confidence"] == 0.85


async def test_apply_external_edit_preserves_custom_frontmatter_across_patch_and_undo(
    db: Database,
    settings: Settings,
) -> None:
    store = AtlasStore(db, settings.atlas_dir)
    node = await store.create_node(
        title="Custom Metadata Note",
        kind="thought",
        body_md="Initial body",
        frontmatter={"custom_key": "initial", "removed_key": "drop_me"},
    )
    wiki_file = wiki_path_for(settings.atlas_dir, node["slug"])

    fm, _ = parse_frontmatter(wiki_file.read_text(encoding="utf-8"))
    fm["custom_key"] = "edited_in_obsidian"
    fm["added_tags"] = ["alpha", "beta"]
    fm.pop("removed_key", None)
    wiki_file.write_text(render_node_markdown(fm, "Edited body on disk"), encoding="utf-8")

    stats = await reconcile_vault(store)
    assert stats.updated == 1
    synced = await store.get_node(node["slug"])
    assert synced is not None
    assert synced["frontmatter"] == {"custom_key": "edited_in_obsidian", "added_tags": ["alpha", "beta"]}

    patched = await store.patch_node(node["slug"], body_md="Patched after Obsidian edit", reason="follow-up")
    assert patched["frontmatter"] == {"custom_key": "edited_in_obsidian", "added_tags": ["alpha", "beta"]}
    disk_fm, _ = parse_frontmatter(wiki_file.read_text(encoding="utf-8"))
    assert disk_fm["custom_key"] == "edited_in_obsidian"
    assert disk_fm["added_tags"] == ["alpha", "beta"]
    assert "removed_key" not in disk_fm

    undone = await store.undo_node(node["slug"])
    assert undone["frontmatter"] == {"custom_key": "edited_in_obsidian", "added_tags": ["alpha", "beta"]}


async def test_delete_from_watcher_cleans_embeddings_and_ingest_short_circuits_on_hash(
    db: Database,
    settings: Settings,
) -> None:
    store = AtlasStore(db, settings.atlas_dir)
    node = await store.create_node(title="Watcher Cleanup Note", kind="thought", body_md="Vectorized body")
    await db.execute(
        """
        INSERT INTO atlas_embeddings(node_slug, model, dimension, content_hash, vector, updated_at)
        VALUES (?, 'test-model', 4, 'abc', ?, '2026-11-28T00:00:00Z')
        """,
        (node["slug"], b"\x00" * 16),
    )

    wiki_file = wiki_path_for(settings.atlas_dir, node["slug"])
    fm, body = parse_frontmatter(wiki_file.read_text(encoding="utf-8"))
    same_result = await store.ingest_external_file(node["slug"], fm, body, node["file_hash"])
    assert same_result["version"] == 1
    assert len(await store.list_revisions(node["slug"])) == 1

    deleted = await store.delete_from_watcher(node["slug"])
    assert deleted is True
    assert await store.get_node(node["slug"], include_sensitive=True) is None
    emb_row = await db.fetchone("SELECT 1 FROM atlas_embeddings WHERE node_slug = ?", (node["slug"],))
    assert emb_row is None

