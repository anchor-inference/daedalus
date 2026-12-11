"""A native client started by a root host runs as the owner of its login folder.

Run as root, a client that refreshes its token renames a new root-owned, mode-600 file over the old one,
and the operator's own client on the server, and the key proxy, can no longer read their login.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from daedalus.native import runner


def test_a_host_that_is_not_root_runs_the_client_as_it_is(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / ".claude").mkdir()
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    assert runner.as_login_owner("claude", "/usr/bin/claude", home=tmp_path, wrappers=tmp_path / "w") == "/usr/bin/claude"


def test_a_root_host_runs_the_client_as_the_login_folders_owner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / ".codex"
    folder.mkdir()
    owner = folder.stat()
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    if owner.st_uid == 0:
        pytest.skip("the folder is root's here, which is the case where nothing is wrapped")
    wrapped = runner.as_login_owner("codex", "/opt/native/bin/codex", home=tmp_path, wrappers=tmp_path / "w")
    script = Path(wrapped).read_text(encoding="utf-8")
    assert wrapped == str(tmp_path / "w" / "codex")
    assert os.access(wrapped, os.X_OK)
    assert f"setpriv --reuid={owner.st_uid} --regid={owner.st_gid} --clear-groups" in script
    assert f"CODEX_HOME={folder}" in script and f"HOME={tmp_path}" in script
    assert script.rstrip().endswith('/opt/native/bin/codex "$@"')
    # Asked again, the same script is kept rather than rewritten under a client that is starting.
    before = Path(wrapped).stat().st_mtime_ns
    assert runner.as_login_owner("codex", "/opt/native/bin/codex", home=tmp_path, wrappers=tmp_path / "w") == wrapped
    assert Path(wrapped).stat().st_mtime_ns == before


def test_claude_keeps_its_own_settings_file_in_the_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Pointed at its folder with CLAUDE_CONFIG_DIR, Claude Code would leave a second settings file
    inside the operator's own ~/.claude; it runs with the mounted home as its home instead."""
    (tmp_path / ".claude").mkdir()
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    if (tmp_path / ".claude").stat().st_uid == 0:
        pytest.skip("the folder is root's here")
    script = Path(runner.as_login_owner("claude", "/x/claude", home=tmp_path, wrappers=tmp_path / "w")).read_text(encoding="utf-8")
    assert "CLAUDE_CONFIG_DIR" not in script and f"HOME={tmp_path}" in script


def test_a_missing_login_folder_runs_the_client_as_it_is(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    assert runner.as_login_owner("agy", "/x/agy", home=tmp_path, wrappers=tmp_path / "w") == "/x/agy"
