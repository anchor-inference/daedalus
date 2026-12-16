"""Every descriptor of a file is opened binary, so Windows cannot cut a file at its first Ctrl-Z.

On Windows ``os.open`` without ``O_BINARY`` hands back a descriptor in the C runtime's text mode: a raw
``os.read`` stops at the first 0x1A byte and turns CRLF into LF, while ``fstat`` still reports the whole
size. Every picture, sound and archive the agent attached on a native Windows install was stored as a
few hundred bytes that way. Linux has no text mode, so no behaviour here can show the fault; what can be
held here is that no file is opened past :func:`daedalus.host.filesystem.open_file`, which adds the flag.
"""

from __future__ import annotations

import ast
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

DIRECTORY_OPENS = {
    # A directory has no bytes to translate, and these flush or hold one, named here because their
    # flags (a bare ``O_RDONLY``) do not say it is a directory.
    ("daedalus/host/boot_guard.py", "_fsync_dir"),
    ("daedalus/research/archive.py", "directory"),
    ("daedalus/stores/blobs.py", "sync_directory"),
    ("daedalus/tools/guest_box.py", "keep"),
}

STANDALONE_OPENS = {
    # Run as ``python -I -S`` inside the Linux container's mount namespace, importing nothing of this
    # package on purpose (a guest writes the folder it would import from), and with ``sendfile`` and
    # cgroups it never runs on Windows.
    ("daedalus/tools/guest_box.py", "copy_file"),
}

OUTSIDE_THE_PACKAGE = {
    # The launcher, the key proxy and the guest daemon cannot import the package. Their opens carry
    # ``O_BINARY`` themselves, or hand the descriptor straight to ``os.fdopen``, whose ``FileIO`` sets
    # any descriptor it is given to binary (CPython ``Modules/_io/fileio.c``, ``_setmode``).
    ("launcher/supervisor.py", "loopback_token"),
    ("launcher/supervisor.py", "Supervisor.serve_socket"),
}


def _opens(path: Path) -> list[tuple[str, int, ast.Call]]:
    """Every ``os.open(...)`` call in ``path``: the dotted name of the function around it, its line, the call."""
    found: list[tuple[str, int, ast.Call]] = []
    scope: list[str] = []

    class Visitor(ast.NodeVisitor):
        def _named(self, node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) -> None:
            scope.append(node.name)
            self.generic_visit(node)
            scope.pop()

        visit_FunctionDef = visit_AsyncFunctionDef = visit_ClassDef = _named

        def visit_Call(self, node: ast.Call) -> None:
            func = node.func
            if isinstance(func, ast.Attribute) and func.attr == "open" and isinstance(func.value, ast.Name) and func.value.id == "os":
                found.append((".".join(scope), node.lineno, node))
            self.generic_visit(node)

    Visitor().visit(ast.parse(path.read_text(encoding="utf-8")))
    return found


def _flags(call: ast.Call) -> str:
    if len(call.args) > 1:
        return ast.unparse(call.args[1])
    return next((ast.unparse(k.value) for k in call.keywords if k.arg == "flags"), "")


def _sources(*roots: str) -> list[Path]:
    return sorted(path for root in roots for path in (ROOT / root).rglob("*.py"))


SELF_CONTAINED = ("daedalus/security/",)
"""Parts of the package that import nothing else of it (``tests/unit/test_boundaries.py``): their opens
are held to the rule for code outside the package, ``O_BINARY`` named in the function itself."""


def test_no_file_in_the_package_is_opened_past_the_binary_helper() -> None:
    offenders = []
    for path in _sources("daedalus"):
        rel = path.relative_to(ROOT).as_posix()
        if rel.startswith(SELF_CONTAINED):
            continue
        for function, line, call in _opens(path):
            if (rel, function) == ("daedalus/host/filesystem.py", "open_file"):
                continue
            # A directory is opened by ``os.open`` itself; its flags name it so.
            if "DIRECTORY" in _flags(call):
                continue
            if (rel, function) in DIRECTORY_OPENS | STANDALONE_OPENS:
                continue
            offenders.append(f"{rel}:{line} in {function or '<module>'}: os.open({_flags(call)})")
    assert not offenders, "open these with daedalus.host.filesystem.open_file, which adds O_BINARY:\n" + "\n".join(offenders)


def test_opens_outside_the_package_carry_the_binary_flag() -> None:
    offenders = []
    for path in _sources("launcher", "deploy/guestd", "deploy/keyproxy", *SELF_CONTAINED):
        rel = path.relative_to(ROOT).as_posix()
        text = path.read_text(encoding="utf-8")
        tree = ast.parse(text)
        # A module-level name built with the flag (``BINARY = getattr(os, "O_BINARY", 0) | ...``) counts as naming it.
        carriers = {"O_BINARY"} | {target.id for node in tree.body if isinstance(node, ast.Assign) and "O_BINARY" in ast.unparse(node.value)
                                   for target in node.targets if isinstance(target, ast.Name)}
        for function, line, call in _opens(path):
            if (rel, function) in OUTSIDE_THE_PACKAGE:
                continue
            # The flags may be built a line or two above the call; the function's source must name it.
            body = next((ast.get_source_segment(text, node) or "" for node in ast.walk(tree)
                         if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == function.rsplit(".", 1)[-1]), "")
            if not any(name in body for name in carriers):
                offenders.append(f"{rel}:{line} in {function}: os.open({_flags(call)})")
    assert not offenders, "add getattr(os, 'O_BINARY', 0) to these opens:\n" + "\n".join(offenders)


def test_the_allow_lists_name_opens_that_still_exist() -> None:
    """An entry whose open has gone would quietly excuse the next one written in that function."""
    present = {(path.relative_to(ROOT).as_posix(), function) for path in _sources("daedalus", "launcher") for function, _, _ in _opens(path)}
    stale = (DIRECTORY_OPENS | STANDALONE_OPENS | OUTSIDE_THE_PACKAGE) - present
    assert not stale, f"no longer an os.open here: {sorted(stale)}"


def test_the_helper_adds_binary_and_the_optional_flags(monkeypatch, tmp_path: Path) -> None:
    seen: list[int] = []
    real = os.open

    def spy(path, flags, mode=0o777, *, dir_fd=None):
        seen.append(flags)
        return real(path, flags, mode, dir_fd=dir_fd)

    from daedalus.host import filesystem

    monkeypatch.setattr(filesystem, "FILE_OPEN_FLAGS", filesystem.FILE_OPEN_FLAGS | 0x40000000)  # a stand-in for O_BINARY, which Linux lacks
    monkeypatch.setattr(os, "open", spy)
    target = tmp_path / "f"
    target.write_bytes(b"a\x1ab\r\n")
    try:
        os.close(filesystem.open_file(target, os.O_RDONLY, nofollow=True, nonblock=True))
    except OSError:
        pass  # the stand-in bit may be refused by the kernel; the flags asked for are what is checked
    assert seen and seen[0] & 0x40000000
    assert seen[0] & getattr(os, "O_NOFOLLOW", 0) == getattr(os, "O_NOFOLLOW", 0)
    assert seen[0] & getattr(os, "O_NONBLOCK", 0) == getattr(os, "O_NONBLOCK", 0)
    assert seen[0] & getattr(os, "O_CLOEXEC", 0) == getattr(os, "O_CLOEXEC", 0)


AWKWARD = b"\x89PNG\r\n\x1a\n" + b"line\r\n" * 3 + b"\rlone\n" + bytes(range(256)) * 4 + b"\x1a"


def test_bytes_read_and_written_through_the_helper_come_back_whole(tmp_path: Path) -> None:
    """Passes on Linux either way; on the native Windows job a text-mode descriptor stops at the PNG's
    seventh byte, which is what stored every attached picture as its first five."""
    from daedalus.host.filesystem import open_file

    target = tmp_path / "written.bin"
    fd = open_file(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        assert os.write(fd, AWKWARD) == len(AWKWARD)
    finally:
        os.close(fd)
    assert target.read_bytes() == AWKWARD
    fd = open_file(target, os.O_RDONLY, nofollow=True, nonblock=True)
    try:
        chunks = []
        while chunk := os.read(fd, 7):
            chunks.append(chunk)
    finally:
        os.close(fd)
    assert b"".join(chunks) == AWKWARD


def test_a_worktree_include_copy_is_byte_for_byte(tmp_path: Path) -> None:
    """``os.O_NOFOLLOW`` and ``os.fchmod`` spelled directly made this copy raise on Windows; past
    that, its raw reads and writes would have cut the file at Ctrl-Z and doubled its line breaks."""
    from daedalus.host.worktrees import _copy_file

    origin, destination = tmp_path / "origin.bin", tmp_path / "copy.bin"
    origin.write_bytes(AWKWARD)
    _copy_file(origin, destination, 0o644)
    assert destination.read_bytes() == AWKWARD
