"""Staff worktrees: one git worktree per staff member per project folder, inside that folder.

A staff member who works in a git folder gets ``<folder>/.agents/worktrees/<staff-slug>`` and a branch
``agent/<staff-slug>/<task-id>-<title-slug>`` cut from the folder's current branch. The worktree lives
inside the project folder rather than in a volume of its own so that the session's walls, the terminal
daemon's allowed roots and a CLI running on the host all name it by the same path, and so that it works
the same in the host environment, which has no such volume. It is reused from task to task — the
dependencies a staff member installed there stay installed — and only switched to the next task's branch
when it is clean.

Git is driven in the operator's own repository, so the rules are conservative:

- nothing is forced: a dirty worktree is refused rather than reset, a branch is deleted with ``-d`` only
  once it is merged, a merge that conflicts is aborted and the folder left as it was;
- the operator's identity is never touched: the staff identity lives in the worktree's own config;
- ``.agents/`` goes into ``info/exclude``, never into the repository's ``.gitignore``;
- operations that change the repository's shared worktree and ref state run one at a time per
  repository, keyed by its common git directory, so two staff members hired into one repository at the
  same moment do not race ``git worktree add`` against each other.

A folder of this process's own environment is driven with local git. A folder of the other environment
(a host folder while Daedalus runs in a container) is driven through the host terminal bridge's
``exec_run``; without the bridge it is refused with the reason, and the staff member stays unassigned
rather than silently working in the shared folder.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import signal
import stat
import unicodedata
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from daedalus.host.filesystem import open_file
from daedalus.host.gitrun import (
    GitError,
    git_argv,
    mask_credentials,
    nul_names,
    numstat_entries,
    run_git,
    setup_environment,
)
from daedalus.stores.projects import ProjectFolder

logger = logging.getLogger(__name__)

WORKTREES_DIR = Path(".agents") / "worktrees"
BRANCH_PREFIX = "agent/"
TITLE_SLUG_CHARS = 32
STAFF_SLUG_CHARS = 32
IDENTITY = ("daedalus", "daedalus@localhost")
GIT_TIMEOUT = 300.0
SETUP_TIMEOUT = 900.0
"""How long a project's setup command may run in a new worktree: long enough for a cold
``uv sync`` and ``npm ci`` of a large project, short enough that a hung install does not hold the
member's launch for the rest of the day."""
SETUP_TAIL_CHARS = 4000
SETUP_TAIL_LINES = 20

# The directories a session writes into the folder it works in: the inbox files arrive in, and the
# per-tool scratch of Exec, its background jobs, the services it hosts, the snapshots, and the staff
# worktrees under ``.agents/``. In a workspace of the session's own they are the whole of the
# directory. In a project they land in the operator's repository, where they have no business showing
# up in `git status` or being swept into a commit by `git add -A`.
# The Board regenerates PLAN.md in the live session workspace; an untracked copy is
# host output, while a tracked edit is still caught by the tracked-file clean check.
SESSION_ARTEFACTS = ("inbox/", ".exec/", ".jobs/", ".services/", ".agents/", "PLAN.md")
EXCLUDE_MARKER = "# daedalus: what an agent working in this folder writes into it"


WORKTREE_INCLUDE = ".worktreeinclude"
"""The file at a repository's top that names, in ``.gitignore`` syntax, the ignored files a new worktree
needs (``.env``, a local MCP configuration, ``secrets/``): git does not carry them, so a member's fresh
worktree otherwise starts without the configuration the project runs on. Claude Code's convention."""
INCLUDE_MAX_FILES = 200
INCLUDE_MAX_BYTES = 32 << 20
"""How much one worktree may receive. The include is for configuration, not data: a pattern that
matches a dataset or a cache would otherwise copy gigabytes into every member's worktree."""


class WorktreeError(RuntimeError):
    """A worktree operation that did not happen; the message names the folder and what to do."""


class WorktreeRefused(WorktreeError):
    """The folder or the worktree is not in a state this operation may touch: read-only, not a git
    repository, uncommitted changes, a merge that would conflict."""


class WorktreeUnavailable(WorktreeError):
    """The folder is out of this process's reach: a host folder without the host terminal bridge."""


@dataclass(frozen=True, slots=True)
class Worktree:
    path: Path
    """The worktree's root: ``<folder>/.agents/worktrees/<staff-slug>``."""
    branch: str
    base_ref: str
    """What the branch was cut from: the folder's branch at assignment (a commit id when detached)."""
    folder: Path
    env: str
    subdir: str = ""
    """Where the folder sits inside its repository (``git rev-parse --show-prefix``), empty when the
    folder is the repository's top. A worktree checks out the whole repository, so a staff member
    assigned to a sub-folder works in the same sub-folder of its worktree."""
    created: bool = False
    """Whether :meth:`StaffWorktrees.prepare` made it just now rather than switching an existing one:
    only a new worktree lacks the dependencies, so only it gets the project's setup command."""

    @property
    def cwd(self) -> Path:
        """Where a staff session in this worktree works."""
        return self.path / self.subdir if self.subdir else self.path


@dataclass(frozen=True, slots=True)
class SetupResult:
    """How a project's setup command ended in a worktree; ``tail`` is the last of its output."""

    ok: bool
    exit_code: int | None
    """``None`` when it was killed at the timeout."""
    tail: str

    def reason(self, command: str) -> str:
        how = "timed out" if self.exit_code is None else f"exited with {self.exit_code}"
        # Bounded twice: a card's notes keep a few thousand characters, and one progress bar can be
        # a single line of tens of thousands.
        lines = "\n".join(self.tail.splitlines()[-SETUP_TAIL_LINES:])[-1500:]
        return f"the setup command `{command}` {how}" + (f"; its last lines:\n{lines}" if lines else "")


@dataclass(frozen=True, slots=True)
class WorktreeStatus:
    dirty: bool
    ahead: int
    """Commits on the branch that its base does not have."""
    behind: int
    """Commits on the base since the branch was cut (or last caught up)."""


@dataclass(frozen=True, slots=True)
class BranchCommit:
    sha: str
    author: str
    at: str
    subject: str


@dataclass(frozen=True, slots=True)
class BranchFile:
    path: str
    added: int | None
    """Lines added; ``None`` for a binary file, which git counts as ``-``."""
    removed: int | None


@dataclass(frozen=True, slots=True)
class BranchComparison:
    """What merging a staff branch into a folder's current branch would bring, read without changing anything."""

    branch: str
    exists: bool
    current: str
    """The folder's branch now (a commit id when detached)."""
    merged: bool
    """Every commit of the branch is already in the folder's branch."""
    clean: bool
    """No uncommitted change to a tracked file in the folder: a merge would not refuse."""
    commits: list[BranchCommit]
    more_commits: bool
    files: list[BranchFile]
    patch: str
    patch_complete: bool
    """False when the patch was cut: some files left out, or the text clipped at its limit."""
    conflicts: list[str] | None
    """The files a merge would conflict in (``[]`` for none); ``None`` when git could not tell."""

    @property
    def added(self) -> int:
        return sum(f.added or 0 for f in self.files)

    @property
    def removed(self) -> int:
        return sum(f.removed or 0 for f in self.files)


@dataclass(frozen=True, slots=True)
class RangeDiff:
    """What changed between two commits of one branch, bounded the way a review comparison is."""

    since: str
    until: str
    commits: int
    """Commits reachable from ``until`` and not from ``since``: zero after a rewrite that kept the tree."""
    files: list[BranchFile]
    patch: str
    patch_complete: bool

    @property
    def added(self) -> int:
        return sum(f.added or 0 for f in self.files)

    @property
    def removed(self) -> int:
        return sum(f.removed or 0 for f in self.files)


@dataclass(frozen=True, slots=True)
class BaseFreshness:
    """Where a branch's work starts and how far the branch it was cut from has gone on since."""

    base_sha: str
    """The fork point: the newest commit the branch shares with its base branch."""
    base: str
    behind: int
    """Commits on the base branch after the fork point."""
    upstream: str
    """The base branch's tracking ref as the folder last fetched it; empty when it tracks nothing."""
    upstream_behind: int | None
    """Commits on that tracking ref after the fork point; ``None`` when there is no such ref locally."""


@dataclass(frozen=True, slots=True)
class WorktreeEntry:
    """One staff worktree of a folder as git and the disk describe it, for the operator's list."""

    path: Path
    branch: str
    """Empty when the worktree's HEAD is detached."""
    changes: int
    """Entries of ``git status --porcelain``: modified, staged and untracked files together."""
    last_commit_at: str
    merged: bool
    """The branch is entirely in the folder's current branch, so deleting it loses nothing."""
    size_bytes: int | None
    """``None`` when it could not be measured: a folder of the other environment, or a slow disk."""
    prunable: bool
    """Git still lists it but its directory is gone; removing it only prunes the record."""


_CYRILLIC = dict(zip(
    "абвгдеёжзийклмнопрстуфхцчшщъыьэюяіїєґ",
    ["a", "b", "v", "g", "d", "e", "e", "zh", "z", "i", "y", "k", "l", "m", "n", "o", "p", "r", "s", "t", "u", "f", "kh", "ts", "ch", "sh", "shch", "", "y", "", "e", "yu", "ya", "i", "yi", "ye", "g"],
    strict=True,
))


def slug(text: str, *, limit: int) -> str:
    """Lowercase ``[a-z0-9._-]``, at most ``limit`` characters, safe as one component of a git ref.

    Cyrillic is transliterated and accents are dropped, because the operator names staff in Russian as
    often as in English and a name that slugged to nothing would leave every such staff member sharing
    one worktree. Runs of anything else become one ``-``; ``..``, a leading or trailing ``.``/``-`` and a
    trailing ``.lock`` are removed because git refuses them in a ref name.
    """
    text = "".join(_CYRILLIC.get(ch, ch) for ch in text.lower())
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"[^a-z0-9._-]+", "-", text)
    text = re.sub(r"\.{2,}", ".", text)
    text = re.sub(r"-{2,}", "-", text)[:limit]
    while True:
        trimmed = text.strip(".-").removesuffix(".lock")
        if trimmed == text:
            return text
        text = trimmed


def staff_slug(name: str) -> str:
    """The directory and branch component for a staff member's name.

    Two names can share a slug ("Anna" and "Анна"), and the slug is what names the worktree, so the
    staff registry refuses to hire a second active member whose slug is taken in the project.
    """
    return slug(name, limit=STAFF_SLUG_CHARS) or "staff"


def branch_name(staff: str, task_id: str, task_title: str) -> str:
    """``agent/<staff-slug>/<task-id>-<title-slug>``; the ``agent/`` ref space is the one a sandboxed
    session in a worktree may write (see ``worktree_writable_paths``)."""
    task = slug(str(task_id), limit=TITLE_SLUG_CHARS) or "task"
    title = slug(task_title, limit=TITLE_SLUG_CHARS)
    return f"{BRANCH_PREFIX}{staff_slug(staff)}/{task}-{title}" if title else f"{BRANCH_PREFIX}{staff_slug(staff)}/{task}"


def exclude_lines(prefix: str = "") -> list[str]:
    """The ``info/exclude`` patterns for a folder at ``prefix`` inside its repository."""
    return [f"/{prefix}{name}" for name in SESSION_ARTEFACTS]


def append_exclude(path: Path, lines: Sequence[str]) -> None:
    """Append to an ``info/exclude`` file the lines it does not have yet, under the marker.

    ``info/exclude`` rather than ``.gitignore``: the ignore file is the repository's and is committed,
    and a project is somebody else's repository — this is a note to their checkout, not a change to
    their project. Lines already there, the operator's or an earlier note's, are left alone, so a note
    written before a new artefact directory existed gains just that line.
    """
    current = path.read_text(encoding="utf-8") if path.exists() else ""
    present = {line.strip() for line in current.splitlines()}
    missing = [line for line in lines if line not in present]
    if not missing:
        return
    head = "" if not current or current.endswith("\n") else "\n"
    marker = "" if EXCLUDE_MARKER in present else EXCLUDE_MARKER + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(head + marker + "".join(line + "\n" for line in missing))


class HostExec(Protocol):
    """What the worktrees need from the host terminal bridge: a git argv run in a folder of ``env``."""

    async def exec_run(self, env: str, argv: list[str], *, cwd: str, env_vars: dict[str, str] | None = None, timeout: float, stdin: bytes | None = None) -> Any: ...


class _Git(Protocol):
    env: str

    async def run(self, args: Sequence[str], *, cwd: Path, env: dict[str, str] | None = None) -> str: ...

    async def ensure_excluded(self, folder: Path) -> None: ...

    def same_path(self, path: str) -> str: ...


# Git must never stop to ask: there is no terminal behind these commands, and a prompt for a password
# or an editor would hang the operation until its timeout.
_QUIET = {"GIT_TERMINAL_PROMPT": "0", "GIT_EDITOR": "true", "GIT_MERGE_AUTOEDIT": "no"}


class LocalGit:
    """Git in a folder of this process's own environment."""

    def __init__(self, env: str) -> None:
        self.env = env

    async def run(self, args: Sequence[str], *, cwd: Path, env: dict[str, str] | None = None) -> str:
        return await run_git(args, cwd=cwd, env={**_QUIET, **(env or {})}, timeout=GIT_TIMEOUT)

    def same_path(self, path: str) -> str:
        return os.path.realpath(path)

    async def ensure_excluded(self, folder: Path) -> None:
        """Add the session artefacts, ``.agents/`` among them, to the repository's ``info/exclude``.

        Resolved through ``--git-path`` rather than ``<folder>/.git``, so it is the shared file when the
        folder is itself a linked worktree, and anchored at the folder's place in the repository when
        the folder is a sub-directory of it. Only the missing lines are appended; the operator's own
        lines are left as they are.
        """
        path = Path((await self.run(["rev-parse", "--path-format=absolute", "--git-path", "info/exclude"], cwd=folder)).strip())
        prefix = (await self.run(["rev-parse", "--show-prefix"], cwd=folder)).strip()
        try:
            append_exclude(path, exclude_lines(prefix))
        except OSError as exc:
            raise WorktreeError(f"could not write {path}, so the staff worktrees under {folder} would show in its git status: {exc}") from exc


class RemoteGit:
    """Git in a folder of the other environment, through the host terminal bridge's ``exec_run``."""

    def __init__(self, host: HostExec, env: str) -> None:
        self.host = host
        self.env = env

    async def run(self, args: Sequence[str], *, cwd: Path, env: dict[str, str] | None = None) -> str:
        argv = git_argv(*args)
        try:
            result = await self.host.exec_run(self.env, argv, cwd=str(cwd), env_vars={**_QUIET, **(env or {})}, timeout=GIT_TIMEOUT)
        except OSError as exc:
            raise WorktreeUnavailable(f"the host terminal bridge did not answer: {exc}") from exc
        stdout, stderr = _text(getattr(result, "stdout", "")), _text(getattr(result, "stderr", ""))
        if getattr(result, "timed_out", False):
            raise GitError(f"timed out: {' '.join(argv)}")
        code = int(getattr(result, "exit_code", 1))
        if code != 0:
            detail = mask_credentials((stderr + stdout)[-1500:])
            raise GitError(f"{' '.join(argv[:3])} failed ({code}):\n{detail}", returncode=code)
        return stdout

    def same_path(self, path: str) -> str:
        return os.path.normpath(path)

    async def ensure_excluded(self, folder: Path) -> None:
        """Check, and only check, that ``.agents/`` is excluded in the host repository.

        The bridge runs git and reads files; it does not write them, and appending to ``info/exclude``
        through a git alias or a crafted patch would be a way around its allowlist rather than a use of
        it. So a host repository whose exclude file lacks the line is refused with the line to add.
        """
        try:
            await self.run(["check-ignore", "-q", f"{WORKTREES_DIR.as_posix()}/"], cwd=folder)
        except GitError as exc:
            if exc.returncode != 1:
                raise
            prefix = (await self.run(["rev-parse", "--show-prefix"], cwd=folder)).strip()
            raise WorktreeUnavailable(
                f"{folder} does not exclude /{prefix}.agents/ from git, and the host bridge cannot write it; "
                f"add the line /{prefix}.agents/ to the repository's .git/info/exclude on the host, then assign again"
            ) from None


async def copy_included(source: Path, target: Path) -> list[str]:
    """Copy into the worktree ``target`` the files of ``source`` that its ``.worktreeinclude`` names.

    Both are tops of a checkout of one repository, in this process's own environment. A file is copied
    only when git ignores it in ``source`` and in ``target`` alike, so nothing copied ever shows in the
    member's ``git status`` or is swept into its commit. Nothing is overwritten, its mode is kept, and
    no symbolic link is followed on either side: a link in the folder, or a tracked link in the
    worktree's branch, could otherwise carry a file in from outside the repository or write one out of
    it. ``.agents/`` is never a source, since the other members' worktrees live there. Stops at
    :data:`INCLUDE_MAX_FILES` and :data:`INCLUDE_MAX_BYTES`. Answers the paths copied.
    """
    include = source / WORKTREE_INCLUDE
    try:
        if not stat.S_ISREG(include.lstat().st_mode):
            logger.warning("%s is not a regular file, so nothing it names is copied into new worktrees", include)
            return []
    except FileNotFoundError:
        return []
    listing = await run_git(["ls-files", "-z", "--others", "--ignored", f"--exclude-from={include}"], cwd=source, env=_QUIET, timeout=GIT_TIMEOUT)
    # A name with a line break cannot be read back from check-ignore's answer, which is one per line.
    named = [p for p in nul_names(listing) if "\n" not in p and not p.startswith(f"{WORKTREES_DIR.parts[0]}/")]
    # A name under a link of the worktree's branch is refused by check-ignore for the whole batch; it is
    # one the copy would refuse anyway, so it is dropped before asking.
    named = [p for p in named if not _through_link(target, p)][:INCLUDE_MAX_FILES]
    if not named:
        return []
    try:
        answer = await run_git(["-c", "core.quotepath=off", "check-ignore", "--", *named], cwd=target, env=_QUIET, timeout=GIT_TIMEOUT)
    except GitError as exc:
        if exc.returncode != 1:  # 1 is git's way of saying none of them is ignored
            raise
        return []
    ignored = [p for p in answer.split("\n") if p]
    source_root, target_root = os.path.realpath(source), os.path.realpath(target)
    copied: list[str] = []
    total = 0
    for rel in ignored:
        origin = Path(source_root, rel)
        destination = Path(target_root, rel)
        try:
            info = origin.lstat()
            # A link in a parent directory is caught by comparing where the path really leads.
            if not stat.S_ISREG(info.st_mode) or os.path.realpath(origin) != str(origin):
                continue
            if total + info.st_size > INCLUDE_MAX_BYTES:
                logger.warning("%s was not copied into %s: the worktree include stops at %d bytes", rel, target, INCLUDE_MAX_BYTES)
                continue
            if os.path.lexists(destination):
                continue
            _make_parents(destination.parent, target_root)
            _copy_file(origin, destination, stat.S_IMODE(info.st_mode))
        except (OSError, ValueError) as exc:
            logger.warning("%s was not copied into %s: %s", rel, target, exc)
            continue
        total += info.st_size
        copied.append(rel)
    if copied:
        logger.info("copied %d file(s) named in %s into %s", len(copied), WORKTREE_INCLUDE, target)
    return copied


def _through_link(root: Path, rel: str) -> bool:
    """Whether a directory on the way to ``rel`` under ``root`` is a symbolic link."""
    current = root
    for part in Path(rel).parts[:-1]:
        current = current / part
        if current.is_symlink():
            return True
    return False


def _make_parents(directory: Path, root: str) -> None:
    """Create ``directory`` under ``root`` one level at a time, refusing any level that is a link."""
    relative = Path(os.path.relpath(directory, root))
    if relative.parts and relative.parts[0] == "..":
        raise ValueError(f"{directory} is outside {root}")
    current = Path(root)
    for part in relative.parts if str(relative) != "." else ():
        current = current / part
        try:
            os.mkdir(current)
        except FileExistsError:
            pass
        if not stat.S_ISDIR(current.lstat().st_mode):
            raise ValueError(f"{current} is a link or a file, not a directory")


def _copy_file(origin: Path, destination: Path, mode: int) -> None:
    """Copy one file without following a link at either end and without replacing anything."""
    source_fd = open_file(origin, os.O_RDONLY, nofollow=True)
    try:
        target_fd = open_file(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode, nofollow=True)
        try:
            while chunk := os.read(source_fd, 1 << 20):
                os.write(target_fd, chunk)
            if hasattr(os, "fchmod"):
                os.fchmod(target_fd, mode)
            else:  # Windows before Python 3.13: the mode there is only the read-only bit anyway
                os.chmod(destination, mode)
        finally:
            os.close(target_fd)
    finally:
        os.close(source_fd)


_COMMIT_ID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


def _literal(paths: Sequence[str]) -> list[str]:
    """Paths as literal pathspecs: a file a staff member named ``:(glob)*`` is still one file."""
    return [f":(literal){p}" for p in paths]


_OID = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")


def _conflicted_names(message: str) -> list[str]:
    """The conflicted files from a failed ``merge-tree --name-only``: the lines of its output after the
    tree id. The error keeps only the tail of the output, so a very long list may lose its start."""
    _, _, detail = message.partition("\n")
    names = [line.strip() for line in detail.splitlines() if line.strip() and not _OID.match(line.strip())]
    return list(dict.fromkeys(names))


async def _run_local(argv: list[str], *, cwd: Path, timeout: float, env_vars: dict[str, str] | None = None) -> SetupResult:
    """Run ``argv`` with its output merged, keeping only the tail in memory: an install may print
    megabytes, and only its last lines say why it failed. Its own session, so a timeout kills the
    whole group: ``npm ci`` under ``bash -c`` would otherwise outlive the shell that was killed."""
    proc = await asyncio.create_subprocess_exec(
        *argv, cwd=str(cwd), env=setup_environment({**_QUIET, **(env_vars or {})}),
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        start_new_session=True,
    )
    assert proc.stdout is not None
    kept = bytearray()

    async def drain() -> None:
        assert proc.stdout is not None
        while chunk := await proc.stdout.read(65536):
            kept.extend(chunk)
            del kept[:-SETUP_TAIL_CHARS * 4]
        await proc.wait()

    try:
        await asyncio.wait_for(drain(), timeout=timeout)
    except TimeoutError:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        await proc.wait()
        return SetupResult(False, None, mask_credentials(kept.decode("utf-8", "replace")[-SETUP_TAIL_CHARS:]))
    tail = mask_credentials(kept.decode("utf-8", "replace")[-SETUP_TAIL_CHARS:])
    return SetupResult(proc.returncode == 0, proc.returncode, tail)


SIZE_TIMEOUT = 20.0
"""How long ``du`` may take over one worktree. A worktree with an installed ``node_modules`` can hold
hundreds of thousands of files; past this the list shows no size rather than holding the page."""


async def _disk_usage(path: Path) -> int | None:
    """The bytes ``path`` takes on disk, by ``du -sk`` (portable, and counts a hard link once)."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "du", "-sk", "--", str(path), stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, start_new_session=True,
        )
    except OSError:
        return None
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=SIZE_TIMEOUT)
    except TimeoutError:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        await proc.wait()
        return None
    # du exits 1 when one file in the tree was unreadable, and still prints the total it could count.
    first = out.decode("utf-8", "replace").split("\t", 1)[0].strip()
    return int(first) * 1024 if first.isdigit() else None


def _text(value: Any) -> str:
    if isinstance(value, bytes | bytearray):
        return bytes(value).decode("utf-8", "replace")
    return str(value or "")


class StaffWorktrees:
    """Create, reuse, commit, inspect, merge and remove staff worktrees."""

    def __init__(self, local_env: str, *, host: HostExec | None = None) -> None:
        self.local_env = local_env
        self.host = host
        self._locks: dict[tuple[str, str], asyncio.Lock] = {}

    # -- plumbing ------------------------------------------------------------------------------

    def _git(self, env: str) -> _Git:
        if env == self.local_env:
            return LocalGit(env)
        if self.host is None:
            raise WorktreeUnavailable("host folders need the host terminal bridge")
        return RemoteGit(self.host, env)

    async def _lock(self, git: _Git, folder: Path) -> asyncio.Lock:
        """One lock per repository, whichever of its folders or worktrees the call came through."""
        common = (await git.run(["rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=folder)).strip()
        key = (git.env, git.same_path(common))
        return self._locks.setdefault(key, asyncio.Lock())

    async def _registered(self, git: _Git, folder: Path) -> dict[str, dict[str, str]]:
        """The repository's worktrees by path, from ``git worktree list --porcelain``."""
        out = await git.run(["worktree", "list", "--porcelain"], cwd=folder)
        found: dict[str, dict[str, str]] = {}
        for block in out.strip().split("\n\n"):
            fields: dict[str, str] = {}
            for line in block.splitlines():
                key, _, value = line.partition(" ")
                fields[key] = value
            if "worktree" in fields:
                found[git.same_path(fields["worktree"])] = fields
        return found

    async def _branch_exists(self, git: _Git, folder: Path, branch: str) -> bool:
        try:
            await git.run(["rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"], cwd=folder)
        except GitError as exc:
            if exc.returncode == 1:
                return False
            raise
        return True

    async def _is_dirty(self, git: _Git, path: Path, *, untracked: bool = True) -> bool:
        args = ["status", "--porcelain"] + ([] if untracked else ["--untracked-files=no"])
        return bool((await git.run(args, cwd=path)).strip())

    async def _identity(self, git: _Git, path: Path) -> None:
        """Commits in the worktree carry the agent's name, and the operator's own config is not touched.

        ``git config user.name`` in a linked worktree writes the repository's shared config, which is
        the operator's: every commit they make afterwards would be signed ``daedalus``. The per-worktree
        config needs ``extensions.worktreeConfig``, a flag git itself reads and nothing else changes.
        """
        enabled = ""
        try:
            enabled = (await git.run(["config", "--get", "extensions.worktreeConfig"], cwd=path)).strip()
        except GitError as exc:
            if exc.returncode != 1:
                raise
        if enabled.lower() != "true":
            await git.run(["config", "extensions.worktreeConfig", "true"], cwd=path)
        await git.run(["config", "--worktree", "user.name", IDENTITY[0]], cwd=path)
        await git.run(["config", "--worktree", "user.email", IDENTITY[1]], cwd=path)

    # -- the operations ------------------------------------------------------------------------

    async def check(self, folder: ProjectFolder) -> str:
        """Raise :class:`WorktreeRefused` when no worktree can be made in ``folder``, as `prepare` would.

        Asked of git itself, in the folder's own environment: the stored ``is_git`` is known only for
        folders of this process's environment and only for a repository's top, and a host folder or a
        subfolder of a repository reads as "not git" there although a worktree is made in it fine.
        ``WorktreeUnavailable`` when the folder cannot be asked at all."""
        git = self._git(folder.env)
        await self._branchable(git, folder)
        return await self._source_head(git, folder.path)

    async def _source_head(self, git: _Git, folder: Path, *, expected: str | None = None) -> str:
        """Return a clean source commit, refusing a checkout that changed since assignment.

        The source may move while a launch waits in the queue; its branch name alone is not a safe
        base for a later worktree write.
        """
        head = (await git.run(["rev-parse", "HEAD"], cwd=folder)).strip()
        if expected is not None and head != expected:
            raise WorktreeRefused(f"{folder} moved since assignment; assign again from its current commit")
        if await self._is_dirty(git, folder, untracked=False):
            raise WorktreeRefused(f"{folder} has uncommitted changes; commit or stash them before assigning a worktree")
        # The host may already have its own untracked inbox or worktree directory here before it
        # first updates info/exclude. Those are not changes to the operator's source.
        prefix = (await git.run(["rev-parse", "--show-prefix"], cwd=folder)).strip()
        artefacts = [f":(exclude,top){prefix}{name.rstrip('/')}" for name in SESSION_ARTEFACTS]
        others = await git.run(["ls-files", "--others", "--exclude-standard", "--", ":(top)", *artefacts], cwd=folder)
        if others.strip():
            raise WorktreeRefused(f"{folder} has uncommitted changes; commit or stash them before assigning a worktree")
        return head

    async def _branchable(self, git: _Git, folder: ProjectFolder) -> str:
        """The folder's path inside its repository, once it is known that a branch can be cut there."""
        where = folder.path
        if folder.readonly:
            raise WorktreeRefused(f"{where} is read-only, so no worktree can be made in it")
        try:
            top = (await git.run(["rev-parse", "--show-toplevel"], cwd=where)).strip()
            prefix = (await git.run(["rev-parse", "--show-prefix"], cwd=where)).strip()
        except GitError:
            raise WorktreeRefused(f"{where} is not a git repository, so no worktree can be made in it") from None
        if not top:
            raise WorktreeRefused(f"{where} is not a git working tree, so no worktree can be made in it")
        try:
            await git.run(["rev-parse", "--verify", "--quiet", "HEAD^{commit}"], cwd=where)
        except GitError:
            raise WorktreeRefused(f"{where} has no commit yet, so there is nothing to branch a worktree from") from None
        return prefix

    async def prepare(self, folder: ProjectFolder, staff: str, task_id: str, task_title: str, *, expected_head: str | None = None) -> Worktree:
        """The staff member's worktree in ``folder``, on the task's branch, ready to work in.

        Reuses ``<folder>/.agents/worktrees/<staff-slug>`` when it is registered and clean and switches it
        to the task's branch (made from the folder's current branch unless it exists already); creates it
        otherwise. A failed creation is retried once after ``git worktree prune``, which clears a worktree
        whose directory was deleted behind git's back. ``staff`` is the member's name or slug.
        """
        git = self._git(folder.env)
        where = folder.path
        prefix = await self._branchable(git, folder)
        slug_ = staff_slug(staff)
        branch = branch_name(slug_, task_id, task_title)
        path = where / WORKTREES_DIR / slug_
        async with await self._lock(git, where):
            # Nothing in the repository is written until the source is still the one assigned and
            # clean. Pin the commit for branch creation so a later branch move cannot change its base.
            head = await self._source_head(git, where, expected=expected_head)
            await git.ensure_excluded(where)
            await self._source_head(git, where, expected=head)
            try:
                base = (await git.run(["symbolic-ref", "--quiet", "--short", "HEAD"], cwd=where)).strip()
            except GitError:
                base = (await git.run(["rev-parse", "HEAD"], cwd=where)).strip()
            try:
                created = await self._place(git, where, path, branch, head)
            except GitError as first:
                logger.info("worktree for %s in %s failed once, pruning and retrying: %s", slug_, where, first)
                try:
                    await git.run(["worktree", "prune"], cwd=where)
                    await self._source_head(git, where, expected=head)
                    created = await self._place(git, where, path, branch, head)
                except GitError as exc:
                    raise WorktreeError(f"could not prepare the worktree of {slug_} in {where}: {exc}") from exc
            await self._identity(git, path)
            if created:
                await self._include(git, where, path)
        return Worktree(path=path, branch=branch, base_ref=base, folder=where, env=folder.env, subdir=prefix.rstrip("/"), created=created)

    async def _include(self, git: _Git, folder: Path, path: Path) -> None:
        """Copy what ``.worktreeinclude`` names into a worktree just made. A copy that fails is logged and
        the worktree used as it is: the member can still work, and its setup command or the operator
        can supply the file. A host folder is skipped, since the bridge runs git and writes no file."""
        if not isinstance(git, LocalGit):
            return
        try:
            top = Path((await git.run(["rev-parse", "--show-toplevel"], cwd=folder)).strip())
            await copy_included(top, path)
        except (GitError, OSError) as exc:
            logger.warning("the files named in %s were not copied into %s: %s", WORKTREE_INCLUDE, path, exc)

    async def _place(self, git: _Git, folder: Path, path: Path, branch: str, base: str) -> bool:
        """Put the worktree at ``path`` on ``branch``; whether it had to be made."""
        entry = (await self._registered(git, folder)).get(git.same_path(str(path)))
        if entry is not None and "prunable" not in entry:
            if await self._is_dirty(git, path):
                raise WorktreeRefused(f"the worktree {path} has uncommitted changes; commit or pause the previous task first")
            if entry.get("branch") == f"refs/heads/{branch}":
                return False
            if await self._branch_exists(git, folder, branch):
                await git.run(["switch", branch], cwd=path)
            else:
                await git.run(["switch", "-c", branch, base], cwd=path)
            return False
        if await self._branch_exists(git, folder, branch):
            await git.run(["worktree", "add", str(path), branch], cwd=folder)
        else:
            await git.run(["worktree", "add", "-b", branch, str(path), base], cwd=folder)
        return True

    async def run_setup(self, worktree: Worktree, command: str, *, timeout: float = SETUP_TIMEOUT) -> SetupResult:
        """Run a project's setup command in the worktree's working folder, in the worktree's own
        environment: locally as a process group of this host, otherwise through the host bridge.

        A login shell, so the tools the operator installed under their home (``uv``, ``npm`` from a
        version manager) are on the path as they are in their own terminal. A failure is a result,
        not an exception; only a bridge that cannot be reached raises.
        """
        return await self.run_in(worktree.env, ["bash", "-lc", command], cwd=worktree.cwd, timeout=timeout)

    async def run_in(self, env: str, argv: list[str], *, cwd: Path, timeout: float,
                     env_vars: dict[str, str] | None = None, stdin: bytes | None = None) -> SetupResult:
        """Run ``argv`` in a folder of ``env``: locally as a process group of this host, otherwise
        through the host bridge. A failure is a result; only a bridge that cannot be reached raises.
        ``stdin`` is for the bridge, which cannot write files itself; a local caller writes them."""
        variables = {**_QUIET, **(env_vars or {})}
        if env == self.local_env:
            if stdin is not None:
                raise ValueError("a local command is given its input as files, not on stdin")
            return await _run_local(argv, cwd=cwd, timeout=timeout, env_vars=variables)
        if self.host is None:
            raise WorktreeUnavailable("host folders need the host terminal bridge")
        try:
            extra = {"stdin": stdin} if stdin is not None else {}
            result = await self.host.exec_run(env, argv, cwd=str(cwd), env_vars=variables, timeout=timeout, **extra)
        except OSError as exc:
            raise WorktreeUnavailable(f"the host terminal bridge did not answer: {exc}") from exc
        output = _text(getattr(result, "stdout", "")) + _text(getattr(result, "stderr", ""))
        tail = mask_credentials(output[-SETUP_TAIL_CHARS:])
        if getattr(result, "timed_out", False):
            return SetupResult(False, None, tail)
        code = int(getattr(result, "exit_code", 1))
        return SetupResult(code == 0, code, tail)

    async def commit_wip(self, worktree: Worktree, message: str) -> str | None:
        """Commit everything in the worktree on its branch; the new commit's id, or None when clean.

        Hooks are skipped (``--no-verify``): this is the commit a pause makes so that nothing is lost, and
        a lint hook refusing half-done work would leave the pause undone. The work is reviewed before it
        is merged, and hooks run then.
        """
        git = self._git(worktree.env)
        await git.run(["add", "-A"], cwd=worktree.path)
        try:
            await git.run(["diff", "--cached", "--quiet"], cwd=worktree.path)
            return None
        except GitError as exc:
            if exc.returncode != 1:
                raise
        await git.run(["commit", "--no-verify", "--quiet", "-m", message], cwd=worktree.path)
        return (await git.run(["rev-parse", "HEAD"], cwd=worktree.path)).strip()

    async def status(self, worktree: Worktree) -> WorktreeStatus:
        git = self._git(worktree.env)
        dirty = await self._is_dirty(git, worktree.path)
        counts = (await git.run(["rev-list", "--left-right", "--count", f"{worktree.base_ref}...HEAD"], cwd=worktree.path)).split()
        return WorktreeStatus(dirty=dirty, behind=int(counts[0]), ahead=int(counts[1]))

    async def produced(self, folder: ProjectFolder, path: Path, base: str, *, limit: int = 100) -> tuple[list[str], bool]:
        """The files a staff worktree made, as ``(paths relative to it, whether more were left out)``:
        what its branch committed since ``base`` and what is uncommitted or untracked in it now.

        A member handed in two scripts and left the document the operator wanted untracked in its
        worktree; the review packet showed only what was handed in, and nobody could find the
        document. Deleted files and the host's own ``.agents/`` scratch are left out.
        """
        git = self._git(folder.env)
        lists: list[str] = []
        if base:
            try:
                lists.append(await git.run(["diff", "-z", "--name-only", "--no-renames", "--diff-filter=ACMRT", f"{base}...HEAD"], cwd=path))
            except GitError:
                pass
        # NUL-separated, because git otherwise quotes a name outside ASCII ("\320\220кт.docx" for
        # a Russian document), and the quoted name is no path anyone can attach.
        lists.append(await git.run(["diff", "-z", "--name-only", "--no-renames", "--diff-filter=ACMRT", "HEAD"], cwd=path))
        lists.append(await git.run(["ls-files", "-z", "--others", "--exclude-standard"], cwd=path))
        seen: dict[str, None] = {}
        for text in lists:
            for line in text.split("\0"):
                name = line.strip("\n")
                if name and not name.startswith(".agents/"):
                    seen.setdefault(name, None)
        names = list(seen)
        return names[:limit], len(names) > limit

    async def merged(self, folder: ProjectFolder, branch: str, into: str = "HEAD") -> bool:
        """Whether every commit of ``branch`` is already in ``into`` (the folder's current branch by default)."""
        git = self._git(folder.env)
        try:
            await git.run(["merge-base", "--is-ancestor", f"refs/heads/{branch}", into], cwd=folder.path)
        except GitError as exc:
            if exc.returncode == 1:
                return False
            raise
        return True

    async def unmerged(self, folder: ProjectFolder) -> list[str]:
        """The ``agent/`` branches whose work is not in the folder's current branch yet."""
        git = self._git(folder.env)
        out = await git.run(["for-each-ref", "--format=%(refname:short)", "--no-merged", "HEAD", f"refs/heads/{BRANCH_PREFIX}"], cwd=folder.path)
        return [line.strip() for line in out.splitlines() if line.strip()]

    async def current_branch(self, folder: ProjectFolder) -> str:
        """The folder's branch, or its commit id when HEAD is detached."""
        git = self._git(folder.env)
        try:
            return (await git.run(["symbolic-ref", "--quiet", "--short", "HEAD"], cwd=folder.path)).strip()
        except GitError:
            return (await git.run(["rev-parse", "HEAD"], cwd=folder.path)).strip()

    async def commit_identity(self, folder: ProjectFolder, branch: str | None = None) -> str:
        """Resolve a commit identity without accepting a mutable branch label as review evidence."""
        git = self._git(folder.env)
        ref = f"refs/heads/{branch}" if branch else "HEAD"
        return (await git.run(["rev-parse", "--verify", f"{ref}^{{commit}}"], cwd=folder.path)).strip()

    async def compare(self, folder: ProjectFolder, branch: str, *, max_commits: int = 50, max_files: int = 100, max_lines: int = 8000, max_chars: int = 200_000) -> BranchComparison:
        """What merging ``branch`` into the folder's current branch would bring, and whether it would conflict.

        Everything is measured against the folder's ``HEAD``, not against the base the branch was cut
        from: the merge brings what the branch has and the folder lacks, and that is what the operator
        is asked to accept. The patch is bounded twice — a lock file or a generated bundle committed by a
        staff member must not become a response of tens of megabytes — first by leaving out the files
        past ``max_files`` or ``max_lines`` changed lines (asking git only for the ones kept), then by
        clipping the text. The conflict check is ``git merge-tree --write-tree``, which computes the
        merge in the object store and never touches the folder or its index.
        """
        git = self._git(folder.env)
        where = folder.path
        ref = f"refs/heads/{branch}"
        current = await self.current_branch(folder)
        clean = not await self._is_dirty(git, where, untracked=False)
        if not await self._branch_exists(git, where, branch):
            return BranchComparison(branch, False, current, False, clean, [], False, [], "", True, None)
        merged = await self.merged(folder, branch)
        log = await git.run(["log", "--no-color", f"--max-count={max_commits + 1}", "--format=%H%x1f%an%x1f%aI%x1f%s", f"HEAD..{ref}"], cwd=where)
        commits = [BranchCommit(*(line.split("\x1f") + ["", "", "", ""])[:4]) for line in log.splitlines() if line.strip()]
        files, patch, complete = await self._bounded_patch(git, where, f"HEAD...{ref}", max_files=max_files, max_lines=max_lines, max_chars=max_chars)
        conflicts: list[str] | None = []
        if not merged and commits:
            try:
                await git.run(["merge-tree", "--write-tree", "--name-only", "--no-messages", "HEAD", ref], cwd=where)
            except GitError as exc:
                # Exit 1 is git's "the merge has conflicts"; its output is the tree and then the names.
                # Anything else is a git that could not answer, and the merge is not called safe.
                conflicts = _conflicted_names(str(exc)) if exc.returncode == 1 else None
        return BranchComparison(branch, True, current, merged, clean, commits[:max_commits], len(commits) > max_commits, files, patch, complete, conflicts)

    async def _bounded_patch(self, git: _Git, where: Path, spec: str, *, max_files: int, max_lines: int, max_chars: int) -> tuple[list[BranchFile], str, bool]:
        """The files ``git diff <spec>`` touches, and its patch cut to the files and characters allowed."""
        numstat = await git.run(["diff", "--no-color", "--no-ext-diff", "--no-textconv", "--numstat", "-z", spec], cwd=where)
        files = [BranchFile(path, added, removed) for added, removed, path in numstat_entries(numstat)]
        kept: list[str] = []
        lines = 0
        for f in files:
            size = (f.added or 0) + (f.removed or 0)
            if len(kept) >= max_files or (kept and lines + size > max_lines):
                break
            kept.append(f.path)
            lines += size
        patch = ""
        if kept:
            patch = await git.run(["diff", "--no-color", "--no-ext-diff", "--no-textconv", spec, "--", *_literal(kept)], cwd=where)
        complete = len(kept) == len(files) and len(patch) <= max_chars
        return files, patch[:max_chars], complete

    async def head(self, worktree: Worktree) -> str:
        """The commit the worktree's branch points at: what a report handed in from it is about."""
        git = self._git(worktree.env)
        return (await git.run(["rev-parse", "--verify", "HEAD^{commit}"], cwd=worktree.path)).strip()

    async def diff_commits(self, folder: ProjectFolder, since: str, until: str, *, max_files: int = 100, max_lines: int = 8000, max_chars: int = 200_000) -> RangeDiff:
        """What changed from commit ``since`` to commit ``until``, both full commit ids.

        A two-dot diff of the trees, not the three-dot one :meth:`compare` makes: after a rework the
        question is what the newer attempt changed, and that is the difference between the two heads
        even when the worker rebased in between. Only commit ids are accepted, so nothing a stored row
        holds can be read by git as an option or a moving branch name."""
        if not (_COMMIT_ID.fullmatch(since) and _COMMIT_ID.fullmatch(until)):
            raise WorktreeRefused("a range diff needs two full commit ids")
        git = self._git(folder.env)
        where = folder.path
        for sha in (since, until):
            try:
                await git.run(["cat-file", "-e", f"{sha}^{{commit}}"], cwd=where)
            except GitError:
                raise WorktreeRefused(f"the commit {sha[:10]} is no longer in {where}") from None
        count = int((await git.run(["rev-list", "--count", f"{since}..{until}"], cwd=where)).strip() or 0)
        files, patch, complete = await self._bounded_patch(git, where, f"{since}..{until}", max_files=max_files, max_lines=max_lines, max_chars=max_chars)
        return RangeDiff(since, until, count, files, patch, complete)

    async def freshness(self, folder: ProjectFolder, branch: str, base: str) -> BaseFreshness | None:
        """How far ``base`` and its tracking ref have moved past the point ``branch`` was cut from.

        Read from the refs the folder already has: nothing is fetched, so the upstream figure is as old
        as the operator's last fetch, and that is said rather than paid for with a network call on every
        card. ``None`` when the base cannot be resolved here (a deleted branch, a detached base that is
        gone) — the card then simply says nothing."""
        git = self._git(folder.env)
        where = folder.path
        base_ref = base if _COMMIT_ID.fullmatch(base) else f"refs/heads/{base}"
        try:
            fork = (await git.run(["merge-base", f"refs/heads/{branch}", base_ref], cwd=where)).strip()
            behind = int((await git.run(["rev-list", "--count", f"{fork}..{base_ref}"], cwd=where)).strip() or 0)
        except GitError:
            return None
        upstream, upstream_behind = "", None
        if not _COMMIT_ID.fullmatch(base):
            # for-each-ref answers an empty line, not an error, for a branch that tracks nothing.
            tracking = (await git.run(["for-each-ref", "--format=%(upstream)", f"refs/heads/{base}"], cwd=where)).strip()
            if tracking:
                upstream = tracking.removeprefix("refs/remotes/")
                try:
                    upstream_behind = int((await git.run(["rev-list", "--count", f"{fork}..{tracking}"], cwd=where)).strip() or 0)
                except GitError:
                    # Configured but never fetched: the ref is named and absent.
                    upstream_behind = None
        return BaseFreshness(fork, base, behind, upstream, upstream_behind)

    async def merge(self, folder: ProjectFolder, branch: str, *, message: str = "",
                    expected_head: str | None = None, expected_branch_tip: str | None = None,
                    before_merge: Callable[[], Awaitable[None]] | None = None) -> str:
        """Merge ``branch`` into the folder's current branch as a merge commit; the merge commit's id.

        Always ``--no-ff``, even when a fast-forward would do: the merge commit is the record that a
        staff task landed, and reverting it takes the whole task back in one step. A folder with
        uncommitted changes to tracked files is refused before anything runs; a merge that stops on a
        conflict (or on the operator's own ``pre-merge-commit`` hook) is aborted, so the folder is left
        exactly as it was, and refused with git's account.

        The merge commit is the operator's commit in the operator's repository, so it carries their
        identity; only a repository with none at all (a fresh container) gets the agent's, because git
        would otherwise refuse the merge with "tell me who you are". When the branch tip is pinned,
        Git merges that exact commit even if the branch name moves after the final check.
        """
        if folder.readonly:
            raise WorktreeRefused(f"{folder.path} is read-only; nothing can be merged into it")
        git = self._git(folder.env)
        async with await self._lock(git, folder.path):
            if expected_head is not None:
                actual_head = (await git.run(["rev-parse", "--verify", "HEAD^{commit}"], cwd=folder.path)).strip()
                if actual_head != expected_head:
                    raise WorktreeRefused("the folder HEAD changed after review")
            if expected_branch_tip is not None:
                actual_tip = (await git.run(["rev-parse", "--verify", f"refs/heads/{branch}^{{commit}}"], cwd=folder.path)).strip()
                if actual_tip != expected_branch_tip:
                    raise WorktreeRefused("the staff branch changed after review")
            if await self._is_dirty(git, folder.path, untracked=False):
                raise WorktreeRefused(f"{folder.path} has uncommitted changes; commit or stash them before merging {branch}")
            identity: dict[str, str] = {}
            try:
                await git.run(["var", "GIT_COMMITTER_IDENT"], cwd=folder.path)
            except GitError:
                identity = {"GIT_AUTHOR_NAME": IDENTITY[0], "GIT_AUTHOR_EMAIL": IDENTITY[1], "GIT_COMMITTER_NAME": IDENTITY[0], "GIT_COMMITTER_EMAIL": IDENTITY[1]}
            if before_merge is not None:
                # The reviewed source can change while the effect reads and stages it. Check it
                # after the Git preflight, at the last host-controlled point before the merge.
                await before_merge()
                if expected_head is not None:
                    actual_head = (await git.run(["rev-parse", "--verify", "HEAD^{commit}"], cwd=folder.path)).strip()
                    if actual_head != expected_head:
                        raise WorktreeRefused("the folder HEAD changed after review")
                if expected_branch_tip is not None:
                    actual_tip = (await git.run(["rev-parse", "--verify", f"refs/heads/{branch}^{{commit}}"], cwd=folder.path)).strip()
                    if actual_tip != expected_branch_tip:
                        raise WorktreeRefused("the staff branch changed after review")
            # A branch name can move after the check; Git must merge the reviewed object itself.
            args = ["merge", "--no-ff", "--no-edit"] + (["-m", message] if message else []) + [expected_branch_tip or branch]
            try:
                await git.run(args, cwd=folder.path, env=identity)
            except GitError as exc:
                try:
                    await git.run(["merge", "--abort"], cwd=folder.path)
                except GitError:
                    pass  # nothing to abort: the merge refused before it started
                raise WorktreeRefused(f"merging {branch} into {folder.path} did not go through and was undone: {exc}") from exc
            return (await git.run(["rev-parse", "HEAD"], cwd=folder.path)).strip()

    async def delete_branch(self, folder: ProjectFolder, branch: str) -> bool:
        """Delete a merged branch with ``-d``; False when git keeps it (unmerged, or checked out in a worktree)."""
        git = self._git(folder.env)
        async with await self._lock(git, folder.path):
            try:
                await git.run(["branch", "-d", branch], cwd=folder.path)
            except GitError:
                return False
            return True

    async def park_branch(self, folder: ProjectFolder, branch: str, ref: str) -> bool:
        """Keep ``branch``'s commits under ``ref`` and delete the branch; whether there was one.

        For work set aside on purpose, such as an exploration's attempt that was not kept: the branch
        list no longer shows it, and ``git log <ref>`` still finds every commit it had."""
        if not ref.startswith("refs/") or ref.startswith("refs/heads/"):
            raise WorktreeRefused(f"{ref} is not a place to park a branch")
        git = self._git(folder.env)
        async with await self._lock(git, folder.path):
            if not await self._branch_exists(git, folder.path, branch):
                return False
            tip = (await git.run(["rev-parse", f"refs/heads/{branch}"], cwd=folder.path)).strip()
            await git.run(["update-ref", ref, tip], cwd=folder.path)
            await git.run(["branch", "-D", branch], cwd=folder.path)
            return True

    async def remove(self, worktree: Worktree, *, delete_branch_if_merged: bool) -> bool:
        """Remove the worktree; with ``delete_branch_if_merged``, also its branch once the folder's current
        branch has all of it. Returns whether the branch was deleted.

        An unmerged branch is always kept — it is the only copy of the work — and a dirty worktree is
        refused rather than forced. A worktree whose directory is already gone is pruned.
        """
        git = self._git(worktree.env)
        folder = worktree.folder
        async with await self._lock(git, folder):
            entry = (await self._registered(git, folder)).get(git.same_path(str(worktree.path)))
            if entry is not None and "prunable" not in entry:
                if await self._is_dirty(git, worktree.path):
                    raise WorktreeRefused(f"the worktree {worktree.path} has uncommitted changes; commit them before it is removed")
                await git.run(["worktree", "remove", str(worktree.path)], cwd=folder)
            else:
                await git.run(["worktree", "prune"], cwd=folder)
            if not delete_branch_if_merged or not await self._branch_exists(git, folder, worktree.branch):
                return False
            try:
                await git.run(["merge-base", "--is-ancestor", f"refs/heads/{worktree.branch}", "HEAD"], cwd=folder)
            except GitError as exc:
                if exc.returncode == 1:
                    return False
                raise
            await git.run(["branch", "-d", worktree.branch], cwd=folder)
            return True

    async def inventory(self, folder: ProjectFolder) -> list[WorktreeEntry]:
        """The staff worktrees git has registered under ``<folder>/.agents/worktrees``, read only.

        Asked of git rather than read from the directory, so a worktree whose directory was deleted
        by hand still shows (as prunable) and a stray directory git never made does not. A folder
        that is not a git repository has none and answers an empty list.
        """
        git = self._git(folder.env)
        try:
            registered = await self._registered(git, folder.path)
        except GitError:
            return []
        root = git.same_path(str(folder.path / WORKTREES_DIR))
        found: list[WorktreeEntry] = []
        for where, fields in sorted(registered.items()):
            if not where.startswith(root + "/"):
                continue
            path = Path(fields["worktree"])
            branch = fields.get("branch", "").removeprefix("refs/heads/")
            if "prunable" in fields:
                found.append(WorktreeEntry(path, branch, 0, "", False, None, True))
                continue
            changes = len([line for line in (await git.run(["status", "--porcelain"], cwd=path)).splitlines() if line.strip()])
            try:
                last = (await git.run(["log", "-1", "--format=%cI", "HEAD"], cwd=path)).strip()
            except GitError:
                last = ""
            merged = bool(branch) and await self.merged(folder, branch)
            # A folder of the other environment is measured there or not at all: this process's
            # disk at that path is a different directory, and the bridge runs git, not du.
            size = await _disk_usage(path) if folder.env == self.local_env else None
            found.append(WorktreeEntry(path, branch, changes, last, merged, size, False))
        return found

    async def remove_listed(self, folder: ProjectFolder, path: Path, *, delete_branch: bool) -> bool:
        """Remove one worktree of :meth:`inventory` and, with ``delete_branch``, its branch once merged.

        The path must be one git lists under the folder's worktree directory, so a request naming any
        other directory, the folder itself among them, is refused before git is asked to remove
        anything. Whether the branch was deleted is returned; an unmerged one is always kept.
        """
        if folder.readonly:
            raise WorktreeRefused(f"{folder.path} is read-only, so nothing in it is removed from here")
        git = self._git(folder.env)
        entry = next((e for e in await self.inventory(folder) if git.same_path(str(e.path)) == git.same_path(str(path))), None)
        if entry is None:
            raise WorktreeRefused(f"{path} is not a staff worktree of {folder.path}")
        if entry.changes:
            raise WorktreeRefused(f"the worktree {path} has uncommitted changes; commit them before it is removed")
        worktree = Worktree(path=entry.path, branch=entry.branch, base_ref="HEAD", folder=folder.path, env=folder.env)
        return await self.remove(worktree, delete_branch_if_merged=delete_branch and bool(entry.branch))
