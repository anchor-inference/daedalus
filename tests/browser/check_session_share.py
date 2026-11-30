"""A live link, end to end: a real host, a scripted model, a real browser, and a visitor with no credential.

The operator makes the link in the share dialog. A fresh browser context, which holds nothing of the
operator's, opens it on the services door, gives a name, sends a message and watches the answer stream
in; the Files tab shows what the agent wrote. Links that leave the files to read only or not at all, and
terminals kept to the container, are opened the same way. With the link's token in hand the API refuses another
session, the settings, the secrets and the session list. The operator's header counts the visitor. Then
the link is revoked and the open page loses the conversation at once.

    CHROMIUM=... .venv/bin/python tests/browser/check_session_share.py
    LANG_UI=ru SHOTS=/some/dir .venv/bin/python tests/browser/check_session_share.py

``SHOTS`` names a folder for the screenshots (none are written without it).
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import socket
import struct
import sys
import tempfile
import threading
import time
import urllib.request
import zlib
from collections.abc import AsyncIterator
from pathlib import Path
from queue import Queue
from typing import Any

import httpx
from playwright.sync_api import expect, sync_playwright
from protocore.contracts.llm import ProviderDelta, ProviderDeltaKind

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from daedalus.app import Application  # noqa: E402
from daedalus.config import ModelConfig, ModelPresetConfig, ProviderConfig, RuntimeConfig, Settings  # noqa: E402
from daedalus.providers import modelsdev  # noqa: E402
from tests.unit.test_session_runner import ScriptedProvider  # noqa: E402

CHROMIUM = os.environ.get("CHROMIUM") or None
LANG = os.environ.get("LANG_UI", "en")
SHOTS = Path(os.environ["SHOTS"]) if os.environ.get("SHOTS") else None
ANSWER = ["The menu ", "is written ", "to menu.md: ", "bread three euros, ", "coffee two."]
MEDIA_REF = re.compile(r"!\[[^\]\n]{0,500}\]\(daedalus-media:[0-9a-f-]{36}\)")


def png(width: int, height: int, colour: tuple[int, int, int]) -> bytes:
    """A real picture of one colour, small enough to read from the page's own bytes and big enough to be seen."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    row = b"\x00" + bytes(colour) * width
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(row * height)) + chunk(b"IEND", b"")


class SlowProvider(ScriptedProvider):
    """The agent's turns from a script, its answer in pieces with pauses, so the page can be seen streaming.
    A request without the agent's tools (a title, a suggestion) gets a short text and leaves the script alone."""

    def __init__(self) -> None:
        super().__init__([])
        self.started = threading.Event()
        self.helpers: list[tuple[str, str]] = []
        """``(purpose, model)`` of each short helper call (a title, a summary), in order."""
        self.surfaces: list[set[str]] = []
        """The tool names each streamed request offered, in order: a turn with no ``Write`` is still a turn."""

    def accepts_images(self, model: str) -> bool:
        """It takes pictures, so ImageView hands the picture back with its result instead of a description."""
        return True

    async def complete_text(self, request: Any) -> Any:  # type: ignore[override]
        self.helpers.append((str(getattr(request.observability, "call_purpose", "") or ""), str(request.model)))
        return await super().complete_text(request)

    async def stream_with_tools(self, request: Any) -> AsyncIterator[ProviderDelta]:  # type: ignore[override]
        self.surfaces.append({tool.name for tool in request.tools})
        if not any(tool.name in ("Write", "Read", "HistorySearch") for tool in request.tools):
            yield ProviderDelta(kind=ProviderDeltaKind.text, content="Menu")
            yield ProviderDelta(kind=ProviderDeltaKind.usage, usage={"input_tokens": 1, "output_tokens": 1, "cache_read_tokens": 0})
            yield ProviderDelta(kind=ProviderDeltaKind.finish, finish_reason="stop")
            return
        if self.script and "tool" in self.script[0]:
            async for delta in super().stream_with_tools(request):
                yield delta
            return
        if self.script and self.script[0].get("echo_media"):
            # The answer that places the file AttachMedia prepared: the line it returned is the only way a
            # picture reaches the answer, and its id is made by the host, so it is read back from the request.
            self.requests.append(request)
            self.script.pop(0)
            found = MEDIA_REF.search(repr(request.messages))
            yield ProviderDelta(kind=ProviderDeltaKind.text, content=f"Here it is: {found.group(0) if found else 'no media line came back'}")
            yield ProviderDelta(kind=ProviderDeltaKind.usage, usage={"input_tokens": 10, "output_tokens": 5, "cache_read_tokens": 0})
            yield ProviderDelta(kind=ProviderDeltaKind.finish, finish_reason="stop")
            return
        self.requests.append(request)
        if self.script:
            self.script.pop(0)
        self.started.set()
        for piece in ANSWER:
            yield ProviderDelta(kind=ProviderDeltaKind.text, content=piece)
            await asyncio.sleep(0.6)
        yield ProviderDelta(kind=ProviderDeltaKind.usage, usage={"input_tokens": 10, "output_tokens": 5, "cache_read_tokens": 0})
        yield ProviderDelta(kind=ProviderDeltaKind.finish, finish_reason="stop")


def free_port() -> int:
    while True:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = int(sock.getsockname()[1])
        # The agent hands 8100–8119 to its own previews; never photograph someone else's.
        if not 8100 <= port <= 8119:
            return port


class Host:
    """A whole host in a thread: its own state, an API port and a services door port, a scripted model."""

    def __init__(self) -> None:
        self.scratch = tempfile.TemporaryDirectory(prefix="session-share-browser-")
        self.port = free_port()
        self.door = free_port()
        self.ready: Queue[tuple[str, str] | Exception] = Queue(maxsize=1)
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.provider = SlowProvider()
        self.app: Application | None = None
        self.loop: asyncio.AbstractEventLoop | None = None

    def run(self, work: Any) -> Any:
        """A coroutine on the host's loop, from the browser's thread: what the host's own code would do."""
        assert self.loop is not None
        return asyncio.run_coroutine_threadsafe(work, self.loop).result(timeout=30)

    def publish(self, kind: str, payload: dict[str, Any], **ids: str) -> None:
        """An event on the host's bus, from the browser's thread, as the host's own code would publish it."""
        assert self.app is not None and self.app.manager is not None and self.loop is not None
        asyncio.run_coroutine_threadsafe(self.app.manager.bus.publish(kind, payload, **ids), self.loop).result(timeout=10)

    def _run(self) -> None:
        try:
            asyncio.run(self._serve())
        except Exception as exc:  # noqa: BLE001 — handed to the waiting thread
            if self.ready.empty():
                self.ready.put(exc)
            else:
                raise

    async def _serve(self) -> None:
        root = Path(self.scratch.name)
        settings = Settings(_env_file=None, state_dir=root / "state", workspaces_dir=root / "workspaces", bot_repo_dir=ROOT,  # type: ignore[call-arg]
                            core_repo_dir=ROOT.parent / "protocore-exp", owner_user_id=1, telegram_bot_token="", native=True,
                            api_port=self.port, services_door_port=self.door, api_host="127.0.0.1", services_public_host="localhost")
        config = RuntimeConfig(
            seeded=["claude-subscription", "openai-anthropic-keys", "more-provider-endpoints"],
            providers={"fake": ProviderConfig(kind="openai_compat", base_url="http://127.0.0.1:1/v1",
                                              pricing={"fake-model": {"input": 0.1, "output": 0.1, "cache_hit": 0.1, "input_limit": 128000,
                                                                      "limit_source": "scripted provider contract"}})},
            # A model that thinks, so the link can give the visitor efforts of the conversation's own model, and a
            # second one beside it for the visitor to switch to.
            presets={"fake": ModelPresetConfig(provider="fake", model="fake-model", label="Fake One", thinking=True, reasoning_effort="high", context_window=32000, max_output_tokens=2048),
                     "fake-two": ModelPresetConfig(provider="fake", model="fake-model-2", label="Fake Two", thinking=True, reasoning_effort="high", context_window=32000, max_output_tokens=2048)},
            model=ModelConfig(preset="fake"),
        )
        config.save(settings.config_path)

        async def no_catalog() -> dict[str, Any]:
            return {}

        modelsdev.fetch_catalog = no_catalog  # type: ignore[assignment]
        app = Application(settings)
        try:
            await app.start()
            assert app.manager is not None
            old = app.manager.providers.get("fake")
            self.provider.endpoint = old.endpoint  # type: ignore[misc]
            app.manager.providers._providers["fake"] = self.provider  # type: ignore[assignment]
            self.app, self.loop = app, asyncio.get_running_loop()
            self.ready.put((f"http://127.0.0.1:{self.port}", str(app.extensions["api_token"])))
            await asyncio.to_thread(self.stop.wait)
            await old.aclose()
        finally:
            await app.shutdown()

    def __enter__(self) -> tuple[str, str]:
        self.thread.start()
        reply = self.ready.get(timeout=90)
        if isinstance(reply, Exception):
            raise reply
        base, token = reply
        for _ in range(200):
            try:
                with urllib.request.urlopen(f"{base}/app/", timeout=1) as response:
                    if response.status == 200:
                        break
            except OSError:
                time.sleep(0.05)
        else:
            raise AssertionError("the host did not serve the app")
        return base, token

    def __exit__(self, *_: object) -> None:
        self.stop.set()
        self.thread.join(timeout=60)
        self.scratch.cleanup()


def wait_idle(api: Any, session_id: str) -> None:
    for _ in range(300):
        if api("GET", f"/api/sessions/{session_id}")["status"] == "idle":
            return
        time.sleep(0.1)
    raise AssertionError("the turn did not end")


def word(en: str, ru: str) -> str:
    return ru if LANG == "ru" else en


def shot(page: Any, name: str) -> None:
    if SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(SHOTS / f"session-share-{name}-{LANG}.png"))


def attached_files(browser: Any, host: Host, base: str, token: str, api: Any) -> None:
    """A visitor sees what the conversation carries: the files and pictures the operator attached to a
    message, the file the agent sent, and the picture it placed in its answer. Each is loaded by the
    visitor's own page, under the link's prefix, and counted as shown only when the browser decoded it."""
    gallery = api("POST", "/api/sessions", {"title": word("Gallery", "Галерея")})["id"]
    headers = {"x-daedalus-token": token}
    put = httpx.post(f"{base}/api/sessions/{gallery}/files/upload", headers=headers, timeout=30,
                     files=[("files", ("sent-chart.png", png(48, 32, (200, 60, 60)), "image/png")),
                            ("files", ("sent-report.csv", b"item,price\nbread,3\ncoffee,2\n", "text/csv"))])
    assert put.status_code == 200, put.text
    # The first step looks at the chart: its picture comes back with the tool's result and is served by the call.
    looked = f"call_{len(host.provider.requests) + 1}"
    script = [
        {"tool": "ImageView", "args": {"path": "sent-chart.png"}},
        {"tool": "SendFile", "args": {"path": "sent-report.csv"}},
        {"tool": "SendFile", "args": {"path": "sent-chart.png"}},
        {"tool": "AttachMedia", "args": {"items": [{"path": "sent-chart.png", "alt": "chart"}]}},
        {"echo_media": True},
    ]
    host.provider.script = script
    sent = httpx.post(f"{base}/api/sessions/{gallery}/upload", headers=headers, timeout=30, data={"text": "Here are my pictures"},
                      files=[("files", ("photo.png", png(64, 48, (30, 90, 200)), "image/png")),
                             ("files", ("notes.txt", b"call the baker at nine\n", "text/plain"))])
    assert sent.status_code == 200, sent.text
    for _ in range(300):
        time.sleep(0.2)
        if not host.provider.script and api("GET", f"/api/sessions/{gallery}")["status"] == "idle":
            break
    else:
        raise AssertionError("the gallery's run did not finish")
    # A file orchestration keeps by handle, carried by a message of this conversation as its attachment.
    from protocore.contracts.types import Message, MessageRole, TextBlock

    from daedalus.host import attached_files as kept_files
    manager = host.app.manager  # type: ignore[union-attr]
    kept = host.run(manager.files.add(png(40, 30, (40, 160, 90)), name="kept-plan.png", mime="image/png", origin="operator", scope="main", actor="operator"))
    host.run(manager.sessions.append_transcript(gallery, [Message(role=MessageRole.user, content_blocks=[TextBlock(text="The plan, kept")],
                                                                  metadata={kept_files.METADATA_KEY: [kept_files.kept_entry(kept.id, "kept-plan.png", "image/png", 0)]})]))
    link = api("POST", f"/api/sessions/{gallery}/live-shares", {})["url"]

    guest = browser.new_context(viewport={"width": 1440, "height": 900})
    page = guest.new_page()
    refused: list[str] = []
    page.on("response", lambda r: refused.append(f"{r.request.method} {r.url.split('/v/')[-1].split('/', 1)[-1]}") if r.status >= 400 and "/v/" in r.url else None)
    page.goto(f"{link}?lang={LANG}")
    expect(page.locator(".chat-title")).to_have_text(word("Gallery", "Галерея"), timeout=15000)

    def decoded(selector: str) -> list[int]:
        return page.eval_on_selector_all(selector, "els => els.map(e => e.complete ? e.naturalWidth : 0)")

    # The picture the operator attached, and the kept file a message carries: thumbnails above their messages,
    # the kept one through the conversation's own route.
    expect(page.locator(".msg-thumb.ready img")).to_have_count(2, timeout=15000)
    page.wait_for_function("() => [...document.querySelectorAll('.msg-thumb.ready img')].every(e => e.complete && e.naturalWidth > 0)", timeout=10000)
    assert sorted(decoded(".msg-thumb.ready img")) == [40, 64], decoded(".msg-thumb.ready img")
    kept_src = page.eval_on_selector_all(".msg-thumb.ready img", "els => els.map(e => e.currentSrc || e.src)")
    assert any(f"/api/sessions/{gallery}/kept/{kept.id}/download" in src for src in kept_src) or any(src.startswith("blob:") for src in kept_src), kept_src
    # The picture the agent's ImageView returned, as the browser decodes it from the call's own route.
    token_path = "/v/" + link.split("/v/")[1].rstrip("/")
    width = page.evaluate(f"""() => new Promise(resolve => {{ const img = new Image(); img.onload = () => resolve(img.naturalWidth); img.onerror = () => resolve(-1);
        img.src = '{token_path}/api/sessions/{gallery}/tool-results/{looked}/images/download?path=image-1.png'; }})""")
    assert width == 48, f"the tool's picture did not reach the visitor: {width}"
    status = page.evaluate(f"() => fetch('{token_path}/api/sessions/{gallery}/kept/{kept.id}/download?path=kept-plan.png').then(r => r.status)")
    assert status == 200, status
    # The file they attached: a card that opens the file in the panel with its words in it.
    card = page.locator(".msg-file", has_text="notes.txt")
    expect(card).to_have_count(1)
    card.click()
    expect(page.locator(".panel")).to_contain_text("call the baker at nine", timeout=10000)
    # The file the agent sent: a card whose download link is under the link's prefix and answers.
    sent_card = page.locator(".artifact[data-path='sent-report.csv']")
    expect(sent_card).to_have_count(1, timeout=10000)
    # The picture the agent placed in its answer: drawn, not a retry button.
    expect(page.locator(".inline-media, .inline-media-error")).to_have_count(1, timeout=15000)
    assert page.locator(".inline-media-error").count() == 0, f"the placed picture shows a retry button; routes the door refused: {sorted(set(refused))}"
    expect(page.locator(".inline-media img")).to_have_count(1)
    page.wait_for_function("() => [...document.querySelectorAll('.inline-media img')].every(e => e.complete && e.naturalWidth > 0)", timeout=10000)
    assert decoded(".inline-media img") == [48], decoded(".inline-media img")
    # Every download link on the page, as the browser would follow it, is under the link and answers.
    hrefs = page.eval_on_selector_all(".artifact a[href], .inline-file a[href]", "els => els.map(e => e.href)")
    assert hrefs, "no download link was drawn"
    for href in hrefs:
        assert f"/v/{link.split('/v/')[1].rstrip('/')}/api/" in href, href
        got = page.evaluate("href => fetch(href, {credentials: 'omit'}).then(r => r.status)", href)
        assert got == 200, (href, got)
    # The Attachments tab lists all of it, and each row's address answers for the visitor too.
    open_attachments(page)
    rows = page.locator("[data-tool-page=attachments] [data-attachment] a.tool-row-main")
    expect(rows.first).to_be_visible(timeout=10000)
    assert rows.count() >= 4, rows.count()
    for href in rows.evaluate_all("els => els.map(e => e.href)"):
        assert "/v/" in href, f"an attachment row points outside the link: {href}"
        got = page.evaluate("href => fetch(href, {credentials: 'omit'}).then(r => r.status)", href)
        assert got == 200, (href, got)
    unexpected = sorted({entry for entry in refused if not entry.startswith("POST api/presence")})
    assert not unexpected, f"the visitor's page asked for routes the door refused: {unexpected}"
    guest.close()


def limits_held(browser: Any, host: Host, base: str, api: Any) -> None:
    """A conversation of a project, shared with the service model set to the other preset: the visitor's
    page reads the conversation's notes and never the project's, the title of the visitor's first message
    is asked of the link's service model, and the visitor's stream carries the conversation's events but
    none of its terminals' (the link has none) and none of the project's notes."""
    folder = Path(host.scratch.name) / "firm"
    folder.mkdir(exist_ok=True)
    project = api("POST", "/api/projects", {"name": "Firm", "folders": [{"path": str(folder)}]})["id"]
    chat = api("POST", "/api/sessions", {"autotitle": True, "title": "Plan the week", "project_id": project})["id"]
    own_note = api("POST", f"/api/sessions/{chat}/notes", {"scope": "chat", "title": "Ours"})["id"]
    project_note = api("POST", f"/api/sessions/{chat}/notes", {"scope": "project", "title": "The project's plan"})["id"]
    roles = {role["id"]: role for role in api("GET", f"/api/sessions/{chat}/live-shares/options")["roles"]}
    assert {"translation", "service"} <= set(roles), sorted(roles)
    policy = {"roles": {"service": {"preset": "fake-two", "effort": "", "account": "", "allowed": []}}, "terminals": "none", "shell": "none"}
    link = api("POST", f"/api/sessions/{chat}/live-shares", {"policy": policy})["url"]
    token = link.split("/v/")[1].rstrip("/")
    guest = browser.new_context(viewport={"width": 1440, "height": 900})
    page = guest.new_page()
    page.goto(f"{link}?lang={LANG}")
    expect(page.locator(".composer")).to_be_visible(timeout=15000)
    notes = page.evaluate(f"() => fetch('/v/{token}/api/sessions/{chat}/notes').then(r => r.json())")
    assert notes["project_scope"] is None and [n["id"] for n in notes["chat"]["notes"]] == [own_note], notes
    statuses = page.evaluate(f"() => Promise.all(['{own_note}', '{project_note}'].map(id => fetch('/v/{token}/api/notes/' + id).then(r => r.status)))")
    assert statuses == [200, 404], statuses
    # The visitor's stream, opened as the page opens it, then three events of this conversation.
    page.evaluate(f"""() => {{ window.__seen = []; const source = new EventSource('/v/{token}/api/events?session={chat}');
        for (const kind of ['session.status', 'terminal.title', 'notes.changed']) source.addEventListener(kind, () => window.__seen.push(kind));
        return new Promise(resolve => source.addEventListener('hello', () => resolve(true))); }}""")
    host.publish("terminal.title", {"title": "secret-build"}, session_id=chat, terminal_id="t1")
    host.publish("notes.changed", {"scope": "project", "scope_id": project, "change": "updated", "by": "operator"}, session_id=chat)
    host.publish("session.status", {"status": "idle"}, session_id=chat)
    page.wait_for_function("() => window.__seen.includes('session.status')", timeout=10000)
    page.wait_for_timeout(300)
    seen = page.evaluate("() => window.__seen")
    assert seen == ["session.status"], f"the visitor's stream carried what the link hides: {seen}"
    # The visitor's first message names the chat, on the link's service model: the title was asked of the
    # session's own model (Fake One) before, whatever the link said.
    host.provider.script = [{"text": "streamed"}]
    page.locator(".composer .composer-field").fill(word("Plan the week.", "Спланируй неделю."))
    page.locator(".composer .roundbtn.primary").click()
    deadline = time.monotonic() + 30

    def titles() -> list[str]:
        return [model for purpose, model in host.provider.helpers if purpose == "session_title"]

    while not titles() and time.monotonic() < deadline:
        page.wait_for_timeout(100)
    assert titles() == ["fake-model-2"], host.provider.helpers
    wait_idle(api, chat)
    guest.close()


def account_chip(browser: Any, host: Host, api: Any) -> None:
    """A conversation on a subscription with three accounts, shared so that its visitor may run on two of them:
    the visitor's model picker shows the account chip, and its menu offers those two and nothing else (not the
    third, and not "the usual order", which the link leaves out). The host's route was tested alone; the chip on
    a visitor's page had never been drawn in a browser, because this host had no accounts."""
    from daedalus.config import keyproxy_base

    async def plan() -> list[str]:
        assert host.app is not None and host.app.manager is not None
        config = host.app.manager.config
        config.providers["plan"] = ProviderConfig(name="Plan", base_url=keyproxy_base() + "/claude/v1")
        config.presets["on-plan"] = ModelPresetConfig(provider="plan", model="plan-model", label="On the plan", context_window=32000, max_output_tokens=2048)
        accounts = host.app.manager.subscription_accounts
        return [(await accounts.add("claude", name)).id for name in ("Work", "Home", "Spare")]

    work, home, spare = host.run(plan())
    chat = api("POST", "/api/sessions", {"title": word("On the plan", "На подписке")})["id"]
    api("POST", f"/api/sessions/{chat}/model", {"preset": "on-plan"})
    policy = {"roles": {"main": {"preset": "on-plan", "effort": "", "account": work, "allowed": [{"preset": "on-plan", "accounts": [work, home], "efforts": []}]}},
              "terminals": "none", "shell": "none"}
    # Written into the link as the window writes "this model, on Work or Home". The window offers only presets
    # whose endpoint answers, and this one is a key proxy nobody runs here, so the row is written directly, as
    # the route's own test writes it.
    made = api("POST", f"/api/sessions/{chat}/live-shares", {"policy": {"terminals": "none", "shell": "none"}})
    assert host.app is not None
    host.run(host.app.db.execute("UPDATE session_shares SET policy = ? WHERE id = ?", (json.dumps(policy), made["id"])))
    link = made["url"]
    for width, height in ((1440, 900), (390, 844)):
        phone = width < 600
        guest = browser.new_context(viewport={"width": width, "height": height}, is_mobile=phone, has_touch=phone, color_scheme="dark")
        page = guest.new_page()
        page.goto(f"{link}?lang={LANG}")
        expect(page.locator(".composer")).to_be_visible(timeout=15000)
        page.locator(".composer .model-select").click()
        chip = page.locator(".model-account-chip")
        expect(chip).to_be_visible(timeout=10000)
        expect(chip).to_contain_text("Work")
        chip.click()
        menu = page.locator(".account-menu[role=menu]")
        expect(menu).to_be_visible(timeout=5000)
        rows = [row.get_attribute("data-account") for row in menu.locator("[data-account]").all()]
        assert rows == [work, home], f"the visitor's account menu offers {rows}, not Work and Home ({spare} is the operator's alone)"
        page.wait_for_timeout(500)
        shot(page, f"account-chip-{'phone' if phone else 'desktop'}")
        guest.close()


def files_held(browser: Any, host: Host, base: str, token: str, api: Any) -> None:
    """What a link leaves of the conversation's files, for the agent and for the visitor's own hands, and the
    terminals kept to the container. Read only: the visitor's turn offers the agent reading tools and no
    writing ones, the Files tab lists the folder with no upload, and an upload is refused. None: the menu
    has no Files tab and the folder's routes are refused. Terminals in the container only: the stream
    carries a container terminal's events and none of a host terminal's."""
    chat = api("POST", "/api/sessions", {"title": word("Ledger", "Книга учёта")})["id"]
    put = httpx.post(f"{base}/api/sessions/{chat}/files/upload", headers={"x-daedalus-token": token}, timeout=30,
                     files=[("files", ("ledger.csv", b"day,sum\nmonday,12\n", "text/csv"))])
    assert put.status_code == 200, put.text
    reading = api("POST", f"/api/sessions/{chat}/live-shares", {"policy": {"files": "read", "shell": "none", "terminals": "none"}})
    assert reading["policy"].get("files") == "read", reading["policy"]
    v = "/v/" + reading["url"].split("/v/")[1].rstrip("/")
    guest = browser.new_context(viewport={"width": 1440, "height": 900})
    page = guest.new_page()
    page.goto(f"{reading['url']}?lang={LANG}")
    expect(page.locator(".composer")).to_be_visible(timeout=15000)
    host.provider.script = [{"text": "streamed"}]
    asked = len(host.provider.surfaces)
    page.locator(".composer .composer-field").fill(word("What is in the ledger?", "Что в книге учёта?"))
    page.locator(".composer .roundbtn.primary").click()
    deadline = time.monotonic() + 30
    while not any("Read" in tools for tools in host.provider.surfaces[asked:]) and time.monotonic() < deadline:
        page.wait_for_timeout(100)
    offered = next((tools for tools in host.provider.surfaces[asked:] if "Read" in tools), set())
    assert {"Read", "Find", "Search"} <= offered and not offered & {"Write", "Edit", "AppendFile", "FinalizeFile", "Exec"}, sorted(offered)
    wait_idle(api, chat)
    page.get_by_role("button", name=word("Session actions", "Действия с сессией")).click()
    page.get_by_role("menuitem", name=word("Project files", "Файлы проекта")).click()
    expect(page.locator(".panel").get_by_text("ledger.csv").first).to_be_visible(timeout=10000)
    expect(page.locator(".panel").get_by_role("button", name=word("upload", "загрузить"))).to_have_count(0)
    shot(page, "files-read")
    sent = page.evaluate(f"""() => {{ const form = new FormData(); form.append('files', new Blob(['x']), 'note.txt');
        return fetch('{v}/api/sessions/{chat}/files/upload', {{method: 'POST', body: form}}).then(r => r.status); }}""")
    assert sent == 403, sent
    # Terminals kept to the container: the link's row says so (a host session offers no such choice, so the
    # row is written as a container session's link would be), and the stream sorts the terminals' events.
    host.run(host.app.db.execute("UPDATE session_shares SET policy = ? WHERE id = ?", ('{"files": "read", "shell": "none", "terminals": "container"}', reading["id"])))  # type: ignore[union-attr]
    page.evaluate(f"""() => {{ window.__titles = []; const source = new EventSource('{v}/api/events?session={chat}');
        source.addEventListener('terminal.title', (e) => window.__titles.push(JSON.parse(e.data).terminal_id));
        source.addEventListener('session.status', () => window.__titles.push('status'));
        return new Promise(resolve => source.addEventListener('hello', () => resolve(true))); }}""")
    host.publish("terminal.created", {"env": "container", "owner_kind": "session", "owner_id": chat, "title": "", "cwd": "/workspace", "profile": "shell", "sandbox": True},
                 session_id=chat, terminal_id="boxed-term")
    host.publish("terminal.title", {"title": "cat ~/.ssh/config"}, session_id=chat, terminal_id="host-term")
    host.publish("terminal.title", {"title": "npm test"}, session_id=chat, terminal_id="boxed-term")
    host.publish("session.status", {"status": "idle"}, session_id=chat)
    page.wait_for_function("() => window.__titles.includes('status')", timeout=10000)
    page.wait_for_timeout(300)
    titles = page.evaluate("() => window.__titles")
    assert titles == ["boxed-term", "status"], f"a host terminal's event reached the visitor: {titles}"
    guest.close()

    # No files at all: no Files tab in the menu, and the folder's routes are refused.
    closed = api("POST", f"/api/sessions/{chat}/live-shares", {"policy": {"files": "none", "shell": "none", "terminals": "none"}})
    v = "/v/" + closed["url"].split("/v/")[1].rstrip("/")
    guest = browser.new_context(viewport={"width": 1440, "height": 900})
    page = guest.new_page()
    page.goto(f"{closed['url']}?lang={LANG}")
    expect(page.locator(".composer")).to_be_visible(timeout=15000)
    page.get_by_role("button", name=word("Session actions", "Действия с сессией")).click()
    expect(page.get_by_role("menuitem", name=word("Notes", "Заметки"))).to_be_visible()
    expect(page.get_by_role("menuitem", name=word("Project files", "Файлы проекта"))).to_have_count(0)
    page.keyboard.press("Escape")
    statuses = page.evaluate(f"() => Promise.all(['files', 'download?path=ledger.csv', 'files/search?q=day'].map(p => fetch('{v}/api/sessions/{chat}/' + p).then(r => r.status)))")
    assert statuses == [403, 403, 403], statuses
    guest.close()


def open_attachments(page: Any) -> None:
    """The Attachments tab of the visitor's panel, through the menu a visitor has."""
    page.get_by_role("button", name=word("Session actions", "Действия с сессией")).click()
    page.get_by_role("menuitem", name=word("Project files", "Файлы проекта")).click()
    panel = page.locator(".panel")
    expect(panel).to_be_visible()
    panel.locator(".panel-add").click()
    page.locator("[data-tool=attachments]").click()


def main() -> None:
    host = Host()
    with host as (base, token), sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=CHROMIUM)
        operator = playwright.request.new_context(base_url=base, extra_http_headers={"x-daedalus-token": token})

        def api(method: str, path: str, body: dict[str, Any] | None = None) -> Any:
            response = operator.fetch(path, method=method, data=body)
            assert response.ok, f"{method} {path}: {response.status} {response.text()}"
            return response.json()

        mine = api("POST", "/api/sessions", {"title": word("Bakery menu", "Меню пекарни")})["id"]
        other = api("POST", "/api/sessions", {"title": "Private"})["id"]
        host.provider.script = [
            {"tool": "Write", "args": {"path": "menu.md", "content": "# Menu\n\nBread 3 EUR\nCoffee 2 EUR\n"}},
            {"text": "streamed"},
        ]

        # 1. The operator makes the link in the share dialog.
        desk = browser.new_context(viewport={"width": 1440, "height": 900})
        own = desk.new_page()
        own.goto(f"{base}/app/agents/{mine}?token={token}&lang={LANG}")
        own.get_by_role("button", name=word("Session actions", "Действия с сессией")).click()
        own.get_by_role("menuitem", name=re.compile(word("^Share", "^Поделиться"))).click()
        sheet = own.locator(".sheet")
        expect(sheet.locator(".live-warning")).to_be_visible()
        expect(sheet.locator(".live-reach")).to_have_attribute("data-reach", "machine")
        # The dialog's button opens the link's own window; its decision makes the link (no password, every
        # role at the session's value but the conversation's, whose own model is given Low beside its High),
        # and the window then shows the link beside its settings.
        sheet.get_by_role("button", name=word("Create live link", "Создать живую ссылку")).click()
        window = own.locator("[data-live-window]")
        main_role = window.locator(".live-role[data-role='main']")
        main_role.get_by_role("radio", name=word("From a set", "Из набора")).click(timeout=15000)
        # This host runs its conversations on the operator's own machine: the window says so where the agent's
        # commands are set, and a new link starts with them off. The translation and service models are rows
        # of their own, kept at their present values.
        expect(window.locator("[data-shell-host]")).to_be_visible()
        expect(window.locator("[data-live-row='shell']")).to_have_attribute("data-value", "none")
        # The files there are the operator's own, so a new link reads them and changes none; this conversation's
        # agent is to write a file for its visitor, which the operator allows here by hand.
        files_row = window.locator("[data-live-row='files']")
        expect(files_row).to_have_attribute("data-value", "read")
        expect(files_row.locator("[role=radio][aria-checked=true]")).to_have_text(word("Read", "Читать"))
        files_row.get_by_role("radio", name=word("Change", "Менять"), exact=True).click()
        expect(files_row).to_have_attribute("data-value", "all")
        expect(window.locator(".live-role[data-role='service']")).to_have_count(1)
        expect(window.locator(".live-role[data-role='translation']")).to_have_count(1)
        own_row = main_role.locator(".live-allowed-row[data-preset='fake']")
        expect(own_row.locator(".live-chipbtn.own")).to_have_text(word("High", "Высокое"))
        own_row.locator(".live-chipbtn", has_text=word("Low", "Низкое")).click()
        main_role.locator(".live-allowed-row[data-preset='fake-two'] .live-allowed-main input").check()
        # The agent's helpers keep the conversation's model only, where the session itself lets them use both.
        main_helpers = window.locator(".live-role[data-role='subagents']")
        main_helpers.locator(".live-allowed-row[data-preset='fake-two'] .live-allowed-main input").uncheck()
        shot(own, "window-efforts")
        window.locator(".live-save").click(timeout=15000)
        expect(window.locator(".live-win-row.on")).to_have_count(1, timeout=10000)
        own.keyboard.press("Escape")
        field = own.locator(".live-links .live-link input.field")
        expect(field).to_be_visible(timeout=10000)
        link = field.input_value()
        assert link.startswith(f"http://localhost:{host.door}/v/") and link.endswith("/"), link
        shot(own, "dialog")
        own.keyboard.press("Escape")
        share_token = link.split("/v/")[1].rstrip("/")
        whole = api("GET", f"/api/sessions/{mine}/live-shares")["links"][0]["policy"]
        assert whole.get("shell") == "none" and whole.get("files", "all") == "all" and {"service", "translation"} <= set(whole["roles"]) and whole.get("allow_unpriced") is False, whole
        stored = api("GET", f"/api/sessions/{mine}/live-shares")["links"][0]["policy"]["roles"]
        kept = stored["main"]
        assert kept == {"preset": "fake", "effort": "high", "account": "", "allowed": [{"preset": "fake", "accounts": [], "efforts": ["high", "low"]},
                                                                                       {"preset": "fake-two", "accounts": [], "efforts": []}]}, kept
        assert stored["subagents"]["preset"] == "fake" and [entry["preset"] for entry in stored["subagents"]["allowed"]] in ([], ["fake"]), stored["subagents"]
        assert sorted(api("GET", f"/api/sessions/{mine}/subagent-models")["allowed"]) == ["fake", "fake-two"]

        # 2. A fresh context, with nothing of the operator's, opens the link.
        guest = browser.new_context(viewport={"width": 1440, "height": 900})
        assert not guest.cookies()
        visit = guest.new_page()
        refused: list[str] = []
        visit.on("response", lambda r: refused.append(f"{r.request.method} {r.url.split('/v/')[-1].split('/', 1)[-1]}") if r.status == 404 and "/v/" in r.url else None)
        # The operator puts a password on the link first: the page asks for it before it shows anything,
        # a wrong one is refused, and the right one opens the conversation. Everything after this point,
        # the stream and the downloads included, rides on the pass the browser was given.
        made = api("GET", f"/api/sessions/{mine}/live-shares")["links"][0]["id"]
        api("PATCH", f"/api/sessions/{mine}/live-shares/{made}", {"password": "four small words"})
        visit.goto(f"{link}?lang={LANG}")
        lock = visit.locator("[data-unlock]")
        expect(lock).to_be_visible(timeout=15000)
        expect(visit.locator(".visit-bar")).to_have_count(0)
        lock.locator("input").fill("not the password")
        lock.locator("button[type=submit]").click()
        expect(lock.locator("[role=alert]")).to_be_visible(timeout=10000)
        lock.locator("input").fill("four small words")
        lock.locator("button[type=submit]").click()
        expect(visit.locator(".visit-bar")).to_be_visible(timeout=15000)
        expect(visit.locator(".chat-title")).to_have_text(word("Bakery menu", "Меню пекарни"), timeout=15000)
        visit.locator(".visit-name-btn").click()
        visit.locator(".visit-name input").fill("Ann")
        visit.locator(".visit-name button[type=submit]").click()
        expect(visit.locator(".visit-name-btn")).to_contain_text("Ann")

        # 3. A message from the visitor, and the answer streaming in.
        visit.locator(".composer .composer-field").fill(word("Write the menu to a file.", "Запиши меню в файл."))
        visit.locator(".composer .roundbtn.primary").click()
        assert host.provider.started.wait(30), "the scripted model was never asked for the answer"
        partial = visit.locator(".answer").last
        expect(partial).to_contain_text("The menu", timeout=10000)
        early = partial.inner_text()
        assert "coffee two." not in early, f"the answer arrived whole, not streamed: {early!r}"
        expect(visit.locator(".answer").last).to_contain_text("coffee two.", timeout=20000)
        mark = visit.locator(".msg-visitor").last
        expect(mark).to_have_text(word("Guest · Ann", "Гость · Ann"))
        assert host.provider.requests[-1].extra.get("reasoning_effort") == "high", host.provider.requests[-1].extra
        # No commands: the agent's shell is not on its tool list in the visitor's turn.
        offered_tools = {tool.name for tool in host.provider.requests[-1].tools}
        assert "Write" in offered_tools and not offered_tools & {"Exec", "JobOutput", "TerminalRead", "ServiceStart"}, sorted(offered_tools)

        # 3b. The visitor's effort control offers exactly what the link gives the conversation's own model,
        # the pick is kept, shown, and the next turn runs on it; the operator's own effort is not touched.
        # The first turn is let end before the pick. A message sent in a turn's last moment joins that
        # turn, which keeps the effort it began with, so the effort asserted below would depend on which
        # side of the ending the send fell. That such a message is delivered at all, where it was once
        # refused with a 409 the page showed only as a toast, is held by the unit tests of the queue.
        wait_idle(api, mine)
        sends: list[Any] = []
        visit.on("response", lambda r: sends.append(r) if r.request.method == "POST" and r.url.endswith(f"/api/sessions/{mine}/messages") else None)
        visit.locator(".composer button.model-select").click()
        segment = visit.locator(".model-effort-seg")
        expect(segment).to_be_visible(timeout=10000)
        offered = [text.strip() for text in segment.locator("[role=radio]").all_inner_texts()]
        assert offered == [word("Low", "Низкое"), word("High", "Высокое")], offered
        picked: list[Any] = []
        visit.on("response", lambda r: picked.append(r) if r.url.endswith(f"/api/sessions/{mine}/model") else None)
        segment.get_by_role("radio", name=word("Low", "Низкое")).click()
        deadline = time.monotonic() + 10
        while not picked and time.monotonic() < deadline:
            visit.wait_for_timeout(50)
        assert picked and picked[0].status == 200, [r.status for r in picked]
        assert picked[0].json()["share_pick"] == {"preset": "fake", "effort": "low", "account": ""}, picked[0].json()
        visit.keyboard.press("Escape")
        expect(visit.locator(".composer .model-select .model-effort")).to_have_text(word("Low", "Низкое"), timeout=10000)
        shot(visit, "visitor-effort")
        asked_before = len(host.provider.requests)
        host.provider.started.clear()
        visit.locator(".composer .composer-field").fill(word("And the prices?", "А цены?"))
        visit.locator(".composer .roundbtn.primary").click()
        # Waited for with the page's events still read, so a refused send is seen with its answer.
        deadline = time.monotonic() + 30
        while not host.provider.started.is_set() and time.monotonic() < deadline:
            visit.wait_for_timeout(100)
        answered = [(r.status, r.text()[:200] if r.status != 200 else "") for r in sends]
        assert host.provider.started.is_set(), f"the visitor's second turn never reached the model; the sends answered {answered}"
        assert [status for status, _ in answered] == [200], answered
        expect(visit.locator(".answer").last).to_contain_text("coffee two.", timeout=20000)
        assert len(host.provider.requests) > asked_before and host.provider.requests[-1].extra.get("reasoning_effort") == "low", host.provider.requests[-1].extra
        assert api("GET", f"/api/sessions/{mine}").get("reasoning_effort") in (None, "", "high"), "the visitor's pick reached the operator's model"
        wait_idle(api, mine)

        # 3c. The visitor switches to the other model of the set in the real picker: the chip names it, a reload
        # and another browser keep it (the pick is the host's), the operator's page still names the session's
        # own, the next turn runs on it and its answer says so. The helper models the visitor's page reads are
        # the link's, the ones the agent is offered in the visitor's turns, not the session's own.
        chip = visit.locator(".composer .model-select .model-label")
        expect(chip).to_have_text("Fake One")
        visit.locator(".composer button.model-select").click()
        visit.locator(".model-row[data-preset='fake-two']").click()
        expect(chip).to_have_text("Fake Two", timeout=10000)
        visit.locator(".composer button.model-select").click()
        expect(visit.locator(".model-row.on")).to_have_attribute("data-preset", "fake-two")
        # The other model's entry gives any effort; a pick naming only the effort is judged on the model the
        # visitor is on now, not on the session's.
        visit.locator(".model-effort-seg").get_by_role("radio", name=word("Medium", "Среднее")).click()
        expect(visit.locator(".composer .model-select .model-effort")).to_have_text(word("Medium", "Среднее"), timeout=10000)
        visit.keyboard.press("Escape")
        visit.reload()
        expect(visit.locator(".composer .model-select .model-label")).to_have_text("Fake Two", timeout=15000)
        own.reload()
        expect(own.locator(".composer .model-select .model-label")).to_have_text("Fake One", timeout=15000)
        helpers_seen = visit.evaluate(f"() => fetch('/v/{share_token}/api/sessions/{mine}/subagent-models').then(r => r.json())")
        assert helpers_seen["allowed"] == ["fake"] and [o["id"] for o in helpers_seen["options"]] == ["fake"], helpers_seen
        host.provider.started.clear()
        visit.locator(".composer .composer-field").fill(word("And on the other model?", "А на другой модели?"))
        visit.locator(".composer .roundbtn.primary").click()
        assert host.provider.started.wait(30), "the visitor's turn on the other model never reached the model"
        expect(visit.locator(".answer").last).to_contain_text("coffee two.", timeout=20000)
        assert (host.provider.requests[-1].model, host.provider.requests[-1].extra.get("reasoning_effort")) == ("fake-model-2", "medium"), host.provider.requests[-1]
        wait_idle(api, mine)
        answers = [m for m in api("GET", f"/api/sessions/{mine}")["messages"] if m["role"] == "assistant"]
        assert answers[-1]["model"] == "fake-model-2" and answers[-1]["fallback"] is None, answers[-1]
        assert api("GET", f"/api/sessions/{mine}")["model"] == "Fake One", "the visitor's pick reached the operator's model"

        # 4. The right panel: the file the agent wrote, opened from the Files tab.
        visit.get_by_role("button", name=word("Session actions", "Действия с сессией")).click()
        visit.get_by_role("menuitem", name=word("Project files", "Файлы проекта")).click()
        expect(visit.locator(".panel")).to_be_visible()
        expect(visit.locator(".panel").get_by_text("menu.md").first).to_be_visible(timeout=10000)
        shot(visit, "visitor")
        # The same link on a phone: the conversation with its own bar, and the visitor's mark on the message.
        phone = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
        small = phone.new_page()
        small.goto(f"{link}?lang={LANG}")
        # Another browser holds no pass: the phone is asked too.
        small.locator("[data-unlock] input").fill("four small words")
        small.locator("[data-unlock] button[type=submit]").click()
        expect(small.locator(".msg-visitor").last).to_be_visible(timeout=15000)
        expect(small.locator(".answer").last).to_contain_text("coffee two.")
        shot(small, "phone")
        phone.close()

        # 5. With the token in hand: another session, the settings, the secrets, the list. All refused.
        request = playwright.request.new_context(base_url=f"http://localhost:{host.door}")
        assert request.get(f"/v/{share_token}/api/sessions/{mine}").status == 401, "a locked link answered without its password"
        assert request.post(f"/v/{share_token}/api/share/unlock", data={"password": "four small words"}).ok
        v = f"/v/{share_token}"
        assert request.get(f"{v}/api/sessions/{mine}").ok
        for method, path in (("GET", f"/api/sessions/{other}"), ("POST", f"/api/sessions/{other}/messages"), ("GET", "/api/sessions"),
                             ("POST", "/api/sessions"), ("GET", "/api/secrets"), ("PUT", "/api/settings"), ("DELETE", f"/api/sessions/{mine}"),
                             ("GET", f"/api/sessions/{mine}/live-shares"), ("POST", f"/api/sessions/{mine}/share")):
            answer = request.fetch(f"{v}{path}", method=method, data={"text": "hi"})
            assert answer.status == 404, (method, path, answer.status)
        # An effort the link does not give is refused by the door, whichever way it is asked.
        for body in ({"preset": "fake", "thinking": True, "reasoning_effort": "xhigh"}, {"preset": "fake", "thinking": False}, {"preset": "fake", "thinking": True, "reasoning_effort": "medium"}):
            answer = request.post(f"{v}/api/sessions/{mine}/model", data=body)
            assert answer.status == 403 and answer.json()["code"] == "not_allowed", (body, answer.status, answer.text())
        settings = request.get(f"{v}/api/settings").json()
        assert "base_url" not in str(settings) and "127.0.0.1:1" not in str(settings), settings
        # And the operator's own port does not serve the link at all.
        assert playwright.request.new_context(base_url=base).get(f"{v}/api/sessions/{mine}").status == 404
        # The message is the visitor's in the record too, not only on the screen.
        messages = api("GET", f"/api/sessions/{mine}")["messages"]
        assert any(m.get("visitor") == {"name": "Ann"} for m in messages if m["role"] == "user"), "the visitor's message is not marked"

        # The operator's header says the link is live and who used it.
        own.reload()
        chip = own.locator("[data-live-link]")
        # Two: the desktop browser and the phone, each with its own random id.
        expect(chip).to_contain_text(word("2 visitors", "2 гостя"), timeout=20000)
        shot(own, "header")

        # 5b. What the conversation carries — pictures, files, what the agent sent — reaches the visitor too.
        attached_files(browser, host, base, token, api)

        # 5c. What the link holds beyond the models: its notes, its service model, its event stream.
        limits_held(browser, host, base, api)

        # 5d. What it leaves of the conversation's files, and terminals kept to the container.
        files_held(browser, host, base, token, api)

        # 5e. The visitor's account chip, on a link that lets them choose between two of three accounts.
        account_chip(browser, host, api)

        # 6. Revoked: the open page loses the conversation at once.
        listed = api("GET", f"/api/sessions/{mine}/live-shares")
        assert listed["links"][0]["connections"] >= 1, "the visitor's page holds no stream open"
        began = time.monotonic()
        api("DELETE", f"/api/sessions/{mine}/live-shares/{listed['links'][0]['id']}")
        expect(visit.locator(".visit-gone")).to_be_visible(timeout=10000)
        took = time.monotonic() - began
        expect(visit.locator(".composer")).to_have_count(0)
        assert request.get(f"{v}/api/sessions/{mine}").status == 410
        shot(visit, "ended")
        unexpected = [entry for entry in refused if not entry.startswith(("POST api/presence",))]
        print(f"ok: live link end to end ({LANG}); revoked page closed in {took:.1f} s; routes the page asked and was refused: {sorted(set(unexpected)) or 'none'}")
        browser.close()


if __name__ == "__main__":
    main()
