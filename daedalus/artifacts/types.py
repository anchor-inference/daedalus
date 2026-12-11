"""The types of artifact and the rules their files follow.

Two kinds of rule, kept apart on purpose. What the viewer and the editor cannot work without is
refused: a ``canvas.json`` that is not the index the canvas draws from (a board without a size, an
arrow to nothing) would leave the operator a blank screen and the agent no reason why. What only
makes the result worse is a warning carried back with the new version: a missing ``support.js``
line, an address the sandbox will block, a board the index names that has no file yet. A warning
never refuses a write, because the agent often writes the index and its boards in separate calls.

The checks are cheap string and JSON work on the files a write touches, never a parse of every file
of the version.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from daedalus.artifacts import canvas

TYPES = ("page", "design")
INDEX = canvas.INDEX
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


def check_index(data: bytes) -> dict[str, Any]:
    """The design index as a dict, or :class:`TypeRuleError`: ``canvas.json`` version 2, checked by
    :mod:`daedalus.artifacts.canvas`. Unknown keys pass untouched: the editor and later units add their
    own, and every writer keeps what it does not know."""
    try:
        return canvas.parse(data)
    except UnicodeDecodeError:
        raise TypeRuleError(f"{INDEX} is not UTF-8 text") from None
    except canvas.CanvasError as exc:
        message = str(exc)
        raise TypeRuleError(message if message.startswith(INDEX) else f"{INDEX}: {message}") from None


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
