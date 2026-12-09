"""A rebuild asked for during another one is queued, not dropped."""

from __future__ import annotations

import asyncio
import importlib.util
import os
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load(tmp_path: Path):  # type: ignore[no-untyped-def]
    for key in ("DAEDALUS_BOT_REPO", "DAEDALUS_STATE", "DAEDALUS_WORKSPACES", "DAEDALUS_SUPERVISOR_SOCKET", "DAEDALUS_REBUILD_TRIGGER_DIR"):
        os.environ[key] = str(tmp_path / key.lower())
    spec = importlib.util.spec_from_file_location("supervisor_queue_under_test", REPO_ROOT / "launcher" / "supervisor.py")
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    sys.modules["supervisor_queue_under_test"] = module
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


async def test_a_rebuild_requested_during_one_runs_right_after(tmp_path: Path) -> None:
    sup = _load(tmp_path)
    supervisor = sup.Supervisor()
    ran: list[str] = []
    release = asyncio.Event()

    async def fake_rebuild(reason: str) -> None:
        async with supervisor.lock:
            ran.append(reason)
            await release.wait()
        supervisor._run_queued_rebuild()

    supervisor._rebuild = fake_rebuild  # type: ignore[method-assign]
    first = await supervisor.rebuild("first merge")
    await asyncio.sleep(0)
    assert first.startswith("rebuild started") and ran == ["first merge"]
    second = await supervisor.rebuild("second merge")
    third = await supervisor.rebuild("third merge")  # one slot: the latest reason wins, the target is origin/main anyway
    assert "queued" in second and "queued" in third
    assert supervisor.queued_rebuild == "third merge"
    release.set()
    for _ in range(5):
        await asyncio.sleep(0)
    assert ran == ["first merge", "third merge"]
    assert supervisor.queued_rebuild is None


async def test_a_rollback_drops_what_was_queued_behind_it(tmp_path: Path) -> None:
    sup = _load(tmp_path)
    supervisor = sup.Supervisor()
    ran: list[str] = []

    async def fake_rollback(steps_back: int) -> str:
        async with supervisor.lock:
            queued = await supervisor.rebuild("merge during rollback")
            assert "queued" in queued
            return "rolled back"

    async def fake_rebuild(reason: str) -> None:
        ran.append(reason)

    supervisor._rollback = fake_rollback  # type: ignore[method-assign]
    supervisor._rebuild = fake_rebuild  # type: ignore[method-assign]
    assert await supervisor.rollback(0) == "rolled back"
    await asyncio.sleep(0)
    assert ran == [] and supervisor.queued_rebuild is None


def test_a_checkout_without_a_built_app_gets_one_before_the_first_start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The bundle is not in git: a fresh clone must not serve 404 at /app until the first rebuild."""
    sup = _load(tmp_path)
    repo = tmp_path / "bot"
    (repo / "miniapp").mkdir(parents=True)
    (repo / "miniapp" / "package.json").write_text("{}")
    ran: list[list[str]] = []

    def fake_run(step: list[str], cwd: Path, timeout: int = 0) -> tuple[int, str]:
        ran.append(step)
        if step[:2] == ["/usr/bin/npm", "run"]:
            (cwd / "dist").mkdir(exist_ok=True)
            (cwd / "dist" / "index.html").write_text("<!doctype html>")
        return 0, ""

    sup.run = fake_run
    # Through monkeypatch: ``sup.shutil`` is the one ``shutil`` module of the whole test run, and a
    # bare assignment left every later test with a ``which`` that takes no ``path`` (the staff tests
    # that spawn real programs then failed, depending only on the order the files ran in).
    monkeypatch.setattr(sup.shutil, "which", lambda name, *args, **kwargs: "/usr/bin/npm")
    sup.restore_owner = lambda repo: None
    monkeypatch.setattr(sup, "BAKED_APP", tmp_path / "no-copy-here")
    sup.build_app_if_missing(repo)
    # npm by the path `which` found: on Windows that is npm.cmd, which a bare "npm" never reaches.
    assert [s[:2] for s in ran] == [["/usr/bin/npm", "ci"], ["/usr/bin/npm", "run"]]
    sup.build_app_if_missing(repo)  # already built: nothing runs
    assert len(ran) == 2


def test_the_app_that_came_with_the_installation_is_used_before_building_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The release's own build is the same app in a second; npm ci on a first run is minutes."""
    sup = _load(tmp_path)
    repo = tmp_path / "bot"
    (repo / "miniapp").mkdir(parents=True)
    (repo / "miniapp" / "package.json").write_text("{}")
    baked = tmp_path / "miniapp-dist"
    baked.mkdir()
    (baked / "index.html").write_text("<!doctype html>")
    ran: list[list[str]] = []
    sup.run = lambda step, cwd, timeout=0: (ran.append(step), (0, ""))[1]
    monkeypatch.setattr(sup.shutil, "which", lambda name, *args, **kwargs: "/usr/bin/npm")
    monkeypatch.setattr(sup, "BAKED_APP", baked)
    sup.restore_owner = lambda repo: None
    sup.build_app_if_missing(repo)
    assert ran == []
    assert (repo / "miniapp" / "dist" / "index.html").read_text() == "<!doctype html>"


def test_a_new_desktop_release_replaces_an_old_untracked_app_build(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A launcher upgrade keeps the checkout's untracked dist, so startup must refresh it."""
    sup = _load(tmp_path)
    repo = tmp_path / "bot"
    dist = repo / "miniapp" / "dist"
    dist.mkdir(parents=True)
    (dist / "index.html").write_text("old interface")
    (dist / "old.js").write_text("old asset")
    (repo / "miniapp" / "package.json").write_text("{}")
    baked = tmp_path / "miniapp-dist"
    baked.mkdir()
    (baked / "index.html").write_text("new interface")
    monkeypatch.setattr(sup, "BAKED_APP", baked)
    monkeypatch.setenv("DAEDALUS_NATIVE", "1")
    monkeypatch.setenv("DAEDALUS_BAKED_APP", str(baked))
    sup.restore_owner = lambda repo: None

    sup.build_app_if_missing(repo)
    assert (dist / "index.html").read_text() == "new interface"
    assert not (dist / "old.js").exists()
    (dist / "index.html").write_text("newer local build")
    sup.build_app_if_missing(repo)
    assert (dist / "index.html").read_text() == "newer local build"

    (baked / "index.html").write_text("next release")
    sup.build_app_if_missing(repo)
    assert (dist / "index.html").read_text() == "next release"


def test_a_native_checkout_keeps_its_build_when_the_launcher_hands_over_none(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The launcher withholds its build from a checkout older than the release the build was made
    from; an app build found anywhere else would put the new app over the old host all the same."""
    sup = _load(tmp_path)
    repo = tmp_path / "bot"
    dist = repo / "miniapp" / "dist"
    dist.mkdir(parents=True)
    (repo / "miniapp" / "package.json").write_text("{}")
    (dist / "index.html").write_text("the checkout's own build")
    baked = tmp_path / "miniapp-dist"
    baked.mkdir()
    (baked / "index.html").write_text("a newer release's build")
    monkeypatch.setattr(sup, "BAKED_APP", baked)
    monkeypatch.setenv("DAEDALUS_NATIVE", "1")
    monkeypatch.delenv("DAEDALUS_BAKED_APP", raising=False)
    sup.restore_owner = lambda repo: None
    sup.build_app_if_missing(repo)
    assert (dist / "index.html").read_text() == "the checkout's own build"
    assert sup.bundled_app() is None


def test_container_restart_keeps_its_checkout_build(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sup = _load(tmp_path)
    repo = tmp_path / "bot"
    dist = repo / "miniapp" / "dist"
    dist.mkdir(parents=True)
    (repo / "miniapp" / "package.json").write_text("{}")
    (dist / "index.html").write_text("checkout build")
    baked = tmp_path / "miniapp-dist"
    baked.mkdir()
    (baked / "index.html").write_text("image build")
    monkeypatch.setattr(sup, "BAKED_APP", baked)
    monkeypatch.delenv("DAEDALUS_NATIVE", raising=False)
    sup.build_app_if_missing(repo)
    assert (dist / "index.html").read_text() == "checkout build"


def test_an_npm_that_cannot_be_started_does_not_stop_the_supervisor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """What Windows did with a bare "npm": FileNotFoundError, every start, and no app ever served."""
    sup = _load(tmp_path)
    repo = tmp_path / "bot"
    (repo / "miniapp").mkdir(parents=True)
    (repo / "miniapp" / "package.json").write_text("{}")

    def missing(step: list[str], cwd: Path, timeout: int = 0) -> tuple[int, str]:
        raise FileNotFoundError(2, "The system cannot find the file specified")

    sup.run = missing
    monkeypatch.setattr(sup.shutil, "which", lambda name, *args, **kwargs: "C:/node/npm.cmd")
    monkeypatch.setattr(sup, "BAKED_APP", tmp_path / "no-copy-here")
    sup.restore_owner = lambda repo: None
    sup.build_app_if_missing(repo)  # logged, not raised


def test_the_agents_own_build_keeps_the_launchers_stamp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """On the desktop's Beta channel the launcher builds the app of main and stamps it with the commit,
    which keeps its release's older app away from it. The agent's own build of its work on top is of
    the same checkout: dropped with the folder it replaced, the next start put the release's app over it."""
    sup = _load(tmp_path)
    repo = tmp_path / "bot"
    dist = repo / "miniapp" / "dist"
    dist.mkdir(parents=True)
    (dist / "index.html").write_text("the launcher's build of main")
    (dist / sup.BUILT_FROM_STAMP).write_text("3333333333333333333333333333333333333333\n")
    built = sup.candidate_dir(repo) / "miniapp" / "dist"
    built.mkdir(parents=True)
    (built / "index.html").write_text("the agent's build")
    sup.run = lambda step, cwd, timeout=0: (0, "")
    monkeypatch.setenv("DAEDALUS_NATIVE", "1")
    monkeypatch.delenv("DAEDALUS_BAKED_APP", raising=False)
    sup.restore_owner = lambda repo: None
    ok, _ = sup.install_from_candidate(repo)
    assert ok
    assert (dist / "index.html").read_text() == "the agent's build"
    assert (dist / sup.BUILT_FROM_STAMP).read_text() == "3333333333333333333333333333333333333333\n"
    assert not (dist / ".daedalus-baked-index").exists()
