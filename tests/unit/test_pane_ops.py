"""The file pane's changes to a local folder: rename and move, copy, new folders and files, delete into a
trash and back out of it. Each one stays inside the pane's root whatever a path or a link names, never
overwrites what it was not told to, and a trashed entry returns only to the pane it left."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi import HTTPException

from daedalus.config import RuntimeConfig, Settings
from daedalus.extensions import api_pane_ops as pane_ops
from daedalus.extensions.api_pane_ops import Owner, Trash
from daedalus.host.session_runner import SessionManager
from daedalus.stores.database import Database
from tests.unit.test_orchestrator_files import _orchestrator, _repository
from tests.unit.test_project_folders_api import HEADERS, _client

OWNER = Owner("s-1", "", "root")


@pytest.fixture
def pane(tmp_path: Path) -> tuple[Path, Path, Trash]:
    root, outside = tmp_path / "work", tmp_path / "outside"
    (root / "docs").mkdir(parents=True)
    outside.mkdir()
    (root / "a.txt").write_text("alpha\n")
    (root / "docs" / "guide.md").write_text("the guide\n")
    (outside / "private.txt").write_text("not the pane's\n")
    (root / "away").symlink_to(outside, target_is_directory=True)
    return root, outside, Trash(tmp_path / "state" / "trash")


def _status(call: Any) -> int:
    with pytest.raises(HTTPException) as refused:
        call()
    return refused.value.status_code


def test_rename_and_move_into_a_subfolder(pane: tuple[Path, Path, Trash]) -> None:
    root, _, trash = pane
    assert pane_ops.rename(root, "a.txt", "b.txt", replace=False, trash=trash, owner=OWNER) == {"path": "b.txt"}
    assert (root / "b.txt").read_text() == "alpha\n" and not (root / "a.txt").exists()
    assert pane_ops.rename(root, "./b.txt", "docs//b.txt", replace=False, trash=trash, owner=OWNER) == {"path": "docs/b.txt"}, "paths answer cleaned"
    assert (root / "docs" / "b.txt").exists()
    moved = pane_ops.rename(root, "docs", "notes", replace=False, trash=trash, owner=OWNER)
    assert moved == {"path": "notes"} and sorted(p.name for p in (root / "notes").iterdir()) == ["b.txt", "guide.md"]
    assert _status(lambda: pane_ops.rename(root, "nope.txt", "x.txt", replace=False, trash=trash, owner=OWNER)) == 404
    assert _status(lambda: pane_ops.rename(root, "notes/b.txt", "missing/b.txt", replace=False, trash=trash, owner=OWNER)) == 404


def test_a_change_of_case_alone_renames_and_a_second_name_of_the_file_is_not_overwritten(pane: tuple[Path, Path, Trash]) -> None:
    root, _, trash = pane
    assert pane_ops.rename(root, "a.txt", "A.txt", replace=False, trash=trash, owner=OWNER) == {"path": "A.txt"}
    assert [p.name for p in root.iterdir() if p.suffix == ".txt"] == ["A.txt"]
    # Where case counts, a hard link spelled in the other case looks like a case-insensitive clash
    # with the source itself; it is a file of its own name, and the rename puts the source back.
    os.link(root / "A.txt", root / "a.txt")
    assert _status(lambda: pane_ops.rename(root, "A.txt", "a.txt", replace=False, trash=trash, owner=OWNER)) == 409
    assert {p.name for p in root.iterdir()} == {"A.txt", "a.txt", "docs", "away"}, "nothing left under a temporary name"


def test_a_folder_never_goes_inside_itself(pane: tuple[Path, Path, Trash]) -> None:
    root, _, trash = pane
    (root / "docs" / "inner").mkdir()
    (root / "into").symlink_to(root / "docs", target_is_directory=True)
    for dest in ("docs", "docs/inner/docs", "into/docs"):
        assert _status(lambda dest=dest: pane_ops.rename(root, "docs", dest, replace=False, trash=trash, owner=OWNER)) == 400, dest
        assert _status(lambda dest=dest: pane_ops.copy(root, "docs", dest, replace=False, trash=trash, owner=OWNER)) == 400, dest
    # Nor may a folder be replaced by something inside it.
    assert _status(lambda: pane_ops.rename(root, "docs/guide.md", "docs", replace=True, trash=trash, owner=OWNER)) == 400
    assert (root / "docs" / "guide.md").exists()


def test_no_operand_leaves_the_root(pane: tuple[Path, Path, Trash]) -> None:
    root, outside, trash = pane
    for path in ("../outside/private.txt", "/etc/passwd", "docs/../../outside", "away", "away/private.txt"):
        assert _status(lambda path=path: pane_ops.rename(root, path, "x", replace=False, trash=trash, owner=OWNER)) == 400, path
        assert _status(lambda path=path: pane_ops.rename(root, "a.txt", path, replace=False, trash=trash, owner=OWNER)) == 400, path
        assert _status(lambda path=path: pane_ops.copy(root, path, "x", replace=False, trash=trash, owner=OWNER)) == 400, path
        assert _status(lambda path=path: pane_ops.delete(root, [path], permanent=True, trash=trash, owner=OWNER)) == 400, path
    assert _status(lambda: pane_ops.mkdir(root, "away/new")) == 400
    assert _status(lambda: pane_ops.create(root, "away/new.txt")) == 400
    for nothing in ("", ".", "./", "docs/.."):
        assert _status(lambda nothing=nothing: pane_ops.delete(root, [nothing], permanent=True, trash=trash, owner=OWNER)) == 400, nothing
    assert (outside / "private.txt").read_text() == "not the pane's\n" and not (outside / "x").exists()
    assert (root / "a.txt").exists()


def test_a_taken_name_is_refused_or_replaced_with_the_old_one_kept_in_the_trash(pane: tuple[Path, Path, Trash]) -> None:
    root, _, trash = pane
    (root / "b.txt").write_text("beta\n")
    with pytest.raises(HTTPException) as refused:
        pane_ops.rename(root, "a.txt", "b.txt", replace=False, trash=trash, owner=OWNER)
    assert refused.value.status_code == 409 and "already exists" in str(refused.value.detail)
    assert _status(lambda: pane_ops.copy(root, "a.txt", "b.txt", replace=False, trash=trash, owner=OWNER)) == 409
    answer = pane_ops.rename(root, "a.txt", "b.txt", replace=True, trash=trash, owner=OWNER)
    assert answer["path"] == "b.txt" and answer["replaced"]["path"] == "b.txt"
    assert (root / "b.txt").read_text() == "alpha\n"
    # The replaced one comes back once its name is free again.
    pane_ops.rename(root, "b.txt", "a.txt", replace=False, trash=trash, owner=OWNER)
    assert pane_ops.restore(root, [answer["replaced"]["id"]], trash=trash, owner=OWNER) == {"restored": ["b.txt"]}
    assert (root / "b.txt").read_text() == "beta\n"


def test_a_folder_is_copied_whole_with_its_links_as_links(pane: tuple[Path, Path, Trash]) -> None:
    root, outside, trash = pane
    (root / "docs" / "deep").mkdir()
    (root / "docs" / "deep" / "x.bin").write_bytes(b"\x00\x01")
    (root / "docs" / "leak").symlink_to(outside / "private.txt")
    assert pane_ops.copy(root, "docs", "docs-copy", replace=False, trash=trash, owner=OWNER) == {"path": "docs-copy"}
    assert (root / "docs-copy" / "deep" / "x.bin").read_bytes() == b"\x00\x01"
    assert (root / "docs-copy" / "leak").is_symlink(), "a link is copied as a link, never as what it points at"
    assert pane_ops.copy(root, "a.txt", "docs/a.txt", replace=False, trash=trash, owner=OWNER) == {"path": "docs/a.txt"}
    assert (root / "docs" / "a.txt").read_text() == "alpha\n" and (root / "a.txt").exists()


def test_new_folders_and_files_never_take_a_used_name(pane: tuple[Path, Path, Trash]) -> None:
    root, _, _ = pane
    assert pane_ops.mkdir(root, "src/pkg") == {"path": "src/pkg"} and (root / "src" / "pkg").is_dir(), "parents are made"
    assert _status(lambda: pane_ops.mkdir(root, "src")) == 409
    assert _status(lambda: pane_ops.mkdir(root, "a.txt")) == 409
    assert _status(lambda: pane_ops.mkdir(root, "a.txt/inner")) == 409, "a file in the way of a parent"
    assert pane_ops.create(root, "src/pkg/__init__.py") == {"path": "src/pkg/__init__.py"}
    assert (root / "src" / "pkg" / "__init__.py").read_bytes() == b""
    assert _status(lambda: pane_ops.create(root, "a.txt")) == 409
    assert _status(lambda: pane_ops.create(root, "docs")) == 409
    assert _status(lambda: pane_ops.create(root, "nowhere/x.txt")) == 404
    assert (root / "a.txt").read_text() == "alpha\n"


def test_a_delete_goes_to_the_trash_and_comes_back(pane: tuple[Path, Path, Trash]) -> None:
    root, _, trash = pane
    (root / "link").symlink_to(root / "a.txt")
    # Every path is checked first: one missing name and nothing is touched.
    assert _status(lambda: pane_ops.delete(root, ["a.txt", "nope"], permanent=False, trash=trash, owner=OWNER)) == 404
    assert (root / "a.txt").exists()
    answer = pane_ops.delete(root, ["a.txt", "docs", "docs/guide.md", "link"], permanent=False, trash=trash, owner=OWNER)
    trashed = answer["trashed"]
    assert [t["path"] for t in trashed] == ["a.txt", "docs", "link"], "what is inside a deleted folder goes with it"
    assert not (root / "a.txt").exists() and not (root / "docs").exists() and not os.path.lexists(root / "link")
    meta = json.loads((trash.directory / trashed[1]["id"] / "meta.json").read_text())
    assert meta["session_id"] == "s-1" and meta["path"] == "docs" and meta["kind"] == "dir" and meta["host"] is False
    assert pane_ops.restore(root, [t["id"] for t in trashed], trash=trash, owner=OWNER) == {"restored": ["a.txt", "docs", "link"]}
    assert (root / "docs" / "guide.md").read_text() == "the guide\n" and (root / "link").is_symlink()
    assert not any(trash.directory.iterdir()), "a restored entry leaves the trash"
    assert _status(lambda: pane_ops.restore(root, [trashed[0]["id"]], trash=trash, owner=OWNER)) == 404


def test_a_restore_onto_a_taken_path_restores_nothing(pane: tuple[Path, Path, Trash]) -> None:
    root, _, trash = pane
    trashed = pane_ops.delete(root, ["a.txt", "docs/guide.md"], permanent=False, trash=trash, owner=OWNER)["trashed"]
    (root / "docs" / "guide.md").write_text("a new guide\n")
    assert _status(lambda: pane_ops.restore(root, [t["id"] for t in trashed], trash=trash, owner=OWNER)) == 409
    assert not (root / "a.txt").exists(), "checked before anything moved"
    assert (root / "docs" / "guide.md").read_text() == "a new guide\n"


def test_an_entry_returns_only_to_the_pane_it_left(pane: tuple[Path, Path, Trash]) -> None:
    root, _, trash = pane
    [entry] = pane_ops.delete(root, ["a.txt"], permanent=False, trash=trash, owner=OWNER)["trashed"]
    for other in (Owner("s-2", "", "root"), Owner("s-1", "f-docs", "root"), Owner("s-1", "", "elsewhere")):
        assert _status(lambda other=other: pane_ops.restore(root, [entry["id"]], trash=trash, owner=other)) == 404, other
    for bad in ("../../etc", "ABC", "", entry["id"] + "0"):
        assert _status(lambda bad=bad: pane_ops.restore(root, [bad], trash=trash, owner=OWNER)) == 404, bad
    assert _status(lambda: pane_ops.restore(root, [], trash=trash, owner=OWNER)) == 400
    assert pane_ops.restore(root, [entry["id"]], trash=trash, owner=OWNER) == {"restored": ["a.txt"]}


def test_a_permanent_delete_removes_and_keeps_nothing(pane: tuple[Path, Path, Trash]) -> None:
    root, outside, trash = pane
    (root / "docs" / "leak").symlink_to(outside / "private.txt")
    assert pane_ops.delete(root, ["docs", "a.txt"], permanent=True, trash=trash, owner=OWNER) == {"deleted": ["docs", "a.txt"]}
    assert not (root / "docs").exists() and not (root / "a.txt").exists()
    assert (outside / "private.txt").exists(), "a link inside a removed folder is removed, not followed"
    assert not trash.directory.exists() or not any(trash.directory.iterdir())


def test_old_entries_are_swept_when_something_is_trashed(pane: tuple[Path, Path, Trash], tmp_path: Path) -> None:
    root, _, trash = pane
    [old] = pane_ops.delete(root, ["a.txt"], permanent=False, trash=trash, owner=OWNER)["trashed"]
    meta_file = trash.directory / old["id"] / "meta.json"
    meta = json.loads(meta_file.read_text())
    meta["trashed_at"] = time.time() - 8 * 86400
    meta_file.write_text(json.dumps(meta))
    stray = trash.directory / "not-an-entry"
    stray.mkdir()
    fresh = Trash(trash.directory)
    [new] = pane_ops.delete(root, ["docs/guide.md"], permanent=False, trash=fresh, owner=OWNER)["trashed"]
    assert not (trash.directory / old["id"]).exists(), "a week and a day old: gone"
    assert (trash.directory / new["id"] / "item").exists() and stray.exists()
    assert fresh.sweep(now=time.time() + 8 * 86400) == [new["id"]]


async def test_the_routes_change_the_session_s_folder(settings: Settings, config: RuntimeConfig, db: Database) -> None:
    manager = SessionManager(settings, config, db=db)
    await manager.start()
    try:
        state = await manager.create_session("chat")
        sid, root = state.session.id, Path(state.workspace)
        root.mkdir(parents=True, exist_ok=True)
        async with _client(settings, config, db, manager) as client:
            base = f"/api/sessions/{sid}/files"
            assert (await client.post(f"{base}/mkdir", headers=HEADERS, json={"path": "notes"})).json() == {"path": "notes"}
            assert (await client.post(f"{base}/create", headers=HEADERS, json={"path": "notes/today.md"})).json() == {"path": "notes/today.md"}
            moved = await client.post(f"{base}/rename", headers=HEADERS, json={"from": "notes/today.md", "to": "today.md"})
            assert moved.json() == {"path": "today.md"} and (root / "today.md").exists()
            copied = await client.post(f"{base}/copy", headers=HEADERS, json={"from": "today.md", "to": "notes/today.md"})
            assert copied.json() == {"path": "notes/today.md"}
            clash = await client.post(f"{base}/rename", headers=HEADERS, json={"from": "today.md", "to": "notes/today.md"})
            assert clash.status_code == 409 and "already exists" in clash.json()["detail"]
            assert (await client.post(f"{base}/rename", headers=HEADERS, json={"from": "a", "to": "b", "replace": "yes"})).status_code == 400
            gone = (await client.post(f"{base}/delete", headers=HEADERS, json={"paths": ["notes"]})).json()
            [entry] = gone["trashed"]
            assert entry["path"] == "notes" and (settings.state_dir / "trash" / entry["id"] / "item" / "today.md").exists()
            back = await client.post(f"{base}/restore", headers=HEADERS, json={"ids": [entry["id"]]})
            assert back.json() == {"restored": ["notes"]} and (root / "notes" / "today.md").exists()
            escape = await client.post(f"{base}/delete", headers=HEADERS, json={"paths": ["../../x"], "permanent": True})
            assert escape.status_code == 400
            other = (await manager.create_session("other")).session.id
            elsewhere = await client.post(f"/api/sessions/{other}/files/restore", headers=HEADERS, json={"ids": [entry["id"]]})
            assert elsewhere.status_code == 404
    finally:
        await manager.close()


async def test_the_orchestrator_s_pane_refuses_every_change(settings: Settings, config: RuntimeConfig, db: Database, tmp_path: Path) -> None:
    code, worktree, _ = _repository(tmp_path)
    manager = SessionManager(settings, config, db=db)
    await manager.start()
    try:
        project, sid = await _orchestrator(manager, code)
        async with _client(settings, config, db, manager) as client:
            for base in (f"/api/sessions/{sid}", f"/api/sessions/{sid}/folders/{project.folders[0].id}"):
                for route, body in (("rename", {"from": "README.md", "to": "X.md"}), ("copy", {"from": "README.md", "to": "X.md"}),
                                    ("mkdir", {"path": "new"}), ("create", {"path": "new.txt"}),
                                    ("delete", {"paths": ["README.md"], "permanent": True}), ("restore", {"ids": ["0" * 32]})):
                    refused = await client.post(f"{base}/files/{route}", headers=HEADERS, json=body)
                    assert refused.status_code == 403 and "read-only" in refused.json()["detail"], (base, route, refused.text)
        assert (code / "README.md").read_text() == "Atlas\n" and not (code / "X.md").exists() and not (code / "new").exists()
        assert worktree.exists()
    finally:
        await manager.close()
