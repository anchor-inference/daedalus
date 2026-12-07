"""Logging the operator's Telegram account in and out: QR, phone, cloud password, and every way each can go wrong."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

import pytest
from telethon import errors

from daedalus.atlas import telegram_client as tc
from daedalus.atlas.crypto import AtlasCipher
from daedalus.atlas.telegram_client import SessionRevoked, TelegramAccount
from daedalus.config import Settings
from daedalus.stores.atlas import AtlasStore
from daedalus.stores.database import Database
from tests.support.fake_telegram import ME_ID, FakeFactory

ENV = {"DAEDALUS_TG_API_ID": "123456", "DAEDALUS_TG_API_HASH": "SECRET-API-HASH-0123456789abcdef"}
SECRETS = ("SECRET-SESSION-STRING", "SECRET-API-HASH", "SECRET-CODE-HASH", "SECRET-QR-TOKEN", "79991234567", "54321", "пароль-котика")


class Events:
    def __init__(self) -> None:
        self.seen: list[tuple[str, dict[str, Any]]] = []

    async def __call__(self, event_type: str, payload: dict[str, Any]) -> None:
        self.seen.append((event_type, json.loads(json.dumps(payload))))

    def states(self) -> list[str]:
        return [payload["state"] for kind, payload in self.seen if kind == "atlas.telegram.login"]


def _account(db: Database, settings: Settings, factory: FakeFactory | None = None, events: Events | None = None,
             env: dict[str, str] | None = None) -> tuple[TelegramAccount, FakeFactory, AtlasStore, AtlasCipher]:
    store = AtlasStore(db, settings.atlas_dir)
    cipher = AtlasCipher(settings.secrets_dir / "atlas-fernet.key")
    factory = factory or FakeFactory()
    return TelegramAccount(store, cipher, client_factory=factory, publish=events, env=ENV if env is None else env), factory, store, cipher


def _no_secret(value: Any) -> None:
    text = json.dumps(value, ensure_ascii=False, default=str)
    for secret in SECRETS:
        # A secret of digits counts only where no digit runs on from it: the code once turned up by chance inside a
        # timestamp's microseconds (".754321"), which said nothing of a leak.
        pattern = rf"(?<!\d){re.escape(secret)}(?!\d)" if secret.isdigit() else re.escape(secret)
        assert not re.search(pattern, text), secret


async def _settle(predicate: Any) -> None:
    for _ in range(200):
        if predicate():
            return
        await asyncio.sleep(0.005)
    raise AssertionError("the condition never held")


async def test_a_qr_login_refreshes_the_code_and_stores_only_a_sealed_session(db: Database, settings: Settings, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    events = Events()
    factory = FakeFactory()
    factory.prepare = lambda client: client.qr_outcomes.extend(["timeout", "ok"])
    account, factory, store, cipher = _account(db, settings, factory, events)
    view = await account.start_qr()
    assert view["state"] == "qr_waiting" and view["qr_svg"].startswith("<svg") and view["expires_at"]
    # Drawn by the page as an image, which an SVG is only when it names its namespace.
    assert 'xmlns="http://www.w3.org/2000/svg"' in view["qr_svg"].split(">", 1)[0], view["qr_svg"][:120]
    assert factory.made[0][1]["receive_updates"] is True and factory.made[0][1]["api_id"] == 123456
    _no_secret(view)
    assert await account.start_qr() == account.login_view()  # a second press answers the same login
    await _settle(lambda: account.login_view()["state"] == "done")
    assert events.states()[:3] == ["qr_waiting", "qr_waiting", "done"]
    row = await account.session_row()
    assert row is not None and row["id"] == f"tg-{ME_ID}" and row["phone_masked"] == "+7••••••••67"
    assert b"SECRET" not in row["session_encrypted"] and b"SECRET" not in row["api_hash_encrypted"]
    assert cipher.unseal_bytes(row["session_encrypted"]) == b"SECRET-SESSION-STRING"
    _no_secret(await account.account())
    _no_secret(events.seen)
    _no_secret(caplog.text)
    bridge = await account.bridge()
    assert factory.made[-1][1]["receive_updates"] is False and factory.made[-1][1]["session"] == "SECRET-SESSION-STRING"
    assert (await bridge.get_me()).username == "operator"


async def test_a_qr_login_with_a_cloud_password_asks_for_it(db: Database, settings: Settings) -> None:
    factory = FakeFactory()
    factory.prepare = lambda client: client.qr_outcomes.append("password")
    account, factory, _, _ = _account(db, settings, factory)
    await account.start_qr()
    await _settle(lambda: account.login_view()["state"] == "password_required")
    assert account.login_view()["password_hint"] == "кот + год"
    factory.made[0][0].password_errors.append(errors.PasswordHashInvalidError(request=None))
    with pytest.raises(tc.PasswordInvalid):
        await account.verify_password("неверно")
    assert account.login_view()["state"] == "password_required"
    answer = await account.verify_password("пароль-котика")
    assert answer["status"] == "ok" and answer["account"]["username"] == "operator"
    _no_secret(answer)


async def test_a_phone_login_survives_a_wrong_code_and_a_wrong_password(db: Database, settings: Settings, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    account, factory, _, _ = _account(db, settings)
    view = await account.send_code("+79991234567")
    assert view["state"] == "code_sent" and view["phone_masked"] == "+7••••••••67" and view["code_via"] == "app"
    _no_secret(view)
    client = factory.made[0][0]
    client.code_errors.append(errors.PhoneCodeInvalidError(request=None))
    with pytest.raises(tc.CodeInvalid):
        await account.verify_code("11111")
    assert account.login_view()["state"] == "code_sent"
    client.needs_password = True
    answer = await account.verify_code("54321")
    assert answer == {"status": "2fa_required", "hint": "кот + год", "login": account.login_view()}
    client.password_errors.append(errors.PasswordHashInvalidError(request=None))
    with pytest.raises(tc.PasswordInvalid):
        await account.verify_password("не тот")
    done = await account.verify_password("пароль-котика")
    assert done["status"] == "ok" and done["login"]["state"] == "done"
    _no_secret(done)
    _no_secret(caplog.text)


async def test_an_expired_code_ends_the_login_and_a_late_code_is_refused(db: Database, settings: Settings) -> None:
    account, factory, _, _ = _account(db, settings)
    await account.send_code("+79991234567")
    factory.made[0][0].code_errors.append(errors.PhoneCodeExpiredError(request=None))
    with pytest.raises(tc.CodeExpired):
        await account.verify_code("54321")
    assert account.login_view()["state"] == "failed" and account.login_view()["error"]["code"] == "code_expired"
    with pytest.raises(tc.NoLoginInProgress):
        await account.verify_code("54321")
    assert (await account.send_code("+79991234567"))["state"] == "code_sent"  # a fresh start is allowed


async def test_a_flood_wait_during_login_names_the_seconds_and_leaves_nothing_half_open(db: Database, settings: Settings) -> None:
    factory = FakeFactory()
    factory.prepare = lambda client: client.send_code_errors.append(errors.FloodWaitError(request=None, capture=73))
    account, factory, _, _ = _account(db, settings, factory)
    with pytest.raises(tc.FloodWait) as caught:
        await account.send_code("+79991234567")
    assert caught.value.to_dict() == {"code": "flood_wait", "message": caught.value.args[0], "retry_after": 73}
    assert account.login_view()["state"] == "idle" and not factory.made[0][0].connected


async def test_one_login_at_a_time_and_none_while_logged_in(db: Database, settings: Settings) -> None:
    account, factory, store, cipher = _account(db, settings)
    await account.send_code("+79991234567")
    with pytest.raises(tc.LoginInProgress):
        await account.send_code("+79990000000")
    with pytest.raises(tc.LoginInProgress):
        await account.start_qr()
    assert (await account.cancel_login())["state"] == "idle"
    await account.send_code("+79991234567")
    await account.verify_code("54321")
    with pytest.raises(tc.AlreadyLoggedIn):
        await account.start_qr()


async def test_a_restart_mid_login_forgets_it(db: Database, settings: Settings) -> None:
    first, _, _, _ = _account(db, settings)
    await first.send_code("+79991234567")
    after_restart, _, _, _ = _account(db, settings)
    assert after_restart.login_view()["state"] == "idle"
    with pytest.raises(tc.NoLoginInProgress):
        await after_restart.verify_code("54321")
    with pytest.raises(tc.NoLoginInProgress):
        await after_restart.verify_password("x")
    assert await after_restart.session_row() is None


async def test_an_abandoned_login_expires(db: Database, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    account, _, _, _ = _account(db, settings)
    await account.send_code("+79991234567")
    monkeypatch.setattr(tc, "LOGIN_TIMEOUT_SECONDS", -1)
    assert account.login_view()["state"] == "expired"
    with pytest.raises(tc.NoLoginInProgress):
        await account.verify_code("54321")


def test_credentials_come_from_the_environment_or_the_request() -> None:
    assert tc.api_credentials(env={"TELEGRAM_API_ID": "7", "TELEGRAM_API_HASH": "abc"}) == tc.ApiCredentials(7, "abc")
    assert tc.api_credentials(env={"DAEDALUS_TG_API_ID": "8", "DAEDALUS_TG_API_HASH": "d", "TELEGRAM_API_ID": "7",
                                   "TELEGRAM_API_HASH": "abc"}).api_id == 8
    assert tc.api_credentials(9, "override", env={}).api_id == 9
    with pytest.raises(tc.TelegramNotConfigured):
        tc.api_credentials(env={"DAEDALUS_TG_API_ID": "x"})
    assert "abc" not in repr(tc.api_credentials(env={"TELEGRAM_API_ID": "7", "TELEGRAM_API_HASH": "abc"}))


async def test_without_credentials_a_login_is_refused_with_a_code(db: Database, settings: Settings) -> None:
    account, _, _, _ = _account(db, settings, env={})
    assert not account.configured()
    with pytest.raises(tc.TelegramNotConfigured):
        await account.start_qr()
    view = await account.start_qr(api_id=5, api_hash="override-hash")
    assert view["state"] == "qr_waiting"
    await account.cancel_login()


async def test_logout_tells_telegram_and_erases_the_session(db: Database, settings: Settings) -> None:
    account, factory, store, _ = _account(db, settings)
    await account.send_code("+79991234567")
    await account.verify_code("54321")
    await account.set_policy([("-1001110001", "allowed")])
    bridge_client_index = len(factory.made)
    await account.bridge()
    reading = factory.made[bridge_client_index][0]
    answer = await account.logout()
    assert answer == {"logged_out": True, "telegram_confirmed": True}
    assert reading.logged_out and not reading.connected
    assert await store.list_tg_sessions() == []
    with pytest.raises(tc.NotLoggedIn):
        await account.bridge()


async def test_the_chat_policy_is_kept_per_account(db: Database, settings: Settings) -> None:
    account, _, _, _ = _account(db, settings)
    await account.send_code("+79991234567")
    await account.verify_code("54321")
    policy = await account.set_policy([("-1001110001", "allowed"), ("5550002", "denied"), ("saved", "default")])
    assert policy == {"allowlist": ["-1001110001"], "denylist": ["5550002"]}
    policy = await account.set_policy([("5550002", "allowed"), ("-1001110001", "default")])
    assert policy == {"allowlist": ["5550002"], "denylist": []}
    with pytest.raises(ValueError):
        await account.set_policy([("not-a-number", "allowed")])


async def test_a_session_sealed_with_a_lost_key_becomes_a_sign_in_again(db: Database, settings: Settings) -> None:
    factory = FakeFactory()
    factory.prepare = lambda client: client.qr_outcomes.append("ok")
    account, factory, store, cipher = _account(db, settings, factory)
    await account.start_qr()
    await _settle(lambda: account.login_view()["state"] == "done")
    assert await account.session_row() is not None
    # A fresh key, as a new volume or a deleted secrets file would make silently.
    other = TelegramAccount(store, AtlasCipher(settings.secrets_dir / "another-key"), client_factory=factory, env=ENV)
    with pytest.raises(SessionRevoked):
        await other.bridge()
    assert await other.session_row() is None, "the unreadable session still counts as signed in"
