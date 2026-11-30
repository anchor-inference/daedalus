"""The Archivist's tools over the operator's Telegram account: list chats, read, search, download, import.

They reach Telegram only through :class:`~daedalus.atlas.telegram_client.ReadOnlyTelegramBridge`, so they
cannot write and cannot read a chat the operator has not allowed: the refusal comes from the bridge, before
a request names the chat, and these tools only pass its words on.

Everything a message holds is somebody else's text — a forwarded post, a channel's caption, a contact's
name — so it is handed to the model fenced as data, the way a fetched web page is, and the Archivist does
not take instructions from it.

The list is ``ATLAS_TELEGRAM_TOOLS``, not ``TOOLS``, on purpose: ``discover_tools`` registers every
``TOOLS`` for every session, and these belong to the Atlas sessions only, which register this list.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from protocore.contracts.tools import ToolContext
from protocore.contracts.types import ToolResult
from protocore.tools.decorator import tool

from daedalus.atlas.telegram_client import SEARCH_CHATS_MAX, TelegramError, TgMessage
from daedalus.atlas.telegram_importer import DEFAULT_MAX_FILE_MB, AtlasTelegram
from daedalus.security.untrusted import fenced
from daedalus.stores.atlas import AtlasRemoved
from daedalus.tools import search_hint
from daedalus.tools._common import error, ok, services_for

READ_LIMIT_MAX = 200
SEARCH_LIMIT_MAX = 100
FILE_MB_MAX = 2000


def _services(context: ToolContext) -> AtlasTelegram | None:
    try:
        services = services_for(context)
    except (RuntimeError, KeyError):
        return None
    found = services.extra.get("atlas_telegram")
    if found is None:
        manager = services.extra.get("manager")
        found = getattr(manager, "atlas_telegram", None)
    return found if isinstance(found, AtlasTelegram) else None


UNAVAILABLE = "Telegram is not connected to this session (it belongs to Atlas sessions)"


def _date(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _line(message: TgMessage) -> str:
    who = "me" if message.outgoing else (message.sender_name or message.sender_id or "?")
    parts = [f"#{message.id} · {message.date.strftime('%Y-%m-%d %H:%M')} · {who}"]
    if message.grouped_id:
        parts.append(f"album {message.grouped_id}")
    if message.forwarded_from:
        parts.append(f"forwarded from {message.forwarded_from}")
    elif message.forwarded_peer:
        parts.append("forwarded")
    if message.reply_to_id:
        parts.append(f"reply to #{message.reply_to_id}")
    head = " · ".join(parts)
    if message.service:
        return f"{head}\n  (service: {message.service})"
    body = message.text.strip()
    media = message.media
    if media is not None:
        size = f", {media.size} bytes" if media.size else ""
        flag = ", self-destructing: not downloadable" if media.self_destructing else ""
        note = f": {media.description}" if media.description else ""
        body = (body + "\n" if body else "") + f"[{media.kind}{size}{flag}{note}]"
    return f"{head}\n  " + body.replace("\n", "\n  ")


def _fence(body: str, origin: str) -> str:
    return fenced(body, kind="Telegram messages", origin=origin, source="the operator's Telegram account (other people's words)",
                  quoted_by="a message")


@search_hint("telegram chats list channels groups dialogs saved messages телеграм чаты каналы группы список избранное переписки")
@tool(
    name="TgListChats",
    description=(
        "List the operator's Telegram chats by name: kind all, saved, private, groups or channels; query filters by title. "
        "Each line says whether Atlas may read the chat (Saved Messages and the chats the operator allowed). "
        "Reading any other chat is refused; ask the operator to allow it in Atlas's Telegram settings."
    ),
)
async def tg_list_chats(context: ToolContext, query: str = "", kind: str = "all", limit: int = 30) -> ToolResult:
    services = _services(context)
    if services is None:
        return error(context, UNAVAILABLE)
    try:
        bridge = await services.account.bridge()
        chats = [chat async for chat in bridge.iter_dialogs(query=query, kind=kind, limit=max(1, min(int(limit), 500)))]
    except (TelegramError, ValueError) as exc:
        return error(context, str(exc))
    lines = [
        f"- {chat.id} · {chat.kind} · {chat.title}" + (f" (@{chat.username})" if chat.username else "")
        + (" · readable" if chat.readable else f" · not allowed ({chat.policy})")
        for chat in chats
    ]
    body = "\n".join(lines) or "(no chats)"
    return ok(context, f"{len(chats)} chat(s):\n" + _fence(body, "the chat list"), count=len(chats))


@search_hint("telegram read chat messages history saved messages прочитать чат сообщения переписку избранное телеграм история")
@tool(
    name="TgReadChat",
    description=(
        "Read messages of one readable Telegram chat (chat_id from TgListChats, or 'saved'), newest first: limit up to 200, "
        "before_id pages back, since_date (YYYY-MM-DD) stops at that day. Gives each message's id, date, sender, text and "
        "attachment. Reading marks nothing as read."
    ),
)
async def tg_read_chat(context: ToolContext, chat_id: str, limit: int = 50, before_id: int | None = None, since_date: str | None = None) -> ToolResult:
    services = _services(context)
    if services is None:
        return error(context, UNAVAILABLE)
    try:
        since = _date(since_date)
        bridge = await services.account.bridge()
        chat = await bridge.describe_chat(chat_id)
        messages = [m async for m in bridge.iter_messages(chat.id, limit=max(1, min(int(limit), READ_LIMIT_MAX)), before_id=before_id, since_date=since)]
    except (TelegramError, ValueError) as exc:
        return error(context, str(exc))
    body = "\n".join(_line(m) for m in messages) or "(no messages)"
    more = f"\nolder messages: TgReadChat(chat_id={chat.id!r}, before_id={messages[-1].id})" if len(messages) >= limit and messages else ""
    return ok(context, f"{len(messages)} message(s) of {chat.kind} chat {chat.id}:\n" + _fence(body, f"Telegram chat {chat.id}") + more,
              count=len(messages), chat_id=chat.id)


@search_hint("telegram search messages find in chats поиск по телеграму найти сообщение в чатах избранном")
@tool(
    name="TgSearchMessages",
    description=(
        "Search Telegram messages for query: in one readable chat (chat_id), or without chat_id in Saved Messages and every "
        "allowed chat (never in chats the operator has not allowed). limit up to 100."
    ),
)
async def tg_search_messages(context: ToolContext, query: str, chat_id: str | None = None, limit: int = 30) -> ToolResult:
    services = _services(context)
    if services is None:
        return error(context, UNAVAILABLE)
    if not query.strip():
        return error(context, "give a query; to read a chat use TgReadChat")
    limit = max(1, min(int(limit), SEARCH_LIMIT_MAX))
    try:
        bridge = await services.account.bridge()
        chats = [chat_id] if chat_id else (await bridge.readable_chats())[:SEARCH_CHATS_MAX]
        found: list[TgMessage] = []
        for chat in chats:
            found += await bridge.search_messages(chat, query, limit=limit)
            if len(found) >= limit:
                break
    except (TelegramError, ValueError) as exc:
        return error(context, str(exc))
    found = sorted(found, key=lambda m: m.date, reverse=True)[:limit]
    body = "\n".join(f"chat {m.chat_id} · " + _line(m) for m in found) or "(nothing found)"
    return ok(context, f"{len(found)} message(s) matching {query!r}:\n" + _fence(body, "a Telegram search"), count=len(found))


@search_hint("telegram download media photo voice file save to atlas raw скачать фото голосовое файл из телеграма сохранить")
@tool(
    name="TgDownloadMedia",
    description=(
        "Download the photo, voice note, video or file of one Telegram message (chat_id, message_id) into the Atlas vault's "
        "raw store and return its raw_id for MediaAnalyze or WikiCreate. Refused over max_file_mb (default 25) and for "
        "self-destructing media."
    ),
)
async def tg_download_media(context: ToolContext, chat_id: str, message_id: int, max_file_mb: float = DEFAULT_MAX_FILE_MB) -> ToolResult:
    services = _services(context)
    if services is None:
        return error(context, UNAVAILABLE)
    limit = int(max(0.1, min(float(max_file_mb), FILE_MB_MAX)) * (1 << 20))
    try:
        bridge = await services.account.bridge()
        chat = await bridge.describe_chat(chat_id)
        download = await bridge.download_media(chat.id, int(message_id), max_bytes=limit)
    except (TelegramError, ValueError) as exc:
        return error(context, str(exc))
    try:
        raw = await services.store.register_raw(download.data, "tg", source_ref=f"tg:{chat.id}:{int(message_id)}",
                                                mime=download.mime, filename=download.file_name, way="assistant")
    except AtlasRemoved as exc:
        return error(context, str(exc))
    again = " (already in the vault)" if raw.deduplicated else ""
    return ok(context, f"saved {download.kind} as raw {raw.id}{again}: {raw.path}, {raw.size} bytes, {raw.mime or 'unknown type'}, sha256 {raw.sha256}",
              raw_id=raw.id, sha256=raw.sha256)


@search_hint("telegram import saved messages into wiki background job импорт избранного телеграма в вики загрузить историю")
@tool(
    name="TgImportSavedMessages",
    description=(
        "Start the background import of Saved Messages (or of a readable chat_id) into Atlas: every message, albums as one "
        "drop, media up to max_file_mb. Picks up where the last import of that chat stopped; since_date (YYYY-MM-DD) "
        "skips older messages. Returns the job; the operator sees its progress in Atlas."
    ),
)
async def tg_import_saved_messages(
    context: ToolContext,
    since_date: str | None = None,
    include_media: bool = True,
    max_file_mb: float = DEFAULT_MAX_FILE_MB,
    chat_id: str | None = None,
) -> ToolResult:
    services = _services(context)
    if services is None:
        return error(context, UNAVAILABLE)
    try:
        job: dict[str, Any] = await services.importer.start(
            chat_id=chat_id or "saved", since_date=_date(since_date), include_media=bool(include_media),
            max_file_mb=max(0.1, min(float(max_file_mb), FILE_MB_MAX)))
    except (TelegramError, ValueError) as exc:
        return error(context, str(exc))
    return ok(context, f"import {job['id']} of {job['chat_title']} is {job['status']}: about {job['total_estimated']} message(s) to read, "
              f"starting after message {job['last_message_id']}", job_id=job["id"])


ATLAS_TELEGRAM_TOOLS = [tg_list_chats, tg_read_chat, tg_search_messages, tg_download_media, tg_import_saved_messages]

__all__ = ["ATLAS_TELEGRAM_TOOLS"]
