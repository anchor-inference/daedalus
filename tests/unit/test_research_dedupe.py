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
        (folder / task).mkdir(parents=True)
    return folder


def test_identical_files_become_one_inode_and_keep_every_path(tmp_path: Path) -> None:
    folder = run_folder(tmp_path)
    for task in ("Q1", "Q2", "Q3"):
        (folder / task / "paper.pdf").write_bytes(b"%PDF same bytes")
    assert share_identical_files(folder) == 2
    inodes = {(folder / task / "paper.pdf").stat().st_ino for task in ("Q1", "Q2", "Q3")}
    assert len(inodes) == 1
    assert all((folder / task / "paper.pdf").read_bytes() == b"%PDF same bytes" for task in ("Q1", "Q2", "Q3"))
    assert sorted(p.name for p in folder.rglob("*") if p.is_file()) == ["paper.pdf"] * 3, "no temporary name is left behind"


def test_distinct_files_stay_apart_even_at_the_same_size(tmp_path: Path) -> None:
    folder = run_folder(tmp_path)
    (folder / "Q1" / "a.pdf").write_bytes(b"aaaa")
    (folder / "Q2" / "b.pdf").write_bytes(b"bbbb")
    (folder / "Q3" / "empty1").write_bytes(b"")
    (folder / "Q3" / "empty2").write_bytes(b"")
    assert share_identical_files(folder) == 0
    assert (folder / "Q1" / "a.pdf").stat().st_ino != (folder / "Q2" / "b.pdf").stat().st_ino
    assert (folder / "Q3" / "empty1").stat().st_ino != (folder / "Q3" / "empty2").stat().st_ino


def test_a_link_to_a_file_is_not_followed_or_replaced(tmp_path: Path) -> None:
    folder = run_folder(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"same")
    (folder / "Q1" / "real.txt").write_bytes(b"same")
    (folder / "Q2" / "link.txt").symlink_to(outside)
    assert share_identical_files(folder) == 0
    assert (folder / "Q2" / "link.txt").is_symlink()
    assert outside.stat().st_ino != (folder / "Q1" / "real.txt").stat().st_ino


def test_a_failure_to_link_leaves_the_files_and_does_not_raise(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    folder = run_folder(tmp_path)
    (folder / "Q1" / "a.pdf").write_bytes(b"same")
    (folder / "Q2" / "a.pdf").write_bytes(b"same")

    def refuse(*args: object, **kwargs: object) -> None:
        raise PermissionError("not allowed")

    monkeypatch.setattr(os, "link", refuse)
    with caplog.at_level(logging.WARNING):
        assert share_identical_files(folder) == 0
    assert (folder / "Q1" / "a.pdf").read_bytes() == (folder / "Q2" / "a.pdf").read_bytes() == b"same"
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
    run = ResearchRun(id="r1", session="s", topic="t", preset="standard", limits=PRESETS["standard"])
    archive(tmp_path, run)
    folder = tmp_path / "research" / "r1"
    for task in ("Q1", "Q2"):
        (folder / task).mkdir()
        (folder / task / "x.pdf").write_bytes(b"one paper")
    archive(tmp_path, run)
    assert (folder / "Q1" / "x.pdf").stat().st_ino == (folder / "Q2" / "x.pdf").stat().st_ino
