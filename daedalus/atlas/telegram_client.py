"""The operator's own Telegram account, read through a user session that cannot write.

Atlas imports what the operator kept in Telegram, so it logs in as the operator, not as a bot. A user
session can do everything the operator can, which is exactly why the wrapper here is built so that it
cannot: the promise "Atlas only reads" holds in three places, each enough on its own.

- :class:`ReadOnlyTelegramBridge` has no method that sends, edits, deletes, forwards, reacts, marks as
  read, joins, leaves or changes anything, and keeps the Telethon client in a private slot. What it
  returns is plain data (:class:`TgMessage`, :class:`TgDialog`, …): a Telethon ``Message`` carries
  ``.reply()``, ``.delete()``, ``.click()`` and the client itself, so it never leaves the class.
- The client it wraps is :class:`_ReadOnlyClient`, whose request funnel (``_call``, through which every
  Telethon method sends) refuses any request outside :data:`READ_REQUESTS` and :data:`LOGIN_REQUESTS`.
  Even code that dug the client out of the bridge could not send a message, mark a chat as read or tell
  the sender a voice note was listened to: those are requests, and they are not on the lists.
- Which chats may be read is decided in the bridge, below every tool and route: after login only Saved
  Messages; any other chat only once the operator allowed it, and the denylist always wins.

Two read paths are deliberately narrowed further. A search always names one chat: Telethon's
``iter_messages(None, search=…)`` is a global search across every chat, which would read the chats the
operator never allowed. And the media of a self-destructing message is never downloaded: the sender sent it
to be seen once, and keeping a copy in the vault would undo that.

:class:`TelegramAccount` is the account's life around the bridge: the QR and phone logins, the session
string sealed with the Atlas cipher, the chat policy in ``atlas_tg_sessions``, and logout. Nothing secret
is logged or returned: no session string, api_hash, code, password or QR login URL, and the phone only
masked.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import logging
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import segno
from telethon import TelegramClient, errors, utils
from telethon.sessions import StringSession
from telethon.tl import functions
from telethon.tl.tlobject import TLRequest

from daedalus.atlas.crypto import AtlasCipher, AtlasCryptoError
from daedalus.stores.atlas import AtlasStore

logger = logging.getLogger(__name__)

LOGIN_TIMEOUT_SECONDS = 600
"""A login abandoned half-way (a QR nobody scanned, a code never typed) is dropped after this long, so a
forgotten tab does not keep a Telegram connection open for days."""

_USERNAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]{3,31}$")
"""A public Telegram username, the only way a channel outside the allowlist is ever named."""

SEARCH_CHATS_MAX = 20
"""How many readable chats one search without a chat walks: each is its own request, and a search that
fans out over hundreds of allowed channels would hit Telegram's flood limits for one question."""

READ_REQUESTS: frozenset[type[TLRequest]] = frozenset({
    functions.users.GetUsersRequest,
    functions.users.GetFullUserRequest,
    functions.messages.GetDialogsRequest,
    functions.messages.GetPeerDialogsRequest,
    functions.messages.GetPinnedDialogsRequest,
    functions.messages.GetHistoryRequest,
    functions.messages.SearchRequest,
    functions.messages.GetMessagesRequest,
    functions.messages.GetChatsRequest,
    functions.messages.GetFullChatRequest,
    functions.channels.GetMessagesRequest,
    functions.channels.GetChannelsRequest,
    functions.channels.GetFullChannelRequest,
    functions.contacts.ResolveUsernameRequest,
    functions.upload.GetFileRequest,
    # A popular file may be redirected to Telegram's CDN, which serves the same bytes encrypted.
    functions.upload.GetCdnFileRequest,
    functions.help.GetCdnConfigRequest,
    functions.help.GetConfigRequest,
    functions.help.GetNearestDcRequest,
    functions.updates.GetStateRequest,
    functions.updates.GetDifferenceRequest,
    functions.updates.GetChannelDifferenceRequest,
    # A file kept on another data centre is fetched with an authorization exported from the home one;
    # the export grants nothing new, it lends the same session to the other data centre.
    functions.auth.ExportAuthorizationRequest,
    functions.auth.ImportAuthorizationRequest,
})
"""Every request the reading session may send. ``messages.SearchGlobal`` is left out on purpose (it reads
every chat, allowed or not), and so are ``messages.GetMessagesViews`` (it counts a view) and every
``Read…`` request (they mark messages, mentions or a voice note's contents as read)."""

LOGIN_REQUESTS: frozenset[type[TLRequest]] = frozenset({
    functions.auth.SendCodeRequest,
    functions.auth.SignInRequest,
    functions.auth.CheckPasswordRequest,
    functions.account.GetPasswordRequest,
    functions.auth.ExportLoginTokenRequest,
    functions.auth.ImportLoginTokenRequest,
    functions.auth.LogOutRequest,
})
"""The handshake that makes the session and the one request that ends it."""

ALLOWED_REQUESTS: frozenset[type[TLRequest]] = READ_REQUESTS | LOGIN_REQUESTS


# -- errors ----------------------------------------------------------------------------------------


class TelegramError(RuntimeError):
    """A failure the routes and tools answer with a stable ``code`` (the UI translates the code)."""

    code = "telegram_error"
    status = 502

    def __init__(self, message: str, *, retry_after: int | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after

    def to_dict(self) -> dict[str, Any]:
        body: dict[str, Any] = {"code": self.code, "message": str(self)}
        if self.retry_after is not None:
            body["retry_after"] = self.retry_after
        return body


def _error(code: str, status: int) -> type[TelegramError]:
    return type("".join(part.title() for part in code.split("_")), (TelegramError,), {"code": code, "status": status})


TelegramNotConfigured = _error("telegram_not_configured", 400)
ApiCredentialsInvalid = _error("api_credentials_invalid", 400)
AlreadyLoggedIn = _error("already_logged_in", 409)
LoginInProgress = _error("login_in_progress", 409)
NoLoginInProgress = _error("no_login_in_progress", 409)
PhoneInvalid = _error("phone_invalid", 400)
PhoneBanned = _error("phone_banned", 400)
CodeInvalid = _error("code_invalid", 400)
CodeExpired = _error("code_expired", 400)
PasswordInvalid = _error("password_invalid", 400)
NotLoggedIn = _error("not_logged_in", 409)
SessionRevoked = _error("session_revoked", 409)
ChatNotAllowed = _error("chat_not_allowed", 403)
ChatNotFound = _error("chat_not_found", 404)
MessageNotFound = _error("message_not_found", 404)
MediaUnavailable = _error("media_unavailable", 409)
TelegramUnavailable = _error("telegram_unavailable", 503)


class FloodWait(TelegramError):
    code = "flood_wait"
    status = 429

    def __init__(self, seconds: int) -> None:
        super().__init__(f"Telegram asks to wait {seconds} s before the next request", retry_after=int(seconds))
        self.seconds = int(seconds)


class PasswordRequired(TelegramError):
    """The account has a cloud password: the login goes on with :meth:`ReadOnlyTelegramBridge.sign_in_password`."""

    code = "password_required"
    status = 200


class MediaTooLarge(TelegramError):
    code = "media_too_large"
    status = 413

    def __init__(self, size: int, limit: int) -> None:
        super().__init__(f"the file is {size} bytes, over the {limit} byte limit")
        self.size = size
        self.limit = limit


class MediaSelfDestructing(TelegramError):
    code = "media_self_destructing"
    status = 409


class ReadOnlyViolation(RuntimeError):
    """A request outside the allowlists reached the client. It is a defect in this host, never a user error.

    Not a ``PermissionError``: that is an ``OSError``, which the connection handling treats as a dropped
    network and retries, and a refused write must stop loudly instead."""


# -- the guarded client ---------------------------------------------------------------------------


def _requests_of(request: Any) -> list[Any]:
    return list(request) if utils.is_list_like(request) else [request]


def check_request(request: Any) -> None:
    """Refuse ``request`` (or any of a list of them) unless its type is on :data:`ALLOWED_REQUESTS`."""
    for item in _requests_of(request):
        if type(item) not in ALLOWED_REQUESTS:
            raise ReadOnlyViolation(f"{type(item).__name__} is not a read request; the Atlas Telegram session only reads")


class _ReadOnlyClient(TelegramClient):  # type: ignore[misc]
    """Telethon's client with its one request funnel guarded. Every high-level method (``send_message``,
    ``delete_messages``, ``send_read_acknowledge``…) ends in ``_call``, so refusing here refuses them all
    before a byte goes out."""

    async def _call(self, sender: Any, request: Any, ordered: bool = False, flood_sleep_threshold: int | None = None) -> Any:
        check_request(request)
        return await super()._call(sender, request, ordered=ordered, flood_sleep_threshold=flood_sleep_threshold)


ClientFactory = Callable[..., Any]
"""``factory(session_string, api_id, api_hash, *, receive_updates) -> client``; tests pass a fake."""


def telethon_client(session_string: str, api_id: int, api_hash: str, *, receive_updates: bool) -> Any:
    """The real client. Flood waits are never slept inside Telethon (``flood_sleep_threshold=0``): a route
    answers ``flood_wait`` with the seconds, and the importer sleeps them itself and shows the timer.
    Only the login client receives updates, because a QR login completes on ``updateLoginToken``."""
    return _ReadOnlyClient(
        StringSession(session_string or None),
        api_id,
        api_hash,
        receive_updates=receive_updates,
        flood_sleep_threshold=0,
        device_model="Daedalus Atlas",
        app_version="read-only",
    )


# -- plain data -----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TgMe:
    user_id: str
    username: str
    display_name: str
    phone_masked: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class TgDialog:
    id: str
    title: str
    kind: str
    """``saved`` · ``private`` · ``bot`` · ``group`` · ``channel``."""
    username: str
    unread_count: int
    last_message_at: datetime | None
    policy: str
    """``allowed`` · ``denied`` · ``default``."""
    readable: bool

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["last_message_at"] = self.last_message_at.isoformat() if self.last_message_at else None
        return out


@dataclass(frozen=True, slots=True)
class TgMedia:
    kind: str
    """``photo`` · ``voice`` · ``audio`` · ``video`` · ``video_note`` · ``sticker`` · ``document`` ·
    ``webpage`` · ``geo`` · ``contact`` · ``poll`` · ``other``."""
    mime: str
    size: int
    file_name: str
    duration: int
    self_destructing: bool
    downloadable: bool
    description: str
    """What a model can know without the file: a link preview's address and title, a poll's question,
    a contact's name, a place's coordinates."""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class TgMessage:
    id: int
    chat_id: str
    date: datetime
    text: str
    sender_id: str
    sender_name: str
    outgoing: bool
    grouped_id: int | None
    reply_to_id: int | None
    forwarded_from: str
    service: str
    """The kind of a service message ("the title changed", "someone joined"); empty for a real message."""
    media: TgMedia | None
    forwarded_peer: str = ""
    """The id of the chat or person a forward came from when Telegram gave no name for it; the importer
    names it from the account's dialogs, and says only "forwarded" when it cannot. Never shown as is."""
    forward_channel: str = ""
    """The public username of the broadcast channel a forward came from, taken from the entity Telegram sent
    with the message (no request); empty for a forward from a person, a group or a channel without a public
    name, which is how the lookup of a forward's original post is kept away from anything private."""
    forward_post: int | None = None
    """The forwarded post's id in that channel, so its original and its continuation can be read."""
    forward_user: str = ""
    """The public username of the person (not a bot) a forward came from, from the entity sent with the message:
    an exact key for that person's page. Nothing of theirs is ever read by it."""

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["date"] = self.date.isoformat()
        return out


@dataclass(frozen=True, slots=True)
class TgChannel:
    """A public broadcast channel as the lookup of a saved post reads it."""

    id: str
    username: str
    title: str
    about: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class TgDownload:
    data: bytes
    mime: str
    file_name: str
    size: int
    kind: str


@dataclass(frozen=True, slots=True)
class TgQrToken:
    url: str
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class TgSentCode:
    phone_code_hash: str
    via: str


@dataclass(frozen=True, slots=True)
class ChatPolicy:
    allowlist: frozenset[str] = frozenset()
    denylist: frozenset[str] = frozenset()
    public_channels: bool = False
    """Whether a public broadcast channel the operator's saved posts come from may be read without being on
    the allowlist (see :meth:`ReadOnlyTelegramBridge.public_channel`). Off unless the account's owner turned
    it on, so a bridge built without the setting reads nothing beyond the lists."""

    def verdict(self, chat_id: str) -> str:
        if chat_id in self.denylist:
            return "denied"
        if chat_id in self.allowlist:
            return "allowed"
        return "default"

    def readable(self, chat_id: str, me_id: str) -> bool:
        if chat_id in self.denylist:
            return False
        return chat_id == me_id or chat_id in self.allowlist


def mask_phone(phone: str) -> str:
    """``+79991234567`` as ``+7•••••••67``: enough to recognise one's own number, not enough to dial it."""
    digits = "".join(ch for ch in phone if ch.isdigit())
    if len(digits) < 5:
        return "•" * len(digits)
    return f"+{digits[0]}{'•' * (len(digits) - 3)}{digits[-2:]}"


def _display_name(entity: Any) -> str:
    if entity is None:
        return ""
    title = getattr(entity, "title", None)
    if title:
        return str(title)
    name = " ".join(str(part) for part in (getattr(entity, "first_name", None), getattr(entity, "last_name", None)) if part)
    return name or str(getattr(entity, "username", None) or "")


def _peer_id(peer: Any) -> str:
    try:
        return str(utils.get_peer_id(peer))
    except (TypeError, ValueError, AttributeError):
        return ""


_SERVICE_WORDS = {
    "MessageActionChatEditTitle": "the title changed",
    "MessageActionChatEditPhoto": "the photo changed",
    "MessageActionChatAddUser": "someone was added",
    "MessageActionChatDeleteUser": "someone left or was removed",
    "MessageActionChatJoinedByLink": "someone joined by link",
    "MessageActionPinMessage": "a message was pinned",
    "MessageActionChatCreate": "the group was created",
    "MessageActionChannelCreate": "the channel was created",
    "MessageActionPhoneCall": "a call",
    "MessageActionHistoryClear": "the history was cleared",
}


def _service_of(message: Any) -> str:
    action = getattr(message, "action", None)
    if action is None:
        return ""
    name = type(action).__name__
    return _SERVICE_WORDS.get(name, name.removeprefix("MessageAction").lower() or "service")


def _media_of(message: Any) -> TgMedia | None:
    media = getattr(message, "media", None)
    if media is None:
        return None
    ttl = getattr(media, "ttl_seconds", None)
    file = getattr(message, "file", None)
    mime = str(getattr(file, "mime_type", None) or "") if file is not None else ""
    size = int(getattr(file, "size", None) or 0) if file is not None else 0
    name = str(getattr(file, "name", None) or "") if file is not None else ""
    duration = int(getattr(file, "duration", None) or 0) if file is not None else 0
    description = ""
    downloadable = True
    if getattr(message, "voice", None):
        kind = "voice"
    elif getattr(message, "video_note", None):
        kind = "video_note"
    elif getattr(message, "audio", None):
        kind = "audio"
    elif getattr(message, "video", None):
        kind = "video"
    elif getattr(message, "sticker", None):
        kind = "sticker"
    elif getattr(message, "photo", None):
        kind = "photo"
        mime = mime or "image/jpeg"
    elif getattr(message, "document", None):
        kind = "document"
    else:
        downloadable = False
        preview = getattr(message, "web_preview", None)
        geo = getattr(message, "geo", None)
        contact = getattr(message, "contact", None)
        poll = getattr(message, "poll", None)
        if preview is not None:
            kind = "webpage"
            description = " · ".join(str(part) for part in (getattr(preview, "url", None), getattr(preview, "title", None)) if part)
        elif geo is not None:
            kind = "geo"
            description = f"{getattr(geo, 'lat', '')}, {getattr(geo, 'long', '')}"
        elif contact is not None:
            kind = "contact"
            description = " ".join(str(part) for part in (getattr(contact, "first_name", None), getattr(contact, "last_name", None)) if part)
        elif poll is not None:
            kind = "poll"
            question = getattr(getattr(poll, "poll", None), "question", None)
            description = str(getattr(question, "text", question) or "")
        else:
            kind = "other"
    return TgMedia(
        kind=kind, mime=mime, size=size, file_name=name, duration=duration,
        self_destructing=bool(ttl), downloadable=downloadable and not ttl, description=description,
    )


def _public_broadcast(entity: Any) -> bool:
    """A channel anyone can read without joining: a broadcast channel (not a group) with a public username."""
    return bool(entity is not None and getattr(entity, "broadcast", False) and not getattr(entity, "megagroup", False)
                and getattr(entity, "username", None))


def _forward_user(message: Any) -> str:
    sender = getattr(getattr(message, "forward", None), "sender", None)
    if sender is None or getattr(sender, "bot", False) or getattr(sender, "broadcast", False) or getattr(sender, "title", None):
        return ""
    return str(getattr(sender, "username", None) or "")


def _forwarded_from(message: Any) -> tuple[str, str, str, int | None]:
    """``(name, peer id, public channel, post id)`` of a forward's origin: the name Telegram gave, else the chat
    or person it resolved from the entities that came with the message (no request is made for it), else the
    bare peer id for the importer to name. A raw "peer -100…" in the text told the operator and the compiler
    nothing. The public channel's username is given only when that entity is a public broadcast channel."""
    header = getattr(message, "fwd_from", None)
    if header is None:
        return "", "", "", None
    forward = getattr(message, "forward", None)
    chat = getattr(forward, "chat", None)
    channel = str(chat.username) if _public_broadcast(chat) else ""
    post = getattr(header, "channel_post", None)
    post_id = int(post) if channel and post else None
    name = getattr(header, "from_name", None) or getattr(header, "post_author", None)
    if name and not channel:
        return str(name), "", "", None
    for entity in (chat, getattr(forward, "sender", None)):
        if entity is not None and (shown := _display_name(entity)):
            return shown, "", channel, post_id
    if name:
        return str(name), "", channel, post_id
    peer = getattr(header, "from_id", None)
    return "", (_peer_id(peer) if peer is not None else "") or "unknown", channel, post_id


def _message_of(message: Any, chat_id: str) -> TgMessage:
    date = getattr(message, "date", None) or datetime.fromtimestamp(0, UTC)
    reply = getattr(message, "reply_to", None)
    sender = getattr(message, "sender", None)
    sender_id = getattr(message, "sender_id", None)
    forwarded = _forwarded_from(message)
    return TgMessage(
        id=int(message.id),
        chat_id=chat_id,
        date=date if date.tzinfo else date.replace(tzinfo=UTC),
        text=str(getattr(message, "message", None) or ""),
        sender_id=str(sender_id) if sender_id is not None else "",
        sender_name=_display_name(sender) or str(getattr(message, "post_author", None) or ""),
        outgoing=bool(getattr(message, "out", False)),
        grouped_id=int(message.grouped_id) if getattr(message, "grouped_id", None) else None,
        reply_to_id=int(reply.reply_to_msg_id) if reply is not None and getattr(reply, "reply_to_msg_id", None) else None,
        forwarded_from=forwarded[0],
        service=_service_of(message),
        media=_media_of(message),
        forwarded_peer=forwarded[1],
        forward_channel=forwarded[2],
        forward_post=forwarded[3],
        forward_user=_forward_user(message) if getattr(message, "fwd_from", None) is not None else "",
    )


def _kind_of(dialog: Any, me_id: str) -> str:
    chat_id = str(dialog.id)
    if chat_id == me_id:
        return "saved"
    if getattr(dialog, "is_user", False):
        return "bot" if getattr(getattr(dialog, "entity", None), "bot", False) else "private"
    if getattr(dialog, "is_channel", False) and not getattr(dialog, "is_group", False):
        return "channel"
    return "group"


KIND_FILTERS = {
    "all": None,
    "saved": {"saved"},
    "private": {"private", "bot"},
    "groups": {"group"},
    "channels": {"channel"},
}


@contextlib.contextmanager
def _translated(on_revoked: Callable[[], None] | None = None) -> Iterator[None]:
    """Telethon's errors as the host's. A revoked session is reported to the account before it is raised,
    so the stored session is erased the first time any caller meets it."""
    try:
        yield
    except TelegramError:
        raise
    except ReadOnlyViolation:
        raise
    except errors.SessionPasswordNeededError:
        raise PasswordRequired("the account has a cloud password") from None
    except errors.FloodWaitError as exc:
        raise FloodWait(int(getattr(exc, "seconds", 0) or 0)) from None
    except (errors.AuthKeyUnregisteredError, errors.SessionRevokedError, errors.SessionExpiredError,
            errors.UserDeactivatedError, errors.AuthKeyDuplicatedError) as exc:
        if on_revoked is not None:
            on_revoked()
        raise SessionRevoked("Telegram no longer accepts this session; log in again") from exc
    except (errors.ChannelPrivateError, errors.ChatIdInvalidError, errors.PeerIdInvalidError) as exc:
        raise ChatNotFound("no such chat in this account, or it is no longer reachable") from exc
    except (TimeoutError, ConnectionError, OSError) as exc:
        raise TelegramUnavailable("Telegram could not be reached") from exc
    except errors.RPCError as exc:
        raise TelegramError(f"Telegram refused the request ({type(exc).__name__})") from exc


_SENT_CODE_WORDS = {
    "SentCodeTypeApp": "app",
    "SentCodeTypeSms": "sms",
    "SentCodeTypeCall": "call",
    "SentCodeTypeFlashCall": "flash_call",
    "SentCodeTypeMissedCall": "missed_call",
    "SentCodeTypeEmailCode": "email",
    "SentCodeTypeFragmentSms": "fragment",
}


# -- the bridge -----------------------------------------------------------------------------------


class ReadOnlyTelegramBridge:
    """Reads one Telegram account and hands back plain data, within the operator's chat policy.

    ``policy`` is read before every chat-scoped call rather than cached, so a chat the operator denies in
    the app is refused on the very next read, by a tool already running included. ``on_revoked`` is told
    when Telegram says the session is dead.
    """

    __slots__ = ("__client", "__policy", "__on_revoked", "__me", "__qr", "__lock")

    def __init__(
        self,
        client: Any,
        policy: Callable[[], Awaitable[ChatPolicy]],
        *,
        on_revoked: Callable[[], None] | None = None,
    ) -> None:
        self.__client = client
        self.__policy = policy
        self.__on_revoked = on_revoked
        self.__me: TgMe | None = None
        self.__qr: Any = None
        self.__lock = asyncio.Lock()

    # connection

    async def connect(self) -> None:
        with _translated():
            if not self.__client.is_connected():
                await self.__client.connect()

    async def disconnect(self) -> None:
        with contextlib.suppress(Exception):
            await self.__client.disconnect()

    async def is_authorized(self) -> bool:
        with _translated():
            return bool(await self.__client.is_user_authorized())

    def session_string(self) -> str:
        """The session as Telethon serialises it; the account seals it at once and keeps no plain copy."""
        return str(self.__client.session.save())

    # who

    async def get_me(self) -> TgMe:
        if self.__me is None:
            with _translated(self.__on_revoked):
                user = await self.__client.get_me()
            if user is None:
                raise NotLoggedIn("the Telegram session is not logged in")
            self.__me = self.__me_of(user)
        return self.__me

    @staticmethod
    def __me_of(user: Any) -> TgMe:
        return TgMe(
            user_id=str(user.id),
            username=str(getattr(user, "username", None) or ""),
            display_name=_display_name(user),
            phone_masked=mask_phone(str(getattr(user, "phone", None) or "")),
        )

    # policy

    async def __chat(self, chat_id: str | int) -> tuple[str, int]:
        """The marked id of a readable chat, or :class:`ChatNotAllowed` before any request names it."""
        me = await self.get_me()
        text = str(chat_id).strip()
        if text.lower() in ("saved", "me", "self", "saved messages"):
            text = me.user_id
        try:
            peer = int(text)
        except ValueError:
            raise ChatNotFound(f"{chat_id!r} is not a chat id; take one from the chat list") from None
        policy = await self.__policy()
        if not policy.readable(str(peer), me.user_id):
            raise ChatNotAllowed(
                "this chat is not allowed for Atlas; only the operator can allow it, in Atlas's Telegram settings"
            )
        return str(peer), peer

    async def __entity(self, peer: int) -> Any:
        """The input entity of ``peer``. The session caches entities in memory only, so after a restart a
        numeric id resolves once the dialogs were listed; listing them is a read, so it is done here."""
        with _translated(self.__on_revoked):
            try:
                return await self.__client.get_input_entity(peer)
            except ValueError:
                async for _ in self.__client.iter_dialogs():
                    pass
            try:
                return await self.__client.get_input_entity(peer)
            except ValueError:
                raise ChatNotFound("no such chat in this account") from None

    async def readable_chats(self) -> list[str]:
        """Saved Messages and the allowed chats, minus the denied ones."""
        me = await self.get_me()
        policy = await self.__policy()
        ids = [me.user_id, *sorted(policy.allowlist)]
        return [chat for chat in dict.fromkeys(ids) if policy.readable(chat, me.user_id)]

    async def describe_chat(self, chat_id: str | int) -> TgDialog:
        """One readable chat as the list shows it; refused like a read when it is not allowed."""
        key, peer = await self.__chat(chat_id)
        me = await self.get_me()
        policy = await self.__policy()
        if key == me.user_id:
            return TgDialog(key, "Saved Messages", "saved", me.username, 0, None, policy.verdict(key), True)
        entity = await self.__entity(peer)
        with _translated(self.__on_revoked):
            full = await self.__client.get_entity(entity)
        kind = "channel" if getattr(full, "broadcast", False) else "group" if getattr(full, "title", None) else (
            "bot" if getattr(full, "bot", False) else "private")
        return TgDialog(key, _display_name(full), kind, str(getattr(full, "username", None) or ""), 0, None,
                        policy.verdict(key), True)

    # reading

    async def iter_dialogs(self, *, query: str = "", kind: str = "all", limit: int = 200) -> AsyncIterator[TgDialog]:
        """Every chat of the account, by name, so the operator can choose; listing reads no message."""
        if kind not in KIND_FILTERS:
            raise ValueError(f"kind is one of {', '.join(KIND_FILTERS)}")
        wanted = KIND_FILTERS[kind]
        me = await self.get_me()
        policy = await self.__policy()
        needle = query.casefold().strip()
        sent = 0
        with _translated(self.__on_revoked):
            async for dialog in self.__client.iter_dialogs():
                chat_id = str(dialog.id)
                chat_kind = _kind_of(dialog, me.user_id)
                title = "Saved Messages" if chat_kind == "saved" else str(getattr(dialog, "name", "") or "")
                if wanted is not None and chat_kind not in wanted:
                    continue
                if needle and needle not in title.casefold():
                    continue
                date = getattr(dialog, "date", None)
                yield TgDialog(
                    id=chat_id,
                    title=title,
                    kind=chat_kind,
                    username=str(getattr(getattr(dialog, "entity", None), "username", None) or ""),
                    unread_count=int(getattr(dialog, "unread_count", 0) or 0),
                    last_message_at=date if date is None or date.tzinfo else date.replace(tzinfo=UTC),
                    policy=policy.verdict(chat_id),
                    readable=policy.readable(chat_id, me.user_id),
                )
                sent += 1
                if sent >= limit:
                    return

    async def iter_messages(
        self,
        chat_id: str | int,
        *,
        limit: int = 50,
        before_id: int | None = None,
        after_id: int | None = None,
        since_date: datetime | None = None,
        oldest_first: bool = False,
    ) -> AsyncIterator[TgMessage]:
        """Messages of one readable chat. Newest first by default (``before_id`` pages back); with
        ``oldest_first`` they come in id order after ``after_id``, which is how an import walks a chat so
        its checkpoint is a single high-water mark. Reading marks nothing as read: the history request has
        no such side effect, and the read requests are not on the client's list."""
        key, peer = await self.__chat(chat_id)
        entity = await self.__entity(peer)
        kwargs: dict[str, Any] = {"limit": max(1, min(int(limit), 500))}
        if oldest_first:
            kwargs.update(reverse=True, offset_id=int(after_id or 0))
            if since_date is not None:
                kwargs["offset_date"] = since_date
        else:
            if before_id:
                kwargs["offset_id"] = int(before_id)
            if after_id:
                kwargs["min_id"] = int(after_id)
        with _translated(self.__on_revoked):
            async for message in self.__client.iter_messages(entity, **kwargs):
                converted = _message_of(message, key)
                if oldest_first and after_id and converted.id <= after_id:
                    # Telegram may honour the date over the id when both are given; the checkpoint is the
                    # promise, so nothing at or before it is handed back twice.
                    continue
                if since_date is not None and converted.date < since_date:
                    if oldest_first:
                        continue
                    return
                yield converted

    async def search_messages(self, chat_id: str | int, query: str, *, limit: int = 30) -> list[TgMessage]:
        """Messages of one readable chat holding ``query``. There is no global form on purpose."""
        if not query.strip():
            raise ValueError("an empty search would return the whole chat; use iter_messages")
        key, peer = await self.__chat(chat_id)
        entity = await self.__entity(peer)
        found: list[TgMessage] = []
        with _translated(self.__on_revoked):
            async for message in self.__client.iter_messages(entity, search=query, limit=max(1, min(int(limit), 200))):
                found.append(_message_of(message, key))
        return found

    async def count_messages(self, chat_id: str | int, *, since: datetime | None = None, after_id: int = 0) -> int | None:
        """How many messages the chat holds, as Telegram counts them (one request for one message). With
        ``since`` or ``after_id``, how many of them are newer than both.

        The range is counted from where a history request lands: asked for the one message just before the
        date (or the id), Telegram says how many messages are newer than the one it returned. A search with
        no words and a lower date was used before, and Telegram answers that with the whole chat's count
        whatever the bounds, so every range read "4657". None comes back when Telegram does not say the
        position, so the caller says "so far" rather than a number it made up."""
        _, peer = await self.__chat(chat_id)
        entity = await self.__entity(peer)
        if since is None and not after_id:
            with _translated(self.__on_revoked):
                found = await self.__client.get_messages(entity, limit=1)
            return int(getattr(found, "total", None) or len(found or ()))
        counts: list[int] = []
        for offset_id, offset_date in ((int(after_id) + 1 if after_id else 0, None), (0, since)):
            if not offset_id and offset_date is None:
                continue
            newer = await self.__newer_than(entity, offset_id, offset_date)
            if newer is None:
                return None
            counts.append(newer)
        return min(counts)

    async def __newer_than(self, entity: Any, offset_id: int, offset_date: datetime | None) -> int | None:
        """The messages newer than the last one before ``offset_id`` or ``offset_date``; None when unknown."""
        request = functions.messages.GetHistoryRequest(
            peer=entity, offset_id=offset_id, offset_date=offset_date, add_offset=0, limit=1, max_id=0, min_id=0, hash=0)
        try:
            with _translated(self.__on_revoked):
                result = await self.__client(request)
        except (FloodWait, SessionRevoked):
            raise
        except TelegramError:
            return None
        messages = list(getattr(result, "messages", None) or ())
        total = getattr(result, "count", None)
        if not messages:
            # Nothing is older than the bound: every message of the chat is in the range.
            return int(total) if total is not None else None
        position = getattr(result, "offset_id_offset", None)
        return int(position) if position is not None else None

    # public channels: the one way past the allowlist, and only to what anyone can read

    async def __public(self, username: str) -> tuple[Any, TgChannel]:
        """The public broadcast channel named ``username``, or :class:`ChatNotAllowed`.

        This is the privacy rule of looking up where a saved post came from, kept here rather than in a
        caller: a channel is read past the allowlist only when the operator turned that on, when it is a
        broadcast channel (never a group) with a public username that anyone can read without joining, and
        when it is not on the deny list. A person, a group, a private channel have no public username to be
        named by, so nothing of theirs is ever asked for; the refusal for a missing setting comes before any
        request. Resolving a public name joins nothing and marks nothing read."""
        name = username.strip().lstrip("@")
        if not _USERNAME.match(name):
            raise ChatNotFound(f"{username!r} is not a public channel's name")
        policy = await self.__policy()
        if not policy.public_channels:
            raise ChatNotAllowed("reading the public channels saved posts come from is switched off")
        with _translated(self.__on_revoked):
            try:
                entity = await self.__client.get_entity(name)
            except (ValueError, TypeError):
                raise ChatNotFound(f"no public channel is called {name}") from None
        key = _peer_id(entity) or str(getattr(entity, "id", ""))
        if key in policy.denylist:
            raise ChatNotAllowed("this channel is on the deny list")
        if not _public_broadcast(entity):
            raise ChatNotAllowed("only a public broadcast channel is read this way; a person, a group or a private channel is not")
        about = ""
        with _translated(self.__on_revoked):
            with contextlib.suppress(errors.RPCError):
                full = await self.__client(functions.channels.GetFullChannelRequest(channel=entity))
                about = str(getattr(getattr(full, "full_chat", None), "about", None) or "")
        return entity, TgChannel(key, str(entity.username), _display_name(entity), about)

    async def public_channel(self, username: str, *, latest: int = 3) -> tuple[TgChannel, list[TgMessage]]:
        """A public channel's title and description and its ``latest`` posts, oldest first."""
        entity, channel = await self.__public(username)
        posts: list[TgMessage] = []
        if latest > 0:
            with _translated(self.__on_revoked):
                async for message in self.__client.iter_messages(entity, limit=max(1, min(int(latest), 20))):
                    posts.append(_message_of(message, channel.id))
        return channel, list(reversed(posts))

    async def public_post(self, username: str, post_id: int, *, after: int = 5, hours: int = 24) -> tuple[TgChannel, list[TgMessage]]:
        """One post of a public channel and what follows it: the posts after it within ``hours``, at most
        ``after`` of them (an album counts as its pictures). A continuation ("part two") is usually one of
        them; the caller says which are. The post first, then the rest in order."""
        entity, channel = await self.__public(username)
        with _translated(self.__on_revoked):
            original = await self.__client.get_messages(entity, ids=int(post_id))
        if original is None:
            raise MessageNotFound(f"no post {post_id} in this channel")
        first = _message_of(original, channel.id)
        found = [first]
        if after > 0:
            end = first.date + timedelta(hours=max(1, int(hours)))
            with _translated(self.__on_revoked):
                async for message in self.__client.iter_messages(entity, limit=max(1, min(int(after), 20)), reverse=True, offset_id=int(post_id)):
                    converted = _message_of(message, channel.id)
                    if converted.id <= first.id:
                        continue
                    if converted.date > end:
                        break
                    found.append(converted)
        return channel, found

    async def download_media(self, chat_id: str | int, message_id: int, *, max_bytes: int) -> TgDownload:
        """The file of one message, refused before any byte is fetched when it is too large or meant to
        self-destruct. The message is fetched again by id rather than kept from an earlier read: Telegram's
        file references expire, and a fresh message carries a fresh one."""
        key, peer = await self.__chat(chat_id)
        entity = await self.__entity(peer)
        with _translated(self.__on_revoked):
            message = await self.__client.get_messages(entity, ids=int(message_id))
        if message is None:
            raise MessageNotFound(f"no message {message_id} in this chat")
        media = _media_of(message)
        if media is None:
            raise MediaUnavailable("the message has no file")
        if media.self_destructing:
            raise MediaSelfDestructing("the file was sent to self-destruct, and Atlas does not keep a copy of it")
        if not media.downloadable:
            raise MediaUnavailable(f"a {media.kind} has no file to download")
        if media.size > max_bytes:
            raise MediaTooLarge(media.size, max_bytes)
        with _translated(self.__on_revoked):
            data = await self.__client.download_media(message, file=bytes)
        if data is None:
            raise MediaUnavailable("Telegram returned no file")
        data = bytes(data)
        if len(data) > max_bytes:
            raise MediaTooLarge(len(data), max_bytes)
        name = media.file_name or f"{media.kind}-{key.lstrip('-')}-{int(message_id)}"
        return TgDownload(data=data, mime=media.mime, file_name=name, size=len(data), kind=media.kind)

    # login and logout

    async def start_qr_login(self) -> TgQrToken:
        with _translated():
            self.__qr = await self.__client.qr_login()
        return TgQrToken(url=str(self.__qr.url), expires_at=self.__qr.expires)

    async def recreate_qr_login(self) -> TgQrToken:
        if self.__qr is None:
            return await self.start_qr_login()
        with _translated():
            await self.__qr.recreate()
        return TgQrToken(url=str(self.__qr.url), expires_at=self.__qr.expires)

    async def wait_qr_login(self, timeout: float) -> TgMe:
        """The account once the QR is scanned; ``asyncio.TimeoutError`` when this token expired unscanned,
        :class:`PasswordRequired` when the account has a cloud password."""
        if self.__qr is None:
            raise NoLoginInProgress("no QR login was started")
        try:
            user = await self.__qr.wait(timeout=timeout)
        except TimeoutError:
            raise
        except Exception:  # noqa: BLE001 - translated, not swallowed
            with _translated():
                raise
        self.__me = self.__me_of(user)
        return self.__me

    async def send_code(self, phone: str) -> TgSentCode:
        try:
            with _translated():
                sent = await self.__client.send_code_request(phone)
        except TelegramError as exc:
            raise _login_error(exc.__cause__) or exc from None
        via = _SENT_CODE_WORDS.get(type(getattr(sent, "type", None)).__name__, "other")
        return TgSentCode(phone_code_hash=str(sent.phone_code_hash), via=via)

    async def sign_in_code(self, phone: str, code: str, phone_code_hash: str) -> TgMe:
        try:
            with _translated():
                user = await self.__client.sign_in(phone=phone, code=code, phone_code_hash=phone_code_hash)
        except TelegramError as exc:
            raise _login_error(exc.__cause__) or exc from None
        self.__me = self.__me_of(user)
        return self.__me

    async def password_hint(self) -> str:
        with _translated():
            info = await self.__client(functions.account.GetPasswordRequest())
        return str(getattr(info, "hint", None) or "")

    async def sign_in_password(self, password: str) -> TgMe:
        try:
            with _translated():
                user = await self.__client.sign_in(password=password)
        except TelegramError as exc:
            raise _login_error(exc.__cause__) or exc from None
        self.__me = self.__me_of(user)
        return self.__me

    async def log_out(self) -> bool:
        """Tell Telegram to end this session (it leaves the account's Devices list); ``False`` when Telegram
        could not be told, in which case the operator ends it there by hand."""
        try:
            with _translated():
                return bool(await self.__client.log_out())
        except TelegramError:
            return False


def _login_error(cause: BaseException | None) -> TelegramError | None:
    """The login step's own refusal, named so the page can say what to do next."""
    table: tuple[tuple[tuple[type[BaseException], ...], type[TelegramError], str], ...] = (
        ((errors.PhoneCodeInvalidError, errors.PhoneCodeEmptyError), CodeInvalid, "the code is wrong; check it and try again"),
        ((errors.PhoneCodeExpiredError,), CodeExpired, "the code expired; ask for a new one"),
        ((errors.PasswordHashInvalidError,), PasswordInvalid, "the cloud password is wrong"),
        ((errors.PhoneNumberInvalidError,), PhoneInvalid, "this is not a Telegram phone number"),
        ((errors.PhoneNumberBannedError,), PhoneBanned, "Telegram has banned this number"),
        ((errors.ApiIdInvalidError,), ApiCredentialsInvalid, "Telegram refused the api_id and api_hash"),
    )
    for kinds, error_type, text in table:
        if cause is not None and isinstance(cause, kinds):
            return error_type(text)
    return None


# -- credentials ----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ApiCredentials:
    api_id: int
    api_hash: str = field(repr=False)


def api_credentials(api_id: int | None = None, api_hash: str | None = None, env: Mapping[str, str] | None = None) -> ApiCredentials:
    """The application's api_id and api_hash: the request's override when it gives both, else ``env``, which
    the host fills from ``Settings.atlas_tg_api_id`` / ``atlas_tg_api_hash`` (``DAEDALUS_TG_*`` first,
    Telegram's usual ``TELEGRAM_*`` names second)."""
    source = env or {}
    if api_id and api_hash:
        return ApiCredentials(int(api_id), str(api_hash).strip())
    raw_id = source.get("DAEDALUS_TG_API_ID") or source.get("TELEGRAM_API_ID") or ""
    raw_hash = source.get("DAEDALUS_TG_API_HASH") or source.get("TELEGRAM_API_HASH") or ""
    try:
        parsed = int(str(raw_id).strip())
    except ValueError:
        parsed = 0
    if not parsed or not raw_hash.strip():
        raise TelegramNotConfigured(
            "no Telegram api_id/api_hash: set DAEDALUS_TG_API_ID and DAEDALUS_TG_API_HASH (from my.telegram.org) or give them in the form"
        )
    return ApiCredentials(parsed, raw_hash.strip())


def credentials_configured(env: Mapping[str, str] | None = None) -> bool:
    try:
        api_credentials(env=env)
    except TelegramNotConfigured:
        return False
    return True


# -- the account ----------------------------------------------------------------------------------


Publish = Callable[[str, dict[str, Any]], Awaitable[Any]]


def _iso(moment: datetime | None = None) -> str:
    return (moment or datetime.now(UTC)).isoformat()


@dataclass
class _Login:
    method: str
    bridge: ReadOnlyTelegramBridge
    credentials: ApiCredentials
    state: str = "idle"
    phone: str = field(default="", repr=False)
    phone_code_hash: str = field(default="", repr=False)
    code_via: str = ""
    qr_svg: str = ""
    expires_at: datetime | None = None
    password_hint: str = ""
    error: dict[str, Any] | None = None
    touched: float = field(default_factory=time.monotonic)
    updated_at: str = field(default_factory=_iso)
    task: asyncio.Task[None] | None = None


def qr_svg(url: str) -> str:
    """The login URL as an SVG picture, dark on light whatever the app's theme, because phone cameras read
    a QR code reliably only that way round.

    The page draws it as an image from a data address, and an SVG is an image only with its namespace:
    segno's inline form leaves that out, for markup pasted into a page, and the browser then showed a
    broken picture in the white box where the code belongs."""
    out = io.BytesIO()
    segno.make(url, error="m").save(out, kind="svg", scale=6, border=3, dark="#000000", light="#ffffff", xmldecl=False, svgns=True, nl=False)
    return out.getvalue().decode("utf-8")


class TelegramAccount:
    """The one Telegram account Atlas reads: its login, its sealed session, its chat policy, its bridge.

    A login under way lives in memory only and nothing is stored until it completes; a host restart
    therefore forgets a half-done login, and the operator starts again (``no_login_in_progress`` answers a
    code typed after the restart). One login at a time; one account at a time.
    """

    def __init__(
        self,
        store: AtlasStore,
        cipher: AtlasCipher,
        *,
        client_factory: ClientFactory = telethon_client,
        publish: Publish | None = None,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self.store = store
        self.cipher = cipher
        self._factory = client_factory
        self._publish = publish
        self._env = env
        self._login: _Login | None = None
        self._bridge: ReadOnlyTelegramBridge | None = None
        self._bridge_session: str | None = None
        self._lock = asyncio.Lock()
        self._revoked: set[str] = set()
        self.public_channels: Callable[[], bool] = lambda: False
        """The operator's "read the public channels my saved posts come from", read live from the settings
        by whoever builds the account; it lands in the policy the bridge reads before every lookup."""

    # state

    async def session_row(self) -> dict[str, Any] | None:
        for row in await self.store.list_tg_sessions():
            if row["status"] == "active" and row["session_encrypted"]:
                return row
        return None

    def configured(self) -> bool:
        return credentials_configured(self._env)

    async def account(self) -> dict[str, Any] | None:
        row = await self.session_row()
        return _account_view(row) if row is not None else None

    async def policy(self) -> ChatPolicy:
        row = await self.session_row()
        if row is None:
            return ChatPolicy()
        return ChatPolicy(frozenset(str(c) for c in row["allowlist"]), frozenset(str(c) for c in row["denylist"]), bool(self.public_channels()))

    def login_view(self) -> dict[str, Any]:
        login = self._login
        if login is not None and login.state not in ("done", "failed", "expired") and time.monotonic() - login.touched > LOGIN_TIMEOUT_SECONDS:
            self._end_login(login, "expired", {"code": "login_expired", "message": "the login was left unfinished for too long; start again"})
        if login is None:
            return {"state": "idle", "method": None, "qr_svg": "", "expires_at": None, "phone_masked": "", "code_via": "",
                    "password_hint": "", "error": None, "updated_at": _iso()}
        return {
            "state": login.state,
            "method": login.method,
            "qr_svg": login.qr_svg if login.state == "qr_waiting" else "",
            "expires_at": login.expires_at.isoformat() if login.expires_at and login.state == "qr_waiting" else None,
            "phone_masked": mask_phone(login.phone) if login.phone else "",
            "code_via": login.code_via,
            "password_hint": login.password_hint,
            "error": login.error,
            "updated_at": login.updated_at,
        }

    async def _announce(self) -> None:
        if self._publish is None:
            return
        try:
            await self._publish("atlas.telegram.login", self.login_view())
        except Exception as exc:  # noqa: BLE001 - a missing event type must not break a login
            logger.debug("atlas.telegram.login not published: %s", type(exc).__name__)

    def _touch(self, login: _Login, state: str, **changes: Any) -> None:
        login.state = state
        for key, value in changes.items():
            setattr(login, key, value)
        login.touched = time.monotonic()
        login.updated_at = _iso()

    def _end_login(self, login: _Login, state: str, error: dict[str, Any] | None = None) -> None:
        self._touch(login, state, error=error, phone_code_hash="")
        if login.task is not None and login.task is not asyncio.current_task():
            login.task.cancel()
        bridge = login.bridge
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop().create_task(bridge.disconnect())

    def _new_login_bridge(self, credentials: ApiCredentials) -> ReadOnlyTelegramBridge:
        client = self._factory("", credentials.api_id, credentials.api_hash, receive_updates=True)
        return ReadOnlyTelegramBridge(client, self.policy)

    async def _begin(self, method: str, api_id: int | None, api_hash: str | None) -> _Login:
        if await self.session_row() is not None:
            raise AlreadyLoggedIn("an account is logged in; log out first")
        current = self._login
        if current is not None and current.state in ("qr_waiting", "code_sent", "password_required"):
            raise LoginInProgress("a login is under way; finish or cancel it first")
        credentials = api_credentials(api_id, api_hash, self._env)
        login = _Login(method=method, bridge=self._new_login_bridge(credentials), credentials=credentials)
        try:
            await login.bridge.connect()
        except TelegramError:
            await login.bridge.disconnect()
            raise
        self._login = login
        return login

    # QR

    async def start_qr(self, api_id: int | None = None, api_hash: str | None = None) -> dict[str, Any]:
        async with self._lock:
            current = self._login
            if current is not None and current.method == "qr" and current.state in ("qr_waiting", "password_required"):
                return self.login_view()
            login = await self._begin("qr", api_id, api_hash)
            try:
                token = await login.bridge.start_qr_login()
            except TelegramError as exc:
                self._end_login(login, "failed", exc.to_dict())
                self._login = None
                raise
            self._touch(login, "qr_waiting", qr_svg=qr_svg(token.url), expires_at=token.expires_at)
            login.task = asyncio.get_running_loop().create_task(self._watch_qr(login), name="atlas-telegram-qr")
        await self._announce()
        return self.login_view()

    async def _watch_qr(self, login: _Login) -> None:
        """Wait for the scan, drawing a new QR each time the old one expires, until the login is done or
        abandoned. The started time bounds it, not the number of refreshes: a token lives about 30 s."""
        started = time.monotonic()
        try:
            while self._login is login and login.state == "qr_waiting":
                expires = login.expires_at or datetime.now(UTC)
                timeout = max(1.0, (expires - datetime.now(UTC)).total_seconds())
                try:
                    me = await login.bridge.wait_qr_login(timeout)
                except TimeoutError:
                    if time.monotonic() - started > LOGIN_TIMEOUT_SECONDS:
                        self._end_login(login, "expired", {"code": "login_expired", "message": "nobody scanned the QR code; start again"})
                        await self._announce()
                        return
                    token = await login.bridge.recreate_qr_login()
                    self._touch(login, "qr_waiting", qr_svg=qr_svg(token.url), expires_at=token.expires_at)
                    await self._announce()
                    continue
                except PasswordRequired:
                    hint = await login.bridge.password_hint()
                    self._touch(login, "password_required", password_hint=hint, qr_svg="")
                    await self._announce()
                    return
                await self._complete(login, me)
                return
        except asyncio.CancelledError:
            raise
        except TelegramError as exc:
            self._end_login(login, "failed", exc.to_dict())
            await self._announce()
        except Exception:  # noqa: BLE001 - the watcher is a background task; its failure is the login's
            logger.exception("Telegram QR login failed")
            self._end_login(login, "failed", {"code": "telegram_error", "message": "the QR login failed"})
            await self._announce()

    # phone

    async def send_code(self, phone: str, api_id: int | None = None, api_hash: str | None = None) -> dict[str, Any]:
        async with self._lock:
            login = await self._begin("phone", api_id, api_hash)
            try:
                sent = await login.bridge.send_code(phone)
            except TelegramError:
                # Nothing was started on Telegram's side that needs keeping: a flood wait or a bad number
                # leaves the page where it was, and the next attempt opens a fresh connection.
                self._login = None
                await login.bridge.disconnect()
                raise
            self._touch(login, "code_sent", phone=phone, phone_code_hash=sent.phone_code_hash, code_via=sent.via)
        await self._announce()
        return self.login_view()

    async def verify_code(self, code: str) -> dict[str, Any]:
        async with self._lock:
            login = self._login
            if login is None or login.method != "phone" or login.state != "code_sent":
                raise NoLoginInProgress("no code is awaited; send a code first")
            try:
                me = await login.bridge.sign_in_code(login.phone, code.strip(), login.phone_code_hash)
            except PasswordRequired:
                hint = await login.bridge.password_hint()
                self._touch(login, "password_required", password_hint=hint)
                await self._announce()
                return {"status": "2fa_required", "hint": hint, "login": self.login_view()}
            except CodeExpired as exc:
                self._end_login(login, "failed", exc.to_dict())
                await self._announce()
                raise
            except (CodeInvalid, FloodWait):
                self._touch(login, "code_sent")
                raise
            account = await self._complete(login, me)
        return {"status": "ok", "account": account, "login": self.login_view()}

    async def verify_password(self, password: str) -> dict[str, Any]:
        async with self._lock:
            login = self._login
            if login is None or login.state != "password_required":
                raise NoLoginInProgress("no cloud password is awaited")
            try:
                me = await login.bridge.sign_in_password(password)
            except (PasswordInvalid, FloodWait):
                self._touch(login, "password_required")
                raise
            account = await self._complete(login, me)
        return {"status": "ok", "account": account, "login": self.login_view()}

    async def cancel_login(self) -> dict[str, Any]:
        login = self._login
        if login is not None and login.state not in ("done", "failed", "expired"):
            self._end_login(login, "failed", None)
        self._login = None
        await self._announce()
        return self.login_view()

    async def _complete(self, login: _Login, me: TgMe) -> dict[str, Any]:
        """Seal and store the session, then let go of the login connection: the reading bridge opens its
        own, which takes no updates."""
        session = login.bridge.session_string()
        session_id = f"tg-{me.user_id}"
        existing = await self.store.get_tg_session(session_id)
        row = await self.store.save_tg_session(
            session_id=session_id,
            account_label=me.display_name,
            phone_masked=me.phone_masked or mask_phone(login.phone),
            username=me.username,
            session_encrypted=self.cipher.seal_bytes(session.encode("utf-8")),
            api_id=login.credentials.api_id,
            api_hash_encrypted=self.cipher.seal_bytes(login.credentials.api_hash.encode("utf-8")),
            allowlist=existing["allowlist"] if existing else (),
            denylist=existing["denylist"] if existing else (),
            status="active",
        )
        self._revoked.discard(session_id)
        self._end_login(login, "done", None)
        await self._announce()
        return _account_view(row)

    # reading

    async def bridge(self) -> ReadOnlyTelegramBridge:
        """The connected reading bridge of the logged-in account, opened on first use."""
        row = await self.session_row()
        if row is None:
            raise NotLoggedIn("no Telegram account is logged in")
        async with self._lock:
            if self._bridge is not None and self._bridge_session == row["id"]:
                return self._bridge
            try:
                session = self.cipher.unseal_bytes(row["session_encrypted"]).decode("utf-8")
                api_hash = self.cipher.unseal_bytes(row["api_hash_encrypted"]).decode("utf-8") if row["api_hash_encrypted"] else ""
            except (AtlasCryptoError, UnicodeDecodeError):
                # The key in the secrets directory is not the one the session was sealed with (lost, or made
                # anew by a fresh volume). The session is gone for good, so it is forgotten like a revoked
                # one: the screen then shows the sign-in again instead of failing every read with an error.
                await self._forget(row["id"])
                raise SessionRevoked("the stored session cannot be decrypted (the key changed); log in again") from None
            credentials = api_credentials(row["api_id"], api_hash, self._env) if row["api_id"] and api_hash else api_credentials(env=self._env)
            client = self._factory(session, credentials.api_id, credentials.api_hash, receive_updates=False)
            session_id = row["id"]
            bridge = ReadOnlyTelegramBridge(client, self.policy, on_revoked=lambda: self._mark_revoked(session_id))
            await bridge.connect()
            if not await bridge.is_authorized():
                await bridge.disconnect()
                await self._forget(session_id)
                raise SessionRevoked("Telegram no longer accepts this session; log in again")
            self._bridge, self._bridge_session = bridge, session_id
            return bridge

    def _mark_revoked(self, session_id: str) -> None:
        if session_id in self._revoked:
            return
        self._revoked.add(session_id)
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop().create_task(self._forget(session_id))

    async def _forget(self, session_id: str) -> None:
        """A session Telegram refuses is erased, but its row and chat policy stay, so logging the same
        account in again keeps the chats the operator allowed."""
        if self._bridge_session == session_id and self._bridge is not None:
            await self._bridge.disconnect()
            self._bridge = self._bridge_session = None
        row = await self.store.get_tg_session(session_id)
        if row is None:
            return
        await self.store.save_tg_session(
            session_id=session_id, account_label=row["account_label"], phone_masked=row["phone_masked"],
            username=row["username"], session_encrypted=b"", api_id=row["api_id"], api_hash_encrypted=None,
            allowlist=row["allowlist"], denylist=row["denylist"], status="logged_out",
        )

    async def set_policy(self, changes: list[tuple[str, str]]) -> dict[str, list[str]]:
        """Apply ``(chat_id, "allowed" | "denied" | "default")`` changes. ``"saved"`` names Saved Messages."""
        row = await self.session_row()
        if row is None:
            raise NotLoggedIn("no Telegram account is logged in")
        me_id = row["id"].removeprefix("tg-")
        allow = [str(c) for c in row["allowlist"]]
        deny = [str(c) for c in row["denylist"]]
        for chat_id, verdict in changes:
            key = me_id if str(chat_id).strip().lower() in ("saved", "me") else str(int(str(chat_id).strip()))
            allow = [c for c in allow if c != key]
            deny = [c for c in deny if c != key]
            if verdict == "allowed":
                allow.append(key)
            elif verdict == "denied":
                deny.append(key)
            elif verdict != "default":
                raise ValueError("policy is allowed, denied or default")
        updated = await self.store.update_tg_session_policy(row["id"], allowlist=allow, denylist=deny)
        return {"allowlist": list(updated["allowlist"]), "denylist": list(updated["denylist"])}

    async def logout(self) -> dict[str, Any]:
        """End the session on Telegram's side, then erase it here whatever Telegram answered."""
        row = await self.session_row()
        if row is None:
            raise NotLoggedIn("no Telegram account is logged in")
        confirmed = False
        try:
            bridge = await self.bridge()
            confirmed = await bridge.log_out()
        except TelegramError:
            confirmed = False
        finally:
            if self._bridge is not None:
                await self._bridge.disconnect()
            self._bridge = self._bridge_session = None
            await self.store.delete_tg_session(row["id"])
        return {"logged_out": True, "telegram_confirmed": confirmed}

    async def close(self) -> None:
        if self._login is not None and self._login.task is not None:
            self._login.task.cancel()
        if self._login is not None:
            await self._login.bridge.disconnect()
        if self._bridge is not None:
            await self._bridge.disconnect()
        self._bridge = self._bridge_session = None


def _account_view(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "user_id": str(row["id"]).removeprefix("tg-"),
        "username": row["username"],
        "display_name": row["account_label"],
        "phone_masked": row["phone_masked"],
        "status": "active" if row["status"] == "active" else "error",
        "error": "",
    }


__all__ = [
    "ALLOWED_REQUESTS",
    "LOGIN_REQUESTS",
    "READ_REQUESTS",
    "ApiCredentials",
    "ChatNotAllowed",
    "ChatPolicy",
    "FloodWait",
    "MediaSelfDestructing",
    "MediaTooLarge",
    "NotLoggedIn",
    "PasswordRequired",
    "ReadOnlyTelegramBridge",
    "ReadOnlyViolation",
    "SessionRevoked",
    "TelegramAccount",
    "TelegramError",
    "TelegramUnavailable",
    "TgChannel",
    "TgDialog",
    "TgDownload",
    "TgMe",
    "TgMedia",
    "TgMessage",
    "api_credentials",
    "check_request",
    "mask_phone",
    "qr_svg",
    "telethon_client",
]
