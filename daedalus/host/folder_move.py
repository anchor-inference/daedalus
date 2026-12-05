"""Moving a project folder — a chat's or a project's — between the container and the host.

In a Docker installation a folder lives either in the agent's container (under the workspaces root,
made by the installation) or on the operator's machine, which the container reaches only through the
host terminal daemon. Moving one is a copy, a check and a switch, in that order, so the original is
never touched until its copy has been verified and the database points at the copy:

1. Refuse while anything works in the folder: a run in flight or being prepared, a background job, a
   terminal or a service whose directory is in it, a live staff session, another project that has
   the same folder. Then hold new runs off it until the move is over.
2. Copy the whole tree as one tar stream — directories, files with their permission bits and times,
   links that stay inside the folder, ``.git`` like anything else. Container to host, this process
   reads the folder and the daemon unpacks it (``fs.unpack_*``) into a new or empty folder inside the
   host's home; host to container, the daemon packs it (``fs.pack_*``) and this process unpacks it
   under the workspaces root, where a new container folder would be made.
3. Verify: the files, folders, links and bytes counted on disk at the destination are the ones sent,
   and the SHA-256 of the stream is the same at both ends.
4. Switch the folder's row (path and environment) and what names the old path, in one transaction
   (:meth:`ProjectStore.relocate_folder`), and repair git's links to worktrees that moved with it.
5. Only then remove the original: always from the container, since a copy left there would be a
   second, silently diverging folder; from the host only when the operator asked for it, because a
   folder on their machine is often a repository they work in by hand, and keeping it costs nothing
   but disk. The daemon removes it only if it is still exactly what it sent.

A move that fails or is cancelled before the switch leaves the original untouched and removes the
partial copy (the daemon removes its half; a host that stops answering cleans up after its idle
time). Once the switch has begun, the move is finished rather than cancelled.

A move outlives this process in the ``folder_moves`` table. A deliberate stop (a deploy) interrupts
the moves still copying and removes their partial copies while the daemon still answers; a move that
was finishing is let finish first. A start after a stop that could not do that (a crash, a kill)
marks every move left running as interrupted, removes a container partial at once and a host partial
through its transfer, by id, once the daemon answers — or finds, for a move that was switching, that
the switch had committed and completes its last steps. An interrupted move is started again rather
than resumed: the stream is one tar archive whose digest covers every byte, and carrying on from the
middle would need both ends to rebuild the exact stream up to that byte — a scan of a folder the
operator may have changed since, against a daemon that cleans the partial up within a minute of
losing its connection. Starting again costs the copy, which is what a restart already cost.

What a move does not carry, it says, and the plan says it before the move starts: links that point
out of the folder, sockets and devices (and, from the host, files the daemon never reads, such as
keys). A link out of the folder is not carried even as a link: its target is a path on the other
side — a container's ``/usr/local/bin/python3.12`` under a tool cache's virtual environment, say —
which on the operator's machine names nothing, or worse, something else, and an agent later
writing through it would write wherever it points. Such links are almost always a cache's or an
environment's, rebuilt by the tool that made them. Snapshots taken in the old place belong to
that place's path and are not carried; the session's history from then on is snapshotted in the new
one. Natively there is no container, and nothing here is offered.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import posixpath
import queue
import secrets
import shutil
import stat
import tarfile
import threading
import time
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import TYPE_CHECKING, Any, BinaryIO

from daedalus.host.filesystem import open_file
from daedalus.host.gitrun import run_git
from daedalus.slugs import page_slug_from
from daedalus.stores.projects import Project, ProjectError, ProjectFolder, folder_name, normalise_root
from daedalus.terminals.bridge import HostDaemonOutdated

if TYPE_CHECKING:
    from daedalus.host.session_runner import SessionManager
    from daedalus.terminals.bridge import HostBridge

logger = logging.getLogger(__name__)

SEND_CHUNK = 448 << 10
"""What one ``fs.unpack_write`` carries: under the daemon's 512 KiB, base64 and all in one frame."""
READ_CHUNK = 640 << 10
"""What one ``fs.pack_read`` asks for: one reply's worth."""
MAX_ENTRIES = 2_000_000
MAX_BYTES = 64 << 30
"""A folder moved whole is a project, not a disk; the daemon holds the same bounds."""
SKIPPED_SHOWN = 50
QUEUE_CHUNKS = 8
"""Chunks buffered between the thread that reads or writes the tree and the calls to the daemon."""
HOST_PROJECTS = ("Daedalus", "projects")
"""Where on the operator's machine a folder moved out of the container goes unless they choose another
place: ``~/Daedalus/projects/<name>``. The native app keeps the folders it makes in its data folder,
where the operator never has to look; a folder moved to the machine is moved there to be worked on
by hand, so it goes where it can be found, under one folder of its own that holds nothing else."""
KEPT_JOBS = 20
KEPT_ROWS = 200
"""The moves the table remembers; older finished ones are pruned as new ones start."""
GIT_TIMEOUT = 60.0
SHUTDOWN_SECONDS = 10.0
"""How long a stop waits for its moves: an abort of a partial copy is one call, and a move that was
switching finishes in seconds; past this the start after the stop takes over. Short, because the
supervisor gives the whole stop 25 seconds and the runs still have to be drained after it."""
LEFTOVER_WAIT = 600.0
LEFTOVER_POLL = 3.0
"""After a start, how long the partial copies of interrupted moves are tried for while the host
daemon does not answer yet, and how often."""


class MoveRefused(ValueError):
    """A move cannot start (or cannot switch): the words say why and what to do."""


class MoveFailed(RuntimeError):
    """The copy did not arrive whole; the original is untouched and the partial copy removed."""


class _Stopped(Exception):
    """The other end of a stream gave up; the thread on this end stops."""


# -- the tree -------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Entry:
    rel: str
    kind: str  # "dir", "file", "symlink"
    size: int = 0
    mode: int = 0
    mtime: int = 0
    link: str = ""


@dataclass(frozen=True, slots=True)
class Counts:
    files: int = 0
    dirs: int = 0
    symlinks: int = 0
    bytes: int = 0

    @classmethod
    def of(cls, raw: dict[str, Any]) -> Counts:
        return cls(int(raw.get("files") or 0), int(raw.get("dirs") or 0), int(raw.get("symlinks") or 0), int(raw.get("bytes") or 0))

    def view(self) -> dict[str, int]:
        return {"files": self.files, "dirs": self.dirs, "symlinks": self.symlinks, "bytes": self.bytes}


@dataclass(slots=True)
class Scan:
    entries: list[Entry] = field(default_factory=list)
    skipped: list[dict[str, str]] = field(default_factory=list)
    skipped_count: int = 0
    counts: Counts = field(default_factory=Counts)


def link_escapes(rel: str, target: str) -> bool:
    """Whether a link at ``rel`` (inside the folder) pointing at ``target`` leads out of it: the
    daemon's rule, so a link this side sends is one the other side takes."""
    if not target or "\0" in target or target.startswith("/") or PureWindowsPath(target).drive or target.startswith("\\"):
        return True
    joined = posixpath.normpath(posixpath.join(posixpath.dirname(rel), target))
    return joined == ".." or joined.startswith("../")


def entry_name(name: str) -> str:
    """One name of a stream, checked as the daemon checks it: relative, no ``..`` anywhere; "" is the folder itself."""
    if len(name) > 4096 or "\0" in name:
        raise MoveFailed("an entry name in the stream is too long or holds a NUL")
    trimmed = name.removeprefix("./").rstrip("/")
    if trimmed in ("", "."):
        return ""
    if trimmed.startswith("/"):
        raise MoveFailed(f"the stream holds an absolute name {name!r}")
    if ".." in trimmed.split("/"):
        raise MoveFailed(f"the stream holds a name that climbs out of the folder: {name!r}")
    return posixpath.normpath(trimmed)


def scan_tree(root: Path) -> Scan:
    """Every entry under ``root`` in a stable order, links not followed; what cannot be moved is
    counted and named instead."""
    scan = Scan()
    files = dirs = links = total = 0

    def skip(rel: str, reason: str) -> None:
        scan.skipped_count += 1
        if len(scan.skipped) < SKIPPED_SHOWN:
            scan.skipped.append({"path": rel, "reason": reason})

    pending = [""]
    while pending:
        here = pending.pop()
        directory = root / here if here else root
        with os.scandir(directory) as found:
            names = sorted(found, key=lambda item: item.name)
        below: list[str] = []
        for item in names:
            rel = f"{here}/{item.name}" if here else item.name
            info = item.stat(follow_symlinks=False)
            mode = stat.S_IMODE(info.st_mode)
            if stat.S_ISDIR(info.st_mode):
                scan.entries.append(Entry(rel, "dir", mode=mode, mtime=int(info.st_mtime)))
                dirs += 1
                below.append(rel)
            elif stat.S_ISREG(info.st_mode):
                scan.entries.append(Entry(rel, "file", size=info.st_size, mode=mode, mtime=int(info.st_mtime)))
                files += 1
                total += info.st_size
            elif stat.S_ISLNK(info.st_mode):
                target = os.readlink(item.path)
                if link_escapes(rel, target):
                    skip(rel, "link outside the folder")
                    continue
                scan.entries.append(Entry(rel, "symlink", mode=mode, mtime=int(info.st_mtime), link=target))
                links += 1
            else:
                skip(rel, "special file")
                continue
            if len(scan.entries) > MAX_ENTRIES or total > MAX_BYTES:
                raise MoveRefused(f"the folder holds more than {MAX_ENTRIES} entries or {MAX_BYTES >> 30} GiB; a folder that large is moved by hand")
        # Depth first, in name order: the stream lists a folder right after its parent's entries.
        pending.extend(reversed(below))
    scan.counts = Counts(files, dirs, links, total)
    return scan


def count_tree(root: Path) -> Counts:
    """What a folder holds on disk, links not followed: the check of a copy."""
    files = dirs = links = total = 0
    for here, subdirs, names in os.walk(root, followlinks=False):
        for name in subdirs:
            if os.path.islink(os.path.join(here, name)):
                links += 1
            else:
                dirs += 1
        for name in names:
            info = os.lstat(os.path.join(here, name))
            if stat.S_ISLNK(info.st_mode):
                links += 1
            elif stat.S_ISREG(info.st_mode):
                files += 1
                total += info.st_size
    return Counts(files, dirs, links, total)


class _Progress:
    """The bytes of files carried so far, written by the thread on the tree's side."""

    def __init__(self) -> None:
        self.bytes = 0


def _put(chunks: queue.Queue[Any], item: Any, stop: threading.Event) -> None:
    while True:
        if stop.is_set():
            raise _Stopped
        try:
            chunks.put(item, timeout=0.25)
            return
        except queue.Full:
            continue


def _get(chunks: queue.Queue[Any], stop: threading.Event) -> Any:
    while True:
        if stop.is_set():
            raise _Stopped
        try:
            return chunks.get(timeout=0.25)
        except queue.Empty:
            continue


class _ChunkSink:
    """A file object for ``tarfile`` that hands what is written to a queue in chunks."""

    def __init__(self, chunks: queue.Queue[Any], stop: threading.Event) -> None:
        self.chunks = chunks
        self.stop = stop
        self.buffer = bytearray()

    def write(self, data: bytes) -> int:
        self.buffer += data
        while len(self.buffer) >= SEND_CHUNK:
            _put(self.chunks, bytes(self.buffer[:SEND_CHUNK]), self.stop)
            del self.buffer[:SEND_CHUNK]
        return len(data)

    def flush(self) -> None:
        if self.buffer:
            _put(self.chunks, bytes(self.buffer), self.stop)
            self.buffer.clear()


class _ChunkSource:
    """A file object for ``tarfile`` that reads what the daemon sent from a queue."""

    def __init__(self, chunks: queue.Queue[Any], stop: threading.Event) -> None:
        self.chunks = chunks
        self.stop = stop
        self.buffer = bytearray()
        self.ended = False

    def read(self, size: int = -1) -> bytes:
        while not self.ended and (size < 0 or len(self.buffer) < size):
            item = _get(self.chunks, self.stop)
            if item is None:
                self.ended = True
            elif isinstance(item, BaseException):
                raise item
            else:
                self.buffer += item
        if size < 0:
            size = len(self.buffer)
        out = bytes(self.buffer[:size])
        del self.buffer[:size]
        return out


def write_tar(root: Path, scan: Scan, sink: _ChunkSink, progress: _Progress) -> None:
    """The stream of a scanned folder. Each file is opened without following a link and must still
    be a regular file of at least its scanned size: one that shrank or was swapped changed under the
    move, and the stream fails rather than carry something else."""
    with tarfile.open(fileobj=sink, mode="w|", format=tarfile.PAX_FORMAT) as tar:  # type: ignore[call-overload]
        for entry in scan.entries:
            info = tarfile.TarInfo(entry.rel)
            info.mode, info.mtime, info.uid, info.gid, info.uname, info.gname = entry.mode, entry.mtime, 0, 0, "", ""
            if entry.kind == "dir":
                info.type = tarfile.DIRTYPE
                tar.addfile(info)
            elif entry.kind == "symlink":
                info.type, info.linkname = tarfile.SYMTYPE, entry.link
                tar.addfile(info)
            else:
                info.type, info.size = tarfile.REGTYPE, entry.size
                try:
                    fd = open_file(root / entry.rel, os.O_RDONLY, nofollow=True, nonblock=True)
                except OSError as exc:
                    raise MoveFailed(f"{entry.rel} changed during the move: {exc.strerror}") from None
                with os.fdopen(fd, "rb") as handle:
                    now = os.fstat(handle.fileno())
                    if not stat.S_ISREG(now.st_mode) or now.st_size < entry.size:
                        raise MoveFailed(f"{entry.rel} changed during the move")
                    try:
                        tar.addfile(info, handle)
                    except OSError as exc:
                        raise MoveFailed(f"{entry.rel} could not be read: {exc}") from None
                progress.bytes += entry.size
    sink.flush()


def extract_tar(source: BinaryIO | _ChunkSource, dest: Path, *, total_bytes: int, entries: int, progress: _Progress) -> Counts:
    """Unpack a stream into ``dest``, an empty folder this move made, by the daemon's rules: names
    relative and without ``..``, links only inside the folder, nothing written through a link the
    stream made, directories, files and links only, and never more than was declared."""
    links: set[str] = set()
    modes: list[tuple[Path, int]] = []
    written = 0
    seen = 0
    with tarfile.open(fileobj=source, mode="r|") as tar:  # type: ignore[call-overload]
        for member in tar:
            seen += 1
            if seen > entries:
                raise MoveFailed(f"the stream holds more than the {entries} entries it announced")
            rel = entry_name(member.name)
            if not rel:
                if not member.isdir():
                    raise MoveFailed("the folder itself can only be a directory entry")
                continue
            parent = posixpath.dirname(rel)
            while parent:
                if parent in links:
                    raise MoveFailed(f"{rel} would be written through the link {parent}")
                parent = posixpath.dirname(parent)
            if rel in links:
                raise MoveFailed(f"{rel} is in the stream twice")
            full = dest / rel
            mode = stat.S_IMODE(member.mode)
            if member.isdir():
                full.mkdir(parents=True, exist_ok=True)
                if not stat.S_ISDIR(os.lstat(full).st_mode):
                    raise MoveFailed(f"{rel} is not a directory")
                modes.append((full, mode | 0o700))
            elif member.isreg():
                if member.size < 0 or written + member.size > total_bytes:
                    raise MoveFailed(f"the stream carries more than the {total_bytes} bytes it announced")
                full.parent.mkdir(parents=True, exist_ok=True)
                fd = open_file(full, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, nofollow=True)
                with os.fdopen(fd, "wb") as out:
                    data = tar.extractfile(member)
                    copied = 0
                    while data is not None and (block := data.read(1 << 20)):
                        out.write(block)
                        copied += len(block)
                        progress.bytes += len(block)
                    if copied != member.size:
                        raise MoveFailed(f"{rel} is shorter than the stream said")
                    os.fchmod(out.fileno(), mode | 0o600)
                written += member.size
                os.utime(full, (member.mtime, member.mtime), follow_symlinks=False)
            elif member.issym():
                if link_escapes(rel, member.linkname):
                    raise MoveFailed(f"the link {rel} points out of the folder ({member.linkname})")
                full.parent.mkdir(parents=True, exist_ok=True)
                os.symlink(member.linkname, full)
                links.add(rel)
            else:
                raise MoveFailed(f"{rel} is an entry of a kind a folder is not moved with")
    for path, mode in reversed(modes):
        with contextlib.suppress(OSError):
            os.chmod(path, mode)
    return count_tree(dest)


def worktree_links(root: Path) -> list[str]:
    """Where the linked worktrees of a repository at ``root`` are, as git recorded them: the paths
    ``git worktree repair`` is given after the repository and they have moved together."""
    out: list[str] = []
    base = root / ".git" / "worktrees"
    with contextlib.suppress(OSError):
        for item in sorted(base.iterdir()):
            with contextlib.suppress(OSError):
                gitdir = (item / "gitdir").read_text(encoding="utf-8").strip()
                if gitdir:
                    out.append(str(Path(gitdir).parent))
    return out


def rebase(path: str, old: str, new: str) -> str | None:
    """``path`` moved from under ``old`` to under ``new``, or ``None`` when it was not under ``old``."""
    normal = posixpath.normpath(path)
    if normal == old:
        return new
    if normal.startswith(old.rstrip("/") + "/"):
        return new.rstrip("/") + normal[len(old.rstrip("/")):]
    return None


# -- the jobs -------------------------------------------------------------------------------------

TO_HOST = "to_host"
TO_CONTAINER = "to_container"
CANCELLABLE = ("preparing", "copying", "verifying")
ENDED = ("done", "failed", "cancelled", "interrupted")
FINISHING = ("switching", "cleaning")
INTERRUPTED = "Daedalus restarted during the move; the folder is where it was"


@dataclass(slots=True)
class MoveJob:
    id: str
    project_id: str
    folder_id: str
    direction: str
    source: str
    destination: str
    remove_original: bool
    state: str = "preparing"
    """preparing → copying → verifying → switching → cleaning → done; or failed, cancelled, or
    interrupted (this process stopped in the middle)."""
    total_bytes: int = 0
    done_bytes: int = 0
    total_files: int = 0
    error: str = ""
    notes: list[str] = field(default_factory=list)
    skipped: list[dict[str, str]] = field(default_factory=list)
    skipped_count: int = 0
    original_removed: bool = False
    started_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    transfer: str = ""
    """The daemon's transfer of this move, kept after the move ends while a host copy it wrote may
    still be there: by this id, and only by it, the daemon removes a folder it made."""
    leftover: str = ""
    """What the move left at its destination: "" nothing, "pending" a partial copy the daemon still
    has to remove (tried again after a start, and before a move into the same place), "manual" a
    copy the daemon no longer knows, for the operator to delete."""
    unpack_finished: bool = False
    interrupting: bool = False
    switched: bool = False
    task: asyncio.Task[None] | None = None
    progress: _Progress = field(default_factory=_Progress)

    @property
    def active(self) -> bool:
        return self.state not in ENDED

    def view(self) -> dict[str, Any]:
        done = self.total_bytes if self.state == "done" else min(max(self.progress.bytes, self.done_bytes), self.total_bytes)
        return {
            "id": self.id, "project_id": self.project_id, "folder_id": self.folder_id, "direction": self.direction,
            "source": self.source, "destination": self.destination, "remove_original": self.remove_original,
            "state": self.state, "active": self.active, "total_bytes": self.total_bytes, "done_bytes": done,
            "total_files": self.total_files, "error": self.error, "notes": list(self.notes), "skipped": list(self.skipped),
            "skipped_count": self.skipped_count, "original_removed": self.original_removed,
            "started_at": self.started_at, "finished_at": self.finished_at, "leftover": self.leftover,
        }

    def row(self) -> tuple[Any, ...]:
        return (self.id, self.project_id, self.folder_id, self.direction, self.source, self.destination, int(self.remove_original),
                self.state, self.transfer, self.leftover, int(self.unpack_finished), self.total_bytes,
                min(max(self.progress.bytes, self.done_bytes), self.total_bytes) if self.state != "done" else self.total_bytes,
                self.total_files, self.error, json.dumps(self.notes, ensure_ascii=False), json.dumps(self.skipped, ensure_ascii=False),
                self.skipped_count, int(self.original_removed), self.started_at, self.finished_at, time.time())

    @classmethod
    def of(cls, row: Any) -> MoveJob:
        return cls(id=row["id"], project_id=row["project_id"], folder_id=row["folder_id"], direction=row["direction"], source=row["source"],
                   destination=row["destination"], remove_original=bool(row["remove_original"]), state=row["state"], total_bytes=int(row["total_bytes"]),
                   done_bytes=int(row["done_bytes"]), total_files=int(row["total_files"]), error=row["error"], notes=list(json.loads(row["notes"] or "[]")),
                   skipped=list(json.loads(row["skipped"] or "[]")), skipped_count=int(row["skipped_count"]), original_removed=bool(row["original_removed"]),
                   started_at=float(row["started_at"]), finished_at=row["finished_at"], transfer=row["transfer"], leftover=row["leftover"],
                   unpack_finished=bool(row["unpack_finished"]))


COLUMNS = ("id, project_id, folder_id, direction, source, destination, remove_original, state, transfer, leftover, unpack_finished,"
           " total_bytes, done_bytes, total_files, error, notes, skipped, skipped_count, original_removed, started_at, finished_at, updated_at")


class FolderMover:
    """The moves of project folders between the container and the host, one at a time per folder.

    Each move is a row of ``folder_moves`` as well as a task of this process, so a restart in the
    middle of one is noticed and cleaned up (:meth:`recover`, :meth:`clean_leftovers`), a deliberate
    stop removes the partial copies itself (:meth:`shutdown`), and the app still lists the move after
    a reload or a restart.
    """

    def __init__(self, manager: SessionManager, bridge: Callable[[], HostBridge | None], *, workspaces_dir: Path,
                 publish: Callable[[str, dict[str, Any]], Any] | None = None, notify: Callable[[MoveJob], Awaitable[None]] | None = None) -> None:
        self.manager = manager
        self._bridge = bridge
        self.workspaces_dir = workspaces_dir
        self._publish = publish
        self._notify = notify
        self.jobs: dict[str, MoveJob] = {}

    @property
    def projects(self) -> Any:
        return self.manager.projects

    @property
    def db(self) -> Any:
        return self.manager.db

    def bridge(self) -> HostBridge | None:
        return self._bridge()

    # -- the record --------------------------------------------------------------------------------

    async def _save(self, job: MoveJob) -> None:
        """Write the move's row. A move never fails for its record: a database that cannot take the
        row now costs the move its survival of a restart, not its copy."""
        try:
            await self.db.execute(f"INSERT OR REPLACE INTO folder_moves({COLUMNS}) VALUES ({', '.join('?' * len(COLUMNS.split(',')))})", job.row())
        except Exception:  # noqa: BLE001 — see above
            logger.warning("the record of folder move %s could not be written", job.id, exc_info=True)

    async def _state(self, job: MoveJob, state: str) -> None:
        # Set before anything is awaited: cancel() and shutdown() read the state to decide whether a
        # move may still be stopped, and a move switching must not be.
        job.state = state
        await self._save(job)

    async def _prune(self) -> None:
        with contextlib.suppress(Exception):
            await self.db.execute(
                "DELETE FROM folder_moves WHERE id IN (SELECT id FROM folder_moves WHERE state IN ('done', 'failed', 'cancelled', 'interrupted')"
                " AND leftover != 'pending' ORDER BY started_at DESC LIMIT -1 OFFSET ?)", (KEPT_ROWS,))

    async def recover(self) -> list[MoveJob]:
        """At a start: settle the moves the last process left running, and load the recent ones so the
        app lists them. A move that was switching is looked up in the folder's row: committed, its
        remaining steps are completed; not, it is interrupted like a move that was still copying. A
        container partial is removed at once; a host partial is left to :meth:`clean_leftovers`, which
        needs the daemon. Returns the moves interrupted now."""
        try:
            rows = await self.db.fetchall(f"SELECT {COLUMNS} FROM folder_moves WHERE state NOT IN ('done', 'failed', 'cancelled', 'interrupted') OR leftover = 'pending'"
                                          " UNION SELECT * FROM (SELECT {COLUMNS} FROM folder_moves ORDER BY started_at DESC LIMIT ?)".replace("{COLUMNS}", COLUMNS), (KEPT_JOBS,))
        except Exception:  # noqa: BLE001 — a start never fails for the record of moves
            logger.warning("the folder moves could not be read", exc_info=True)
            return []
        interrupted: list[MoveJob] = []
        for row in rows:
            job = MoveJob.of(row)
            self.jobs[job.id] = job
            if not job.active:
                continue
            try:
                if job.state in FINISHING and await self._switched(job):
                    await self._complete_after_restart(job)
                    continue
                await self._interrupt(job)
            except Exception:  # noqa: BLE001 — one move's record must not cost the start the others
                logger.exception("folder move %s could not be settled after the start", job.id)
                continue
            interrupted.append(job)
        return interrupted

    async def _switched(self, job: MoveJob) -> bool:
        """Whether the folder's row points at the move's destination: its switch committed."""
        try:
            _, folder = await self._folder(job.project_id, job.folder_id)
        except KeyError:
            return False
        return str(folder.path) == job.destination and folder.env == ("host" if job.direction == TO_HOST else "container")

    async def _interrupt(self, job: MoveJob) -> None:
        job.state, job.error, job.finished_at = "interrupted", INTERRUPTED, time.time()
        if job.direction == TO_CONTAINER and job.leftover == "pending":
            await self._drop_container_copy(job)
        elif job.direction == TO_HOST and job.transfer and job.leftover != "manual":
            job.leftover = "pending"
        await self._save(job)
        await self._tell(job)

    async def _drop_container_copy(self, job: MoveJob) -> None:
        """Remove the partial copy a move into the container made: a folder directly under the
        workspaces root that this move created (``leftover`` was set only once it had) and that no
        project has taken since."""
        dest = Path(job.destination)
        if dest.parent != self.workspaces_dir or await self.projects.holders(dest):
            job.leftover = ""
            return
        await asyncio.to_thread(shutil.rmtree, dest, True)
        job.leftover = ""

    async def _complete_after_restart(self, job: MoveJob) -> None:
        """A move whose switch committed before the stop: the folder is in its new place, and the steps
        that were left are each safe to repeat — the container original removed, the worktrees
        repaired where this process can reach them."""
        job.notes.append("Daedalus restarted while the move was finishing; its last steps were completed after the start")
        if job.direction == TO_HOST:
            source = Path(job.source)
            if source.exists() and not await self.projects.holders(source):
                if worktree_links(source):
                    job.notes.append(f"the folder has git worktrees; run git worktree repair in {job.destination}")
                await asyncio.to_thread(shutil.rmtree, source, True)
                job.original_removed = not source.exists()
            job.leftover = ""
        else:
            await self._repair_worktrees(job, await asyncio.to_thread(worktree_links, Path(job.destination)), env="container")
            if job.remove_original and not job.original_removed:
                job.notes.append(f"the folder on the host was kept: the restart ended the transfer that could remove it; delete {job.source} by hand if it is not wanted")
            job.leftover = ""
        job.state, job.finished_at = "done", time.time()
        await self._save(job)
        await self._tell(job)

    def leftovers(self) -> list[MoveJob]:
        """The ended moves whose host copy the daemon still has to remove."""
        return [job for job in self.jobs.values() if not job.active and job.direction == TO_HOST and job.leftover == "pending" and job.transfer]

    async def clean_leftovers(self, *, wait: float = LEFTOVER_WAIT, poll: float = LEFTOVER_POLL) -> None:
        """Remove the host copies of interrupted and failed moves through their transfers, once the
        daemon answers: after a start it may not yet, so this waits for it a while. A copy the daemon
        no longer knows was removed by it already — when the connection that drove it closed, or when
        its idle time passed — unless the copy had been finished, which it keeps and never removes."""
        deadline = time.monotonic() + wait
        while self.leftovers():
            bridge = self.bridge()
            if bridge is not None and bridge.available():
                for job in self.leftovers():
                    await self._remove_leftover(bridge, job)
            if not self.leftovers() or time.monotonic() >= deadline:
                return
            await asyncio.sleep(poll)

    async def _remove_leftover(self, bridge: HostBridge, job: MoveJob) -> None:
        try:
            await bridge.unpack_abort(job.transfer, actor="system")
            job.leftover = ""
            job.notes.append(f"the unfinished copy at {job.destination} on the host was removed")
        except FileNotFoundError:
            job.leftover = ""
            if job.unpack_finished and await self._host_has(bridge, job.destination):
                job.leftover = "manual"
                job.notes.append(f"a complete copy was left at {job.destination} on the host; the folder stays where it was, so delete the copy by hand")
        except (ConnectionError, HostDaemonOutdated):
            return
        except OSError as exc:
            job.leftover = "manual"
            job.notes.append(f"the unfinished copy at {job.destination} on the host could not be removed ({exc}); delete it by hand")
        await self._save(job)

    async def _host_has(self, bridge: HostBridge, path: str) -> bool:
        try:
            found = await bridge.stat_folder(path)
        except FileNotFoundError:
            return False
        except Exception:  # noqa: BLE001 — unknown is "it may be there", which only asks the operator to look
            return True
        return bool(found.get("exists"))

    async def shutdown(self, timeout: float = SHUTDOWN_SECONDS) -> None:
        """Before this process stops: interrupt the moves still copying, which removes their partial
        copies while the daemon still answers, and give the ones switching or cleaning up the time to
        finish. What does not end in time is settled by the next start (:meth:`recover`)."""
        running = [job for job in self.jobs.values() if job.active and job.task is not None and not job.task.done()]
        if not running:
            return
        for job in running:
            if job.state in CANCELLABLE:
                job.interrupting = True
                assert job.task is not None
                job.task.cancel()
        _, late = await asyncio.wait([job.task for job in running if job.task is not None], timeout=timeout)
        if late:
            logger.warning("%d folder moves did not end before the stop; the next start settles them", len(late))

    async def _tell(self, job: MoveJob) -> None:
        """The notification of a move that ended, other than one the operator cancelled."""
        if self._notify is None or job.state == "cancelled":
            return
        try:
            async with asyncio.timeout(5):
                await self._notify(job)
        except Exception:  # noqa: BLE001 — the move's card says the same; the notification is a courtesy
            logger.warning("the notification of folder move %s failed", job.id, exc_info=True)

    # -- what may move ---------------------------------------------------------------------------

    async def _folder(self, project_id: str, folder_id: str) -> tuple[Project, ProjectFolder]:
        project = await self.projects.get(project_id)
        folder = project.folder(folder_id) if project is not None else None
        if project is None or folder is None:
            raise KeyError(folder_id)
        return project, folder

    def _direction(self, folder: ProjectFolder) -> tuple[str, str]:
        """``(direction, refusal)``: where this folder would go, or why it cannot move at all."""
        if self.projects.local_env != "container":
            return "", "this installation runs on the host without a container; its folders are on the host already"
        if folder.env == "container":
            if not folder.managed:
                return "", "this folder is mounted into the container from the host; it is on the host already, so add that folder as a host folder instead"
            return TO_HOST, ""
        return TO_CONTAINER, ""

    def running_move(self, folder_id: str) -> MoveJob | None:
        return next((job for job in self.jobs.values() if job.folder_id == folder_id and job.active), None)

    async def blockers(self, project: Project, folder: ProjectFolder) -> list[str]:
        """What works in the folder now, in words the operator can act on; empty when nothing does."""
        out: list[str] = []
        at_work = self.manager.sessions_at_work()
        for session in await self.projects.sessions_in_folder(project.id, folder.id):
            if session["id"] in at_work:
                out.append(f"the chat «{session['title'] or session['id']}» is working; stop it or wait for it to finish")
        old = str(folder.path)
        for row in await self.db.fetchall("SELECT id, title, cwd FROM terminals WHERE status = 'running' AND env = ?", (folder.env,)):
            if rebase(str(row["cwd"] or ""), old, old) is not None:
                out.append(f"the terminal «{row['title'] or row['id']}» is open in it; close it first")
        if folder.env == self.projects.local_env:
            for row in await self.db.fetchall("SELECT session_id, name, cwd FROM services WHERE status = 'running'"):
                if rebase(str(row["cwd"] or ""), old, old) is not None:
                    out.append(f"the service {row['name']} runs in it; stop it first")
        rows = await self.db.fetchall(
            "SELECT s.name, ss.folder_id, ss.worktree_path FROM staff_sessions ss JOIN staff s ON s.id = ss.staff_id WHERE ss.ended_at IS NULL")
        for row in rows:
            worktree = str(row["worktree_path"] or "")
            if row["folder_id"] == folder.id or (worktree and rebase(worktree, old, old) is not None):
                out.append(f"the staff member {row['name']} is at work in it; let it finish or stop it")
        holders = await self.projects.holders(folder.path, besides=project.id)
        if holders:
            out.append(f"the folder also belongs to {', '.join(holders)}; moving it would take it from under them, so remove it there first")
        return list(dict.fromkeys(out))

    def _host_problem(self) -> str:
        bridge = self.bridge()
        if bridge is None:
            return "this installation has no host terminal bridge; bash deploy/setup.sh offers to install it"
        return bridge.transfer_problem()

    def _host_paths(self) -> tuple[type[PurePosixPath] | type[PureWindowsPath], str]:
        bridge = self.bridge()
        info = bridge.daemon_info() if bridge is not None else {}
        flavour: type[PurePosixPath] | type[PureWindowsPath] = PureWindowsPath if info.get("os") == "windows" else PurePosixPath
        return flavour, str(info.get("home") or "")

    def _name_of(self, project: Project, folder: ProjectFolder) -> str:
        """The name a moved folder gets: the project's (or chat's) name as a folder name, else the one it has."""
        for raw in (page_slug_from(project.name), folder.label and page_slug_from(folder.label), folder.path.name):
            if not raw:
                continue
            with contextlib.suppress(ProjectError):
                return folder_name(raw)
        return "project"

    async def _free_host_path(self, base: str, flavour: type[PurePosixPath] | type[PureWindowsPath]) -> str:
        bridge = self.bridge()
        assert bridge is not None
        for index in range(1, 100):
            candidate = base if index == 1 else f"{base}-{index}"
            try:
                found = await bridge.stat_folder(candidate)
            except FileNotFoundError:
                return str(flavour(candidate))
            if not found.get("exists"):
                return str(flavour(candidate))
        return base

    def _free_container_path(self, name: str) -> Path:
        for index in range(1, 1000):
            candidate = self.workspaces_dir / (name if index == 1 else f"{name}-{index}")
            if not candidate.exists() and candidate not in self.manager.moving_folders.values():
                return candidate
        raise MoveRefused("no free folder name under the workspaces root")

    async def plan(self, project_id: str, folder_id: str) -> dict[str, Any]:
        """What the move dialog shows before anything happens: where the folder would go and why it
        cannot go now, if it cannot. ``problem`` is a code the app translates; ``detail`` the words."""
        project, folder = await self._folder(project_id, folder_id)
        direction, refusal = self._direction(folder)
        out: dict[str, Any] = {"project_id": project_id, "folder_id": folder_id, "direction": direction, "source": str(folder.path),
                               "env": folder.env, "destination": "", "destination_editable": direction == TO_HOST,
                               "host_home": "", "problem": "", "detail": "", "blockers": [], "job": None, "leftover": None,
                               "counts": None, "skipped": [], "skipped_count": 0}
        running = self.running_move(folder_id)
        if running is not None:
            out["job"] = running.view()
        if refusal:
            return {**out, "problem": "not_movable", "detail": refusal}
        host_problem = self._host_problem()
        if host_problem:
            bridge = self.bridge()
            outdated = bridge is not None and bridge.available()
            return {**out, "problem": "host_outdated" if outdated else "host_down", "detail": host_problem}
        name = self._name_of(project, folder)
        if direction == TO_HOST:
            flavour, home = self._host_paths()
            out["host_home"] = home
            leftover = self._leftover_of(folder_id)
            if leftover is not None:
                # The place an interrupted move of this folder left its partial copy in: proposed
                # again, since a move into it removes that copy first (see start).
                out["destination"] = leftover.destination
                out["leftover"] = {"job_id": leftover.id, "destination": leftover.destination, "state": leftover.state}
            elif home:
                out["destination"] = await self._free_host_path(str(flavour(home, *HOST_PROJECTS, name)), flavour)
        else:
            out["destination"] = str(self._free_container_path(name))
        out["blockers"] = await self.blockers(project, folder)
        if out["blockers"]:
            out["problem"], out["detail"] = "busy", "; ".join(out["blockers"])
        elif out["job"] is None:
            out.update(await self._preview(folder, direction))
        return out

    async def _preview(self, folder: ProjectFolder, direction: str) -> dict[str, Any]:
        """What the move would carry and what it would leave out, before it starts: the operator reads
        that a tool cache's links will not come along before pressing anything, not on the card of a
        move half done. Container to host this process scans the folder; host to container the daemon
        does, by opening a pack and closing it unread."""
        out: dict[str, Any] = {"counts": None, "skipped": [], "skipped_count": 0}
        try:
            if direction == TO_HOST:
                scan = await asyncio.to_thread(scan_tree, folder.path)
                out.update(counts=scan.counts.view(), skipped=scan.skipped, skipped_count=scan.skipped_count)
            else:
                bridge = self.bridge()
                if bridge is None:
                    return out
                began = await bridge.pack_begin(str(folder.path), actor="system")
                with contextlib.suppress(Exception):
                    await bridge.pack_close(str(began.get("transfer") or ""))
                out.update(counts=Counts.of(began).view(), skipped=list(began.get("skipped") or [])[:SKIPPED_SHOWN], skipped_count=int(began.get("skipped_count") or 0))
        except MoveRefused as exc:
            out.update(problem="not_movable", detail=str(exc))
        except Exception as exc:  # noqa: BLE001 — the preview is a courtesy; the move itself reads the folder again
            logger.info("the preview of moving %s failed: %s", folder.path, exc)
        return out

    def _leftover_of(self, folder_id: str) -> MoveJob | None:
        """The latest ended move of the folder to the host whose partial copy is still to be removed."""
        found = [job for job in self.jobs.values() if job.folder_id == folder_id and job in self.leftovers()]
        return max(found, key=lambda job: job.started_at) if found else None

    # -- starting and stopping ---------------------------------------------------------------------

    async def start(self, project_id: str, folder_id: str, *, destination: str = "", remove_original: bool = False) -> MoveJob:
        """Check everything that can be checked without copying, hold runs off the folder, and start
        the copy in the background. The checks are made again just before the switch."""
        project, folder = await self._folder(project_id, folder_id)
        direction, refusal = self._direction(folder)
        if refusal:
            raise MoveRefused(refusal)
        if self.running_move(folder_id) is not None or folder_id in self.manager.moving_folders:
            raise MoveRefused("this folder is being moved already")
        problem = self._host_problem()
        if problem:
            raise MoveRefused(problem)
        if direction == TO_HOST:
            target = (destination or "").strip()
            if not target:
                plan = await self.plan(project_id, folder_id)
                target = str(plan.get("destination") or "")
            if not target:
                raise MoveRefused("say where on the host the folder should go")
            try:
                dest_path = normalise_root(target)
            except ProjectError as exc:
                raise MoveRefused(str(exc)) from None
            _, home = self._host_paths()
            if home and (dest_path == Path(home) or Path(home) not in dest_path.parents):
                raise MoveRefused(f"a folder is moved to the host only into a new folder inside the home folder ({home})")
        else:
            dest_path = self._free_container_path(self._name_of(project, folder))
        try:
            await self.projects.check_folder(project_id, str(dest_path))
        except ProjectError as exc:
            raise MoveRefused(str(exc)) from None
        if direction == TO_HOST:
            await self._clear_way(folder_id, str(dest_path))
        # Held first and checked second, with nothing awaited between the hold and the check of the
        # sessions: a run that starts after this sees the hold, and one that started before is seen
        # at work here.
        self.manager.moving_folders[folder_id] = dest_path
        try:
            found = await self.blockers(project, folder)
        except BaseException:
            self.manager.moving_folders.pop(folder_id, None)
            raise
        if found:
            self.manager.moving_folders.pop(folder_id, None)
            raise MoveRefused("; ".join(found))
        job = MoveJob(id=secrets.token_hex(8), project_id=project_id, folder_id=folder_id, direction=direction,
                      source=str(folder.path), destination=str(dest_path), remove_original=remove_original if direction == TO_CONTAINER else True)
        self.jobs[job.id] = job
        self._forget_old()
        await self._save(job)
        await self._prune()
        job.task = asyncio.create_task(self._run(job), name=f"folder-move:{job.id}")
        await self._announce(job, "folder_move_started")
        return job

    async def _clear_way(self, folder_id: str, destination: str) -> None:
        """Before a move to the host: remove what an earlier move of the same folder left at the same
        place. Only through that move's transfer, by its id, so the daemon removes only a folder that
        transfer itself made (or emptied one it took empty) — never a folder of the operator's that
        merely has the same name. A copy the daemon no longer knows is left, and the daemon's refusal
        of a folder that is not empty then says so."""
        bridge = self.bridge()
        for job in list(self.leftovers()):
            if job.folder_id != folder_id or posixpath.normpath(job.destination) != posixpath.normpath(destination) or bridge is None:
                continue
            await self._remove_leftover(bridge, job)
            if job.leftover == "pending":
                raise MoveRefused(f"the unfinished copy an earlier move left at {destination} could not be removed yet; try again in a minute or choose another place")

    def cancel(self, job_id: str) -> MoveJob:
        """Stop a move that has not begun its switch; one that has is finished instead."""
        job = self.jobs.get(job_id)
        if job is None:
            raise KeyError(job_id)
        if job.state not in CANCELLABLE:
            raise MoveRefused("the move is past its copy and is being finished; it cannot be cancelled now")
        if job.task is not None:
            job.task.cancel()
        return job

    def get(self, job_id: str) -> MoveJob:
        job = self.jobs.get(job_id)
        if job is None:
            raise KeyError(job_id)
        return job

    def _forget_old(self) -> None:
        finished = [job for job in self.jobs.values() if not job.active and job.leftover != "pending"]
        for job in sorted(finished, key=lambda item: item.finished_at or 0)[:-KEPT_JOBS] if len(finished) > KEPT_JOBS else []:
            self.jobs.pop(job.id, None)

    async def _announce(self, job: MoveJob, change: str = "") -> None:
        """Tell the app a move started or ended, so its lists and the folder rows read again."""
        if self._publish is None:
            return
        change = change or ("folder_moved" if job.state == "done" else f"folder_move_{job.state}")
        with contextlib.suppress(Exception):
            await self._publish("project.changed", {"change": change, "actor": "operator", "project_id": job.project_id, "job_id": job.id, "folder_id": job.folder_id})

    async def _run(self, job: MoveJob) -> None:
        try:
            if job.direction == TO_HOST:
                await self._to_host(job)
            else:
                await self._to_container(job)
            job.state = "done"
        except asyncio.CancelledError:
            if job.interrupting:
                job.state, job.error = "interrupted", INTERRUPTED
            else:
                job.state, job.error = "cancelled", "the move was cancelled; the folder is where it was"
        except (MoveRefused, MoveFailed, HostDaemonOutdated, ProjectError, OSError) as exc:
            job.state, job.error = "failed", str(exc) or exc.__class__.__name__
            logger.warning("folder move %s of %s failed: %s", job.id, job.source, job.error)
        except Exception as exc:  # noqa: BLE001 — a move that breaks says so on its card rather than vanishing
            job.state, job.error = "failed", f"{exc.__class__.__name__}: {exc}"
            logger.exception("folder move %s of %s failed", job.id, job.source)
        finally:
            self.manager.moving_folders.pop(job.folder_id, None)
            job.finished_at = time.time()
            await self._save(job)
            await self._announce(job)
            await self._tell(job)

    async def _switch(self, job: MoveJob, env: str, *, is_git: bool | None) -> None:
        """Check once more that nothing works in the folder, then point everything at the copy. Past
        the folder's row, nothing fails the move: the copy is in use, and taking it away again because
        a session could not be reloaded would leave the database naming a folder that is gone."""
        await self._state(job, "switching")
        project, folder = await self._folder(job.project_id, job.folder_id)
        found = await self.blockers(project, folder)
        if found:
            raise MoveRefused("something started working in the folder during the copy: " + "; ".join(found))
        await self.projects.relocate_folder(job.project_id, job.folder_id, path=Path(job.destination), env=env, is_git=is_git)
        job.switched = True
        try:
            project = await self.projects.get(job.project_id)
            for session in await self.projects.sessions_of(job.project_id):
                await self.manager.refresh_metadata(session["id"])
            await self.manager.reload_project(project, job.project_id)
        except Exception as exc:  # noqa: BLE001 — see above
            logger.exception("after folder move %s the project could not be reloaded", job.id)
            job.notes.append(f"the open chats of the project could not be reloaded ({exc}); reopen them")

    # -- container to host -----------------------------------------------------------------------

    async def _to_host(self, job: MoveJob) -> None:
        bridge = self.bridge()
        if bridge is None:
            raise MoveRefused(self._host_problem())
        source = Path(job.source)
        scan = await asyncio.to_thread(scan_tree, source)
        job.total_bytes, job.total_files = scan.counts.bytes, scan.counts.files
        job.skipped, job.skipped_count = scan.skipped, scan.skipped_count
        worktrees = await asyncio.to_thread(worktree_links, source)
        await self._state(job, "copying")
        began = await bridge.unpack_begin(job.destination, total_bytes=scan.counts.bytes, entries=len(scan.entries))
        # Recorded before the first byte goes: a restart from here on finds the transfer that can
        # remove what was written.
        job.transfer, job.leftover = str(began.get("transfer") or ""), "pending"
        await self._save(job)
        chunks: queue.Queue[Any] = queue.Queue(maxsize=QUEUE_CHUNKS)
        stop = threading.Event()

        def produce() -> None:
            try:
                write_tar(source, scan, _ChunkSink(chunks, stop), job.progress)
                _put(chunks, None, stop)
            except _Stopped:
                return
            except BaseException as exc:  # noqa: BLE001 — handed to the other end, which raises it
                with contextlib.suppress(_Stopped):
                    _put(chunks, exc, stop)

        producer = asyncio.get_running_loop().run_in_executor(None, produce)
        digest = hashlib.sha256()
        try:
            while True:
                item = await asyncio.to_thread(_get, chunks, stop)
                if item is None:
                    break
                if isinstance(item, BaseException):
                    raise item
                digest.update(item)
                await bridge.unpack_write(job.transfer, item)
            await self._state(job, "verifying")
            arrived = await bridge.unpack_finish(job.transfer)
            job.unpack_finished = True
            got = Counts.of(arrived)
            if got != scan.counts or str(arrived.get("sha256") or "") != digest.hexdigest():
                raise MoveFailed(f"the copy on the host does not match the folder: sent {scan.counts.view()}, found {got.view()}")
            await producer
            # Inside the guard: a move stopped while git is asked about the copy still removes it.
            try:
                check = await bridge.check_folder(job.destination)
                is_git: bool | None = check.is_git
            except Exception:  # noqa: BLE001 — git's answer is a convenience; the folder is there
                is_git = None
        except BaseException:
            stop.set()
            await asyncio.gather(producer, return_exceptions=True)
            await self._discard_host_copy(bridge, job)
            raise
        try:
            await self._switch(job, "host", is_git=is_git)
        except BaseException:
            if not job.switched:
                await self._discard_host_copy(bridge, job)
            raise
        job.leftover = ""
        with contextlib.suppress(Exception):
            await bridge.unpack_release(job.transfer)
        await self._state(job, "cleaning")
        await self._repair_worktrees(job, worktrees, env="host")
        try:
            await asyncio.to_thread(shutil.rmtree, source)
            job.original_removed = True
        except OSError as exc:
            job.notes.append(f"the copy left in the container could not be removed ({exc}); delete {source} by hand")
        if scan.skipped_count:
            job.notes.append(f"{scan.skipped_count} entries were not carried (links that point out of the folder, sockets, devices)")

    async def _discard_host_copy(self, bridge: HostBridge, job: MoveJob) -> None:
        """Remove the copy on the host through its transfer, which the daemon cleans up: a partial one,
        or a finished one the move decided against before switching to it. A daemon that does not
        answer now leaves the copy ``pending``, for the next start or the next move into the same
        place; one older than the abort of a finished copy leaves it to the operator."""
        if not job.transfer:
            return
        try:
            await asyncio.shield(bridge.unpack_abort(job.transfer))
            job.leftover = ""
        except FileNotFoundError:
            job.leftover = ""
            if job.unpack_finished:
                job.leftover = "manual"
                job.notes.append(f"a complete copy was left at {job.destination} on the host; the folder stays where it was, so delete the copy by hand")
        except Exception as exc:  # noqa: BLE001 — tried again after a start, and before a move into the same place
            job.leftover = "pending"
            job.notes.append(f"the partial copy on the host could not be removed now ({exc}); it is removed once the host terminal answers again")

    # -- host to container -----------------------------------------------------------------------

    async def _to_container(self, job: MoveJob) -> None:
        bridge = self.bridge()
        if bridge is None:
            raise MoveRefused(self._host_problem())
        dest = Path(job.destination)
        began = await bridge.pack_begin(job.source)
        transfer = job.transfer = str(began.get("transfer") or "")
        sent = Counts.of(began)
        job.total_bytes, job.total_files = sent.bytes, sent.files
        job.skipped, job.skipped_count = list(began.get("skipped") or []), int(began.get("skipped_count") or 0)
        chunks: queue.Queue[Any] = queue.Queue(maxsize=QUEUE_CHUNKS)
        stop = threading.Event()
        entries = sent.files + sent.dirs + sent.symlinks
        ended = threading.Event()

        def consume() -> Counts:
            try:
                return extract_tar(_ChunkSource(chunks, stop), dest, total_bytes=sent.bytes, entries=entries, progress=job.progress)
            finally:
                ended.set()

        try:
            await asyncio.to_thread(dest.mkdir, parents=True)
        except FileExistsError:
            with contextlib.suppress(Exception):
                await bridge.pack_close(transfer)
            raise MoveRefused(f"{dest} exists already; try again") from None
        # This move made the folder, so a restart from here on may remove it (see recover).
        job.leftover = "pending"
        await self._state(job, "copying")
        consumer = asyncio.get_running_loop().run_in_executor(None, consume)
        digest = hashlib.sha256()
        try:
            # The unpacking thread may end before it is handed everything, and that is not by itself
            # a failure. It stops at the archive's end marker, which it reaches without the closing
            # None when the stream ends on a tar record, and the daemon sends the last bytes and the
            # end in one reply. Feeding used to treat an ended thread as a stop and raise: under load
            # the thread finished between those bytes and the closing None, and a whole, correct copy
            # was thrown away as "failed: _Stopped". It also hid the error of a thread that failed,
            # since nothing awaited it. Now an ended thread is awaited, which raises its error if it
            # has one, and the rest of the stream is still read for the digest.
            taking = True
            while True:
                data, eof, sha = await bridge.pack_read(transfer, max_bytes=READ_CHUNK)
                if data:
                    digest.update(data)
                    if taking and not await asyncio.to_thread(_feed, chunks, data, stop, ended):
                        taking = False
                        await consumer
                if eof:
                    if taking:
                        await asyncio.to_thread(_feed, chunks, None, stop, ended)
                    break
            await self._state(job, "verifying")
            got = await consumer
            on_disk = await asyncio.to_thread(count_tree, dest)
            if got != sent or on_disk != sent or sha != digest.hexdigest():
                raise MoveFailed(f"the copy in the container does not match the folder: sent {sent.view()}, found {on_disk.view()}")
            await asyncio.to_thread(_own_like_siblings, dest, self.workspaces_dir)
            worktrees = await asyncio.to_thread(worktree_links, dest)
            await self._switch(job, "container", is_git=None)
        except BaseException:
            stop.set()
            await asyncio.gather(consumer, return_exceptions=True)
            # Never once the folder's row names the copy: it is the folder now.
            if not job.switched:
                await asyncio.to_thread(shutil.rmtree, dest, True)
                job.leftover = ""
            with contextlib.suppress(Exception):
                await asyncio.shield(bridge.pack_close(transfer))
            raise
        job.leftover = ""
        await self._state(job, "cleaning")
        await self._repair_worktrees(job, worktrees, env="container")
        if job.remove_original and job.skipped_count:
            job.notes.append(f"the folder on the host was kept: {job.skipped_count} of its entries were not copied (files the host terminal never reads, links out of the folder, sockets)")
        if job.remove_original and not job.skipped_count:
            try:
                await bridge.pack_remove(transfer)
                job.original_removed = True
            except Exception as exc:  # noqa: BLE001 — the copy is in use already; the original only stays
                job.notes.append(f"the folder on the host was kept: {exc}")
        else:
            with contextlib.suppress(Exception):
                await bridge.pack_close(transfer)

    # -- after the switch --------------------------------------------------------------------------

    async def _repair_worktrees(self, job: MoveJob, recorded: list[str], *, env: str) -> None:
        """Point git's links between the repository and its worktrees at their new places. Only the
        worktrees that moved with the folder can be repaired; one elsewhere is named in the notes."""
        if not recorded:
            return
        moved = [new for path in recorded if (new := rebase(path, job.source, job.destination)) is not None]
        outside = [path for path in recorded if rebase(path, job.source, job.destination) is None]
        if outside:
            job.notes.append(f"{len(outside)} git worktrees outside the folder still point at its old place; run git worktree repair in them")
        if not moved:
            return
        argv = ["git", "worktree", "repair", *moved]
        try:
            if env == "host":
                bridge = self.bridge()
                assert bridge is not None
                result = await bridge.exec_run("host", argv, cwd=job.destination, env_vars={"GIT_TERMINAL_PROMPT": "0"}, timeout=GIT_TIMEOUT)
                failed = result.exit_code != 0
                detail = result.stderr.strip()
            else:
                # Through run_git, not with this process's environment: that holds the provider keys, and
                # a git hook in the moved folder would run with them.
                await run_git(argv[1:], cwd=Path(job.destination), env={"GIT_TERMINAL_PROMPT": "0"}, timeout=GIT_TIMEOUT)
                failed, detail = False, ""
        except Exception as exc:  # noqa: BLE001 — the files are moved; the links are a git chore left over
            failed, detail = True, str(exc)
        if failed:
            job.notes.append(f"git worktree repair did not finish ({detail[:200]}); run it in {job.destination}")


def _feed(chunks: queue.Queue[Any], item: Any, stop: threading.Event, ended: threading.Event) -> bool:
    """Hand a chunk to the unpacking thread: ``False`` when that thread has ended already, cleanly at
    the archive's end or with an error that awaiting it raises. ``ended`` is an event the thread sets
    itself, rather than the asyncio future around it, which is not safe to read from this thread and
    learns of the end only a turn of the loop later."""
    while True:
        if stop.is_set():
            raise _Stopped
        if ended.is_set():
            return False
        try:
            chunks.put(item, timeout=0.25)
            return True
        except queue.Full:
            continue


def _own_like_siblings(path: Path, root: Path) -> None:
    """Give a folder copied into the workspaces root the owner and mode of the folders beside it, as
    a new container folder gets (:meth:`ProjectStore._make_root`); best effort."""
    try:
        siblings = sorted(child for child in root.iterdir() if child.is_dir() and child != path)
        template = (siblings[0] if siblings else root).stat()
    except OSError:
        return
    for here, dirs, files in os.walk(path, followlinks=False):
        for name in [*dirs, *files, ""]:
            target = os.path.join(here, name) if name else here
            with contextlib.suppress(OSError, AttributeError):
                os.chown(target, template.st_uid, template.st_gid, follow_symlinks=False)


def iter_jobs(mover: FolderMover, *, folder_id: str = "", active_only: bool = False) -> Iterator[MoveJob]:
    for job in sorted(mover.jobs.values(), key=lambda item: item.started_at, reverse=True):
        if folder_id and job.folder_id != folder_id:
            continue
        if active_only and not job.active:
            continue
        yield job


__all__ = ["FolderMover", "MoveFailed", "MoveJob", "MoveRefused", "count_tree", "extract_tar", "scan_tree", "write_tar"]
