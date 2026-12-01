"""What a deleted page or source leaves behind in the text that stays, and how it is taken out.

Deleting for good removes the rows, but their words had been copied: a merge's diff in another page's history,
a day episode quoting the message, a journal sentence naming the page, a line of ``log.md``, the brief, a
suggestion, a cluster named after its title. :class:`Traces` is what identifies those words — the deleted
text's own lines, its names (title, slug), and the rare words in it that nothing kept uses — and
:meth:`Traces.text` takes them out of one string.

The rare words are what catches a paraphrase: an episode that wrote "watched the Ouroboros stream" about a
deleted link quotes no line of it, but "Ouroboros" occurs in nothing that survives. A word is rare only when
no surviving page or source has it, so taking it out of the derived text (episodes, history, the journal) can
never remove a word the wiki still stands on.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

LINE_CHARS = 16
"""A line this long or longer is distinctive enough to be looked for verbatim elsewhere; shorter ones ("Итог",
"- да") would take unrelated lines with them."""
NAME_CHARS = 4
"""A title shorter than this is not looked for as a substring: two letters are in half the wiki's text."""
RARE_CHARS = 6
"""A word this long that no surviving text uses is the deleted text's own."""
GONE = "…"

WORD_RE = re.compile(rf"[^\W_]{{{RARE_CHARS},}}", re.UNICODE)
_BULLET_RE = re.compile(r"^\s*(?:[>\-*+]|\d+[.)])\s*")
_SPACE_RE = re.compile(r"\s+")


def _clean(line: str) -> str:
    return _SPACE_RE.sub(" ", _BULLET_RE.sub("", line.strip().lstrip("+-").strip())).strip()


def words(text: str) -> set[str]:
    return {w.casefold() for w in WORD_RE.findall(text or "")}


@dataclass(slots=True)
class Traces:
    """The marks of deleted text. ``lines`` are matched verbatim (whitespace evened), ``names`` as substrings
    regardless of case, ``rare`` as whole words regardless of case, ``slugs`` inside wikilinks and alone."""

    lines: set[str] = field(default_factory=set)
    names: set[str] = field(default_factory=set)
    rare: set[str] = field(default_factory=set)
    slugs: set[str] = field(default_factory=set)
    renamed: dict[str, str] = field(default_factory=dict)
    """Pages that stay but whose slug carried the deleted words (a day episode named after the deleted thing): old
    slug to new, put in place of the old wherever it is written before anything else is cleaned."""
    _pattern: re.Pattern[str] | None = None

    def add_text(self, text: str) -> None:
        for line in (text or "").splitlines():
            clean = _clean(line)
            if len(clean) >= LINE_CHARS:
                self.lines.add(clean)

    def add_name(self, name: str) -> None:
        clean = _clean(name)
        if len(clean) >= NAME_CHARS:
            self.names.add(clean)

    def keep_rare(self, deleted: Iterable[str], surviving: set[str]) -> None:
        """The words of the deleted texts that no surviving text has."""
        found: set[str] = set()
        for text in deleted:
            found |= words(text)
        self.rare = found - surviving

    def empty(self) -> bool:
        return not (self.lines or self.names or self.rare or self.slugs)

    def _matcher(self) -> re.Pattern[str] | None:
        if self._pattern is None:
            parts = [re.escape(n) for n in sorted(self.names, key=len, reverse=True)]
            parts += [re.escape(s) for s in sorted(self.slugs, key=len, reverse=True)]
            parts += [rf"(?<![^\W_]){re.escape(w)}(?![^\W_])" for w in sorted(self.rare, key=len, reverse=True)]
            self._pattern = re.compile("|".join(parts), re.IGNORECASE | re.UNICODE) if parts else None
        return self._pattern

    def hits(self, text: str) -> bool:
        if not text:
            return False
        if any(line in _SPACE_RE.sub(" ", text) for line in self.lines):
            return True
        pattern = self._matcher()
        return bool(pattern and pattern.search(text))

    def rename(self, text: str) -> str:
        """Only the renamed slugs put in place: for a page whose own words are its owner's, not derived."""
        for old, new in self.renamed.items():
            if old in text:
                text = re.sub(rf"(?<![\w-]){re.escape(old)}(?![\w-])", new, text)
        return text

    def text(self, text: str) -> str:
        """``text`` without the traces: a line that holds a deleted line goes whole, and a name, slug or rare word
        anywhere else becomes ``…``. Unchanged text comes back as the same string."""
        text = self.rename(text)
        if not self.hits(text):
            return text
        pattern = self._matcher()
        out = []
        for line in text.split("\n"):
            even = _SPACE_RE.sub(" ", line)
            if any(found in even for found in self.lines):
                continue
            out.append(pattern.sub(GONE, line) if pattern else line)
        return "\n".join(out)

    def value(self, value: Any) -> Any:
        """The same over a JSON value: every string in it, keys left alone."""
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, list):
            return [self.value(v) for v in value]
        if isinstance(value, Mapping):
            return {k: self.value(v) for k, v in value.items()}
        return value

    def json_text(self, raw: str | None) -> str | None:
        """A JSON column: parsed, its strings cleaned, written back; text that is not JSON is cleaned as text."""
        if not raw:
            return raw
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            return self.text(raw)
        # Read through the parse, since a column written with ``ensure_ascii`` holds Cyrillic as escapes.
        shown = json.dumps(parsed, ensure_ascii=False)
        if not self.hits(shown) and not any(old in shown for old in self.renamed):
            return raw
        return json.dumps(self.value(parsed), ensure_ascii=False)


__all__ = ["GONE", "LINE_CHARS", "NAME_CHARS", "RARE_CHARS", "Traces", "words"]
