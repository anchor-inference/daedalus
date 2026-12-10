"""The types of artifact and the rules their files follow.

Two kinds of rule, kept apart on purpose. What the viewer and the editor cannot work without is
refused: a ``canvas.json`` that is not the index the canvas draws from (a board without a size, a
note without a place) would leave the operator a blank screen and the agent no reason why. What only
makes the result worse is a warning carried back with the new version: a missing ``support.js``
line, an address the sandbox will block, a board the index names that has no file yet. A warning
never refuses a write, because the agent often writes the index and its boards in separate calls.

The checks are cheap string and JSON work on the files a write touches, never a parse of every file
of the version.
"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

from daedalus.artifacts import whiteboard

TYPES = ("page", "design", "whiteboard")
INDEX = "canvas.json"
BOARD_SIZE = (40, 8000)
NOTE_FILLS = ("gray", "yellow", "red", "orange", "green", "teal", "blue", "purple", "pink")
LAUNCH_VIEWS = ("canvas", "focused")
TWEAK_EDITORS = ("color", "enum", "range", "boolean", "text")
FONT_HOSTS = ("fonts.googleapis.com", "fonts.gstatic.com")
WARNINGS_MAX = 20

_SUPPORT_LINE = re.compile(r"""<script\b[^>]*\bsrc\s*=\s*["']?(?:\./)?(?:\.\./)*support\.js["'\s>]""", re.IGNORECASE)
_FORBIDDEN_TAG = re.compile(r"<(iframe|object|embed)\b", re.IGNORECASE)
_REMOTE = re.compile(
    r"""(?:\bsrc\s*=\s*["']?|\burl\(\s*["']?|@import\s+["']|<link\b[^>]*?\bhref\s*=\s*["']?)(?:https?:)?//(?P<host>[A-Za-z0-9.\-]+)""",
    re.IGNORECASE,
)
"""What a page loads from elsewhere: a source, a stylesheet's url() or import, a linked stylesheet or
font. A plain ``<a href>`` to another site is not here: the sandbox lets the operator open a link."""
_TWEAKS = re.compile(r"""<script\b[^>]*\bid\s*=\s*["']tweaks["'][^>]*>(.*?)</script>""", re.IGNORECASE | re.DOTALL)


class TypeRuleError(ValueError):
    """A file the type cannot work with; the message names the file and what is wrong."""


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def check_index(data: bytes) -> dict[str, Any]:
    """The design index as a dict, or :class:`TypeRuleError`. Unknown keys pass untouched: the
    editor and later units add their own, and every writer keeps what it does not know."""
    try:
        index = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise TypeRuleError(f"{INDEX} is not JSON: {exc}") from None
    if not isinstance(index, dict):
        raise TypeRuleError(f"{INDEX} is a JSON object")
    if index.get("v", 1) != 1:
        raise TypeRuleError(f"{INDEX}: v is 1")
    boards = index.get("boards", {})
    if not isinstance(boards, dict):
        raise TypeRuleError(f"{INDEX}: boards is an object keyed by the artboard's file path")
    low, high = BOARD_SIZE
    for name, board in boards.items():
        where = f"{INDEX}: boards[{name!r}]"
        if not name.lower().endswith(".html"):
            raise TypeRuleError(f"{where}: an artboard is an .html file")
        if not isinstance(board, dict):
            raise TypeRuleError(f"{where} is an object")
        for key in ("x", "y"):
            if not _number(board.get(key)):
                raise TypeRuleError(f"{where}: {key} is a number")
        for key in ("w", "h"):
            if not _number(board.get(key)) or not low <= board[key] <= high:
                raise TypeRuleError(f"{where}: {key} is {low} to {high} CSS pixels")
        if "is_interactive" in board and not isinstance(board["is_interactive"], bool):
            raise TypeRuleError(f"{where}: is_interactive is true or false")
        if "title" in board and not isinstance(board["title"], str):
            raise TypeRuleError(f"{where}: title is text")
    order = index.get("order", [])
    if not isinstance(order, list) or any(name not in boards for name in order):
        raise TypeRuleError(f"{INDEX}: order lists artboards named in boards, back to front")
    pages = index.get("pages", [])
    if not isinstance(pages, list) or any(not isinstance(page, dict) or not isinstance(page.get("id"), str) for page in pages):
        raise TypeRuleError(f"{INDEX}: pages is a list of {{id, name}}")
    launch = index.get("launch", {})
    if not isinstance(launch, dict) or launch.get("view", "canvas") not in LAUNCH_VIEWS:
        raise TypeRuleError(f"{INDEX}: launch.view is canvas or focused")
    if launch.get("view") == "focused" and launch.get("file") not in boards:
        raise TypeRuleError(f"{INDEX}: launch.file names the artboard a focused launch opens")
    notes = index.get("notes", {})
    if not isinstance(notes, dict):
        raise TypeRuleError(f"{INDEX}: notes is an object keyed by the note's id")
    for note_id, note in notes.items():
        where = f"{INDEX}: notes[{note_id!r}]"
        if not isinstance(note, dict) or not _number(note.get("x")) or not _number(note.get("y")):
            raise TypeRuleError(f"{where} needs x and y")
        if not isinstance(note.get("text", ""), str):
            raise TypeRuleError(f"{where}: text is text")
        if note.get("kind") not in (None, "title"):
            raise TypeRuleError(f"{where}: kind is title or absent (a sticky)")
        if "fill" in note and note["fill"] not in NOTE_FILLS:
            raise TypeRuleError(f"{where}: fill is one of {', '.join(NOTE_FILLS)}")
    return index


def _remote_hosts(text: str) -> list[str]:
    hosts = []
    for match in _REMOTE.finditer(text):
        host = match.group("host").lower()
        if host not in FONT_HOSTS and host not in hosts:
            hosts.append(host)
    return hosts


def _board_warnings(path: str, text: str) -> list[str]:
    warnings = []
    head = text[: text.lower().find("</head>")] if "</head>" in text.lower() else text[:4000]
    if not _SUPPORT_LINE.search(head):
        warnings.append(f'{path}: put <script src="./support.js"></script> first in <head>; without it the canvas cannot size the board, apply tweaks or report errors')
    found = sorted({match.group(1).lower() for match in _FORBIDDEN_TAG.finditer(text)})
    if found:
        warnings.append(f"{path}: <{'>, <'.join(found)}> is not allowed in an artboard and will not load")
    tweaks = _TWEAKS.search(text)
    if tweaks:
        try:
            declared = json.loads(tweaks.group(1))
        except ValueError:
            warnings.append(f"{path}: the tweaks block is not JSON, so the tweaks panel shows nothing")
        else:
            if not isinstance(declared, dict):
                warnings.append(f"{path}: the tweaks block is an object keyed by CSS custom property")
            else:
                for name, spec in declared.items():
                    if not name.startswith("--") or not isinstance(spec, dict) or spec.get("editor") not in TWEAK_EDITORS or "default" not in spec:
                        warnings.append(f"{path}: tweak {name!r} needs a --name, an editor ({', '.join(TWEAK_EDITORS)}) and a default")
    return warnings


def check(kind: str, paths: set[str], changed: dict[str, bytes]) -> list[str]:
    """Check what a write changes against the type. ``paths`` is the whole file set after the
    write, ``changed`` the bytes of the files it put. Returns warnings; refuses with
    :class:`TypeRuleError`."""
    if kind not in TYPES:
        raise TypeRuleError(f"type is one of {', '.join(TYPES)}")
    warnings: list[str] = []
    texts: dict[str, str] = {}
    for path, data in changed.items():
        if path.lower().endswith((".html", ".htm", ".css")):
            try:
                texts[path] = data.decode("utf-8")
            except UnicodeDecodeError:
                warnings.append(f"{path}: not UTF-8 text; it will be shown garbled")
    for path, text in texts.items():
        hosts = _remote_hosts(text)
        if hosts:
            warnings.append(f"{path}: the sandbox blocks every other site except Google Fonts, so {', '.join(hosts[:5])} will not load; upload pictures with ArtifactUpload and use _blob/ addresses")
    if kind == "page":
        if "index.html" not in paths:
            warnings.append("there is no index.html yet; the viewer opens index.html")
    elif kind == "whiteboard":
        # The board is refused whole when it is not one the viewer can draw; a write that reaches it
        # through ArtifactWrite rather than WhiteboardEdit is held to the same rules.
        if whiteboard.BOARD in changed:
            try:
                whiteboard.parse(changed[whiteboard.BOARD])
            except (UnicodeDecodeError, whiteboard.WhiteboardError) as exc:
                raise TypeRuleError(f"{whiteboard.BOARD}: {exc}") from None
        elif whiteboard.BOARD not in paths and paths:
            warnings.append(f"there is no {whiteboard.BOARD} yet; the whiteboard draws only what it holds")
    else:
        index = check_index(changed[INDEX]) if INDEX in changed else None
        if index is None and INDEX not in paths and paths:
            warnings.append(f"there is no {INDEX} yet; the canvas draws only the artboards it names")
        if index is not None:
            missing = [name for name in index.get("boards", {}) if name not in paths]
            if missing:
                warnings.append(f"{INDEX} names artboards with no file yet: {', '.join(missing[:10])}")
        for path, text in texts.items():
            if path.lower().endswith((".html", ".htm")):
                warnings.extend(_board_warnings(path, text))
    return warnings[:WARNINGS_MAX]


def guide(kind: str, skills_dir: Path) -> str:
    """The skill text of a type, without its front matter: what ``ArtifactCreate`` hands the agent
    so it writes the right format the first time, rather than after reading a skill it may not load."""
    try:
        text = (skills_dir / f"artifact-{kind}" / "SKILL.md").read_text(encoding="utf-8")
    except OSError:
        return ""
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end >= 0:
            text = text[end + 4:]
    return text.strip()


__all__ = ["INDEX", "TYPES", "TypeRuleError", "check", "check_index", "guide"]
