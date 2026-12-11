"""Element addresses: ``<file>#<tid>:<path>``, the name the app gives one element of an artboard's source,
and ``canvas.json#<id>``, one element of the canvas itself (a sticky, a shape, an arrow).

``file`` is the artboard's path as ``encodeURIComponent`` writes it (so a folder's ``/`` is ``%2F``).
``tid`` is the element's place in a depth-first, document-order walk of the elements under ``<body>``,
from 0; ``path`` is the child-element indices from body's children down, joined by ``/``. Both name the
same node in the source they were taken from, which is what makes a stale copy detectable: after an
edit that moved things, the two usually stop agreeing.

The app parses with parse5, a full HTML5 tree builder. The host only needs a label for a comment, so it
walks the source with the standard library's tokenizer and a few of HTML5's implied end tags, and trusts
what it finds only when the ``tid`` and the ``path`` land on the same element. Where its tree differs
from parse5's (a ``<table>`` without ``<tbody>``, a block inside a ``<p>``), the two disagree and no label
is given, rather than the label of some other element.

A canvas element has an id of its own that survives every edit, so its address is that id; whether the
element is still there is a question for the live version, which :func:`canvas_element` answers.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import unquote

ADDRESS = re.compile(r"[A-Za-z0-9_.~()!*'%-]{1,200}\.html#\d{1,4}:\d{1,2}(?:/\d{1,2}){0,8}|canvas\.json#[A-Za-z0-9_-]{1,64}")
"""The grammar the app writes, matched whole (``fullmatch``): an artboard element, or a canvas element."""
CANVAS_FILE = "canvas.json"
LABEL_CHARS = 60
SOURCE_MAX_BYTES = 1024 * 1024
"""Larger sources are not parsed for a label: the label is a courtesy, the comment goes without it."""

VOID = frozenset({"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"})
TEXTLESS = frozenset({"script", "style", "template", "noscript", "svg"})
CLOSED_BY_BLOCK = frozenset({
    "address", "article", "aside", "blockquote", "details", "div", "dl", "fieldset", "figcaption", "figure", "footer", "form",
    "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "main", "menu", "nav", "ol", "p", "pre", "section", "table", "ul",
})
"""Start tags that end an open ``<p>`` in HTML5."""
SIBLING_CLOSES = {"li": {"li"}, "dt": {"dt", "dd"}, "dd": {"dt", "dd"}, "option": {"option"}, "tr": {"tr"}, "td": {"td", "th"}, "th": {"td", "th"}}
"""A start tag that ends an open element of these names, as a new ``<li>`` ends the one before."""
LABEL_ATTRIBUTES = ("aria-label", "alt", "title", "placeholder", "value")


@dataclass(frozen=True)
class Address:
    file: str
    """The artboard's path inside the artifact, decoded."""
    tid: int
    path: tuple[int, ...]


@dataclass(frozen=True)
class ElementAddress:
    element: str
    """The id of an element of the canvas."""
    file: str = CANVAS_FILE


def parse(address: str) -> Address | ElementAddress | None:
    """The parts of an address of the app's grammar, or None."""
    if not isinstance(address, str) or not ADDRESS.fullmatch(address):
        return None
    file, _, rest = address.partition("#")
    if file == CANVAS_FILE:
        return ElementAddress(rest)
    tid, _, path = rest.partition(":")
    return Address(unquote(file), int(tid), tuple(int(part) for part in path.split("/")))


@dataclass
class _Element:
    tag: str
    attrs: dict[str, str]
    children: list[_Element] = field(default_factory=list)
    text: list[str] = field(default_factory=list)
    """Text directly inside, and the text of every descendant appended as it is read."""


class _Builder(HTMLParser):
    """The element tree under ``<body>``, and every element in document order."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.body: _Element | None = None
        self.stack: list[_Element] = []
        self.order: list[_Element] = []
        self.quiet = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "body":
            if self.body is None:
                self.body = _Element("body", {})
                self.stack = [self.body]
            return
        if not self.stack:
            return
        self._imply_end(tag)
        element = _Element(tag, {name: value or "" for name, value in attrs})
        self.stack[-1].children.append(element)
        self.order.append(element)
        if tag in VOID:
            return
        self.stack.append(element)
        if tag in TEXTLESS:
            self.quiet += 1

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in VOID and self.stack and self.stack[-1].tag == tag:
            self._pop()

    def handle_endtag(self, tag: str) -> None:
        if tag in ("body", "html"):
            return
        # Close up to the nearest open element of that name; a stray end tag closes nothing.
        for depth in range(len(self.stack) - 1, 0, -1):
            if self.stack[depth].tag == tag:
                while len(self.stack) > depth:
                    self._pop()
                return

    def handle_data(self, data: str) -> None:
        if self.quiet or len(self.stack) < 2:
            return
        for element in self.stack[1:]:
            element.text.append(data)

    def _imply_end(self, tag: str) -> None:
        if tag in CLOSED_BY_BLOCK and self.stack[-1].tag == "p":
            self._pop()
        closes = SIBLING_CLOSES.get(tag)
        if closes and self.stack[-1].tag in closes:
            self._pop()

    def _pop(self) -> None:
        element = self.stack.pop()
        if element.tag in TEXTLESS:
            self.quiet -= 1


@dataclass(frozen=True)
class Found:
    tag: str
    """The element's tag; for a canvas element, its type (``sticky``, ``shape`` …)."""
    label: str
    """The element's text, whitespace folded, cut at about sixty characters; or a naming attribute."""
    exists: bool = True
    """False for a canvas element the live version no longer has."""


def resolve(source: bytes, address: Address) -> Found | None:
    """The element both halves of ``address`` name in ``source``, or None when they do not agree, the
    source has no ``<body>``, or it is too large to be worth parsing for a label."""
    if len(source) > SOURCE_MAX_BYTES:
        return None
    builder = _Builder()
    try:
        builder.feed(source.decode("utf-8", errors="replace"))
        builder.close()
    except (AssertionError, ValueError):
        return None
    if builder.body is None or address.tid >= len(builder.order):
        return None
    node = builder.body
    for index in address.path:
        if index >= len(node.children):
            return None
        node = node.children[index]
    if node is not builder.order[address.tid]:
        return None
    return Found(node.tag, label_of(node))


def canvas_element(source: bytes, address: ElementAddress) -> Found | None:
    """The canvas element ``address`` names in ``source`` (a ``canvas.json``), or None when the canvas
    does not hold it or cannot be read."""
    try:
        doc = json.loads(source.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    elements = doc.get("elements") if isinstance(doc, dict) else None
    element = elements.get(address.element) if isinstance(elements, dict) else None
    if not isinstance(element, dict):
        return None
    words = element.get("text") or element.get("title") or element.get("label") or element.get("name") or ""
    text = " ".join(str(words).split())
    return Found(str(element.get("type") or "element"), text if len(text) <= LABEL_CHARS else text[:LABEL_CHARS - 1].rstrip() + "…")


def label_of(element: _Element) -> str:
    text = " ".join("".join(element.text).split())
    if not text:
        text = next((" ".join(element.attrs[name].split()) for name in LABEL_ATTRIBUTES if element.attrs.get(name, "").strip()), "")
    return text if len(text) <= LABEL_CHARS else text[:LABEL_CHARS - 1].rstrip() + "…"


__all__ = ["ADDRESS", "CANVAS_FILE", "Address", "ElementAddress", "Found", "canvas_element", "parse", "resolve"]
