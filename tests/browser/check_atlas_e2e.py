"""Atlas end to end: a real host from this tree, a scripted model, the built app it serves, a real Chromium.

The operator's first evening with the mode, asserted on what the page shows:

- the mode is chosen from the sidebar; a typed drop runs its steps and ends with the page it made; the page
  opens in the wiki, is edited, and the edit is undone;
- a picture and a PDF dropped together, and a link (served by a loopback page behind a public name: the
  fetcher's own guard is left as it is, only the name's answer and the connection are pointed home);
- a drop the compiler is unsure of, and one with a date, answered in their cards; the date's calendar
  option makes an event the Calendar screen shows;
- the same bytes dropped twice make no second page;
- the graph: the new pages and the edge with its why; an edge added by hand; the clusters recomputed;
- the Archivist: a scripted turn calling ``WikiSearch``, ``WikiCreate`` and ``GraphLink``, the tool steps
  named, the answer's wikilink opening the page, a new conversation;
- hygiene: a duplicate merged, the wiki following, the merge undone with its edges and links back;
- a sensitive page: shown in the mode; absent from an ordinary chat's ``AtlasAsk``, refused by name in a
  ``BridgeDelegate`` hand-over, absent from the export without the flag; a live link of an ordinary
  session offers no Atlas tool and cannot reach ``/api/atlas/*``;
- Sources → Telegram against the fake client of the unit tests (put in place of Telethon's in this
  process, as the model is): QR sign-in, one channel allowed, Saved Messages imported with an album and
  a voice note, paused and resumed, the drops and pages arriving, signed out;
- the capture box from an ordinary chat screen; the Quick Drop page;
- Settings → Atlas: the nightly hour and the concurrent drops kept after a reload; the mode switched off
  (gone from the mode menu, the routes 404) and on again;
- a host stopped with a drop compiling and an import running, and both finished by the next host;
- the main path at a phone's width.

    CHROMIUM=... .venv/bin/python tests/browser/check_atlas_e2e.py
    LANG_UI=en ONLY=drops,graph .venv/bin/python tests/browser/check_atlas_e2e.py

``ONLY`` names the parts to run (each part starts from what the ones before it left, so the order is
fixed); ``SHOTS`` names a folder for screenshots. The app must be built (``npm run build``) first.
"""

from __future__ import annotations

import asyncio
import io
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
import wave
import zipfile
import zlib
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from queue import Queue
from typing import Any
from urllib.parse import quote

import httpx
from playwright.sync_api import Page, expect, sync_playwright
from protocore.contracts.llm import LLMResponse, LLMResponseUsage, ProviderDelta, ProviderDeltaKind
from protocore.contracts.types import Message, MessageRole, StopReason, TextBlock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from daedalus.app import Application  # noqa: E402
from daedalus.config import (  # noqa: E402
    AtlasConfig,
    ModelConfig,
    ModelPresetConfig,
    ProviderConfig,
    RuntimeConfig,
    Settings,
)
from daedalus.providers import modelsdev, registry  # noqa: E402
from tests.browser import offline  # noqa: E402
from tests.support import fake_telegram  # noqa: E402
from tests.unit.test_session_runner import ScriptedProvider  # noqa: E402

CHROMIUM = os.environ.get("CHROMIUM") or None
LANG = os.environ.get("LANG_UI", "ru")
SHOTS = Path(os.environ["SHOTS"]) if os.environ.get("SHOTS") else None
ONLY = {p for p in os.environ.get("ONLY", "").split(",") if p}
MARK = re.compile(r"MARK-[A-Za-z0-9-]+")
SLUG_LINE = re.compile(r'"slug": "([^"]+)"')
CLIP_PAGE = """<html><head><title>LLM Wiki pattern</title><meta name="description" content="A wiki the model keeps"></head>
<body><nav>Home | About</nav><article><h1>LLM Wiki pattern</h1><p>Keep the raw sources; let the model write the pages and
link them. Личную вики в Obsidian связывать графом. MARK-link</p></article></body></html>"""


def word(en: str, ru: str) -> str:
    return ru if LANG == "ru" else en


def png(width: int, height: int, colour: tuple[int, int, int]) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    row = b"\x00" + bytes(colour) * width
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(row * height)) + chunk(b"IEND", b"")


def pdf(text: str) -> bytes:
    """A one-page PDF with a real text layer, written by hand so pypdf reads the words back."""
    stream = f"BT /F1 18 Tf 72 720 Td ({text}) Tj ET".encode("latin-1")
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
               b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def wav(seconds: float = 0.5) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(8000)
        out.writeframes(b"\x00\x00" * int(8000 * seconds))
    return buffer.getvalue()


def free_port() -> int:
    while True:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = int(sock.getsockname()[1])
        if not 8100 <= port <= 8119 and port > 1024:
            return port


def _usage() -> ProviderDelta:
    return ProviderDelta(kind=ProviderDeltaKind.usage, usage={"input_tokens": 10, "output_tokens": 5, "cache_read_tokens": 0})


class Model(ScriptedProvider):
    """Every model call the mode makes, scripted.

    The compile answer is chosen by the drop's marker word: ``MARK-unsure`` is a proposal under the
    threshold with a question, ``MARK-date`` names a date, ``MARK-link`` links the new page to the first
    candidate, anything else is one confident page. A turn with the Archivist's tools takes the next step
    of ``archivist``; a turn with ``AtlasAsk`` (an ordinary chat) the next of ``ordinary``; any other
    request (a title, a suggestion) gets a short text and leaves both scripts alone. ``hold`` keeps a
    compile waiting, so a restart lands in the middle of one."""

    def __init__(self) -> None:
        super().__init__([])
        self.archivist: list[dict[str, Any]] = []
        self.ordinary: list[dict[str, Any]] = []
        self.seen: list[Any] = []
        self.hold = threading.Event()
        self.hold.set()
        self.compiling = threading.Event()
        self.compile_prompts: list[str] = []
        self.db: Any = None
        """The host's database, set once it runs: each call is booked in Usage as the real provider books it."""

    def accepts_images(self, model: str) -> bool:
        # The real provider answers from the preset's Images switch; the vision path refuses a provider
        # that cannot say, so the stand-in has to.
        return True

    def compile_answer(self, text: str) -> dict[str, Any]:
        drop = text.split("<drop>", 1)[-1].split("</drop>", 1)[0]
        found = MARK.findall(drop)
        mark = found[-1] if found else "MARK-unnamed"
        first_line = next((line.strip() for line in drop.splitlines() if line.strip() and not line.startswith(("<", "[", "WARNING"))), "Заметка")
        title = re.sub(r"\s*MARK-[A-Za-z0-9-]+", "", first_line)[:80].strip(" .") or "Заметка"
        page = {"ref": "new", "title": f"{title} {mark}", "kind": "thought", "body_md": f"{title}.\n\nМетка: {mark}.", "summary": title,
                "aliases": [], "sensitivity": "normal"}
        answer: dict[str, Any] = {"summary": title, "sensitivity": "normal", "confidence": 0.95, "patch": [], "edges": [], "dates": [],
                                  "conflicts": [], "create": [page], "question": ""}
        if "MARK-unsure" in mark or "[message from tg" in drop or "[message's file from tg" in drop:
            # An imported message is one the scripted compiler would ask about, every time: the import must
            # still end with no question and the pages filed in doubt.
            answer |= {"confidence": 0.5, "question": "Это о работе или о личном?"}
        if "MARK-date" in mark:
            answer["dates"] = [{"page": "new", "date": "2027-01-20", "what": "Проверить визу"}]
        if "MARK-secret" in mark:
            page["sensitivity"] = answer["sensitivity"] = "sensitive"
            page["kind"] = "file"
        candidates = SLUG_LINE.findall(text.split("</drop>", 1)[-1])
        if "MARK-link" in mark and candidates:
            answer["edges"] = [{"from": "new", "to": candidates[0], "relation": "mentions", "why": "Обе страницы о личной вики"}]
        return answer

    async def complete_text(self, request: Any) -> LLMResponse:  # type: ignore[override]
        purpose = getattr(request.observability, "call_purpose", "") if request.observability else ""
        text = "\n".join(b.text for m in request.messages for b in m.content_blocks if isinstance(b, TextBlock))
        if purpose == "atlas.compile":
            self.compile_prompts.append(text)
            self.compiling.set()
            while not self.hold.is_set():
                await asyncio.sleep(0.05)
            reply = json.dumps(self.compile_answer(text), ensure_ascii=False)
        elif "DESCRIPTION" in text or purpose == "atlas.vision":
            reply = "DESCRIPTION: a receipt from a cafe\nTEXT: Капучино 350 ₽ квитанция"
        else:
            reply = "summary"
        usage = LLMResponseUsage(input_tokens=2000, output_tokens=500)
        if purpose.startswith("atlas."):
            # Priced as the fake endpoint's table says ($0.10 per million each way), and booked under the
            # call's own purpose, as the provider books a call of category "atlas".
            cost = (2000 * 0.1 + 500 * 0.1) / 1_000_000
            usage = LLMResponseUsage(input_tokens=2000, output_tokens=500, response_cost_usd=cost)
            if self.db is not None:
                await self.db.execute("INSERT INTO usage_events(at, provider_id, model, purpose, input_tokens, output_tokens, cost_usd, raw)"
                                      " VALUES (?, 'fake', 'fake-model', ?, 2000, 500, ?, '{}')",
                                      (datetime.now(UTC).isoformat(timespec="microseconds"), purpose, cost))
        return LLMResponse(message=Message(role=MessageRole.assistant, content_blocks=[TextBlock(text=reply)]), stop_reason=StopReason.end_turn, usage=usage)

    async def stream_with_tools(self, request: Any) -> AsyncIterator[ProviderDelta]:  # type: ignore[override]
        names = {tool.name for tool in request.tools}
        script = self.archivist if "WikiSearch" in names else self.ordinary if names and "WikiSearch" not in names and self.ordinary else None
        if script is None or not script:
            yield ProviderDelta(kind=ProviderDeltaKind.text, content="Заметка")
            yield _usage()
            yield ProviderDelta(kind=ProviderDeltaKind.finish, finish_reason="stop")
            return
        self.seen.append(request)
        self.script = script
        async for delta in super().stream_with_tools(request):
            yield delta


class Clip(BaseHTTPRequestHandler):
    """The page a dropped link points at, on this machine."""

    def do_GET(self) -> None:  # noqa: N802 - the standard library's name
        body = CLIP_PAGE.encode()
        self.send_response(200)
        self.send_header("content-type", "text/html; charset=utf-8")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_: Any) -> None:
        return None


class HomeTransport(httpx.AsyncBaseTransport):
    """Carries the fetcher's request, already pinned to the public address its guard accepted, to the
    loopback page instead: the guard ran on the name and the address as it would for a real site."""

    def __init__(self, port: int) -> None:
        self.port = port
        self.inner = httpx.AsyncHTTPTransport()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        request.url = request.url.copy_with(scheme="http", host="127.0.0.1", port=self.port)
        request.extensions = {k: v for k, v in request.extensions.items() if k == "timeout"}
        return await self.inner.handle_async_request(request)


PUBLIC = {"wiki.example.org": "93.184.215.14"}


def point_names_home() -> None:
    original = asyncio.BaseEventLoop.getaddrinfo

    async def getaddrinfo(self: Any, host: Any, port: Any, *args: Any, **kwargs: Any) -> Any:
        if host in PUBLIC:
            return [(2, 1, 6, "", (PUBLIC[host], port or 80))]
        return await original(self, host, port, *args, **kwargs)

    asyncio.BaseEventLoop.getaddrinfo = getaddrinfo  # type: ignore[method-assign]


class Host:
    """A whole host in a thread over a state directory that outlives it, so a second host can take it over."""

    def __init__(self, root: Path, model: Model, clip_port: int, telegram: fake_telegram.FakeFactory) -> None:
        self.root = root
        self.model = model
        self.clip_port = clip_port
        self.telegram = telegram
        self.port = free_port()
        self.door = free_port()
        self.ready: Queue[tuple[str, str] | Exception] = Queue(maxsize=1)
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.app: Application | None = None
        self.loop: asyncio.AbstractEventLoop | None = None

    def _run(self) -> None:
        try:
            asyncio.run(self._serve())
        except Exception as exc:  # noqa: BLE001 — handed to the waiting thread
            if self.ready.empty():
                self.ready.put(exc)
            else:
                raise

    def settings(self) -> Settings:
        return Settings(_env_file=None, state_dir=self.root / "state", workspaces_dir=self.root / "workspaces", bot_repo_dir=ROOT,  # type: ignore[call-arg]
                        core_repo_dir=ROOT.parent / "protocore-exp", owner_user_id=1, telegram_bot_token="", native=True,
                        api_port=self.port, services_door_port=self.door, api_host="127.0.0.1", services_public_host="localhost",
                        DAEDALUS_TG_API_ID="123456", DAEDALUS_TG_API_HASH="0123456789abcdef0123456789abcdef")

    async def _serve(self) -> None:
        settings = self.settings()
        if not settings.config_path.exists():
            config = RuntimeConfig(
                seeded=["claude-subscription", "openai-anthropic-keys", "more-provider-endpoints"],
                providers={"fake": ProviderConfig(kind="openai_compat", base_url="http://127.0.0.1:1/v1",
                                                  pricing={"fake-model": {"input": 0.1, "output": 0.1, "cache_hit": 0.1, "input_limit": 128000,
                                                                          "limit_source": "scripted provider contract"}})},
                presets={"fake": ModelPresetConfig(provider="fake", model="fake-model", images=True, context_window=32000, max_output_tokens=2048)},
                model=ModelConfig(preset="fake"),
                atlas=AtlasConfig(compile_preset="fake", vision_preset="fake"),
            )
            config.save(settings.config_path)

        async def no_catalog() -> dict[str, Any]:
            return {}

        modelsdev.fetch_catalog = no_catalog  # type: ignore[assignment]

        def scripted(endpoint: Any, **_: Any) -> Model:
            self.model.endpoint = endpoint  # type: ignore[misc]
            return self.model

        registry.OpenAICompatibleProvider = scripted  # type: ignore[assignment,misc]
        # The Telegram account is built with the unit tests' fake client in place of Telethon's: the same
        # in-process swap as the model's, so no hook in the host is needed for it.
        from daedalus.extensions import api_atlas_telegram

        original = getattr(api_atlas_telegram, "_REAL_ACCOUNT", api_atlas_telegram.TelegramAccount)
        api_atlas_telegram._REAL_ACCOUNT = original  # type: ignore[attr-defined]
        api_atlas_telegram.TelegramAccount = partial(original, client_factory=self.telegram)  # type: ignore[misc]
        point_names_home()
        app = Application(settings)
        self.app = app
        self.loop = asyncio.get_running_loop()
        try:
            await app.start()
            self.model.db = app.db
            service = app.extensions.get("atlas")
            if service is not None:
                service.ingest.extractors.pages.client = httpx.AsyncClient(transport=HomeTransport(self.clip_port), follow_redirects=False)
            self.ready.put((f"http://127.0.0.1:{self.port}", str(app.extensions["api_token"])))
            await asyncio.to_thread(self.stop.wait)
        finally:
            await app.shutdown()

    def call(self, work: Callable[[Application], Any], timeout: float = 30) -> Any:
        """Run a coroutine made from the running application on the host's own loop."""
        assert self.loop is not None and self.app is not None
        return asyncio.run_coroutine_threadsafe(work(self.app), self.loop).result(timeout)

    def __enter__(self) -> tuple[str, str]:
        self.thread.start()
        reply = self.ready.get(timeout=120)
        if isinstance(reply, Exception):
            raise reply
        base, token = reply
        for _ in range(200):
            try:
                with urllib.request.urlopen(f"{base}/api/health", timeout=1):
                    break
            except OSError:
                time.sleep(0.05)
        self.api = httpx.Client(base_url=base, headers={"x-daedalus-token": token}, timeout=30)
        self.base, self.token = base, token
        return base, token

    def __exit__(self, *_: object) -> None:
        self.api.close()
        self.stop.set()
        self.thread.join(timeout=90)
        assert not self.thread.is_alive(), "the host did not shut down"


def ok(response: httpx.Response, status: int = 200) -> Any:
    assert response.status_code == status, f"{response.request.method} {response.request.url}: {response.status_code} {response.text[:400]}"
    return response.json() if "json" in response.headers.get("content-type", "") else response


def shot(page: Page, name: str) -> None:
    if SHOTS:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(SHOTS / f"e2e-{name}-{LANG}.png"))


def open_app(page: Page, host: Host, path: str) -> None:
    page.goto(f"{host.base}/app{path}{'&' if '?' in path else '?'}token={host.token}&lang={LANG}")


CURRENT: list[Host] = []
"""The host the parts run against, for a failure message that reads the drop's own error."""


def drop_card(page: Page, words: str) -> Any:
    return page.locator(".atlas-drop", has_text=words).first


def settled_card(page: Page, words: str, status: str = "done", timeout: float = 60000) -> Any:
    card = drop_card(page, words)
    try:
        expect(card).to_have_attribute("data-status", status, timeout=timeout)
    except AssertionError:
        drop = card.get_attribute("data-drop")
        raise AssertionError(f"drop {words!r} is {card.get_attribute('data-status')}: {CURRENT[0].api.get(f'/api/atlas/drops/{drop}').text[:1500]}") from None
    return card


def send_drop(page: Page, text: str, files: list[dict[str, Any]] | None = None) -> None:
    if files:
        page.locator(".atlas-composer input[type=file]").set_input_files(files)
    page.locator(".atlas-composer-field").fill(text)
    page.locator("[data-action='drop-send']").click()


def part_drops(page: Page, host: Host) -> None:
    """Into the mode from the sidebar; a typed drop to its page; the page edited and the edit undone."""
    open_app(page, host, "/agents")
    page.wait_for_selector("nav.sidebar .sb-mode")
    page.locator("nav.sidebar .sidebar-head .sb-mode").click()
    page.locator(".menu [role=menuitem], .menu-sheet [role=menuitem]").nth(2).click()
    page.wait_for_selector(".atlas-composer-field")
    send_drop(page, "Вести личную вики в Obsidian и связывать заметки графом MARK-first")
    card = settled_card(page, "MARK-first")
    steps = card.locator(".atlas-step").all_inner_texts()
    assert len(steps) >= 3, f"the card named too few steps: {steps}"
    made = card.locator(".atlas-made").first
    expect(made).to_contain_text("MARK-first")
    shot(page, "drop-done")
    made.click()
    page.wait_for_selector(".atlas-article")
    expect(page.locator(".atlas-article")).to_contain_text("Метка: MARK-first")
    page.locator("[data-action='page-edit']").click()
    editor = page.locator(".atlas-editor textarea, textarea.atlas-editor").first
    editor.fill(editor.input_value() + "\n\nДописано в приложении.")
    page.locator("[data-action='page-save']").click()
    expect(page.locator(".atlas-article .atlas-md")).to_contain_text("Дописано в приложении", timeout=15000)
    page.locator(".atlas-side-tabs button").nth(2).click()
    page.wait_for_selector(".atlas-rev")
    page.locator(".atlas-rev-toggle").first.click()
    expect(page.locator(".atlas-rev .atlas-diff").first).to_contain_text("Дописано в приложении")
    page.locator(".atlas-rev [data-action='rev-undo']").first.click()
    confirm = page.locator("[role=alertdialog] .btn.danger, .confirm .btn.danger, [role=dialog] .btn.primary")
    if confirm.count():
        confirm.first.click()
    expect(page.locator(".atlas-article .atlas-md")).not_to_contain_text("Дописано в приложении", timeout=15000)


def part_files(page: Page, host: Host) -> None:
    """A picture and a PDF in one drop, then a link: each read by what it is and ending on its page."""
    open_app(page, host, "/atlas")
    page.wait_for_selector(".atlas-composer-field")
    send_drop(page, "Чек и договор MARK-files", [
        {"name": "чек.png", "mimeType": "image/png", "buffer": png(640, 400, (200, 60, 60))},
        {"name": "dogovor.pdf", "mimeType": "application/pdf", "buffer": pdf("Contract of lease for the flat on Myasnitskaya")},
    ])
    card = settled_card(page, "MARK-files")
    page.wait_for_function("() => [...document.querySelectorAll('.atlas-drop .atlas-thumb img')].some(i => i.complete && i.naturalWidth > 0)")
    assert card.locator(".atlas-file, .atlas-thumb").count() >= 2, "the card does not show both files"
    prompt = next(p for p in reversed(host.model.compile_prompts) if "MARK-files" in p)
    assert "Капучино" in prompt and "Myasnitskaya" in prompt, prompt[:3000] or "the compiler did not read both the picture and the PDF"
    send_drop(page, "https://wiki.example.org/llm-wiki")
    card = settled_card(page, "wiki.example.org")
    expect(card.locator(".atlas-made").first).to_contain_text("MARK-link")
    card.locator(".atlas-made").first.click()
    page.wait_for_selector(".atlas-article")
    expect(page.locator(".atlas-article")).to_contain_text("MARK-link")


def part_kept(page: Page, host: Host) -> None:
    """A voice note with nothing set up to hear it: kept as a page with its reason, played, downloaded, read
    again; the export downloads as a ZIP."""
    open_app(page, host, "/atlas")
    page.wait_for_selector(".atlas-composer-field")
    page.locator(".atlas-composer input[type=file]").set_input_files([{"name": "voice-e2e.wav", "mimeType": "audio/wav", "buffer": wav(1.0)}])
    page.locator("[data-action='drop-send']").click()
    card = page.locator(".atlas-drop:has(.atlas-unread[data-unread='no_transcriber'])").first
    expect(card).to_have_attribute("data-status", "done", timeout=60000)
    expect(card.locator(".atlas-unread")).to_contain_text(word("No speech recognition is set up", "Распознавание речи не настроено"))
    card.locator(".atlas-audio-play").first.click()
    page.wait_for_function("() => { const a = document.querySelector('.atlas-drop .atlas-audio audio'); return a && a.readyState >= 2 }", timeout=15000)
    drop = ok(host.api.get(f"/api/atlas/drops/{card.get_attribute('data-drop')}"))
    raw = drop["raws"][0]
    got = host.api.get(raw["url"], params={"download": 1})
    assert got.status_code == 200 and got.headers["content-type"].startswith("audio/") and len(got.content) == raw["size"], (got.status_code, got.headers)
    ranged = host.api.get(raw["url"], headers={"range": "bytes=0-99"})
    assert ranged.status_code == 206 and len(ranged.content) == 100, ranged.status_code
    card.locator(".atlas-made").first.click()
    page.wait_for_selector(".atlas-article")
    expect(page.locator(".atlas-article .atlas-unread[data-unread='no_transcriber']")).to_be_visible()
    shot(page, "kept-page")
    page.locator("[data-action='page-read-again']").click()
    end = time.monotonic() + 20
    seen = set()
    while time.monotonic() < end:
        state = ok(host.api.get(f"/api/atlas/drops/{drop['id']}"))
        seen.add(state["trace"][-1]["step"])
        if "retry" in [t["step"] for t in state["trace"]] and state["step"] == "kept":
            break
        time.sleep(0.2)
    assert state["step"] == "kept" and state["unread"]["slug"] == drop["unread"]["slug"], state
    export = host.api.get("/api/atlas/export")
    assert export.status_code == 200 and "zip" in export.headers["content-type"] and export.content[:2] == b"PK", export.headers


def part_clarify(page: Page, host: Host) -> None:
    """An unsure drop is filed with its doubt and asks nothing; a drop with a future date is filed at once and
    asks only whether the date goes to the calendar, which it then does."""
    open_app(page, host, "/atlas")
    page.wait_for_selector(".atlas-composer-field")
    send_drop(page, "Созвон с Kenji про проект MARK-unsure")
    card = settled_card(page, "MARK-unsure", "done")
    assert card.locator(".atlas-clarify").count() == 0, "an unsure drop asked a question"
    unsure = page_by_title(host, "MARK-unsure")
    full = ok(host.api.get(f"/api/atlas/nodes/{quote(unsure['slug'])}"))["node"]
    assert full["frontmatter"]["settled"] is False and full["frontmatter"]["doubt"]["question"], full["frontmatter"]
    send_drop(page, "Проверить визу до 20 января MARK-date")
    card = settled_card(page, "MARK-date", "needs_clarification")
    assert card.locator(".atlas-made").count() >= 1, "the dated drop's page is written before the question"
    assert sorted(card.locator(".atlas-clarify [data-option]").evaluate_all("els => els.map(e => e.dataset.option)")) == ["calendar", "wiki"]
    card.locator(".atlas-clarify [data-option='calendar']").click()
    settled_card(page, "MARK-date")
    slug = card.locator(".atlas-made").first.get_attribute("data-slug")
    assert slug, "the dated drop made no page"
    end = time.monotonic() + 20
    while time.monotonic() < end:
        reminders = host.call(lambda app: app.extensions["atlas"].store.list_reminders(node_slug=slug))
        if reminders and reminders[0]["calendar_event_id"]:
            break
        time.sleep(0.3)
    else:
        raise AssertionError(f"the calendar option made no event: {reminders}")
    open_app(page, host, f"/calendar?event={reminders[0]['calendar_event_id']}")
    view = page.locator(".cal-view-desc").first
    expect(view).to_contain_text("MARK-date", timeout=20000)
    shot(page, "calendar-event")
    view.locator("a[href*='/app/atlas/wiki/']").click()
    try:
        page.wait_for_selector(".atlas-article", timeout=15000)
    except Exception:
        print("URL after the click:", page.url, page.locator("main, .main").first.inner_text()[:600])
        raise
    expect(page.locator(".atlas-article")).to_contain_text("MARK-date")


def part_twice(page: Page, host: Host) -> None:
    """The same bytes dropped twice make one raw item and no second page."""
    picture = png(300, 200, (20, 120, 200))
    open_app(page, host, "/atlas")
    page.wait_for_selector(".atlas-composer-field")
    before = ok(host.api.get("/api/atlas/nodes"))["total"]
    send_drop(page, "Синяя картинка MARK-twice", [{"name": "blue.png", "mimeType": "image/png", "buffer": picture}])
    settled_card(page, "MARK-twice")
    send_drop(page, "Синяя картинка ещё раз MARK-again", [{"name": "blue-copy.png", "mimeType": "image/png", "buffer": picture}])
    settled_card(page, "MARK-again")
    after = ok(host.api.get("/api/atlas/nodes"))["total"]
    assert after == before + 1, f"the same bytes made {after - before} pages"


def page_by_title(host: Host, words: str) -> dict[str, Any]:
    items = ok(host.api.get("/api/atlas/nodes", params={"limit": 200}))["items"]
    found = [n for n in items if words in n["title"]]
    assert found, f"no page titled with {words!r} among {[n['title'] for n in items]}"
    return found[0]


def part_graph(page: Page, host: Host) -> None:
    """The pages and their edges with the why; an edge added by hand; the clusters recomputed."""
    total = ok(host.api.get("/api/atlas/graph"))["total_nodes"]
    linked = page_by_title(host, "MARK-link")
    detail = ok(host.api.get(f"/api/atlas/nodes/{linked['slug']}"))
    assert detail["outgoing"], f"the link's page has no edge: {[p for p in host.model.compile_prompts if 'MARK-link' in p][-1].split('<drop>')[-1]}"
    open_app(page, host, "/atlas/graph")
    page.wait_for_selector(f".atlas-graph-canvas canvas[data-nodes='{total}']", timeout=20000)
    page.locator(".atlas-graph-search input").fill(linked["title"])
    page.locator(".atlas-graph-search input").press("Enter")
    page.wait_for_selector(".atlas-graph-insp [data-inspect='node']")
    edge = page.locator(".atlas-insp-edge").first
    expect(edge).to_be_visible()
    edge.click()
    expect(page.locator("[data-inspect='edge'] .atlas-insp-whyfull")).to_contain_text("Обе страницы о личной вики")
    shot(page, "graph-edge")
    edges = ok(host.api.get("/api/atlas/graph"))["total_edges"]
    page.locator("[data-action='edge-new']").click()
    form = page.locator("[data-form='add-edge']")
    form.locator("input").nth(0).fill("Созвон с Kenji")
    form.locator(".atlas-picker-option").first.click()
    form.locator("input").nth(0).fill("Проверить визу")
    form.locator(".atlas-picker-option").first.click()
    form.locator("textarea").fill("Созвон был о той же поездке")
    form.locator("[data-action='edge-save']").click()
    page.wait_for_selector("[data-inspect='edge']")
    expect(page.locator("[data-inspect='edge'] .atlas-insp-whyfull")).to_contain_text("той же поездке")
    assert ok(host.api.get("/api/atlas/graph"))["total_edges"] == edges + 1
    page.locator("[data-action='recompute']").first.click()
    end = time.monotonic() + 20
    while time.monotonic() < end and not ok(host.api.get("/api/atlas/clusters"))["items"]:
        time.sleep(0.3)
    clusters = ok(host.api.get("/api/atlas/clusters"))["items"]
    assert clusters, "recomputing made no clusters"
    # The mode's column lists the clusters the recompute made.
    open_app(page, host, "/atlas/graph")
    page.wait_for_selector(".atlas-graph-canvas canvas")
    expect(page.locator(".atlas-cluster-row").first).to_be_visible(timeout=15000)


def part_archivist(page: Page, host: Host) -> None:
    """A scripted turn of the Archivist: search, a page made, a link drawn; the steps named; the link opens the page."""
    target = page_by_title(host, "MARK-first")
    host.model.archivist[:] = [
        {"tool": "WikiSearch", "args": {"query": "личная вики"}},
        {"tool": "WikiCreate", "args": {"title": "Архив переписки с Kenji", "kind": "project", "body": "Что обсуждали с Kenji.", "summary": "Переписка с Kenji", "confidence": 0.9}},
        {"tool": "GraphLink", "args": {"from_slug": "архив-переписки-с-kenji", "to_slug": target["slug"], "relation": "part_of",
                                       "why": "Переписка ведётся в той же вики", "confidence": 0.9}},
        {"tool": "SuggestNext", "args": {"actions": [{"kind": "calendar", "title": "Созвон с Kenji", "date": "2027-02-03", "page": "архив-переписки-с-kenji"}]}},
        {"text": "Готово: завёл страницу [[Архив переписки с Kenji]] и связал её с [[" + target["slug"] + "]]."},
    ]
    open_app(page, host, "/atlas/chat")
    field = page.locator(".atlas-chat .composer .composer-field")
    field.wait_for()
    field.fill("Заведи страницу для переписки с Kenji")
    field.press("Enter")
    main = page.locator(".atlas-chat-main")
    expect(main).to_contain_text("Готово: завёл страницу", timeout=40000)
    folded = main.get_by_text(re.compile(r"\d+ (шаг|шага|шагов|step|steps)")).first
    if folded.count():
        folded.click()
    for name in ("WikiSearch", "WikiCreate", "GraphLink"):
        expect(main).to_contain_text(name)
    # The button under the answer is the one the Archivist offered, with its date, and pressing it books the event.
    offered = page.locator("[data-action='suggest-calendar']")
    expect(offered).to_contain_text("2027", timeout=20000)
    assert page.locator("[data-action='suggest-task'], [data-action='suggest-page']").count() == 0
    offered.click()
    page.wait_for_selector("[data-action='suggest-calendar'][data-done]", timeout=15000)
    booked = host.call(lambda app: app.db.fetchone("SELECT COUNT(*) AS n FROM calendar_events WHERE title = ?", ("Созвон с Kenji",)))
    assert booked["n"] == 1, "pressing the offered button made no event"
    # Outside the mode the Archivist's conversation is nowhere: not in the sidebar, not in the palette, while an
    # ordinary chat made beside it is in both (so the selectors are known to find a chat when there is one).
    archivist = ok(host.api.get("/api/atlas/chat"))
    title = ok(host.api.get(f"/api/sessions/{archivist['session_id']}"))["title"]
    control = ok(host.api.post("/api/sessions", json={"title": f"{title} обычный чат"}))
    control_id = (control.get("session") or control)["id"]
    listed = {s["id"] for s in ok(host.api.get("/api/sessions"))["sessions"]}
    assert archivist["session_id"] not in listed and control_id in listed, "the host lists the Archivist"
    open_app(page, host, "/agents")
    page.wait_for_selector(f"nav.sidebar [data-session='{control_id}']")
    expect(page.locator(f"nav.sidebar [data-session='{archivist['session_id']}']")).to_have_count(0)
    page.keyboard.press("Control+k")
    page.wait_for_selector(".palette-sheet .combo-input")
    page.locator(".palette-sheet .combo-input").fill(title)
    expect(page.locator(".palette-row", has_text="обычный чат").first).to_be_visible(timeout=5000)
    # A chat's row starts with its title; the mode's own "Atlas: Archivist" entry is navigation, not the chat.
    leaked = [r for r in page.locator(".palette-row").all_inner_texts() if r.split("\n", 1)[0].strip() == title]
    assert not leaked, f"the palette offers the Archivist's conversation: {leaked}"
    page.keyboard.press("Escape")
    open_app(page, host, "/atlas/chat")
    expect(page.locator(".atlas-chat-main")).to_contain_text("Готово: завёл страницу", timeout=20000)
    main = page.locator(".atlas-chat-main")
    made = page_by_title(host, "Архив переписки с Kenji")
    assert any(target["slug"] in (e.get("to"), e.get("to_slug")) for e in ok(host.api.get(f"/api/atlas/nodes/{made['slug']}"))["outgoing"]), "GraphLink drew no edge"
    shot(page, "archivist")
    main.locator("a[href*='/app/atlas/wiki/']", has_text="Архив переписки с Kenji").first.click()
    page.wait_for_selector(".atlas-article")
    expect(page.locator(".atlas-article")).to_contain_text("Что обсуждали с Kenji")
    open_app(page, host, "/atlas/chat")
    page.locator("[data-action='chat-new']").first.click()
    page.wait_for_selector(".atlas-chat-empty [data-example]")


def tool_results(request: Any) -> str:
    """Everything the tools answered in a request's history, as one text (not what the model asked)."""
    return "\n".join(str(getattr(b, "content", "")) for m in request.messages for b in m.content_blocks if type(b).__name__ == "ToolResultBlock")


def part_hygiene(page: Page, host: Host) -> None:
    """A duplicate merged from the hygiene screen, the wiki following, and the merge undone with its links."""
    open_app(page, host, "/atlas")
    page.wait_for_selector(".atlas-composer-field")
    send_drop(page, "Поездка в Токио весной вместе с Kenji MARK-dupa")
    settled_card(page, "MARK-dupa")
    send_drop(page, "Поездка в Токио весной вместе с Kenji MARK-dupb")
    settled_card(page, "MARK-dupb")
    first, second = page_by_title(host, "MARK-dupa"), page_by_title(host, "MARK-dupb")
    other = page_by_title(host, "MARK-first")
    citing = ok(host.api.post("/api/atlas/nodes", json={"title": "План на весну", "body_md": f"Главное: [[{second['slug']}]]."}), 201)
    citing_slug = (citing.get("node") or citing)["slug"]
    ok(host.api.post("/api/atlas/edges", json={"from_slug": second["slug"], "to_slug": other["slug"], "relation": "mentions",
                                                "why": "В поездке вести вики"}), 201)
    open_app(page, host, "/atlas/lint")
    page.locator("[data-action='lint-run']").click()
    page.locator(".atlas-lint-tabs [data-tab='duplicate']").click()
    card = page.locator(".atlas-lint-card[data-kind='duplicate']", has_text="MARK-dupb").first
    expect(card).to_be_visible(timeout=20000)
    card.locator("[data-preview='merge'] li").first.wait_for()
    shot(page, "hygiene-duplicate")
    card.locator("[data-action='merge']").click()
    end = time.monotonic() + 15
    while time.monotonic() < end and host.api.get(f"/api/atlas/nodes/{second['slug']}").status_code != 404 and host.api.get(f"/api/atlas/nodes/{first['slug']}").status_code != 404:
        time.sleep(0.2)
    gone, kept = (second, first) if host.api.get(f"/api/atlas/nodes/{second['slug']}").status_code == 404 else (first, second)
    assert host.api.get(f"/api/atlas/nodes/{gone['slug']}").status_code == 404, "the merge left both pages"
    open_app(page, host, f"/atlas/wiki/{kept['slug']}")
    expect(page.locator(".atlas-article")).to_contain_text(gone["title"].split(" MARK")[0])
    expect(page.locator(f".atlas-tree-row[data-slug='{gone['slug']}']")).to_have_count(0)
    plan = ok(host.api.get(f"/api/atlas/nodes/{citing_slug}"))["node"]["body_md"]
    if gone is second:
        assert f"[[{kept['slug']}]]" in plan, plan
    # Undone from the kept page's history: the merged page, its edge and the link to it come back.
    page.locator(".atlas-side-tabs button").nth(2).click()
    page.wait_for_selector(".atlas-rev")
    page.locator(".atlas-rev-toggle").first.click()
    page.locator(".atlas-rev [data-action='rev-undo']").first.click()
    confirm = page.locator("[role=alertdialog] .btn.danger, .confirm .btn.danger")
    if confirm.count():
        confirm.first.click()
    end = time.monotonic() + 15
    while time.monotonic() < end and host.api.get(f"/api/atlas/nodes/{gone['slug']}").status_code == 404:
        time.sleep(0.2)
    back = ok(host.api.get(f"/api/atlas/nodes/{gone['slug']}"))
    if gone is second:
        assert any(other["slug"] in (e.get("to"), e.get("to_slug")) for e in back["outgoing"]), back["outgoing"]
        assert f"[[{second['slug']}]]" in ok(host.api.get(f"/api/atlas/nodes/{citing_slug}"))["node"]["body_md"]
    open_app(page, host, f"/atlas/wiki/{gone['slug']}")
    expect(page.locator(".atlas-article")).to_contain_text("Метка:")
    # Keep both and archive, decided on the hygiene screen's cards and seen on the pages themselves.
    first_slug, second_slug = first["slug"], second["slug"]
    issue = host.call(lambda app: app.extensions["atlas"].store.create_lint_issue(
        kind="conflict", primary_slug=first_slug, secondary_slug=second_slug, payload={"source": "compiler", "existing": "весной", "incoming": "осенью"}))
    stale = host.call(lambda app: app.extensions["atlas"].store.create_lint_issue(kind="stale", primary_slug=citing_slug, payload={"reason": "old"}))
    open_app(page, host, "/atlas/lint")
    page.locator(".atlas-lint-tabs [data-tab='conflict']").click()
    page.locator(f".atlas-lint-card[data-issue='{issue['id']}'] [data-action='keep-both']").first.click()
    end = time.monotonic() + 15
    while time.monotonic() < end and "Disputed" not in ok(host.api.get(f"/api/atlas/nodes/{first_slug}"))["node"]["body_md"]:
        time.sleep(0.2)
    for here, there in ((first_slug, second_slug), (second_slug, first_slug)):
        open_app(page, host, f"/atlas/wiki/{here}")
        article = page.locator(".atlas-article .atlas-md")
        expect(article).to_contain_text("Disputed", timeout=15000)
        expect(article.locator(f"a[href*='{quote(there)}']").first).to_be_visible()
    open_app(page, host, "/atlas/lint")
    page.locator(".atlas-lint-tabs [data-tab='stale']").click()
    page.locator(f".atlas-lint-card[data-issue='{stale['id']}'] [data-action='archive']").first.click()
    end = time.monotonic() + 15
    while time.monotonic() < end and not ok(host.api.get(f"/api/atlas/nodes/{citing_slug}"))["node"]["frontmatter"].get("archived"):
        time.sleep(0.2)
    open_app(page, host, f"/atlas/wiki/{citing_slug}")
    expect(page.locator(".atlas-article [data-archived]")).to_contain_text(word("archived", "в архиве"))
    assert citing_slug not in {n["slug"] for n in ok(host.api.get("/api/atlas/nodes", params={"limit": 1000}))["items"]}
    assert citing_slug not in {n["slug"] for n in ok(host.api.get("/api/atlas/graph"))["nodes"]}
    open_app(page, host, "/atlas/wiki")
    page.wait_for_selector(".atlas-tree-row")
    expect(page.locator(f".atlas-tree-row[data-slug='{citing_slug}']")).to_have_count(0)
    page.locator("[data-action='wiki-archived']").click()
    page.locator(f".atlas-tree-row[data-slug='{citing_slug}']").first.click()
    page.wait_for_selector(".atlas-article [data-archived]")
    page.locator("[data-action='page-restore']").click()
    expect(page.locator(".atlas-article [data-archived]")).to_have_count(0, timeout=15000)
    assert citing_slug in {n["slug"] for n in ok(host.api.get("/api/atlas/nodes", params={"limit": 1000}))["items"]}


def part_sensitive(page: Page, host: Host) -> None:
    """A sensitive page: in the mode it is there; outside the mode nothing names it."""
    open_app(page, host, "/atlas")
    page.wait_for_selector(".atlas-composer-field")
    send_drop(page, "Скан паспорта, серия 4510 номер 778899 MARK-secret")
    card = settled_card(page, "MARK-secret")
    slug = card.locator(".atlas-made").first.get_attribute("data-slug")
    assert slug
    card.locator(".atlas-made").first.click()
    expect(page.locator(".atlas-article")).to_contain_text("MARK-secret")
    # An ordinary chat asks the wiki: the page is not among what it gets.
    ordinary = ok(host.api.post("/api/sessions", json={"title": "Обычный чат"}))["id"]
    host.model.ordinary[:] = [{"tool": "AtlasAsk", "args": {"query": "паспорт серия номер"}}, {"tool": "AtlasAsk", "args": {"slug": slug}},
                              {"text": "В вики ничего нет."}]
    asked_before = len(host.model.seen)
    open_app(page, host, f"/agents/{ordinary}")
    field = page.locator(".composer .composer-field").first
    field.fill("Что в вики про паспорт?")
    field.press("Enter")
    try:
        expect(page.get_by_text("В вики ничего нет.").first).to_be_visible(timeout=40000)
    except AssertionError:
        last = host.model.seen[-1] if len(host.model.seen) > asked_before else None
        print("DEBUG seen", len(host.model.seen) - asked_before, host.model.ordinary, last and sorted(t.name for t in last.tools)[:80], last and repr(last.messages)[-1500:])
        raise
    answers = tool_results(host.model.seen[-1])
    assert len(host.model.seen) - asked_before >= 3, "the ordinary chat did not make its turns"
    # The second call named the page by its slug, which the model was handed here; the answer must not
    # say more than that no such page may be read.
    assert "778899" not in answers.replace(slug, "") and "MARK-secret" not in answers.replace(slug, "") and "Скан паспорта" not in answers, answers[-2000:]
    # The Archivist hands work over to an agent: the sensitive page is refused by name, its text never sent.
    host.model.archivist[:] = [
        {"tool": "BridgeDelegate", "args": {"action": "agent", "title": "Продлить паспорт", "brief": "Узнай сроки", "context_slugs": [slug]}},
        {"text": "Не могу передать эту страницу."},
    ]
    open_app(page, host, "/atlas/chat")
    field = page.locator(".atlas-chat .composer .composer-field")
    field.fill("Передай агенту продление паспорта")
    field.press("Enter")
    expect(page.locator(".atlas-chat-main")).to_contain_text("Не могу передать", timeout=40000)
    handed = tool_results(host.model.seen[-1])
    assert "sensitive" in handed and slug in handed, handed[-1500:]
    for session in ok(host.api.get("/api/sessions"))["items" if "items" in host.api.get("/api/sessions").json() else "sessions"]:
        if session.get("title") == "Продлить паспорт":
            raise AssertionError("a hand-over with a sensitive page made an agent")
    # The export leaves the page out unless the flag asks for it.
    with zipfile.ZipFile(io.BytesIO(host.api.get("/api/atlas/export").content)) as archive:
        plain = "\n".join(archive.read(n).decode("utf-8", "replace") for n in archive.namelist() if n.endswith(".md"))
    with zipfile.ZipFile(io.BytesIO(host.api.get("/api/atlas/export", params={"include_sensitive": 1}).content)) as archive:
        full = "\n".join(archive.read(n).decode("utf-8", "replace") for n in archive.namelist() if n.endswith(".md"))
    assert "778899" not in plain and "MARK-secret" not in plain, "the export without the flag carries the sensitive page"
    assert "778899" in full, "the export with the flag lost the sensitive page"
    # A live link of the ordinary chat: no Atlas tool on it, and the door does not reach Atlas's routes.
    ok(host.api.post(f"/api/sessions/{ordinary}/live-shares", json={}))
    link = ok(host.api.get(f"/api/sessions/{ordinary}/live-shares"))["links"][0]
    token = link.get("token") or link["url"].rstrip("/").split("/v/")[1]
    options = ok(host.api.get(f"/api/sessions/{ordinary}/live-shares/options"))
    withheld = json.dumps(options.get("withheld"), ensure_ascii=False)
    assert "personal wiki" in withheld, f"the share dialog does not say the wiki is withheld: {withheld[:800]}"
    # The Archivist's own conversation is never shared: its history holds what it read.
    archivist = ok(host.api.get("/api/atlas/chat"))
    archivist_id = archivist.get("session_id") or archivist.get("id") or archivist["session"]["id"]
    refused = host.api.post(f"/api/sessions/{archivist_id}/live-shares", json={})
    assert refused.status_code == 403, f"the Archivist's conversation could be shared: {refused.status_code} {refused.text[:200]}"
    door = httpx.Client(base_url=f"http://localhost:{host.door}", timeout=10)
    for path in ("/api/atlas/status", "/api/atlas/nodes", f"/api/atlas/nodes/{slug}", "/api/atlas/chat", "/api/atlas/export"):
        answer = door.get(f"/v/{token}{path}")
        assert answer.status_code in (401, 403, 404), f"the live link reached {path}: {answer.status_code}"
        assert "778899" not in answer.text
    door.close()


def prepare_telegram(client: Any) -> None:
    """The unit tests' account, made a first evening's size: the QR is scanned at once, Saved Messages are
    their first 160 (two albums, voice notes, a PDF, a forwarded injection), each download takes a
    moment so an import can be paused and cut off by a restart while it runs."""
    client.qr_outcomes.append("ok")
    login = client.qr_login

    async def scanned_later() -> Any:
        # Scanned after a moment, not at once: long enough for the page to draw the code, which the check
        # then asserts is a picture the browser decoded (a namespace-less SVG once drew as a broken image).
        qr = await login()
        wait = qr.wait

        async def later(timeout: float | None = None) -> Any:
            await asyncio.sleep(3)
            return await wait(timeout)

        qr.wait = later
        return qr

    client.qr_login = scanned_later
    client.chats[fake_telegram.ME_ID] = client.chats[fake_telegram.ME_ID][:160]
    read = client.iter_messages

    async def slow(*args: Any, **kwargs: Any) -> AsyncIterator[Any]:
        async for message in read(*args, **kwargs):
            await asyncio.sleep(0.08)
            yield message

    client.iter_messages = slow


def telegram_drops(host: Host) -> list[dict[str, Any]]:
    """The drops an import made (their first step names the Telegram origin), as the app reads them."""
    rows = host.call(lambda app: app.extensions["atlas"].store.list_drops(limit=1000))
    ids = [r["id"] for r in rows if r["trace"] and isinstance(r["trace"][0], dict) and r["trace"][0].get("untrusted") == "tg"]
    return [ok(host.api.get(f"/api/atlas/drops/{drop_id}")) for drop_id in ids]


def part_telegram(page: Page, host: Host) -> None:
    """Sources → Telegram: QR sign-in, a channel allowed, Saved Messages imported (paused, resumed), the drops in, signed out."""
    host.telegram.prepare = prepare_telegram
    open_app(page, host, "/atlas/sources")
    page.locator("[data-action='tg-qr']").click()
    qr = page.locator(".atlas-tg-qrbox img")
    qr.wait_for(timeout=15000)
    page.wait_for_function("() => { const i = document.querySelector('.atlas-tg-qrbox img'); return i && i.complete }", timeout=10000)
    assert qr.evaluate("i => i.naturalWidth") > 0, "the sign-in QR did not draw as a picture"
    try:
        page.wait_for_selector(".atlas-tg-account", timeout=20000)
    except Exception:
        print("DEBUG", host.api.get("/api/atlas/telegram/auth/state").text[:600], host.api.get("/api/atlas/telegram/status").text[:600])
        raise
    # Saved Messages are the account's own chat: the host names it by the account's id.
    page.wait_for_selector(f".atlas-tg-chat[data-chat='{fake_telegram.ME_ID}'].on")
    channel = page.locator(".atlas-tg-chat", has_text="ML notes").first
    channel.locator("[role='switch']").click()
    expect(page.locator(".atlas-tg-chat.on", has_text="ML notes")).to_have_count(1)
    shot(page, "telegram")
    # The import says before it starts which model compiles it and what that will cost, from the host's count.
    estimate = ok(host.api.get("/api/atlas/telegram/import/estimate"))
    assert estimate["messages"] == 160 and estimate["compiler"]["preset"] == "fake" and not estimate["confirm"], estimate
    expect(page.locator(".atlas-tg-estimate")).to_contain_text("fake")
    page.locator("[data-action='tg-import']").click()
    page.wait_for_selector(".atlas-tg-job[data-status='running']", timeout=15000)
    page.locator("[data-action='tg-pause']").click()
    page.wait_for_selector(".atlas-tg-job[data-status='paused']", timeout=15000)
    page.locator("[data-action='tg-resume']").click()
    page.wait_for_selector(".atlas-tg-job[data-status='running']", timeout=15000)
    page.wait_for_selector(".atlas-tg-job[data-status='done']", timeout=120000)
    end = time.monotonic() + 120
    while time.monotonic() < end:
        drops = telegram_drops(host)
        if len(drops) >= 100 and all(d["status"] in ("done", "failed", "needs_clarification") for d in drops):
            break
        time.sleep(1)
    drops = telegram_drops(host)
    assert len(drops) >= 100, f"only {len(drops)} drops came from 160 messages"
    album = [d for d in drops if sum(1 for r in d["raws"] if r.get("mime", "").startswith("image/")) >= 3]
    voice = [d for d in drops if any(r.get("mime", "").startswith("audio/") for r in d["raws"])]
    assert album, "no album arrived as one drop of its pictures"
    assert voice, "no voice note arrived"
    asking = [d for d in drops if d["status"] == "needs_clarification"]
    assert not asking, f"an import asked {len(asking)} questions; it must file everything without asking"
    filed = [d for d in drops if d["status"] == "done" and d["nodes"]]
    doubted = 0
    for drop in filed[:30]:
        node = ok(host.api.get(f"/api/atlas/nodes/{quote(drop['nodes'][0]['slug'])}"))["node"]
        doubted += node["frontmatter"].get("settled") is False
    assert doubted >= 10, f"the scripted compiler doubted every message, yet only {doubted} of 30 pages are marked unsettled"
    failed = [d for d in drops if d["status"] == "failed"]
    print(f"    telegram: {len(drops)} drops, {len(failed)} failed: {sorted({d['error'][:80] for d in failed})[:4]}")
    open_app(page, host, "/atlas")
    page.wait_for_selector(".atlas-drop")
    expect(page.locator(".atlas-drop").first).to_be_visible()


def part_logout(page: Page, host: Host) -> None:
    """Signed out of Telegram from Sources; the sign-in comes back."""
    open_app(page, host, "/atlas/sources")
    page.locator("[data-action='tg-logout']").click()
    page.locator("[role='alertdialog'] .btn.danger, .confirm .btn.danger").last.click()
    page.wait_for_selector(".atlas-tg-signin[data-step='choose']", timeout=15000)


def part_quick(page: Page, host: Host) -> None:
    """The capture box from an ordinary chat screen, and the desktop's Quick Drop page in drop mode."""
    open_app(page, host, "/agents")
    page.wait_for_selector("nav.sidebar .sb-mode")
    page.keyboard.press("Control+Shift+Space")
    field = page.locator(".atlas-capture-field")
    field.fill("Мысль из обычного чата MARK-capture")
    page.locator("[data-action='capture-drop']").click()
    page.wait_for_selector(".atlas-capture-field", state="detached", timeout=10000)
    end = time.monotonic() + 30
    while time.monotonic() < end and not any("MARK-capture" in n["title"] for n in ok(host.api.get("/api/atlas/nodes", params={"limit": 200}))["items"]):
        time.sleep(0.3)
    capture = page_by_title(host, "MARK-capture")
    listed = ok(host.api.get("/api/atlas/drops", params={"limit": 100}))
    made = next(d for d in (listed["items"] if isinstance(listed, dict) else listed) if "MARK-capture" in d["author_input"])
    raw = host.call(lambda app: app.extensions["atlas"].store.get_raw_item(made["raw_id"], include_sensitive=True))
    assert raw.source_ref == "quick", f"the capture box's drop does not say it came from the capture box: {raw.source_kind} {raw.source_ref}"
    # The page is written a moment before its drop is marked done: read the drop until it is.
    end = time.monotonic() + 15
    while time.monotonic() < end and capture["slug"] not in made["created_nodes"]:
        time.sleep(0.2)
        made = ok(host.api.get(f"/api/atlas/drops/{made['id']}"))
    assert capture["slug"] in made["created_nodes"], made
    # The desktop shell's preload, as the Quick Drop check binds it, around the real host's page.
    from check_quick_drop import BRIDGE  # Lazy: that module opens nothing at import, but loads the stubs

    quick = page.context.new_page()
    quick.add_init_script(BRIDGE.replace("__PNG__", ""))
    quick.goto(f"{host.base}/app/quick?token={host.token}&lang={LANG}")
    box = quick.locator(".quick-drop-field")
    box.wait_for(timeout=15000)
    box.fill("Мысль из быстрого окна MARK-desk")
    box.press("Enter")
    end = time.monotonic() + 30
    while time.monotonic() < end and not any("MARK-desk" in n["title"] for n in ok(host.api.get("/api/atlas/nodes", params={"limit": 200}))["items"]):
        time.sleep(0.3)
    page_by_title(host, "MARK-desk")
    quick.close()


def atlas_settings(host: Host, **change: Any) -> dict[str, Any]:
    """Save ``[atlas]`` fields through the settings route, as the screen does."""
    current = ok(host.api.get("/api/settings"))
    return ok(host.api.put("/api/settings", json={"atlas": {**current["atlas"], **change}, "base_revision": current["revision"]}))


def part_spend(page: Page, host: Host) -> None:
    """The model and the spend the page shows are the ones the host recorded; the daily cap pauses compiling
    and "continue" resumes it."""
    open_app(page, host, "/atlas")
    page.wait_for_selector(".atlas-composer-field")
    send_drop(page, "Сколько стоит этот дроп MARK-spend")
    card = settled_card(page, "MARK-spend")
    drop_id = card.get_attribute("data-drop") or ""
    recorded = next(e["spend"] for e in reversed(host.call(lambda app: app.extensions["atlas"].store.get_drop(drop_id))["trace"]) if e.get("spend"))
    assert recorded["model"] == "fake-model" and recorded["cost_usd"] == 0.00025, recorded
    expect(card.locator(".atlas-drop-spend")).to_contain_text("fake-model")
    expect(card.locator(".atlas-drop-spend")).to_contain_text("$0.0003")
    side = page.locator(".atlas-drops-side [data-side='compile']")
    expect(side.locator("[data-link='compile-model']")).to_contain_text("fake")
    today = host.call(lambda app: app.extensions["atlas"].store.atlas_spend_since(datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0).isoformat()))
    shown = ok(host.api.get("/api/atlas/status"))["compile"]["today"]
    assert shown["usd"] == today["usd"] and shown["calls"] == today["calls"] > 0, (shown, today)
    shot(page, "import-drops-side")
    # A cap below what has been spent today: the next drop waits, the page says so, and continue lets it through.
    atlas_settings(host, usd_per_day=today["usd"] / 2)
    send_drop(page, "Этот подождёт лимита MARK-capped")
    held = drop_card(page, "MARK-capped")
    expect(page.locator(".atlas-drops-side .atlas-compile-paused")).to_be_visible(timeout=30000)
    time.sleep(1)
    assert held.get_attribute("data-status") == "queued", held.get_attribute("data-status")
    page.locator(".atlas-drops-side [data-action='continue-compiling']").click()
    settled_card(page, "MARK-capped")
    atlas_settings(host, usd_per_day=1.0)


def part_mode_settings(page: Page, host: Host) -> None:
    """The mode's own Settings entry, last in its column, opens its settings inside the mode; a change sticks
    and is the same row the general Settings shows."""
    open_app(page, host, "/atlas")
    page.locator(".atlas-sidebar [data-nav='atlas-settings']").click()
    page.wait_for_selector(".atlas-settings [data-setting='atlas.usd_per_day'] input", timeout=15000)
    assert page.locator(".atlas-sidebar").count() == 1
    field = page.locator(".atlas-settings [data-setting='atlas.usd_per_import'] input").first
    field.fill("7")
    field.press("Tab")
    end = time.monotonic() + 10
    while time.monotonic() < end and ok(host.api.get("/api/settings"))["atlas"]["usd_per_import"] != 7:
        time.sleep(0.3)
    assert ok(host.api.get("/api/settings"))["atlas"]["usd_per_import"] == 7
    expect(page.locator(".atlas-settings [data-link='compile-model']")).to_contain_text("fake")
    shot(page, "import-mode-settings")
    page.reload()
    expect(page.locator(".atlas-settings [data-setting='atlas.usd_per_import'] input").first).to_have_value("7")
    open_app(page, host, "/settings/atlas")
    expect(page.locator("[data-setting='atlas.usd_per_import'] input").first).to_have_value("7")


def part_settings(page: Page, host: Host) -> None:
    """Settings → Atlas: the hour and the concurrent drops kept after a reload; the mode off and on again."""
    open_app(page, host, "/settings/atlas")
    page.wait_for_selector("[data-setting='atlas.concurrent_drops']", timeout=15000)
    row = page.locator("[data-setting='atlas.concurrent_drops'] input").first
    row.fill("3")
    row.press("Tab")
    page.locator("[data-setting='atlas.nightly_hour'] .dropdown-btn, [data-setting='atlas.nightly_hour'] button").first.click()
    page.locator(".dropdown-list .dropdown-item[data-value='5'], [role=option][data-value='5']").first.click()
    end = time.monotonic() + 10
    while time.monotonic() < end:
        atlas = ok(host.api.get("/api/settings"))["atlas"]
        if atlas["concurrent_drops"] == 3 and atlas["nightly_hour"] == 5:
            break
        time.sleep(0.3)
    else:
        raise AssertionError(f"Settings → Atlas did not save: {atlas}; the page says {page.locator('.toast, [role=status], [role=alert]').all_inner_texts()}")
    page.reload()
    expect(page.locator("[data-setting='atlas.concurrent_drops'] input").first).to_have_value("3")
    expect(page.locator("[data-setting='atlas.nightly_hour']")).to_contain_text("05")
    page.locator("[data-setting='atlas.enabled'] [role=switch]").first.click()
    end = time.monotonic() + 10
    while time.monotonic() < end and host.api.get("/api/atlas/status").status_code != 404:
        time.sleep(0.3)
    assert host.api.get("/api/atlas/status").status_code == 404, "the routes still answer with the mode off"
    assert host.api.get("/api/atlas/nodes").status_code == 404
    open_app(page, host, "/agents")
    page.locator("nav.sidebar .sidebar-head .sb-mode").click()
    items = page.locator(".menu [role=menuitem], .menu-sheet [role=menuitem]")
    expect(items).to_have_count(2)
    page.keyboard.press("Escape")
    open_app(page, host, "/settings/atlas")
    page.locator("[data-setting='atlas.enabled'] [role=switch]").first.click()
    end = time.monotonic() + 10
    while time.monotonic() < end and host.api.get("/api/atlas/status").status_code != 200:
        time.sleep(0.3)
    ok(host.api.get("/api/atlas/status"))
    open_app(page, host, "/agents")
    page.locator("nav.sidebar .sidebar-head .sb-mode").click()
    expect(page.locator(".menu [role=menuitem], .menu-sheet [role=menuitem]")).to_have_count(3)
    page.keyboard.press("Escape")


def before_restart(page: Page, host: Host) -> dict[str, Any]:
    """A drop held in its compile and an import of the allowed channel running, when the host stops."""
    host.model.hold.clear()
    host.model.compiling.clear()
    cut = ok(host.api.post("/api/atlas/drops", files={"text": (None, "Прерванная заметка MARK-restart")}), 201)["drop"]["id"]
    assert host.model.compiling.wait(30), "the compile never started"
    job = ok(host.api.post("/api/atlas/telegram/import", json={"chat_id": str(fake_telegram.CHANNEL_ID)}), 201)
    job_id = (job.get("job") or job)["id"]
    end = time.monotonic() + 20
    while time.monotonic() < end and ok(host.api.get(f"/api/atlas/telegram/import/{job_id}"))["job"].get("processed_count", 0) < 5:
        time.sleep(0.2)
    state = ok(host.api.get(f"/api/atlas/telegram/import/{job_id}"))["job"]
    assert state["status"] == "running" and state["processed_count"] < 120, state
    return {"drop": cut, "job": job_id}


def after_restart(page: Page, host: Host, cut: dict[str, Any]) -> None:
    # The import's drops arrive after it and push it off the stream's first page: it is opened by its address.
    open_app(page, host, f"/atlas/drop/{cut['drop']}")
    expect(page.locator(f".atlas-drop[data-drop='{cut['drop']}']")).to_have_attribute("data-status", "done", timeout=60000)
    end = time.monotonic() + 90
    while time.monotonic() < end:
        state = ok(host.api.get(f"/api/atlas/telegram/import/{cut['job']}"))["job"]
        if state["status"] in ("done", "failed", "cancelled"):
            break
        time.sleep(0.5)
    assert state["status"] == "done", f"the import cut by the restart did not finish: {state}"
    refs = [r["source_ref"] for r in host.call(lambda app: app.extensions["atlas"].store.list_raw_items(include_sensitive=True, limit=5000))
            if str(r["source_ref"]).startswith(f"tg:{fake_telegram.CHANNEL_ID}:")]
    assert len(refs) == len(set(refs)), "the resumed import read messages twice"


def part_phone(page: Page, host: Host) -> None:
    """The main path at a phone's width: a drop to its page, the wiki, the graph, the Archivist, nothing wider than the screen."""
    phone = page.context.browser.new_context(viewport={"width": 390, "height": 844}, color_scheme="dark", is_mobile=True, has_touch=True)
    small = phone.new_page()
    open_app(small, host, "/atlas")
    small.wait_for_selector(".atlas-composer-field")
    send_drop(small, "С телефона: купить батарейки MARK-phone")
    card = settled_card(small, "MARK-phone")
    shot(small, "phone-drop")
    card.locator(".atlas-made").first.click()
    small.wait_for_selector(".atlas-article")
    for path in ("/atlas", "/atlas/wiki", "/atlas/graph", "/atlas/chat", "/atlas/lint", "/atlas/sources"):
        open_app(small, host, path)
        small.wait_for_selector(".atlas-page, .atlas-graph, .atlas-chat, .atlas-lint, .atlas-sources, main", timeout=15000)
        small.wait_for_timeout(400)
        width = small.evaluate("Math.max(document.documentElement.scrollWidth, document.querySelector('.main')?.scrollWidth ?? 0)")
        assert width <= 390, f"{path} is {width}px wide on a 390px phone"
    phone.close()


PARTS: list[tuple[str, Callable[[Page, Host], None]]] = [
    ("drops", part_drops),
    ("files", part_files),
    ("kept", part_kept),
    ("clarify", part_clarify),
    ("twice", part_twice),
    ("graph", part_graph),
    ("archivist", part_archivist),
    ("hygiene", part_hygiene),
    ("sensitive", part_sensitive),
    ("telegram", part_telegram),
    ("quick", part_quick),
    ("spend", part_spend),
    ("mode_settings", part_mode_settings),
    ("settings", part_settings),
]

AFTER: list[tuple[str, Callable[[Page, Host], None]]] = [
    ("logout", part_logout),
    ("phone", part_phone),
]


def part_started_off(page: Page, host: Host) -> None:
    """A host started with the mode switched off: switching it on in Settings starts it, no restart."""
    assert host.api.get("/api/atlas/status").status_code == 404
    open_app(page, host, "/agents")
    page.locator("nav.sidebar .sidebar-head .sb-mode").click()
    expect(page.locator(".menu [role=menuitem], .menu-sheet [role=menuitem]")).to_have_count(2)
    page.keyboard.press("Escape")
    open_app(page, host, "/settings/atlas")
    expect(page.locator("[data-setting='atlas.enabled']")).to_contain_text(word("no restart", "без перезапуска"))
    page.locator("[data-setting='atlas.enabled'] [role=switch]").first.click()
    end = time.monotonic() + 20
    while time.monotonic() < end and host.api.get("/api/atlas/status").status_code != 200:
        time.sleep(0.3)
    ok(host.api.get("/api/atlas/status"))
    open_app(page, host, "/agents")
    page.locator("nav.sidebar .sidebar-head .sb-mode").click()
    expect(page.locator(".menu [role=menuitem], .menu-sheet [role=menuitem]")).to_have_count(3)
    page.keyboard.press("Escape")
    open_app(page, host, "/atlas")
    page.wait_for_selector(".atlas-composer-field")
    send_drop(page, "Записано после включения режима MARK-switched")
    settled_card(page, "MARK-switched")


def main() -> int:
    offline.refuse_the_network()
    clip = ThreadingHTTPServer(("127.0.0.1", free_port()), Clip)
    threading.Thread(target=clip.serve_forever, daemon=True).start()
    with tempfile.TemporaryDirectory(prefix="atlas-e2e-") as scratch, sync_playwright() as playwright:
        root = Path(scratch)
        print(f"  encoder: {'copied from this machine' if offline.seed_encoder(root / 'state') else 'none (search by words)'}")
        model = Model()
        telegram = fake_telegram.FakeFactory()
        browser = playwright.chromium.launch(executable_path=CHROMIUM, headless=True, args=["--no-sandbox"])
        host = Host(root, model, clip.server_address[1], telegram)
        CURRENT[:] = [host]
        errors: list[str] = []
        cut: dict[str, Any] = {}

        def run(page: Page, live: Host, parts: list[tuple[str, Callable[[Page, Host], None]]]) -> None:
            for name, part in parts:
                if ONLY and name not in ONLY:
                    continue
                started = time.monotonic()
                part(page, live)
                print(f"  {name}: ok ({time.monotonic() - started:.1f} s)")

        with host:
            context = browser.new_context(viewport={"width": 1440, "height": 900}, color_scheme="dark")
            page = context.new_page()
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            run(page, host, PARTS)
            restart = not ONLY or "restart" in ONLY
            if restart:
                if ONLY and "telegram" not in ONLY:
                    part_telegram(page, host)
                cut = before_restart(page, host)
            context.close()
        model.hold.set()
        second = Host(root, model, clip.server_address[1], telegram)
        CURRENT[:] = [second]
        with second:
            context = browser.new_context(viewport={"width": 1440, "height": 900}, color_scheme="dark")
            page = context.new_page()
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            if cut:
                started = time.monotonic()
                after_restart(page, second, cut)
                print(f"  restart: ok ({time.monotonic() - started:.1f} s)")
            run(page, second, AFTER)
            context.close()
        if not ONLY or "started_off" in ONLY:
            path = second.settings().config_path
            config = RuntimeConfig.load(path)
            config.model_copy(update={"atlas": config.atlas.model_copy(update={"enabled": False})}).save(path)
            third = Host(root, model, clip.server_address[1], telegram)
            CURRENT[:] = [third]
            with third:
                context = browser.new_context(viewport={"width": 1440, "height": 900}, color_scheme="dark")
                page = context.new_page()
                page.on("pageerror", lambda exc: errors.append(str(exc)))
                started = time.monotonic()
                part_started_off(page, third)
                print(f"  started_off: ok ({time.monotonic() - started:.1f} s)")
                context.close()
        assert not errors, f"the page threw: {errors[:3]}"
        browser.close()
    clip.shutdown()
    offline.assert_offline("check_atlas_e2e")
    print(f"check_atlas_e2e ({LANG}): ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
