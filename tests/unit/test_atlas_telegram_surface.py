"""The Telegram tools and routes: refusals come from the bridge, messages reach the model fenced, no answer leaks a secret."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from protocore.contracts.tools import ToolContext
from telethon.tl import functions

from daedalus.atlas.crypto import AtlasCipher
from daedalus.atlas.telegram_client import TelegramAccount
from daedalus.atlas.telegram_importer import AtlasTelegram, TelegramImporter
from daedalus.config import Settings
from daedalus.extensions import api_atlas_telegram
from daedalus.stores.atlas import AtlasStore
from daedalus.stores.database import Database
from daedalus.tools import atlas_telegram as tools
from tests.support.fake_telegram import CHANNEL_ID, ME_ID, PERSON_ID, FakeFactory

ENV = {"DAEDALUS_TG_API_ID": "123456", "DAEDALUS_TG_API_HASH": "SECRET-API-HASH-0123456789abcdef"}


async def _services(db: Database, settings: Settings, *, logged_in: bool = True) -> tuple[AtlasTelegram, FakeFactory, list[dict[str, Any]]]:
    store = AtlasStore(db, settings.atlas_dir)
    factory = FakeFactory()
    account = TelegramAccount(store, AtlasCipher(settings.secrets_dir / "atlas-fernet.key"), client_factory=factory, env=ENV)
    drops: list[dict[str, Any]] = []

    async def submit(text: str, files: list[Any], source_kind: str, source_ref: str, when: Any, job: str = "", forward: Any = None, author: Any = None) -> str:
        drops.append({"text": text, "ref": source_ref})
        return "d"

    importer = TelegramImporter(store, account.bridge, submit)
    if logged_in:
        await account.send_code("+79991234567")
        await account.verify_code("54321")
    return AtlasTelegram(account=account, importer=importer, store=store), factory, drops


def _context(monkeypatch: pytest.MonkeyPatch, services: AtlasTelegram | None) -> ToolContext:
    fake = SimpleNamespace(max_tool_output_chars=60_000, extra={"atlas_telegram": services} if services else {})
    monkeypatch.setattr("daedalus.tools._common.services_for", lambda _: fake)
    monkeypatch.setattr(tools, "services_for", lambda _: fake)
    return ToolContext(tenant_id="operator", run_id="run", session_id="atlas", metadata={"tool_call_id": "call-1"})


class FakeApplication:
    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.settings = settings


def test_the_tools_are_exported_for_the_atlas_role_and_not_for_every_session() -> None:
    assert [t.name for t in (cls() for cls in tools.ATLAS_TELEGRAM_TOOLS)] == [
        "TgListChats", "TgReadChat", "TgSearchMessages", "TgDownloadMedia", "TgImportSavedMessages"]
    assert not hasattr(tools, "TOOLS")
    from daedalus.tools import discover_tools

    assert not {"TgListChats", "TgReadChat"} & {t.name for t in discover_tools()}


async def test_a_tool_asked_for_a_private_chat_is_refused_and_nothing_goes_out(db: Database, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    services, factory, _ = await _services(db, settings)
    context = _context(monkeypatch, services)
    listed = await tools.tg_list_chats().invoke(context, {})
    assert not listed.is_error and "Мария Иванова" in listed.content and "not allowed (default)" in listed.content
    reading = factory.last
    before = list(reading.requests)
    for tool, args in ((tools.tg_read_chat, {"chat_id": str(PERSON_ID)}),
                       (tools.tg_search_messages, {"query": "личное", "chat_id": str(PERSON_ID)}),
                       (tools.tg_download_media, {"chat_id": str(PERSON_ID), "message_id": 1}),
                       (tools.tg_import_saved_messages, {"chat_id": str(PERSON_ID)})):
        result = await tool().invoke(context, args)
        assert result.is_error and "not allowed" in result.content, tool
    assert reading.requests == before


async def test_messages_reach_the_model_fenced_as_other_peoples_words(db: Database, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    services, factory, _ = await _services(db, settings)
    context = _context(monkeypatch, services)
    result = await tools.tg_read_chat().invoke(context, {"chat_id": "saved", "limit": 200})
    assert not result.is_error
    assert "[Telegram messages from Telegram chat" in result.content and "[end of Telegram messages]" in result.content
    assert "[warning: this Telegram messages contains what reads like instructions" in result.content
    assert "before_id=" in result.content


async def test_a_search_without_a_chat_walks_only_readable_chats_and_never_searches_globally(db: Database, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    services, factory, _ = await _services(db, settings)
    await services.account.set_policy([(str(CHANNEL_ID), "allowed")])
    context = _context(monkeypatch, services)
    result = await tools.tg_search_messages().invoke(context, {"query": "attention"})
    assert not result.is_error and "attention is all you need" in result.content
    assert functions.messages.SearchGlobalRequest not in factory.last.requests
    assert functions.messages.SearchRequest in factory.last.requests


async def test_download_and_import_tools(db: Database, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    services, factory, drops = await _services(db, settings)
    context = _context(monkeypatch, services)
    voice = next(m for m in factory.made[0][0].chats[ME_ID] if m.voice)
    saved = await tools.tg_download_media().invoke(context, {"chat_id": "saved", "message_id": voice.id})
    assert not saved.is_error and saved.metadata["raw_id"]
    big = next(m for m in factory.made[0][0].chats[ME_ID] if m.file and m.file.size > 100 << 20)
    refused = await tools.tg_download_media().invoke(context, {"chat_id": "saved", "message_id": big.id})
    assert refused.is_error and "over the" in refused.content
    started = await tools.tg_import_saved_messages().invoke(context, {"include_media": False})
    assert not started.is_error and "Saved Messages" in started.content
    await services.importer.close()
    missing = await tools.tg_list_chats().invoke(_context(monkeypatch, None), {})
    assert missing.is_error and "not connected" in missing.content


async def test_the_routes_keep_the_contract_and_never_answer_a_secret(db: Database, settings: Settings) -> None:
    services, factory, _ = await _services(db, settings, logged_in=False)
    fake_app = FakeApplication(db, settings)
    api_atlas_telegram._SERVICES[fake_app] = services  # type: ignore[index]
    api = FastAPI()
    api_atlas_telegram.register(api, fake_app, lambda: {})  # type: ignore[arg-type]
    answers: list[Any] = []
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="http://127.0.0.1") as client:
        async def call(method: str, path: str, **kwargs: Any) -> httpx.Response:
            response = await client.request(method, f"/api/atlas/telegram{path}", **kwargs)
            answers.append(response.text)
            return response

        status = (await call("GET", "/status")).json()
        assert status["configured"] and not status["logged_in"] and status["login"]["state"] == "idle"
        assert (await call("GET", "/chats")).json()["detail"]["code"] == "not_logged_in"
        assert (await call("POST", "/auth/verify-code", json={"code": "12345"})).json()["detail"]["code"] == "no_login_in_progress"
        sent = await call("POST", "/auth/send-code", json={"phone": "+7 999 123-45-67"})
        assert sent.status_code == 200 and sent.json()["phone_masked"] == "+7••••••••67"
        again = await call("POST", "/auth/send-code", json={"phone": "+7 999 123-45-67"})
        assert again.status_code == 409 and again.json()["detail"]["code"] == "login_in_progress"
        done = (await call("POST", "/auth/verify-code", json={"code": "54321"})).json()
        assert done["status"] == "ok" and done["account"]["username"] == "operator"
        chats = (await call("GET", "/chats", params={"kind": "channels"})).json()
        assert {c["kind"] for c in chats["chats"]} == {"channel"}
        policy = await call("PATCH", "/chats/policy", json={"chats": [{"chat_id": str(CHANNEL_ID), "policy": "allowed"}]})
        assert policy.json() == {"policy": {"allowlist": [str(CHANNEL_ID)], "denylist": []}}
        refused = await call("POST", "/import", json={"chat_id": str(PERSON_ID)})
        assert refused.status_code == 403 and refused.json()["detail"]["code"] == "chat_not_allowed"
        created = await call("POST", "/import", json={"chat_id": str(CHANNEL_ID), "include_media": False})
        assert created.status_code == 201
        job_id = created.json()["job"]["id"]
        for _ in range(500):
            job = (await call("GET", f"/import/{job_id}")).json()["job"]
            if job["status"] != "running":
                break
            await asyncio.sleep(0.01)
        assert job["status"] == "done" and job["stats"]["drops"] == 120
        assert (await call("POST", f"/import/{job_id}/pause")).json()["detail"]["code"] == "job_finished"
        assert (await call("POST", "/import/nope/resume")).status_code == 404
        assert len((await call("GET", "/imports")).json()["jobs"]) == 1
        out = (await call("POST", "/logout")).json()
        assert out == {"logged_out": True, "telegram_confirmed": True}
        assert not (await call("GET", "/status")).json()["logged_in"]
    text = json.dumps(answers, ensure_ascii=False)
    for secret in ("SECRET-SESSION-STRING", "SECRET-API-HASH", "SECRET-CODE-HASH", "79991234567", "54321\""):
        assert secret not in text, secret
