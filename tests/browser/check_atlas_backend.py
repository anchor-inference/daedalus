"""The Atlas mode in a real host: its own state, a scripted model, the real routes over HTTP.

Nothing here is stubbed but the model. What it holds:

- a typed drop and a drop with a small picture go through ``POST /api/atlas/drops``, are compiled by the
  host's own pipeline (the scripted model reads the picture and writes the proposal), and end ``done``;
- each made a page file under the vault's ``wiki/`` and a row in ``GET /api/atlas/nodes``; the page, the
  graph, search, the raw bytes (a range and the thumbnail), the lint pass, the export (the ZIP is opened)
  and a drop's undo answer as the contract says;
- a host stopped while a drop is being compiled finishes that drop after it starts again;
- a page edited by hand in the vault is what the index (the page, search) answers afterwards;
- with ``[atlas] enabled = false`` every Atlas route answers 404.

    .venv/bin/python tests/browser/check_atlas_backend.py

It needs no browser yet; a later check extends it with the app's pages over the same host.
"""

from __future__ import annotations

import asyncio
import io
import json
import re
import socket
import struct
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile
import zlib
from pathlib import Path
from queue import Queue
from typing import Any

import httpx
from protocore.contracts.llm import LLMResponse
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
from tests.unit.test_session_runner import ScriptedProvider  # noqa: E402

MARK = re.compile(r"MARK-[A-Za-z0-9]+")


def png(width: int, height: int, colour: tuple[int, int, int]) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    row = b"\x00" + bytes(colour) * width
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(row * height)) + chunk(b"IEND", b"")


class AtlasModel(ScriptedProvider):
    """Answers the two one-off calls Atlas makes: the picture's reading, and the compile, which writes one
    confident page titled after the drop's marker word. ``hold`` keeps a compile waiting, so a restart can
    land in the middle of one."""

    def __init__(self) -> None:
        super().__init__([])
        self.hold = threading.Event()
        self.hold.set()
        self.compiling = threading.Event()
        self.compiles = 0
        self.pictures = 0

    async def complete_text(self, request: Any) -> LLMResponse:  # type: ignore[override]
        purpose = getattr(request.observability, "call_purpose", "") if request.observability else ""
        text = "\n".join(b.text for m in request.messages for b in m.content_blocks if isinstance(b, TextBlock))
        if purpose == "atlas.compile":
            self.compiles += 1
            self.compiling.set()
            while not self.hold.is_set():
                await asyncio.sleep(0.05)
            # The drop's own marker: the candidate pages listed after the drop carry theirs too.
            found = MARK.findall(text.split("<drop>", 1)[-1].split("</drop>", 1)[0])
            mark = found[-1] if found else "MARK-unnamed"
            words = "Квитанция из кофейни на Мясницкой" if "квитанция" in text.lower() or "receipt" in text.lower() else "Заметка о личной вики"
            answer = {"summary": f"{words} {mark}", "sensitivity": "normal", "confidence": 0.95, "patch": [], "edges": [], "dates": [], "conflicts": [],
                      "create": [{"ref": "new", "title": f"{words} {mark}", "kind": "thought", "body_md": f"{words}.\n\nМетка: {mark}.", "summary": words,
                                  "aliases": [], "sensitivity": "normal"}], "question": ""}
            reply = json.dumps(answer, ensure_ascii=False)
        else:
            self.pictures += 1
            reply = "DESCRIPTION: a receipt from a cafe\nTEXT: Капучино 350 ₽ квитанция"
        return LLMResponse(message=Message(role=MessageRole.assistant, content_blocks=[TextBlock(text=reply)]), stop_reason=StopReason.end_turn)


def free_port() -> int:
    while True:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = int(sock.getsockname()[1])
        if not 8100 <= port <= 8119 and port > 1024:
            return port


class Host:
    """A whole host in a thread over a state directory that outlives it, so a second host can take it over."""

    def __init__(self, root: Path, model: AtlasModel, *, enabled: bool = True) -> None:
        self.root = root
        self.model = model
        self.enabled = enabled
        self.port = free_port()
        self.door = free_port()
        self.ready: Queue[tuple[str, str, Path] | Exception] = Queue(maxsize=1)
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        try:
            asyncio.run(self._serve())
        except Exception as exc:  # noqa: BLE001 — handed to the waiting thread
            if self.ready.empty():
                self.ready.put(exc)
            else:
                raise

    async def _serve(self) -> None:
        settings = Settings(_env_file=None, state_dir=self.root / "state", workspaces_dir=self.root / "workspaces", bot_repo_dir=ROOT,  # type: ignore[call-arg]
                            core_repo_dir=ROOT.parent / "protocore-exp", owner_user_id=1, telegram_bot_token="", native=True,
                            api_port=self.port, services_door_port=self.door, api_host="127.0.0.1", services_public_host="localhost")
        config = RuntimeConfig(
            seeded=["claude-subscription", "openai-anthropic-keys", "more-provider-endpoints"],
            providers={"fake": ProviderConfig(kind="openai_compat", base_url="http://127.0.0.1:1/v1",
                                              pricing={"fake-model": {"input": 0.1, "output": 0.1, "cache_hit": 0.1, "input_limit": 128000,
                                                                      "limit_source": "scripted provider contract"}})},
            presets={"fake": ModelPresetConfig(provider="fake", model="fake-model", images=True, context_window=32000, max_output_tokens=2048)},
            model=ModelConfig(preset="fake"),
            atlas=AtlasConfig(enabled=self.enabled, compile_preset="fake", vision_preset="fake", **offline.OFFLINE_ATLAS),
        )
        config.save(settings.config_path)

        async def no_catalog() -> dict[str, Any]:
            return {}

        modelsdev.fetch_catalog = no_catalog  # type: ignore[assignment]

        def scripted(endpoint: Any, **_: Any) -> AtlasModel:
            # The model is in place before the host starts: a drop the start resumes is compiled at once,
            # before a swap made after the start could happen.
            self.model.endpoint = endpoint  # type: ignore[misc]
            return self.model

        registry.OpenAICompatibleProvider = scripted  # type: ignore[assignment,misc]
        app = Application(settings)
        # This check serves no web page of its own: a lookup is answered here, never by the network.
        offline.keep_home(app, httpx.MockTransport(lambda request: httpx.Response(404, text="no web in this check")))
        try:
            await app.start()
            assert app.manager is not None
            self.ready.put((f"http://127.0.0.1:{self.port}", str(app.extensions["api_token"]), settings.atlas_dir))
            await asyncio.to_thread(self.stop.wait)
        finally:
            await app.shutdown()

    def __enter__(self) -> tuple[httpx.Client, Path]:
        self.thread.start()
        reply = self.ready.get(timeout=120)
        if isinstance(reply, Exception):
            raise reply
        base, token, vault = reply
        for _ in range(200):
            try:
                with urllib.request.urlopen(f"{base}/api/health", timeout=1):
                    break
            except OSError:
                time.sleep(0.05)
        self.client = httpx.Client(base_url=base, headers={"x-daedalus-token": token}, timeout=30)
        return self.client, vault

    def __exit__(self, *_: object) -> None:
        self.client.close()
        self.stop.set()
        self.thread.join(timeout=90)
        assert not self.thread.is_alive(), "the host did not shut down"


def settle(api: httpx.Client, drop_id: str, timeout: float = 60) -> dict[str, Any]:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        drop = api.get(f"/api/atlas/drops/{drop_id}").json()
        if drop["status"] in ("done", "failed", "needs_clarification"):
            return drop
        time.sleep(0.2)
    raise AssertionError(f"drop {drop_id} never finished: {drop}")


def ok(response: httpx.Response, status: int = 200) -> Any:
    assert response.status_code == status, f"{response.request.method} {response.request.url}: {response.status_code} {response.text[:400]}"
    return response.json() if "json" in response.headers.get("content-type", "") else response


def the_mode_works(api: httpx.Client, vault: Path) -> None:
    text = ok(api.post("/api/atlas/drops", files={"text": (None, "Вести личную вики в Obsidian\r\nи связывать заметки графом MARK-note"), "source": (None, "app")}), 201)
    note = settle(api, text["drop"]["id"])
    assert note["status"] == "done", note
    picture = ok(api.post("/api/atlas/drops", data={"text": "Квитанция MARK-pic"}, files=[("files", ("чек.png", png(640, 400, (200, 60, 60)), "image/png"))]), 201)
    pic = settle(api, picture["drop"]["id"])
    assert pic["status"] == "done", pic
    for drop in (note, pic):
        slug = drop["nodes"][0]["slug"]
        assert (vault / "wiki" / f"{slug}.md").is_file(), f"no page file for {slug}"
    listing = ok(api.get("/api/atlas/nodes"))
    assert listing["total"] == 2 and all("body_md" not in n for n in listing["items"]), listing
    slug = pic["nodes"][0]["slug"]
    page = ok(api.get(f"/api/atlas/nodes/{slug}"))
    assert "MARK-pic" in page["node"]["body_md"] and page["raws"] and page["raws"][0]["name"] == "чек.png", page
    raw = pic["raws"][0]
    whole = ok(api.get(raw["url"]))
    assert whole.headers["content-type"] == "image/png" and whole.headers["x-content-type-options"] == "nosniff"
    part = api.get(raw["url"], headers={"Range": "bytes=0-31"})
    assert part.status_code == 206 and len(part.content) == 32
    thumb = ok(api.get(raw["url"], params={"variant": "thumb"}))
    assert thumb.headers["content-type"] == "image/jpeg" and thumb.content[:2] == b"\xff\xd8"
    graph = ok(api.get("/api/atlas/graph"))
    assert graph["total_nodes"] == 2 and {n["slug"] for n in graph["nodes"]} >= {slug}
    found = ok(api.get("/api/atlas/search", params={"q": "Мясницкой"}))
    assert found["items"] and found["items"][0]["slug"] == slug, found
    assert ok(api.post("/api/atlas/lint/run"), 202)
    time.sleep(1.0)
    lint = ok(api.get("/api/atlas/lint", params={"status": "all"}))
    assert set(lint["counts"]) == {"open", "conflict", "orphan", "duplicate", "stale"} and lint["counts"]["orphan"] == 2, lint["counts"]
    export = ok(api.get("/api/atlas/export"))
    with zipfile.ZipFile(io.BytesIO(export.content)) as archive:
        names = archive.namelist()
    assert any(n.startswith("wiki/") and n.endswith(".md") for n in names) and any(n.startswith("raw/") for n in names), names
    status = ok(api.get("/api/atlas/status"))
    assert status["counts"]["nodes"] == 2 and status["archivist"]["state"] in ("idle", "needs_you"), status
    undone = ok(api.post(f"/api/atlas/drops/{note['id']}/undo"))
    assert undone["undone"][0]["action"] == "deleted" and ok(api.get("/api/atlas/nodes"))["total"] == 1
    assert not (vault / "wiki" / f"{note['nodes'][0]['slug']}.md").exists(), "the undone page is still on disk"


def a_hand_edit_is_followed(api: httpx.Client, vault: Path) -> None:
    slug = ok(api.get("/api/atlas/nodes"))["items"][0]["slug"]
    path = vault / "wiki" / f"{slug}.md"
    path.write_text(path.read_text(encoding="utf-8").replace("Метка:", "Исправлено руками в Obsidian. Метка:"), encoding="utf-8")
    end = time.monotonic() + 20
    while time.monotonic() < end:
        if "руками" in ok(api.get(f"/api/atlas/nodes/{slug}"))["node"]["body_md"]:
            break
        time.sleep(0.3)
    else:
        raise AssertionError("the hand edit never reached the index")
    found = ok(api.get("/api/atlas/search", params={"q": "руками"}))
    assert found["items"] and found["items"][0]["slug"] == slug, found
    index = ok(api.get("/api/atlas/files/index.md"))
    assert slug in index["body"], index


def main() -> int:
    offline.refuse_the_network()
    with tempfile.TemporaryDirectory(prefix="atlas-backend-") as scratch:
        root = Path(scratch)
        print(f"encoder: {'copied from this machine' if offline.seed_encoder(root / 'state') else 'none (search by words)'}")
        model = AtlasModel()
        with Host(root, model) as (api, vault):
            the_mode_works(api, vault)
            a_hand_edit_is_followed(api, vault)
            # A drop the host is stopped in the middle of.
            model.hold.clear()
            model.compiling.clear()
            cut = ok(api.post("/api/atlas/drops", files={"text": (None, "Прерванная заметка MARK-restart")}), 201)["drop"]["id"]
            assert model.compiling.wait(30), "the compile never started"
        model.hold.set()
        print("restarting with a drop half compiled")
        with Host(root, model) as (api, vault):
            resumed = settle(api, cut)
            assert resumed["status"] == "done", resumed
            assert any("MARK-restart" in n["title"] for n in ok(api.get("/api/atlas/nodes"))["items"])
        with Host(root, model, enabled=False) as (api, _vault):
            for method, path in (("GET", "/api/atlas/status"), ("GET", "/api/atlas/nodes"), ("POST", "/api/atlas/drops")):
                answer = api.request(method, path, json={"text": "x"} if method == "POST" else None)
                assert answer.status_code == 404, f"{method} {path} answered {answer.status_code} with the mode off"
    offline.assert_offline("check_atlas_backend")
    print("check_atlas_backend: ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
