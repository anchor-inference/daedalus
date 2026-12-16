"""OpenAI-compatible ``ILLMProvider`` adapter.

One adapter serves every configured endpoint (DeepSeek, OpenRouter, a self-hosted
vLLM or llama.cpp, any other ``chat/completions`` server). Vendor differences are confined to
:class:`ProviderEndpoint` flags: how thinking is switched on, which field carries
the reasoning stream, and how usage is shaped.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import aclosing
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, Protocol
from urllib.parse import urlsplit

import httpx
from protocore.contracts.llm import (
    ILLMProvider,
    LLMContextWindowExceeded,
    LLMProviderError,
    LLMRateLimitError,
    LLMRequest,
    LLMResponse,
    LLMResponseUsage,
    LLMTimeoutError,
    ProviderDelta,
    ProviderDeltaKind,
    ProviderFailure,
    ProviderFailureReason,
    classify_transport_exception,
)
from protocore.contracts.types import Message, MessageRole, StopReason, TextBlock
from protocore.providers.openai_compat import ReasoningReplay
from protocore.providers.openai_compat.wire import reasoning_envelope, replayed_details

from daedalus import __version__
from daedalus.config import keyproxy_upstream, login_route
from daedalus.providers import effort as effort_levels
from daedalus.providers.accounts import FALLOVER_CLASSES, AccountRouter, account_header
from daedalus.providers.admission import InferenceAdmission
from daedalus.providers.context_window import stated_window
from daedalus.providers.dsml import DsmlGuard
from daedalus.providers.failure_evidence import FailureEvidence, failure_evidence
from daedalus.providers.forced_choice import (
    PROXY_TRANSLATED_UPSTREAMS,
    forces_tools,
    is_forced,
    learn_from_refusal,
    steer,
)
from daedalus.providers.image_fit import FittedImages, limits_for
from daedalus.providers.llamacpp import tools_to_llamacpp_wire
from daedalus.providers.openrouter_routes import refused_route, routing_body
from daedalus.providers.pricing import ModelPricing, complete_usage, matching_key
from daedalus.providers.reconnect import Patience, proxy_unreachable, unreachable
from daedalus.providers.wire import (
    InlineFitter,
    arguments_cut,
    images_left_out,
    messages_to_wire,
    parse_json_arguments,
    place_carried_images,
    tools_to_wire,
)
from daedalus.providers.written_bodies import cut_written_bodies

logger = logging.getLogger(__name__)

ImageLoader = Callable[[str], Awaitable[tuple[bytes, str]]]

_CONTEXT_OVERFLOW_SIZES = re.compile(
    r"maximum context length is (?P<window>\d+) tokens.*?requested (?:a total of )?\d+ tokens"
    r"(?: \((?P<prompt>\d+) (?:tokens )?in the messages, (?P<output>\d+) (?:tokens )?in the completion\))?",
    re.IGNORECASE | re.DOTALL,
)


def context_overflow_sizes(text: str) -> dict[str, int]:
    """The window, prompt and requested output a context refusal states, for the core's retry.

    vLLM and OpenAI-shaped servers say "maximum context length is 256000 tokens. However, you requested
    256023 tokens (190487 in the messages, 65536 in the completion)". The core sizes its one corrective
    retry from these numbers when it has them — the output cap it can still afford — and otherwise
    guesses from its own estimate, which is what ran short in the first place.
    """
    match = _CONTEXT_OVERFLOW_SIZES.search(text)
    if match is None:
        return {}
    sizes = {"context_window": int(match.group("window"))}
    if match.group("prompt") is not None:
        sizes["input_tokens"] = int(match.group("prompt"))
        sizes["requested_output_tokens"] = int(match.group("output"))
    return sizes


_CONTEXT_ERROR_MARKERS = (
    "context length",
    "context_length",
    "maximum context",
    "too many tokens",
    "reduce the length",
    "prompt is too long",
    "exceeds the model",
)


_PERMANENT_ERROR_TYPES = {
    "invalid_request_error": "format_error",
    "authentication_error": "auth",
    "permission_error": "auth",
    "billing_error": "billing",
    "not_found_error": "model_not_found",
}
"""The error ``type`` a provider writes into the body, for the refusals asking again cannot change.

Read from the body as well as the status because a stream reports its error in a chunk, after the 200."""

_EXHAUSTED_ERROR_TYPES = {"gousagelimiterror", "usage_limit_reached", "usage_not_included"}
"""Error types that mean the account has spent its allowance, carried on a 429 that looks like a blip.

The reset is hours or days away, so retrying the same endpoint only burns backoff; the verdict is
permanent for this run and the chain moves on. ``usage_limit_reached`` is the ChatGPT plan's spent window
behind the key proxy's Codex route, which the Codex CLI itself never retries."""

_EXHAUSTED_ERROR_CODES = {
    "insufficient_quota",
    "billing_hard_limit_reached",
    "billing_not_active",
    "usage_not_included",
    "credit_balance_exhausted",
    "organization_spend_limit_exceeded",
    "project_spend_limit_exceeded",
    "organization_usage_limit_exceeded",
}
"""Error codes that mean the account has no allowance left, whatever status or stream chunk carried them."""

STREAM_TRUNCATED = "stream_truncated"
"""The error code the key proxy writes when its upstream ended a stream before the final event."""

_STREAM_ERROR_STATUS = {
    "rate_limit_exceeded": 429,
    "slow_down": 429,
    "server_is_overloaded": 529,
    "context_length_exceeded": 400,
}
"""The HTTP status a named error code stands for when it arrives in a stream chunk, after the 200.

Without it every such chunk was classified as a 500: a rate limit was retried as a server error with no
regard for its wait, and a context overflow was retried unchanged instead of being shrunk."""


def stream_error_status(error: Any) -> int:
    """The status to classify a mid-stream error object by: its own when it names one, else its code's."""
    if not isinstance(error, dict):
        return 500
    code = error.get("code")
    if isinstance(code, int) and not isinstance(code, bool) and 400 <= code <= 599:
        return code  # OpenRouter writes the upstream's status here
    if isinstance(code, str) and code.isdigit() and 400 <= int(code) <= 599:
        return int(code)
    return _STREAM_ERROR_STATUS.get(str(code or ""), 500)


def _retry_after_seconds(headers: Any, text: str) -> float | None:
    """The wait a refusal states in seconds: the ``Retry-After`` header, else the body's ``retry_after_seconds``."""
    value = headers.get("retry-after") if headers is not None else None
    if value:
        try:
            seconds = float(value)
        except ValueError:
            try:
                seconds = (parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds()
            except (TypeError, ValueError, OverflowError):
                seconds = 0.0
        if seconds > 0:
            return seconds
    try:
        data = json.loads(text)
    except ValueError:
        return None
    error = data.get("error", data) if isinstance(data, dict) else None
    stated = error.get("retry_after_seconds") if isinstance(error, dict) else None
    if isinstance(stated, (int, float)) and not isinstance(stated, bool) and stated > 0:
        return float(stated)
    return None

_PERMANENT_STATUS = {401: "auth", 402: "billing", 403: "auth", 404: "model_not_found"}

_MODEL_REFUSAL_MARKERS = ("version_too_old", "does not support this model", "model_not_found", "model is not supported")
"""A refusal of the model rather than of the request. Reported as an unknown model, not a malformed request,
because another model of the fallback chain may be served where this one is not — a server that considers
the client too old for one model is the case that made this list. The ChatGPT backend behind the key proxy
answers "The 'gpt-6-sol' model is not supported when using Codex with a ChatGPT account" for a model the
plan does not include; filed as a malformed request, it failed the run instead of moving down the chain."""


def _error_fields(text: str) -> tuple[str, str, str]:
    """``(type, code, message)`` from an error body; empty strings for what it does not say.

    Accepts the wrapped shape (``{"error": {...}}``) the status path reads and the bare error object a stream
    chunk carries.
    """
    try:
        data = json.loads(text)
    except ValueError:
        return "", "", ""
    if not isinstance(data, dict):
        return "", "", ""
    error = data.get("error", data)
    if error is data and isinstance(data.get("detail"), str):
        # FastAPI-shaped servers, the ChatGPT backend among them, answer ``{"detail": "…"}``.
        return "", "", data["detail"]
    if isinstance(error, str):
        return "", "", error
    if not isinstance(error, dict):
        return "", "", ""
    details = error.get("details") if isinstance(error.get("details"), dict) else {}
    code = details.get("error_code") or error.get("code") or ""
    return str(error.get("type") or ""), str(code), str(error.get("message") or "")


def _verdict(reason: str, retryable: bool) -> ProviderFailure:
    return ProviderFailure(reason=ProviderFailureReason(reason), retryable=retryable)


def classify_failure(status: int, text: str) -> ProviderFailure:
    """The core's verdict on a request the endpoint answered with ``status`` and ``text``, which the
    loop reads to retry, step down the fallback chain or give up.

    Rate limits, timeouts, overload and server errors pass on their own and stay retryable. Every other 4xx
    is the request or the account, and so is an error body that names one of those types whatever status
    carried it. Without a verdict every refusal looked like a blip: a provider that rejected the request
    outright was retried, and the operator waited through the backoff for an error already known.
    """
    kind, code, message = _error_fields(text)
    lowered = f"{code} {message}".lower()
    if status in (401, 403):
        return _verdict("auth", False)
    if status == 402 or code in _EXHAUSTED_ERROR_CODES or kind.lower() in _EXHAUSTED_ERROR_TYPES:
        return _verdict("billing", False)
    if status == 429 or kind == "rate_limit_error":
        return _verdict("rate_limit", True)
    if status in (408, 504):
        return _verdict("timeout", True)
    if status == 529 or kind == "overloaded_error":
        return _verdict("overloaded", True)
    permanent = kind in _PERMANENT_ERROR_TYPES or (400 <= status < 500)
    if not permanent:
        return _verdict("server_error", True)
    if any(marker in lowered for marker in _MODEL_REFUSAL_MARKERS):
        return _verdict("model_not_found", False)
    reason = _PERMANENT_STATUS.get(status) or _PERMANENT_ERROR_TYPES.get(kind) or "format_error"
    return _verdict(reason, False)


def failure_text(endpoint_id: str, status: int, text: str) -> str:
    """The error as the operator reads it: the provider's own sentence, not the JSON around it."""
    _kind, code, message = _error_fields(text)
    if not message:
        return f"{endpoint_id}: HTTP {status}: {text[:500]}"
    said = f"{endpoint_id}: HTTP {status}: {message[:500]}"
    # A numeric code only repeats the status (llama.cpp writes one); a named one is what to search for.
    return f"{said} ({code})" if code and not code.isdigit() else said


def message_shape(messages: list[dict[str, Any]]) -> str:
    """One token per wire message — role, and for an assistant turn whether it has text, tool calls and
    reasoning — so a rejected request can be read from the log without its content."""
    parts = []
    for m in messages:
        role = str(m.get("role"))[0]
        if m.get("role") == "assistant":
            role += ("t" if m.get("content") else "") + ("c" if m.get("tool_calls") else "") + ("r" if m.get("reasoning_content") else ("R" if "reasoning_content" in m else "")) + ("e" if m.get("reasoning_details") else "")
        parts.append(role)
    return " ".join(parts)


CUT_REPLY_NOTE = (
    "[Your reply above was cut off when the connection to the model dropped. "
    "Continue from where it stopped, without repeating what is already written.]"
)


def close_cut_reply(wire: list[dict[str, Any]]) -> None:
    """End a request whose last message is the model's own prose with a user turn asking it to go on.

    The core keeps the part of a reply that streamed before a dropped connection and asks again with it in
    the history, so the reader's screen and the model's context agree. That request then ends on an
    assistant message, which is a prefill, and the newer Claude models refuse it outright ("This model does
    not support assistant message prefill"): a subagent cut mid-sentence failed its retry, its wind-down and
    its run. A user turn saying what happened is understood by every provider, keeps the partial in front of
    the model, and leaves the cached prefix as it was. An assistant message with tool calls is left alone:
    its results follow it, and one still missing them is the core's to settle, not a note's.
    """
    if wire and wire[-1].get("role") == "assistant" and not wire[-1].get("tool_calls"):
        wire.append({"role": "user", "content": CUT_REPLY_NOTE})


REASONING_REPLAY_UPSTREAMS = ("codex", "claude", "anthropic")
"""Key-proxy upstreams whose ``reasoning_details`` are kept and sent back.

The Codex route turns the Responses API's encrypted reasoning into these entries and back, so a
reasoning model keeps its thinking across tool steps the way it does under the Codex CLI. The Claude
route, and the Anthropic key that shares its translation, do the same with Anthropic's signed thinking blocks, which Claude Code sends back on every
request; without them each tool step of a long task re-derived its plan from the raw tool outputs and
spent most of a minute thinking before a single grep. The core sends the entries back only to the
endpoint and model that wrote them, which is where Claude Code drops them too: after a model switch.
Nothing else is sent them: an OpenAI-compatible server that does not know the field may refuse a
message carrying it, and OpenRouter, which defines the field, merges streamed fragments by rules this
adapter has not been checked against."""

CACHE_KEY_UPSTREAMS = ("codex", "openai")
"""Key-proxy upstreams that take ``prompt_cache_key``: one per session, so the requests of one
conversation reach the same prompt cache instead of whichever machine answers."""


UnreachableNotice = Callable[[str, LLMRequest, float | None], Awaitable[None]]
"""Told ``(endpoint id, request, retry_in)`` on every pause spent waiting for an unreachable endpoint,
and with ``None`` once it answers again or the wait is given up."""

CACHE_ROUTING: ContextVar[str | None] = ContextVar("daedalus_cache_routing", default=None)
"""The conversation a run's requests are routed by in place of its own session, set by the run.

A fork that starts with its source's bytes is cached with the source only on the server that holds
the source's cache: keyed by its own session it lands elsewhere and pays for the whole prefix again."""


CONVERSATION_HEADER_UPSTREAMS = ("grok",)
"""Key-proxy upstreams that route by ``x-grok-conv-id``: one per session, so a conversation keeps reaching
the server that holds its prompt cache. xAI's prompt-caching guide asks for this header (``prompt_cache_key``
is its Responses API spelling; this is Chat Completions), and the Grok CLI sets it on every request to the
chat proxy, giving its side calls ids of their own. A header, not a body field: the cached prefix is untouched."""


def takes_conversation_header(endpoint: ProviderEndpoint) -> bool:
    """Whether a request to this endpoint carries ``x-grok-conv-id``: the Grok subscription route or xAI itself."""
    host = (urlsplit(endpoint.base_url).hostname or "").lower()
    return keyproxy_upstream(endpoint.base_url) in CONVERSATION_HEADER_UPSTREAMS or host == "api.x.ai"


def replays_reasoning(endpoint: ProviderEndpoint) -> bool:
    """Whether this endpoint's reasoning entries are kept on the message and sent back."""
    return keyproxy_upstream(endpoint.base_url) in REASONING_REPLAY_UPSTREAMS


def takes_cache_key(endpoint: ProviderEndpoint) -> bool:
    """Whether a request to this endpoint carries ``prompt_cache_key``."""
    host = (urlsplit(endpoint.base_url).hostname or "").lower()
    return keyproxy_upstream(endpoint.base_url) in CACHE_KEY_UPSTREAMS or host == "api.openai.com"


DEEPSEEK_SHAPED = ("deepseek", "opencode")
"""Endpoints that speak DeepSeek's thinking dialect: the ``thinking`` object and ``reasoning_effort`` in DeepSeek's
names. Their reasoning replay is ``required`` unless configured otherwise (see ``config.reasoning_replay_for``)."""

def apply_cache_control(messages: list[dict[str, Any]], breakpoints: Any, *, index_map: list[int] | None = None) -> None:
    """Translate the core's cache breakpoints into OpenRouter's ``cache_control`` blocks.

    OpenRouter forwards ``cache_control`` to Anthropic (and ignores it elsewhere); DeepSeek and vLLM cache
    prefixes on their own and need nothing. A breakpoint names a message index; the message's text content
    becomes a content-part list whose last part carries the marker.
    """
    for bp in breakpoints:
        index = getattr(bp, "message_index", None)
        if index is None:
            continue
        if index_map is not None:
            if not (0 <= index < len(index_map)):
                continue
            index = index_map[index]
            if index < 0:
                continue
        if not (0 <= index < len(messages)):
            continue
        entry = messages[index]
        if entry.get("role") == "tool":
            continue  # a tool result's content must stay a string on the wire
        content = entry.get("content")
        if isinstance(content, str):
            if not content:
                continue
            entry["content"] = [{"type": "text", "text": content, "cache_control": {"type": "ephemeral"}}]
        elif isinstance(content, list) and content:
            last = content[-1]
            if isinstance(last, dict) and last.get("type") == "text":
                last["cache_control"] = {"type": "ephemeral"}


@dataclass(slots=True)
class ProviderEndpoint:
    id: str
    kind: str
    base_url: str
    api_key: str = ""
    timeout_seconds: float = 600.0
    extra_headers: dict[str, str] = field(default_factory=dict)
    pricing: dict[str, ModelPricing] = field(default_factory=dict)
    temperature: float | None = None
    """When set, every request to this endpoint samples at this temperature (a benchmark pin)."""
    subscription: bool = False
    """A prepaid plan (``billing = "subscription"``): every call is recorded at $0 and no dollar cap counts it."""
    first_byte_timeout_seconds: float = 0.0
    """How long a streamed request may get no byte back at all before it is abandoned and sent again; 0 never."""
    first_byte_retries: int = 1
    """How many times such a request is sent again before the silence is raised as a timeout."""
    reasoning_replay: ReasoningReplay = ReasoningReplay.when_present
    """Whether an assistant turn's reasoning text goes back to this endpoint, in the core's terms (see
    ``providers.wire.messages_to_wire``)."""

    def source_digest(self) -> str:
        """Bind a saved provider decision to this connection without retaining its credentials."""
        source = {"id": self.id, "kind": self.kind, "base_url": self.base_url,
                  "api_key": self.api_key, "extra_headers": self.extra_headers,
                  "temperature": self.temperature}
        return hashlib.sha256(json.dumps(source, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    def pricing_for(self, model: str) -> ModelPricing | None:
        key = matching_key(self.pricing, model)
        return self.pricing[key] if key is not None else None

    def plan_for(self, model: str) -> bool:
        """Whether a call to ``model`` here is paid for up front: recorded at $0 and never counted against a cap.

        A prepaid endpoint is a plan for every model on it. Otherwise the operator's word on the one model
        decides, and without it a CLI login behind the key proxy is a plan and everything else is per token.
        """
        if self.subscription:
            return True
        price = self.pricing_for(model)
        if price is not None and price.plan is not None:
            return price.plan
        return login_route(self.base_url)

    def measures_spend(self, model: str) -> bool:
        """Whether a dollar cap can count what a call to this model costs.

        Not for the operator's own hardware, a prepaid plan (OpenCode Go), a model published at a
        zero price or under a free name, or one with no price at all: a subscription login (Grok,
        Codex, Claude) or a self-hosted server. OpenRouter is the exception to the last, since it
        reports each call's cost itself.
        """
        if self.kind == "llamacpp" or self.plan_for(model) or model.endswith((":free", "-free")):
            return False
        price = self.pricing_for(model)
        if price is not None and price.input is not None and price.output is not None:
            return bool(price.input or price.output or price.cache_hit)
        return self.kind == "openrouter"


@dataclass(slots=True)
class UsageRecord:
    provider_id: str
    model: str
    purpose: str
    raw: dict[str, Any]
    normalized: dict[str, Any]
    cost_usd: float | None
    duration_ms: int
    run_id: str | None
    session_id: str | None
    inference_reservation_id: str | None = None
    first_byte_ms: int | None = None
    """From sending the attempt that answered to the first byte of its body (:class:`CallTiming`)."""
    first_token_ms: int | None = None
    """From sending the attempt that answered to its first token: text, reasoning or a tool call."""
    output_tokens_per_second: float | None = None
    """The output rate over the generation alone, from the first token to the last."""
    account: str = ""
    """The subscription account that answered; "" for an endpoint with only its default login or key."""
    effort: str = ""
    """The reasoning effort the call asked for, "off" when it asked for no thinking, "" when it named none.
    A run's cost changes with it as much as with the model, and a ledger without it could not tell a
    dearer run from a deeper one."""


def requested_effort(extra: dict[str, Any]) -> str:
    """The effort a request asked for, read the way the body is built: an explicit no-thinking wins."""
    if extra.get("thinking_off") or extra.get("enable_thinking") is False:
        return "off"
    return str(extra.get("reasoning_effort") or "")


MIN_RATE_TOKENS = 16
"""The fewest output tokens a call needs for its rate to be recorded. A short answer arrives in one or
two network chunks, and its "rate" is the chunking, not the model: eight tokens in one frame 4 ms
after the first read as two thousand tokens a second."""

MIN_RATE_SECONDS = 0.25
"""The shortest generation a rate is taken over, for the same reason: below it the clock measures the
proxy's buffering, not the provider's generation."""


@dataclass(slots=True)
class CallTiming:
    """When the attempt that answered was sent, and when its first byte and its tokens arrived.

    Counted from the attempt, never from the first try: a request resent after a silent first-byte
    window, or retried by the core, or handed to a fallback, is measured as the call that answered,
    so a provider is not charged for the window another attempt spent. Monotonic seconds throughout.
    """

    began: float
    first_byte: float | None = None
    first_token: float | None = None
    last_token: float | None = None
    ended: float | None = None
    streamed_reasoning: bool = False

    def token(self, *, reasoning: bool = False) -> None:
        now = time.monotonic()
        if self.first_token is None:
            self.first_token = now
        self.last_token = now
        self.streamed_reasoning = self.streamed_reasoning or reasoning

    def end(self) -> None:
        """The stream closed: the model has stopped generating, whether or not its last tokens were shown."""
        self.ended = time.monotonic()

    def measures(self, normalized: dict[str, Any]) -> tuple[int | None, int | None, float | None]:
        """``(first byte ms, first token ms, output tokens per second)``; ``None`` where not measured.

        The rate is the output over the generation only, so a long think before the first token
        does not read as a slow model. Reasoning a provider counted but never streamed (a hidden
        think) is left out of the count: it was generated before the first token the clock saw,
        and counting it over the visible stretch made such a model look several times faster."""
        def ms(at: float | None) -> int | None:
            return None if at is None else max(0, round((at - self.began) * 1000))

        rate: float | None = None
        if self.first_token is not None and self.last_token is not None:
            output = int(normalized.get("output_tokens") or 0)
            if not self.streamed_reasoning:
                output -= int(normalized.get("reasoning_tokens") or 0)
            # Measured to the end of the stream, not to the last token seen. The model keeps generating
            # through stretches the stream does not show — a tool argument the API holds back until it is
            # whole, thinking with its text left out — and a call cut by the cap inside such a stretch
            # showed its first tokens for a third of a second, then nothing for four minutes: 32,000
            # tokens over the visible stretch read as 90,083 a second for a model that wrote about 135.
            generation = (self.ended or self.last_token) - self.first_token
            if output >= MIN_RATE_TOKENS and generation >= MIN_RATE_SECONDS:
                rate = round(output / generation, 2)
        return ms(self.first_byte), ms(self.first_token), rate


class UsageSink(Protocol):
    async def record(self, record: UsageRecord) -> None: ...


class OpenAICompatibleProvider(ILLMProvider):
    """Streams ``chat/completions`` SSE into core :class:`ProviderDelta` envelopes."""

    def __init__(
        self,
        endpoint: ProviderEndpoint,
        *,
        client: httpx.AsyncClient | None = None,
        usage_sink: UsageSink | None = None,
        image_loader: ImageLoader | None = None,
        images_for: Callable[[str], bool] | None = None,
        admission: InferenceAdmission | None = None,
        context_refusal: Callable[[str, str, int], None] | None = None,
        fitted_images: FittedImages | None = None,
        routing_for: Callable[[str], Sequence[str]] | None = None,
        route_refusal: Callable[[str, str], None] | None = None,
        on_unreachable: UnreachableNotice | None = None,
        accounts: AccountRouter | None = None,
        model_refusal: Callable[[str, str, int, str], None] | None = None,
    ) -> None:
        """``images_for(model)`` says whether that model takes image parts (a preset setting).

        ``fitted_images`` fits every picture of a request to what its model's provider accepts and
        keeps (see :mod:`daedalus.providers.image_fit`); without it pictures go out as stored.

        ``context_refusal(endpoint id, model, window)`` hears every refusal that states the model's real
        context window, so the window the presets run with can be corrected from it.

        ``routing_for(model)`` names the OpenRouter providers that model is limited to, asked on every
        request so a change reaches a run already under way. ``route_refusal(endpoint id, model)`` hears that
        none of them could serve it.

        ``on_unreachable(endpoint id, request, retry_in)`` hears every pause spent waiting for an endpoint
        that refused the connection (``retry_in`` seconds), and ``None`` once it answers again, so the
        run's screen can say what it is waiting for rather than look stuck.

        ``accounts`` chooses the subscription account each call goes out on and moves a call that one
        account refused for its limit to the next (:mod:`daedalus.providers.accounts`).

        ``model_refusal(endpoint id, model, status, body)`` hears every other refusal too, so the model's
        health can be marked when the words say the model itself is gone (:mod:`daedalus.host.model_health`)."""
        self.endpoint = endpoint
        self._model_refusal = model_refusal
        self._accounts = accounts
        self._context_refusal = context_refusal
        self._routing_for = routing_for or (lambda _model: ())
        self._route_refusal = route_refusal
        self._images_for = images_for or (lambda _model: False)
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(endpoint.timeout_seconds, connect=30.0)
        )
        self._usage_sink = usage_sink
        self._image_loader = image_loader
        self._fitted_images = fitted_images
        self._admission = admission
        self._on_unreachable = on_unreachable
        self._sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
        self._patience: Callable[[], Patience] = Patience

    # -- ILLMProvider -----------------------------------------------------------

    async def stream_with_tools(self, request: LLMRequest) -> AsyncIterator[ProviderDelta]:
        """Yield deltas in the order the core requires: content, tool closes, usage, finish.

        The core stops reading at ``finish``, so the stream is drained to its end
        (usage arrives in a trailing chunk) before ``usage`` and ``finish`` are yielded.
        """
        body = await self._build_body(request, stream=True)
        started = time.monotonic()
        reservation = await self._admit(request, body)
        try:
            async with aclosing(self._stream(request, body, started, reservation)) as stream:
                async for delta in stream:
                    yield delta
        finally:
            await self._interrupted(reservation)

    async def _stream(self, request: LLMRequest, body: dict[str, Any], started: float,
                      reservation: str | None) -> AsyncIterator[ProviderDelta]:
        usage_raw: dict[str, Any] | None = None
        open_tools: dict[int, dict[str, Any]] = {}
        finish_reason: str | None = None
        # Whether the stream said it was over. A body that ends with neither ``[DONE]`` nor a finish
        # reason, or whose last frame is cut inside its JSON, was cut in transit: it used to be read as
        # an ordinary stop, so a cut answer was stored as final and a half-written call ran.
        saw_done = False
        garbled_last = False
        guard = DsmlGuard()
        keep_reasoning = replays_reasoning(self.endpoint)
        details: list[dict[str, Any]] = []
        route = self._route(request)
        try:
            silent = 0
            patience: Patience | None = None
            while True:
                refused: BaseException | httpx.Response | None = None
                try:
                    opened = await self._open_stream(request, body, silent, route[0] if route else "")
                except httpx.HTTPError as exc:
                    if not unreachable(exc):
                        raise
                    opened, refused = None, exc
                if opened is not None and await self._proxy_unreachable(opened[0]):
                    refused = opened[0]
                if refused is not None:
                    patience = patience or self._patience()
                    pause = await self._unreachable_pause(request, patience, refused)
                    if pause is not None:
                        # The core's idle watchdog counts from the last delta: said before every pause,
                        # so two minutes of waiting is not cut as a stalled stream after ninety seconds.
                        yield ProviderDelta(kind=ProviderDeltaKind.progress)
                        await self._sleep(pause)
                        continue
                    if isinstance(refused, httpx.HTTPError):
                        raise refused
                    # The key proxy's 502 goes on as the refusal it is, with its body already read.
                elif patience is not None:
                    await self._answered_again(request, patience)
                    patience = None
                if opened is not None:
                    if await self._steered_after_refusal(body, opened[0]):
                        continue
                    if await self._moved_on(request, opened[0], route):
                        # The next account is a new upstream: its own first-byte allowance, and a word to
                        # the core's idle watchdog before it is waited for.
                        silent = 0
                        yield ProviderDelta(kind=ProviderDeltaKind.progress)
                        continue
                    break
                silent += 1
                if silent > self.endpoint.first_byte_retries:
                    raise LLMTimeoutError(
                        f"{self.endpoint.id}: no response byte within {self.endpoint.first_byte_timeout_seconds:.0f}s"
                        f" on {silent} identical attempt(s)", classified=_verdict("timeout", True))
                # Said to the core before the next attempt waits its own window: its idle watchdog
                # counts from the last delta, and two silent windows back to back would otherwise
                # pass its baseline and be cut as a stalled stream half-way through the resend.
                yield ProviderDelta(kind=ProviderDeltaKind.progress)
            response, lines, timing = opened
            try:
                if response.status_code >= 400:
                    raw = await response.aread()
                    if response.status_code == 400:
                        logger.warning("%s rejected a request; message shape: %s", self.endpoint.id, message_shape(body["messages"]))
                    text = raw.decode("utf-8", "replace")
                    await self._observe_failure(request, reservation, response.status_code, text, response.headers, route[0] if route else "")
                    self._raise_for_status(response.status_code, text, response.headers)
                async for data in _sse_data(lines):
                    if data is None:
                        # A comment line (the key proxy's keepalive, OpenRouter's processing note):
                        # no content, but proof the upstream is alive during a silent think.
                        yield ProviderDelta(kind=ProviderDeltaKind.progress)
                        continue
                    if data == "[DONE]":
                        saw_done = True
                        break
                    try:
                        chunk = json.loads(data)
                    except json.JSONDecodeError:
                        # Skipped, but remembered: as the last frame it is the cut tail of a dropped
                        # body, and whatever it carried is lost.
                        logger.warning("%s: an unreadable stream frame (%d chars): %r", self.endpoint.id, len(data), data[:120])
                        garbled_last = True
                        continue
                    garbled_last = False
                    if not isinstance(chunk, dict):
                        continue
                    if "error" in chunk and not chunk.get("choices"):
                        self._raise_stream_error(chunk["error"])
                    if chunk.get("usage"):
                        usage_raw = chunk["usage"]
                    spoke = bool(chunk.get("usage"))  # the trailing usage chunk is bookkeeping, not liveness
                    for choice in chunk.get("choices") or []:
                        delta = choice.get("delta") or {}
                        reasoning = delta.get("reasoning_content") or delta.get("reasoning")
                        if reasoning or delta.get("content") or delta.get("tool_calls"):
                            timing.token(reasoning=bool(reasoning))
                        if reasoning:
                            yield ProviderDelta(kind=ProviderDeltaKind.thinking, content=reasoning)
                        if keep_reasoning and isinstance(delta.get("reasoning_details"), list):
                            # Whole entries, one per finished reasoning item: nothing to merge.
                            details.extend(d for d in delta["reasoning_details"] if isinstance(d, dict))
                        content = delta.get("content")
                        if content:
                            shown = guard.feed(content)
                            if shown:
                                yield ProviderDelta(kind=ProviderDeltaKind.text, content=shown)
                        for tc in delta.get("tool_calls") or []:
                            for out in self._tool_call_chunk(open_tools, tc, started):
                                yield out
                        if choice.get("finish_reason"):
                            finish_reason = choice["finish_reason"]
                        spoke = spoke or bool(reasoning or content or delta.get("tool_calls") or delta.get("reasoning_details") or choice.get("finish_reason"))
                    if not spoke:
                        # A role-only or empty-delta chunk still resets the core's idle clock;
                        # without it a model that reasons silently was killed as a stalled stream.
                        yield ProviderDelta(kind=ProviderDeltaKind.progress)
            finally:
                await response.aclose()
        except httpx.HTTPError as exc:
            raise self._transport_failure(exc) from exc
        timing.end()
        if not saw_done and (finish_reason is None or garbled_last):
            # The same answer as a connection the transport saw drop: retried, and no call it opened
            # is ever closed, so none of them can run.
            raise LLMProviderError(
                f"{self.endpoint.id}: the stream ended before the answer was finished", classified=_verdict("connection", True))
        rest, recovered = guard.finish()
        if rest:
            yield ProviderDelta(kind=ProviderDeltaKind.text, content=rest)
        for call in recovered:
            # The model wrote its native tool markup as text: surface it as real calls.
            index = len(open_tools)
            call_id = f"call_dsml_{index}_{int(started * 1000)}"
            open_tools[index] = {"id": call_id, "name": call.name, "args": call.arguments_json, "started": True}
            yield ProviderDelta(kind=ProviderDeltaKind.tool_use_start, tool_call_id=call_id, tool_name=call.name)
            yield ProviderDelta(kind=ProviderDeltaKind.tool_use_input, tool_call_id=call_id, tool_input_delta=call.arguments_json)
        if recovered:
            finish_reason = "tool_calls"
        resolved_finish = finish_reason or ("tool_calls" if open_tools else "stop")
        for delta_out in self._close_tools(open_tools, resolved_finish):
            yield delta_out
        normalized = normalize_usage(usage_raw or {})
        await self._record_usage(request, "stream", usage_raw or {}, normalized, started, reservation, timing=timing, account=route[0] if route else "", finish_reason=resolved_finish)
        yield ProviderDelta(kind=ProviderDeltaKind.usage, usage=normalized)
        kept = (reasoning_envelope(self.endpoint.id, request.model, details, normalized["reasoning_tokens"]),) if details else None
        yield ProviderDelta(kind=ProviderDeltaKind.finish, finish_reason=_map_finish(resolved_finish), reasoning_items=kept)

    async def _open_stream(self, request: LLMRequest, body: dict[str, Any],
                           attempt: int, account: str = "") -> tuple[httpx.Response, AsyncIterator[str], CallTiming] | None:
        """Send the request and wait for its first line back; ``None`` when nothing came in time.

        The timing returned starts at this attempt's send and holds the arrival of that first line,
        which is the call's first byte: a body is written in whole lines.

        The deadline covers the response headers and the first line of the body together, because an
        upstream that answers its headers at once and then says nothing is as stuck as one that never
        answers (the Grok subscription route held a cold request 103.7 s this way while its peers
        took 8 to 13 s). Any line counts, an SSE comment or an empty one included: the key proxy turns
        every upstream event a silent thinker sends (Anthropic's ping, a Responses ``created``) into a
        keepalive comment, so a model that thinks for a minute is never taken for a dead one. A line,
        not a byte, is what is waited for because servers flush whole lines; nothing writes half of one
        and then pauses.

        Abandoning such a request and sending the same one again is safe because nothing came back:
        no partial output reached the run, so none can be repeated. The body is the caller's own dict,
        serialised the same way each time, so a provider's prompt cache sees the identical prefix. A
        refusal (status 400 and up) is an answer, so its body is read with no deadline.
        """
        timeout = self.endpoint.first_byte_timeout_seconds
        sent = self._client.build_request("POST", self._url("/chat/completions"), json=body, headers=self._headers(request, account))
        began = time.monotonic()
        response: httpx.Response | None = None
        lines: AsyncIterator[str] | None = None
        answered_at: float | None = None
        try:
            async with asyncio.timeout(timeout if timeout > 0 else None) as deadline:
                response = await self._client.send(sent, stream=True)
                answered_at = time.monotonic()
                lines = response.aiter_lines()
                if response.status_code >= 400:
                    deadline.reschedule(None)
                    return response, lines, CallTiming(began=began)
                first = await anext(lines, None)
                first_at = time.monotonic()
        except TimeoutError:
            if response is not None:
                await response.aclose()
            if not deadline.expired():
                raise
            headers = "no headers" if answered_at is None else f"headers after {answered_at - began:.1f}s"
            logger.warning("%s: no byte of the %s response within %.0fs (%s); sending the identical request again (%d of %d)",
                           self.endpoint.id, request.model, timeout, headers, attempt + 1, self.endpoint.first_byte_retries)
            return None
        except BaseException:
            if response is not None:
                await response.aclose()
            raise
        if attempt:
            logger.warning("%s: the resent %s request answered after %.1fs", self.endpoint.id, request.model, time.monotonic() - began)
        return response, _after(first, lines), CallTiming(began=began, first_byte=first_at if first is not None else None)

    def _tool_call_chunk(
        self, open_tools: dict[int, dict[str, Any]], tc: dict[str, Any], started: float
    ) -> list[ProviderDelta]:
        out: list[ProviderDelta] = []
        index = int(tc.get("index", len(open_tools)))
        fn = tc.get("function") or {}
        if index not in open_tools:
            open_tools[index] = {
                "id": tc.get("id") or f"call_{index}_{int(started * 1000)}",
                "name": fn.get("name") or "",
                "args": "",
                "started": False,
            }
        slot = open_tools[index]
        if tc.get("id"):
            slot["id"] = tc["id"]
        if fn.get("name"):
            slot["name"] = fn["name"]
        if not slot["started"] and slot["name"]:
            slot["started"] = True
            out.append(
                ProviderDelta(
                    kind=ProviderDeltaKind.tool_use_start,
                    tool_call_id=slot["id"],
                    tool_name=slot["name"],
                )
            )
        args_piece = fn.get("arguments") or ""
        if args_piece:
            slot["args"] += args_piece
            if slot["started"]:
                out.append(
                    ProviderDelta(
                        kind=ProviderDeltaKind.tool_use_input,
                        tool_call_id=slot["id"],
                        tool_input_delta=args_piece,
                    )
                )
        return out

    async def complete_structured(
        self, request: LLMRequest, response_schema: dict[str, Any]
    ) -> LLMResponse:
        """JSON-mode completion: the object is validated here and returned as its JSON text.

        Nothing in the core's compaction asks for this any more — a summary is requested as plain
        text (``complete_text``) — so a reply that is not a whole object is refused as it stands."""
        body = await self._build_body(request, stream=False)
        body["response_format"] = {"type": "json_object"}
        started = time.monotonic()
        reservation = await self._admit(request, body)
        try:
            route = self._route(request)
            data = await self._post(body, request, reservation, route)
            text = _message_text(data)
            usage_raw = data.get("usage") or {}
            normalized = normalize_usage(usage_raw)
            cost = await self._record_usage(request, "structured", usage_raw, normalized, started, reservation, account=route[0] if route else "")
            finish = (data.get("choices") or [{}])[0].get("finish_reason") or "stop"
            parsed = parse_json_text(text)
            if parsed is None:
                # The head and the tail are what tell a summary that outgrew its cap from a refusal or a loop.
                logger.warning("%s: structured reply unusable (finish=%s, %s chars): head=%r tail=%r", self.endpoint.id, finish, len(text), text[:160], text[-160:])
                raise LLMProviderError(
                    f"{self.endpoint.id}: structured response is not JSON"
                    + (" (output truncated by max_tokens)" if finish == "length" else "")
                )
            return LLMResponse(
                message=Message(role=MessageRole.assistant, content_blocks=[TextBlock(text=json.dumps(parsed, ensure_ascii=False))]),
                stop_reason=StopReason.max_tokens if finish == "length" else StopReason.end_turn,
                usage=LLMResponseUsage(
                    input_tokens=normalized["input_tokens"],
                    output_tokens=normalized["output_tokens"],
                    cache_read_input_tokens=normalized["cache_read_input_tokens"],
                    response_cost_usd=cost,
                ),
            )
        finally:
            await self._interrupted(reservation)

    async def complete_text(self, request: LLMRequest) -> LLMResponse:
        body = await self._build_body(request, stream=False)
        started = time.monotonic()
        reservation = await self._admit(request, body)
        try:
            route = self._route(request)
            data = await self._post(body, request, reservation, route)
            text = _message_text(data)
            usage_raw = data.get("usage") or {}
            normalized = normalize_usage(usage_raw)
            cost = await self._record_usage(request, "text", usage_raw, normalized, started, reservation, account=route[0] if route else "")
            finish = (data.get("choices") or [{}])[0].get("finish_reason") or "stop"
            return LLMResponse(
                message=Message(role=MessageRole.assistant, content_blocks=[TextBlock(text=text)]),
                stop_reason=StopReason.max_tokens if finish == "length" else StopReason.end_turn,
                usage=LLMResponseUsage(
                    input_tokens=normalized["input_tokens"],
                    output_tokens=normalized["output_tokens"],
                    cache_read_tokens=normalized["cache_read_tokens"],
                    cached_tokens=normalized["cache_read_tokens"],
                    response_cost_usd=cost,
                ),
            )
        finally:
            await self._interrupted(reservation)

    def count_tokens(self, text: str, model: str | None = None) -> int:
        # A cheap estimate; the loop re-anchors on the provider's reported prompt size.
        return max(1, len(text) // 3)

    async def aclose(self) -> None:
        await self._client.aclose()

    # -- internals ----------------------------------------------------------------

    async def _build_body(self, request: LLMRequest, *, stream: bool) -> dict[str, Any]:
        extra = dict(request.extra or {})
        model = request.model
        wire: list[dict[str, Any]] = []
        wire_index: list[int] = []  # core message index -> index of its LAST wire entry (a tool message fans out into several)
        keep_reasoning = replays_reasoning(self.endpoint)
        images = self.accepts_images(model)
        loader, inline_fitter = self._picture_loaders(model) if images else (self._image_loader, None)
        omitted = await images_left_out(request.messages, loader, inline_fitter=inline_fitter) if images and loader is not None else frozenset()
        thinking = bool(extra.get("enable_thinking", False))
        for message in request.messages:
            entries = await messages_to_wire([message], image_loader=loader, inline_fitter=inline_fitter, supports_images=images,
                                             images_omitted=omitted, reasoning_replay=self.endpoint.reasoning_replay, thinking=thinking)
            if keep_reasoning and entries and message.reasoning_items:
                # An assistant message is one wire entry; its reasoning goes back on it, in order.
                details = replayed_details(message, self.endpoint.id, model)
                if details:
                    entries[-1]["reasoning_details"] = details
            wire.extend(entries)
            wire_index.append(len(wire) - 1 if entries else -1)  # -1: this message put nothing on the wire
        wire, wire_index = place_carried_images(wire, wire_index)
        cut_written_bodies(wire, request.messages)
        close_cut_reply(wire)
        body: dict[str, Any] = {
            "model": model,
            "messages": wire,
            "max_tokens": request.max_tokens,
            "stream": stream,
        }
        # The core leaves the temperature unset unless a caller states one, so the server's own
        # generation config (or the model's recommended sampling) applies; a null on the wire is not
        # "unset" to every server, so the key is left out rather than sent empty.
        temperature = self.endpoint.temperature if self.endpoint.temperature is not None else request.temperature
        if temperature is not None:
            body["temperature"] = temperature
        if stream:
            body["stream_options"] = {"include_usage": True}
        if request.tools:
            body["tools"] = tools_to_llamacpp_wire(request.tools) if self.endpoint.kind == "llamacpp" else tools_to_wire(request.tools)
            forced = extra.get("forced_tool_choice")
            if forced:
                body["tool_choice"] = {"type": "function", "function": {"name": forced}}
            elif extra.get("tool_choice_required"):
                # "Some tool, no prose": the core asks for it when a run must act rather than write.
                body["tool_choice"] = "required"
            elif isinstance(extra.get("tool_choice"), dict):
                body["tool_choice"] = extra["tool_choice"]
        effort = str(extra.get("reasoning_effort") or "medium")
        # A run whose thinking is off says so with an explicit False (the core always sends the pair); that
        # is "off" as much as a helper's ``thinking_off``. Treating only the helper's word as off left a run
        # set to no thinking thinking anyway on the key proxy's Claude routes. An absent key states nothing.
        off = bool(extra.get("thinking_off")) or extra.get("enable_thinking") is False
        self._apply_thinking(body, thinking=thinking, effort=effort, off=off)
        if extra.get("json_object") and self.endpoint.kind in DEEPSEEK_SHAPED:
            # A caller that parses the answer as JSON itself asks for it here. DeepSeek-shaped endpoints
            # otherwise scatter stray characters inside the object ('{"ops":#…') even on a trivial
            # prompt; the others were never seen to, and how a proxied subscription route reads the
            # field is unknown, so they are left as they answer best.
            body["response_format"] = {"type": "json_object"}
        breakpoints = extra.get("cache_breakpoints")
        if breakpoints and self.endpoint.kind == "openrouter":
            apply_cache_control(body["messages"], breakpoints, index_map=wire_index)
        if takes_cache_key(self.endpoint):
            obs = request.observability
            cache_key = CACHE_ROUTING.get() or (obs.session_id if obs is not None else None) or (obs.run_id if obs is not None else None)
            if cache_key:
                body["prompt_cache_key"] = cache_key
        if self.endpoint.kind == "llamacpp":
            # llama.cpp owns one prompt cache per slot. Asking it to reuse the common prefix makes a
            # continuing conversation behave like hosted providers' automatic prefix caches; this
            # field is deliberately confined to llama.cpp because generic OpenAI servers may reject
            # extension parameters they do not know.
            body["cache_prompt"] = True
        if self.endpoint.kind == "openrouter":
            # Here and not in the callers: every model call of the host, a run's or a side call's, is built by
            # this one method, so nothing can forget it and reach a provider the operator ruled out.
            route = self._routing_for(model)
            if route:
                body["provider"] = routing_body(route)
        if self._steers_forced_calls() and is_forced(body) and not forces_tools(model):
            # Last, after the cache breakpoints: the closing message must not move one (forced_choice.steer).
            steer(body)
        return body

    def _steers_forced_calls(self) -> bool:
        """Whether this adapter asks in words for a forced call the model refuses; the key proxy's Messages
        translation does it itself for the Claude login and the Anthropic key."""
        return keyproxy_upstream(self.endpoint.base_url) not in PROXY_TRANSLATED_UPSTREAMS

    async def _steered_after_refusal(self, body: dict[str, Any], response: httpx.Response) -> bool:
        """Whether ``response`` refused ``body``'s forced choice, so ``body`` is now steered and goes again.

        Read here before any failure is recorded: a model learned this way is not a failing endpoint."""
        if response.status_code != 400 or not self._steers_forced_calls() or not is_forced(body):
            return False
        text = (await response.aread()).decode("utf-8", "replace")
        if not learn_from_refusal(body, response.status_code, text):
            return False
        await response.aclose()
        logger.warning("%s refused a forced tool_choice for %s; asking for the call in the prompt from now on", self.endpoint.id, body.get("model"))
        return True

    def accepts_images(self, model: str) -> bool:
        return self._image_loader is not None and bool(self._images_for(model))

    def _picture_loaders(self, model: str) -> tuple[ImageLoader | None, InlineFitter | None]:
        """The loaders one request reads its pictures through: stored ones by reference, each read
        once and fitted to ``model``'s provider, and a tool's inline ones fitted the same way."""
        base = self._image_loader
        fitted = self._fitted_images
        if base is None:
            return None, None
        if fitted is None:
            return _remembering(base), None
        limits = limits_for(model)

        async def load(blob_ref: str) -> tuple[bytes, str]:
            picture = await fitted.fit(blob_ref, lambda: base(blob_ref), limits)
            return picture.data, picture.mime

        async def inline(data: bytes, mime: str) -> tuple[bytes, str]:
            async def stored() -> tuple[bytes, str]:
                return data, mime

            picture = await fitted.fit(None, stored, limits)
            return picture.data, picture.mime

        return _remembering(load), inline

    def _apply_thinking(self, body: dict[str, Any], *, thinking: bool, effort: str, off: bool = False) -> None:
        """Put the run's level on the wire in this endpoint's words, as the level the model really has.

        ``off`` is a caller that must not think at all (a helper's short call, or a run set to no thinking).
        A level the model lacks goes out as the nearest one it has (:mod:`daedalus.providers.effort`), off
        included: a model that cannot stop thinking is sent its lowest level, which is what the app tells
        the operator "off" means there."""
        kind = self.endpoint.kind
        model = str(body.get("model") or "")
        ladder = effort_levels.ladder_for(kind, model)
        # Without thinking and without a word saying off (an absent ``enable_thinking``), a generic endpoint
        # is sent nothing, as before; the template and DeepSeek dialects always say one or the other.
        level = effort if thinking else "off"
        sent = effort_levels.nearest(level, ladder.levels) if ladder is not None else level
        if kind == "llamacpp":
            # The loaded chat template reads these as jinja variables. Sending nothing leaves the
            # template's own default, which for Bonsai is xhigh even when the preset asked for low.
            kwargs = dict(body.get("chat_template_kwargs") or {})
            kwargs["enable_thinking"] = sent != "off"
            if sent != "off":
                kwargs["reasoning_effort"] = sent
                body["reasoning_effort"] = sent
            body["chat_template_kwargs"] = kwargs
            return
        if kind in DEEPSEEK_SHAPED:
            # OpenCode Go passes DeepSeek's fields through unchanged; its other models take the same shape.
            body["thinking"] = {"type": "disabled" if sent == "off" else "enabled"}
            if sent not in ("off", effort_levels.ON):
                body["reasoning_effort"] = sent
        elif kind == "openrouter":
            if sent == "off":
                body["reasoning"] = {"enabled": False}
            elif sent == effort_levels.ON:
                body["reasoning"] = {"enabled": True}
            else:
                body["reasoning"] = {"effort": sent}
            body["usage"] = {"include": True}
        elif kind == "vllm":
            body["chat_template_kwargs"] = {"enable_thinking": sent != "off"}
        elif not thinking and not off:
            return
        elif sent == "off":
            if ladder is None or ladder.family == "claude":
                # A server nothing here knows may refuse a word it does not take. Claude's off is a field of
                # its own for each model, which the key proxy's Messages translation writes from ``none``;
                # leaving it out there leaves Claude thinking.
                if keyproxy_upstream(self.endpoint.base_url) in PROXY_TRANSLATED_UPSTREAMS:
                    body["reasoning_effort"] = "none"
            elif ladder.off_word == "thinking":
                body["thinking"] = {"type": "disabled"}
            else:
                body["reasoning_effort"] = "none"
        elif sent != effort_levels.ON:
            body["reasoning_effort"] = sent

    async def _post(self, body: dict[str, Any], request: LLMRequest | None = None,
                    reservation: str | None = None, route: list[str] | None = None) -> dict[str, Any]:
        """One whole answer. ``route`` is the call's account chain (:meth:`_route`); its first entry is the
        account that answered once this returns, since a move to the next account drops the one before."""
        route = route if route is not None else []
        patience: Patience | None = None
        while True:
            refused: BaseException | httpx.Response | None = None
            try:
                response = await self._client.post(
                    self._url("/chat/completions"), json=body, headers=self._headers(request, route[0] if route else "")
                )
            except httpx.HTTPError as exc:
                if not unreachable(exc):
                    raise self._transport_failure(exc) from exc
                refused = exc
            else:
                if await self._proxy_unreachable(response):
                    refused = response
            if refused is not None:
                patience = patience or self._patience()
                pause = await self._unreachable_pause(request, patience, refused)
                if pause is not None:
                    await self._sleep(pause)
                    continue
                if isinstance(refused, httpx.HTTPError):
                    raise self._transport_failure(refused) from refused
            elif patience is not None:
                await self._answered_again(request, patience)
                patience = None
            if await self._steered_after_refusal(body, response):
                continue
            if request is not None and await self._moved_on(request, response, route):
                continue
            break
        if response.status_code >= 400:
            if request is not None:
                await self._observe_failure(request, reservation, response.status_code, response.text, response.headers, route[0] if route else "")
            self._raise_for_status(response.status_code, response.text, response.headers)
        data = response.json()
        if "error" in data and not data.get("choices"):
            self._raise_stream_error(data["error"])
        return data

    async def _proxy_unreachable(self, response: httpx.Response) -> bool:
        """Whether ``response`` is the key proxy reporting its upstream unreachable. The body is read
        whole for it, which is harmless: such a body is a line of JSON, and an error body is read whole
        anyway before it is raised."""
        if response.status_code != 502:
            return False
        text = (await response.aread()).decode("utf-8", "replace")
        if not proxy_unreachable(502, text):
            return False
        await response.aclose()
        return True

    async def _unreachable_pause(self, request: LLMRequest | None, patience: Patience,
                                 refused: BaseException | httpx.Response) -> float | None:
        """The pause before trying an unreachable endpoint again, or ``None`` when the wait is over.

        Only connect-level failures come here, so another attempt cannot repeat anything: no byte of the
        request reached the model. A stop cancels the task that is sleeping, so it ends the wait at once.
        """
        pause = patience.next_wait()
        what = "HTTP 502 from the key proxy" if isinstance(refused, httpx.Response) else f"{type(refused).__name__}: {refused}"
        if pause is None:
            logger.warning("%s: still unreachable after %.0fs and %d attempt(s) (%s); giving up",
                           self.endpoint.id, patience.elapsed, patience.attempts + 1, what)
            await self._tell_unreachable(request, None)
            return None
        logger.warning("%s: unreachable (%s); trying again in %.1fs (attempt %d, %.0fs waited)",
                       self.endpoint.id, what, pause, patience.attempts + 1, patience.elapsed)
        await self._tell_unreachable(request, pause)
        return pause

    async def _answered_again(self, request: LLMRequest | None, patience: Patience) -> None:
        logger.warning("%s: reachable again after %.1fs and %d attempt(s)", self.endpoint.id, patience.elapsed, patience.attempts + 1)
        await self._tell_unreachable(request, None)

    async def _tell_unreachable(self, request: LLMRequest | None, retry_in: float | None) -> None:
        if self._on_unreachable is None or request is None:
            return
        try:
            await self._on_unreachable(self.endpoint.id, request, retry_in)
        except Exception:  # noqa: BLE001 — the notice is a courtesy to the screen; the wait goes on without it
            logger.warning("could not report %s as unreachable", self.endpoint.id, exc_info=True)

    def _raise_stream_error(self, error: Any) -> None:
        """An error the provider reported inside a 200 (a stream chunk, or the key proxy's assembled body)."""
        if isinstance(error, dict) and error.get("code") == STREAM_TRUNCATED:
            raise LLMProviderError(f"{self.endpoint.id}: {error.get('message') or STREAM_TRUNCATED}",
                                   classified=_verdict("connection", True))
        self._raise_for_status(stream_error_status(error), json.dumps(error))

    def _raise_for_status(self, status: int, text: str, headers: httpx.Headers | None = None) -> None:
        lowered = text.lower()
        if self.endpoint.kind == "llamacpp" and status == 503:
            # No free inference slot and a model which is still loading or waking both answer 503.
            # Rate-limit errors are the core's retryable provider-busy condition, so the existing
            # in-run retry and the host's longer outage recovery do the waiting instead of ending the
            # operator's task.
            raise LLMRateLimitError(f"{self.endpoint.id}: llama.cpp busy: {text[:300]}", classified=_verdict("rate_limit", True))
        if status in (400, 413, 422) and any(m in lowered for m in _CONTEXT_ERROR_MARKERS):
            raise LLMContextWindowExceeded(f"{self.endpoint.id}: {text[:300]}", **context_overflow_sizes(text))
        verdict = classify_failure(status, text)
        if self.endpoint.kind == "openrouter" and status == 404:
            route_gone = refused_route(text)
            if route_gone is not None:
                raise LLMProviderError(f"{self.endpoint.id}: {route_gone}", classified=verdict)
        wait = _retry_after_seconds(headers, text)
        if wait is not None:
            verdict = verdict.model_copy(update={"retry_after_seconds": wait})
        if verdict.reason is ProviderFailureReason.rate_limit:
            raise LLMRateLimitError(f"{self.endpoint.id}: rate limited: {text[:300]}", classified=verdict)
        if verdict.reason is ProviderFailureReason.timeout:
            raise LLMTimeoutError(f"{self.endpoint.id}: HTTP {status}: {text[:300]}", classified=verdict)
        raise LLMProviderError(failure_text(self.endpoint.id, status, text), classified=verdict)

    def _transport_failure(self, exc: httpx.HTTPError) -> LLMProviderError | LLMTimeoutError:
        """A request that never got an answer, with the core's verdict on why.

        A refused, reset or unreachable connection is ``connection``, which moves the run to the next
        model of its fallback chain; it used to be raised bare, and an error without a verdict never
        moves the chain, so a dead endpoint with a healthy fallback ended the run instead.
        """
        verdict = classify_transport_exception(exc)
        if isinstance(exc, httpx.TimeoutException) or (verdict is not None and verdict.reason is ProviderFailureReason.timeout):
            return LLMTimeoutError(f"{self.endpoint.id}: {exc}", classified=verdict or _verdict("timeout", True))
        return LLMProviderError(f"{self.endpoint.id}: transport error: {exc}", classified=verdict)

    def _route(self, request: LLMRequest) -> list[str]:
        """The accounts this call may go out on, first one first; [] where the endpoint has no accounts."""
        if self._accounts is None:
            return []
        obs = request.observability
        return self._accounts.chain(self.endpoint, request.model, obs.session_id if obs is not None else None)

    async def _moved_on(self, request: LLMRequest, response: httpx.Response, route: list[str]) -> bool:
        """Whether ``response`` refused the call for its account's limit and the call now goes to the next one.

        Read before any failure is recorded, like a steered refusal: a refusal another account absorbs is
        that account's rest (:meth:`AccountRouter.limited`), not a failing provider. ``route`` loses its
        first entry, so what is left starts with the account the call goes out on now.

        The request is sent again unchanged. The prompt cache it had on the account before is not where it
        is going: the first answer from the next account reads the whole prompt as new input.
        """
        if self._accounts is None or len(route) < 2 or response.status_code < 400:
            return False
        text = (await response.aread()).decode("utf-8", "replace")
        evidence = failure_evidence(response.status_code, text, response.headers, provider_kind=self.endpoint.kind,
                                    provider_host=(urlsplit(self.endpoint.base_url).hostname or "").lower())
        if evidence.failure_class not in FALLOVER_CLASSES:
            return False
        refused = route.pop(0)
        await response.aclose()
        await self._accounts.limited(self.endpoint, refused, replace(evidence, account=refused))
        logger.warning("%s: account %s refused %s with %s; sending it on account %s", self.endpoint.id, refused, request.model, evidence.failure_class, route[0])
        await self._accounts.switched(self.endpoint, request, refused, route[0], evidence.failure_class)
        return True

    async def _observe_failure(self, request: LLMRequest, reservation: str | None, status: int,
                               text: str, headers: httpx.Headers, account: str = "") -> FailureEvidence:
        evidence = failure_evidence(status, text, headers, provider_kind=self.endpoint.kind,
                                    provider_host=(urlsplit(self.endpoint.base_url).hostname or "").lower())
        if account:
            evidence = replace(evidence, account=account)
        if self._context_refusal is not None and status in (400, 413, 422):
            window = stated_window(text)
            if window:
                try:
                    self._context_refusal(self.endpoint.id, request.model, window)
                except Exception:  # noqa: BLE001 — learning the window is a side effect; the refusal is the error
                    logger.exception("could not record the context window %s stated for %s", window, request.model)
        routing = self.endpoint.kind == "openrouter" and status == 404 and refused_route(text) is not None
        if self._route_refusal is not None and routing:
            try:
                self._route_refusal(self.endpoint.id, request.model)
            except Exception:  # noqa: BLE001 — marking the model is a side effect; the refusal is the error
                logger.exception("could not record the refused route of %s", request.model)
        if self._model_refusal is not None and not routing:
            # A route refused by OpenRouter's provider choice is the choice's fault, not the model's.
            try:
                self._model_refusal(self.endpoint.id, request.model, status, text)
            except Exception:  # noqa: BLE001 — marking the model is a side effect; the refusal is the error
                logger.exception("could not record the refusal of %s", request.model)
        if self._admission is not None and hasattr(self._admission, "failure"):
            try:
                await self._admission.failure(self.endpoint, request, reservation, evidence)
            except Exception:  # noqa: BLE001 — the provider refusal remains the user's primary error
                logger.exception("could not retain a provider failure observation for %s", self.endpoint.id)
        return evidence

    def _url(self, path: str) -> str:
        return self.endpoint.base_url.rstrip("/") + path

    async def probe_models(self, timeout: httpx.Timeout) -> httpx.Response:
        """One read of this endpoint's model list, sent as a request is: through this adapter's client
        (its TLS context, no redirects) with its headers and its key, to the address a completion uses.

        The listing is the cheapest call every kind of endpoint answers, which costs nothing and lets the
        operator know that the address, the key and the network all work before a run finds out."""
        return await self._client.get(self._url("/models"), headers=self._headers(), timeout=timeout)

    def _headers(self, request: LLMRequest | None = None, account: str = "") -> dict[str, str]:
        # The key proxy meters calls that do not carry this mark (a shell's curl); the bot records its own.
        headers = {"content-type": "application/json", "x-daedalus-metered": "1", **self.endpoint.extra_headers, **account_header(account)}
        if self.endpoint.api_key:
            headers["authorization"] = f"Bearer {self.endpoint.api_key}"
        if self.endpoint.kind == "opencode":
            # The gateway routes and caches by conversation: one stable id per session, and a client name.
            headers["user-agent"] = f"daedalus/{__version__}"
            obs = request.observability if request is not None else None
            session = (obs.session_id if obs is not None else None) or (obs.run_id if obs is not None else None)
            headers["x-opencode-session"] = session or self.endpoint.id
        if takes_conversation_header(self.endpoint):
            obs = request.observability if request is not None else None
            conversation = CACHE_ROUTING.get() or (obs.session_id if obs is not None else None) or (obs.run_id if obs is not None else None)
            # No fallback to a fixed value: one id shared by every caller would pin them all to one server.
            if conversation:
                headers["x-grok-conv-id"] = conversation
        return headers

    def _close_tools(
        self, open_tools: dict[int, dict[str, Any]], finish_reason: str
    ) -> list[ProviderDelta]:
        out: list[ProviderDelta] = []
        for index in sorted(open_tools):
            slot = open_tools[index]
            if not slot["started"]:
                slot["started"] = True
                out.append(
                    ProviderDelta(
                        kind=ProviderDeltaKind.tool_use_start,
                        tool_call_id=slot["id"],
                        tool_name=slot["name"] or "unknown",
                    )
                )
            raw_args = slot["args"]
            try:
                json.loads(raw_args or "{}")
                # A call with no arguments at all in an answer the cap cut is the call it cut.
                partial = finish_reason == "length" and not raw_args.strip()
            except json.JSONDecodeError:
                partial = True
            out.append(
                ProviderDelta(
                    kind=ProviderDeltaKind.tool_use_stop,
                    tool_call_id=slot["id"],
                    tool_name=slot["name"] or "unknown",
                    tool_input_final=parse_json_arguments(raw_args),
                    is_block_end=True,
                    # A cut call under any finish but an ordinary stop goes to the core's output-cap
                    # recovery, which never dispatches it. Reading only "length" here let a cut call
                    # under a tool-use finish run with its braces repaired: the core's truncated-call
                    # policy looks only at a stop, and nothing looked at a tool-use finish.
                    truncated_by_output_cap=partial and (finish_reason == "length" or (finish_reason != "stop" and arguments_cut(raw_args))),
                    args_partial_truncated=partial,
                )
            )
        open_tools.clear()
        return out

    async def _admit(self, request: LLMRequest, body: dict[str, Any]) -> str | None:
        if self._admission is None:
            return None
        return await self._admission.start(self.endpoint, request, body)

    async def _interrupted(self, reservation: str | None) -> None:
        if reservation is not None:
            assert self._admission is not None
            await self._admission.interrupted(reservation, "the request ended without a settled usage observation")

    async def _record_usage(
        self,
        request: LLMRequest,
        purpose: str,
        raw: dict[str, Any],
        normalized: dict[str, Any],
        started: float,
        reservation: str | None = None,
        *,
        timing: CallTiming | None = None,
        account: str = "",
        finish_reason: str = "",
    ) -> float | None:
        """Price the call and book it. ``timing`` is a streamed call's clock; a call answered whole has
        none, since its first byte is its whole answer and ``duration_ms`` already says how long that
        took: counted as a first token, it would sit in the provider's medians as a minute-long start."""
        model = request.model
        cost: float | None = None
        if reservation is not None:
            assert self._admission is not None
            cost = await self._admission.cost(reservation, raw, normalized)
        elif self.endpoint.kind == "llamacpp":
            # This is inference on the operator's own hardware, not a hosted token sale. Recording
            # zero rather than an unknown price keeps the usage ledger complete while ensuring every
            # spending cap treats the call as free.
            cost = 0.0
        elif self.endpoint.plan_for(model):
            # The plan is paid for up front: a call spends its allowance, not money. A gateway that
            # reports a list-price cost in the usage would otherwise book that as dollars charged.
            cost = 0.0
        elif raw.get("cost") is not None:
            cost = float(raw["cost"])
        else:
            pricing = self.endpoint.pricing_for(model)
            if pricing is not None and complete_usage(raw):
                cost = pricing.cost(normalized)
        normalized["cost_usd"] = cost
        if self._usage_sink is not None:
            obs = request.observability
            if obs is not None and obs.call_category in ("assist", "memory", "atlas") and obs.call_purpose:
                # A helper around the operator's messages (the next-message guess, the goal's judge,
                # meeting notes) and memory's own calls (the background pass, the classifier, the edit
                # in words) are booked under their own names, so Usage shows what each one costs apart
                # from the runs, and a daily cap can be summed from the ledger. Atlas's calls likewise: an
                # import's compiling was booked as plain "text", so nothing said the money went to the wiki.
                purpose = obs.call_purpose
            elif purpose == "stream" and obs is not None and obs.call_category == "compaction":
                # The host streams its summaries, and a 'stream' row is what the session's prompt size is
                # read from: a summary of a 30k-token part booked as one made the next check see a
                # session of 30k tokens.
                purpose = "compaction"
            first_byte_ms, first_token_ms, rate = timing.measures(normalized) if timing is not None else (None, None, None)
            await self._usage_sink.record(
                UsageRecord(
                    provider_id=self.endpoint.id,
                    model=model,
                    purpose=purpose,
                    # Why the call stopped rides with the usage it reported, so a call listed as slow, short
                    # or huge says whether it ended on its own, on a tool call, or at the output cap.
                    raw={**raw, "finish_reason": finish_reason} if finish_reason else raw,
                    normalized=normalized,
                    cost_usd=cost,
                    duration_ms=int((time.monotonic() - started) * 1000),
                    run_id=obs.run_id if obs else None,
                    session_id=obs.session_id if obs else None,
                    inference_reservation_id=reservation,
                    first_byte_ms=first_byte_ms,
                    first_token_ms=first_token_ms,
                    output_tokens_per_second=rate,
                    account=account,
                    effort=requested_effort(request.extra or {}),
                )
            )
        if account and self._accounts is not None:
            obs = request.observability
            await self._accounts.served(self.endpoint, account, obs.session_id if obs is not None else None)
        return cost


def normalize_usage(raw: dict[str, Any]) -> dict[str, Any]:
    """Map every OpenAI-compatible usage shape onto the keys the core reads.

    ``input_tokens`` is the whole prompt with the cached part inside it, which the core's hit rate
    (``cache_read / input``) and every price (``fresh = input - cache_read``) read. An OpenAI-shaped
    ``prompt_tokens`` already is that, whichever field names the cache (DeepSeek's
    ``prompt_cache_hit_tokens``, ``prompt_tokens_details.cached_tokens``, or a gateway's
    ``cache_read_input_tokens`` beside it). An Anthropic-shaped count, with no ``prompt_tokens`` and
    the cache in ``cache_read_input_tokens`` or ``cache_creation_input_tokens``, leaves the cache out
    of ``input_tokens``, so it is summed up to the whole prompt: read as it came, the cached part was
    charged nothing at the input rate and then subtracted from the fresh part again."""
    prompt = int(raw.get("prompt_tokens") or raw.get("input_tokens") or 0)
    completion = int(raw.get("completion_tokens") or raw.get("output_tokens") or 0)
    details = raw.get("prompt_tokens_details") or {}
    cache_hit = int(
        raw.get("prompt_cache_hit_tokens")
        or details.get("cached_tokens")
        or raw.get("cache_read_input_tokens")
        or 0
    )
    cache_write = int(raw.get("cache_creation_input_tokens") or 0)
    if "prompt_tokens" not in raw and ("cache_read_input_tokens" in raw or "cache_creation_input_tokens" in raw):
        prompt += int(raw.get("cache_read_input_tokens") or 0) + cache_write
    completion_details = raw.get("completion_tokens_details") or {}
    reasoning = int(completion_details.get("reasoning_tokens") or 0)
    return {
        "input_tokens": prompt,
        "output_tokens": completion,
        "cache_read_tokens": cache_hit,
        "cache_read_input_tokens": cache_hit,
        "cache_creation_input_tokens": cache_write,
        "reasoning_tokens": reasoning,
        "total_tokens": int(raw.get("total_tokens") or prompt + completion),
    }


def _map_finish(reason: str | None) -> Any:
    mapping = {
        "stop": "stop",
        "tool_calls": "tool_use",
        "function_call": "tool_use",
        "tool_use": "tool_use",
        "length": "length",
        "content_filter": "content_filter",
    }
    return mapping.get(reason or "stop", "stop")


def _message_text(data: dict[str, Any]) -> str:
    choices = data.get("choices") or []
    if not choices:
        return ""
    message = choices[0].get("message") or {}
    content = message.get("content")
    if isinstance(content, list):
        return "".join(part.get("text", "") for part in content if isinstance(part, dict))
    return content or ""


_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)


def parse_json_text(text: str) -> dict[str, Any] | None:
    """Parse a JSON object from model output, stripping code fences and prose."""
    candidates = [text.strip()]
    candidates.extend(m.group(1).strip() for m in _FENCE_RE.finditer(text))
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        candidates.append(text[start : end + 1])
    for candidate in candidates:
        if not candidate:
            continue
        try:
            value = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    return None


def _remembering(loader: ImageLoader) -> ImageLoader:
    """``loader`` for one request, reading each picture once: measured for the window, then sent."""
    loaded: dict[str, tuple[bytes, str]] = {}

    async def load(blob_ref: str) -> tuple[bytes, str]:
        if blob_ref not in loaded:
            loaded[blob_ref] = await loader(blob_ref)
        return loaded[blob_ref]

    return load


async def _after(first: str | None, rest: AsyncIterator[str]) -> AsyncIterator[str]:
    """``first`` (the line the watchdog already read; ``None`` for a body that ended empty), then ``rest``."""
    if first is None:
        return
    yield first
    async for line in rest:
        yield line


async def _sse_data(lines: AsyncIterator[str]) -> AsyncIterator[str | None]:
    """Yield the ``data:`` payload of each SSE event, and ``None`` for each comment line.

    A comment carries no data but is the only sign of life some upstreams give while they think.
    """
    buffer: list[str] = []
    async for line in lines:
        if line == "":
            if buffer:
                yield "\n".join(buffer)
                buffer = []
            continue
        if line.startswith(":"):
            yield None
            continue
        if line.startswith("data:"):
            buffer.append(line[5:].lstrip())
    if buffer:
        yield "\n".join(buffer)


__all__ = [
    "CACHE_ROUTING",
    "ImageLoader",
    "ModelPricing",
    "OpenAICompatibleProvider",
    "ProviderEndpoint",
    "UsageRecord",
    "UsageSink",
    "normalize_usage",
    "parse_json_text",
]
