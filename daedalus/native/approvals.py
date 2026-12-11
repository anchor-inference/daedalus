"""The calls of a native run that wait for the operator, and how a client's own request becomes a card.

The core ends a turn on a refused call and starts another when the operator allows it. A native client
cannot be told "ask again later": its tool call, or its own permission request, is one request waiting
for one answer. So the call is held here, on a future, while the session shows the same card the core's
refusal would have raised, and whatever closes that card — Allow, Refuse, the request expiring, the run
being stopped — wakes it.
"""

from __future__ import annotations

import asyncio
import json
import shlex
from typing import Any, Literal

from daedalus.native.contract import NativeApproval

Verdict = Literal["allow", "deny", "expired", "stopped"]
"""How a held call ended: the card's own three endings, and the run being stopped under it."""


class HeldCalls:
    """Every native call waiting for the operator, by session.

    A permission is keyed by the policy's approval key, which is what the card's buttons name; several
    calls may wait on one key (the same command asked twice), and one answer wakes them all. A question
    is keyed by its tool call id, as the pending-question row is.
    """

    def __init__(self) -> None:
        self._permissions: dict[tuple[str, str], list[asyncio.Future[Verdict]]] = {}
        self._questions: dict[tuple[str, str], asyncio.Future[str | None]] = {}
        self._woken: set[str] = set()

    def permission(self, session_id: str, key: str) -> asyncio.Future[Verdict]:
        future: asyncio.Future[Verdict] = asyncio.get_running_loop().create_future()
        self._permissions.setdefault((session_id, key), []).append(future)
        return future

    def forget(self, session_id: str, key: str, future: asyncio.Future[Verdict]) -> None:
        """Stop waiting without an answer: the hold ran out, and the card stays open for a later one."""
        waiting = self._permissions.get((session_id, key))
        if waiting is None:
            return
        if future in waiting:
            waiting.remove(future)
        if not waiting:
            del self._permissions[(session_id, key)]

    def resolve(self, session_id: str, key: str, verdict: str) -> int:
        """Wake every call waiting on ``key`` with the card's answer; how many there were."""
        waiting = self._permissions.pop((session_id, key), [])
        ended: Verdict = "allow" if verdict == "allow" else "deny" if verdict == "deny" else "expired"
        woken = 0
        for future in waiting:
            if not future.done():
                future.set_result(ended)
                woken += 1
        if woken and ended == "allow":
            self._woken.add(session_id)
        return woken

    def took(self, session_id: str) -> bool:
        """Whether the grant just published woke a held call, asked once.

        The host tells an agent whose call was refused to repeat it after a grant. A held call needs no
        telling: it is the call, and the nudge would arrive as a second instruction to do it again."""
        if session_id in self._woken:
            self._woken.discard(session_id)
            return True
        return False

    def question(self, session_id: str, tool_call_id: str) -> asyncio.Future[str | None]:
        future: asyncio.Future[str | None] = asyncio.get_running_loop().create_future()
        self._questions[(session_id, tool_call_id)] = future
        return future

    def asked(self, session_id: str, tool_call_id: str) -> bool:
        future = self._questions.get((session_id, tool_call_id))
        return future is not None and not future.done()

    def answer(self, session_id: str, tool_call_id: str, text: str) -> bool:
        future = self._questions.pop((session_id, tool_call_id), None)
        if future is None or future.done():
            return False
        future.set_result(text)
        return True

    def release(self, session_id: str) -> int:
        """End every wait of the session: its run was stopped, and nobody is left to read an answer."""
        ended = 0
        for (owner, key), waiting in list(self._permissions.items()):
            if owner != session_id:
                continue
            del self._permissions[(owner, key)]
            for future in waiting:
                if not future.done():
                    future.set_result("stopped")
                    ended += 1
        for (owner, call_id), future in list(self._questions.items()):
            if owner != session_id:
                continue
            del self._questions[(owner, call_id)]
            if not future.done():
                future.set_result(None)
                ended += 1
        return ended

    def waiting(self, session_id: str) -> int:
        permissions = sum(len(waiting) for (owner, _), waiting in self._permissions.items() if owner == session_id)
        return permissions + sum(1 for (owner, _), future in self._questions.items() if owner == session_id and not future.done())


CLIENT_TOOL_NAMES = {"Read": "Read", "NotebookRead": "Read", "Glob": "Find", "Grep": "Search", "WebSearch": "WebSearch", "WebFetch": "WebFetch"}
"""A client's own tool, by its name there, as the Daedalus tool the policy has rules for."""


def _command(value: Any) -> str:
    """A command as one line: Codex names it as the words it will run."""
    if isinstance(value, list | tuple):
        return shlex.join(str(word) for word in value)
    return str(value or "")


def policy_call(approval: NativeApproval) -> tuple[str, dict[str, Any]]:
    """The Daedalus tool call a client's own request is judged as, so one policy answers for both.

    A command is ``Exec`` with its ``command`` and ``cwd``; a file change is ``Edit`` with its ``path``
    or ``paths``; a fetch is ``WebFetch`` with its ``url``. Anything else is asked under the client's
    own tool name with what it said about it. The names are the policy's, which reads commands, paths
    and hosts out of exactly these arguments: the same rule then stops ``rm -rf`` whether the core's
    shell or the client's would have run it.

    Each client says what it is about to do in its own words, and all of them are read here: Codex
    names the command and the changed files outright, Claude Code and Antigravity hand over the
    tool's own input (``input``), and Antigravity names the files a call touches (``locations``).
    """
    detail = dict(approval.detail)
    given = detail.get("input") if isinstance(detail.get("input"), dict) else {}
    if approval.kind == "exec":
        command = _command(detail.get("command") or given.get("command") or given.get("CommandLine")) or approval.title
        arguments: dict[str, Any] = {"command": command}
        cwd = detail.get("cwd") or given.get("cwd") or given.get("Cwd")
        if cwd:
            arguments["cwd"] = str(cwd)
        return "Exec", arguments
    if approval.kind == "edit":
        named = [detail.get("path"), *(detail.get("paths") or []), given.get("file_path"), given.get("notebook_path"), given.get("path")]
        named += [entry.get("path") for key in ("changes", "locations") for entry in detail.get(key) or [] if isinstance(entry, dict)]
        paths = list(dict.fromkeys(str(path) for path in named if path))
        if len(paths) == 1:
            return "Edit", {"path": paths[0]}
        return "Edit", {"paths": paths} if paths else {"path": approval.title}
    url = detail.get("url") or given.get("url")
    if url:
        return "WebFetch", {"url": str(url)}
    if given:
        arguments = dict(given)
        if "path" not in arguments and (arguments.get("file_path") or arguments.get("notebook_path")):
            arguments["path"] = str(arguments.get("file_path") or arguments.get("notebook_path"))
        return CLIENT_TOOL_NAMES.get(approval.tool_name, approval.tool_name or "Tool"), arguments
    return CLIENT_TOOL_NAMES.get(approval.tool_name, approval.tool_name or "Tool"), detail


def question_payload(approval: NativeApproval) -> dict[str, Any]:
    """A client's free question in the shape the app's question card reads (``ask_user_payload``)."""
    question = str(approval.detail.get("question") or approval.title)
    described = [str(text or "") for text in approval.detail.get("descriptions") or []]
    return {
        "questions": [
            {
                "question": question,
                "header": approval.detail.get("header"),
                "options": [
                    {"label": option, "description": (described[index] or None) if index < len(described) else None, "preview": None}
                    for index, option in enumerate(approval.options)
                ],
                "multiSelect": bool(approval.detail.get("multi_select")),
                # Always: a client's question may be an open one, and an operator with no listed
                # option that fits must still be able to say so.
                "allow_custom": True,
            }
        ]
    }


def answer_text(result: str) -> str:
    """The words of the operator's answer, out of the JSON the answer endpoint shapes for the model."""
    try:
        shaped = json.loads(result)
    except ValueError:
        return result
    parts: list[str] = []
    for answer in shaped.get("answers") or [] if isinstance(shaped, dict) else []:
        parts.extend(str(choice) for choice in answer.get("selected") or [])
        if answer.get("custom"):
            parts.append(str(answer["custom"]))
    return "; ".join(parts) if parts else result


__all__ = ["HeldCalls", "Verdict", "answer_text", "policy_call", "question_payload"]
