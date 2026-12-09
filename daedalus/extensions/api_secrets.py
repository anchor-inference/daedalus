"""The operator's secrets in the app: one bank of secrets, each granted to the chats and projects that may use it.

A value comes in on its own request. Every list and every write answers with the secret without its value;
the one way a value goes out is ``POST /api/secrets/{id}/reveal``, for the operator to read or copy, which
writes an audit line first and is never cached. A message names the secrets it carries; the value is never
part of a message.

Access is granted one secret at a time: to a chat, or to a project and with it every chat of the project
(``POST /api/secrets/{id}/access``), and taken back the same way. A grant that would show a chat two secrets
under one name is refused; the one exception is the store's own precedence, a chat's grant over its
project's.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from daedalus.security.operator_secrets import MAX_NOTE, MAX_VALUE, Secret, SecretError, normalise_name

if TYPE_CHECKING:
    from daedalus.app import Application


class SecretBody(BaseModel):
    """A new secret for the bank, and where it is granted from the start."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=64)
    value: str = Field(min_length=1, max_length=MAX_VALUE)
    note: str = Field(default="", max_length=MAX_NOTE)
    grant: str = Field(default="none", pattern="^(session|project|none)$")
    """``session``: to the chat ``session_id``; ``project``: to ``project_id``, or to the project of
    ``session_id``; ``none``: to nothing yet."""
    session_id: str = ""
    project_id: str = ""


class SecretChange(BaseModel):
    """What the operator changed; a field left out stays as it is. A value is replaced, never kept beside the old one."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=64)
    value: str | None = Field(default=None, min_length=1, max_length=MAX_VALUE)
    note: str | None = Field(default=None, max_length=MAX_NOTE)


class AccessBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: str = Field(pattern="^(session|project)$")
    target_id: str = Field(min_length=1, max_length=64)


class RevealBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    purpose: str = Field(default="reveal", pattern="^(reveal|copy)$")
    """Shown on screen or put on the clipboard: the audit says which."""


CLOSED_DOORS = ("panel", "device")
"""Ways in that never see a value. Neither door forwards any ``/api/secrets`` route today; the reveal
refuses them by name as well, so a later widening of either list cannot open it by accident."""


def _ephemeral(settings: str | None) -> bool:
    try:
        return bool(json.loads(settings or "{}").get("ephemeral"))
    except ValueError:
        return False


def register(api: FastAPI, app: Application, auth: Callable[..., Any]) -> None:
    manager = app.manager

    async def titles() -> dict[tuple[str, str], str]:
        sessions = {row["id"]: row["title"] for row in await app.db.fetchall("SELECT id, title FROM sessions")}
        projects = {row["id"]: row["name"] for row in await app.db.fetchall("SELECT id, name FROM projects")}
        return {**{("session", k): v for k, v in sessions.items()}, **{("project", k): v for k, v in projects.items()}}

    def shown(secret: Secret, names: dict[tuple[str, str], str], **extra: Any) -> dict[str, Any]:
        """The secret without its value, each grant with the title of its chat or project."""
        view = secret.public()
        view["access"] = [{**grant, "title": names.get((grant["kind"], grant["id"]), "")} for grant in view["access"]]
        return {**view, **extra}

    @api.get("/api/secrets")
    async def list_secrets(session_id: str = "", _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """The bank, or with ``session_id`` what that chat may use (and how: ``via``) and the rest of the bank."""
        names = await titles()
        if not session_id:
            # The sign-ins saved from the browser's private form are the operator's, never a chat's, so only
            # the whole list carries them. The projects are where Settings may grant a secret.
            return {
                "secrets": [shown(s, names) for s in manager.secrets.listed()],
                "logins": [login.public() for login in manager.secrets.saved_logins()], "projects": await grantable_projects(),
            }
        state = await manager.get_state(session_id)
        if state is None:
            raise HTTPException(404, "no such session")
        reached = manager.secrets.reach(session_id)
        mine = {secret.id for secret, _via in reached}
        project = state.project if state.project is not None and not state.project.settings.ephemeral else None
        return {
            "secrets": [shown(secret, names, via=via) for secret, via in reached],
            # The rest of the bank: attaching one of them grants it to this chat (or its project) first.
            "others": [shown(s, names) for s in manager.secrets.listed() if s.id not in mine],
            "project_id": project.id if project else None, "project_name": project.name if project else None,
        }

    async def grantable_projects() -> list[dict[str, str]]:
        """The projects a secret can be granted to: every one that is not a single chat's."""
        rows = await app.db.fetchall("SELECT id, name, settings FROM projects ORDER BY name")
        return [{"id": row["id"], "name": row["name"]} for row in rows if not _ephemeral(row["settings"])]

    async def target(kind: str, target_id: str) -> tuple[str, str]:
        """A chat or a project a secret may be granted to, or the refusal that says why not."""
        if kind == "session":
            if await app.db.fetchone("SELECT 1 FROM sessions WHERE id = ?", (target_id,)) is None:
                raise HTTPException(404, "no such session")
            return kind, target_id
        project = await app.db.fetchone("SELECT settings FROM projects WHERE id = ?", (target_id,))
        if project is None:
            raise HTTPException(404, "no such project")
        if _ephemeral(project["settings"]):
            # A chat's own throwaway project is the chat: a grant there would look shared and not be.
            raise HTTPException(400, "that project is a single chat's; grant the secret to the chat")
        return kind, target_id

    async def grant_of(body: SecretBody) -> tuple[str, str] | None:
        if body.grant == "none":
            return None
        if body.grant == "session":
            if not body.session_id:
                raise HTTPException(400, "a secret granted to a chat names the chat")
            return await target("session", body.session_id)
        if body.project_id:
            return await target("project", body.project_id)
        if not body.session_id:
            raise HTTPException(400, "a secret granted to a project names the project or one of its chats")
        state = await manager.get_state(body.session_id)
        if state is None:
            raise HTTPException(404, "no such session")
        if state.project is None or state.project.settings.ephemeral:
            raise HTTPException(400, "this chat is not in a project; grant the secret to the chat")
        return "project", state.project.id

    @api.post("/api/secrets")
    async def put_secret(body: SecretBody, who: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """A new secret in the bank, granted where ``grant`` says. Handed to a chat or a project that already
        has one of that name, it is that secret's new value instead: how a changed password is handed over."""
        grant = await grant_of(body)
        try:
            name = normalise_name(body.name)
            replaced = grant is not None and any(s.name == name for s in manager.secrets.granted_to(*grant))
            via = str(who.get("via") or "")
            if grant is None:
                secret = await manager.secrets.create(name, body.value, body.note, by=via)
            else:
                secret = await manager.secrets.put(grant[0], grant[1], name, body.value, body.note, by=via)
        except SecretError as exc:
            raise HTTPException(400, str(exc)) from exc
        await manager.secrets.audit(secret, "change" if replaced else "create", via)
        if grant is not None and not replaced:
            await manager.secrets.audit(secret, "grant", via)
        return shown(secret, await titles(), replaced=replaced)

    def found(secret_id: str) -> Secret:
        secret = manager.secrets.get(secret_id)
        if secret is None:
            raise HTTPException(404, "no such secret")
        return secret

    @api.get("/api/secrets/{secret_id}/access")
    async def secret_access(secret_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Where one secret is granted, with the titles of its chats and projects."""
        return {"access": shown(found(secret_id), await titles())["access"]}

    @api.post("/api/secrets/{secret_id}/access")
    async def grant_access(secret_id: str, body: AccessBody, who: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Let one more chat or project use a secret. Refused (409) when it would show a chat two secrets
        under one name."""
        found(secret_id)
        kind, target_id = await target(body.kind, body.target_id)
        via = str(who.get("via") or "")
        try:
            secret = await manager.secrets.grant_access(secret_id, kind, target_id, by=via)
        except SecretError as exc:
            raise HTTPException(409, str(exc)) from exc
        if secret is None:
            raise HTTPException(404, "no such secret")
        await manager.secrets.audit(secret, "grant", via)
        return shown(secret, await titles())

    @api.delete("/api/secrets/{secret_id}/access/{kind}/{target_id}")
    async def revoke_access(secret_id: str, kind: str, target_id: str, who: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Take a grant back; the secret stays in the bank. The answer carries what access is left, which is
        how the composer knows whether a secret it made for a draft is used anywhere else."""
        secret = found(secret_id)
        had = (kind, target_id) in secret.access
        await manager.secrets.revoke_access(secret_id, kind, target_id)
        if had:
            await manager.secrets.audit(secret, "revoke", str(who.get("via") or ""))
        return shown(secret, await titles())

    @api.patch("/api/secrets/{secret_id}")
    async def change_secret(secret_id: str, body: SecretChange, who: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Rename, give a new value, or change the note. The answer is the secret without its value."""
        found(secret_id)
        try:
            outcome = await manager.secrets.update(secret_id, name=body.name, value=body.value, note=body.note)
        except SecretError as exc:
            raise HTTPException(400, str(exc)) from exc
        if outcome is None:
            raise HTTPException(404, "no such secret")
        secret, changed = outcome
        for what in changed:
            await manager.secrets.audit(secret, {"name": "rename", "value": "change", "note": "note"}[what], str(who.get("via") or ""))
        return shown(secret, await titles(), changed=changed)

    @api.post("/api/secrets/{secret_id}/reveal")
    async def reveal_secret(secret_id: str, body: RevealBody | None = None, who: dict[str, Any] = Depends(auth)) -> JSONResponse:
        """One value, on its own request, for the operator to read or copy. Audited before it is answered,
        and marked so that no cache along the way keeps it."""
        if who.get("via") in CLOSED_DOORS:
            raise HTTPException(403, "a secret's value is shown only in the app")
        found(secret_id)
        revealed = await manager.secrets.reveal(secret_id, purpose=(body or RevealBody()).purpose, via=str(who.get("via") or ""))
        if revealed is None:
            raise HTTPException(409, "this secret's value cannot be opened: the key changed")
        _secret, value = revealed
        return JSONResponse({"value": value}, headers={"Cache-Control": "no-store", "Pragma": "no-cache"})

    @api.get("/api/secrets/{secret_id}/usage")
    async def secret_usage(secret_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Where the secret is named: the conversations it is granted to whose history carries its placeholder,
        and the trail of who looked at or changed it. Asked when the operator is about to remove it."""
        secret = found(secret_id)
        count, conversations = await manager.secrets.references(secret)
        return {"conversations": count, "titles": conversations, "audit": await manager.secrets.audit_trail(secret_id, 10)}

    @api.delete("/api/secrets/logins/{login_id}")
    async def forget_login(login_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Forget a sign-in saved from the browser's private form; the next request for its site asks for it again."""
        if not await manager.secrets.forget_login(login_id):
            raise HTTPException(404, "no such saved sign-in")
        return {"ok": True}

    @api.delete("/api/secrets/{secret_id}")
    async def delete_secret(secret_id: str, who: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        secret = found(secret_id)
        if not await manager.secrets.delete(secret_id):
            raise HTTPException(404, "no such secret")
        await manager.secrets.audit(secret, "delete", str(who.get("via") or ""))
        return {"ok": True}
