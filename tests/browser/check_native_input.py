"""A picture and a PDF page reach the working model itself, on a real host, and the app shows them.

A whole host runs in a thread with a scripted model that takes images. The operator uploads a picture
and a scanned PDF; the model calls ImageView on the picture and DocView on the PDF's pages. The check
reads the requests the model received: the result of each call carries its pictures, kept in the host's
blob store, and the host's own chat-completions wire turns those requests into image parts holding the
very bytes. Then the operator's page is opened: the step of each call shows its pictures, and the
DocView step a tile with the pages it read.

    CHROMIUM=... .venv/bin/python tests/browser/check_native_input.py
"""

from __future__ import annotations

import asyncio
import base64
import io
import os
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from queue import Queue
from typing import Any

import httpx
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from check_session_share import free_port, png  # noqa: E402
from protocore.contracts.types import ToolResultBlock  # noqa: E402

from daedalus.app import Application  # noqa: E402
from daedalus.config import ModelConfig, ModelPresetConfig, ProviderConfig, RuntimeConfig, Settings  # noqa: E402
from daedalus.host.engine_factory import TENANT  # noqa: E402
from daedalus.providers import modelsdev  # noqa: E402
from daedalus.providers.wire import messages_to_wire, place_carried_images  # noqa: E402
from tests.support.pdfs import scanned_pdf  # noqa: E402
from tests.unit.test_session_runner import ScriptedProvider  # noqa: E402

CHROMIUM = os.environ.get("CHROMIUM") or None
PICTURE = png(320, 200, (40, 120, 200))
DOCUMENT = scanned_pdf(3)


class SeeingProvider(ScriptedProvider):
    """The scripted model, marked as taking images, as a preset with its Images switch on would be."""

    def accepts_images(self, model: str) -> bool:
        return True


class Host:
    def __init__(self) -> None:
        self.scratch = tempfile.TemporaryDirectory(prefix="native-input-")
        self.port = free_port()
        self.ready: Queue[tuple[str, str] | Exception] = Queue(maxsize=1)
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.provider = SeeingProvider([])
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

    async def _serve(self) -> None:
        root = Path(self.scratch.name)
        settings = Settings(_env_file=None, state_dir=root / "state", workspaces_dir=root / "workspaces", bot_repo_dir=ROOT,  # type: ignore[call-arg]
                            core_repo_dir=ROOT.parent / "protocore-exp", owner_user_id=1, telegram_bot_token="", native=True,
                            api_port=self.port, services_door_port=free_port(), api_host="127.0.0.1", services_public_host="localhost")
        config = RuntimeConfig(
            seeded=["claude-subscription", "openai-anthropic-keys", "more-provider-endpoints"],
            providers={"fake": ProviderConfig(kind="openai_compat", base_url="http://127.0.0.1:1/v1",
                                              pricing={"fake-model": {"input": 0.1, "output": 0.1, "cache_hit": 0.1, "input_limit": 128000,
                                                                      "limit_source": "scripted provider contract"}})},
            presets={"fake": ModelPresetConfig(provider="fake", model="fake-model", label="Fake", images=True, context_window=128000, max_output_tokens=2048)},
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
            app.manager.providers._providers["fake"] = self.provider  # type: ignore[assignment]
            self.app, self.loop = app, asyncio.get_running_loop()
            self.ready.put((f"http://127.0.0.1:{self.port}", str(app.extensions["api_token"])))
            await asyncio.to_thread(self.stop.wait)
            await old.aclose()
        finally:
            await app.shutdown()

    def wire(self, messages: list[Any]) -> list[dict[str, Any]]:
        """The chat-completions messages the host's own wire makes of a request, pictures read from its blob store."""
        assert self.app is not None and self.app.manager is not None and self.loop is not None
        blobs = self.app.manager.blobs

        async def load(ref: str) -> tuple[bytes, str]:
            data = await blobs.get(TENANT, ref)
            assert data is not None, f"blob {ref} is not in the store"
            return bytes(data), "image/png"

        async def build() -> list[dict[str, Any]]:
            entries = await messages_to_wire(messages, image_loader=load, supports_images=True)
            return place_carried_images(entries, [-1] * len(entries))[0]

        return asyncio.run_coroutine_threadsafe(build(), self.loop).result(timeout=30)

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


def results(request: Any) -> list[ToolResultBlock]:
    return [block for message in request.messages for block in message.content_blocks if isinstance(block, ToolResultBlock)]


def image_parts(wire: list[dict[str, Any]]) -> list[bytes]:
    return [base64.b64decode(part["image_url"]["url"].split(",", 1)[1]) for message in wire if isinstance(message.get("content"), list)
            for part in message["content"] if part.get("type") == "image_url"]


def main() -> None:
    host = Host()
    with host as (base, token), sync_playwright() as playwright:
        headers = {"x-daedalus-token": token}
        session = httpx.post(f"{base}/api/sessions", headers=headers, json={"title": "Pictures"}, timeout=30).json()["id"]
        put = httpx.post(f"{base}/api/sessions/{session}/files/upload", headers=headers, timeout=30,
                         files=[("files", ("chart.png", PICTURE, "image/png")), ("files", ("statement.pdf", DOCUMENT, "application/pdf"))])
        assert put.status_code == 200, put.text
        host.provider.script = [
            {"tool": "ImageView", "args": {"path": "chart.png"}},
            {"tool": "DocView", "args": {"path": "statement.pdf", "pages": "2-3", "mode": "native"}},
            {"text": "The chart is blue and the statement's pages are scans."},
        ]
        sent = httpx.post(f"{base}/api/sessions/{session}/messages", headers=headers, timeout=30, json={"text": "Look at the chart and the statement"})
        assert sent.status_code in (200, 202), sent.text
        for _ in range(600):
            time.sleep(0.1)
            if not host.provider.script and httpx.get(f"{base}/api/sessions/{session}", headers=headers, timeout=10).json()["status"] == "idle":
                break
        else:
            raise AssertionError(f"the run did not finish; script left: {host.provider.script}")

        # What the model received after ImageView: the result with the picture, by reference.
        after_image = host.provider.requests[1]
        shown = [block for block in results(after_image) if block.images]
        assert len(shown) == 1 and shown[0].images[0].blob_ref and shown[0].images[0].data is None, shown
        assert "320x200 pixels; the picture follows." in shown[0].content, shown[0].content
        pictures = image_parts(host.wire(after_image.messages))
        assert pictures == [PICTURE], "the provider's request carries the very picture the operator uploaded"
        print("ImageView: the model received the picture as an image part of its request (320x200, the uploaded bytes)")

        # After DocView: two more pictures, one a page, each a PNG the size of a rendered page.
        after_pages = host.provider.requests[2]
        pages = [block for block in results(after_pages) if block.images and "statement.pdf" in block.content]
        assert len(pages) == 1 and [image.metadata["page"] for image in pages[0].images] == [2, 3], pages
        wire = host.wire(after_pages.messages)
        pictures = image_parts(wire)
        assert len(pictures) == 3 and all(p.startswith(b"\x89PNG") for p in pictures[1:]), [len(p) for p in pictures]
        from PIL import Image

        sizes = [Image.open(io.BytesIO(p)).size for p in pictures[1:]]
        assert all(max(size) == 1568 for size in sizes), sizes
        print(f"DocView: the model received pages 2 and 3 as two image parts {sizes}")

        browser = playwright.chromium.launch(executable_path=CHROMIUM)
        page = browser.new_context(viewport={"width": 1440, "height": 900}).new_page()
        page.goto(f"{base}/app/agents/{session}?token={token}&lang=en")
        page.get_by_text("Worked for", exact=False).first.click(timeout=20000)
        pictures_drawn = page.locator("[data-tool-images] img.tool-image")
        expect(pictures_drawn).to_have_count(3, timeout=15000)
        page.wait_for_function("() => [...document.querySelectorAll('[data-tool-images] img')].every(i => i.complete && i.naturalWidth > 0)", timeout=15000)
        widths = pictures_drawn.evaluate_all("els => els.map(e => e.naturalWidth)")
        assert widths[0] == 320 and widths[1:] == [1109, 1109], widths
        tile = page.locator("[data-doc-pages='2-3']")
        expect(tile).to_have_count(1)
        expect(tile).to_contain_text("statement.pdf")
        if os.environ.get("SHOTS"):
            Path(os.environ["SHOTS"]).mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(Path(os.environ["SHOTS"]) / "native-input.png"), full_page=False)
        print("app: the ImageView step shows its picture, the DocView step its two pages and a tile 'statement.pdf · pages 2-3'")
        browser.close()


if __name__ == "__main__":
    main()
