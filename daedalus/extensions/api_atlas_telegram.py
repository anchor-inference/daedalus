"""The routes of Atlas's Telegram source: login, logout, the chat policy and the import jobs.

The shapes are the app's contract and are kept in one place, this module's handlers; every failure is the
HTTP status of a :class:`~daedalus.atlas.telegram_client.TelegramError` with ``{"code", "message",
"retry_after"?}`` as its detail, so the page translates the code and never parses a sentence. No answer
carries a secret: not the session, not the api_hash, not the QR login URL (only its picture), and the
phone masked.

Live state goes out as two ephemeral events, ``atlas.telegram.login`` (the login's shape) and
``atlas.import.progress``; ``GET /auth/state`` and ``GET /import/{id}`` answer the same shapes for a page
that polls.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import weakref
from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any, Literal

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from daedalus.atlas.crypto import AtlasCipher, key_path_for
from daedalus.atlas.telegram_client import TelegramAccount, TelegramError
from daedalus.atlas.telegram_importer import AtlasTelegram, TelegramImporter, queued_drop_submit
from daedalus.extensions.atlas import atlas_service, store_of
from daedalus.stores.atlas import RawItemResult

if TYPE_CHECKING:
    from daedalus.app import Application

logger = logging.getLogger(__name__)

_SERVICES: weakref.WeakKeyDictionary[Any, AtlasTelegram] = weakref.WeakKeyDictionary()


def telegram_services(app: Application) -> AtlasTelegram:
    """The application's one Telegram account and importer, built on first use.

    The ingest engine is looked up when a message is handed over, not when this is built: it registers
    itself as ``app.atlas_submit`` (``submit(text, files, source_kind, source_ref, when, job) -> drop id``), and
    until it does a message is kept as a queued drop for it to pick up.
    """
    found = _SERVICES.get(app)
    if found is not None:
        return found

    async def publish(event_type: str, payload: dict[str, Any]) -> None:
        try:
            bus = app.bus
        except RuntimeError:
            return
        await bus.publish(event_type, payload)

    # The application's one store, the Atlas service's own: one store per vault, because its lock is what
    # keeps an imported message's page from interleaving with an edit in the app, and the mode may be
    # switched on long after this holder was built.
    store = store_of(app)
    env = {"DAEDALUS_TG_API_ID": app.settings.atlas_tg_api_id, "DAEDALUS_TG_API_HASH": app.settings.atlas_tg_api_hash}
    account = TelegramAccount(store, AtlasCipher(key_path_for(app.settings.secrets_dir)), publish=publish, env=env)
    account.public_channels = lambda: bool(app.config.atlas.enrich and app.config.atlas.enrich_public_channels)
    fallback = queued_drop_submit(store)

    async def submit(text: str, files: list[RawItemResult], source_kind: str, source_ref: str, when: datetime, job: str = "",
                     forward: dict[str, Any] | None = None, author: dict[str, Any] | None = None) -> str:
        engine = getattr(app, "atlas_submit", None) or fallback
        return str(await engine(text, files, source_kind, source_ref, when, job, forward=forward, author=author))

    async def session_id() -> str | None:
        row = await account.session_row()
        return row["id"] if row is not None else None

    importer = TelegramImporter(store, account.bridge, submit, publish=publish, session_id=session_id)
    found = AtlasTelegram(account=account, importer=importer, store=store)
    _SERVICES[app] = found
    return found


async def install(app: Application) -> list[asyncio.Task[None]]:
    """Resume the import a restart interrupted, and close the Telegram connections at shutdown."""
    services = telegram_services(app)
    try:
        await services.importer.start_up()
    except Exception:  # noqa: BLE001 - a Telegram outage must not keep the host from starting
        logger.warning("Telegram imports could not be resumed at start", exc_info=True)

    async def keeper() -> None:
        try:
            await asyncio.Event().wait()
        finally:
            await services.importer.close()
            await services.account.close()

    return [asyncio.get_running_loop().create_task(keeper(), name="atlas-telegram")]


# -- bodies ---------------------------------------------------------------------------------------


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid")

    api_id: int | None = Field(default=None, ge=1)
    api_hash: str | None = Field(default=None, min_length=8, max_length=128)


class SendCodeBody(Credentials):
    phone: str = Field(min_length=5, max_length=32, pattern=r"^\+?[0-9 ()\-]+$")


class CodeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=3, max_length=16)


class PasswordBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    password: str = Field(min_length=1, max_length=512)


class PolicyChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chat_id: str = Field(min_length=1, max_length=32)
    policy: Literal["allowed", "denied", "default"]


class PolicyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chats: list[PolicyChange] = Field(min_length=1, max_length=500)


class ImportBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chat_id: str = Field(default="saved", min_length=1, max_length=32)
    since_date: date | None = None
    include_media: bool = True
    max_file_mb: float = Field(default=25, ge=1, le=2000)


def _refused(exc: TelegramError) -> HTTPException:
    return HTTPException(exc.status, exc.to_dict())


def register(api: FastAPI, app: Application, auth: Callable[..., Any]) -> None:
    def services() -> AtlasTelegram:
        return telegram_services(app)

    async def status_view() -> dict[str, Any]:
        svc = services()
        account = await svc.account.account()
        policy = await svc.account.policy()
        jobs = await svc.importer.list(limit=10)
        running = next((job for job in jobs if job["status"] == "running"), None)
        return {
            "configured": svc.account.configured(),
            "logged_in": account is not None,
            "account": account,
            "login": svc.account.login_view(),
            "policy": {"allowlist": sorted(policy.allowlist), "denylist": sorted(policy.denylist)},
            "imports": {"running": running, "recent": jobs},
        }

    @api.get("/api/atlas/telegram/status")
    async def telegram_status(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """The account, the login under way, the chat policy and the latest imports, in one answer."""
        return await status_view()

    @api.get("/api/atlas/telegram/auth/state")
    async def telegram_auth_state(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        return services().account.login_view()

    @api.post("/api/atlas/telegram/auth/qr/start")
    async def telegram_qr_start(body: Credentials | None = None, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """A QR login: the picture to scan in Telegram → Settings → Devices, refreshed by itself as it expires."""
        body = body or Credentials()
        try:
            return await services().account.start_qr(body.api_id, body.api_hash)
        except TelegramError as exc:
            raise _refused(exc) from None

    @api.post("/api/atlas/telegram/auth/send-code")
    async def telegram_send_code(body: SendCodeBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        phone = "+" + "".join(ch for ch in body.phone if ch.isdigit())
        try:
            return await services().account.send_code(phone, body.api_id, body.api_hash)
        except TelegramError as exc:
            raise _refused(exc) from None

    @api.post("/api/atlas/telegram/auth/verify-code")
    async def telegram_verify_code(body: CodeBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        try:
            return await services().account.verify_code(body.code)
        except TelegramError as exc:
            raise _refused(exc) from None

    @api.post("/api/atlas/telegram/auth/verify-password")
    async def telegram_verify_password(body: PasswordBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        try:
            return await services().account.verify_password(body.password)
        except TelegramError as exc:
            raise _refused(exc) from None

    @api.post("/api/atlas/telegram/auth/cancel")
    async def telegram_auth_cancel(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        return await services().account.cancel_login()

    @api.post("/api/atlas/telegram/logout")
    async def telegram_logout(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """End the session in Telegram and erase it here; a running import is paused first."""
        svc = services()
        running = svc.importer.running_job_id()
        if running is not None:
            with contextlib.suppress(TelegramError):
                await svc.importer.pause(running)
        try:
            return await svc.account.logout()
        except TelegramError as exc:
            raise _refused(exc) from None

    @api.get("/api/atlas/telegram/chats")
    async def telegram_chats(
        query: str = "", kind: str = "all", limit: int = 200, _: dict[str, Any] = Depends(auth)
    ) -> dict[str, Any]:
        """Every chat by name with its policy; listing reads no message."""
        svc = services()
        try:
            bridge = await svc.account.bridge()
            chats = [chat.to_dict() async for chat in bridge.iter_dialogs(query=query, kind=kind, limit=max(1, min(limit, 1000)))]
        except TelegramError as exc:
            raise _refused(exc) from None
        except ValueError as exc:
            raise HTTPException(400, {"code": "invalid", "message": str(exc)}) from None
        policy = await svc.account.policy()
        return {"chats": chats, "policy": {"allowlist": sorted(policy.allowlist), "denylist": sorted(policy.denylist)}}

    @api.patch("/api/atlas/telegram/chats/policy")
    async def telegram_chats_policy(body: PolicyBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        try:
            policy = await services().account.set_policy([(change.chat_id, change.policy) for change in body.chats])
        except TelegramError as exc:
            raise _refused(exc) from None
        except ValueError as exc:
            raise HTTPException(400, {"code": "invalid", "message": "a chat id is a number or 'saved'"}) from exc
        return {"policy": {"allowlist": sorted(policy["allowlist"]), "denylist": sorted(policy["denylist"])}}

    @api.get("/api/atlas/telegram/imports")
    async def telegram_imports(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        return {"jobs": await services().importer.list(limit=50)}

    @api.post("/api/atlas/telegram/import", status_code=201)
    async def telegram_import(body: ImportBody | None = None, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        body = body or ImportBody()
        since = datetime(body.since_date.year, body.since_date.month, body.since_date.day, tzinfo=UTC) if body.since_date else None
        try:
            job = await services().importer.start(chat_id=body.chat_id, since_date=since, include_media=body.include_media,
                                                  max_file_mb=body.max_file_mb)
        except TelegramError as exc:
            raise _refused(exc) from None
        return {"job": job}

    @api.get("/api/atlas/telegram/import/estimate")
    async def telegram_import_estimate(chat_id: str = "saved", since_date: date | None = None, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """What importing ``chat_id`` now would compile and cost: the messages it would read (from ``since_date``
        when one is chosen, so the line under the form follows the date as it is edited), and the Atlas
        service's estimate for them (the model, the money, the minutes, whether to confirm). ``messages`` is
        null when Telegram would not count the range; ``known`` says which."""
        since = datetime(since_date.year, since_date.month, since_date.day, tzinfo=UTC) if since_date else None
        try:
            counted = await services().importer.pending(chat_id, since)
        except TelegramError as exc:
            raise _refused(exc) from None
        messages = counted or 0
        service = atlas_service(app)
        if service is None:
            return {"messages": counted, "known": counted is not None, "since_date": since_date.isoformat() if since_date else None,
                    "compiler": None, "usd": 0.0, "tokens": None, "measured": False, "usd_per_drop": 0.0,
                    "minutes": None, "confirm": False, "threshold_usd": 0.0}
        # What the operator removed before is skipped, and the estimate says how much: a chat named by its number
        # counts its own messages, Saved Messages (named "saved") every Telegram message removed.
        prefix = f"tg:{chat_id}:" if chat_id.lstrip("-").isdigit() else "tg:"
        removed = await service.store.removed_count(prefix, since=since.isoformat() if since else None)
        return {**await service.estimate(messages), "messages": counted, "known": counted is not None,
                "since_date": since_date.isoformat() if since_date else None, "removed": removed}

    @api.get("/api/atlas/telegram/import/{job_id}")
    async def telegram_import_get(job_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        try:
            return {"job": await services().importer.get(job_id)}
        except TelegramError as exc:
            raise _refused(exc) from None

    @api.post("/api/atlas/telegram/import/{job_id}/pause")
    async def telegram_import_pause(job_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Pause after the message in hand is handed over; the checkpoint stays where it is."""
        try:
            return {"job": await services().importer.pause(job_id)}
        except TelegramError as exc:
            raise _refused(exc) from None

    @api.post("/api/atlas/telegram/import/{job_id}/resume")
    async def telegram_import_resume(job_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        try:
            return {"job": await services().importer.resume(job_id)}
        except TelegramError as exc:
            raise _refused(exc) from None

    @api.post("/api/atlas/telegram/import/{job_id}/cancel")
    async def telegram_import_cancel(job_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        try:
            return {"job": await services().importer.cancel(job_id)}
        except TelegramError as exc:
            raise _refused(exc) from None

__all__ = ["install", "register", "telegram_services"]
