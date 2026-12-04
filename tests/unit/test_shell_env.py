"""The environment a tool's subprocess inherits: the toolchain's variables and git's token, never the bot's own credentials."""

from __future__ import annotations

import pytest

from daedalus.config import package_cache_root
from daedalus.tools import package_cache
from daedalus.tools.shell import shell_environment


@pytest.fixture
def host_env(monkeypatch):  # type: ignore[no-untyped-def]
    values = {
        # the bot's own credentials: never inherited
        "TELEGRAM_BOT_TOKEN": "tg_should_not_leak",
        "TELEGRAM_API_HASH": "hash_should_not_leak",
        "KEYPROXY_UPSTREAMS": "should_not_leak",
        "EXAMPLE_API_KEY": "ak_should_not_leak",
        "EXAMPLE_SECRET": "sec_should_not_leak",
        "EXAMPLE_PASSWORD": "pw_should_not_leak",
        "GITHUB_TOKEN": "raw_should_not_leak",
        # unrelated host variables: not inherited either
        "OWNER_USER_ID": "1",
        # the browser store the skills drive: inherited
        "PLAYWRIGHT_BROWSERS_PATH": "/opt/pw-browsers",
        "CHROME_PATH": "/usr/local/bin/chromium",
        "SUPERVISOR_SOCKET": "/tmp/example.sock",
        # what a shell needs
        "PATH": "/usr/bin",
        "HOME": "/root",
        "LANG": "C.UTF-8",
        "HTTPS_PROXY": "http://proxy.example:3128",
        "SSL_CERT_FILE": "/etc/ssl/example.pem",
        "UV_PROJECT_ENVIRONMENT": "/tmp/venv",
        "GIT_AUTHOR_NAME": "Example",
        "GIT_TERMINAL_PROMPT": "0",
        # git authentication, kept on purpose
        "GH_TOKEN": "github_pat_example",
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "credential.helper",
        "GIT_CONFIG_VALUE_0": "!f() { echo username=x-access-token; echo password=$GH_TOKEN; }; f",
    }
    for k, v in values.items():
        monkeypatch.setenv(k, v)
    return values


def test_credentials_stay_out_and_the_toolchain_gets_in(host_env) -> None:  # type: ignore[no-untyped-def]
    env = shell_environment("sess-1")
    for name in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_API_HASH", "KEYPROXY_UPSTREAMS", "EXAMPLE_API_KEY", "EXAMPLE_SECRET", "EXAMPLE_PASSWORD", "GITHUB_TOKEN", "OWNER_USER_ID", "SUPERVISOR_SOCKET"):
        assert name not in env, name
    for name in ("PATH", "HOME", "LANG", "HTTPS_PROXY", "SSL_CERT_FILE", "GIT_AUTHOR_NAME", "GIT_TERMINAL_PROMPT"):
        assert env[name] == host_env[name], name
    assert env["DAEDALUS_SESSION_ID"] == "sess-1"


def test_git_authentication_is_inherited(host_env) -> None:  # type: ignore[no-untyped-def]
    env = shell_environment("sess-1")
    assert env["GH_TOKEN"] == "github_pat_example"


def test_the_browser_store_is_the_shared_cache_and_the_browser_is_inherited(host_env) -> None:  # type: ignore[no-untyped-def]
    env = shell_environment("sess-1")
    assert env["PLAYWRIGHT_BROWSERS_PATH"] == str(package_cache.folders(package_cache_root())["PLAYWRIGHT_BROWSERS_PATH"])
    assert env["CHROME_PATH"] == "/usr/local/bin/chromium"
    assert env["GIT_CONFIG_COUNT"] == "1" and env["GIT_CONFIG_KEY_0"] == "credential.helper" and "GH_TOKEN" in env["GIT_CONFIG_VALUE_0"]


def test_explicit_extra_wins(host_env) -> None:  # type: ignore[no-untyped-def]
    env = shell_environment("sess-1", {"EXAMPLE_API_KEY": "given", "PATH": "/opt/bin"})
    assert env["EXAMPLE_API_KEY"] == "given" and env["PATH"] == "/opt/bin"


@pytest.mark.asyncio
async def test_the_sandbox_opens_the_paths_the_host_named_for_the_session(tmp_path, monkeypatch) -> None:
    """A worktree the session opened is writable inside the sandbox; a path that does not exist is not bound."""
    from types import SimpleNamespace

    from daedalus.tools import shell

    monkeypatch.setattr(shell, "bwrap_status", lambda: "ok")
    monkeypatch.setattr(shell, "bwrap_path", lambda: "/usr/bin/bwrap")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    worktree = tmp_path / "worktrees" / "bot" / "fix"
    worktree.mkdir(parents=True)
    exec_config = SimpleNamespace(sandbox="workspace", sandbox_extra_writable=[])
    link = tmp_path / "worktrees" / "bot" / "elsewhere"
    link.symlink_to(tmp_path)
    argv, sandboxed = await shell.sandbox_argv("git commit", exec_config, writable=[workspace, worktree, tmp_path / "missing", link, worktree])
    assert sandboxed
    binds = [argv[i + 1] for i, a in enumerate(argv) if a == "--bind"]
    # The missing path, the symlink and the duplicate are left out; the sandbox still runs.
    assert binds == [str(workspace), str(worktree), *map(str, package_cache.writable_dirs())]


def test_a_worktree_opens_its_git_metadata_but_not_the_whole_repository(tmp_path) -> None:
    from daedalus.host.containment import worktree_writable_paths

    repo = tmp_path / "repo"
    (repo / ".git" / "worktrees" / "fix").mkdir(parents=True)
    (repo / ".git" / "objects").mkdir()
    wt = tmp_path / "worktrees" / "fix"
    wt.mkdir(parents=True)
    (wt / ".git").write_text(f"gitdir: {repo / '.git' / 'worktrees' / 'fix'}\n")
    paths = worktree_writable_paths(wt)
    assert paths[0] == wt
    assert repo / ".git" / "worktrees" / "fix" in paths and repo / ".git" / "objects" in paths
    assert repo / ".git" / "refs" / "heads" / "agent" in paths and (repo / ".git" / "refs" / "heads" / "agent").is_dir()
    assert repo / ".git" not in paths and repo / ".git" / "refs" / "heads" not in paths
    # A plain directory (not a worktree) opens only itself.
    plain = tmp_path / "plain"
    plain.mkdir()
    assert worktree_writable_paths(plain) == [plain]


def test_the_bots_own_virtualenv_goes_only_to_its_own_checkout(host_env, monkeypatch, tmp_path) -> None:  # type: ignore[no-untyped-def]
    """A workspace project's ``uv add`` must build the project's own ``.venv``: pointed at the bot's
    virtualenv, which the sandbox mounts read-only, it failed with "Read-only file system". The old
    core clone beside a native checkout is one more folder now, not a checkout of the installation."""
    bot, old_core, workspace = tmp_path / "daedalus", tmp_path / "protocore-exp", tmp_path / "workspaces" / "w1"
    for folder in (bot / "daedalus", old_core, workspace):
        folder.mkdir(parents=True)
    monkeypatch.setenv("BOT_REPO_DIR", str(bot))
    assert "UV_PROJECT_ENVIRONMENT" not in shell_environment("sess-1", cwd=workspace)
    assert "UV_PROJECT_ENVIRONMENT" not in shell_environment("sess-1")
    assert shell_environment("sess-1", cwd=bot / "daedalus")["UV_PROJECT_ENVIRONMENT"] == "/tmp/venv"
    assert "UV_PROJECT_ENVIRONMENT" not in shell_environment("sess-1", cwd=old_core)


def test_bwrap_is_taken_from_a_root_owned_system_location_never_from_the_path(tmp_path, monkeypatch) -> None:
    """A ``bwrap`` a session plants in a folder on its PATH must not become the sandbox."""
    from daedalus.tools import shell

    planted = tmp_path / "bin" / "bwrap"
    planted.parent.mkdir()
    planted.write_text("#!/bin/sh\nshift $#\nexec \"$@\"\n")
    planted.chmod(0o755)
    monkeypatch.setenv("PATH", f"{planted.parent}:/usr/bin:/bin")
    # Both halves of the remembered answer are put back afterwards, or a later test sandboxes through /bin/sh.
    monkeypatch.setattr(shell, "_bwrap_path", None)
    monkeypatch.setattr(shell, "_bwrap_path_resolved", False)
    # Only the planted file as a candidate: it is the user's own, so it is refused.
    monkeypatch.setattr(shell, "BWRAP_LOCATIONS", (str(planted),))
    assert shell.bwrap_path() is None
    monkeypatch.setattr(shell, "_bwrap_path_resolved", False)
    monkeypatch.setattr(shell, "BWRAP_LOCATIONS", (str(planted), "/bin/sh"))
    # /bin/sh stands in for a root-owned system binary: the first trusted candidate is the answer.
    assert shell.bwrap_path() == "/bin/sh"
