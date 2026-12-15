"""Subscription upstreams for the key proxy: the operator's Codex (ChatGPT) and Grok logins.

The CLIs (``codex``, ``grok``) leave their OAuth tokens in ``~/.codex/auth.json`` and
``~/.grok/auth.json``. This module reads them, refreshes them the way the CLIs do (the
refreshed tokens are written back so the CLIs keep working), sends the identity headers
each backend expects, and — for Codex, whose backend speaks only the Responses API —
translates an OpenAI chat completion into a Responses request and the streamed answer back.

Claude Code is handled in ``claude.py`` the same way (``~/.claude/.credentials.json``).
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import platform
import re
import time
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import clients
import httpx

logger = logging.getLogger("keyproxy.subscriptions")

CODEX_BASE = "https://chatgpt.com/backend-api"
CODEX_TOKEN_URL = "https://auth.openai.com/oauth/token"
CODEX_CLIENT_ID = "app_EMoamEEZ73f0CkXaXp7hrann"
GROK_BASE = "https://cli-chat-proxy.grok.com/v1"
GROK_ISSUER = "https://auth.x.ai"
REFRESH_SKEW_SECONDS = 300
USAGE_CACHE_SECONDS = 60
MODELS_CACHE_SECONDS = 300
# The usage table names only models already called. Astra is the CLI's current default and
# was missing from this list, so a usage call that failed hid it.
# The models ``codex debug models`` offered with visibility "list" on 0.157.1. The usage table
# names only models that have already been called, so a new one stays invisible until it is here.
CODEX_FALLBACK_MODELS = ("gpt-6.1-sol", "gpt-6-astra", "gpt-6-sol", "gpt-6-luna", "gpt-5.6-sol", "gpt-5.6-terra", "gpt-5.6-luna", "gpt-5.5")
CODEX_FALLBACK_CATALOGUE: dict[str, dict[str, Any]] = {
    # The CLI's default since 0.161, as its models_cache.json states it. Used only when that file is not
    # mounted or does not name the model, so the window is known before the CLI has ever listed it.
    "gpt-6.1-sol": {
        "context_window": 272000,
        "max_context_window": 872000,
        "default_reasoning_effort": "low",
        "reasoning_efforts": ["low", "medium", "high", "xhigh", "max", "ultra"],
    },
}


class SubscriptionError(RuntimeError):
    pass


def _jwt_claims(token: str) -> dict[str, Any]:
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        data = json.loads(base64.urlsafe_b64decode(payload))
        return data if isinstance(data, dict) else {}
    except (IndexError, ValueError):
        return {}


@dataclass(frozen=True)
class CodexIdentity:
    """The per-conversation and per-turn ids the Codex backend sees in headers and ``client_metadata``."""

    session_id: str
    thread_id: str
    installation_id: str
    window_id: str
    context_window_id: str
    turn_id: str
    root_turn_id: str
    turn_started_ms: int
    request_id: str


def codex_platform() -> str:
    """The ``(system; arch)`` part of the User-Agent, from the profile or from the running system.

    The CLI builds this at run time from ``/etc/os-release``, uname and ``$TERM``; a hard-coded Ubuntu
    string was wrong on every macOS or Windows desktop and on a non-Ubuntu server.
    """
    current = clients.profile("codex")
    override = os.environ.get("KEYPROXY_CODEX_PLATFORM", "").strip()
    if override:
        return override
    configured = str(current.get("platform") or "").strip()
    if configured and configured.startswith("("):
        return configured
    system = "Linux"
    try:
        for line in Path("/etc/os-release").read_text(encoding="utf-8").splitlines():
            if line.startswith("PRETTY_NAME="):
                system = line.split("=", 1)[1].strip().strip('"')
                break
    except OSError:
        pass
    machine = platform.machine().lower()
    arch = {"x86_64": "x86_64", "amd64": "x86_64", "aarch64": "arm64", "arm64": "arm64"}.get(machine, machine or "unknown")
    return f"({system}; {arch})"


def codex_terminal() -> str:
    current = clients.profile("codex")
    return (os.environ.get("TERM") or str(current.get("terminal") or "") or "unknown").strip()


def codex_installation_id(account: str = "") -> str:
    """A stable installation UUID; ``KEYPROXY_CODEX_INSTALLATION_ID`` pins the CLI's own when it is known."""
    pinned = os.environ.get("KEYPROXY_CODEX_INSTALLATION_ID", "").strip()
    if pinned:
        return pinned
    value = uuid.uuid5(uuid.NAMESPACE_URL, f"daedalus-keyproxy:codex:{account or 'default'}")
    raw = bytearray(value.bytes)
    raw[6] = (raw[6] & 0x0F) | 0x40
    raw[8] = (raw[8] & 0x3F) | 0x80
    return str(uuid.UUID(bytes=bytes(raw)))


def codex_turn_metadata(identity: CodexIdentity, *, model: str, effort: str, first_turn: bool) -> dict[str, Any]:
    """The JSON the CLI puts in ``x-codex-turn-metadata`` and mirrors in ``client_metadata``."""
    return {
        "installation_id": identity.installation_id,
        "session_id": identity.session_id,
        "thread_id": identity.thread_id,
        "agent_name": "/root",
        "turn_id": identity.turn_id,
        "window_id": identity.window_id,
        "window_number": 0,
        "context_window_id": identity.context_window_id,
        "request_kind": "turn",
        "history_initialization": "new" if first_turn else "continued",
        "root_turn_id": identity.root_turn_id,
        "thread_source": "user",
        "turn_trigger": "exec",
        "sandbox": "seccomp",
        "sandbox_mode": "read-only",
        "auto_review_enabled": False,
        "node_repl_auto_review_required": True,
        "node_repl_disabled": False,
        "turn_started_at_unix_ms": identity.turn_started_ms,
        "analytics_enabled": True,
        "model": model,
        "reasoning_effort": effort,
    }


def codex_client_metadata(identity: CodexIdentity, turn_metadata: dict[str, Any]) -> dict[str, str]:
    return {
        "x-codex-window-id": identity.window_id,
        "x-codex-installation-id": identity.installation_id,
        "session_id": identity.session_id,
        "thread_id": identity.thread_id,
        "turn_id": identity.turn_id,
        "root_turn_id": identity.root_turn_id,
        "x-codex-turn-metadata": json.dumps(turn_metadata, separators=(",", ":"), ensure_ascii=False),
    }


def codex_headers(identity: CodexIdentity | None = None, *, turn_metadata: dict[str, Any] | None = None, retry_count: int = 0) -> dict[str, str]:
    """The Codex CLI's identity, from its profile in clients.py.

    Against 0.167 the CLI names its entrypoint in the UA and sends a per-turn provenance envelope;
    ``session_id``/``thread_id`` and the metadata together are the backend's cache and telemetry keys.
    """
    current = clients.profile("codex")
    mode = str(current.get("mode") or current.get("originator") or "codex_exec")
    version = str(current["version"])
    user_agent = f"{mode}/{version} {codex_platform()} {codex_terminal()} ({mode}; {version})"
    headers = {
        "originator": mode,
        "User-Agent": user_agent,
        "x-codex-beta-features": "remote_compaction_v2",
        "x-openai-internal-codex-responses-lite": "true",
    }
    if identity is not None:
        headers.update(
            {
                "session-id": identity.session_id,
                "thread-id": identity.thread_id,
                "x-codex-window-id": identity.window_id,
                "x-client-request-id": identity.request_id,
            }
        )
        if turn_metadata is not None:
            headers["x-codex-turn-metadata"] = json.dumps(turn_metadata, separators=(",", ":"), ensure_ascii=False)
    return headers


def grok_version() -> str:
    """The grok CLI version the chat proxy expects on ``x-grok-client-version``.

    A constant here went stale at 0.2.101 while the CLI moved to 1.x, and this proxy has
    already seen that host answer 426 "CLI version outdated" for a missing version. The profile in
    clients.py takes the newest of its built-in version, an update stored from the app and the
    CLI mounted next to the login; ``KEYPROXY_GROK_CLIENT_VERSION`` wins when set.
    """
    return clients.version("grok")


def _grok_headers(version: str) -> dict[str, str]:
    return {
        "User-Agent": f"grok-shell/{version} (linux)",
        "x-grok-client-identifier": "grok-shell",
        "x-grok-client-version": version,
        "x-grok-client-mode": "interactive",
        "X-XAI-Token-Auth": "xai-grok-cli",
        "x-authenticateresponse": "authenticate-response",
    }


def _write_json(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(path)


class CodexAuth:
    """``~/.codex/auth.json``: a ChatGPT OAuth token pair plus the account id."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = asyncio.Lock()

    def available(self) -> bool:
        return self.path.is_file()

    def _load(self) -> dict[str, Any]:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise SubscriptionError(f"codex login unreadable at {self.path}: {exc}") from exc

    async def credentials(self, client: httpx.AsyncClient) -> tuple[str, str]:
        """(access token, account id), refreshed when the token is within the skew of its expiry."""
        data = self._load()
        tokens = data.get("tokens") or {}
        access = str(tokens.get("access_token") or "")
        if not access:
            raise SubscriptionError("codex: not logged in (run `codex login` on the host)")
        exp = int(_jwt_claims(access).get("exp") or 0)
        if exp and exp - REFRESH_SKEW_SECONDS > time.time():
            return access, str(tokens.get("account_id") or _jwt_claims(access).get("https://api.openai.com/auth", {}).get("chatgpt_account_id") or "")
        async with self._lock:
            data = self._load()  # the CLI may have refreshed meanwhile
            tokens = data.get("tokens") or {}
            access = str(tokens.get("access_token") or "")
            exp = int(_jwt_claims(access).get("exp") or 0)
            if exp and exp - REFRESH_SKEW_SECONDS > time.time():
                return access, str(tokens.get("account_id") or "")
            response = await client.post(
                CODEX_TOKEN_URL,
                data={"grant_type": "refresh_token", "refresh_token": tokens.get("refresh_token") or "", "client_id": CODEX_CLIENT_ID},
                headers={"accept": "application/json", "originator": "codex_exec", "User-Agent": f"codex_exec/{clients.version('codex')} {codex_platform()} {codex_terminal()} (codex_exec; {clients.version('codex')})"},
            )
            if response.status_code != 200:
                raise SubscriptionError(f"codex token refresh failed: HTTP {response.status_code} {response.text[:160]}")
            fresh = response.json()
            tokens["access_token"] = fresh.get("access_token") or access
            if fresh.get("refresh_token"):
                tokens["refresh_token"] = fresh["refresh_token"]
            if fresh.get("id_token"):
                tokens["id_token"] = fresh["id_token"]
            data["tokens"] = tokens
            data["last_refresh"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            _write_json(self.path, data)
            logger.warning("codex token refreshed")
            return str(tokens["access_token"]), str(tokens.get("account_id") or "")

    async def headers(self, client: httpx.AsyncClient, identity: CodexIdentity | None = None, *, turn_metadata: dict[str, Any] | None = None, retry_count: int = 0) -> dict[str, str]:
        access, account = await self.credentials(client)
        out = {"authorization": f"Bearer {access}", **codex_headers(identity, turn_metadata=turn_metadata, retry_count=retry_count)}
        if account:
            out["chatgpt-account-id"] = account
        return out


class GrokAuth:
    """``~/.grok/auth.json``: one OIDC session per principal; the first entry is the operator's."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = asyncio.Lock()
        self._token_endpoint = ""

    def available(self) -> bool:
        return self.path.is_file()

    def _load(self) -> tuple[dict[str, Any], str, dict[str, Any]]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise SubscriptionError(f"grok login unreadable at {self.path}: {exc}") from exc
        if not isinstance(data, dict) or not data:
            raise SubscriptionError("grok: not logged in (run `grok login` on the host)")
        key = next(iter(data))
        return data, key, dict(data[key])

    @staticmethod
    def _expires(entry: dict[str, Any]) -> float:
        raw = str(entry.get("expires_at") or "")
        if not raw:
            return 0.0
        try:
            from datetime import datetime

            return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return 0.0

    async def token(self, client: httpx.AsyncClient) -> str:
        data, key, entry = self._load()
        if not entry.get("key"):
            raise SubscriptionError("grok: not logged in (run `grok login` on the host)")
        expires = self._expires(entry)
        if not expires or expires - REFRESH_SKEW_SECONDS > time.time():
            return str(entry["key"])
        async with self._lock:
            data, key, entry = self._load()
            expires = self._expires(entry)
            if not expires or expires - REFRESH_SKEW_SECONDS > time.time():
                return str(entry["key"])
            if not self._token_endpoint:
                issuer = str(entry.get("oidc_issuer") or GROK_ISSUER).rstrip("/")
                discovery = await client.get(issuer + "/.well-known/openid-configuration", headers={"accept": "application/json"})
                self._token_endpoint = str(discovery.json().get("token_endpoint") or issuer + "/oauth2/token")
            response = await client.post(
                self._token_endpoint,
                data={"grant_type": "refresh_token", "client_id": str(entry.get("oidc_client_id") or ""), "refresh_token": str(entry.get("refresh_token") or "")},
                headers={"accept": "application/json", "x-grok-client-version": grok_version(), "x-grok-client-surface": "cli"},
            )
            if response.status_code != 200:
                raise SubscriptionError(f"grok token refresh failed: HTTP {response.status_code} {response.text[:160]}")
            fresh = response.json()
            entry["key"] = fresh.get("access_token") or entry["key"]
            if fresh.get("refresh_token"):
                entry["refresh_token"] = fresh["refresh_token"]
            if fresh.get("expires_in"):
                from datetime import UTC, datetime, timedelta

                entry["expires_at"] = (datetime.now(UTC) + timedelta(seconds=int(fresh["expires_in"]))).isoformat().replace("+00:00", "Z")
            data[key] = entry
            _write_json(self.path, data)
            logger.warning("grok token refreshed")
            return str(entry["key"])

    async def headers(self, client: httpx.AsyncClient) -> dict[str, str]:
        return {"authorization": f"Bearer {await self.token(client)}", **_grok_headers(grok_version())}


# -- Codex: chat completions ⇄ Responses ---------------------------------------------------------------


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    parts = []
    for block in content or []:
        if isinstance(block, dict) and block.get("type") == "text":
            parts.append(str(block.get("text") or ""))
    return "\n".join(parts)


TOOL_IMAGES_CARRIER_HEADER = (
    "[Tool output, not a message from the user: the images below were returned "
    "by the tool calls above.]"
)
"""The first text of the user turn the agent core's adapter adds after a batch of tool results to carry
their pictures, since a chat-completions ``tool`` message takes only a string. The proxy cannot import the
core, so the words are repeated here; a test holds them to the core's own constant."""


def _user_content(content: Any) -> list[dict[str, Any]]:
    if isinstance(content, str):
        return [{"type": "input_text", "text": content}]
    out: list[dict[str, Any]] = []
    for block in content or []:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "text":
            out.append({"type": "input_text", "text": str(block.get("text") or "")})
        elif block.get("type") == "image_url":
            url = block.get("image_url", {}).get("url") if isinstance(block.get("image_url"), dict) else block.get("image_url")
            if url:
                out.append({"type": "input_image", "image_url": str(url), "detail": "auto"})
    return out or [{"type": "input_text", "text": ""}]


REASONING_FORMAT = "openai-responses-v1"
"""The ``format`` of a ``reasoning_details`` entry that holds one Responses reasoning item.

The name and the entry's shape are OpenRouter's convention for carrying a provider's reasoning
through a chat completion and back; the bot keeps the entries on the assistant message and sends
them again unchanged, so the proxy is the only party that reads inside one."""


def reasoning_detail(item: dict[str, Any], index: int) -> dict[str, Any] | None:
    """One finished Responses reasoning item → the ``reasoning_details`` entry the chat stream carries.

    Only an item with its encrypted copy is worth keeping. With ``store`` off the backend keeps
    nothing, so a reasoning item sent back without ``encrypted_content`` names reasoning that no
    longer exists and the request is refused.
    """
    encrypted = item.get("encrypted_content")
    if not isinstance(encrypted, str) or not encrypted:
        return None
    detail: dict[str, Any] = {"type": "reasoning.encrypted", "format": REASONING_FORMAT, "index": index, "data": encrypted, "summary": item.get("summary") or []}
    if item.get("id"):
        detail["id"] = str(item["id"])
    if item.get("content"):
        detail["content"] = item["content"]
    return detail


def reasoning_items_of(message: dict[str, Any]) -> list[dict[str, Any]]:
    """The Responses reasoning items an assistant message's ``reasoning_details`` replay, in order.

    Sent without the item ``id``, as the Codex CLI sends them: with ``store`` off an id points at
    nothing the backend kept, and the encrypted copy is the whole of the item.
    """
    out: list[dict[str, Any]] = []
    for detail in message.get("reasoning_details") or []:
        if not isinstance(detail, dict) or detail.get("format") != REASONING_FORMAT or detail.get("type") != "reasoning.encrypted":
            continue
        if not isinstance(detail.get("data"), str) or not detail["data"]:
            continue
        item: dict[str, Any] = {"type": "reasoning", "summary": detail.get("summary") or [], "encrypted_content": detail["data"]}
        if detail.get("content"):
            item["content"] = detail["content"]
        out.append(item)
    return out


def without_reasoning(sent: dict[str, Any]) -> dict[str, Any]:
    """The same Responses body with every replayed reasoning item left out.

    For the one retry after the backend refuses the encrypted reasoning it was handed (a copy made
    for another model, or one it can no longer read): the model loses that reasoning, which is what
    happened on every request before it was replayed, instead of the run failing.
    """
    return {**sent, "input": [item for item in sent.get("input") or [] if item.get("type") != "reasoning"]}


def refused_reasoning(status: int, text: str) -> bool:
    """Whether a refusal is about the replayed reasoning rather than anything else in the request."""
    lowered = text.lower()
    return status == 400 and ("encrypted" in lowered or "reasoning" in lowered)


def chat_to_responses(
    body: dict[str, Any],
    *,
    identity: CodexIdentity | None = None,
    turn_metadata: dict[str, Any] | None = None,
    verbosity: bool = False,
) -> dict[str, Any]:
    """An OpenAI chat-completions body → the Responses body the Codex backend takes.

    With ``store`` off the backend forgets a response as soon as it has streamed it, so the model's
    reasoning survives to the next request only if the client asks for the encrypted copy and hands
    it back. Without that a reasoning model started every tool step from nothing — the Codex CLI
    replays it on every request, and this does the same: ``include`` asks for it, and the reasoning
    items an assistant turn carries in ``reasoning_details`` go back in front of that turn's output,
    in the order the backend produced them.

    The system prompt travels as a ``developer`` message at the head of ``input``, not in the
    top-level ``instructions`` field: the CLI stopped sending that field (0.162) and the backend is
    free to refuse it once the older CLIs are gone. The message gets the CLI's stable id, derived from
    the conversation and the text, so the same prompt names the same item on every request.

    Against 0.167 the CLI also sends ``reasoning.context``, a model-dependent ``text.verbosity`` and a
    ``client_metadata`` object that mirrors the ``x-codex-*`` headers. ``identity`` carries the ids;
    the caller decides the per-model fields.
    """
    instructions: list[str] = []
    items: list[dict[str, Any]] = []
    held_images: list[dict[str, Any]] = []

    def release_images() -> None:
        if held_images:
            items.append({"type": "message", "role": "user", "content": [{"type": "input_text", "text": TOOL_IMAGES_CARRIER_HEADER}, *held_images]})
            held_images.clear()

    for message in body.get("messages") or []:
        role = message.get("role")
        if role != "tool":
            release_images()
        if role == "system":
            instructions.append(_text_of(message.get("content")))
        elif role == "user":
            items.append({"type": "message", "role": "user", "content": _user_content(message.get("content"))})
        elif role == "assistant":
            items.extend(reasoning_items_of(message))
            text = _text_of(message.get("content"))
            if text:
                items.append({"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]})
            for call in message.get("tool_calls") or []:
                fn = call.get("function") or {}
                items.append({"type": "function_call", "call_id": str(call.get("id") or ""), "name": str(fn.get("name") or ""), "arguments": fn.get("arguments") if isinstance(fn.get("arguments"), str) else json.dumps(fn.get("arguments") or {})})
        elif role == "tool":
            content = message.get("content")
            items.append({"type": "function_call_output", "call_id": str(message.get("tool_call_id") or ""), "output": _text_of(content)})
            if isinstance(content, list):
                held_images.extend(part for part in _user_content(content) if part.get("type") == "input_image")
    release_images()
    cache_key = body.get("prompt_cache_key")
    base = "\n\n".join(i for i in instructions if i.strip())
    if base:
        thread = uuid.uuid5(uuid.NAMESPACE_OID, cache_key if isinstance(cache_key, str) else "")
        items.insert(0, {"type": "message", "id": f"msg_{uuid.uuid5(thread, base)}", "role": "developer", "content": [{"type": "input_text", "text": base}]})
    out: dict[str, Any] = {
        "model": str(body.get("model") or ""),
        "stream": True,
        "input": items,
    }
    tools = []
    for tool in body.get("tools") or []:
        fn = tool.get("function") or {}
        if fn.get("name"):
            tools.append({"type": "function", "name": fn["name"], "description": fn.get("description") or "", "parameters": fn.get("parameters") or {"type": "object", "properties": {}}, "strict": False})
    if tools:
        out["tools"] = tools
    choice = body.get("tool_choice")
    if isinstance(choice, dict) and (choice.get("function") or {}).get("name"):
        out["tool_choice"] = {"type": "function", "name": choice["function"]["name"]}
    elif isinstance(choice, str) and choice in ("auto", "none", "required"):
        out["tool_choice"] = choice
    else:
        # 0.167 sends the default explicitly; a request of its shape without the member is a
        # combination the CLI does not produce.
        out["tool_choice"] = "auto"
    # codex_headers selects Responses Lite, which rejects parallel calls even without tools.
    out["parallel_tool_calls"] = False
    effort = body.get("reasoning_effort")
    if effort:
        out["reasoning"] = {"effort": str(effort), "context": "all_turns"}
    out["store"] = False
    out["include"] = ["reasoning.encrypted_content"]
    if isinstance(cache_key, str) and cache_key:
        # The backend routes requests that share a key to the same cache; the CLI sends its
        # conversation id here, and without one most requests of a long session missed the cache.
        out["prompt_cache_key"] = cache_key
    if verbosity:
        # 0.167 sends this for the models that take it; for others the CLI omits it entirely.
        out["text"] = {"verbosity": "low"}
    if identity is not None and turn_metadata is not None:
        out["client_metadata"] = codex_client_metadata(identity, turn_metadata)
    return out


CODEX_EFFORT_ORDER = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")


def fit_codex_effort(responses_body: dict[str, Any], offered: Any) -> None:
    """Send a level the model's catalogue entry lists: the nearest one, the higher of two equally near.

    The CLI's catalogue (``supported_reasoning_levels``) is what the backend takes for each model, and a
    level outside it is refused. The bot already sends a level the model has; this keeps another caller,
    or a model the catalogue changed under, from a 400. A level is never moved down to ``none``, and a
    model the catalogue does not describe is sent the level as asked."""
    reasoning = responses_body.get("reasoning")
    if not isinstance(reasoning, dict) or not isinstance(offered, list):
        return
    effort = str(reasoning.get("effort") or "")
    levels = [level for level in offered if level in CODEX_EFFORT_ORDER and (level != "none" or effort == "none")]
    if not effort or effort in offered or effort not in CODEX_EFFORT_ORDER or not levels:
        return
    want = CODEX_EFFORT_ORDER.index(effort)
    reasoning["effort"] = min(levels, key=lambda have: (abs(CODEX_EFFORT_ORDER.index(have) - want), -CODEX_EFFORT_ORDER.index(have)))


def _chunk(completion_id: str, model: str, delta: dict[str, Any], finish: str | None = None, usage: dict[str, Any] | None = None) -> str:
    payload: dict[str, Any] = {"id": completion_id, "object": "chat.completion.chunk", "created": int(time.time()), "model": model, "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
    if usage is not None:
        payload["usage"] = usage
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def responses_usage(usage: dict[str, Any]) -> dict[str, Any]:
    prompt = int(usage.get("input_tokens") or 0)
    completion = int(usage.get("output_tokens") or 0)
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": int(usage.get("total_tokens") or prompt + completion),
        "prompt_tokens_details": {"cached_tokens": int((usage.get("input_tokens_details") or {}).get("cached_tokens") or 0)},
        "completion_tokens_details": {"reasoning_tokens": int((usage.get("output_tokens_details") or {}).get("reasoning_tokens") or 0)},
    }


# An SSE comment: every OpenAI-compatible client ignores it, and collect_completion reads only
# ``data: `` lines. Sent for an upstream event that carries nothing to translate, so a model that
# reasons silently still shows the caller a live stream.
KEEPALIVE = ": keepalive\n\n"


STREAM_TRUNCATED = "stream_truncated"
"""The error ``code`` of a stream whose upstream ended before its final event.

The bot reads it as a dropped connection and asks again. Before it the proxy wrote a normal finish and
``[DONE]`` after any end of the upstream body, so a cut answer read as a complete one and a half-written
tool call ran with its braces repaired."""

_RETRY_IN = re.compile(r"try again in\s*(\d+(?:\.\d+)?)\s*(ms|s|seconds?)\b", re.IGNORECASE)


def retry_after_seconds(error: dict[str, Any], *, now: float | None = None) -> float | None:
    """The wait a refusal states, in seconds from now; ``None`` when it states none.

    Read the way the Codex CLI reads a failed response: a ``retry-after`` among the headers the error
    carries, then the reset time of a spent window, then the "try again in 11.054s" its rate-limit
    message spells out. Passed on so a rate limit is retried after the wait it named rather than on
    the bot's own short backoff, which only collected more refusals.
    """
    headers = error.get("headers") if isinstance(error.get("headers"), dict) else {}
    for key, value in headers.items():
        if str(key).lower() == "retry-after":
            try:
                seconds = float(value)
            except (TypeError, ValueError):
                break
            if seconds > 0:
                return seconds
    resets = error.get("resets_at")
    if isinstance(resets, (int, float)) and not isinstance(resets, bool):
        left = float(resets) - (time.time() if now is None else now)
        if left > 0:
            return left
    found = _RETRY_IN.search(str(error.get("message") or ""))
    if found:
        value = float(found.group(1))
        return value / 1000 if found.group(2).lower() == "ms" else value
    return None


def failure_chunk(error: Any, fallback: str) -> str:
    """An upstream failure as the one error chunk the bot classifies: its ``type``, ``code``, message and wait.

    The code is what tells a spent quota from a rate limit from an overloaded server. Only the message
    used to travel, so the bot filed every failure as a server error and retried a spent quota."""
    error = error if isinstance(error, dict) else {"message": str(error or fallback)}
    out: dict[str, Any] = {"message": str(error.get("message") or fallback), "type": str(error.get("type") or "upstream_error")}
    if isinstance(error.get("code"), (str, int)) and not isinstance(error.get("code"), bool) and str(error["code"]):
        out["code"] = error["code"]
    wait = retry_after_seconds(error)
    if wait is not None:
        out["retry_after_seconds"] = round(wait, 3)
    return f"data: {json.dumps({'error': out}, ensure_ascii=False)}\n\n"


def truncated_chunk(upstream: str) -> str:
    return f"data: {json.dumps({'error': {'message': f'the {upstream} stream ended before its final event', 'type': STREAM_TRUNCATED, 'code': STREAM_TRUNCATED}})}\n\n"


def _incomplete_finish(response: dict[str, Any]) -> str:
    """The chat finish for a response the backend stopped short: a filtered answer, otherwise a cut one."""
    reason = (response.get("incomplete_details") or {}).get("reason")
    return "content_filter" if reason == "content_filter" else "length"


async def responses_events_to_chunks(lines: AsyncIterator[str], *, model: str) -> AsyncIterator[str]:
    """Responses SSE lines → chat-completion chunks (text, reasoning summaries, tool calls, usage, finish).

    A finished reasoning item with its encrypted copy becomes one ``reasoning_details`` entry
    (:func:`reasoning_detail`), which the caller keeps on the assistant turn and sends back.

    Events with nothing to translate (created, in_progress, reasoning item boundaries) become a
    keepalive comment, so a long silent reasoning phase is not mistaken for a dead stream. These
    follow real upstream events, never a timer.

    The answer is finished only by a terminal event. ``response.incomplete`` (or a call item that
    ended ``incomplete``) finishes it as ``length``, so the bot never runs the cut call; a body that
    ends with no terminal event at all becomes a :data:`STREAM_TRUNCATED` error and no ``[DONE]``.
    """
    completion_id = f"chatcmpl-{uuid.uuid4().hex[:24]}"
    calls: dict[str, int] = {}
    arguments: dict[int, str] = {}
    reasoning_items = 0
    finish = "stop"
    usage: dict[str, Any] | None = None
    failed: Any = None
    terminal = False
    cut_call = False
    async for raw in lines:
        line = raw.strip()
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if not data or data == "[DONE]":
            continue
        try:
            event = json.loads(data)
        except json.JSONDecodeError:
            continue
        kind = event.get("type")
        spoke = False
        if kind == "response.output_text.delta" and event.get("delta"):
            spoke = True
            yield _chunk(completion_id, model, {"role": "assistant", "content": event["delta"]})
        elif kind in ("response.reasoning_summary_text.delta", "response.reasoning_text.delta") and event.get("delta"):
            spoke = True
            yield _chunk(completion_id, model, {"reasoning_content": event["delta"]})
        elif kind == "response.output_item.added":
            item = event.get("item") or {}
            if item.get("type") == "function_call":
                index = len(calls)
                calls[str(item.get("id") or item.get("call_id") or index)] = index
                spoke = True
                yield _chunk(completion_id, model, {"tool_calls": [{"index": index, "id": str(item.get("call_id") or ""), "type": "function", "function": {"name": str(item.get("name") or ""), "arguments": ""}}]})
                finish = "tool_calls"
        elif kind == "response.function_call_arguments.delta" and event.get("delta"):
            index = calls.get(str(event.get("item_id")), len(calls) - 1 if calls else 0)
            arguments[index] = arguments.get(index, "") + event["delta"]
            spoke = True
            yield _chunk(completion_id, model, {"tool_calls": [{"index": index, "function": {"arguments": event["delta"]}}]})
        elif kind == "response.output_item.done" and (event.get("item") or {}).get("type") == "reasoning":
            # The finished reasoning item, encrypted: handed to the caller whole, to be sent back.
            detail = reasoning_detail(event.get("item") or {}, reasoning_items)
            if detail is not None:
                reasoning_items += 1
                spoke = True
                yield _chunk(completion_id, model, {"reasoning_details": [detail]})
        elif kind in ("response.function_call_arguments.done", "response.output_item.done"):
            item = event.get("item") or {}
            if kind == "response.output_item.done" and item.get("type") == "function_call" and item.get("status") == "incomplete":
                # The backend stopped this call part-way (the output budget, a filter): its arguments
                # are not the ones the model meant, whatever the response says at the end.
                cut_call = True
            if kind == "response.function_call_arguments.done" or item.get("type") == "function_call":
                index = calls.get(str(event.get("item_id") or item.get("id")))
                final = event.get("arguments") if kind == "response.function_call_arguments.done" else item.get("arguments")
                if index is not None and isinstance(final, str):
                    current = arguments.get(index, "")
                    if final.startswith(current) and len(final) > len(current):
                        # Some Codex streams put the complete arguments only on the final item.
                        # Preserve streamed deltas, then fill in the missing suffix exactly once.
                        missing = final[len(current):]
                        arguments[index] = final
                        if final != "{}":
                            logger.warning("Codex function call %d omitted %d streamed argument characters; recovered from final item", index, len(missing))
                        spoke = True
                        yield _chunk(completion_id, model, {"tool_calls": [{"index": index, "function": {"arguments": missing}}]})
        elif kind in ("response.completed", "response.incomplete"):
            terminal = True
            response = event.get("response") or {}
            usage = responses_usage(response.get("usage") or {})
            if kind == "response.incomplete" or response.get("status") == "incomplete":
                finish = _incomplete_finish(response)
        elif kind in ("response.failed", "error"):
            terminal = True
            # A bare ``error`` event carries its code and message at the top level, not under ``error``.
            failed = (event.get("response") or {}).get("error") or event.get("error") or {k: event[k] for k in ("code", "message") if k in event}
        if not spoke:
            yield KEEPALIVE
    if failed is not None:
        yield failure_chunk(failed, "the backend reported a failure")
        return
    if not terminal:
        yield truncated_chunk("Codex")
        return
    if cut_call and finish not in ("length", "content_filter"):
        finish = "length"
    yield _chunk(completion_id, model, {}, finish=finish, usage=usage)
    yield "data: [DONE]\n\n"


async def collect_completion(chunks: AsyncIterator[str], *, model: str) -> dict[str, Any]:
    """The non-streaming shape, assembled from the streamed chunks."""
    text_parts: list[str] = []
    reasoning: list[str] = []
    details: list[dict[str, Any]] = []
    tool_calls: dict[int, dict[str, Any]] = {}
    finish = "stop"
    usage: dict[str, Any] | None = None
    error: dict[str, Any] | None = None
    async for chunk in chunks:
        if not chunk.startswith("data: ") or chunk.strip() == "data: [DONE]":
            continue
        payload = json.loads(chunk[6:])
        if "error" in payload:
            error = payload["error"]
            continue
        if payload.get("usage") is not None:
            usage = payload["usage"]
        for choice in payload.get("choices") or []:
            delta = choice.get("delta") or {}
            if delta.get("content"):
                text_parts.append(delta["content"])
            if delta.get("reasoning_content"):
                reasoning.append(delta["reasoning_content"])
            details.extend(delta.get("reasoning_details") or [])
            for call in delta.get("tool_calls") or []:
                slot = tool_calls.setdefault(int(call.get("index", 0)), {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
                if call.get("id"):
                    slot["id"] = call["id"]
                fn = call.get("function") or {}
                if fn.get("name"):
                    slot["function"]["name"] = fn["name"]
                slot["function"]["arguments"] += fn.get("arguments") or ""
            if choice.get("finish_reason"):
                finish = choice["finish_reason"]
    if error:
        return {"error": error}
    message: dict[str, Any] = {"role": "assistant", "content": "".join(text_parts) or None}
    if reasoning:
        message["reasoning_content"] = "".join(reasoning)
    if details:
        message["reasoning_details"] = details
    if tool_calls:
        message["tool_calls"] = [tool_calls[i] for i in sorted(tool_calls)]
    return {"id": f"chatcmpl-{uuid.uuid4().hex[:24]}", "object": "chat.completion", "created": int(time.time()), "model": model, "choices": [{"index": 0, "message": message, "finish_reason": finish}], "usage": usage or {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}}


# -- usage --------------------------------------------------------------------------------------------


def _quota_window_name(key: str, window: dict[str, Any]) -> str:
    """Name a Codex quota window from its length, not from which slot it sits in.

    Plus used to put five hours in ``primary_window`` and the week in ``secondary_window``.
    A plan with a single window puts that week in ``primary_window`` and leaves the other
    null, so a fixed label reported the week as "5h".
    """
    fallback = {"primary_window": "5h", "secondary_window": "weekly"}.get(key, key)
    raw = window.get("limit_window_seconds")
    if raw is None:
        return fallback
    try:
        seconds = int(raw)
    except (TypeError, ValueError):
        return fallback
    if seconds <= 6 * 3600:
        return "5h"
    if seconds <= 8 * 86400:
        return "weekly"
    if seconds <= 32 * 86400:
        return "monthly"
    return fallback


def codex_usage_view(data: dict[str, Any]) -> dict[str, Any]:
    limits = data.get("rate_limit") or {}
    windows = []
    for key in ("primary_window", "secondary_window"):
        w = limits.get(key) or {}
        if isinstance(w, dict) and w:
            windows.append({"name": _quota_window_name(key, w), "used_percent": float(w.get("used_percent") or 0), "resets_at": w.get("reset_at"), "window_seconds": w.get("limit_window_seconds")})
    models = sorted(k for k, v in (data.get("model_usage") or {}).items() if isinstance(v, dict))
    return {"provider": "codex", "plan": data.get("plan_type"), "limit_reached": bool(limits.get("limit_reached")), "windows": windows, "models": models}


def grok_usage_view(billing: dict[str, Any]) -> dict[str, Any]:
    config = billing.get("config") or {}
    period = config.get("currentPeriod") or {}
    products = [{"product": p.get("product"), "used_percent": p.get("usagePercent")} for p in config.get("productUsage") or [] if isinstance(p, dict)]
    resets = period.get("end")
    windows = [{"name": "weekly", "used_percent": float(config.get("creditUsagePercent") or 0), "resets_at": resets}]
    return {"provider": "grok", "plan": "SuperGrok / X Premium", "limit_reached": float(config.get("creditUsagePercent") or 0) >= 100, "windows": windows, "products": products}


__all__ = [
    "CODEX_BASE",
    "CODEX_FALLBACK_CATALOGUE",
    "CODEX_FALLBACK_MODELS",
    "GROK_BASE",
    "CodexAuth",
    "GrokAuth",
    "SubscriptionError",
    "chat_to_responses",
    "codex_headers",
    "codex_usage_view",
    "collect_completion",
    "fit_codex_effort",
    "grok_usage_view",
    "grok_version",
    "KEEPALIVE",
    "REASONING_FORMAT",
    "reasoning_detail",
    "reasoning_items_of",
    "refused_reasoning",
    "responses_events_to_chunks",
    "retry_after_seconds",
    "STREAM_TRUNCATED",
    "failure_chunk",
    "truncated_chunk",
    "without_reasoning",
]


OPENCODE_GO_BASE = "https://opencode.ai/zen/go/v1"


class PlanKeyAuth:
    """A prepaid plan's plain API key (OpenCode Go, the Z.AI, MiniMax and Kimi plans): no login to refresh.

    ``lookup`` reads the key at each call. The proxy passes one that sees its keys file, because a key
    saved from the app lands there and never in this process's environment: read from the environment,
    the allowance stayed "not connected" until a restart.
    """

    def __init__(self, env_var: str, lookup: Callable[[str], str] | None = None) -> None:
        self.env_var = env_var
        self.lookup = lookup or (lambda var: os.environ.get(var, ""))

    def available(self) -> bool:
        return bool(self.lookup(self.env_var))

    async def headers(self, client: httpx.AsyncClient) -> dict[str, str]:
        return {"authorization": f"Bearer {self.lookup(self.env_var)}"}


def opencode_usage_view(data: dict[str, Any]) -> dict[str, Any]:
    """``GET /zen/go/v1/usage`` → the three allowance windows (5 h rolling, weekly, monthly) as percent used."""
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else data
    names = (("rolling", "5 h"), ("weekly", "weekly"), ("monthly", "monthly"))
    windows = []
    for key, name in names:
        w = usage.get(key) if isinstance(usage, dict) else None
        if not isinstance(w, dict):
            continue
        windows.append({"name": name, "used_percent": float(w.get("percent") or 0), "resets_at": w.get("resetsAt"), "status": w.get("status")})
    reached = any(w["used_percent"] >= 100 or (w.get("status") not in (None, "ok")) for w in windows)
    return {"provider": "opencode", "plan": "OpenCode Go", "limit_reached": reached, "windows": windows}



ZAI_QUOTA_PATH = "/api/monitor/usage/quota/limit"
"""The Coding Plan's quota, on the host of the plan's own address (``api.z.ai``, or ``open.bigmodel.cn`` for
the mainland plan). Not a documented API: it is what the vendor's console and its usage plugin for coding
tools read, and its answer is the one shape the tests hold it to."""
ZAI_UNIT_SECONDS = {3: 3600, 4: 86400, 5: 30 * 86400, 6: 7 * 86400}
"""A limit's period is ``number`` of ``unit``. Seen on the vendor: 3 (hours: the 5-hour window is 5 of it),
5 (months: the tool-call ceiling) and 6 (weeks). Days are the gap between them and a guess; a unit not
here is named by its place instead."""
ZAI_REFUSED_KEY_CODES = frozenset({1000, 1001, 1002, 1003, 1004})
"""The vendor's codes for a key it does not accept (refused, missing, invalid, expired). It answers them
with HTTP 200 and a Chinese message, which would reach the Usage screen as it is."""
ZAI_TOOL_LIMIT = "TIME_LIMIT"
"""The limit on web search, reader and other tool calls, counted in calls rather than in model use."""


def _zai_window_name(seconds: int | None, kind: str, place: int) -> str:
    """A window's name from its length, the way the other plans name theirs ("5h", "weekly", "monthly")."""
    if kind == ZAI_TOOL_LIMIT:
        return "tools"
    if seconds is None:
        return ("5h", "weekly")[place] if place < 2 else f"limit {place + 1}"
    return period_name(seconds)


def period_name(seconds: int) -> str:
    """A window's name from its length in seconds, as every plan's windows are named: "5h", "1d", "weekly",
    "monthly". One namer for all of them, because the readings are kept and forecast by name, and the app
    turns exactly these names into words."""
    if seconds < 86400:
        return f"{seconds // 3600}h" if seconds % 3600 == 0 else f"{seconds // 60}m"
    if seconds == 7 * 86400:
        return "weekly"
    if 28 * 86400 <= seconds <= 31 * 86400:
        return "monthly"
    return f"{seconds // 86400}d"


def zai_usage_view(data: dict[str, Any]) -> dict[str, Any]:
    """``GET /api/monitor/usage/quota/limit`` → the plan's windows (5 h, weekly, the monthly tool calls) as percent used.

    The vendor answers a refused or expired key with HTTP 200 and ``success: false``, so the body decides,
    not the status. A key with no plan behind it has no limits, and says so rather than showing no bars.
    """
    if data.get("success") is False or data.get("code") not in (None, 200):
        code = data.get("code")
        if code in ZAI_REFUSED_KEY_CODES:
            raise SubscriptionError(f"z.ai refused the key (code {code}): it is wrong or expired")
        raise SubscriptionError(f"z.ai usage: {str(data.get('msg') or 'refused')[:120]} (code {code})")
    body = data.get("data") if isinstance(data.get("data"), dict) else {}
    windows = []
    place = 0
    for limit in body.get("limits") or []:
        if not isinstance(limit, dict):
            continue
        kind = str(limit.get("type") or "")
        unit, number = limit.get("unit"), limit.get("number")
        seconds = ZAI_UNIT_SECONDS[unit] * int(number) if unit in ZAI_UNIT_SECONDS and isinstance(number, int) and number > 0 else None
        name = _zai_window_name(seconds, kind, place)
        if kind != ZAI_TOOL_LIMIT:
            place += 1
        # The share from the counts: ``percentage`` is a whole number, and a window that is 0.4 % spent read
        # as idle to the forecast for hours.
        allowance, spent = limit.get("usage"), limit.get("currentValue")
        if isinstance(allowance, int | float) and allowance > 0 and isinstance(spent, int | float):
            used = round(100.0 * spent / allowance, 2)
        else:
            used = float(limit.get("percentage") or 0)
        # Milliseconds; absent while a window has not started (a 5-hour window opens with the first call).
        reset = limit.get("nextResetTime")
        resets_at = reset / 1000 if isinstance(reset, int | float) and reset > 1e12 else reset if isinstance(reset, int | float) and reset > 0 else None
        windows.append({"name": name, "used_percent": used, "resets_at": resets_at, "window_seconds": seconds})
    if not windows:
        raise SubscriptionError("z.ai: this key has no Coding Plan")
    level = str(body.get("level") or "").strip()
    plan = f"GLM Coding {level.title()}" if level else "GLM Coding Plan"
    return {"provider": "zai_coding", "plan": plan, "limit_reached": any(w["used_percent"] >= 100 for w in windows), "windows": windows}


def _number(value: Any) -> float | None:
    """A count, share or time the vendor may send as a number or as a numeric string; None for anything else
    (a bool, an empty string, a word), so a field that is not understood is left out instead of guessed."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return None
    return None


def _iso_seconds(value: Any) -> float | None:
    """An ISO-8601 time ("2026-09-30T04:20:09.284739Z") as epoch seconds, the unit every other window's reset is
    given in. Kimi sends nanosecond fractions, which ``fromisoformat`` refuses, so the fraction is cut to
    microseconds first; an unreadable time is no reset rather than a failed reading."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip().replace("Z", "+00:00")
    text = re.sub(r"(\.\d{6})\d+", r"\1", text)
    try:
        from datetime import UTC, datetime

        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    return (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).timestamp()


def unreadable_usage(plan: str, reason: str) -> SubscriptionError:
    """The one sentence for an answer whose shape is not understood: the vendor's usage endpoints are not
    documented, and a changed shape must read as that, never as an empty or a made-up allowance."""
    return SubscriptionError(f"{plan}: could not read the plan's usage: {reason}")


MINIMAX_QUOTA_PATHS = ("/v1/token_plan/remains", "/v1/api/openplatform/coding_plan/remains")
"""The plan's usage, on the host of the plan's own address (``api.minimax.io``, or the mainland host the
operator points ``KEYPROXY_UPSTREAM_MINIMAX_PLAN`` at). The first is the one MiniMax's docs and its ``mmx quota``
command read with a plan key; the second is the older Coding Plan path, which community tools fall back to
because an older plan's key is refused on the new one."""
MINIMAX_REFUSED_KEY_CODES = {
    1004: "it is missing or does not match the account",
    2049: "it is not a valid key",
    2057: "it is not a plan key: a pay-as-you-go key has no plan usage",
}
"""``base_resp.status_code`` values from MiniMax's error table, answered with HTTP 200."""
MINIMAX_NO_PLAN_CODE = 2062
"""On the usage endpoint, the vendor's docs say: no active plan behind the key (elsewhere a rate limit)."""
MINIMAX_UNLIMITED = 3
"""``current_*_status``: 1 normal, 2 spent, 3 unlimited (the vendor CLI's types). Status 3 with no allowance is
also how a model outside the plan is listed, so such a window has no bar."""
MINIMAX_SPENT = 2


def _minimax_window(entry: dict[str, Any], prefix: str, start_key: str, end_key: str) -> dict[str, Any] | None:
    """One window of a ``model_remains`` entry as percent used, or None when it has no limit or nothing
    readable. ``prefix`` is ``current_interval`` or ``current_weekly``."""
    status = _number(entry.get(f"{prefix}_status"))
    if status == MINIMAX_UNLIMITED:
        return None
    remaining_percent = _number(entry.get(f"{prefix}_remaining_percent"))
    total = _number(entry.get(f"{prefix}_total_count"))
    count = _number(entry.get(f"{prefix}_usage_count"))
    if remaining_percent is not None:
        # The current plans give the share left and leave the counts at 0; the vendor's own clients read it first.
        used = round(min(100.0, max(0.0, 100.0 - remaining_percent)), 2)
    elif total is not None and total > 0 and count is not None:
        # ``usage_count`` is what is LEFT, not what was spent, whatever its name says: MiniMax fixed its own CLI
        # for reading it the other way round (one report: 1417 of 1500 "used", spent after 83 more calls).
        used = round(min(100.0, max(0.0, 100.0 * (total - count) / total)), 2)
    elif status == MINIMAX_SPENT:
        used = 100.0
    else:
        return None
    start, end = _number(entry.get(start_key)), _number(entry.get(end_key))
    seconds = int((end - start) / 1000) if start is not None and end is not None and end > start else None
    return {"used_percent": used, "resets_at": end / 1000 if end is not None and end > 0 else None, "window_seconds": seconds}


def _minimax_text_quota(name: str) -> bool:
    """The shared text quota the agent spends: ``general`` on the current plans, ``MiniMax-M*`` on older ones."""
    return name == "general" or name.lower().startswith("minimax-m")


def minimax_usage_view(data: dict[str, Any]) -> dict[str, Any]:
    """``GET /v1/token_plan/remains`` → the plan's 5-hour and weekly windows as percent used.

    The text quota's windows are named "5h" and "weekly" like every plan's; another model with a limit of its
    own (video, speech, image) keeps its name before the window ("video · weekly"). Times are milliseconds.
    """
    if not isinstance(data, dict):
        raise unreadable_usage("MiniMax", "the answer is not an object")
    body = data.get("data") if isinstance(data.get("data"), dict) and "model_remains" in data["data"] else data
    status = body.get("base_resp") if isinstance(body.get("base_resp"), dict) else data.get("base_resp")
    code = _number(status.get("status_code")) if isinstance(status, dict) else None
    if code not in (None, 0):
        number = int(code)
        if number in MINIMAX_REFUSED_KEY_CODES:
            raise SubscriptionError(f"MiniMax refused the key (code {number}): {MINIMAX_REFUSED_KEY_CODES[number]}")
        if number == MINIMAX_NO_PLAN_CODE:
            raise SubscriptionError(f"MiniMax: no active plan behind this key, or its usage is asked too often (code {number})")
        message = str(status.get("status_msg") or "refused")[:120] if isinstance(status, dict) else "refused"
        raise SubscriptionError(f"MiniMax usage: {message} (code {number})")
    entries = body.get("model_remains")
    if not isinstance(entries, list):
        raise unreadable_usage("MiniMax", "the answer has no model_remains list")
    windows: list[dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        model = str(entry.get("model_name") or "").strip()
        text = _minimax_text_quota(model)
        for prefix, start_key, end_key, nominal in (("current_interval", "start_time", "end_time", None), ("current_weekly", "weekly_start_time", "weekly_end_time", 7 * 86400)):
            window = _minimax_window(entry, prefix, start_key, end_key)
            if window is None:
                continue
            seconds = window["window_seconds"] or nominal
            # The docs give the text quota a 5-hour short window; another model's short window is a day on the
            # older plans, so without its times it is called by what it is rather than by a guessed length.
            period = period_name(seconds) if seconds else "5h" if text else "interval"
            name = period if text else f"{model or 'model'} · {period}"
            if any(w["name"] == name for w in windows):
                continue
            windows.append({"name": name, **window, "window_seconds": seconds})
    if not windows:
        raise unreadable_usage("MiniMax", "no model in the answer has a limit")
    spent = any(_number(e.get(f"{p}_status")) == MINIMAX_SPENT for e in entries if isinstance(e, dict) and _minimax_text_quota(str(e.get("model_name") or "")) for p in ("current_interval", "current_weekly"))
    return {"provider": "minimax_plan", "plan": "", "limit_reached": spent or any(w["used_percent"] >= 100 for w in windows), "windows": windows}


KIMI_USAGE_PATH = "/usages"
"""Under the plan's own address (``…/coding/v1``): what Moonshot's ``kimi`` CLIs call for their ``/usage``
command. Not in the public docs; the CLIs' parsers are the reference."""
KIMI_POOLS = (("limit_5h", "5h", 5 * 3600), ("limit_7d", "weekly", 7 * 86400), ("limit_month_total", "monthly", 30 * 86400))
"""The ratio pools of the current answer, by the names the vendor client gives them. ``limit_month_code`` is
left out on purpose: it is the code share inside the monthly total, not an allowance of its own."""
KIMI_TIME_UNITS = {"TIME_UNIT_SECOND": 1, "TIME_UNIT_MINUTE": 60, "TIME_UNIT_HOUR": 3600, "TIME_UNIT_DAY": 86400}


def _kimi_counted(detail: dict[str, Any]) -> float | None:
    """Percent used from a ``{limit, used, remaining}`` detail (counts arrive as strings), or None."""
    limit = _number(detail.get("limit"))
    used = _number(detail.get("used"))
    if used is None:
        remaining = _number(detail.get("remaining"))
        used = limit - remaining if limit is not None and remaining is not None else None
    if limit is None or limit <= 0 or used is None:
        return None
    return round(min(100.0, max(0.0, 100.0 * used / limit)), 2)


def _kimi_reset(detail: dict[str, Any]) -> float | None:
    for key in ("reset_time", "resetTime", "reset_at", "resetAt"):
        found = _iso_seconds(detail.get(key))
        if found is not None:
            return found
    return None


def kimi_usage_view(data: dict[str, Any]) -> dict[str, Any]:
    """``GET …/coding/v1/usages`` → the membership's 5-hour, weekly and monthly windows as percent used.

    Two shapes are answered, sometimes in one body: the current ratio pools (``usages.limit_5h`` …, a used
    ratio and an ISO reset) and the older counts (``limits[]`` with a window length, and ``usage``, which the
    vendor CLI labelled the weekly limit). Where both name the same window the counts win: one live answer
    had the 5-hour pool at 0 while its counts said 68 of 100.
    """
    if not isinstance(data, dict):
        raise unreadable_usage("Kimi Code", "the answer is not an object")
    found: dict[str, dict[str, Any]] = {}
    pools = data.get("usages") if isinstance(data.get("usages"), dict) else {}
    for key, name, seconds in KIMI_POOLS:
        pool = pools.get(key)
        ratio = _number(pool.get("used_ratio")) if isinstance(pool, dict) else None
        if ratio is None:
            continue
        found[name] = {"name": name, "used_percent": round(min(100.0, max(0.0, 100.0 * ratio)), 2), "resets_at": _kimi_reset(pool), "window_seconds": seconds}
    for item in data.get("limits") or []:
        if not isinstance(item, dict):
            continue
        window = item.get("window") if isinstance(item.get("window"), dict) else item
        detail = item.get("detail") if isinstance(item.get("detail"), dict) else item
        duration = _number(window.get("duration"))
        unit = KIMI_TIME_UNITS.get(str(window.get("timeUnit") or ""))
        used = _kimi_counted(detail)
        if duration is None or duration <= 0 or unit is None or used is None:
            continue
        seconds = int(duration * unit)
        name = period_name(seconds)
        found[name] = {"name": name, "used_percent": used, "resets_at": _kimi_reset(detail), "window_seconds": seconds}
    overall = data.get("usage")
    if isinstance(overall, dict):
        used = _kimi_counted(overall)
        if used is not None:
            found["weekly"] = {"name": "weekly", "used_percent": used, "resets_at": _kimi_reset(overall), "window_seconds": 7 * 86400}
    if not found:
        raise unreadable_usage("Kimi Code", "the answer has no limits in it")
    order = {"5h": 0, "weekly": 1, "monthly": 2}
    windows = sorted(found.values(), key=lambda w: (order.get(w["name"], 3), w["window_seconds"] or 0))
    return {"provider": "kimi_coding", "plan": "", "limit_reached": any(w["used_percent"] >= 100 for w in windows), "windows": windows}


def kimi_error_words(status: int, body: Any) -> str:
    """Why the usage endpoint refused, in words: the vendor client's own reading of a 401 and a 404, otherwise
    the message the body carries (``message``, ``error_description``, ``detail`` or ``error.message``)."""
    if status in (401, 403):
        return f"Kimi Code refused the key (HTTP {status}): it is wrong or expired, or belongs to the other region's address"
    if status == 404:
        return "Kimi Code usage: HTTP 404: the plan's address should end in /coding/v1"
    message = ""
    if isinstance(body, dict):
        error = body.get("error")
        for value in (body.get("message"), body.get("error_description"), body.get("detail"), error.get("message") if isinstance(error, dict) else error):
            if isinstance(value, str) and value.strip():
                message = value.strip()
                break
    return f"Kimi Code usage: HTTP {status}" + (f": {message[:120]}" if message else "")
