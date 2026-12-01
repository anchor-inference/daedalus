"""Striking a passage out of pages: the words go, the page stays.

The operator asked to remove one mention, and with no way to edit a page's words the assistant archived eleven
whole day and week pages to do it, taking everything else they said out of view. A strike rewrites each page
minimally instead: the assistant proposes, per page, the exact text that goes and what stands in its place (so
the sentence around it stays a sentence), and the store writes it as an ordinary revision the page's history
can undo. An episode also lets go of the message the mention came from: its item is dropped and the message is
dismissed (:meth:`~daedalus.stores.atlas.AtlasStore.dismiss_for`'s table), so the night's chronicle does not
seal it again and put the mention back.

A strike over more than :data:`DIRECT_MOST` pages, or one in a turn the operator did not start, is frozen and
waits for his one press on the removal's card, like a removal; a small one on his own word is written at once.
Either way it is one journal entry, undone as a whole.
"""

from __future__ import annotations

import json
import secrets
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from daedalus.atlas.words import say
from daedalus.stores.atlas import AtlasConflict, AtlasError, AtlasNotFound

DIRECT_MOST = 2
"""The most pages a strike on the operator's own word in this turn writes without his press."""
EXPIRES = timedelta(days=3)
MAX_PAGES = 200
"""The most pages one strike holds: each carries its new text, and a card longer than this is not read."""
FIND_MOST = 60
LINE_CHARS = 240
"""How much of a changed line the card and the tool's answer show, around the change."""


class StrikeError(AtlasError):
    """A strike that cannot be planned or answered as asked; the message says why."""

    status = 422
    code = "atlas.strike"


@dataclass(slots=True)
class PageStrike:
    """One page's part of a strike: the edits (exact text, what replaces it), the body they make, and the messages
    an episode lets go of."""

    slug: str
    title: str
    kind: str
    role: str
    version: int
    edits: list[tuple[str, str]]
    body: str
    before: list[str] = field(default_factory=list)
    after: list[str] = field(default_factory=list)
    raws: list[str] = field(default_factory=list)

    def card(self) -> dict[str, Any]:
        return {"slug": self.slug, "title": self.title, "kind": self.kind, "role": self.role, "version": self.version,
                "edits": [list(e) for e in self.edits], "before": self.before, "after": self.after, "raws": self.raws}


def _now() -> datetime:
    return datetime.now(UTC)


def _around(line: str, needle: str) -> str:
    """The line, cut to :data:`LINE_CHARS` around where ``needle`` sits in it."""
    line = line.strip()
    if len(line) <= LINE_CHARS:
        return line
    at = max(0, line.casefold().find(needle.casefold()) if needle else 0)
    start = max(0, at - LINE_CHARS // 3)
    return ("…" if start else "") + line[start:start + LINE_CHARS] + ("…" if start + LINE_CHARS < len(line) else "")


def line_drops(body: str, needle: str) -> list[tuple[str, str]]:
    """Edits that take out every line holding ``needle``, each with its newline. A quoted line takes the quote's
    attribution under it ("> — 2026-11-18") along, which would otherwise stand alone under nothing."""
    lines = body.splitlines(keepends=True)
    folded = needle.casefold()
    edits: list[tuple[str, str]] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        if folded in line.casefold():
            taken = line
            if line.lstrip().startswith(">"):
                while index + 1 < len(lines) and lines[index + 1].lstrip().startswith("> —"):
                    index += 1
                    taken += lines[index]
            if taken not in (old for old, _ in edits):
                edits.append((taken, ""))
        index += 1
    return edits


def lines_with(body: str, needle: str) -> list[str]:
    """The lines of ``body`` that hold ``needle``, matched without case (in any alphabet: SQLite's ``lower`` folds
    only ASCII, which is why this is done here and not in the query)."""
    folded = needle.casefold()
    return [line for line in body.splitlines() if folded in line.casefold()]


def _changed_lines(body: str, old: str, new: str) -> tuple[str, str]:
    """The first line ``old`` touches, before and after the edit, for the card's before/after."""
    at = body.find(old)
    start = body.rfind("\n", 0, at) + 1
    # An edit that takes a whole line takes its newline too; the line it shows is that one, not the next.
    end = body.find("\n", at + len(old.rstrip("\n")))
    end = len(body) if end < 0 else end
    before = body[start:end]
    after = body[start:at] + new + body[at + len(old):end]
    return _around(before, old), _around(after, new) if after.strip() else ""


async def find(store: Any, match: str, *, slugs: Sequence[str] = (), limit: int = FIND_MOST) -> list[dict[str, Any]]:
    """The live pages whose text holds ``match`` (or, for an episode, a sealed quote does), with those lines: what a
    strike would be planned over. Limited to ``slugs`` when given."""
    needle = match.strip()
    if not needle:
        raise StrikeError("say what to strike: the exact words, a link, a name")
    folded = needle.casefold()
    where = "deleted_at IS NULL AND archived_at IS NULL"
    params: list[Any] = []
    if slugs:
        where += f" AND slug IN ({', '.join('?' for _ in slugs)})"
        params += list(slugs)
    found: list[dict[str, Any]] = []
    for row in await store.db.fetchall(f"SELECT slug, title, kind, role, body_md FROM atlas_nodes WHERE {where} ORDER BY updated_at DESC", params):
        lines = lines_with(str(row["body_md"]), needle)
        quoted = []
        if row["role"] == "episode":
            quoted = [str(q["raw_id"]) for q in await store.db.fetchall(
                "SELECT raw_id, quote FROM atlas_episode_items WHERE episode_slug = ?", (row["slug"],)) if folded in str(q["quote"]).casefold()]
        if lines or quoted:
            found.append({"slug": str(row["slug"]), "title": str(row["title"]), "kind": str(row["kind"]), "role": str(row["role"]),
                          "lines": [_around(line, needle) for line in lines[:4]], "more_lines": max(0, len(lines) - 4), "raws": quoted})
            if len(found) >= limit:
                break
    return found


async def plan(store: Any, edits: Mapping[str, Sequence[tuple[str, str]]], *, match: str = "", raws: Iterable[str] = ()) -> list[PageStrike]:
    """Each page's new text from its edits, refused by name when a page is missing or an edit's text is not on it
    (a strike that silently struck nothing would be reported as done). An episode drops the named ``raws`` it
    seals and every sealed quote that holds an edit's text or ``match``."""
    if not edits:
        raise StrikeError("no page to strike from")
    if len(edits) > MAX_PAGES:
        raise StrikeError(f"{len(edits)} pages is more than one strike holds ({MAX_PAGES}); split it")
    named = {str(r) for r in raws if str(r).strip()}
    out: list[PageStrike] = []
    for slug, pairs in edits.items():
        node = await store.get_node(slug, include_sensitive=True)
        if node is None or node.get("archived_at"):
            raise StrikeError(f"no live page {slug!r}")
        body = str(node["body_md"])
        page = PageStrike(slug=slug, title=str(node["title"]), kind=str(node["kind"]), role=str(node["role"]), version=int(node["version"]),
                          edits=[], body=body)
        for old, new in pairs:
            if not old:
                raise StrikeError(f"{slug}: an edit without the text it strikes")
            if old not in body:
                raise StrikeError(f"{slug}: the text {old[:80]!r} is not on the page; copy it exactly from WikiRead or WikiStrike's list")
            before, after = _changed_lines(body, old, new)
            page.before.append(before)
            page.after.append(after)
            body = body.replace(old, new)
            page.edits.append((old, new))
        page.body = body
        if page.role == "episode":
            needles = [n.casefold() for n in [match.strip(), *(o.strip() for o, _ in page.edits)] if n]
            for item in await store.db.fetchall("SELECT raw_id, quote FROM atlas_episode_items WHERE episode_slug = ?", (slug,)):
                quote = str(item["quote"]).casefold()
                if str(item["raw_id"]) in named or any(n in quote for n in needles):
                    page.raws.append(str(item["raw_id"]))
        if page.body == str(node["body_md"]) and not page.raws:
            raise StrikeError(f"{slug}: the edits change nothing")
        out.append(page)
    return out


async def apply(store: Any, pages: Sequence[PageStrike], *, what: str, actor: str, lang: str, key: str) -> dict[str, Any]:
    """Write each page's new text as a revision, drop its episode's items for the struck messages (at every level, so
    the week over the day lets go of them too) and dismiss those messages under ``key``. One journal entry, whose
    undo puts the text, the items and the messages back. A page changed since the plan gets the same edits on its
    current text, or is skipped when the struck words are no longer there."""
    written: dict[str, int] = {}
    skipped: list[str] = []
    items: list[dict[str, Any]] = []
    raws: set[str] = set()
    reason = f"strike: {what.strip()}"[:200]
    for page in pages:
        node = await store.get_node(page.slug, include_sensitive=True)
        if node is None or node.get("archived_at"):
            skipped.append(page.slug)
            continue
        body = page.body
        if int(node["version"]) != page.version:
            # The page moved on since the plan (the night put a day under its week, someone patched it). The edits
            # are exact text, so they still apply where every one of them is still there; a page whose struck words
            # changed is left as it is rather than written over with the plan's older text.
            current = str(node["body_md"])
            if not all(old in current for old, _ in page.edits):
                skipped.append(page.slug)
                continue
            for old, new in page.edits:
                current = current.replace(old, new)
            body = current
        if body != node["body_md"]:
            changed = await store.patch_node(page.slug, body_md=body, reason=reason, actor=actor, expected_version=int(node["version"]))
            written[page.slug] = int(changed["version"])
        raws |= set(page.raws)
    if raws:
        ids = sorted(raws)
        marks = ", ".join("?" for _ in ids)
        items = [dict(r) for r in await store.db.fetchall(
            f"SELECT episode_slug, raw_id, level, quote, position FROM atlas_episode_items WHERE raw_id IN ({marks})", ids)]
        now = _now().isoformat()
        async with store.db.transaction() as conn:
            await conn.execute(f"DELETE FROM atlas_episode_items WHERE raw_id IN ({marks})", ids)
            for raw_id in ids:
                await conn.execute("INSERT OR IGNORE INTO atlas_dismissals(raw_id, by_key, at) SELECT id, ?, ? FROM atlas_raw_items WHERE id = ?",
                                   (key, now, raw_id))
    slugs = [*written, *(p.slug for p in pages if p.raws and p.slug not in written and p.slug not in skipped)]
    entry = await store.journal_add({
        "actor": actor, "action": "struck", "slugs": slugs[:200],
        "summary": say(lang, "journal.struck", pages=len(slugs), what=what.strip()[:200])[:500],
        "undo": {"op": "unstrike", "versions": written, "items": items, "key": key},
    })
    return {"pages": len(slugs), "written": list(written), "skipped": skipped, "messages": len(raws), "journal": entry}


async def reembed(service: Any, slugs: Iterable[str]) -> None:
    """The meaning of a page whose words changed, so a search by meaning stops finding the struck mention."""
    embed = getattr(service, "_embed", None)
    for slug in slugs:
        if embed is not None:
            await embed(slug)


async def revert_versions(store: Any, versions: Mapping[str, int]) -> list[str]:
    """Each page back to the text before the revision that made ``version`` of it: the undo of one change a tool made
    to many pages. ``undo_entry`` has already refused it if a page moved on since."""
    back: list[str] = []
    for slug, version in versions.items():
        revisions = await store.list_revisions(slug, include_sensitive=True, limit=50)
        made = next((r for r in revisions if int(r["version"]) == int(version)), None)
        if made is not None:
            await store.undo_node(slug, str(made["id"]))
            back.append(slug)
    return back


async def unstrike(store: Any, undo: Mapping[str, Any], *, actor: str) -> list[str]:
    """Undo of a strike from the journal: each page back to its text before, the items back in their episodes, the
    messages no longer dismissed. ``undo_entry`` has already refused it if a page changed after the strike."""
    back = await revert_versions(store, {str(k): int(v) for k, v in dict(undo.get("versions") or {}).items()})
    key = str(undo.get("key") or "")
    if key:
        await store.undismiss(key)
    for item in undo.get("items") or []:
        await store.db.execute(
            "INSERT OR IGNORE INTO atlas_episode_items(episode_slug, raw_id, level, quote, position) SELECT ?, ?, ?, ?, ? "
            "WHERE EXISTS (SELECT 1 FROM atlas_nodes WHERE slug = ? AND deleted_at IS NULL)",
            (item["episode_slug"], item["raw_id"], item["level"], item["quote"], int(item["position"]), item["episode_slug"]))
        if item["episode_slug"] not in back:
            back.append(str(item["episode_slug"]))
    return back


async def propose(store: Any, pages: Sequence[PageStrike], *, what: str, session_id: str) -> dict[str, Any]:
    """Freeze the plan as one pending strike for the operator's press; nothing is written."""
    if not what.strip():
        raise StrikeError("say in a few words what is struck; the operator reads it on the card")
    strike_id = "s" + secrets.token_hex(6)
    now = _now()
    await store.db.execute(
        "INSERT INTO atlas_strikes(id, session_id, what, pages_json, status, created_at, expires_at) VALUES (?, ?, ?, ?, 'pending', ?, ?)",
        (strike_id, session_id, what.strip()[:300], json.dumps([p.card() | {"body": p.body} for p in pages], ensure_ascii=False),
         now.isoformat(), (now + EXPIRES).isoformat()))
    return await view(store, strike_id)


def is_strike(item_id: str) -> bool:
    """A strike's id; a removal's is plain hex, so the card's one answer route tells them apart by the first letter."""
    return item_id.startswith("s")


async def _row(store: Any, strike_id: str) -> dict[str, Any]:
    row = await store.db.fetchone("SELECT * FROM atlas_strikes WHERE id = ?", (strike_id,))
    if row is None:
        raise AtlasNotFound(f"no strike {strike_id}")
    if row["status"] == "pending" and str(row["expires_at"]) < _now().isoformat():
        await store.db.execute("UPDATE atlas_strikes SET status = 'expired' WHERE id = ? AND status = 'pending'", (strike_id,))
        row = await store.db.fetchone("SELECT * FROM atlas_strikes WHERE id = ?", (strike_id,))
    return dict(row) if row is not None else {}


async def view(store: Any, strike_id: str) -> dict[str, Any]:
    """The card: what is struck, and per page its title with the changed lines before and after."""
    row = await _row(store, strike_id)
    pages = [{k: v for k, v in p.items() if k not in ("body", "edits")} for p in json.loads(row["pages_json"] or "[]")]
    return {"id": row["id"], "kind": "strike", "status": row["status"], "what": row["what"], "session_id": row["session_id"],
            "created_at": row["created_at"], "expires_at": row["expires_at"], "pages": pages if row["status"] == "pending" else [],
            "messages": sum(len(p.get("raws") or []) for p in pages) if row["status"] == "pending" else 0,
            "result": json.loads(row["result_json"] or "{}")}


async def pending(store: Any, session_id: str) -> list[dict[str, Any]]:
    rows = await store.db.fetchall("SELECT id FROM atlas_strikes WHERE session_id = ? AND status = 'pending' ORDER BY created_at DESC LIMIT 5",
                                   (session_id,))
    out = []
    for row in rows:
        found = await view(store, str(row["id"]))
        if found["status"] == "pending":
            out.append(found)
    return out


async def answer(service: Any, strike_id: str, action: str, *, keep: Sequence[str] = (), lang: str = "") -> dict[str, Any]:
    """The operator's press: strike the frozen plan (less the pages he unticked) or cancel it; answered once."""
    if action not in ("strike", "cancel"):
        raise StrikeError("action is strike or cancel")
    store = service.store
    current = await _row(store, strike_id)
    if current["status"] != "pending":
        raise AtlasConflict(f"this strike was already {current['status']}")
    async with store.db.transaction() as conn:
        claimed = await conn.execute("UPDATE atlas_strikes SET status = ?, answered_at = ? WHERE id = ? AND status = 'pending'",
                                     ("cancelled" if action == "cancel" else "done", _now().isoformat(), strike_id))
        if claimed.rowcount != 1:
            raise AtlasConflict("this strike was answered meanwhile")
    result: dict[str, Any] = {"action": action}
    if action == "strike":
        kept = set(keep)
        pages = [PageStrike(slug=p["slug"], title=p["title"], kind=p["kind"], role=p["role"], version=int(p["version"]),
                            edits=[(str(a), str(b)) for a, b in p.get("edits") or []], body=str(p["body"]), raws=list(p.get("raws") or []))
                 for p in json.loads(current["pages_json"] or "[]") if p["slug"] not in kept]
        done = await apply(store, pages, what=str(current["what"]), actor="operator", lang=lang, key=f"strike:{strike_id}")
        result |= {"pages": done["pages"], "skipped": len(done["skipped"]), "messages": done["messages"]}
        await reembed(service, done["written"])
    await store.db.execute("UPDATE atlas_strikes SET result_json = ?, pages_json = '[]' WHERE id = ?", (json.dumps(result), strike_id))
    return await view(store, strike_id)


__all__ = ["DIRECT_MOST", "MAX_PAGES", "PageStrike", "StrikeError", "answer", "apply", "find", "is_strike", "line_drops", "lines_with", "pending", "plan",
           "propose", "revert_versions", "unstrike", "view"]
