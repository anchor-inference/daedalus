"""Pictures and PDF pages a tool hands to the session's own model, from the tool to every provider route.

``ImageView`` shows a picture to the model that called it unless asked to have it described; ``DocView``
reads a PDF by pages, as text, and as one picture a page where the text is not enough. Everything from
the tool to the HTTP body is the real thing (the tool classes, the core's engine with its blob store and
retention, the host's chat-completions provider and wire); the key proxy's translations are the real
functions applied to the body the host sent. Only the server at the far end is a fake.
"""

from __future__ import annotations

import base64
import importlib.util
import io
import json
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from protocore.contracts.runtime_constants import LoopConstants
from protocore.contracts.tools import ToolContext
from protocore.contracts.types import Message, MessageRole, TextBlock, ToolResultBlock
from protocore.providers.openai_compat.wire import TOOL_IMAGES_CARRIER_HEADER
from protocore.runtime.query_engine import QueryEngine, QueryEngineConfig
from protocore.tests_support.adapters import (
    InMemoryBlobStore,
    InMemoryEventStream,
    InMemoryHookManager,
    InMemorySkillStore,
    InMemoryToolRegistry,
)

from daedalus.config import RuntimeConfig, VisionConfig
from daedalus.host.engine_factory import runtime_constants
from daedalus.host.services import SessionServices, locator
from daedalus.providers.openai_compat import OpenAICompatibleProvider, ProviderEndpoint
from daedalus.tools import documents, vision
from tests.support.pdfs import joined, scanned_pdf, text_pdf

TENANT = "tenant-native"
KEYPROXY_DIR = Path(__file__).resolve().parents[2] / "deploy" / "keyproxy"
POPPLER = shutil.which("pdftotext") is not None and shutil.which("pdftoppm") is not None
needs_poppler = pytest.mark.skipif(not POPPLER, reason="poppler's pdftotext and pdftoppm are not installed")


def _keyproxy(name: str) -> Any:
    if str(KEYPROXY_DIR) not in sys.path:
        sys.path.insert(0, str(KEYPROXY_DIR))
    if name in sys.modules and getattr(sys.modules[name], "__file__", "") == str(KEYPROXY_DIR / f"{name}.py"):
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, KEYPROXY_DIR / f"{name}.py")
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    sys.modules[name] = module
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


def _png(width: int = 640, height: int = 400) -> bytes:
    from PIL import Image, ImageDraw

    picture = Image.new("RGB", (width, height), (240, 236, 228))
    ImageDraw.Draw(picture).rectangle((20, 20, width // 2, height // 3), fill=(200, 60, 40))
    out = io.BytesIO()
    picture.save(out, format="PNG")
    return out.getvalue()


class _Manager:
    """What the tools ask of the session manager: the settings, and whether the running model sees."""

    def __init__(self, *, sees: bool = True, model: str = "claude-opus-5-5", **vision_fields: Any) -> None:
        self.config = SimpleNamespace(vision=VisionConfig(**vision_fields), model=SimpleNamespace(fallback_to_session=False))
        self.sight = (model, sees)

    def live_state(self, _session_id: str) -> Any:
        return SimpleNamespace(computer_sight=self.sight)


@pytest.fixture
def session(tmp_path: Path) -> Any:
    """A session with a folder holding a picture, a text PDF, a scanned one and a mixed one."""
    (tmp_path / "shot.png").write_bytes(_png())
    (tmp_path / "big.png").write_bytes(_png(4000, 2500))
    (tmp_path / "guide.pdf").write_bytes(text_pdf([f"Section {n}: the margins are 20 mm on page {n}" for n in range(1, 31)]))
    (tmp_path / "scan.pdf").write_bytes(scanned_pdf(3))
    (tmp_path / "mixed.pdf").write_bytes(joined(text_pdf(["Balance sheet, text page"]), scanned_pdf(2)))
    (tmp_path / "notes.docx").write_bytes(b"PK\x03\x04 not a pdf")
    manager = _Manager()
    services = SessionServices(session_id="s-native", workspace_dir=tmp_path, extra={"manager": manager})
    locator.register(services)
    try:
        yield SimpleNamespace(folder=tmp_path, manager=manager, services=services)
    finally:
        locator.unregister("s-native")


def _ctx(call: str = "call-1") -> ToolContext:
    return ToolContext(session_id="s-native", tenant_id=TENANT, run_id="run-native", metadata={"tool_call_id": call})


# -- the tools themselves -----------------------------------------------------------------------------


async def test_image_view_shows_the_picture_to_a_model_that_sees(session: Any) -> None:
    result = await vision.image_view().invoke(_ctx(), {"path": "shot.png"})
    assert not result.is_error, result.content
    assert len(result.images) == 1 and result.images[0].mime_type == "image/png"
    assert (result.images[0].width, result.images[0].height) == (640, 400)
    assert "640x400" in result.content and result.metadata["mode"] == "native"


async def test_a_large_picture_is_kept_at_the_largest_size_any_provider_reads(session: Any) -> None:
    result = await vision.image_view().invoke(_ctx(), {"path": "big.png"})
    image = result.images[0]
    assert max(image.width or 0, image.height or 0) == 2576, "not the 4000-pixel original"
    assert "scaled down from 4000x2500" in result.content


async def test_describe_mode_asks_the_vision_model_and_shows_no_picture(session: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []

    async def fake_look(_vision: Any, _manager: Any, _data: bytes, _mime: str, task: str, **_: Any) -> tuple[str, str]:
        asked.append(task)
        return "a red box on paper", "eyes"

    monkeypatch.setattr(vision, "look", fake_look)
    result = await vision.image_view().invoke(_ctx(), {"path": "shot.png", "mode": "describe", "task": "what colour is the box"})
    assert not result.images and "a red box" in result.content and asked == ["what colour is the box"]
    # The setting chooses when the agent names no mode.
    session.manager.config.vision.image_view = "describe"
    result = await vision.image_view().invoke(_ctx(), {"path": "shot.png"})
    assert not result.images and asked[-1] == vision.KEPT_IMAGE_TASK


async def test_a_model_that_does_not_see_gets_a_description_and_one_line_saying_why(session: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_look(*_: Any, **__: Any) -> tuple[str, str]:
        return "a red box", "eyes"

    monkeypatch.setattr(vision, "look", fake_look)
    session.manager.sight = ("deepseek-chat", False)
    result = await vision.image_view().invoke(_ctx(), {"path": "shot.png"})
    assert not result.images and not result.is_error
    first, rest = result.content.split("\n", 1)
    assert first == "[described by the vision model instead of shown: the session's model deepseek-chat is not marked as taking images]"
    assert rest == "a red box"


async def test_an_unknown_mode_is_refused(session: Any) -> None:
    result = await vision.image_view().invoke(_ctx(), {"path": "shot.png", "mode": "glance"})
    assert result.is_error and "native, describe" in result.content


@needs_poppler
async def test_doc_view_extracts_pages_and_says_what_is_left(session: Any) -> None:
    result = await documents.doc_view().invoke(_ctx(), {"path": "guide.pdf", "pages": "2-3,7"})
    assert not result.is_error and not result.images
    assert "30 pages; pages 2-3,7" in result.content
    assert "--- page 7 ---" in result.content and "margins are 20 mm on page 7" in result.content
    assert "page 4" not in result.content.replace("pages='8-27'", "")
    assert "pages 8-30 not read" in result.content
    assert result.metadata == {"document": str(session.folder / "guide.pdf"), "pages": "2-3,7", "page_count": 30, "shown": "", "mode": "auto"}


async def test_without_poppler_the_text_comes_from_pypdf(session: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(documents.shutil, "which", lambda _name: None)
    result = await documents.doc_view().invoke(_ctx(), {"path": "guide.pdf", "pages": "5", "mode": "extract"})
    assert not result.is_error, result.content
    assert "margins are 20 mm on page 5" in result.content


@needs_poppler
async def test_auto_shows_the_scanned_pages_as_one_picture_each(session: Any) -> None:
    result = await documents.doc_view().invoke(_ctx(), {"path": "mixed.pdf"})
    assert not result.is_error, result.content
    assert "Balance sheet" in result.content
    assert [image.metadata["page"] for image in result.images] == [2, 3], "the text page is read, not shown"
    assert all(max(image.width or 0, image.height or 0) == documents.PAGE_LONG_EDGE for image in result.images)
    assert "pages 2-3 shown as pictures" in result.content and result.metadata["shown"] == "2-3"


@needs_poppler
async def test_extract_names_the_pages_without_text_and_how_to_see_them(session: Any) -> None:
    result = await documents.doc_view().invoke(_ctx(), {"path": "scan.pdf", "mode": "extract"})
    assert not result.images
    assert "[no text layer on pages 1-3 (a scan or a picture): DocView with mode='native' and pages='1-3' shows them]" in result.content


@needs_poppler
async def test_native_is_held_to_the_pages_a_request_keeps(session: Any) -> None:
    default = await documents.doc_view().invoke(_ctx(), {"path": "guide.pdf", "mode": "native"})
    assert [image.metadata["page"] for image in default.images] == [1, 2, 3, 4], "no pages named: the first a call may show"
    too_many = await documents.doc_view().invoke(_ctx(), {"path": "guide.pdf", "pages": "1-5", "mode": "native"})
    assert too_many.is_error and "at most 4 pages a call" in too_many.content
    shown = await documents.doc_view().invoke(_ctx(), {"path": "guide.pdf", "pages": "1-4", "mode": "native"})
    assert [image.metadata["page"] for image in shown.images] == [1, 2, 3, 4]
    assert "--- page 4 ---" in shown.content, "the text layer rides with the pictures"


@needs_poppler
async def test_native_on_a_model_that_does_not_see_falls_back_to_the_text(session: Any) -> None:
    session.manager.sight = ("deepseek-chat", False)
    result = await documents.doc_view().invoke(_ctx(), {"path": "scan.pdf", "pages": "1", "mode": "native"})
    assert not result.is_error and not result.images
    assert "pages not shown as pictures: the session's model deepseek-chat is not marked as taking images" in result.content


async def test_limits_are_checked_before_anything_is_read(session: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    other = await documents.doc_view().invoke(_ctx(), {"path": "notes.docx"})
    assert other.is_error and "not a PDF" in other.content and "libreoffice" in other.content
    past = await documents.doc_view().invoke(_ctx(), {"path": "guide.pdf", "pages": "31"})
    assert past.is_error and "has 30 pages" in past.content
    monkeypatch.setattr(documents, "MAX_PDF_BYTES", 100)
    large = await documents.doc_view().invoke(_ctx(), {"path": "guide.pdf"})
    assert large.is_error and "split it first" in large.content


def test_page_ranges_read_as_people_write_them() -> None:
    assert documents.parse_pages("", 30, limit=50, default=20) == list(range(1, 21))
    assert documents.parse_pages("3, 7, 10-12", 30, limit=50, default=20) == [3, 7, 10, 11, 12]
    assert documents.parse_pages("28-", 30, limit=50, default=20) == [28, 29, 30]
    assert documents.parse_pages("25-40", 30, limit=50, default=20) == [25, 26, 27, 28, 29, 30]
    for bad, why in (("5-2", "backwards"), ("x", "list of numbers"), ("1-60", "at most 50")):
        with pytest.raises(ValueError, match=why):
            documents.parse_pages(bad, 100, limit=50, default=20)


def test_the_operators_keep_is_the_cores_retention() -> None:
    config = RuntimeConfig(vision=VisionConfig(keep_images=6))
    rc = runtime_constants(config, context_window=200_000, max_output_tokens=8_000, thinking=False)
    assert rc.tool_result_image_keep == 6


# -- through the engine and the wire ------------------------------------------------------------------


def _chunk(delta: dict[str, Any], finish: str | None = None) -> str:
    return "data: " + json.dumps({"choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}) + "\n\n"


async def _run(calls: list[tuple[str, dict[str, Any]]], *, keep: int = 4) -> tuple[list[dict[str, Any]], QueryEngine, InMemoryBlobStore]:
    """A run whose model calls ``calls`` one after another, then answers; every request body it sent."""
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        bodies.append(body)
        step = len(bodies) - 1
        if step < len(calls):
            name, arguments = calls[step]
            call = {"index": 0, "id": f"call-{step}", "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}
            text = _chunk({"role": "assistant", "tool_calls": [call]}) + _chunk({}, "tool_calls") + "data: [DONE]\n\n"
        else:
            text = _chunk({"role": "assistant", "content": "Seen."}) + _chunk({}, "stop") + "data: [DONE]\n\n"
        return httpx.Response(200, text=text, headers={"content-type": "text/event-stream"})

    blobs = InMemoryBlobStore()

    async def loader(blob_ref: str) -> tuple[bytes, str]:
        data = await blobs.get(TENANT, blob_ref)
        assert data is not None
        return bytes(data), "image/png"

    endpoint = ProviderEndpoint(id="claude", kind="openai_compat", base_url="https://model.test", api_key="k")
    provider = OpenAICompatibleProvider(endpoint, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)), image_loader=loader, images_for=lambda _model: True)
    registry = InMemoryToolRegistry()
    registry.register(vision.image_view())
    registry.register(documents.doc_view())
    engine = QueryEngine(
        config=QueryEngineConfig(run_id="run-native", tenant_id=TENANT, account_id=TENANT, session_id="s-native", model_name="claude-opus-5-5",
                                 rc=LoopConstants(model_context_window=200_000, tool_result_image_keep=keep)),
        llm_provider=provider, tool_registry=registry, event_stream=InMemoryEventStream(), hook_manager=InMemoryHookManager(),
        skill_store=InMemorySkillStore(), blob_store=blobs,
    )
    async for _ in engine.run(Message(role=MessageRole.user, content_blocks=[TextBlock(text="look")])):
        pass
    return bodies, engine, blobs


def _carrier(messages: list[dict[str, Any]]) -> dict[str, Any]:
    return next(m for m in messages if m["role"] == "user" and isinstance(m["content"], list) and m["content"][0].get("text") == TOOL_IMAGES_CARRIER_HEADER)


async def test_the_picture_reaches_the_next_request_and_the_history_keeps_only_a_reference(session: Any) -> None:
    bodies, engine, blobs = await _run([("ImageView", {"path": "shot.png"})])
    sent = bodies[1]["messages"]
    tool = next(m for m in sent if m["role"] == "tool")
    assert tool["content"].endswith("640x400 pixels; the picture follows.")
    carrier = _carrier(sent)
    assert carrier["content"][1]["text"] == "[images returned by tool call call-0]"
    assert carrier["content"][2]["text"] == "[image 1 of tool call call-0: 640x400 pixels]"
    picture = base64.b64decode(carrier["content"][3]["image_url"]["url"].split(",", 1)[1])
    assert picture == (session.folder / "shot.png").read_bytes(), "a picture within every bound goes as it is"
    result = next(b for m in engine.history for b in m.content_blocks if isinstance(b, ToolResultBlock))
    assert result.images[0].data is None and result.images[0].blob_ref, "the bytes live in the blob store"
    # What a compaction or a snapshot of the history would carry: a reference, not megabytes.
    assert len(json.dumps(result.model_dump(mode="json"))) < 1_000


@needs_poppler
async def test_a_scanned_page_reaches_the_next_request_as_its_own_picture(session: Any) -> None:
    bodies, _engine, _blobs = await _run([("DocView", {"path": "scan.pdf", "pages": "1-2", "mode": "native"})])
    carrier = _carrier(bodies[1]["messages"])
    pictures = [part for part in carrier["content"] if part["type"] == "image_url"]
    assert len(pictures) == 2, "one picture a page, never a strip"
    sizes = [part["text"] for part in carrier["content"] if part["type"] == "text" and part["text"].startswith("[image ")]
    assert sizes == ["[image 1 of tool call call-0: 1109x1568 pixels]", "[image 2 of tool call call-0: 1109x1568 pixels]"]


async def test_the_same_history_serialises_byte_for_byte_on_the_next_turn(session: Any) -> None:
    """A picture in the history that changed between requests would cost the cache everything after it."""
    bodies, _engine, _blobs = await _run([("ImageView", {"path": "shot.png"}), ("ImageView", {"path": "big.png"})])
    first, second = bodies[1]["messages"], bodies[2]["messages"]
    carrier = _carrier(first)
    position = first.index(carrier)
    assert second[: position + 1] == first[: position + 1], "the earlier picture and everything before it unchanged"
    assert json.dumps(second[: position + 1]) == json.dumps(first[: position + 1])


async def test_past_the_keep_the_oldest_pictures_leave_the_request_in_a_batch(session: Any) -> None:
    calls = [("ImageView", {"path": "shot.png"}) for _ in range(6)]
    bodies, engine, _blobs = await _run(calls, keep=4)
    last = bodies[-1]["messages"]
    pictures = sum(1 for m in last if m["role"] == "user" and isinstance(m["content"], list) for p in m["content"] if p["type"] == "image_url")
    assert pictures == 4, "six shown, the two oldest left the request"
    elided = [m["content"] for m in last if m["role"] == "tool"][:2]
    assert all(text.endswith("no longer shown: only the newest 4 tool images stay in view. Call the tool again for a current one]") for text in elided), elided
    stored = [b for m in engine.history for b in m.content_blocks if isinstance(b, ToolResultBlock)]
    assert all(len(b.images) == 1 for b in stored), "the history keeps every picture; only the request leaves them out"
    # The cut waits for a whole batch: with five pictures, one past the keep, nothing leaves yet, so the
    # request after the fifth still starts as the one after the fourth did.
    fourth, fifth = bodies[-3]["messages"], bodies[-2]["messages"]
    assert fifth[: len(fourth)] == fourth


# -- the key proxy's routes ---------------------------------------------------------------------------


async def _image_body(session: Any) -> dict[str, Any]:
    bodies, _engine, _blobs = await _run([("ImageView", {"path": "shot.png"})])
    return bodies[1]


async def test_claude_route_puts_the_picture_inside_the_tool_result(session: Any) -> None:
    claude = _keyproxy("claude")
    out, _names = claude.chat_to_messages(await _image_body(session))
    result = next(block for m in out["messages"] if m["role"] == "user" and isinstance(m["content"], list)
                  for block in m["content"] if block.get("type") == "tool_result")
    kinds = [block["type"] for block in result["content"]]
    assert kinds == ["text", "text", "image"], result["content"]
    assert result["content"][2]["source"]["media_type"] == "image/png"
    assert not any(m["role"] == "user" and isinstance(m["content"], list) and any(b.get("text") == TOOL_IMAGES_CARRIER_HEADER for b in m["content"])
                   for m in out["messages"]), "no carrier turn left for Claude to read as the operator's"


async def test_codex_route_sends_the_picture_as_an_input_image_after_the_output(session: Any) -> None:
    subs = _keyproxy("subscriptions")
    items = subs.chat_to_responses(await _image_body(session))["input"]
    output = next(i for i, item in enumerate(items) if item.get("type") == "function_call_output")
    after = items[output + 1:]
    assert any(part.get("type") == "input_image" and part["image_url"].startswith("data:image/png;base64,")
               for item in after for part in (item.get("content") or []) if isinstance(part, dict))


async def test_gemini_route_sends_the_picture_as_inline_data(session: Any) -> None:
    antigravity = _keyproxy("antigravity")
    request = antigravity.chat_to_antigravity(await _image_body(session), project="p")
    contents = request["request"]["contents"]
    parts = [part for content in contents for part in content.get("parts", [])]
    assert any(part.get("functionResponse") for part in parts)
    assert any(part.get("inlineData", {}).get("mimeType") == "image/png" for part in parts)


async def test_openrouter_and_plain_servers_get_the_carrier_turn_as_it_is(session: Any) -> None:
    body = await _image_body(session)
    carrier = _carrier(body["messages"])
    assert body["messages"][body["messages"].index(carrier) - 1]["role"] == "tool", "right after the batch of results"


async def test_read_sends_a_pdf_to_doc_view_and_a_picture_to_image_view(session: Any) -> None:
    from daedalus.tools.files import read_file

    pdf = await read_file().invoke(_ctx(), {"path": "guide.pdf"})
    assert pdf.is_error and "read it with DocView" in pdf.content, "an ASCII PDF is not read as text"
    picture = await read_file().invoke(_ctx(), {"path": "shot.png"})
    assert picture.is_error and "ImageView" in picture.content
    office = await read_file().invoke(_ctx(), {"path": "notes.docx"})
    assert office.is_error and "soffice --headless --convert-to pdf" in office.content and "DocView" in office.content
