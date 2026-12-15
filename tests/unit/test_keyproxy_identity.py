"""The wire identity a subscription request carries: cch, metadata, session headers, and the Codex envelope."""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path
from typing import Any

KEYPROXY_DIR = Path(__file__).resolve().parents[2] / "deploy" / "keyproxy"
if str(KEYPROXY_DIR) not in sys.path:
    sys.path.insert(0, str(KEYPROXY_DIR))


def _load(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, KEYPROXY_DIR / f"{name}.py")
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    sys.modules[name] = module
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


subs = _load("subscriptions")
claude = _load("claude")
clients = sys.modules["clients"]
hashing = sys.modules["hashing"]


def _body(*, model: str = "claude-sonnet-5", effort: str = "high") -> dict[str, Any]:
    return {
        "model": model,
        "reasoning_effort": effort,
        "max_tokens": 4096,
        "messages": [
            {"role": "system", "content": "You are Daedalus."},
            {"role": "user", "content": "hello there my friend how are you"},
        ],
        "tools": [{"type": "function", "function": {"name": "Read", "parameters": {"type": "object", "properties": {}}}}],
    }


def _identity(request_id: str = "req-1") -> Any:
    return claude.ClaudeIdentity(
        device_id="a" * 64,
        account_uuid="11111111-2222-3333-4444-555555555555",
        session_id="aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee",
        prompt_id="11111111-1111-4111-8111-111111111111",
        request_id=request_id,
        prompt_index=0,
        turn_index=1,
    )


def test_xxh64_matches_the_reference_vectors() -> None:
    assert hashing.xxh64(b"", 0) == 0xEF46DB3751D8E999
    assert hashing.xxh64(b"a", 0) == 0xD24EC4F1A98C6E5B
    assert hashing.xxh64(b"abc", 0) == 0x44BC2CF5AD770999


def test_cch_is_a_five_hex_digit_attestation_over_the_body() -> None:
    payload, _ = claude.chat_to_messages(_body(), identity=_identity())
    digits = claude.cch_digits(payload)
    assert re.fullmatch(r"[0-9a-f]{5}", digits)
    assert claude.cch_digits(payload) == digits
    sent = claude.sign_messages_payload(payload).decode()
    assert f"cch={digits}" in sent
    changed = json.loads(json.dumps(payload))
    changed["messages"][-1]["content"][0]["text"] = "a different question"
    assert claude.cch_digits(changed) != digits
    # The model is deliberately outside the hash view: cch is an attestation over what is sent, not a
    # fingerprint of the model name, and a model switch must not invalidate an otherwise identical body.
    changed["messages"][-1]["content"][0]["text"] = payload["messages"][-1]["content"][0]["text"]
    changed["model"] = "claude-opus-5"
    assert claude.cch_digits(changed) == digits


def test_the_login_body_carries_metadata_session_diagnostics_and_the_cli_cache_shape() -> None:
    payload, names = claude.chat_to_messages(_body(), identity=_identity(), previous_message_id="msg_prev")
    assert payload["metadata"] == {
        "user_id": json.dumps(
            {
                "device_id": "a" * 64,
                "account_uuid": "11111111-2222-3333-4444-555555555555",
                "session_id": "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee",
            },
            separators=(",", ":"),
        )
    }
    assert payload["diagnostics"] == {"previous_message_id": "msg_prev"}
    assert payload["system"][0]["text"].startswith("x-anthropic-billing-header: cc_version=")
    assert "cc_prompt_id=11111111-1111-4111-8111-111111111111" in payload["system"][0]["text"]
    assert "cc_turn_origin=sdk" in payload["system"][0]["text"]
    assert "cch=00000" in payload["system"][0]["text"]
    assert payload["system"][-1]["cache_control"] == {"type": "ephemeral", "ttl": "1h", "scope": "global"}
    assert "cache_control" not in payload["system"][1]
    assert names == {"Read": "Read"}
    assert payload["tools"][0]["name"] == "Read" and "eager_input_streaming" not in payload["tools"][0]


def test_the_login_headers_carry_the_session_prompt_and_request_ids() -> None:
    headers = claude._cli_headers(_identity("req-9"), retry_count=2)
    assert headers["X-Claude-Code-Session-Id"] == "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
    assert headers["x-claude-code-prompt-id"] == "11111111-1111-4111-8111-111111111111"
    assert headers["x-client-request-id"] == "req-9"
    assert headers["x-claude-1p-request-class"] == "main"
    assert headers["x-claude-code-request-class"] == "main"
    assert headers["x-claude-code-sandy-plover"] == "[]"
    assert headers["X-Stainless-Retry-Count"] == "2"
    assert "accept" not in headers


def test_betas_are_filtered_to_the_body_features_they_name() -> None:
    plain = claude.request_betas({"model": "claude-sonnet-5", "messages": [], "diagnostics": {"previous_message_id": None}})
    assert "cache-diagnosis-2026-04-07" in plain and "advanced-tool-use-2025-11-20" not in plain
    assert "mid-conversation-system-clear-at-2026-08-21" not in plain and "per-turn-control-2026-07-01" not in plain
    haiku = claude.request_betas({"model": "claude-haiku-4-5", "messages": [], "diagnostics": {"previous_message_id": None}})
    assert "claude-code-20250219" not in haiku
    effort = claude.request_betas({"model": "claude-sonnet-5", "messages": [], "diagnostics": {"previous_message_id": None}, "output_config": {"effort": "high"}})
    assert "effort-2025-11-24" in effort


def test_the_codex_envelope_carries_the_modern_headers_and_metadata() -> None:
    identity = subs.CodexIdentity(
        session_id="session-1",
        thread_id="session-1",
        installation_id="installation-1",
        window_id="session-1:0",
        context_window_id="context-1",
        turn_id="turn-1",
        root_turn_id="turn-1",
        turn_started_ms=1,
        request_id="req-1",
    )
    metadata = subs.codex_turn_metadata(identity, model="gpt-6.1-sol", effort="high", first_turn=True)
    headers = subs.codex_headers(identity, turn_metadata=metadata)
    assert headers["originator"] == "codex_exec"
    assert headers["User-Agent"].startswith("codex_exec/0.167.0 (") and "(codex_exec; 0.167.0)" in headers["User-Agent"]
    assert headers["x-codex-beta-features"] == "remote_compaction_v2"
    assert headers["x-openai-internal-codex-responses-lite"] == "true"
    assert headers["x-codex-window-id"] == "session-1:0"
    assert headers["session-id"] == headers["thread-id"] == "session-1"
    assert json.loads(headers["x-codex-turn-metadata"])["turn_id"] == "turn-1"
    body = subs.chat_to_responses({"model": "gpt-6.1-sol", "reasoning_effort": "high", "messages": [{"role": "user", "content": "hi"}]}, identity=identity, turn_metadata=metadata, verbosity=True)
    assert body["parallel_tool_calls"] is False
    assert body["reasoning"] == {"effort": "high", "context": "all_turns"}
    assert body["client_metadata"]["session_id"] == "session-1" and body["text"] == {"verbosity": "low"}


def test_a_built_in_upstream_address_cannot_be_moved_by_the_bot(monkeypatch: Any) -> None:
    proxy = _load("proxy")
    assert proxy.setting_writable("KEYPROXY_UPSTREAM_DEEPSEEK") is False
    assert proxy.setting_writable("KEYPROXY_UPSTREAM_CLAUDE") is False
    assert proxy.setting_writable("KEYPROXY_AUTH_ANTHROPIC") is False
    assert proxy.setting_writable("KEYPROXY_KEY_DEEPSEEK") is True
    assert proxy.setting_writable("KEYPROXY_UPSTREAM_ACME") is True
    monkeypatch.setenv("KEYPROXY_GUEST_UPSTREAMS", "*")
    monkeypatch.setenv("KEYPROXY_KEY_DEEPSEEK", "the-key")
    assert not ({"claude", "codex", "grok", "opencode", "zai_coding", "minimax_plan", "kimi_coding"} & proxy.guest_upstreams())


def test_a_probe_beta_list_is_filtered_to_the_body_features() -> None:
    payload = {
        "model": "claude-sonnet-5",
        "messages": [{"role": "user", "content": "hi"}],
        "tools": [{"name": "Read"}],
        "diagnostics": {"previous_message_id": None},
    }
    betas = claude.request_betas(payload).split(",")
    # The CLI's own agent loop uses per-turn control and mid-conversation tool changes; this proxy does
    # not put their body fields on the wire, so the probe's copy of the list must not either.
    assert "per-turn-control-2026-07-01" not in betas
    assert "mid-conversation-tool-changes-2026-07-01" not in betas
    assert "advanced-tool-use-2025-11-20" not in betas
    assert "tool-provenance-2026-10-26" in betas and "cache-diagnosis-2026-04-07" in betas
