"""A run's identical downloads share one inode, and nothing about the archive depends on that succeeding."""

import logging
import os
from pathlib import Path

import pytest

from daedalus.research import archive as archive_module
from daedalus.research.archive import archive, share_identical_files
from daedalus.research.models import PRESETS, ResearchRun


def run_folder(tmp_path: Path) -> Path:
    folder = tmp_path / "research" / "r1"
    for task in ("Q1", "Q2", "Q3"):
        (folder / task / "sources").mkdir(parents=True)
    return folder


def test_identical_files_become_one_inode_and_keep_every_path(tmp_path: Path) -> None:
    folder = run_folder(tmp_path)
    for task in ("Q1", "Q2", "Q3"):
        (folder / task / "sources" / "paper.pdf").write_bytes(b"%PDF same bytes")
    assert share_identical_files(folder) == 2
    inodes = {(folder / task / "sources" / "paper.pdf").stat().st_ino for task in ("Q1", "Q2", "Q3")}
    assert len(inodes) == 1
    assert all((folder / task / "sources" / "paper.pdf").read_bytes() == b"%PDF same bytes" for task in ("Q1", "Q2", "Q3"))
    assert sorted(p.name for p in folder.rglob("*") if p.is_file()) == ["paper.pdf"] * 3, "no temporary name is left behind"


def test_distinct_files_stay_apart_even_at_the_same_size(tmp_path: Path) -> None:
    folder = run_folder(tmp_path)
    (folder / "Q1" / "sources" / "a.pdf").write_bytes(b"aaaa")
    (folder / "Q2" / "sources" / "b.pdf").write_bytes(b"bbbb")
    (folder / "Q3" / "sources" / "empty1").write_bytes(b"")
    (folder / "Q3" / "sources" / "empty2").write_bytes(b"")
    assert share_identical_files(folder) == 0
    assert (folder / "Q1" / "sources" / "a.pdf").stat().st_ino != (folder / "Q2" / "sources" / "b.pdf").stat().st_ino
    assert (folder / "Q3" / "sources" / "empty1").stat().st_ino != (folder / "Q3" / "sources" / "empty2").stat().st_ino


def test_a_link_to_a_file_is_not_followed_or_replaced(tmp_path: Path) -> None:
    folder = run_folder(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"same")
    (folder / "Q1" / "sources" / "real.txt").write_bytes(b"same")
    (folder / "Q2" / "sources" / "link.txt").symlink_to(outside)
    assert share_identical_files(folder) == 0
    assert (folder / "Q2" / "sources" / "link.txt").is_symlink()
    assert outside.stat().st_ino != (folder / "Q1" / "sources" / "real.txt").stat().st_ino


def test_a_failure_to_link_leaves_the_files_and_does_not_raise(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    folder = run_folder(tmp_path)
    (folder / "Q1" / "sources" / "a.pdf").write_bytes(b"same")
    (folder / "Q2" / "sources" / "a.pdf").write_bytes(b"same")

    def refuse(*args: object, **kwargs: object) -> None:
        raise PermissionError("not allowed")

    monkeypatch.setattr(os, "link", refuse)
    with caplog.at_level(logging.WARNING):
        assert share_identical_files(folder) == 0
    assert (folder / "Q1" / "sources" / "a.pdf").read_bytes() == (folder / "Q2" / "sources" / "a.pdf").read_bytes() == b"same"
    assert "not shared" in caplog.text
    assert sorted(p.name for p in folder.rglob("*") if p.is_file()) == ["a.pdf", "a.pdf"]


def test_archive_still_writes_its_documents_when_sharing_blows_up(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def explode(folder: Path) -> int:
        raise RuntimeError("boom")

    monkeypatch.setattr(archive_module, "_share", explode)
    run = ResearchRun(id="r1", session="s", topic="t", preset="standard", limits=PRESETS["standard"])
    archive(tmp_path, run)
    assert (tmp_path / "research" / "r1" / "research.json").is_file()


def test_archive_shares_the_researchers_copies(tmp_path: Path) -> None:
    run = ResearchRun(id="r1", session="s", topic="t", preset="standard", limits=PRESETS["standard"], stage="verifying")
    archive(tmp_path, run)
    folder = tmp_path / "research" / "r1"
    for task in ("Q1", "Q2"):
        (folder / task / "sources").mkdir(parents=True)
        (folder / task / "sources" / "x.pdf").write_bytes(b"one paper")
    archive(tmp_path, run)
    assert (folder / "Q1" / "sources" / "x.pdf").stat().st_ino == (folder / "Q2" / "sources" / "x.pdf").stat().st_ino


def test_scripts_and_the_checks_copies_are_never_linked(tmp_path: Path) -> None:
    # The archive once linked a researcher's script to the experiment check's copy of it, and the check,
    # which refuses a file with a second name, then left every later experiment of that task unchecked.
    folder = run_folder(tmp_path)
    (folder / "Q1" / "scripts").mkdir()
    (folder / "Q1" / "output").mkdir()
    (folder / "checks" / "X1" / "scripts").mkdir(parents=True)
    (folder / "checks" / "X1" / "output").mkdir()
    for place in (folder / "Q1", folder / "checks" / "X1"):
        (place / "scripts" / "sim.py").write_bytes(b"print('same')\n")
        (place / "output" / "experiments.json").write_bytes(b'{"experiments": []}')
    (folder / "Q2" / "scripts").mkdir()
    (folder / "Q2" / "scripts" / "sim.py").write_bytes(b"print('same')\n")
    assert share_identical_files(folder) == 0
    assert all(path.stat().st_nlink == 1 for path in folder.rglob("*") if path.is_file())


def test_archive_leaves_the_researchers_folders_alone_while_they_collect(tmp_path: Path) -> None:
    # Every checkpoint during collection archives; sharing then hard-linked files in the sources/
    # of researchers that may still be writing them, and walked the whole folder each time.
    run = ResearchRun(id="r1", session="s", topic="t", preset="standard", limits=PRESETS["standard"], stage="collecting")
    archive(tmp_path, run)
    folder = tmp_path / "research" / "r1"
    for task in ("Q1", "Q2"):
        (folder / task / "sources").mkdir(parents=True)
        (folder / task / "sources" / "x.pdf").write_bytes(b"one paper")
    archive(tmp_path, run)
    assert (folder / "Q1" / "sources" / "x.pdf").stat().st_nlink == 1
    run.stage = "verifying"
    archive(tmp_path, run)
    assert (folder / "Q1" / "sources" / "x.pdf").stat().st_ino == (folder / "Q2" / "sources" / "x.pdf").stat().st_ino
