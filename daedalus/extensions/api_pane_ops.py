"""The file pane's changes to its folder: rename and move, copy, a new folder or file, delete, restore.

Every path is relative to the pane's root and names an entry, not what it points at: renaming or
deleting a symlink moves or removes the link. Each path still passes the pane's read containment
whole, symlinks resolved, and its folder does too, so no operand reaches past the root by a link in
the middle of it or at its end.

A delete is, by default, a move into a trash kept in the state volume, one directory per entry with
the item and a ``meta.json`` saying whose it was and where it lay. An entry comes back only into the
pane it left (the same session, folder and root), and only onto a free path. A folder on the host
keeps its items on the host (see :class:`daedalus.extensions.api_host_pane.HostPane`) while their
metadata lives here, marked as on the host, so one trash answers for both kinds of pane.
"""

from __future__ import annotations

import errno
import json
import os
import posixpath
import re
import secrets
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import HTTPException

TRASH_DAYS = 7
"""How long a trashed entry waits to be restored before a later delete sweeps it away."""
TRASH_ID = re.compile(r"[0-9a-f]{32}")
"""What a trash id looks like; an id is a directory name, so nothing else is let near the file system."""
ITEM = "item"
"""The trashed thing's own name inside its entry: fixed, so a file called ``meta.json`` cannot meet the metadata."""
META = "meta.json"

Locate = Callable[[Path, str], Path]
"""The pane's read containment: ``rel`` under ``root`` as a real path, or an ``HTTPException``."""


@dataclass(frozen=True)
class Owner:
    """The pane a trashed entry came from, and the only one it may return to."""

    session_id: str
    folder_id: str
    root: str


def relative(rel: Any) -> str:
    """``rel`` as a clean relative path with ``/`` separators; 400 when it is not a string, is absolute,
    climbs with ``..``, carries a NUL, or names the root itself, which no operation may move or remove."""
    if not isinstance(rel, str):
        raise HTTPException(400, "a path must be a string")
    raw = rel.replace("\\", "/")
    if "\0" in raw:
        raise HTTPException(400, "a path cannot contain a NUL byte")
    if raw.startswith("/"):
        raise HTTPException(400, "path escapes the workspace")
    parts = [part for part in raw.split("/") if part not in ("", ".")]
    if ".." in parts:
        raise HTTPException(400, "path escapes the workspace")
    if not parts:
        raise HTTPException(400, "the folder itself cannot be the subject of this, only something in it")
    return "/".join(parts)


def refuse_into(source: str, dest: str) -> None:
    """400 when ``dest`` is ``source`` or inside it, by spelling. The file system's own answer, which a
    link or a case-insensitive name can change, is asked separately by each kind of pane."""
    if dest == source:
        raise HTTPException(400, "the source and the destination are the same path")
    if dest.startswith(source + "/"):
        raise HTTPException(400, "a folder cannot go inside itself")


def case_only(source: str, dest: str) -> bool:
    """Whether ``dest`` renames ``source`` in its own folder by the case of its name alone: on a file
    system that ignores case the destination then "exists", and it is the source itself."""
    return (
        posixpath.dirname(source) == posixpath.dirname(dest)
        and source != dest
        and posixpath.basename(source).casefold() == posixpath.basename(dest).casefold()
    )


def contain(root: Path, rel: str) -> Path:
    """The containment the pane's routes use stripped of the installation's own seal: ``rel`` resolved
    under ``root``, 400 when it lands outside. The routes pass their own, which adds that seal."""
    real_root = root.resolve()
    target = (root / rel).resolve()
    if target != real_root and real_root not in target.parents:
        raise HTTPException(400, "path escapes the workspace")
    return target


def failure(exc: OSError, what: str) -> HTTPException:
    """An operating system's refusal as the pane's answer, in its own words."""
    reason = exc.strerror or str(exc)
    if isinstance(exc, FileNotFoundError):
        return HTTPException(404, f"no such path: {what}")
    if isinstance(exc, FileExistsError):
        return HTTPException(409, f"{what} already exists")
    if isinstance(exc, (NotADirectoryError, IsADirectoryError)):
        return HTTPException(409, f"{what}: {reason}")
    if isinstance(exc, PermissionError):
        return HTTPException(403, f"{what}: {reason}")
    return HTTPException(500, f"{what}: {reason}")


# -- the trash ------------------------------------------------------------------------------


class Trash:
    """The state volume's trash directory: ``<id>/meta.json`` and ``<id>/item`` for each entry.

    One instance serves one request; it sweeps expired entries the first time it is asked to make a
    new one, so the trash is pruned exactly when it grows and never by a timer of its own.
    """

    def __init__(self, directory: Path, *, days: float = TRASH_DAYS) -> None:
        self.directory = directory
        self.days = days
        self._swept = False

    def entry(self, entry_id: str) -> Path:
        if not TRASH_ID.fullmatch(entry_id):
            raise HTTPException(404, "no such item in the trash")
        return self.directory / entry_id

    def item(self, entry_id: str) -> Path:
        return self.entry(entry_id) / ITEM

    def new(self, owner: Owner, rel: str, kind: str, *, host: bool = False) -> tuple[str, Path]:
        """A fresh entry holding only its metadata; the caller moves the item in, or drops the entry."""
        self.sweep()
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        entry_id = secrets.token_hex(16)
        home = self.directory / entry_id
        home.mkdir(mode=0o700)
        meta = {
            "id": entry_id, "session_id": owner.session_id, "folder_id": owner.folder_id, "root": owner.root,
            "path": rel, "kind": kind, "trashed_at": time.time(), "host": host,
        }
        (home / META).write_text(json.dumps(meta), encoding="utf-8")
        return entry_id, home

    def meta(self, entry_id: str) -> dict[str, Any] | None:
        try:
            meta = json.loads((self.entry(entry_id) / META).read_text(encoding="utf-8"))
        except (OSError, ValueError, HTTPException):
            return None
        return meta if isinstance(meta, dict) else None

    def drop(self, entry_id: str) -> None:
        shutil.rmtree(self.entry(entry_id), ignore_errors=True)

    def sweep(self, now: float | None = None) -> list[str]:
        """Remove the entries older than the trash keeps them; returns their ids. An entry whose
        metadata cannot be read is aged by its directory, so a half-written one does not stay forever."""
        if self._swept and now is None:
            return []
        self._swept = True
        cutoff = (time.time() if now is None else now) - self.days * 86400
        gone: list[str] = []
        try:
            entries = list(self.directory.iterdir())
        except OSError:
            return gone
        for home in entries:
            if not TRASH_ID.fullmatch(home.name):
                continue
            meta = self.meta(home.name)
            try:
                stamp = float(meta["trashed_at"]) if meta is not None else home.stat().st_mtime
            except (OSError, KeyError, TypeError, ValueError):
                continue
            if stamp < cutoff:
                shutil.rmtree(home, ignore_errors=True)
                gone.append(home.name)
        return gone

    def owned(self, ids: Any, owner: Owner, *, host: bool) -> list[dict[str, Any]]:
        """The metadata of every id, each trashed from ``owner``'s pane; 404 for any that is not, before
        anything is touched. An id from another session or folder reads as absent, not as forbidden:
        its existence is nothing this pane may learn."""
        if not isinstance(ids, list) or not ids or not all(isinstance(i, str) for i in ids):
            raise HTTPException(400, "ids must be a non-empty list of strings")
        metas: list[dict[str, Any]] = []
        for entry_id in dict.fromkeys(ids):
            meta = self.meta(entry_id)
            if (
                meta is None
                or meta.get("session_id") != owner.session_id
                or meta.get("folder_id") != owner.folder_id
                or meta.get("root") != owner.root
                or bool(meta.get("host")) != host
                or not isinstance(meta.get("path"), str)
            ):
                raise HTTPException(404, f"no such item in this folder's trash: {entry_id}")
            metas.append(meta)
        # A folder is restored before what was trashed from inside it, so the inner one has its parent back.
        return sorted(metas, key=lambda meta: str(meta["path"]).count("/"))


def paths_of(paths: Any) -> list[str]:
    """The operands of a delete, cleaned, without repeats, and without any that lies inside another
    one: that one goes with the folder it is in, and acting on it twice would fail the second time."""
    if not isinstance(paths, list) or not paths:
        raise HTTPException(400, "paths must be a non-empty list")
    cleaned = list(dict.fromkeys(relative(p) for p in paths))
    return [rel for rel in cleaned if not any(rel.startswith(other + "/") for other in cleaned)]


# -- the local pane ---------------------------------------------------------------------------


def _entry(root: Path, rel: str, locate: Locate) -> Path:
    """The entry ``rel`` names, itself and not what it may link to. The whole path must pass the pane's
    containment (so a link out of the root is refused as a read of it is), and so must its folder (so
    a link in the middle cannot carry the entry outside while its target points back in)."""
    locate(root, rel)
    parent = locate(root, posixpath.dirname(rel))
    return parent / posixpath.basename(rel)


def _same_entry(a: Path, b: Path) -> bool:
    try:
        first, second = os.lstat(a), os.lstat(b)
    except OSError:
        return False
    return (first.st_dev, first.st_ino) == (second.st_dev, second.st_ino)


def _under(folder: Path, path: Path, root: Path) -> bool:
    """Whether ``path`` is ``folder`` or inside it by the file system's identity, which sees through a
    link and through a name spelled in another case where the spelling alone does not."""
    if folder.is_symlink() or not folder.is_dir():
        return False
    stop = root.resolve()
    probe = path
    while True:
        try:
            if os.path.samefile(probe, folder):
                return True
        except OSError:
            pass
        if probe == stop or probe.parent == probe:
            return False
        probe = probe.parent


def _kind(path: Path) -> str:
    return "link" if path.is_symlink() else "dir" if path.is_dir() else "file"


def _move(source: Path, dest: Path) -> None:
    # ``os.rename`` first: it is atomic and keeps the entry whole. Only across devices — a mount inside
    # the folder, or the trash in the state volume — does ``shutil.move`` copy and remove instead.
    try:
        os.rename(source, dest)
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        shutil.move(str(source), str(dest))


def _trash_one(rel: str, entry: Path, trash: Trash, owner: Owner) -> dict[str, str]:
    entry_id, home = trash.new(owner, rel, _kind(entry))
    try:
        _move(entry, home / ITEM)
    except OSError as exc:
        trash.drop(entry_id)
        raise failure(exc, rel) from None
    return {"id": entry_id, "path": rel}


def _remove(entry: Path) -> None:
    if entry.is_dir() and not entry.is_symlink():
        shutil.rmtree(entry)
    else:
        entry.unlink()


def _prepare(root: Path, src: Any, dst: Any, replace: bool, locate: Locate, *, moving: bool) -> tuple[str, str, Path, Path, bool, bool]:
    """The shared checks of a rename and a copy: (source rel, dest rel, source, dest, whether only the
    case changes on a file system that ignores it, whether the destination must first go to the trash)."""
    s_rel, d_rel = relative(src), relative(dst)
    refuse_into(s_rel, d_rel)
    source, dest = _entry(root, s_rel, locate), _entry(root, d_rel, locate)
    if not os.path.lexists(source):
        raise HTTPException(404, f"no such path: {s_rel}")
    if not dest.parent.is_dir():
        raise HTTPException(404, f"the folder {posixpath.dirname(d_rel) or '.'} does not exist")
    if _under(source, dest.parent, root):
        raise HTTPException(400, "a folder cannot go inside itself")
    same_name = case_only(s_rel, d_rel) and _same_entry(source, dest)
    if same_name and not moving:
        raise HTTPException(400, "the source and the destination are the same file on this file system")
    clash = os.path.lexists(dest) and not same_name
    if clash and _under(dest, source.parent, root):
        raise HTTPException(400, f"{d_rel} holds {s_rel}, so it cannot be replaced by it")
    if clash and not replace:
        raise HTTPException(409, f"{d_rel} already exists; replace it, or choose another name")
    return s_rel, d_rel, source, dest, same_name, clash


def rename(root: Path, src: Any, dst: Any, *, replace: bool, trash: Trash, owner: Owner, locate: Locate = contain) -> dict[str, Any]:
    """Rename or move ``src`` to ``dst`` inside ``root``.

    404 when the source is missing or the destination's folder is; 400 when the destination is the
    source or inside it; 409 when it is taken and ``replace`` is not set. With ``replace`` the taken
    entry goes to the trash first, and the answer says under which id. A change of case alone goes
    through a temporary name, which a file system that ignores case needs to see a rename at all.
    """
    s_rel, d_rel, source, dest, same_name, clash = _prepare(root, src, dst, replace, locate, moving=True)
    answer: dict[str, Any] = {"path": d_rel}
    if clash:
        answer["replaced"] = _trash_one(d_rel, dest, trash, owner)
    try:
        if same_name or case_only(s_rel, d_rel):
            interim = source.parent / f".{source.name}.{secrets.token_hex(4)}.renaming"
            os.rename(source, interim)
            if os.path.lexists(dest):
                # A file system that tells case apart, and a second name for the same file: put it back.
                os.rename(interim, source)
                raise HTTPException(409, f"{d_rel} already exists; replace it, or choose another name")
            os.rename(interim, dest)
        else:
            # Checked above and not held: a name appearing in the instant between is the one race left.
            if os.path.lexists(dest):
                raise HTTPException(409, f"{d_rel} already exists; replace it, or choose another name")
            _move(source, dest)
    except OSError as exc:
        raise failure(exc, s_rel) from None
    return answer


def copy(root: Path, src: Any, dst: Any, *, replace: bool, trash: Trash, owner: Owner, locate: Locate = contain) -> dict[str, Any]:
    """Copy ``src`` to ``dst`` inside ``root``, a folder with everything in it; the same answers as
    :func:`rename`. A symlink is copied as a link, never as what it points at, so a copy cannot pull
    content from outside the root into it; a link's text is kept as it was written."""
    s_rel, d_rel, source, dest, _, clash = _prepare(root, src, dst, replace, locate, moving=False)
    answer: dict[str, Any] = {"path": d_rel}
    if clash:
        answer["replaced"] = _trash_one(d_rel, dest, trash, owner)
    try:
        if source.is_symlink():
            os.symlink(os.readlink(source), dest)
        elif source.is_dir():
            try:
                shutil.copytree(source, dest, symlinks=True)
            except shutil.Error as exc:
                # The tree was made by this call (``copytree`` refuses an existing one), so a copy that
                # failed half way is removed rather than left looking like a whole one.
                shutil.rmtree(dest, ignore_errors=True)
                problems = exc.args[0] if exc.args and isinstance(exc.args[0], list) else []
                why = f": {problems[0][2]}" if problems and len(problems[0]) == 3 else ""
                raise HTTPException(500, f"could not copy every file of {s_rel}{why}") from None
        else:
            # Opened exclusively: a file that appeared at the destination since the check is not overwritten.
            with source.open("rb") as reader, dest.open("xb") as writer:
                shutil.copyfileobj(reader, writer, 1 << 20)
            shutil.copystat(source, dest)
    except OSError as exc:
        raise failure(exc, d_rel if isinstance(exc, FileExistsError) else s_rel) from None
    return answer


def mkdir(root: Path, rel: Any, *, locate: Locate = contain) -> dict[str, Any]:
    """A new folder at ``rel``, with any folders above it that are missing; 409 when anything is there."""
    clean = relative(rel)
    target = _entry(root, clean, locate)
    if os.path.lexists(target):
        raise HTTPException(409, f"{clean} already exists")
    try:
        target.mkdir(parents=True)
    except OSError as exc:
        raise failure(exc, clean) from None
    return {"path": clean}


def create(root: Path, rel: Any, *, locate: Locate = contain) -> dict[str, Any]:
    """A new empty file at ``rel``, made exclusively; 404 when its folder is missing, 409 when anything is there."""
    clean = relative(rel)
    target = _entry(root, clean, locate)
    if not target.parent.is_dir():
        raise HTTPException(404, f"the folder {posixpath.dirname(clean) or '.'} does not exist")
    try:
        with target.open("xb"):
            pass
    except OSError as exc:
        raise failure(exc, clean) from None
    return {"path": clean}


def delete(root: Path, paths: Any, *, permanent: bool, trash: Trash, owner: Owner, locate: Locate = contain) -> dict[str, Any]:
    """Move every path to the trash, or remove it for good with ``permanent``. All of them are checked
    before any is touched, so one missing name (404) or one way out (400) changes nothing.

    A path inside another one of the same request is not listed in the answer: it went with its folder.
    """
    rels = paths_of(paths)
    entries = [(rel, _entry(root, rel, locate)) for rel in rels]
    for rel, entry in entries:
        if not os.path.lexists(entry):
            raise HTTPException(404, f"no such path: {rel}")
    if permanent:
        for rel, entry in entries:
            try:
                _remove(entry)
            except OSError as exc:
                raise failure(exc, rel) from None
        return {"deleted": rels}
    return {"trashed": [_trash_one(rel, entry, trash, owner) for rel, entry in entries]}


def restore(root: Path, ids: Any, *, trash: Trash, owner: Owner, locate: Locate = contain) -> dict[str, Any]:
    """Put trashed entries back where they were; each leaves the trash. 404 for an id that is not of
    this pane's trash, 409 when an original path is taken now; both are found before anything moves.
    A folder the entry lay in that is gone since is made again."""
    metas = trash.owned(ids, owner, host=False)
    planned: list[tuple[str, str, Path]] = []
    seen: set[str] = set()
    for meta in metas:
        rel = relative(meta["path"])
        if not os.path.lexists(trash.item(meta["id"])):
            raise HTTPException(404, f"{rel} is no longer in the trash")
        target = _entry(root, rel, locate)
        if rel in seen or os.path.lexists(target):
            raise HTTPException(409, f"{rel} exists again; move it away before restoring the one in the trash")
        seen.add(rel)
        planned.append((meta["id"], rel, target))
    restored: list[str] = []
    for entry_id, rel, target in planned:
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            _move(trash.item(entry_id), target)
        except OSError as exc:
            raise failure(exc, rel) from None
        trash.drop(entry_id)
        restored.append(rel)
    return {"restored": restored}


__all__ = ["Owner", "Trash", "contain", "copy", "create", "delete", "mkdir", "relative", "rename", "restore"]
