"""The secrets bank: a secret is stored once and used only where it is granted, one session never sees two
secrets under one name, and an installation's per-chat secrets come over into the bank with nothing lost."""

from __future__ import annotations

from pathlib import Path

import pytest

from daedalus.config import Settings
from daedalus.security import operator_secrets
from daedalus.security.operator_secrets import OperatorSecrets, SecretError, _aad, attachment_text
from daedalus.security.redact import Redactor
from daedalus.stores import database
from daedalus.stores.database import MIGRATIONS, Database, _operator_secrets_bank
from tests.unit.test_operator_secrets import _scopes
from tests.unit.test_operator_secrets_manage import _client
from tests.unit.test_session_runner import ScriptedProvider, _manager

TOKEN = "ghp-the-shared-token-1"

BANK = next(index for index, migration in enumerate(MIGRATIONS) if getattr(migration, "step", None) is _operator_secrets_bank)
"""The schema the bank's migration upgrades from, found by what it does rather than by its number."""


@pytest.fixture
async def store(db: Database, tmp_path: Path) -> OperatorSecrets:
    await _scopes(db)
    secrets = OperatorSecrets(db, tmp_path / "secrets" / operator_secrets.KEY_FILE, Redactor(), files_dir=tmp_path / "runtime" / "secrets")
    secrets.project_of = {"chat": "proj", "staff-chat": "proj", "other": "elsewhere"}.get
    await secrets.load()
    return secrets


async def test_one_secret_granted_to_two_chats_is_one_value_and_one_file(db: Database, store: OperatorSecrets) -> None:
    secret = await store.create("github_token", TOKEN, "the operator's own token")
    assert secret.access == {} and store.available("chat") == [] and store.available("other") == []
    await store.grant_access(secret.id, "session", "chat")
    await store.grant_access(secret.id, "session", "other")
    assert [s.id for s in store.available("chat")] == [secret.id] == [s.id for s in store.available("other")]
    assert store.environment("chat")["DAEDALUS_SECRET_GITHUB_TOKEN_FILE"] == store.environment("other")["DAEDALUS_SECRET_GITHUB_TOKEN_FILE"]
    assert store.scope_dirs("chat") == [store.files_dir / secret.id]  # type: ignore[operator]
    # Taking one grant back leaves the other, and the secret, where they were.
    await store.revoke_access(secret.id, "session", "chat")
    assert store.available("chat") == [] and [s.id for s in store.available("other")] == [secret.id]
    assert (await db.fetchone("SELECT count(*) AS n FROM operator_secrets"))["n"] == 1
    # A fresh store, as after a restart, reads the same access.
    again = OperatorSecrets(db, store.key_path, Redactor())
    again.project_of = store.project_of
    await again.load()
    assert set(again.get(secret.id).access) == {("session", "other")}  # type: ignore[union-attr]


async def test_a_project_grant_reaches_every_chat_of_the_project_and_says_so(store: OperatorSecrets) -> None:
    secret = await store.create("nas", "nas-password-77", grant=("project", "proj"))
    assert store.reach("chat") == [(secret, "project")] and store.reach("staff-chat") == [(secret, "project")]
    assert store.reach("other") == []
    assert "granted to this project" in attachment_text(secret, "project")
    assert "granted to this chat" in attachment_text(secret, "session")
    # A line written before the bank is still recognised as an attachment line and left out of the view.
    old = "[The operator attached a secret for this chat: «secret:nas» (shell: $DAEDALUS_SECRET_NAS).]"
    assert operator_secrets.without_attachment_lines(f"hello\n\n{old}") == "hello"


async def test_one_session_never_sees_two_secrets_under_one_name(store: OperatorSecrets) -> None:
    first = await store.put("session", "chat", "github_token", "chat-token-1")
    second = await store.create("github_token", "another-token-2")
    # Two secrets of one name granted to one chat: refused, with the reason.
    with pytest.raises(SecretError, match="this chat already has a secret named github_token"):
        await store.grant_access(second.id, "session", "chat")
    # The same name in the chat and in its project is allowed: the chat's own wins, as it always did.
    await store.grant_access(second.id, "project", "proj")
    assert store.reach("chat") == [(first, "session")]
    assert store.reach("staff-chat") == [(second, "project")]
    # A second one in the same project is refused as well.
    third = await store.create("github_token", "third-token-3")
    with pytest.raises(SecretError, match="this project already has a secret named github_token"):
        await store.grant_access(third.id, "project", "proj")
    # And so is a rename that would make one: the chat holds router_admin and the bank's github_token.
    await store.put("session", "chat", "router_admin", "router-pass-4")
    with pytest.raises(SecretError, match="already has a secret named router_admin"):
        await store.update(first.id, name="router_admin")
    # Handed again to the chat under its name, it is the chat's secret's new value, not a second secret.
    assert (await store.put("session", "chat", "github_token", "chat-token-5")).id == first.id
    assert store.get(first.id).value == "chat-token-5"  # type: ignore[union-attr]


async def test_a_deleted_chat_or_project_takes_its_grants_and_leaves_the_secret(db: Database, store: OperatorSecrets) -> None:
    secret = await store.put("session", "other", "elsewhere", "not-for-chat-1")
    await store.grant_access(secret.id, "project", "proj")
    await db.execute("DELETE FROM sessions WHERE id = 'other'")
    store.forget_target("session", "other")
    assert set(store.get(secret.id).access) == {("project", "proj")}  # type: ignore[union-attr]
    for session_id in ("chat", "staff-chat"):
        await db.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
    await db.execute("DELETE FROM projects WHERE id = 'proj'")
    await store.load()
    assert store.get(secret.id).access == {} and store.get(secret.id).value == "not-for-chat-1"  # type: ignore[union-attr]
    assert await db.fetchall("SELECT * FROM operator_secret_access") == []


async def _old_installation(path: Path, key: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """A database as it stood before the bank, with values sealed the old way: two chats, a project, a
    secret of each kind, one whose chat is gone, one damaged, and a staff member's grant."""
    monkeypatch.setattr(database, "MIGRATIONS", MIGRATIONS[:BANK])
    db = Database(path, local_env="container")
    await db.open()
    sealing = OperatorSecrets(db, key, Redactor())
    rows = {"own": ("session", "chat", "router_admin", "router-pass-1"), "shared": ("project", "proj", "nas", "nas-pass-2"),
            "orphan": ("session", "gone", "old_key", "old-pass-3"), "damaged": ("session", "chat", "broken", "broken-4")}
    try:
        await db.execute("INSERT INTO projects(id, name, created_at, settings, system) VALUES ('proj', 'Home', '2026-01-01', '{}', '')")
        for session_id in ("chat", "other"):
            await db.execute("INSERT INTO sessions(id, tenant_id, title, created_at, last_message_at, project_id) VALUES (?, 't', ?, '2026-01-01', '2026-01-01', 'proj')", (session_id, session_id))
        for secret_id, (kind, scope_id, name, value) in rows.items():
            sealed = sealing._seal(_aad(secret_id, kind, scope_id, name), value)
            if secret_id == "damaged":
                sealed = sealed[:-1] + bytes([sealed[-1] ^ 1])
            await db.execute(
                "INSERT INTO operator_secrets(id, name, scope_kind, scope_id, note, sealed, created_at, updated_at, uses) VALUES (?, ?, ?, ?, 'n', ?, '2026-02-01', '2026-02-02', 3)",
                (secret_id, name, kind, scope_id, sealed),
            )
        await db.execute("INSERT INTO operator_secret_grants(secret_id, staff_id, granted_by, granted_at) VALUES ('shared', 'st-1', 'chat', '2026-03-01')")
    finally:
        await db.close()
    monkeypatch.setattr(database, "MIGRATIONS", MIGRATIONS)
    return {secret_id: value for secret_id, (_kind, _scope, _name, value) in rows.items()}


async def test_the_migration_brings_every_secret_into_the_bank_and_load_reseals_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path, key = tmp_path / "state.sqlite", tmp_path / "secrets" / operator_secrets.KEY_FILE
    values = await _old_installation(path, key, monkeypatch)
    db = Database(path, local_env="container")
    await db.open()
    try:
        assert int((await db.fetchone("SELECT version FROM schema_version"))["version"]) == len(MIGRATIONS)
        rows = {row["id"]: dict(row) for row in await db.fetchall("SELECT * FROM operator_secrets")}
        assert set(rows) == set(values) and all(row["uses"] == 3 and row["note"] == "n" for row in rows.values())
        assert rows["own"]["sealed_for"] == "session:chat" and rows["shared"]["sealed_for"] == "project:proj"
        access = [tuple(row) for row in await db.fetchall("SELECT secret_id, target_kind, target_id FROM operator_secret_access ORDER BY secret_id")]
        # The orphan's chat is gone: it comes over with no access rather than not at all.
        assert access == [("damaged", "session", "chat"), ("own", "session", "chat"), ("shared", "project", "proj")]
        # The staff grant survived the rebuild and points at the rebuilt table.
        assert [tuple(row) for row in await db.fetchall("SELECT secret_id, staff_id FROM operator_secret_grants")] == [("shared", "st-1")]
        assert {row["table"] for row in await db.fetchall("PRAGMA foreign_key_list(operator_secret_grants)")} == {"operator_secrets"}
        assert [row[0] for row in await db.fetchall("PRAGMA integrity_check")] == ["ok"]
        assert await db.fetchall("PRAGMA foreign_key_check") == []

        store = OperatorSecrets(db, key, Redactor())
        await store.load()
        assert {secret.id: secret.value for secret in store.listed()} == {**values, "damaged": None}
        left = {row["id"]: row["sealed_for"] for row in await db.fetchall("SELECT id, sealed_for FROM operator_secrets")}
        # Every value that opened is sealed the bank's way now; the damaged one stays marked for a new value.
        assert left == {"own": None, "shared": None, "orphan": None, "damaged": "session:chat"}
        again = OperatorSecrets(db, key, Redactor())
        await again.load()
        assert {secret.id: secret.value for secret in again.listed()} == {**values, "damaged": None}
        # A new value for the damaged one clears its mark.
        await again.update("damaged", value="fresh-5")
        assert (await db.fetchone("SELECT sealed_for FROM operator_secrets WHERE id = 'damaged'"))["sealed_for"] is None
    finally:
        await db.close()
    # A second start runs nothing again, and the migration run again over itself (as the migration tests of
    # other tables do) changes nothing either.
    for rewind in (False, True):
        reopened = Database(path, local_env="container")
        if rewind:
            await reopened.open()
            await reopened.execute(f"UPDATE schema_version SET version = {BANK}")
            await reopened.close()
            reopened = Database(path, local_env="container")
        await reopened.open()
        try:
            assert int((await reopened.fetchone("SELECT version FROM schema_version"))["version"]) == len(MIGRATIONS)
            assert (await reopened.fetchone("SELECT count(*) AS n FROM operator_secret_access"))["n"] == 3
            again = OperatorSecrets(reopened, key, Redactor())
            await again.load()
            assert {secret.id: secret.value for secret in again.listed()} == {**values, "damaged": "fresh-5"}
        finally:
            await reopened.close()


async def test_the_routes_grant_revoke_and_refuse_a_second_secret_of_one_name(settings: Settings, db: Database) -> None:
    manager = await _manager(settings, db, ScriptedProvider([]))
    headers = {"X-Daedalus-Token": "tok"}
    try:
        await db.execute("INSERT INTO projects(id,name,created_at,settings,system) VALUES('p1','Home network','2026-01-01','{}','')")
        await db.execute("INSERT INTO projects(id,name,created_at,settings,system) VALUES('p2','One chat','2026-01-01','{\"ephemeral\": true}','')")
        async with _client(manager, settings, db) as client:
            chat = (await manager.create_session("router")).session.id
            other = (await manager.create_session("elsewhere")).session.id
            banked = await client.post("/api/secrets", headers=headers, json={"grant": "none", "name": "github_token", "value": TOKEN})
            assert banked.status_code == 200 and banked.json()["access"] == [] and banked.json()["replaced"] is False and TOKEN not in banked.text
            secret_id = banked.json()["id"]
            listed = (await client.get(f"/api/secrets?session_id={chat}", headers=headers)).json()
            assert listed["secrets"] == [] and [s["id"] for s in listed["others"]] == [secret_id]

            granted = await client.post(f"/api/secrets/{secret_id}/access", headers=headers, json={"kind": "session", "target_id": chat})
            assert granted.status_code == 200 and [(a["kind"], a["id"], a["title"]) for a in granted.json()["access"]] == [("session", chat, "router")]
            listed = (await client.get(f"/api/secrets?session_id={chat}", headers=headers)).json()
            assert [(s["id"], s["via"]) for s in listed["secrets"]] == [(secret_id, "session")] and listed["others"] == []
            assert (await client.post(f"/api/secrets/{secret_id}/access", headers=headers, json={"kind": "session", "target_id": other})).status_code == 200
            access = (await client.get(f"/api/secrets/{secret_id}/access", headers=headers)).json()["access"]
            assert {a["id"] for a in access} == {chat, other}

            # A second github_token for the same chat is refused with the reason; a single chat's project is no project.
            second = (await client.post("/api/secrets", headers=headers, json={"grant": "none", "name": "github_token", "value": "other-token-2"})).json()
            clash = await client.post(f"/api/secrets/{second['id']}/access", headers=headers, json={"kind": "session", "target_id": chat})
            assert clash.status_code == 409 and "already has a secret named github_token" in clash.json()["detail"]
            assert (await client.post(f"/api/secrets/{second['id']}/access", headers=headers, json={"kind": "project", "target_id": "p2"})).status_code == 400
            assert (await client.post(f"/api/secrets/{second['id']}/access", headers=headers, json={"kind": "project", "target_id": "p1"})).status_code == 200
            assert (await client.post(f"/api/secrets/{second['id']}/access", headers=headers, json={"kind": "session", "target_id": "nope"})).status_code == 404

            revoked = await client.delete(f"/api/secrets/{secret_id}/access/session/{chat}", headers=headers)
            assert revoked.status_code == 200 and [a["id"] for a in revoked.json()["access"]] == [other]
            assert manager.secrets.available(chat) == []
            trail = [row["action"] for row in (await client.get(f"/api/secrets/{secret_id}/usage", headers=headers)).json()["audit"]]
            assert trail[:3] == ["revoke", "grant", "grant"]
            # Deleting a chat takes its grant and leaves the secret.
            assert await manager.delete_session(other)
            assert (await client.get(f"/api/secrets/{secret_id}/access", headers=headers)).json()["access"] == []
            assert manager.secrets.get(secret_id) is not None
    finally:
        await manager.close()


async def test_a_message_says_where_the_chats_access_comes_from(settings: Settings, db: Database) -> None:
    manager = await _manager(settings, db, ScriptedProvider([{"text": "ok"}]))
    try:
        state = await manager.create_session("router")
        sid = state.session.id
        project_id = state.project.id if state.project is not None else ""
        await manager.secrets.create("nas", "nas-pass-7", grant=("project", project_id))
        await manager.secrets.put("session", sid, "router_admin", "router-pass-8")
        await manager.submit(sid, "go", secrets=["nas", "router_admin"])
        transcript = await manager.transcript(sid)
        opening = next(m for m in transcript if m.role.value == "user")
        assert opening.metadata["daedalus.secrets"] == [{"name": "nas", "scope": "project"}, {"name": "router_admin", "scope": "session"}]
        text = opening.model_dump_json()
        assert "secret granted to this project: «secret:nas»" in text and "secret granted to this chat: «secret:router_admin»" in text
    finally:
        await manager.close()
