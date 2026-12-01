"""Whether the operator's saved working rules are a copy of an earlier default, and what taking the new one means.

Saving the rules in Settings stores the whole text, so an installation that saved them once keeps the default of
that day for ever: the default moves on (the answer shapes left it, the evidence tags came into it) and the saved
copy does not hear of it. One such copy still carried an "Output:" paragraph about tables, written before the app
drew any block. The app says so, quietly, and offers the new default; it never rewrites the operator's text itself.

The earlier defaults are kept as hashes of their lines, not as text: the text is in the history of
``prompts.py``, and a second copy of every old default here would be read, edited and grepped as if it still
mattered. A saved text is a stale copy when every line of one earlier default appears in it, in order, and the
current default does not: so a copy the operator added his own section to (or wrapped in a tag) is still found,
and one he rewrote is his own and left alone. When :data:`daedalus.host.prompts.DEFAULT_RULES` changes, the
version it replaces is appended to :data:`OLD_DEFAULTS` (``tests/unit/test_rules_history.py`` checks it against
the history when there is one).
"""

from __future__ import annotations

import hashlib

from daedalus.host.prompt_changes import rules_diff
from daedalus.host.prompts import DEFAULT_RULES


def line_key(line: str) -> str:
    """A line's hash, its whitespace runs made one space: a copy pasted through an editor that re-wrapped
    the indentation is still the same line."""
    return hashlib.sha256(" ".join(line.split()).encode()).hexdigest()[:12]


OLD_DEFAULTS: tuple[tuple[str, ...], ...] = (
    # 2026-09-06
    ("bc490f21a897", "91adeda91494", "6d166ad969ce", "6b3536360621", "e048c2b9d64c", "0842c6968861", "42f332e3fe42", "282f18101952", "457f4957af84", "936046bfadc4", "e58ee5cf2bc3", "8bdd17c36c4c",),
    # 2026-09-06
    ("bc490f21a897", "91adeda91494", "d2a67a4e8f24", "6b3536360621", "e048c2b9d64c", "0842c6968861", "42f332e3fe42", "282f18101952", "457f4957af84", "936046bfadc4", "e58ee5cf2bc3", "8bdd17c36c4c",),
    # 2026-09-07
    ("bc490f21a897", "91adeda91494", "d2a67a4e8f24", "6b3536360621", "e048c2b9d64c", "0842c6968861", "42f332e3fe42", "282f18101952", "457f4957af84", "936046bfadc4", "e58ee5cf2bc3", "8bdd17c36c4c", "76b726ce6434", "dbb9d0509c5c", "2f81dcfcbdac",),
    # 2026-09-17
    ("bc490f21a897", "91adeda91494", "d2a67a4e8f24", "f3cf9cd3b28d", "6b3536360621", "e048c2b9d64c", "0842c6968861", "42f332e3fe42", "5e7ba9ec1fc8", "282f18101952", "457f4957af84", "936046bfadc4", "e58ee5cf2bc3", "8bdd17c36c4c", "a5a0701b02df", "76b726ce6434", "dbb9d0509c5c", "2f81dcfcbdac",),
    # 2026-10-10
    ("bc490f21a897", "91adeda91494", "d2a67a4e8f24", "f3cf9cd3b28d", "6b3536360621", "e048c2b9d64c", "0842c6968861", "42f332e3fe42", "5e7ba9ec1fc8", "ef73b46a9828", "282f18101952", "457f4957af84", "936046bfadc4", "e58ee5cf2bc3", "8bdd17c36c4c", "a5a0701b02df", "76b726ce6434", "dbb9d0509c5c", "2f81dcfcbdac",),
    # 2026-10-14
    ("bc490f21a897", "91adeda91494", "d2a67a4e8f24", "f3cf9cd3b28d", "6b3536360621", "e048c2b9d64c", "0842c6968861", "42f332e3fe42", "5e7ba9ec1fc8", "ef73b46a9828", "282f18101952", "457f4957af84", "936046bfadc4", "e58ee5cf2bc3", "a6823811d8cd", "8bdd17c36c4c", "a5a0701b02df", "76b726ce6434", "dbb9d0509c5c", "2f81dcfcbdac",),
    # 2026-10-28
    ("bc490f21a897", "91adeda91494", "d2a67a4e8f24", "f3cf9cd3b28d", "6b3536360621", "e048c2b9d64c", "0842c6968861", "42f332e3fe42", "5e7ba9ec1fc8", "ef73b46a9828", "282f18101952", "457f4957af84", "936046bfadc4", "e58ee5cf2bc3", "a6823811d8cd", "32d60a7294d0", "8bdd17c36c4c", "a5a0701b02df", "76b726ce6434", "dbb9d0509c5c", "2f81dcfcbdac",),
    # 2026-10-30
    ("bc490f21a897", "91adeda91494", "d2a67a4e8f24", "f3cf9cd3b28d", "6b3536360621", "e048c2b9d64c", "0842c6968861", "42f332e3fe42", "5e7ba9ec1fc8", "ef73b46a9828", "282f18101952", "457f4957af84", "936046bfadc4", "e58ee5cf2bc3", "a6823811d8cd", "cea93d8adff1", "8bdd17c36c4c", "a5a0701b02df", "76b726ce6434", "dbb9d0509c5c", "2f81dcfcbdac",),
    # 2026-11-10
    ("bc490f21a897", "91adeda91494", "d2a67a4e8f24", "f3cf9cd3b28d", "6b3536360621", "e048c2b9d64c", "0842c6968861", "42f332e3fe42", "5e7ba9ec1fc8", "ef73b46a9828", "282f18101952", "457f4957af84", "936046bfadc4", "e58ee5cf2bc3", "abd06431969e", "1061f386043a", "891b4f2fd330", "445c1472cda9", "5c5696eeb491", "b1d25f8ae06e", "66b966491655", "47af604b8163", "460c34283d06", "13c7cb9541dd", "7fb4e272962a", "f1ae2a75ed1f", "408fd6056518", "ddd028426829", "e4afa4b25d49", "3cb423ed81ae", "6b8cdaeddb23", "2fcf89d34262", "24b7274993e7", "f1ae2a75ed1f", "516c1f251c60", "5072aef33e3e", "c916b261c1f4", "8bdd17c36c4c", "a5a0701b02df", "76b726ce6434", "dbb9d0509c5c", "2f81dcfcbdac",),
    # 2026-11-10
    ("bc490f21a897", "91adeda91494", "d2a67a4e8f24", "f3cf9cd3b28d", "6b3536360621", "e048c2b9d64c", "0842c6968861", "42f332e3fe42", "5e7ba9ec1fc8", "c3cfc86fe3ba", "282f18101952", "457f4957af84", "936046bfadc4", "e58ee5cf2bc3", "a6823811d8cd", "cea93d8adff1", "8bdd17c36c4c", "a5a0701b02df", "76b726ce6434", "dbb9d0509c5c", "2f81dcfcbdac",),
    # 2026-11-10
    ("bc490f21a897", "91adeda91494", "d2a67a4e8f24", "f3cf9cd3b28d", "6b3536360621", "e048c2b9d64c", "0842c6968861", "42f332e3fe42", "5e7ba9ec1fc8", "c3cfc86fe3ba", "282f18101952", "457f4957af84", "936046bfadc4", "e58ee5cf2bc3", "abd06431969e", "1061f386043a", "891b4f2fd330", "445c1472cda9", "5c5696eeb491", "b1d25f8ae06e", "66b966491655", "47af604b8163", "460c34283d06", "13c7cb9541dd", "7fb4e272962a", "f1ae2a75ed1f", "408fd6056518", "ddd028426829", "e4afa4b25d49", "3cb423ed81ae", "6b8cdaeddb23", "2fcf89d34262", "24b7274993e7", "f1ae2a75ed1f", "516c1f251c60", "5072aef33e3e", "c916b261c1f4", "8bdd17c36c4c", "a5a0701b02df", "76b726ce6434", "dbb9d0509c5c", "2f81dcfcbdac",),
)
"""Every earlier default's non-empty lines, as :func:`line_key`, oldest first."""


def _keys(text: str) -> list[str]:
    return [line_key(line) for line in text.splitlines() if line.strip()]


def _within(lines: tuple[str, ...] | list[str], keys: list[str]) -> bool:
    """Whether ``lines`` appear in ``keys`` in the same order, other lines allowed between them."""
    found = iter(keys)
    return all(any(key == want for key in found) for want in lines)


def stale_copy(rules: str) -> dict[str, str] | None:
    """What Settings shows when the saved ``rules`` are an earlier default (perhaps with lines of his own), or None.

    ``proposed`` is the new default followed by the lines that were his own, so taking it keeps what he added;
    ``diff`` is the change from what is saved to that, for "show what changed". Nothing is saved by this."""
    text = rules.strip()
    if not text:
        return None
    keys = _keys(text)
    if _within(_keys(DEFAULT_RULES), keys):
        return None
    for version in reversed(OLD_DEFAULTS):
        if not _within(version, keys):
            continue
        theirs = set(version)
        own = "\n".join(line for line in text.splitlines() if line.strip() and line_key(line) not in theirs)
        proposed = DEFAULT_RULES.strip() + ("\n\n" + own if own else "") + "\n"
        return {"proposed": proposed, "diff": rules_diff(text + "\n", proposed)}
    return None


__all__ = ["OLD_DEFAULTS", "line_key", "stale_copy"]
