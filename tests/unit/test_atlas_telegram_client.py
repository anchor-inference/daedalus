"""The read-only Telegram bridge: nothing on it writes, nothing it returns can write, and only allowed chats are read."""

from __future__ import annotations

import asyncio
import dataclasses
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from telethon import TelegramClient
from telethon.tl import functions, types

from daedalus.atlas import telegram_client as tc
from daedalus.atlas.crypto import AtlasCipher
from daedalus.atlas.telegram_client import (
    ChatNotAllowed,
    ChatPolicy,
    MediaSelfDestructing,
    MediaTooLarge,
    ReadOnlyTelegramBridge,
    ReadOnlyViolation,
    SessionRevoked,
    TelegramAccount,
)
from daedalus.config import Settings
from daedalus.stores.atlas import AtlasStore
from daedalus.stores.database import Database
from tests.support.fake_telegram import (
    CHANNEL_DENIED_ID,
    CHANNEL_ID,
    ME_ID,
    PERSON_ID,
    FakeFactory,
    FakeTelegramClient,
    Forbidden,
)

BRIDGE_SURFACE = {
    "connect", "disconnect", "is_authorized", "session_string", "get_me", "readable_chats", "describe_chat",
    "iter_dialogs", "iter_messages", "search_messages", "count_messages", "download_media",
    "start_qr_login", "recreate_qr_login", "wait_qr_login", "send_code", "sign_in_code", "password_hint",
    "sign_in_password", "log_out", "public_channel", "public_post",
}
"""Every public name the bridge may have. A new one is a decision: it must read, or be part of logging in or out.
``public_channel`` and ``public_post`` read a public broadcast channel a saved post came from, under the policy's
``public_channels`` switch."""

PLAIN_TYPES = (tc.TgMe, tc.TgChannel, tc.TgDialog, tc.TgMedia, tc.TgMessage, tc.TgDownload, tc.TgQrToken, tc.TgSentCode)
LEAF_TYPES = (str, int, float, bool, bytes, datetime, type(None))


def _bridge(client: Any, allow: set[str] = frozenset(), deny: set[str] = frozenset()) -> ReadOnlyTelegramBridge:  # type: ignore[assignment]
    async def policy() -> ChatPolicy:
        return ChatPolicy(frozenset(allow), frozenset(deny))

    return ReadOnlyTelegramBridge(client, policy)


def _assert_plain(value: Any, path: str = "result") -> None:
    """Fail on anything a caller could use to reach Telegram: a Telethon object, a callable, the client."""
    if isinstance(value, LEAF_TYPES):
        return
    if isinstance(value, list | tuple):
        for index, item in enumerate(value):
            _assert_plain(item, f"{path}[{index}]")
        return
    assert isinstance(value, PLAIN_TYPES), f"{path} is a {type(value).__name__}, not plain data"
    fields = {f.name for f in dataclasses.fields(value)}
    public = {name for name in dir(value) if not name.startswith("_")}
    assert public <= fields | {"to_dict"}, f"{path} carries {sorted(public - fields - {'to_dict'})}"
    assert not hasattr(value, "__dict__"), f"{path} can be given new attributes"
    for name in fields:
        _assert_plain(getattr(value, name), f"{path}.{name}")


def test_the_bridge_has_only_reading_and_login_methods() -> None:
    public = {name for name in dir(ReadOnlyTelegramBridge) if not name.startswith("_")}
    assert public == BRIDGE_SURFACE
    for forbidden in ("send_message", "edit_message", "delete_messages", "forward_messages", "send_read_acknowledge",
                      "client", "_client", "raw", "invoke"):
        assert not hasattr(ReadOnlyTelegramBridge, forbidden), forbidden
    for hook in ("__call__", "__getattr__", "__getattribute__", "__dict__"):
        assert hook not in vars(ReadOnlyTelegramBridge), hook
    bridge = _bridge(FakeTelegramClient())
    assert not hasattr(bridge, "__dict__")
    with pytest.raises(AttributeError):
        bridge.client = "x"  # type: ignore[attr-defined]


async def test_everything_the_bridge_returns_is_plain_data(tmp_path: Path) -> None:
    client = FakeTelegramClient()
    bridge = _bridge(client, allow={str(CHANNEL_ID)})
    await bridge.connect()
    results: list[Any] = [await bridge.get_me(), await bridge.readable_chats(), await bridge.describe_chat("saved"),
                          await bridge.describe_chat(str(CHANNEL_ID)), await bridge.count_messages("saved")]
    results += [d async for d in bridge.iter_dialogs()]
    messages = [m async for m in bridge.iter_messages("saved", limit=300)]
    results += messages
    results += [m async for m in bridge.iter_messages("saved", limit=60, oldest_first=True, after_id=10)]
    results += await bridge.search_messages(str(CHANNEL_ID), "attention")
    photo = next(m for m in messages if m.media is not None and m.media.kind == "photo" and not m.media.self_destructing)
    results.append(await bridge.download_media("saved", photo.id, max_bytes=1 << 20))
    for index, value in enumerate(results):
        _assert_plain(value, f"result {index}")
    kinds = {m.media.kind for m in messages if m.media is not None}
    assert {"photo", "voice", "document", "video"} <= kinds
    assert any(m.service for m in messages) and any(m.forwarded_from for m in messages) and any(m.grouped_id for m in messages)


async def test_the_fake_fails_on_anything_outside_the_read_allowlist() -> None:
    """The fake itself is the guard of the next tests, so prove it bites."""
    client = FakeTelegramClient()
    with pytest.raises(Forbidden):
        await client.send_message("me", "hello")
    with pytest.raises(Forbidden):
        [m async for m in client.iter_messages(None, search="x")]  # a global search


async def test_reading_sends_only_read_requests_and_never_marks_anything_read() -> None:
    client = FakeTelegramClient()
    bridge = _bridge(client, allow={str(CHANNEL_ID)})
    [d async for d in bridge.iter_dialogs()]
    [m async for m in bridge.iter_messages("saved", limit=500)]
    [m async for m in bridge.iter_messages(str(CHANNEL_ID), limit=50, before_id=150)]
    await bridge.search_messages("saved", "вики")
    sent = {request.__name__ for request in client.requests}
    assert sent <= {"GetUsersRequest", "GetDialogsRequest", "GetHistoryRequest", "SearchRequest", "GetChannelsRequest"}
    assert not any("Read" in name or "Global" in name or "Views" in name for name in sent)


async def test_a_chat_that_was_not_allowed_is_refused_before_any_request_names_it() -> None:
    client = FakeTelegramClient()
    bridge = _bridge(client)
    await bridge.get_me()
    before = list(client.requests)
    for chat in (str(PERSON_ID), str(CHANNEL_ID), "-4440001"):
        with pytest.raises(ChatNotAllowed):
            [m async for m in bridge.iter_messages(chat)]
        with pytest.raises(ChatNotAllowed):
            await bridge.search_messages(chat, "сообщение")
        with pytest.raises(ChatNotAllowed):
            await bridge.download_media(chat, 1, max_bytes=1 << 20)
        with pytest.raises(ChatNotAllowed):
            await bridge.describe_chat(chat)
    assert client.requests == before
    assert [m async for m in bridge.iter_messages("saved", limit=3)]


async def test_the_denylist_wins_over_the_allowlist_and_over_saved_messages() -> None:
    client = FakeTelegramClient()
    allow = {str(CHANNEL_ID), str(CHANNEL_DENIED_ID)}
    bridge = _bridge(client, allow=allow, deny={str(CHANNEL_DENIED_ID), str(ME_ID)})
    assert [m async for m in bridge.iter_messages(str(CHANNEL_ID), limit=2)]
    for chat in (str(CHANNEL_DENIED_ID), "saved"):
        with pytest.raises(ChatNotAllowed):
            [m async for m in bridge.iter_messages(chat, limit=2)]
    assert await bridge.readable_chats() == [str(CHANNEL_ID)]
    listed = {d.id: d for d in [d async for d in bridge.iter_dialogs()]}
    assert listed[str(PERSON_ID)].title == "Мария Иванова" and not listed[str(PERSON_ID)].readable
    assert listed[str(CHANNEL_DENIED_ID)].policy == "denied"
    assert listed[str(ME_ID)].kind == "saved" and listed[str(ME_ID)].policy == "denied"


async def test_a_self_destructing_or_oversized_file_is_refused_before_a_byte_is_fetched() -> None:
    client = FakeTelegramClient()
    bridge = _bridge(client)
    messages = [m async for m in bridge.iter_messages("saved", limit=4000)]
    secret = next(m for m in messages if m.media is not None and m.media.self_destructing)
    assert not secret.media.downloadable
    big = next(m for m in messages if m.media is not None and m.media.size > 100 << 20)
    for message, error in ((secret, MediaSelfDestructing), (big, MediaTooLarge)):
        with pytest.raises(error):
            await bridge.download_media("saved", message.id, max_bytes=25 << 20)
    assert functions.upload.GetFileRequest not in client.requests


async def test_a_chat_missing_from_the_cold_entity_cache_is_found_through_the_dialogs() -> None:
    client = FakeTelegramClient()
    client.cache_cold = True
    bridge = _bridge(client, allow={str(CHANNEL_ID)})
    assert len([m async for m in bridge.iter_messages(str(CHANNEL_ID), limit=5)]) == 5
    assert functions.messages.GetDialogsRequest in client.requests


async def test_the_guarded_client_refuses_every_write_at_its_request_funnel(monkeypatch: pytest.MonkeyPatch) -> None:
    passed: list[Any] = []

    async def recorded(self: Any, sender: Any, request: Any, ordered: bool = False, flood_sleep_threshold: Any = None) -> str:
        passed.append(type(request).__name__)
        return "answered"

    monkeypatch.setattr(TelegramClient, "_call", recorded)
    client = tc.telethon_client("", 12345, "0" * 32, receive_updates=False)
    assert isinstance(client, TelegramClient) and client.flood_sleep_threshold == 0
    me = types.InputPeerSelf()
    writes = [
        functions.messages.SendMessageRequest(peer=me, message="hi"),
        functions.messages.ReadHistoryRequest(peer=me, max_id=0),
        functions.messages.ReadMessageContentsRequest(id=[1]),
        functions.messages.DeleteMessagesRequest(id=[1]),
        functions.messages.ForwardMessagesRequest(from_peer=me, id=[1], to_peer=me),
        functions.messages.SendReactionRequest(peer=me, msg_id=1),
        functions.messages.GetMessagesViewsRequest(peer=me, id=[1], increment=True),
        functions.messages.SearchGlobalRequest(q="x", filter=types.InputMessagesFilterEmpty(), min_date=None, max_date=None,
                                               offset_rate=0, offset_peer=me, offset_id=0, limit=1),
        functions.channels.JoinChannelRequest(channel=types.InputChannel(1, 1)),
        functions.channels.LeaveChannelRequest(channel=types.InputChannel(1, 1)),
        functions.account.UpdateStatusRequest(offline=False),
        functions.account.UpdateProfileRequest(about="x"),
    ]
    for request in writes:
        with pytest.raises(ReadOnlyViolation):
            await client(request)
        with pytest.raises(ReadOnlyViolation):
            await client._call(client._sender, [functions.updates.GetStateRequest(), request])
    with pytest.raises(ReadOnlyViolation):
        await client.send_message("me", "hi")
    assert passed == []
    assert await client(functions.updates.GetStateRequest()) == "answered"
    assert passed == ["GetStateRequest"]


def test_the_read_list_holds_no_request_that_changes_anything() -> None:
    for request in tc.READ_REQUESTS:
        name = request.__name__.removesuffix("Request")
        assert name.startswith(("Get", "Search", "Resolve", "ExportAuthorization", "ImportAuthorization")), name
        assert "Global" not in name and "Views" not in name, name
    assert {r.__name__ for r in tc.LOGIN_REQUESTS} == {
        "SendCodeRequest", "SignInRequest", "CheckPasswordRequest", "GetPasswordRequest", "ExportLoginTokenRequest",
        "ImportLoginTokenRequest", "LogOutRequest"}


async def test_a_revoked_session_is_erased_and_its_chat_policy_kept(db: Database, settings: Settings) -> None:
    store = AtlasStore(db, settings.atlas_dir)
    cipher = AtlasCipher(settings.secrets_dir / "atlas-fernet.key")
    factory = FakeFactory()
    account = TelegramAccount(store, cipher, client_factory=factory, env={"DAEDALUS_TG_API_ID": "1", "DAEDALUS_TG_API_HASH": "h" * 32})
    await store.save_tg_session(session_id=f"tg-{ME_ID}", session_encrypted=cipher.seal_bytes(b"stored"), api_id=1,
                                api_hash_encrypted=cipher.seal_bytes(b"h" * 32), allowlist=[str(CHANNEL_ID)])
    bridge = await account.bridge()
    assert factory.made[-1][1]["receive_updates"] is False and factory.made[-1][1]["session"] == "stored"
    factory.last.revoked = True
    with pytest.raises(SessionRevoked):
        [m async for m in bridge.iter_messages("saved", limit=1)]
    for _ in range(20):
        row = await store.get_tg_session(f"tg-{ME_ID}")
        if row is not None and row["status"] == "logged_out":
            break
        await asyncio.sleep(0.01)
    assert row is not None and row["status"] == "logged_out" and row["session_encrypted"] == b""
    assert row["allowlist"] == [str(CHANNEL_ID)]
    assert await account.session_row() is None


def test_the_phone_is_masked() -> None:
    assert tc.mask_phone("+7 (999) 123-45-67") == "+7••••••••67"
    assert "1234" not in tc.mask_phone("79991234567")


# -- public channels a saved post came from ----------------------------------------------------------


def _public_bridge(client: Any, *, on: bool = True, allow: set[str] = frozenset(), deny: set[str] = frozenset()) -> ReadOnlyTelegramBridge:  # type: ignore[assignment]
    async def policy() -> ChatPolicy:
        return ChatPolicy(frozenset(allow), frozenset(deny), on)

    return ReadOnlyTelegramBridge(client, policy)


async def test_a_public_channels_post_is_read_with_its_continuation_and_nothing_is_joined_or_marked() -> None:
    from tests.support.fake_telegram import PUBLIC_CHANNEL_ID

    client = FakeTelegramClient()
    bridge = _public_bridge(client)
    channel, posts = await bridge.public_post("startup_inside", 501, after=5, hours=24)
    assert channel.username == "startup_inside" and channel.about.startswith("О канале")
    assert [p.id for p in posts] == [501, 502, 503], "the post and the two later ones within a day, not the one three days on"
    _assert_plain([channel, *posts])
    latest_channel, latest = await bridge.public_channel("startup_inside", latest=2)
    assert [p.id for p in latest] == [503, 504] and latest_channel.id == str(PUBLIC_CHANNEL_ID)
    sent = {request.__name__ for request in client.requests}
    assert sent <= {"GetUsersRequest", "ResolveUsernameRequest", "GetFullChannelRequest", "GetHistoryRequest", "GetMessagesRequest"}
    assert not any("Join" in n or "Read" in n or "Views" in n for n in sent)


async def test_a_private_channel_a_group_a_person_a_denied_channel_and_the_switch_off_are_refused() -> None:
    from tests.support.fake_telegram import PUBLIC_CHANNEL_ID

    client = FakeTelegramClient()
    await _public_bridge(client).get_me()
    for name in ("alumni_chat", "someone"):
        with pytest.raises(ChatNotAllowed):
            await _public_bridge(client).public_channel(name)
    with pytest.raises(ChatNotAllowed):
        await _public_bridge(client, deny={str(PUBLIC_CHANNEL_ID)}).public_post("startup_inside", 501)
    before = list(client.requests)
    with pytest.raises(ChatNotAllowed):
        await _public_bridge(client, on=False).public_post("startup_inside", 501)
    assert client.requests == before, "with the setting off nothing at all is asked"
    # Read only by name: a channel with no public name has none to give, so nothing can name it.
    with pytest.raises(tc.ChatNotFound):
        await _public_bridge(client).public_channel("-1001110004")
    history = [r for r in client.requests if r is functions.messages.GetHistoryRequest]
    assert not history, "no history of a refused source was read"


def test_a_forward_from_a_public_channel_carries_its_name_and_post_and_a_private_one_carries_neither() -> None:
    from datetime import UTC

    from tests.support.fake_telegram import PRIVATE_CHANNEL_ID, PUBLIC_CHANNEL_ID, FakeMessage, Forward, ForwardInfo

    client = FakeTelegramClient()
    when = datetime(2024, 2, 1, tzinfo=UTC)
    public = FakeMessage(ME_ID, 1, when, text="пост", fwd_from=Forward(channel_post=501), forward=ForwardInfo(chat=client.entities[PUBLIC_CHANNEL_ID]))
    private = FakeMessage(ME_ID, 2, when, text="пост", fwd_from=Forward(channel_post=70), forward=ForwardInfo(chat=client.entities[PRIVATE_CHANNEL_ID]))
    person = FakeMessage(ME_ID, 3, when, text="привет", fwd_from=Forward(from_name="Мария"), forward=ForwardInfo(sender=client.entities[PERSON_ID]))
    first, second, third = (tc._message_of(m, str(ME_ID)) for m in (public, private, person))
    assert (first.forward_channel, first.forward_post, first.forwarded_from) == ("startup_inside", 501, "Стартап изнутри")
    assert (second.forward_channel, second.forward_post) == ("", None) and second.forwarded_from == "Закрытый клуб"
    assert (third.forward_channel, third.forward_post) == ("", None)


async def test_the_count_of_a_range_is_the_messages_after_the_date_not_the_whole_chat() -> None:
    from datetime import UTC

    client = FakeTelegramClient()
    bridge = _bridge(client)
    saved = client.chats[ME_ID]
    since = saved[-40].date
    expected = sum(1 for m in saved if m.date >= since)
    assert await bridge.count_messages("saved") == len(saved)
    assert await bridge.count_messages("saved", since=since) == expected < 100
    assert await bridge.count_messages("saved", since=since, after_id=saved[-5].id) == 4
    assert await bridge.count_messages("saved", since=datetime(2100, 1, 1, tzinfo=UTC)) == 0
