"""``ImageView`` — show an image to the session's own model, or have a vision model describe it in words."""

from __future__ import annotations

import asyncio
import io
import mimetypes
from typing import Any

from protocore.contracts.llm import LLMObservabilityContext, LLMRequest, LLMResponse
from protocore.contracts.tools import ToolContext
from protocore.contracts.types import (
    IMAGE_REFS_METADATA_KEY,
    ImageRefBlock,
    Message,
    MessageRole,
    StopReason,
    TextBlock,
    ToolResult,
    ToolResultImage,
)
from protocore.tools.decorator import tool

from daedalus.atlas import spend as atlas_spend
from daedalus.host import task_effort
from daedalus.host.setting_refs import VISION_MODEL, VISION_OUTPUT, SettingRef
from daedalus.providers.image_fit import CLAUDE_HIGH_LIMITS, ImageLimits, fit_image, sniffed_mime
from daedalus.tools import search_hint
from daedalus.tools._common import call_id, error, ok, refuse_protected, services_for

MAX_IMAGE_BYTES = 20_000_000
SUPPORTED = {"image/png", "image/jpeg", "image/webp", "image/gif"}


@search_hint(
    "image picture photo screenshot ocr transcribe describe look at image file analyze chart error on screenshot "
    "картинка фото скриншот скрин распознать текст описать изображение глянь проанализируй график"
)
@tool(
    name="ImageView",
    description=(
        "Look at an image file. By default the picture itself is put in front of you, as a screenshot a tool "
        "returns is, and you read it with your own eyes; it then stays in your context for a few turns, at about "
        "1,500 to 4,800 tokens a picture. Pass mode='describe' to have a separate vision model answer a question "
        "about it in words instead (give the question as task: 'transcribe all text', 'what does this chart show, "
        "with numbers'; detail='full' for an exhaustive description) — the cheaper choice for many screenshots in "
        "a long session or when you only need a fact off the picture. A large picture is scaled down to what the "
        "model keeps (1568 to 2576 pixels on the long side, by model); for small text or detail, pass "
        "region=[x0, y0, x1, y1] in the file's own pixels to look at that part at full resolution."
    ),
)
async def image_view(
    context: ToolContext, path: str, task: str = "", detail: str = "focused", region: list[int] | None = None, mode: str = "",
) -> ToolResult:
    services = services_for(context)
    target = services.resolve(path)
    if refusal := refuse_protected(context, services, target, "read"):
        return refusal
    manager = services.extra.get("manager")
    wanted = (mode or _default_mode(manager)).strip().lower()
    if wanted not in MODES:
        return error(context, f"mode is one of {', '.join(MODES)}, not {mode!r}")
    # Through the session's filesystem, not ``Path``: a session working on the host resolves a
    # relative path in its folder there, and this process reading the same name locally answered
    # "no such file" for every image the agent had just made.
    fs = services.fs
    if not await fs.is_file(target):
        return error(context, f"no such file: {target}")
    mime = mimetypes.guess_type(target.name)[0] or ""
    if mime not in SUPPORTED:
        return error(context, f"unsupported image type {mime or 'unknown'}; supported: {sorted(SUPPORTED)}")
    size = await fs.size(target)
    if size > MAX_IMAGE_BYTES:
        return error(context, f"image is {size} bytes; downscale it first (limit {MAX_IMAGE_BYTES})")
    try:
        data = await fs.read_bytes(target, limit=MAX_IMAGE_BYTES)
    except (OSError, ValueError) as exc:
        return error(context, str(exc))
    if region is not None:
        try:
            data, mime = await asyncio.to_thread(crop, data, region)
        except ValueError as exc:
            return error(context, str(exc))
    note = ""
    if wanted == "native":
        sees, why = await session_sees(manager, context.session_id)
        if sees:
            return await asyncio.to_thread(shown, context, data, mime, str(target), region)
        note = f"[described by the vision model instead of shown: {why}]\n"
    try:
        text, model = await look(services.extra.get("vision"), manager, data, mime, task or KEPT_IMAGE_TASK,
                                 detail=detail if task else "full", session_id=context.session_id)
    except VisionUnavailable as exc:
        return error(context, note + str(exc))
    return ok(context, note + text, model=model, image=str(target), mode="describe")


MODES = ("native", "describe")
"""How ImageView shows a picture: in the session model's own context, or as a vision model's words."""

STORED_LIMITS = ImageLimits("stored", CLAUDE_HIGH_LIMITS.max_edge)
"""What a picture shown to the session's model is fitted to before it is kept: the largest any provider
keeps. The request fits it again to its own model, through the same cache as every picture; keeping the
original instead would store a 20 MB photograph for a picture no provider reads past 2576 pixels."""


def _default_mode(manager: Any) -> str:
    vision = getattr(getattr(manager, "config", None), "vision", None)
    return str(getattr(vision, "image_view", "native") or "native")


async def session_sees(manager: Any, session_id: str | None) -> tuple[bool, str]:
    """Whether the model running this session takes pictures, and why not when it does not.

    Every agent is a session of its own — a subagent, a quick agent, a side question, a staff member —
    and each run records its own first rung when its engine is built, so the answer is that session's
    model, not its leader's. A session this process holds no run for (a call made after a restart and
    before its run was rebuilt, a call from outside any run) is answered from the model the session
    would run on now, the way the vision fallback reads it; it used to be answered "no running model"
    and every such picture was described instead of shown."""
    state = manager.live_state(session_id) if manager is not None and session_id and hasattr(manager, "live_state") else None
    sight = getattr(state, "computer_sight", None) if state is not None else None
    if sight:
        return (True, "") if sight[1] else (False, f"the session's model {sight[0]} is not marked as taking images")
    resolve = getattr(manager, "session_vision", None)
    if resolve is None or not session_id:
        return False, "this session has no model to show it to"
    route, why, _setting = await resolve(session_id)
    return (True, "") if route is not None else (False, why)


def shown(context: ToolContext, data: bytes, mime: str, path: str, region: list[int] | None) -> ToolResult:
    """The picture as a result the session's model sees: a line of text and the picture beside it.

    The picture rides as the core's tool image, so the request carries it where its route takes one
    (inside the result for Claude, in a user turn after the results elsewhere), the blob store keeps it
    rather than the transcript, and only the newest few stay in later requests."""
    fitted = fit_image(data, mime, STORED_LIMITS)
    if not fitted.fits:
        return error(context, f"{path} could not be decoded as an image")
    width, height = fitted.width or None, fitted.height or None
    size = f"{width}x{height} pixels" if width and height else "size unknown"
    if fitted.original is not None:
        size += f", scaled down from {fitted.original[0]}x{fitted.original[1]}"
    part = f" (region {list(region)})" if region is not None else ""
    image = ToolResultImage(data=fitted.data, mime_type=fitted.mime, width=width, height=height,
                            metadata={"source": "ImageView", "path": path})
    return ToolResult(tool_call_id=call_id(context), content=f"{path}{part}: {size}; the picture follows.",
                      images=(image,), metadata={"image": path, "mode": "native"})


def crop(data: bytes, region: list[int]) -> tuple[bytes, str]:
    """The part ``region`` (``[x0, y0, x1, y1]``, the picture's own pixels) of a picture, as PNG.

    Every picture a model is shown is first scaled down to what its provider keeps, so a phone's
    or a 4K monitor's screenshot loses the small type on it; the file itself stays at full
    resolution, and a part cut out of it before it is scaled keeps its detail. A ``ValueError``
    says what is wrong with the region."""
    from PIL import Image  # Lazy: only a crop needs the imaging library

    if len(region) != 4:
        raise ValueError("region is [x0, y0, x1, y1]: four numbers, in the image's own pixels")
    x0, y0, x1, y1 = (int(value) for value in region)
    try:
        with Image.open(io.BytesIO(data)) as picture:
            width, height = picture.size
            box = (max(0, min(x0, x1)), max(0, min(y0, y1)), min(width, max(x0, x1)), min(height, max(y0, y1)))
            if box[2] <= box[0] or box[3] <= box[1]:
                raise ValueError(f"region {region} is not inside the image, which is {width}x{height} pixels")
            part = picture.crop(box)
            if part.mode not in ("RGB", "RGBA", "L", "LA"):
                part = part.convert("RGBA")
            buffer = io.BytesIO()
            part.save(buffer, format="PNG")
    except (OSError, Image.DecompressionBombError) as exc:
        raise ValueError(f"the image could not be read to crop it: {exc}") from exc
    return buffer.getvalue(), "image/png"


KEPT_IMAGE_TASK = (
    "Describe this image fully for an agent that cannot see it: what it shows, its layout, and every piece of "
    "text on it quoted verbatim, including error messages, numbers, labels and identifiers."
)


async def describe_kept(manager: Any, data: bytes, mime: str, name: str, *, session_id: str | None = None) -> str:
    """A kept image (an operator's screenshot, a member's picture) in words.

    Reading one was refused as a binary file, so an orchestrator handed a screenshot of a bug could only
    pass it on without knowing what was in it. The vision model describes it, as ImageView does; when no
    model can look, the refusal says why and that the file can still be handed on.
    """
    if mime not in SUPPORTED:
        raise VisionUnavailable(f"{name} is a {mime or 'binary'} file; it cannot be shown here, but it can be handed on with files=[…]")
    if len(data) > MAX_IMAGE_BYTES:
        raise VisionUnavailable(f"{name} is {len(data)} bytes, past what the vision model takes; it can still be handed on with files=[…]")
    # The session's own vision model where there is a session: a kept file read from a chat is looked at
    # by the model that chat chose, as an ImageView from it would be.
    vision = manager.vision_model(session_id) if manager is not None and hasattr(manager, "vision_model") else None
    try:
        text, model = await look(vision, manager, data, mime, KEPT_IMAGE_TASK, detail="full", session_id=session_id)
    except VisionUnavailable as exc:
        raise VisionUnavailable(f"{name} is an image and {exc}; it can still be handed on with files=[…]") from exc
    return f"[{name}, described by {model}]\n{text}"


async def kept_body(manager: Any, data: bytes, stored: Any, *, offset: int = 1, limit: int = 200, session_id: str | None = None) -> str:
    """What reading a kept file shows: an image described, anything else as numbered lines."""
    mime = str(getattr(stored, "mime", "") or mimetypes.guess_type(stored.name)[0] or "")
    if mime.startswith("image/"):
        return await describe_kept(manager, data, mime, stored.name, session_id=session_id)
    from daedalus.host.peek import text_window  # Lazy: peek is host code this tool module need not load

    return text_window(data, stored.name, offset=offset, limit=limit)


class VisionUnavailable(Exception):
    """No vision model can look now; the message says what to change and ``setting`` where.

    ``model_fault`` is false when the model was never the problem (the picture could not be staged):
    asking the session's model instead would fail the same way, so no fallback is tried. ``setting``
    is the vision model's row unless the fix is somewhere else (the session model's Images switch)."""

    def __init__(self, message: str, *, model_fault: bool = True, setting: SettingRef = VISION_MODEL) -> None:
        super().__init__(message)
        self.setting = setting
        self.model_fault = model_fault


async def look(
    vision: Any, manager: Any, data: bytes, mime: str, task: str, *,
    detail: str = "focused", instruction: str = "", session_id: str | None = None,
) -> tuple[str, str]:
    """Ask the configured vision model about an image; returns its answer and the model's name.

    The path pixels take to a vision model: the image goes to a separate model and only its words
    come back, so the asking agent's context carries none. ``ImageView`` in its describe mode and the browser's
    ``BrowserLook`` both come through here. ``instruction`` replaces the opening words of the request
    for a caller that must say more about what it shows (a web page is not to be obeyed).

    When no vision model is set, or it refuses, and ``model.fallback_to_session`` is on, the
    session's own model looks instead if it takes images, and the operator is warned with the way to
    the vision model's row; with it off the refusal is an error that carries the same row. With a
    session model whose Images switch is off, the error carries that model's own row instead, since
    turning the switch on is what would have let it look. Before this, an installation with no
    image-capable preset could not look at a screenshot at all although the model it ran on read
    pictures.
    """
    try:
        return await _ask(vision, manager, data, mime, task, detail=detail, instruction=instruction, session_id=session_id)
    except VisionUnavailable as exc:
        if not exc.model_fault:
            raise
        primary = exc
    falls_back = bool(getattr(getattr(getattr(manager, "config", None), "model", None), "fallback_to_session", False))
    session_vision = getattr(manager, "session_vision", None)
    if not falls_back or session_vision is None:
        await _notice(manager, session_id, "failed", str(primary), setting=primary.setting)
        raise primary
    route, why, setting = await session_vision(session_id)
    if route is None:
        message = f"{primary}; {why}, so it cannot look instead"
        where = setting or primary.setting
        await _notice(manager, session_id, "failed", message, setting=where)
        raise VisionUnavailable(message, setting=where) from primary
    try:
        text, model = await _ask(route, manager, data, mime, task, detail=detail, instruction=instruction, session_id=session_id)
    except VisionUnavailable as exc:
        message = f"{primary}; the session's model {route[1]} could not look either: {exc}"
        await _notice(manager, session_id, "failed", message, setting=primary.setting)
        raise VisionUnavailable(message, model_fault=exc.model_fault) from exc
    await _notice(manager, session_id, "fallback", str(primary), model=model, setting=primary.setting)
    return text, model


async def _notice(manager: Any, session_id: str | None, outcome: str, detail: str, *, model: str = "", setting: SettingRef = VISION_MODEL) -> None:
    notice = getattr(manager, "setting_notice", None)
    if notice is not None:
        await notice(session_id, kind="vision", outcome=outcome, detail=detail, model=model, setting=setting)


RETRY_CEILING = 32_000
"""The most output a starved vision call is retried with: the upper bound of ``[vision] max_output_tokens``."""

IMAGE_TOKEN_FLOOR = 64
"""Fewer prompt tokens than the text alone plus this, and the picture cannot have been in the prompt."""


def image_mime(data: bytes, claimed: str) -> str:
    """The type the picture's own bytes declare, else the one its name claimed (see
    :func:`daedalus.providers.image_fit.sniffed_mime`)."""
    return sniffed_mime(data, claimed)


async def _ask(vision: Any, manager: Any, data: bytes, mime: str, task: str, *, detail: str, instruction: str, session_id: str | None = None) -> tuple[str, str]:
    """One vision route asked, and asked again once if thinking ate the answer.

    :class:`VisionUnavailable` says why it gave no answer.

    The budget is ``[vision] max_output_tokens`` whatever the detail. A focused answer used to be
    capped at 800 tokens behind the operator's back, and a model that thinks by default (every Claude
    model from the fifth generation on, even with thinking not asked for) spent all 800 thinking and
    wrote nothing; the operator's 16384 never applied. Brevity comes from the instruction instead.
    Thinking is asked off, which the endpoints that can switch it honour; for a model that thinks
    anyway, a reply cut off with no text is retried once at twice the budget.
    """
    if not vision:
        raise VisionUnavailable("no vision model is configured: open a model in Settings → Models and providers and switch on its Images, then pick it under Settings → Models for tasks → Image understanding")
    # A route of the vision model carries its effort as a fifth part; the session's own model standing in
    # for it carries none and does not think, as the helper it is standing in for.
    provider, model, blobs, tenant, *rest = vision
    effort = str(rest[0]) if rest else ""
    max_out = int(getattr(getattr(getattr(manager, "config", None), "vision", None), "max_output_tokens", 2000))
    accepts = getattr(provider, "accepts_images", None)
    if accepts is None or not accepts(model):
        raise VisionUnavailable(f"the vision model {model} is not marked as taking images; enable 'images' on it in Settings → Models and providers")
    mime = image_mime(data, mime)
    try:
        meta = await blobs.put(tenant, data, content_type=mime)
    except OSError as exc:
        # The image is staged before any model is asked. A failure here once read, to the agent and
        # the operator alike, as the chosen model not taking images, when the picture never left
        # the machine; say which side failed.
        raise VisionUnavailable(f"the image could not be stored for the vision model {model} ({exc}); the model was not asked", model_fault=False) from exc
    text = instruction or (
        "You are the eyes of another AI agent. Look at the image and answer its request precisely. "
        "Quote text verbatim when asked to read; give numbers when asked about data; say clearly "
        "when something is not visible. "
    )
    text += "Be exhaustive and structured." if detail == "full" else "Be concise and specific."
    messages = [
        Message(role=MessageRole.system, content_blocks=[TextBlock(text=text)]),
        Message(
            role=MessageRole.user,
            content_blocks=[TextBlock(text=f"Request: {task}")],
            metadata={IMAGE_REFS_METADATA_KEY: [ImageRefBlock(blob_ref=meta.ref, mime_type=mime).model_dump(mode="json")]},
        ),
    ]
    budget = max_out
    response = await _complete(provider, model, messages, budget, effort, session_id)
    answer = _answer(response)
    retried = 0
    if not answer and response.stop_reason == StopReason.max_tokens and budget < RETRY_CEILING:
        retried = min(RETRY_CEILING, budget * 2)
        response = await _complete(provider, model, messages, retried, effort, session_id)
        answer = _answer(response)
    if not answer:
        # An empty answer handed back as a description let the agent go on as if it had looked.
        prompt_text = len(text) + len(task) + len("Request: ")
        # Starved, the fix is the budget, and the row it opens is that number's.
        starved = response.stop_reason == StopReason.max_tokens
        reason = empty_answer_reason(model, response, retried or budget, prompt_text // 4, retried=bool(retried))
        raise VisionUnavailable(reason, setting=VISION_OUTPUT if starved else VISION_MODEL)
    return answer, str(model)


async def _complete(provider: Any, model: str, messages: list[Message], budget: int, effort: str = "", session_id: str | None = None) -> LLMResponse:
    # The session rides on the call so its usage row names it: a live link counts a visitor's pictures
    # against its limit by that, and the account a link holds the session to is chosen by it.
    observability = LLMObservabilityContext(session_id=session_id, call_purpose="vision", call_category="vision") if session_id else None
    if (purpose := atlas_spend.PURPOSE.get()) is not None:
        # A picture read for the wiki is booked as Atlas's, so the mode's spend and its daily cap count it.
        observability = LLMObservabilityContext(call_purpose=purpose, call_category=atlas_spend.CATEGORY)
    request = LLMRequest(model=model, messages=messages, max_tokens=task_effort.helper_tokens(budget, effort), temperature=0.1,
                         extra=task_effort.helper_extra(effort), observability=observability)
    try:
        response = await provider.complete_text(request)
    except Exception as exc:  # noqa: BLE001
        raise VisionUnavailable(f"vision model {model} failed: {exc}") from exc
    if purpose is not None:
        endpoint = getattr(provider, "endpoint", None)
        plan = bool(endpoint is not None and endpoint.plan_for(model))
        atlas_spend.note_call(purpose, preset="", model=str(model), input_tokens=response.usage.input_tokens, output_tokens=response.usage.output_tokens,
                              cost_usd=response.usage.response_cost_usd, billing="subscription" if plan else "metered")
    return response


def _answer(response: LLMResponse) -> str:
    return "".join(b.text for b in response.message.content_blocks if isinstance(b, TextBlock)).strip()


def empty_answer_reason(model: str, response: LLMResponse, budget: int, text_tokens: int, *, retried: bool = False) -> str:
    """Why a vision call came back with no text, told from the stop reason and the usage.

    The old sentence offered both causes at once ("spent its tokens on thinking, or its route dropped
    the picture"), and the two want different fixes: a larger budget, or a route that forwards images.
    """
    usage = response.usage
    again = " even when asked a second time with twice the budget" if retried else ""
    if response.stop_reason == StopReason.max_tokens:
        return (
            f"vision model {model} wrote no answer: it used all {budget} of its output tokens{again} before writing any text, "
            "most likely on thinking; raise Max output tokens under Image understanding or pick a model that thinks less"
        )
    if usage.input_tokens <= 0 and usage.output_tokens <= 0:
        return f"vision model {model} finished without writing an answer, and its route reported no usage, so whether the picture reached it cannot be told"
    if usage.input_tokens < text_tokens + IMAGE_TOKEN_FLOOR:
        return (
            f"vision model {model} finished without writing an answer, and its prompt was only {usage.input_tokens} tokens, "
            "too few to have carried the picture: its route most likely dropped the image"
        )
    return (
        f"vision model {model} finished without writing an answer, though the picture reached it "
        f"({usage.input_tokens} prompt tokens) and it stopped on its own after {usage.output_tokens} output tokens"
    )


TOOLS = [image_view]

__all__ = ["MODES", "TOOLS", "VisionUnavailable", "empty_answer_reason", "look", "session_sees", "shown"]
