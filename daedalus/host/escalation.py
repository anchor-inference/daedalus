"""What waits on the operator under one conversation: its own requests and every helper's beneath it.

A helper's request is kept where it was made — a subagent's refusal in the subagent's ``policy_pending``,
a quick agent's move into the operator's Chrome on its leader's (the browser it drives is the leader's),
a hand-over on the browser group of whoever owns that browser — and is answered there: a grant has to
reach the session whose call it lets through, and wake that session, not another. What was missing was
the way up. The operator looks at the conversation they started; the helper's own screen is one nobody
opens, and the app read the leader's card off the leader's own transcript, so a helper's request was
announced ("1 action waits for you") with nowhere to answer it.

So the conversation the operator looks at is the top of the ``subagent_of`` chain (:func:`root_of`), and
:func:`waiting` lists, for it, every open request of it and of everything under it, each with enough to
draw a card without reading the asker's transcript: who owns it (where Allow is sent), who asked, what,
since when and until when. A link of the chain that cannot be read ends the walk where it is, so a
missing parent never sends a request to an unrelated conversation.

What is not under a conversation here, and why:

- A staff member's own requests go to its project's team (the orchestrator, or the operator through the
  team's request list), routed by the project's autonomy; a member's helpers are under the member.
- An agent started with ``SpawnAgent`` is a standing conversation of its own, in the operator's list and
  in a Telegram topic of its own, and its requests are on its own screen.
- A side question and the prompt coach call nothing that asks.
- A subagent asks its leader questions in its report (it has no ``AskUser``), so the only questions that
  reach the operator are the leader's own, on the leader's own card already.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from daedalus.host import quick_agent

PARENT_KEY = "subagent_of"

MAX_DEPTH = 8
"""How far down and up a chain is followed. A subagent starts none today; the bound keeps a corrupt
cycle or a runaway chain from turning one read of a screen into a crawl of the table."""

KIND_SELF = "self"
KIND_QUICK = "quick"
KIND_SUBAGENT = "subagent"
KIND_HELPER = "helper"


def kind_of(metadata: Mapping[str, Any], *, top: bool) -> str:
    """What a session is to the conversation the operator looks at: itself, or which kind of helper."""
    if top:
        return KIND_SELF
    if quick_agent.is_quick(metadata):
        return KIND_QUICK
    if metadata.get("atlas_helper"):
        return KIND_HELPER
    return KIND_SUBAGENT


def name_of(metadata: Mapping[str, Any], title: str) -> str:
    """The words the operator knows a helper by: the name its leader gave it, or a quick agent's task."""
    if quick_agent.is_quick(metadata):
        task = str(metadata.get("subagent_task") or "").strip().splitlines()
        return (task[0] if task else title.removeprefix("[quick] "))[:80]
    return str(metadata.get("subagent_name") or title.removeprefix("[sub] "))[:80]


def root_of_live(manager: Any, session_id: str) -> str:
    """The top of the chain as far as this process holds it, without reading the store.

    For the synchronous paths (an event announced from the policy gate). A running helper has its
    ancestors loaded (:meth:`SessionManager._load_capability_ancestors`), so this is the top for every
    helper that can ask anything; past a parent that is not held, the last known id is returned."""
    current = session_id
    seen = {current}
    for _ in range(MAX_DEPTH):
        state = manager.live_state(current)
        parent = str(state.metadata.get(PARENT_KEY) or "") if state is not None else ""
        if not parent or parent in seen:
            return current
        seen.add(parent)
        current = parent
    return current


async def _metadata(manager: Any, session_id: str) -> dict[str, Any] | None:
    state = manager.live_state(session_id)
    if state is not None:
        return state.metadata
    row = await manager.db.fetchone("SELECT metadata FROM sessions WHERE id = ?", (session_id,))
    if row is None:
        return None
    try:
        value = json.loads(row["metadata"] or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


async def root_of(manager: Any, session_id: str) -> str:
    """The conversation the operator looks at for ``session_id``: the top of its ``subagent_of`` chain."""
    current = session_id
    seen = {current}
    for _ in range(MAX_DEPTH):
        metadata = await _metadata(manager, current)
        parent = str((metadata or {}).get(PARENT_KEY) or "")
        if not parent or parent in seen or await _metadata(manager, parent) is None:
            return current
        seen.add(parent)
        current = parent
    return current


async def family(manager: Any, session_id: str) -> list[dict[str, Any]]:
    """The session and every session under it, the session first: id, title, metadata, kind and name.

    Read from the table, not the session list: a quick agent is in no list, which is the point of it."""
    top_meta = await _metadata(manager, session_id)
    if top_meta is None:
        return []
    top_state = manager.live_state(session_id)
    title = top_state.session.title if top_state is not None else ""
    if top_state is None:
        row = await manager.db.fetchone("SELECT title FROM sessions WHERE id = ?", (session_id,))
        title = str(row["title"]) if row is not None else ""
    out = [{"session_id": session_id, "title": title, "metadata": top_meta, "kind": KIND_SELF, "name": title, "parent": ""}]
    seen = {session_id}
    level = [session_id]
    for _ in range(MAX_DEPTH):
        if not level:
            break
        marks = ",".join("?" for _ in level)
        rows = await manager.db.fetchall(
            f"SELECT id, title, metadata FROM sessions WHERE json_valid(metadata) AND json_extract(metadata, '$.{PARENT_KEY}') IN ({marks}) ORDER BY created_at, id",  # noqa: S608 — placeholders only
            tuple(level),
        )
        level = []
        for row in rows:
            child = str(row["id"])
            if child in seen:
                continue
            seen.add(child)
            state = manager.live_state(child)
            if state is not None:
                metadata = state.metadata
            else:
                try:
                    metadata = json.loads(row["metadata"] or "{}")
                except (TypeError, ValueError):
                    metadata = {}
            out.append({
                "session_id": child, "title": str(row["title"] or ""), "metadata": metadata,
                "kind": kind_of(metadata, top=False), "name": name_of(metadata, str(row["title"] or "")), "parent": str(metadata.get(PARENT_KEY) or ""),
            })
            level.append(child)
    return out


def _who(member: Mapping[str, Any]) -> dict[str, str]:
    return {"session_id": str(member["session_id"]), "name": str(member["name"]), "kind": str(member["kind"])}


def _browsers(manager: Any) -> Any:
    agent = manager.service_hooks.get("browser") if getattr(manager, "service_hooks", None) is not None else None
    return getattr(agent, "service", None)


def _iso(value: Any) -> str:
    return str(value or "")


def _request(owner: Mapping[str, Any], asker: Mapping[str, Any], key: str, entry: Mapping[str, Any]) -> dict[str, Any]:
    """One open ``policy_pending`` entry as the app draws its card."""
    card = entry.get("card") if isinstance(entry.get("card"), Mapping) else {}
    blocked = entry.get("blocked") if isinstance(entry.get("blocked"), Mapping) else None
    similar = entry.get("similar") if isinstance(entry.get("similar"), Mapping) else None
    tool = str(entry.get("tool") or "")
    kind = "chrome" if "chrome" in card else "webgl" if "webgl" in card else "blocked" if blocked else "policy"
    out: dict[str, Any] = {
        "id": f"policy:{owner['session_id']}:{key}",
        "type": kind,
        "key": key,
        "owner": _who(owner),
        "asker": _who(asker),
        "tool": tool,
        "text": str(entry.get("text") or ""),
        "at": _iso(entry.get("at")),
    }
    if blocked is not None:
        out["blocked"] = str(blocked.get("reason") or "")
    if "chrome" in card and isinstance(card["chrome"], Mapping):
        out["chrome"] = {"name": str(card["chrome"].get("name") or "Chrome"), "reason": str(card["chrome"].get("reason") or "")}
    if entry.get("diff"):
        out["diff"] = str(entry["diff"])  # what an edit asked for in the operator's terminal would change
    if similar is not None and agent_free(owner):
        out["similar"] = str(similar.get("label") or "")
    if entry.get("server") and agent_free(owner):
        out["server"] = str(entry["server"])
    return out


def agent_free(owner: Mapping[str, Any]) -> bool:
    """Whether a standing grant may be offered on the owner's request: none once another agent's words
    reached its run, as :meth:`SessionManager.similar_of` and :meth:`SessionManager.server_of` refuse."""
    from daedalus.host import agent_talk  # Lazy: agent_talk imports the policy, which imports the host's config

    return agent_talk.touch_of(owner.get("metadata") or {}) is None


async def waiting(manager: Any, session_id: str) -> list[dict[str, Any]]:
    """Every request that waits on the operator in the conversation and under it, oldest first.

    ``type`` is ``policy`` (Allow / Deny, and the wider grants where ``similar`` or ``server`` say
    so), ``blocked`` (the auto-review's block, "Allow anyway"), ``chrome`` (the move into their
    Chrome), ``webgl``, ``handoff`` (something to do and mark done) or ``browser`` (a hand-over or a
    sign-in: the browser is opened, or the request declined). ``owner`` is the session the answer is
    sent to; ``asker`` is who made it, which differs for a quick agent asking on its leader's browser.
    ``until`` is when the request is withdrawn unanswered, where something waits on it with a limit."""
    members = await family(manager, session_id)
    if not members:
        return []
    by_id = {m["session_id"]: m for m in members}
    service = _browsers(manager)
    # A quick agent's waits, by the request they wait on: a Chrome ask is one key on the leader's
    # card, a hand-over one group of the leader's browser.
    waits: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
    if service is not None:
        for member in members:
            if member["kind"] != KIND_QUICK:
                continue
            for wait in service.operator_waits_of(member["session_id"]):
                slot = str(wait.get("group_id") or "") or f"chrome:{member['parent']}"
                waits[slot] = (member, wait)
    out: list[dict[str, Any]] = []
    for member in members:
        pending = member["metadata"].get("policy_pending") or {}
        for key, entry in pending.items():
            if not isinstance(entry, Mapping):
                continue
            asked_by = by_id.get(str(entry.get("asked_by") or "")) or member
            request = _request(member, asked_by, str(key), entry)
            if request["type"] == "chrome" and (found := waits.get(f"chrome:{member['session_id']}")) is not None:
                request["asker"] = _who(found[0])
                request["until"] = str(found[1].get("until") or "")
            out.append(request)
        for key, entry in (member["metadata"].get("policy_handoffs") or {}).items():
            if isinstance(entry, Mapping):
                out.append({
                    "id": f"handoff:{member['session_id']}:{key}", "type": "handoff", "key": str(key), "owner": _who(member), "asker": _who(member),
                    "tool": str(entry.get("tool") or ""), "text": str(entry.get("text") or ""), "at": _iso(entry.get("at")),
                })
    ids = list(by_id)
    marks = ",".join("?" for _ in ids)
    rows = await manager.db.fetchall(
        f"SELECT id, session_id, needs_json FROM browser_groups WHERE status = 'open' AND needs_json IS NOT NULL AND needs_json != '' AND session_id IN ({marks})",  # noqa: S608 — placeholders only
        tuple(ids),
    )
    for row in rows:
        try:
            need = json.loads(row["needs_json"] or "{}")
        except (TypeError, ValueError):
            continue
        if not isinstance(need, dict) or not need:
            continue
        owner = by_id[str(row["session_id"])]
        group = str(row["id"])
        found = waits.get(group)
        request = {
            "id": f"browser:{group}", "type": "browser", "key": "", "group_id": group, "owner": _who(owner), "asker": _who(found[0] if found else owner),
            "tool": "login" if need.get("login") else str(need.get("reason") or "other"), "text": str(need.get("what") or ""), "url": str(need.get("url") or ""), "at": _iso(need.get("at")),
        }
        if found is not None:
            request["until"] = str(found[1].get("until") or "")
        out.append(request)
    out.sort(key=lambda r: r["at"])
    return out


def counts_under(manager: Any) -> dict[str, int]:
    """For each conversation at the top of a chain this process holds, how many requests wait in the
    helpers under it; the session lists mark the top one as waiting for the operator by it.

    From the loaded sessions alone, as the lists' own status is: a helper that can ask is loaded."""
    out: dict[str, int] = {}
    for state in list(manager._states.values()):
        metadata = state.metadata
        if not metadata.get(PARENT_KEY):
            continue
        n = len(metadata.get("policy_pending") or {}) + len(metadata.get("policy_handoffs") or {})
        if n:
            root = root_of_live(manager, state.session.id)
            if root != state.session.id:
                out[root] = out.get(root, 0) + n
    return out


__all__ = ["KIND_HELPER", "KIND_QUICK", "KIND_SELF", "KIND_SUBAGENT", "counts_under", "family", "kind_of", "name_of", "root_of", "root_of_live", "waiting"]
