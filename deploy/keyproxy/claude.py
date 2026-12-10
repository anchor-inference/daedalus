"""Claude Code login as a key-proxy upstream, and the translation the Anthropic API key shares with it.

The CLI stores OAuth tokens in ``~/.claude/.credentials.json``. This module
reads them, refreshes them the way the CLI does (and writes the new pair back
so the CLI keeps working), and translates OpenAI chat completions into
Anthropic ``/v1/messages`` using the CLI's identity headers and system prefix.

The ``anthropic`` upstream (the operator's API key) goes through the same translation without the CLI's
identity. Its first version forwarded chat completions to Anthropic's OpenAI-compatible endpoint, which
takes no ``cache_control`` and caches nothing: every step of an agent run paid the whole prompt again at
the full input price, about ten times what the same run cost with the cache, and the first day of use spent
the daily cap on two sessions. That endpoint also ignores ``reasoning_effort``.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import clients
import hashing
import httpx
import tool_changes
from subscriptions import (
    KEEPALIVE,
    TOOL_IMAGES_CARRIER_HEADER,
    SubscriptionError,
    _write_json,
    failure_chunk,
    truncated_chunk,
)

logger = logging.getLogger("keyproxy.claude")

CLAUDE_API = "https://api.anthropic.com"
CLAUDE_TOKEN_URL = "https://platform.claude.com/v1/oauth/token"
CLAUDE_CLIENT_ID = "9d1c250a-e61b-44d9-88ed-5944d1962f5e"
# The refresh exactly as Claude Code 2.1.340 sends it, read off the wire: a JSON body naming the scopes,
# posted from its axios client, whose own User-Agent it keeps. The token endpoint answers a refresh that
# says ``claude-code/<version>`` (or a browser) with a 429 rate_limit_error whatever the token, while the
# same request under the axios agent is served; the old form-encoded refresh to claude.ai under the
# claude-code agent failed this way on every expiry, and the run died with "token refresh failed: HTTP 429".
CLAUDE_REFRESH_AGENT = "axios/1.15.2"
CLAUDE_REFRESH_SCOPES = "user:profile user:inference user:sessions:claude_code user:mcp_servers user:file_upload user:plugins"
CLAUDE_ENTRYPOINT = os.environ.get("KEYPROXY_CLAUDE_ENTRYPOINT", "sdk-cli")
# The server refuses models to CLI versions it considers too old: a stale version answers every request
# with a 400 invalid_request_error (claude_code_version_too_old), not with a degraded reply. The version,
# the SDK and runtime it reports and its fixed betas are a profile in clients.py, read on every call, so
# an update from the app holds from the next request; KEYPROXY_CLAUDE_CLI_VERSION still pins the version.
# The CLI's attribution stamp: sha256(salt + three characters of the first user text + version)[:3].
# A fixed "9d8" belonged to 2.1.270. KEYPROXY_CLAUDE_VERSION_HASH still pins one stamp for every call.
_ATTRIBUTION_SALT = "59cf53e54c78"
_ATTRIBUTION_INDEXES = (4, 7, 20)
# The betas in the order Claude Code 2.1.337 assembles them for a subscriber's main loop. The list is
# conditional: ``claude-code`` is not sent for Haiku, the effort beta only when an effort is on the wire,
# ``advanced-tool-use`` only when tools are deferred behind tool search, and ``cache-diagnosis`` only
# when the request carries a ``diagnostics`` object. ``request_betas`` filters the profile's list with
# those rules, so a profile updated from the release feed cannot send a beta whose body is missing.
_BETA_EFFORT = "effort-2025-11-24"
_BETA_CACHE_TTL = "extended-cache-ttl-2025-04-11"
_BETA_TOOL_SEARCH = "advanced-tool-use-2025-11-20"
_BETA_CACHE_DIAGNOSIS = "cache-diagnosis-2026-04-07"
_BETA_PER_TURN = "per-turn-control-2026-07-01"
_BETA_MID_TOOL_CHANGES = "mid-conversation-tool-changes-2026-07-01"
_BETA_TOOL_PROVENANCE = "tool-provenance-2026-10-26"
_BETA_PROMPT_CACHE_SCOPE = "prompt-caching-scope-2026-01-05"
_BETA_MID_SYSTEM = "mid-conversation-system-clear-at-2026-08-21"
# The body attestation the CLI writes into its billing block. The CLI computes it with xxHash64 over a
# normalized view of the final body; the JS bundle carries only the ``cch=00000`` placeholder, so the
# value is produced here. The seed and the normalization are the ones CLIProxyAPI reverse-engineered and
# this proxy verified against a real 2.1.337 request (``cch=49a94`` for that body).
CCH_SEED = 0x4D659218E32A3268
CCH_ZERO = "00000"
_CCH_EXCLUDED_KEYS = frozenset({"max_tokens", "fallbacks", "fallback_credit_token"})


def _no_device_id() -> str:
    return ""


_device_id_read: Any = _no_device_id
"""Supplied by the proxy: reads KEYPROXY_CLAUDE_DEVICE_ID from the keys file, not only the environment."""


def configure_device_id(read: Any) -> None:
    """Let the proxy read a device id that was persisted in its keys file, the one file it may write."""
    global _device_id_read
    _device_id_read = read


CLAUDE_IDENTITY = "You are a Claude agent, built on Anthropic's Claude Agent SDK."
CLAUDE_FALLBACK_MODELS = (
    "claude-haiku-4-5-20251001",
    "claude-haiku-5-5",
    "claude-sonnet-5",
    "claude-sonnet-5-5",
    "claude-opus-5",
    "claude-opus-5-5",
    "claude-fable-5-1",
)
REFRESH_SKEW_SECONDS = 300
EFFORT_BUDGET = {"low": 2048, "medium": 8192, "high": 16384, "xhigh": 31999, "max": 63999}
"""The thinking budget each level asks of a model that still takes one. Max used to be 31,999 like xhigh,
which made the top two levels the same request."""
EFFORTS = ("low", "medium", "high", "xhigh", "max")
EFFORT_LEVELS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("claude-opus-4-6", ("low", "medium", "high", "max")),
    ("claude-sonnet-4-6", ("low", "medium", "high", "max")),
    ("claude-opus-4-5", ("low", "medium", "high")),
    ("claude-opus-4-1", ()),
    ("claude-opus-4-0", ()),
    ("claude-sonnet-4-5", ()),
    ("claude-sonnet-4-0", ()),
    ("claude-haiku-4-5", ()),
    ("claude-3-", ()),
    ("claude-", EFFORTS),
)
"""The ``output_config.effort`` levels each model takes, as Anthropic's effort table lists them; the first
prefix that matches wins. Empty is a model with no effort parameter, whose level is its thinking budget.

The bot sends a level the model has already (``daedalus/providers/effort.py``, held to this table by a
test), but this proxy also serves other callers: a level the model lacks is sent as the nearest one it
has, the higher of two equally near, rather than refused with a 400. Only Opus 4.8 and the Fable, Opus 5
and Sonnet 5 lines were listed before, so Haiku 5.5 and Opus 4.7 got no effort at all and thought at
their default whatever the level, and xhigh went to Sonnet 4.6, which has no xhigh."""
OUTPUT_LIMITS = (
    ("claude-haiku-4-5", 64_000),
    ("claude-3-", 8_192),
    ("claude-", 128_000),
)
"""The most a reply may be, per model family, as Anthropic documents it: 128k for every current Opus,
Sonnet, Haiku and Fable, 64k for Haiku 4.5. The first prefix that matches wins.

A flat 32,000 used to clamp every request here, below what the models take and below what the operator
set: a preset raised to 64k still went out at 32k, and a large Write was cut at the 32,000th token with
nothing saved. The caller's number is passed on as asked, and only a number above the family's limit is
lowered to it, since the API refuses one."""

DEFAULT_OUTPUT = 64_000
"""What a request that names no ``max_tokens`` gets; the CLI's streaming default for the current models."""


def output_limit(model: str) -> int:
    """The documented reply cap for ``model``; an id this table does not know is not clamped at all."""
    for prefix, limit in OUTPUT_LIMITS:
        if model.startswith(prefix):
            return limit
    return 1_000_000
CACHE_CONTROL = {"type": "ephemeral", "ttl": "1h"}
"""Anthropic prompt-cache marker. Prefix order is tools → system → messages; at most four per request.

The hour, on the keyed route too, where a cache write costs twice the input price rather than 1.25 times
for five minutes. Every request writes only what was added since the previous one, so the premium is paid
on a few thousand tokens a step; an operator who answers after more than five minutes would otherwise have
the whole transcript written again, which on a 100k-token Opus conversation is about $0.50 where the hour's
read is $0.02."""
CACHE_CONTROL_GLOBAL = {"type": "ephemeral", "ttl": "1h", "scope": "global"}
"""The caller's system block in the login shape: the same bytes in every conversation, so the CLI scopes it globally."""
CACHE_ANCHOR_STRIDE = 16
"""Messages between moves of the mid-history cache anchor; see ``_anchor_index``."""
# Sent whenever thinking is on, as the CLI does. keep="all" clears nothing: it pins the server to keeping
# every earlier thinking block the request replays rather than whatever its default for the model is, so
# the prefix never changes under the cache.
_KEEP_THINKING_EDIT = {"type": "clear_thinking_20251015", "keep": "all"}
_UNCACHABLE_BLOCKS = frozenset({"thinking", "redacted_thinking"})
# The models Claude Code still asks for a fixed thinking budget; every other model gets adaptive thinking,
# where the effort alone sets how much it thinks. Read off the CLI's own rule (2.1.309).
_BUDGET_THINKING_MODELS = ("claude-opus-4-0", "claude-opus-4-1", "claude-opus-4-5", "claude-sonnet-4-0", "claude-sonnet-4-5", "claude-haiku-4-5")
REASONING_FORMAT = "anthropic-claude-v1"
"""The ``format`` of a ``reasoning_details`` entry holding one Claude ``thinking`` or ``redacted_thinking`` block.

OpenRouter's name for Anthropic reasoning carried through a chat completion. The bot keeps the entries on
the assistant message and sends them back unchanged, and only this module reads inside one: ``index`` is
the block's position in the turn's content and ``text_offset`` how much of the turn's text came before it,
which is what puts the block back exactly where the model wrote it (:func:`_assistant_content`)."""
# What the server says when a replayed thinking block was signed over a different conversation prefix
# (an account the preserved-thinking check is enforced on, after the history was edited), and the header
# that names the first such block. Claude Code matches the same two phrases and reads the same header.
_PREFIX_LOCK_PHRASES = ("not created in this conversation", "bound to a different conversation")
PREFIX_MISMATCH_HEADER = "anthropic-thinking-prefix-mismatch"
# The models that refuse a forced ``tool_choice`` (``any`` or one named tool) with a 400, whatever the
# thinking setting: the newest Opus and Sonnet and the Fable and Mythos 5.1 line. The bot's loop forces a
# tool when a run owes a call (a precondition, a read-back, the terminal answer), and each such step came
# back as that 400 on both the login and the key. The list only saves the first refusal: a model missing
# from it is learned from the refusal itself (:func:`forced_choice_refused`) and steered from then on.
_UNFORCEABLE_MODELS = ("claude-opus-5-5", "claude-sonnet-5-5", "claude-fable-5-1", "claude-mythos-5-1")
# The refusal reads 'tool_choice: type "tool" and "any" are not supported for this model.'; matched on the
# two parts without quotes, because the body arrives as JSON and the quotes in it come escaped.
_FORCED_CHOICE_REFUSAL = ("tool_choice", "are not supported for this model")
_learned_unforceable: set[str] = set()


@dataclass(frozen=True)
class ClaudeIdentity:
    """The identity the CLI binds to one Messages request, without which the request reads as a replay."""

    device_id: str
    account_uuid: str
    session_id: str
    prompt_id: str
    request_id: str
    prompt_index: int = 0
    turn_index: int = 1
    turn_origin: str = "sdk"


def _hex64(value: str) -> bool:
    return bool(re.fullmatch(r"[0-9a-f]{64}", value or ""))


def claude_device_id(account_uuid: str = "") -> str:
    """The install id the CLI sends as ``device_id``: the CLI's own ``userID`` when it can be read.

    ``~/.claude.json`` holds a random 32-byte ``userID``; the same value rides on ``metadata.user_id`` and
    on every first-party telemetry event, so reusing it keeps an inference session attached to the device
    the operator's CLI already is. The proxy does not mount that file by default (a bind of a missing file
    would be a directory); ``KEYPROXY_CLAUDE_DEVICE_ID``, or a readable ``KEYPROXY_CLAUDE_CONFIG``, supplies
    it where the file is mounted. Without one the proxy persists one random install id in its keys file;
    a new device id for every call would be a louder signal than a device id the CLI never used.
    """
    override = os.environ.get("KEYPROXY_CLAUDE_DEVICE_ID", "").strip()
    if _hex64(override):
        return override
    candidates = [os.environ.get("KEYPROXY_CLAUDE_CONFIG", "").strip(), str(Path.home() / ".claude.json")]
    for candidate in candidates:
        if not candidate:
            continue
        try:
            config = json.loads(Path(candidate).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        found = str(config.get("userID") or "") if isinstance(config, dict) else ""
        if _hex64(found):
            return found
    try:
        persisted = str(_device_id_read() or "").strip()
    except Exception:  # noqa: BLE001 — a broken reader is a missing id, not a failed request
        persisted = ""
    if _hex64(persisted):
        return persisted
    # A stable per-account value, not a per-container one: a Docker hostname changes on every recreate,
    # and a device id that changes with it is a new device every time the proxy is restarted.
    seed = f"daedalus-keyproxy:claude:{account_uuid or 'default'}"
    return hashlib.sha256(seed.encode()).hexdigest()


def first_user_text(body: dict[str, Any]) -> str:
    """The first text a user message carries, as the attribution stamp and the session id read it."""
    for message in body.get("messages") or []:
        if not isinstance(message, dict) or message.get("role") != "user":
            continue
        content = message.get("content")
        if isinstance(content, str) and content:
            return content
        for block in content or []:
            if isinstance(block, dict) and block.get("type") == "text" and str(block.get("text") or ""):
                return str(block["text"])
    return ""


def claude_session_id(account: str, text: str) -> str:
    """A stable per-conversation UUID in the shape the CLI's ``randomUUID`` produces.

    A real CLI session is one UUID for the life of a conversation. The proxy serves many conversations
    through one process and is given no conversation id by older hosts, so the first user text is the
    stable part of the conversation that survives every later turn; a random id per request would not be
    something the CLI ever sends.
    """
    digest = hashlib.sha256((text or "").encode()).hexdigest()
    value = uuid.uuid5(uuid.NAMESPACE_URL, f"daedalus-keyproxy:claude:{account or 'default'}:{digest}")
    # A v5 UUID is visibly not the v4 the CLI's randomUUID produces; keep the deterministic value but
    # present the version and variant bits a v4 UUID carries.
    raw = bytearray(value.bytes)
    raw[6] = (raw[6] & 0x0F) | 0x40
    raw[8] = (raw[8] & 0x3F) | 0x80
    return str(uuid.UUID(bytes=bytes(raw)))


def claude_metadata(identity: ClaudeIdentity) -> dict[str, str]:
    """The ``metadata`` object the CLI sends: one JSON string, not an object."""
    return {
        "user_id": json.dumps(
            {
                "device_id": identity.device_id,
                "account_uuid": identity.account_uuid,
                "session_id": identity.session_id,
            },
            separators=(",", ":"),
            ensure_ascii=False,
        )
    }


def _normalized_cch(value: Any) -> Any:
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if key in _CCH_EXCLUDED_KEYS:
                continue
            out[key] = "" if key == "model" and isinstance(item, str) else _normalized_cch(item)
        return out
    if isinstance(value, list):
        return [_normalized_cch(item) for item in value]
    return value


def cch_digits(payload: dict[str, Any]) -> str:
    """The five hex digits of the billing block's body attestation for ``payload``.

    The hash is over the body as the CLI views it: the five cch digits are zeroes, every string value of a
    key named ``model`` is empty, and dispatch-only members are left out. It is computed from the same
    compact JSON the request is sent as, not from a second serialization with different whitespace.
    """
    unsigned = json.loads(json.dumps(payload, ensure_ascii=False))
    system = unsigned.get("system")
    if isinstance(system, list) and system and isinstance(system[0], dict):
        text = str(system[0].get("text") or "")
        system[0]["text"] = re.sub(r"cch=[0-9a-f]{5}", f"cch={CCH_ZERO}", text, count=1)
    normalized = json.dumps(_normalized_cch(unsigned), separators=(",", ":"), ensure_ascii=False).encode()
    return f"{hashing.xxh64(normalized, CCH_SEED) & 0xFFFFF:05x}"


def sign_messages_payload(payload: dict[str, Any]) -> bytes:
    """The exact bytes of a login Messages request, with the billing block's cch filled in.

    The bytes returned are the bytes sent. The hash covers a normalized view of the same object, so no
    field may be added or reserialized between this call and the request.
    """
    system = payload.get("system")
    if isinstance(system, list) and system and isinstance(system[0], dict):
        text = str(system[0].get("text") or "")
        digits = cch_digits(payload)
        system[0]["text"] = re.sub(r"cch=[0-9a-f]{5}", f"cch={digits}", text, count=1)
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode()


def _profile_betas() -> list[str]:
    """The fixed beta list in force, in the order clients.py carries it."""
    return [beta.strip() for beta in str(clients.profile("claude")["betas"]).split(",") if beta.strip()]


def _filtered_betas(payload: dict[str, Any] | None = None) -> list[str]:
    """The profile's betas with the ones whose body feature is absent left out.

    A beta names a body shape. Sending ``advanced-tool-use`` without deferred tools, or
    ``cache-diagnosis`` without ``diagnostics``, is a combination no CLI release produces; the profile
    may add newly measured betas, and this filter keeps it from sending them with a body that cannot
    carry their meaning.
    """
    payload = payload or {}
    model = str(payload.get("model") or "")
    tools = payload.get("tools") or []
    tool_search = any(isinstance(tool, dict) and (tool.get("name") in ("ToolSearch", "DeferredToolPlaceholder") or tool.get("defer_loading")) for tool in tools)
    # A system message that only adds or removes tools is the inline-tools beta's body (added below),
    # not the clear-at one's.
    mid_system = any(isinstance(message, dict) and message.get("role") == "system" and not tool_changes.only_changes(message) for message in payload.get("messages") or [])
    effort = isinstance(payload.get("output_config"), dict) and "effort" in payload["output_config"]
    diagnostics = "diagnostics" in payload
    out: list[str] = []
    for beta in _profile_betas():
        if beta == _BETA_TOOL_SEARCH and not tool_search:
            continue
        if beta == _BETA_MID_SYSTEM and not mid_system:
            continue
        if beta == _BETA_CACHE_DIAGNOSIS and not diagnostics:
            continue
        if beta == _BETA_EFFORT and not effort:
            continue
        # These describe features this proxy does not put on the wire: per-turn control, a tool set
        # changed by reference to tools declared deferred up front (the proxy changes it by value, under
        # tool_changes.BETA), and provenance on a tool call. A profile measured from the CLI's own agent
        # loop carries them because that loop uses the features; sending them without the body fields
        # would be the same impossible combination as a new UA with old betas.
        if beta in (_BETA_PER_TURN, _BETA_MID_TOOL_CHANGES):
            continue
        if beta == _BETA_TOOL_PROVENANCE and not tools:
            continue
        if beta == "claude-code-20250219" and "haiku" in model:
            continue
        out.append(beta)
    if effort and _BETA_EFFORT not in out:
        before = next((index for index, beta in enumerate(out) if beta in ("thinking-binding-controls-2026-08-01", _BETA_CACHE_TTL)), len(out))
        out.insert(before, _BETA_EFFORT)
    if diagnostics and _BETA_CACHE_DIAGNOSIS not in out:
        out.append(_BETA_CACHE_DIAGNOSIS)
    if tool_changes.carries_changes(payload) and tool_changes.BETA not in out:
        out.append(tool_changes.BETA)
    return out


def claude_betas() -> str:
    """The betas the login route sends for a request with no effort and no special body features."""
    return ",".join(_filtered_betas())


def _user_agent(version: str) -> str:
    return f"claude-cli/{version} (external, {CLAUDE_ENTRYPOINT})"


def _cli_headers(identity: ClaudeIdentity | None = None, *, retry_count: int = 0) -> dict[str, str]:
    """The CLI's inference headers; per-request identity headers only when an identity is passed."""
    current = clients.profile("claude")
    headers = {
        "User-Agent": _user_agent(current["version"]),
        "x-app": "cli",
        "anthropic-version": "2023-06-01",
        "anthropic-beta": claude_betas(),
        "anthropic-dangerous-direct-browser-access": "true",
        "X-Stainless-Lang": "js",
        "X-Stainless-OS": str(current.get("stainless_os") or "Linux"),
        "X-Stainless-Arch": str(current.get("stainless_arch") or "x64"),
        "X-Stainless-Package-Version": current["stainless_package_version"],
        "X-Stainless-Runtime": "node",
        "X-Stainless-Runtime-Version": current["stainless_runtime_version"],
        "X-Stainless-Retry-Count": str(max(0, retry_count)),
        "X-Stainless-Timeout": "600",
    }
    if identity is not None:
        headers.update(
            {
                "X-Claude-Code-Session-Id": identity.session_id,
                "x-claude-1p-request-class": "main",
                "x-claude-code-prompt-id": identity.prompt_id,
                "x-claude-code-request-class": "main",
                "x-claude-code-sandy-plover": "[]",
                "x-client-request-id": identity.request_id,
            }
        )
    return headers


_HEADER_CASE = {
    "accept": "Accept",
    "accept-encoding": "Accept-Encoding",
    "authorization": "Authorization",
    "connection": "Connection",
    "content-type": "Content-Type",
    "user-agent": "User-Agent",
    "x-claude-code-session-id": "X-Claude-Code-Session-Id",
    "x-stainless-arch": "X-Stainless-Arch",
    "x-stainless-lang": "X-Stainless-Lang",
    "x-stainless-os": "X-Stainless-OS",
    "x-stainless-package-version": "X-Stainless-Package-Version",
    "x-stainless-retry-count": "X-Stainless-Retry-Count",
    "x-stainless-runtime": "X-Stainless-Runtime",
    "x-stainless-runtime-version": "X-Stainless-Runtime-Version",
    "x-stainless-timeout": "X-Stainless-Timeout",
}
_HEADER_ORDER = (
    "Accept",
    "Authorization",
    "Content-Type",
    "User-Agent",
    "X-Claude-Code-Session-Id",
    "X-Stainless-Arch",
    "X-Stainless-Lang",
    "X-Stainless-OS",
    "X-Stainless-Package-Version",
    "X-Stainless-Retry-Count",
    "X-Stainless-Runtime",
    "X-Stainless-Runtime-Version",
    "X-Stainless-Timeout",
    "anthropic-beta",
    "anthropic-dangerous-direct-browser-access",
    "anthropic-version",
    "x-app",
    "x-claude-1p-request-class",
    "x-claude-code-prompt-id",
    "x-claude-code-request-class",
    "x-claude-code-sandy-plover",
    "x-client-request-id",
    "Accept-Encoding",
    "Connection",
)


def order_headers(headers: dict[str, str]) -> dict[str, str]:
    """The CLI's header case and order, as far as an HTTP/1.1 client can hold them.

    ``httpx`` preserves a supplied name's case and insertion order, but its own default headers
    (``host``, ``accept-encoding``, ``connection``) are prepended lower-cased. Setting the two we can
    own explicitly keeps their canonical case and places them where the CLI puts them; the order of
    the rest is the order real 2.1.337 requests carried.
    """
    canonical = {_HEADER_CASE.get(name.lower(), name): value for name, value in headers.items()}
    canonical.setdefault("Accept-Encoding", "gzip, deflate, br, zstd")
    canonical.setdefault("Connection", "keep-alive")
    ordered = {name: canonical.pop(name) for name in _HEADER_ORDER if name in canonical}
    ordered.update(canonical)
    return ordered


def _billing_header(user_text: str, identity: ClaudeIdentity) -> str:
    version = clients.version("claude")
    return (
        f"x-anthropic-billing-header: cc_version={version}.{attribution_hash(user_text, version)}; "
        f"cc_entrypoint={CLAUDE_ENTRYPOINT}; cch={CCH_ZERO}; cc_prompt_id={identity.prompt_id}; "
        f"cc_turn_origin={identity.turn_origin}; cc_prompt_index={identity.prompt_index}; "
        f"cc_turn_index={identity.turn_index};"
    )


def attribution_hash(text: str, version: str | None = None) -> str:
    """The three hex characters Claude Code writes after ``cc_version``.

    Taken from the CLI (2.1.278, unchanged through 2.1.310): the salt, the characters at indexes 4, 7 and 20 of the
    first user text (``0`` when the text is shorter), then the CLI version. A missing
    character is ``0``, not omitted, which is what makes a short prompt still stamp. The CLI reads the
    first text block of the first user message that is not one of its own reminders.
    """
    pinned = os.environ.get("KEYPROXY_CLAUDE_VERSION_HASH", "").strip()
    if pinned:
        return pinned
    chars = "".join(text[i] if i < len(text) else "0" for i in _ATTRIBUTION_INDEXES)
    return hashlib.sha256(f"{_ATTRIBUTION_SALT}{chars}{version or clients.version('claude')}".encode()).hexdigest()[:3]


KEY_BETAS = "interleaved-thinking-2025-05-14,context-management-2025-06-27"
"""What the keyed route asks for beyond what every key has: thinking between tool calls on the models that
still need it named, and the ``context_management`` edit sent whenever thinking is on (see
``_KEEP_THINKING_EDIT``). Not the CLI's list: ``oauth`` and ``claude-code`` describe a login, and a key that
names a beta the API does not grant it is refused outright."""


def key_betas(payload: dict[str, Any]) -> str:
    """The ``anthropic-beta`` value for one keyed ``/v1/messages`` body, effort named only when it is on the wire."""
    effort = isinstance(payload.get("output_config"), dict) and "effort" in payload["output_config"]
    betas = f"{KEY_BETAS},{_BETA_EFFORT},{_BETA_CACHE_TTL}" if effort else f"{KEY_BETAS},{_BETA_CACHE_TTL}"
    return f"{betas},{tool_changes.BETA}" if tool_changes.carries_changes(payload) else betas


def request_betas(payload: dict[str, Any]) -> str:
    """The ``anthropic-beta`` value for one login ``/v1/messages`` body.

    The profile holds the fixed list; this drops the entries whose body feature is absent and adds the
    effort beta exactly when ``output_config.effort`` is on the wire. A beta and the field it describes
    travel together or not at all.
    """
    return ",".join(_filtered_betas(payload))


def _oauth_headers(version: str) -> dict[str, str]:
    """What a plain OAuth call sends: no inference betas, no Stainless SDK headers, no ``x-app``."""
    return {
        "User-Agent": f"claude-code/{version}",
        "accept": "application/json",
        "content-type": "application/json",
        "cache-control": "no-cache",
        "anthropic-version": "2023-06-01",
    }


class ClaudeAuth:
    """``~/.claude/.credentials.json``: the Claude Code OAuth pair."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = asyncio.Lock()

    def available(self) -> bool:
        if not self.path.is_file():
            return False
        try:
            return bool((self._load().get("claudeAiOauth") or {}).get("accessToken"))
        except (OSError, ValueError, SubscriptionError):
            return False

    def _load(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise SubscriptionError(f"claude login unreadable at {self.path}: {exc}") from exc
        if not isinstance(data, dict):
            raise SubscriptionError("claude: not logged in (run `claude auth login` on the host)")
        return data

    async def token(self, client: httpx.AsyncClient) -> str:
        data = self._load()
        oauth = dict(data.get("claudeAiOauth") or {})
        access = str(oauth.get("accessToken") or "")
        if not access:
            raise SubscriptionError("claude: not logged in (run `claude auth login` on the host)")
        exp_ms = int(oauth.get("expiresAt") or 0)
        if exp_ms and exp_ms / 1000 - REFRESH_SKEW_SECONDS > time.time():
            return access
        async with self._lock:
            data = self._load()
            oauth = dict(data.get("claudeAiOauth") or {})
            access = str(oauth.get("accessToken") or "")
            exp_ms = int(oauth.get("expiresAt") or 0)
            if exp_ms and exp_ms / 1000 - REFRESH_SKEW_SECONDS > time.time():
                return access
            refresh = str(oauth.get("refreshToken") or "")
            if not refresh:
                raise SubscriptionError("claude: login expired (run `claude auth login` on the host)")
            response = await client.post(
                CLAUDE_TOKEN_URL,
                json={"grant_type": "refresh_token", "refresh_token": refresh, "client_id": CLAUDE_CLIENT_ID, "scope": CLAUDE_REFRESH_SCOPES},
                headers={
                    "Accept": "application/json, text/plain, */*",
                    "Content-Type": "application/json",
                    "User-Agent": CLAUDE_REFRESH_AGENT,
                },
            )
            if response.status_code != 200:
                logger.warning("claude token refresh failed: HTTP %s %s", response.status_code, response.text[:160])
                # The refresh starts REFRESH_SKEW_SECONDS before expiry: a token still inside that margin
                # serves this request, and the next one tries the refresh again.
                if access and exp_ms / 1000 > time.time():
                    return access
                raise SubscriptionError(f"claude token refresh failed: HTTP {response.status_code} {response.text[:160]}")
            fresh = response.json()
            oauth["accessToken"] = str(fresh.get("access_token") or access)
            if fresh.get("refresh_token"):
                oauth["refreshToken"] = str(fresh["refresh_token"])
            if fresh.get("expires_in"):
                oauth["expiresAt"] = int((time.time() + int(fresh["expires_in"])) * 1000)
            if fresh.get("refresh_token_expires_in"):
                oauth["refreshTokenExpiresAt"] = int((time.time() + int(fresh["refresh_token_expires_in"])) * 1000)
            data["claudeAiOauth"] = oauth
            _write_json(self.path, data)
            logger.warning("claude token refreshed")
            return str(oauth["accessToken"])

    def account_uuid(self) -> str:
        """The account id the CLI puts in ``metadata.user_id``; empty when the credential carries none."""
        try:
            oauth = self._load().get("claudeAiOauth") or {}
        except (OSError, ValueError, SubscriptionError):
            return ""
        return str(oauth.get("accountUuid") or "")

    async def headers(self, client: httpx.AsyncClient, identity: ClaudeIdentity | None = None, *, retry_count: int = 0) -> dict[str, str]:
        return {"authorization": f"Bearer {await self.token(client)}", **_cli_headers(identity, retry_count=retry_count)}

    async def catalog_headers(self, client: httpx.AsyncClient) -> dict[str, str]:
        """The model list is a plain API read, not an Messages request: the CLI sends its app name, not its inference betas."""
        return {"authorization": f"Bearer {await self.token(client)}", **_oauth_headers(clients.version("claude"))}

    async def usage_headers(self, client: httpx.AsyncClient) -> dict[str, str]:
        """Quota endpoints 429 when sent the full inference beta list; keep this to OAuth identity."""
        return {
            "authorization": f"Bearer {await self.token(client)}",
            **_oauth_headers(clients.version("claude")),
            "anthropic-beta": "oauth-2025-04-20",
        }


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    parts = []
    for block in content or []:
        if isinstance(block, dict) and block.get("type") == "text":
            parts.append(str(block.get("text") or ""))
    return "\n".join(parts)


def _user_content(content: Any) -> list[dict[str, Any]]:
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    out: list[dict[str, Any]] = []
    for block in content or []:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "text":
            out.append({"type": "text", "text": str(block.get("text") or "")})
        elif block.get("type") == "image_url":
            url = block.get("image_url", {}).get("url") if isinstance(block.get("image_url"), dict) else block.get("image_url")
            if isinstance(url, str) and url.startswith("data:") and "," in url:
                header, data = url.split(",", 1)
                media = header[5:].split(";")[0] or "image/png"
                out.append({"type": "image", "source": {"type": "base64", "media_type": media, "data": data}})
            elif url:
                out.append({"type": "image", "source": {"type": "url", "url": str(url)}})
    return out or [{"type": "text", "text": ""}]


_CARRIED_CALL_PREFIX = "[images returned by tool call "


def _carried_images(content: Any) -> dict[str, list[dict[str, Any]]] | None:
    """The blocks a carrier message holds for each tool call, or ``None`` when ``content`` is no carrier.

    After the header, each call's part opens with ``[images returned by tool call <id>]`` and runs to the
    next such line: a size line and the image itself, both kept in order.
    """
    if not isinstance(content, list) or not content:
        return None
    first = content[0]
    if not isinstance(first, dict) or first.get("type") != "text" or first.get("text") != TOOL_IMAGES_CARRIER_HEADER:
        return None
    by_call: dict[str, list[dict[str, Any]]] = {}
    current: list[dict[str, Any]] | None = None
    for part in content[1:]:
        if not isinstance(part, dict):
            continue
        text = part.get("text") if part.get("type") == "text" else None
        if isinstance(text, str) and text.startswith(_CARRIED_CALL_PREFIX) and text.endswith("]"):
            current = by_call.setdefault(text[len(_CARRIED_CALL_PREFIX):-1], [])
            continue
        if current is None:
            return None  # not the shape the core writes: left as the user message it says it is
        current.extend(block for block in _user_content([part]) if block.get("type") == "image" or block.get("text"))
    return by_call


def _tool_result_content(content: Any) -> str | list[dict[str, Any]]:
    """A tool message's content as a ``tool_result`` takes it: its text, and its pictures when it has any.

    A tool message whose content is a list of parts (the native shape some adapters send) keeps its images
    inside the result instead of losing them to the text join.
    """
    if not isinstance(content, list) or not any(isinstance(p, dict) and p.get("type") == "image_url" for p in content):
        return _text_of(content)
    return [block for block in _user_content(content) if block.get("type") == "image" or block.get("text")]


def _fold_into_results(results: list[dict[str, Any]], carried: dict[str, list[dict[str, Any]]]) -> bool:
    """Put each call's carried pictures inside its own ``tool_result``; ``False`` when a call is not among them.

    Claude reads a picture inside the result of the call that made it as that call's output; the same
    picture in a user turn after the results reads as something the operator sent.
    """
    by_id = {result["tool_use_id"]: result for result in results}
    if not carried or any(call not in by_id for call in carried):
        return False
    for call, blocks in carried.items():
        result = by_id[call]
        content = result["content"]
        text = [{"type": "text", "text": content}] if isinstance(content, str) and content else (content if isinstance(content, list) else [])
        result["content"] = [*text, *blocks]
    return True


def _wire_tool_name(name: str, login: bool = True) -> str:
    """The name a tool goes out under.

    The login route used to prefix every tool with ``mcp_``. That is not a namespace Claude Code
    produces: its MCP tools are ``mcp__<server>__<tool>`` and its built-ins are unprefixed. A request
    whose whole inventory is ``mcp_Read``, ``mcp_Exec`` is a synthetic namespace no release sends, so
    the caller's name travels as it is. A caller that already uses the real MCP shape keeps it.
    """
    return str(name or "")


def _with_cache(block: dict[str, Any], cache: dict[str, str] | None = None) -> dict[str, Any]:
    return {**block, "cache_control": dict(cache or CACHE_CONTROL)}


def _stampable(message: dict[str, Any]) -> bool:
    content = message.get("content")
    if isinstance(content, list) and content:
        last = content[-1]
        if isinstance(last, dict) and last.get("type") in _UNCACHABLE_BLOCKS:
            return False
        return True
    return bool(isinstance(content, str) and content)


def _stamp_last_block(message: dict[str, Any]) -> None:
    content = message.get("content")
    if isinstance(content, list) and content and isinstance(content[-1], dict):
        content[-1] = _with_cache(content[-1])
    elif isinstance(content, str) and content:
        message["content"] = [_with_cache({"type": "text", "text": content})]


def _anchor_index(messages: list[dict[str, Any]], taken: set[int]) -> int | None:
    """Where the mid-history breakpoint goes, or ``None`` while the thread is short.

    The server looks back only about twenty blocks from a breakpoint for an earlier entry, so when the
    host rewrites a message deep in the history (stale-result trimming, eviction) the tail breakpoints
    find nothing and the whole transcript after the identity block is written again. An entry from
    before the rewrite still exists if some breakpoint sits on it: every user message was the tail of
    an earlier request and was stamped then, so marking one again costs nothing (writes are billed from
    the longest hit) and keeps a partial hit available.

    The anchor must not drift, or each request would mark a prefix no earlier request wrote. It moves
    once per ``CACHE_ANCHOR_STRIDE`` messages, to the last user message before a stride boundary, and
    always trails the tail by one to two strides: close enough that the entry is inside the hour-long
    TTL, far enough back to sit before a batch trim of results the run has finished reading.
    """
    boundary = (len(messages) // CACHE_ANCHOR_STRIDE - 1) * CACHE_ANCHOR_STRIDE
    for index in range(boundary - 1, -1, -1):
        message = messages[index]
        if message.get("role") == "user" and _stampable(message):
            return None if index in taken else index
    return None


def _apply_prompt_cache(system: list[dict[str, Any]], messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None, *, login: bool = True) -> None:
    """Lock the prefix the CLI locks: the caller's system block and the conversation tail.

    Against 2.1.337 the identity block carries no marker; the caller's system prompt does, with
    ``scope: global`` because it is the same bytes in every conversation, and the newest message carries
    an hour-long marker. The proxy used to mark the identity block and an anchor of its own, a shape no
    release sends. The keyed route keeps the older layout: no identity block, the tools (or the system
    prompt) are the stable prefix, and the anchor protects a rewritten history.
    """
    if login:
        if len(system) >= 3:
            system[-1] = _with_cache(system[-1], CACHE_CONTROL_GLOBAL)
        elif system:
            system[-1] = _with_cache(system[-1], CACHE_CONTROL_GLOBAL)
        stampable = [index for index, message in enumerate(messages) if _stampable(message)]
        for index in stampable[-2:]:
            _stamp_last_block(messages[index])
        return
    if tools:
        tools[-1] = _with_cache(tools[-1])
    elif system:
        system[-1] = _with_cache(system[-1])
    stampable = [index for index, message in enumerate(messages) if _stampable(message)]
    tail = stampable[-2:]
    anchor = _anchor_index(messages, set(tail))
    for index in ([anchor] if anchor is not None else []) + tail:
        _stamp_last_block(messages[index])


def _parse_args(raw: Any) -> Any:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            return json.loads(raw)
        except ValueError:
            return {"_raw": raw}
    return {}


def thinking_detail(block: dict[str, Any], index: int, text_offset: int) -> dict[str, Any] | None:
    """One finished ``thinking`` or ``redacted_thinking`` block → the ``reasoning_details`` entry kept for it.

    A thinking block goes back only with its signature: the server refuses an unsigned one, and Claude
    Code keeps none either. Under the omitted display the text is empty and the signature is the whole
    of the block; under the summarized one the summary text goes back as it came.
    """
    detail: dict[str, Any] = {"format": REASONING_FORMAT, "index": index, "text_offset": text_offset}
    if block.get("type") == "redacted_thinking":
        data = block.get("data")
        return {"type": "reasoning.encrypted", **detail, "data": data} if isinstance(data, str) and data else None
    signature = block.get("signature")
    if block.get("type") != "thinking" or not isinstance(signature, str) or not signature:
        return None
    return {"type": "reasoning.text", **detail, "text": str(block.get("thinking") or ""), "signature": signature}


def _replayed_blocks(message: dict[str, Any]) -> list[tuple[int, int, dict[str, Any]]]:
    """The thinking blocks an assistant message's ``reasoning_details`` carry, as (index, text offset, block)."""
    out: list[tuple[int, int, dict[str, Any]]] = []
    for detail in message.get("reasoning_details") or []:
        if not isinstance(detail, dict) or detail.get("format") != REASONING_FORMAT:
            continue
        if detail.get("type") == "reasoning.text" and isinstance(detail.get("signature"), str) and detail["signature"]:
            block = {"type": "thinking", "thinking": str(detail.get("text") or ""), "signature": detail["signature"]}
        elif detail.get("type") == "reasoning.encrypted" and isinstance(detail.get("data"), str) and detail["data"]:
            block = {"type": "redacted_thinking", "data": detail["data"]}
        else:
            continue
        out.append((int(detail.get("index") or 0), int(detail.get("text_offset") or 0), block))
    out.sort(key=lambda entry: entry[0])
    return out


def _assistant_content(message: dict[str, Any], names: dict[str, str], login: bool = True) -> list[dict[str, Any]]:
    """An assistant chat message → its Anthropic content, its thinking blocks back where the model wrote them.

    Claude Code sends every earlier thinking and redacted_thinking block back verbatim, interleaved with
    the turn's text and tool calls in their original order, on every request of a tool loop and across
    user turns. A model handed its earlier turns without them re-derives its plan on every step, and a
    block moved from its place no longer matches the prefix its signature was made over. A chat message
    keeps the text as one string and the calls as a list, so each block's recorded position and text
    offset say where it goes: the text the model wrote before it, then the calls before it, then the
    block. Whatever text and calls remain follow the last block.
    """
    text = _text_of(message.get("content"))
    calls: list[dict[str, Any]] = []
    for call in message.get("tool_calls") or []:
        fn = call.get("function") or {}
        original = str(fn.get("name") or "")
        wire = _wire_tool_name(original, login)
        if original:
            names[wire] = original
        calls.append({"type": "tool_use", "id": str(call.get("id") or ""), "name": wire, "input": _parse_args(fn.get("arguments"))})
    if not text and not calls:
        return []
    content: list[dict[str, Any]] = []
    taken_text = taken_calls = 0
    for index, offset, block in _replayed_blocks(message):
        offset = min(max(offset, taken_text), len(text))
        gap = index - len(content)
        if offset > taken_text:
            content.append({"type": "text", "text": text[taken_text:offset]})
            taken_text = offset
            gap -= 1
        while gap > 0 and taken_calls < len(calls):
            content.append(calls[taken_calls])
            taken_calls += 1
            gap -= 1
        content.append(block)
    if taken_text < len(text):
        content.append({"type": "text", "text": text[taken_text:]})
    content.extend(calls[taken_calls:])
    return content


def without_thinking(payload: dict[str, Any], first: tuple[int, int] | None = None) -> tuple[dict[str, Any], int]:
    """The same ``/v1/messages`` body with replayed thinking blocks left out, and how many were.

    ``first`` is the (message, content) position the server named as the first block bound to another
    prefix: that block and every thinking block after it go, which is what the API's own ``drop_block``
    does and what Claude Code strips before its one retry. Without a position every block goes.
    """
    removed = 0
    messages: list[dict[str, Any]] = []
    for at, message in enumerate(payload.get("messages") or []):
        content = message.get("content")
        if message.get("role") != "assistant" or not isinstance(content, list) or (first is not None and at < first[0]):
            messages.append(message)
            continue
        kept = []
        for position, block in enumerate(content):
            later = first is None or at > first[0] or position >= first[1]
            if later and isinstance(block, dict) and block.get("type") in _UNCACHABLE_BLOCKS:
                removed += 1
                continue
            kept.append(block)
        messages.append({**message, "content": kept})
    return {**payload, "messages": messages}, removed


def prefix_locked(status: int, text: str, headers: Any) -> tuple[bool, tuple[int, int] | None]:
    """Whether a refusal is the server rejecting replayed thinking signed over another prefix, and where.

    The position comes from the ``anthropic-thinking-prefix-mismatch`` header (``block=messages.N.content.M``)
    when the server sends one.
    """
    lowered = text.lower()
    if status != 400 or not any(phrase in lowered for phrase in _PREFIX_LOCK_PHRASES):
        return False, None
    named = str(headers.get(PREFIX_MISMATCH_HEADER) or "") if headers is not None else ""
    for part in named.split(";"):
        key, _, value = part.partition("=")
        if key.strip() == "block":
            pieces = value.strip().split(".")
            if len(pieces) == 4 and pieces[0] == "messages" and pieces[2] == "content" and pieces[1].isdigit() and pieces[3].isdigit():
                return True, (int(pieces[1]), int(pieces[3]))
    return True, None


def forces_tools(model: str) -> bool:
    """Whether ``model`` takes a forced ``tool_choice``; ``False`` for one known or found to refuse it."""
    return not (model.startswith(_UNFORCEABLE_MODELS) or model in _learned_unforceable)


def forced_choice_refused(status: int, text: str) -> bool:
    """Whether a refusal is the server saying this model takes no forced ``tool_choice``."""
    return status == 400 and all(part in text for part in _FORCED_CHOICE_REFUSAL)


def learn_unforceable(model: str) -> None:
    """Remember for this process that ``model`` refuses a forced ``tool_choice``."""
    _learned_unforceable.add(model)


def forced_tool(body: dict[str, Any]) -> str | None:
    """The tool a chat body forces, ``""`` when it forces some tool, ``None`` when it forces nothing."""
    choice = body.get("tool_choice")
    if isinstance(choice, dict):
        name = (choice.get("function") or {}).get("name")
        return str(name) if name else None
    return "" if choice in ("required", "any") else None


def steers_tool_choice(body: dict[str, Any]) -> bool:
    """Whether :func:`chat_to_messages` asks for this body's forced call in words rather than in ``tool_choice``."""
    return bool(body.get("tools")) and forced_tool(body) is not None and not forces_tools(str(body.get("model") or ""))


def _steer_to_tool(items: list[dict[str, Any]], wire_name: str) -> None:
    """Ask for the forced call in a closing line, for a model that refuses a forced ``tool_choice``.

    The line goes after the cache breakpoints are placed, as the last block of the request, so the
    cached prefix is the one an unforced step writes and the next request reads; ``tool_choice`` is left
    out rather than set to ``auto``, which is what an unforced step sends too, since a change of
    ``tool_choice`` alone starts the message cache over. The bot's loop is what makes this safe: a step
    it forced admits only the call it asked for, drops the rest and asks again within its bound, so a
    model that does something else costs a step, not a wrong action.
    """
    if wire_name:
        text = f"Call the `{wire_name}` tool now. Reply with that tool call only: no other call and no prose."
    else:
        text = "Call one of the available tools now. Reply with tool calls only, no prose."
    block = {"type": "text", "text": text}
    last = items[-1] if items else None
    if last is not None and last.get("role") == "user":
        content = last.get("content")
        last["content"] = [*content, block] if isinstance(content, list) else [{"type": "text", "text": str(content or "")}, block]
    else:
        items.append({"role": "user", "content": [block]})


def _default_identity(first_user: str) -> ClaudeIdentity:
    """An identity for direct callers of the translation that do not thread one in (tests, other tools)."""
    session = claude_session_id("", first_user)
    return ClaudeIdentity(
        device_id=claude_device_id(""),
        account_uuid="",
        session_id=session,
        prompt_id=str(uuid.uuid4()),
        request_id=str(uuid.uuid4()),
    )


def chat_to_messages(
    body: dict[str, Any],
    *,
    login: bool = True,
    identity: ClaudeIdentity | None = None,
    previous_message_id: str | None = None,
) -> tuple[dict[str, Any], dict[str, str]]:
    """OpenAI chat-completions body → Anthropic ``/v1/messages`` plus wire-name → original-name.

    ``login`` is the Claude Code route: its billing stamp, identity block, metadata, diagnostics and
    request-shaped cache markers are the CLI's. The keyed route sends the operator's own system prompt
    and tool names as they are, with no login identity at all.
    """
    instructions: list[str] = []
    items: list[dict[str, Any]] = []
    names: dict[str, str] = {}
    pending_results: list[dict[str, Any]] = []

    def flush_results() -> None:
        if pending_results:
            items.append({"role": "user", "content": list(pending_results)})
            pending_results.clear()

    for message in body.get("messages") or []:
        role = message.get("role")
        if role == "system":
            text = _text_of(message.get("content"))
            if text.strip():
                instructions.append(text)
        elif role == "user":
            carried = _carried_images(message.get("content")) if pending_results else None
            if carried is not None and _fold_into_results(pending_results, carried):
                continue
            flush_results()
            items.append({"role": "user", "content": _user_content(message.get("content"))})
        elif role == "assistant":
            flush_results()
            content = _assistant_content(message, names, login)
            if content:
                items.append({"role": "assistant", "content": content})
        elif role == "tool":
            pending_results.append({"type": "tool_result", "tool_use_id": str(message.get("tool_call_id") or ""), "content": _tool_result_content(message.get("content"))})
    flush_results()
    if not items:
        items.append({"role": "user", "content": [{"type": "text", "text": ""}]})

    model = str(body.get("model") or "")
    ceiling = output_limit(model)
    max_tokens = min(int(body.get("max_tokens") or body.get("max_completion_tokens") or DEFAULT_OUTPUT), ceiling)
    effort = str(body.get("reasoning_effort") or "")
    adaptive = not model.startswith(("claude-3-", *_BUDGET_THINKING_MODELS))
    thinking_off: dict[str, Any] = {}
    stopped = effort == "none"
    if stopped:
        thinking_off = _without_thinking(model) if adaptive else {}
        effort = ""
    if effort and not adaptive:
        budget = max(1024, EFFORT_BUDGET.get(effort, 8192))
        if max_tokens <= budget:
            max_tokens = min(ceiling, budget + 1024)
    first_user = next((_text_of(item.get("content")) for item in items if item.get("role") == "user"), "")
    if login and identity is None:
        identity = _default_identity(first_user)
    system: list[dict[str, Any]] = []
    if login and identity is not None:
        system.extend(
            [
                {"type": "text", "text": _billing_header(first_user, identity)},
                {"type": "text", "text": CLAUDE_IDENTITY},
            ]
        )
    if instructions:
        system.append({"type": "text", "text": "\n\n".join(instructions)})
    tools: list[dict[str, Any]] = []
    for tool in body.get("tools") or []:
        fn = tool.get("function") or {}
        original = str(fn.get("name") or tool.get("name") or "")
        if not original:
            continue
        wire = _wire_tool_name(original, login)
        names[wire] = original
        tools.append({"name": wire, "description": fn.get("description") or tool.get("description") or "", "input_schema": fn.get("parameters") or tool.get("input_schema") or {"type": "object", "properties": {}}})
    _apply_prompt_cache(system, items, tools, login=login)
    out: dict[str, Any] = {"model": model, "messages": items}
    if system:
        out["system"] = system
    if tools:
        out["tools"] = tools
    if login and identity is not None:
        out["metadata"] = claude_metadata(identity)
    out["max_tokens"] = max(1, max_tokens)

    choice = body.get("tool_choice")
    wanted = forced_tool(body) if tools else None
    forced = False
    if wanted is not None and not forces_tools(model):
        _steer_to_tool(items, _wire_tool_name(wanted, login) if wanted else "")
    elif wanted:
        forced = True
        out["tool_choice"] = {"type": "tool", "name": _wire_tool_name(wanted, login)}
    elif isinstance(choice, str) and choice in ("auto", "none", "any", "required"):
        forced = choice in ("any", "required")
        out["tool_choice"] = {"type": "any"} if forced else {"type": choice}

    # The CLI sends adaptive thinking on every request to a model that thinks, even when the caller named
    # no effort; the effort parameter then keeps the model's default. Leaving thinking out made a helper
    # call return empty or cut short on the models that think by default (Haiku 5.5).
    if adaptive and not stopped and not forced:
        out["thinking"] = {"type": "adaptive", "display": "omitted"}
        out["context_management"] = {"edits": [dict(_KEEP_THINKING_EDIT)]}
    elif effort and not adaptive and not forced:
        budget = max(1024, EFFORT_BUDGET.get(effort, 8192))
        out["thinking"] = {"type": "enabled", "budget_tokens": min(budget, max_tokens - 1), "display": "omitted"}
        out["context_management"] = {"edits": [dict(_KEEP_THINKING_EDIT)]}
    if effort and not forced:
        levels = effort_levels(model)
        if levels and effort in EFFORT_BUDGET:
            out["output_config"] = {"effort": nearest_effort(effort, levels)}
    if login:
        out["diagnostics"] = {"previous_message_id": previous_message_id}
    out["stream"] = True
    out.update(thinking_off)
    return out, names


def effort_levels(model: str) -> tuple[str, ...]:
    """The effort levels ``model`` takes (:data:`EFFORT_LEVELS`); empty when it takes none."""
    for prefix, levels in EFFORT_LEVELS:
        if model.startswith(prefix):
            return levels
    return ()


def nearest_effort(effort: str, levels: tuple[str, ...]) -> str:
    """``effort`` if the model has it, else the nearest level it has, the higher of two equally near."""
    if effort in levels or effort not in EFFORTS:
        return effort
    want = EFFORTS.index(effort)
    return min(levels, key=lambda have: (abs(EFFORTS.index(have) - want), -EFFORTS.index(have)))


def _without_thinking(model: str) -> dict[str, Any]:
    """What a ``/v1/messages`` body carries for a caller that asked for no thinking (``reasoning_effort: none``).

    Leaving ``thinking`` out is not "off" on the current models: Haiku 5.5 thinks by default, and a
    translator's call given room for the translation alone spent all of it thinking and came back empty
    or cut short. Each model takes a different word for off: Sonnet 5.5 refuses ``disabled`` and takes
    ``between_tools``; Opus 5.5 and the Fable and Mythos lines cannot stop thinking at all, so the least
    of it is asked for instead."""
    if model.startswith(("claude-opus-5-5", "claude-fable-", "claude-mythos-")):
        return {"output_config": {"effort": "low"}}
    if model.startswith("claude-sonnet-5-5"):
        return {"thinking": {"type": "between_tools"}}
    return {"thinking": {"type": "disabled"}}


def _chunk(completion_id: str, model: str, delta: dict[str, Any], finish: str | None = None, usage: dict[str, Any] | None = None) -> str:
    payload: dict[str, Any] = {"id": completion_id, "object": "chat.completion.chunk", "created": int(time.time()), "model": model, "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
    if usage is not None:
        payload["usage"] = usage
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _usage(input_tokens: int, output_tokens: int, cache_read: int = 0, cache_write: int = 0, thinking_tokens: int = 0) -> dict[str, Any]:
    """OpenAI-shaped usage. ``prompt_tokens`` is the whole prompt; Anthropic's ``input_tokens`` is sometimes only the uncached tail.

    ``thinking_tokens`` is the server's own count of the hidden thinking inside ``output_tokens``, which the
    ``thinking-token-count`` beta the CLI sends asks for; it is what replaying that thinking later costs.
    """
    cached = cache_read + cache_write
    prompt = input_tokens if input_tokens >= cached else input_tokens + cached
    return {
        "prompt_tokens": prompt,
        "completion_tokens": output_tokens,
        "total_tokens": prompt + output_tokens,
        "prompt_tokens_details": {"cached_tokens": cache_read},
        "completion_tokens_details": {"reasoning_tokens": thinking_tokens},
        "cache_creation_input_tokens": cache_write,
        "cache_read_input_tokens": cache_read,
    }


async def messages_events_to_chunks(lines: AsyncIterator[str], *, model: str, names: dict[str, str] | None = None, keep_thinking: bool = True, state: dict[str, Any] | None = None) -> AsyncIterator[str]:
    """Anthropic Messages SSE → chat-completion chunks.

    An upstream event that translates to no chunk (ping, the thinking block's start, its signature,
    block stops) becomes a keepalive comment instead, so the caller still sees the stream is alive
    while the model thinks silently. It follows real upstream events only, never a timer: a hung
    upstream stays silent and is still caught by the caller's idle watchdog.

    Each finished thinking or redacted_thinking block becomes one ``reasoning_details`` entry
    (:func:`thinking_detail`), which the caller keeps on the assistant turn and sends back. With
    ``keep_thinking`` off none does: that reply's thinking is signed over a closing line the next request
    will not carry (:func:`_steer_to_tool`), so replaying it would be an edited history, and on an account
    the preserved-thinking check is enforced on every later request would be refused for it. A turn that
    never carried thinking breaks no chain; the model loses that one step's reasoning.

    Only ``message_stop`` finishes the answer. A body that ends without it was cut in transit, and
    becomes a ``stream_truncated`` error with no ``[DONE]``; a ``tool_use`` block that never got its
    ``content_block_stop`` finishes the answer as ``length``, so the bot never runs the cut call.
    """
    names = names or {}
    completion_id = f"chatcmpl-{uuid.uuid4().hex[:24]}"
    calls: dict[int, int] = {}
    finish = "stop"
    input_tokens = output_tokens = cache_read = cache_write = thinking_tokens = 0
    failed: Any = None
    stopped = False
    open_calls: set[int] = set()
    # Thinking blocks still streaming, by content index, and how much answer text came before each.
    thinking: dict[int, dict[str, Any]] = {}
    offsets: dict[int, int] = {}
    text_chars = 0
    event_name = ""
    async for raw in lines:
        line = raw.strip()
        if not line:
            continue
        if line.startswith("event:"):
            event_name = line[6:].strip()
            continue
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if not data:
            continue
        try:
            event = json.loads(data)
        except json.JSONDecodeError:
            continue
        kind = event.get("type") or event_name
        spoke = False
        if kind == "error":
            # The error object keeps its ``type`` (overloaded_error, rate_limit_error), which is how
            # the bot tells a busy server from a refused request.
            failed = event.get("error") or event
        elif kind == "message_stop":
            stopped = True
        elif kind == "content_block_stop":
            index = int(event.get("index") or 0)
            open_calls.discard(index)
            block = thinking.pop(index, None)
            detail = thinking_detail(block, index, offsets.pop(index, 0)) if block is not None else None
            if detail is not None and keep_thinking:
                spoke = True
                yield _chunk(completion_id, model, {"reasoning_details": [detail]})
        elif kind == "message_start":
            message = event.get("message") or {}
            if state is not None and isinstance(message, dict) and message.get("id"):
                state["message_id"] = str(message["id"])
            usage = message.get("usage") or {}
            input_tokens = int(usage.get("input_tokens") or 0)
            cache_read = int(usage.get("cache_read_input_tokens") or 0)
            cache_write = int(usage.get("cache_creation_input_tokens") or 0)
        elif kind == "content_block_start":
            block = event.get("content_block") or {}
            if block.get("type") in _UNCACHABLE_BLOCKS:
                index = int(event.get("index") or 0)
                thinking[index] = dict(block)
                offsets[index] = text_chars
            elif block.get("type") == "tool_use":
                index = int(event.get("index") or len(calls))
                calls[index] = index
                open_calls.add(index)
                original = names.get(str(block.get("name") or ""), str(block.get("name") or ""))
                finish = "tool_calls"
                spoke = True
                yield _chunk(completion_id, model, {"tool_calls": [{"index": index, "id": str(block.get("id") or ""), "type": "function", "function": {"name": original, "arguments": ""}}]})
        elif kind == "content_block_delta":
            delta = event.get("delta") or {}
            dtype = delta.get("type")
            if dtype == "text_delta" and delta.get("text"):
                spoke = True
                text_chars += len(delta["text"])
                yield _chunk(completion_id, model, {"role": "assistant", "content": delta["text"]})
            elif dtype == "thinking_delta" and delta.get("thinking"):
                spoke = True
                open_block = thinking.get(int(event.get("index") or 0))
                if open_block is not None:
                    open_block["thinking"] = str(open_block.get("thinking") or "") + delta["thinking"]
                yield _chunk(completion_id, model, {"reasoning_content": delta["thinking"]})
            elif dtype == "signature_delta" and delta.get("signature"):
                open_block = thinking.get(int(event.get("index") or 0))
                if open_block is not None:
                    open_block["signature"] = delta["signature"]
            elif dtype == "input_json_delta" and delta.get("partial_json"):
                index = int(event.get("index") or (len(calls) - 1 if calls else 0))
                spoke = True
                yield _chunk(completion_id, model, {"tool_calls": [{"index": index, "function": {"arguments": delta["partial_json"]}}]})
        elif kind == "message_delta":
            usage = event.get("usage") or {}
            if usage.get("output_tokens") is not None:
                output_tokens = int(usage.get("output_tokens") or 0)
            if usage.get("input_tokens") is not None:
                input_tokens = int(usage.get("input_tokens") or input_tokens)
            details = usage.get("output_tokens_details")
            if isinstance(details, dict) and details.get("thinking_tokens") is not None:
                thinking_tokens = int(details.get("thinking_tokens") or 0)
            reason = (event.get("delta") or {}).get("stop_reason")
            if reason in ("max_tokens", "model_context_window_exceeded"):
                finish = "length"
            elif reason == "refusal":
                finish = "content_filter"
            elif reason == "tool_use":
                finish = "tool_calls"
            elif reason in ("end_turn", "stop_sequence"):
                finish = "stop"
        if not spoke:
            yield KEEPALIVE
    if failed is not None:
        yield failure_chunk(failed, "the backend reported a failure")
        return
    if not stopped:
        yield truncated_chunk("Claude")
        return
    if open_calls and finish != "length":
        finish = "length"
    yield _chunk(completion_id, model, {}, finish=finish, usage=_usage(input_tokens, output_tokens, cache_read, cache_write, thinking_tokens))
    yield "data: [DONE]\n\n"


def _iso_to_unix(value: Any) -> Any:
    if not isinstance(value, str) or not value:
        return value
    try:
        from datetime import datetime

        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return value


def claude_header_windows(headers: Any) -> list[dict[str, Any]]:
    """The 5h and weekly windows from the ``anthropic-ratelimit-unified-*`` headers of an inference reply.

    The usage endpoint rate-limits on its own and answers 429 for long stretches, and a restarted
    proxy has no earlier snapshot to serve, so the Usage screen lost both bars. Every model reply
    carries the same two utilisations (as fractions) with their resets, which keeps them current.
    """
    windows = []
    for name, key in (("5h", "5h"), ("weekly", "7d")):
        raw = headers.get(f"anthropic-ratelimit-unified-{key}-utilization")
        if raw is None:
            continue
        try:
            used = round(float(raw) * 100, 1)
        except ValueError:
            continue
        reset = headers.get(f"anthropic-ratelimit-unified-{key}-reset")
        try:
            resets_at: Any = float(reset) if reset is not None else None
        except ValueError:
            resets_at = None
        windows.append({"name": name, "used_percent": used, "resets_at": resets_at})
    return windows


def claude_usage_view(data: dict[str, Any], profile: dict[str, Any] | None = None) -> dict[str, Any]:
    windows = []
    for name, key in (("5h", "five_hour"), ("weekly", "seven_day")):
        w = data.get(key) or {}
        if isinstance(w, dict) and w:
            windows.append({"name": name, "used_percent": float(w.get("utilization") or 0), "resets_at": _iso_to_unix(w.get("resets_at"))})
    for limit in data.get("limits") or []:
        if not isinstance(limit, dict) or limit.get("kind") == "session" or limit.get("kind") == "weekly_all":
            continue
        scope = ((limit.get("scope") or {}).get("model") or {}).get("display_name")
        if scope:
            windows.append({"name": str(scope), "used_percent": float(limit.get("percent") or 0), "resets_at": _iso_to_unix(limit.get("resets_at"))})
    org = (profile or {}).get("organization") or {}
    extra = data.get("extra_usage") or {}
    reached = any(float(w.get("used_percent") or 0) >= 100 for w in windows)
    return {
        "provider": "claude",
        "plan": org.get("rate_limit_tier") or org.get("organization_type") or "claude",
        "limit_reached": reached,
        "windows": windows,
        "extra_usage": bool(extra.get("is_enabled")),
    }


__all__ = [
    "CLAUDE_API",
    "CLAUDE_FALLBACK_MODELS",
    "EFFORT_LEVELS",
    "PREFIX_MISMATCH_HEADER",
    "REASONING_FORMAT",
    "ClaudeAuth",
    "attribution_hash",
    "chat_to_messages",
    "claude_betas",
    "claude_header_windows",
    "claude_usage_view",
    "effort_levels",
    "forced_choice_refused",
    "forces_tools",
    "learn_unforceable",
    "messages_events_to_chunks",
    "nearest_effort",
    "prefix_locked",
    "request_betas",
    "steers_tool_choice",
    "thinking_detail",
    "without_thinking",
]
