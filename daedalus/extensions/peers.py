"""Sessions can address neighbours by id or by an optional operator-assigned name.

A registration survives moving to another group. Resolve membership for each delivery and
again before returning an answer so that a name never confers access on its own.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import TYPE_CHECKING, Any

from daedalus.search import chats
from daedalus.security.redact import redact
from daedalus.security.untrusted import fenced, inert

if TYPE_CHECKING:
    from daedalus.app import Application

logger = logging.getLogger(__name__)

KV_KEY = "peers"
NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{1,31}$")
POLL_SECONDS = 3.0


class Peers:
    def __init__(self, app: Application) -> None:
        self.app = app

    async def registry(self) -> dict[str, str]:
        data = await self.app.db.kv_get(KV_KEY, {}) or {}
        return {str(k): str(v) for k, v in data.items()}

    async def register(self, name: str, session_id: str) -> None:
        name = name.strip().lower()
        if not NAME_RE.match(name):
            raise ValueError("a peer name is 2–32 characters: letters, digits, '-' or '_', starting with a letter")
        peers = await self.registry()
        peers = {k: v for k, v in peers.items() if v != session_id}  # one name per session
        peers[name] = session_id
        await self.app.db.kv_set(KV_KEY, peers)
        manager = self.app.manager
        state = await manager.get_state(session_id) if manager is not None else None
        if state is not None:
            state.metadata["peer_name"] = name
            state.session.metadata["peer_name"] = name
            await manager.sessions.update_metadata(session_id, state.session.metadata)

    async def forget(self, name: str) -> bool:
        peers = await self.registry()
        if name not in peers:
            return False
        peers.pop(name)
        await self.app.db.kv_set(KV_KEY, peers)
        return True

    async def visible(self, from_session: str) -> dict[str, str]:
        manager = self.app.manager
        assert manager is not None
        sender = await manager.get_state(from_session)
        if not sender or sender.guest_turn or sender.share_id:
            return {}
        return {name: sid for name, sid in (await self.registry()).items()
                if await chats.reachable(self.app.db, from_session, sid)}

    async def ask(self, *, from_session: str, name: str, prompt: str, wait: bool, timeout_minutes: int | None) -> dict[str, Any]:
        manager = self.app.manager
        assert manager is not None
        origin = await manager.get_state(from_session)
        if origin is not None and origin.metadata.get("subagent_of"):
            raise ValueError("a subagent asks no peers: put what the leader needs in your final reply, which is delivered to it")
        peers = await self.visible(from_session)
        target_id = peers.get(name.strip().lower())
        if target_id is None:
            raise ValueError(f"no peer named {name!r} in this project; known: {', '.join(sorted(peers)) or 'none'}")
        return await self.send(from_session=from_session, target_id=target_id, prompt=prompt, wait=wait, timeout_minutes=timeout_minutes)

    async def send(self, *, from_session: str, target_id: str, prompt: str, wait: bool, timeout_minutes: int | None) -> dict[str, Any]:
        manager = self.app.manager
        assert manager is not None
        prompt = inert(prompt)
        if not prompt or len(prompt) > 12000:
            raise ValueError("send 1 to 12000 characters")
        if timeout_minutes is not None and not 1 <= timeout_minutes <= 60:
            raise ValueError("timeout_minutes must be between 1 and 60")
        sender = await manager.get_state(from_session)
        if (not sender or sender.share_id or sender.guest_turn
                or not await chats.reachable(self.app.db, from_session, target_id)):
            raise ValueError("thread unavailable in this project or group")
        text = fenced(redact(prompt), kind="peer message", origin=f"session {from_session}",
                      source="another agent", quoted_by="the sender")
        text += ("\nAnswer in your final reply. It will be returned automatically." if wait else
                 "\nThe sender is not waiting. No acknowledgement needed.")
        try:
            run_id = await manager.submit(target_id, text, as_answer=False, origin=f"peer:{from_session}", peer_from=from_session)
        except KeyError as exc:
            raise ValueError("thread unavailable in this project or group") from exc
        if not wait:
            return {"session_id": target_id, "run_id": run_id, "answer": None}
        deadline = asyncio.get_running_loop().time() + 60 * (timeout_minutes or self.app.config.peers.wait_timeout_minutes)
        while asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(POLL_SECONDS)
            state = await manager.get_state(target_id)
            if not await chats.reachable(self.app.db, from_session, target_id):
                raise ValueError("thread no longer available")
            if state is None:
                raise RuntimeError("the peer session disappeared")
            if state.run_id != run_id:
                break
            if state.pending is not None:
                return {"session_id": target_id, "run_id": run_id, "answer": None, "note": "the peer is waiting for the operator's answer; ask again later"}
            if not state.running:
                break
        else:
            return {"session_id": target_id, "run_id": run_id, "answer": None, "note": "the peer did not finish in time; its answer will be in its topic"}
        # A later operator turn may have completed between polls. Match only our own run.
        answer = await manager.guest_answer(target_id, run_id)
        if not await chats.reachable(self.app.db, from_session, target_id):
            raise ValueError("thread no longer available")
        if not answer:
            return {"session_id": target_id, "run_id": run_id, "answer": None, "note": "the peer's run ended without a reply (it may have failed or been stopped); see its topic"}
        return {"session_id": target_id, "run_id": run_id, "answer": answer}

    async def service(self, op: str, **kwargs: Any) -> Any:
        if op == "send":
            return await self.send(**kwargs)
        if op == "ask":
            return await self.ask(**kwargs)
        if op == "list":
            return await self.visible(kwargs["from_session"])
        if op == "register":
            await self.register(kwargs["name"], kwargs["session_id"])
            return {"registered": kwargs["name"]}
        raise ValueError(op)


async def install(app: Application) -> list[asyncio.Task[None]]:
    peers = Peers(app)
    app.extensions["peers"] = peers
    assert app.manager is not None
    app.manager.service_hooks["peers"] = peers.service
    front = app.front
    if front is not None:

        async def cmd_peer(message, command) -> None:  # type: ignore[no-untyped-def]
            parts = (command.args or "").split()
            if len(parts) == 2 and parts[0] == "here":
                state = await front._session_for_message(message)
                if state is None or (front._is_general(message) and message.chat.type != "private"):
                    await message.answer("Use /peer here <name> inside a session topic.")
                    return
                try:
                    await peers.register(parts[1], state.session.id)
                except ValueError as exc:
                    await message.answer(str(exc))
                    return
                await message.answer(f"this session is now peer '{parts[1].lower()}': other sessions can AskPeer it")
                return
            if len(parts) == 2 and parts[0] == "forget":
                await message.answer("forgotten" if await peers.forget(parts[1].lower()) else "no such peer")
                return
            registry = await peers.registry()
            if not registry:
                await message.answer("No peers. In a session topic: /peer here <name>")
                return
            lines = []
            for name, sid in sorted(registry.items()):
                state = await app.manager.get_state(sid)  # type: ignore[union-attr]
                lines.append(f"• {name} → {state.session.title if state else sid} ({'running' if state and state.running else 'idle'})")
            await message.answer("\n".join(lines) + "\n\n/peer here <name> · /peer forget <name>")

        front.command_hooks["peer"] = cmd_peer
    return []


__all__ = ["Peers", "install"]
