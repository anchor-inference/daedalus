"""The key proxy's subscription upstreams: Codex chat ⇄ Responses translation, Grok identity headers, usage views."""

from __future__ import annotations

import importlib.util
import json
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from aiohttp.test_utils import TestClient, TestServer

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
claude_mod = _load("claude")
proxy = _load("proxy")
clients_mod = sys.modules["clients"]


def test_chat_body_becomes_a_responses_body() -> None:
    body = {
        "model": "gpt-5.6-terra",
        "messages": [
            {"role": "system", "content": "Be terse."},
            {"role": "user", "content": [{"type": "text", "text": "open x"}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "Read", "arguments": "{\"path\": \"x\"}"}}]},
            {"role": "tool", "tool_call_id": "c1", "content": "contents"},
        ],
        "tools": [{"type": "function", "function": {"name": "Read", "description": "read", "parameters": {"type": "object", "properties": {"path": {"type": "string"}}}}}],
        "tool_choice": {"type": "function", "function": {"name": "Read"}},
        "max_tokens": 500,
        "reasoning_effort": "high",
    }
    out = subs.chat_to_responses(body)
    assert "instructions" not in out and out["store"] is False and out["stream"] is True and "max_output_tokens" not in out
    assert [i["type"] for i in out["input"]] == ["message", "message", "function_call", "function_call_output"]
    developer = out["input"][0]
    assert developer["role"] == "developer" and developer["content"] == [{"type": "input_text", "text": "Be terse."}]
    assert out["input"][1]["content"][1]["type"] == "input_image"
    assert out["input"][2] == {"type": "function_call", "call_id": "c1", "name": "Read", "arguments": "{\"path\": \"x\"}"}
    assert out["tools"][0]["name"] == "Read" and out["tool_choice"] == {"type": "function", "name": "Read"} and out["reasoning"] == {"effort": "high", "context": "all_turns"}


async def _lines(events: list[dict[str, Any]]) -> Any:
    for e in events:
        yield f"event: {e['type']}"
        yield f"data: {json.dumps(e)}"
        yield ""


async def test_responses_events_become_chat_chunks() -> None:
    events = [
        {"type": "response.created", "response": {}},
        {"type": "response.reasoning_summary_text.delta", "delta": "thinking"},
        {"type": "response.output_text.delta", "delta": "Hello"},
        {"type": "response.output_item.added", "item": {"type": "function_call", "id": "fc_1", "call_id": "call_1", "name": "Read"}},
        {"type": "response.function_call_arguments.delta", "item_id": "fc_1", "delta": "{\"path\":"},
        {"type": "response.function_call_arguments.delta", "item_id": "fc_1", "delta": " \"x\"}"},
        {"type": "response.completed", "response": {"status": "completed", "usage": {"input_tokens": 10, "output_tokens": 4, "input_tokens_details": {"cached_tokens": 3}, "output_tokens_details": {"reasoning_tokens": 2}}}},
    ]
    chunks = [json.loads(c[6:]) async for c in subs.responses_events_to_chunks(_lines(events), model="m") if c.startswith("data: {")]
    deltas = [c["choices"][0]["delta"] for c in chunks]
    assert deltas[0] == {"reasoning_content": "thinking"} and deltas[1]["content"] == "Hello"
    assert deltas[2]["tool_calls"][0]["id"] == "call_1" and deltas[2]["tool_calls"][0]["function"]["name"] == "Read"
    assert "".join(d["tool_calls"][0]["function"]["arguments"] for d in deltas[2:5]) == "{\"path\": \"x\"}"
    assert chunks[-1]["choices"][0]["finish_reason"] == "tool_calls" and chunks[-1]["usage"] == {"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14, "prompt_tokens_details": {"cached_tokens": 3}, "completion_tokens_details": {"reasoning_tokens": 2}}
    full = await subs.collect_completion(subs.responses_events_to_chunks(_lines(events), model="m"), model="m")
    assert full["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"] == "{\"path\": \"x\"}" and full["choices"][0]["message"]["content"] == "Hello"
    failed = [{"type": "response.failed", "response": {"error": {"message": "nope"}}}]
    assert (await subs.collect_completion(subs.responses_events_to_chunks(_lines(failed), model="m"), model="m"))["error"]["message"] == "nope"


async def test_codex_function_call_final_item_recovers_missing_arguments() -> None:
    events = [
        {"type": "response.output_item.added", "item": {"type": "function_call", "id": "fc_1", "call_id": "call_1", "name": "Read"}},
        {"type": "response.function_call_arguments.delta", "item_id": "fc_1", "delta": "{\"path\":"},
        {"type": "response.function_call_arguments.done", "item_id": "fc_1", "arguments": "{\"path\":\"file\"}"},
        {"type": "response.output_item.done", "item": {"type": "function_call", "id": "fc_1", "call_id": "call_1", "name": "Read", "arguments": "{\"path\":\"file\"}"}},
        {"type": "response.completed", "response": {"status": "completed", "usage": {}}},
    ]
    full = await subs.collect_completion(subs.responses_events_to_chunks(_lines(events), model="m"), model="m")
    assert full["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"] == '{"path":"file"}'

    events.pop(1)
    full = await subs.collect_completion(subs.responses_events_to_chunks(_lines(events), model="m"), model="m")
    assert full["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"] == '{"path":"file"}'

    events.pop(1)
    full = await subs.collect_completion(subs.responses_events_to_chunks(_lines(events), model="m"), model="m")
    assert full["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"] == '{"path":"file"}'


def test_grok_version_is_the_mounted_cli_name_when_it_is_newer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "grok"
    blob = home / "downloads" / "grok-9.2.3-linux-x86_64"
    blob.parent.mkdir(parents=True)
    blob.write_bytes(b"")
    (home / "bin").mkdir()
    (home / "bin" / "grok").symlink_to(blob)
    monkeypatch.setenv("KEYPROXY_GROK_AUTH", str(home / "auth.json"))
    monkeypatch.delenv("KEYPROXY_GROK_CLIENT_VERSION", raising=False)
    assert subs.grok_version() == "9.2.3"
    # An installed CLI older than the built-in version is not the one the chat proxy still takes.
    blob.rename(home / "downloads" / "grok-0.1.0-linux-x86_64")
    (home / "bin" / "grok").unlink()
    (home / "bin" / "grok").symlink_to(home / "downloads" / "grok-0.1.0-linux-x86_64")
    assert subs.grok_version() == clients_mod.SPECS["grok"].defaults["version"]
    monkeypatch.setenv("KEYPROXY_GROK_CLIENT_VERSION", "9.9.9")
    assert subs.grok_version() == "9.9.9"


def test_usage_views() -> None:
    codex = subs.codex_usage_view({"plan_type": "plus", "rate_limit": {"limit_reached": True, "primary_window": {"used_percent": 0, "reset_at": 1}, "secondary_window": {"used_percent": 100, "reset_at": 2}}, "model_usage": {"gpt-6-astra": {}, "gpt-5.6-terra": {}}})
    assert codex["limit_reached"] and [w["name"] for w in codex["windows"]] == ["5h", "weekly"] and codex["models"] == ["gpt-5.6-terra", "gpt-6-astra"]
    # A single weekly window arrives in primary_window. Naming that slot "5h" told the Usage screen the wrong clock.
    week = subs.codex_usage_view({"plan_type": "prolite", "rate_limit": {"limit_reached": False, "primary_window": {"used_percent": 86, "reset_at": 1, "limit_window_seconds": 604800}, "secondary_window": None}})
    assert [w["name"] for w in week["windows"]] == ["weekly"] and week["windows"][0]["used_percent"] == 86.0
    grok = subs.grok_usage_view({"config": {"currentPeriod": {"end": "2026-09-10T02:13:38+00:00"}, "creditUsagePercent": 59.0, "productUsage": [{"product": "GrokBuild", "usagePercent": 59.0}]}})
    assert grok["windows"][0]["used_percent"] == 59.0 and grok["products"][0]["product"] == "GrokBuild" and not grok["limit_reached"]
    claude = claude_mod.claude_usage_view(
        {"five_hour": {"utilization": 3.0, "resets_at": "2026-09-10T00:20:00+00:00"}, "seven_day": {"utilization": 12.0, "resets_at": "2026-09-14T20:00:00+00:00"}, "extra_usage": {"is_enabled": False}, "limits": [{"kind": "weekly_scoped", "percent": 21, "scope": {"model": {"display_name": "Fable"}}}]},
        {"organization": {"rate_limit_tier": "default_claude_max_20x"}},
    )
    assert claude["plan"] == "default_claude_max_20x" and claude["windows"][0]["name"] == "5h" and claude["windows"][2]["name"] == "Fable" and not claude["extra_usage"]


def _cache_control_count(payload: dict[str, Any]) -> int:
    n = 0
    for block in payload.get("system") or []:
        n += int(isinstance(block, dict) and "cache_control" in block)
    for tool in payload.get("tools") or []:
        n += int(isinstance(tool, dict) and "cache_control" in tool)
    for message in payload.get("messages") or []:
        content = message.get("content")
        if isinstance(content, list):
            n += sum(1 for block in content if isinstance(block, dict) and "cache_control" in block)
        elif isinstance(content, dict) and "cache_control" in content:
            n += 1
    return n


def test_claude_chat_body_becomes_messages() -> None:
    body = {
        "model": "claude-opus-5",
        "max_tokens": 4096,
        "reasoning_effort": "medium",
        "messages": [
            {"role": "system", "content": "You are Daedalus."},
            {"role": "user", "content": "open x"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "Read", "arguments": "{\"path\": \"x\"}"}}]},
            {"role": "tool", "tool_call_id": "c1", "content": "contents"},
        ],
        "tools": [{"type": "function", "function": {"name": "Read", "description": "read", "parameters": {"type": "object", "properties": {"path": {"type": "string"}}}}}],
    }
    out, names = claude_mod.chat_to_messages(body)
    # Claude Code asks this model for adaptive thinking: the effort sets how much it thinks, not a budget.
    assert out["model"] == "claude-opus-5" and out["stream"] is True and out["thinking"] == {"type": "adaptive", "display": "omitted"}
    assert out["max_tokens"] == 4096
    assert out["system"][0]["text"].startswith("x-anthropic-billing-header:") and "Claude Agent SDK" in out["system"][1]["text"]
    version = clients_mod.SPECS["claude"].defaults["version"]
    assert f"cc_version={version}.{claude_mod.attribution_hash('open x')};" in out["system"][0]["text"]
    # Indexes 4, 7 and 20 of this sentence are o, o and a space. The digest is the CLI's stamp for 2.1.296.
    assert claude_mod.attribution_hash("hello world, this is long enough", "2.1.296") == "0e0"
    # The stamp Claude Code 2.1.309 itself wrote for this prompt, read off a request it sent to a loopback capture.
    assert claude_mod.attribution_hash("hello there my friend how are you", "2.1.309") == "607"
    assert out["system"][2]["text"] == "You are Daedalus."
    assert out["system"][2]["cache_control"] == {"type": "ephemeral", "ttl": "1h", "scope": "global"}
    assert "cache_control" not in out["system"][1] and "cache_control" not in out["system"][0]
    assert names["Read"] == "Read" and out["tools"][0]["name"] == "Read"
    # The identity breakpoint already covers the tools in front of it; a marker on them would be spent twice.
    assert all("cache_control" not in tool for tool in out["tools"])
    # Thinking is on, so the CLI's keep-everything thinking edit rides along; it clears nothing.
    assert out["context_management"] == {"edits": [{"type": "clear_thinking_20251015", "keep": "all"}]}
    assert out["output_config"] == {"effort": "medium"} and "effort-2025-11-24" in claude_mod.request_betas(out)
    items = out["messages"]
    assert items[0]["role"] == "user" and items[0]["content"][0]["text"] == "open x"
    assert items[1]["content"][0]["name"] == "Read"
    assert items[2]["content"][0]["type"] == "tool_result" and items[2]["content"][0]["tool_use_id"] == "c1"
    assert items[-1]["content"][-1]["cache_control"]["type"] == "ephemeral"
    assert items[-2]["content"][-1]["cache_control"]["type"] == "ephemeral"
    assert "cache_control" not in items[0]["content"][0]
    assert _cache_control_count(out) == 3


def test_claude_betas_follow_the_cli_and_name_effort_only_when_sent() -> None:
    plain, _ = claude_mod.chat_to_messages({"model": "claude-opus-5", "messages": [{"role": "user", "content": "hi"}]})
    betas = claude_mod.request_betas(plain).split(",")
    assert betas[:2] == ["claude-code-20250219", "oauth-2025-04-20"] and betas[-1] == "cache-diagnosis-2026-04-07"
    assert "effort-2025-11-24" not in betas and "context_management" in plain and plain["thinking"] == {"type": "adaptive", "display": "omitted"}
    effortful, _ = claude_mod.chat_to_messages({"model": "claude-opus-5", "reasoning_effort": "high", "messages": [{"role": "user", "content": "hi"}]})
    betas = claude_mod.request_betas(effortful).split(",")
    assert "effort-2025-11-24" in betas and betas.index("effort-2025-11-24") < betas.index("thinking-binding-controls-2026-08-01")


def _tool_loop(rounds: int) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = [{"role": "system", "content": "You are Daedalus."}, {"role": "user", "content": "start"}]
    for n in range(rounds):
        messages.append({"role": "assistant", "content": "", "tool_calls": [{"id": f"c{n}", "type": "function", "function": {"name": "Read", "arguments": "{}"}}]})
        messages.append({"role": "tool", "tool_call_id": f"c{n}", "content": f"result {n}"})
    return messages


def _marked(payload: dict[str, Any]) -> list[int]:
    return [index for index, message in enumerate(payload["messages"]) if isinstance(message["content"], list) and "cache_control" in message["content"][-1]]


def test_claude_prompt_cache_anchors_a_long_thread_mid_history() -> None:
    tools = [{"type": "function", "function": {"name": "Read", "parameters": {"type": "object", "properties": {}}}}]
    short, _ = claude_mod.chat_to_messages({"model": "claude-opus-5", "messages": _tool_loop(10), "tools": tools})
    # The login shape marks the caller's system block and the tail; it has no mid-history anchor, because
    # the CLI against 2.1.337 does not place one.
    assert _cache_control_count(short) == 3 and _marked(short) == [19, 20]
    for rounds in range(16, 40):
        out, _ = claude_mod.chat_to_messages({"model": "claude-opus-5", "messages": _tool_loop(rounds), "tools": tools})
        marked = _marked(out)
        assert _cache_control_count(out) == 3 and marked == [len(out["messages"]) - 2, len(out["messages"]) - 1]


def test_claude_prompt_cache_stays_within_four_breakpoints_on_a_short_thread() -> None:
    body = {
        "model": "claude-opus-5",
        "messages": [
            {"role": "system", "content": "You are Daedalus."},
            {"role": "user", "content": "one"},
            {"role": "assistant", "content": "ok", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "Read", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "c1", "content": "a"},
            {"role": "assistant", "content": "more", "tool_calls": [{"id": "c2", "type": "function", "function": {"name": "Read", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "c2", "content": "b"},
            {"role": "user", "content": "two"},
        ],
        "tools": [{"type": "function", "function": {"name": "Read", "parameters": {"type": "object", "properties": {}}}}],
    }
    out, _ = claude_mod.chat_to_messages(body)
    assert _cache_control_count(out) == 3
    assert "cache_control" not in out["messages"][0]["content"][0]
    assert out["messages"][-1]["content"][-1]["cache_control"]["type"] == "ephemeral"
    assert out["messages"][-2]["content"][-1]["cache_control"]["type"] == "ephemeral"


async def test_claude_usage_counts_cache_write_inside_prompt_tokens() -> None:
    events = [
        {"type": "message_start", "message": {"usage": {"input_tokens": 3, "cache_creation_input_tokens": 4990, "cache_read_input_tokens": 0}}},
        {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "pong"}},
        {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 1}},
        {"type": "message_stop"},
    ]
    full = await subs.collect_completion(claude_mod.messages_events_to_chunks(_lines(events), model="m"), model="m")
    assert full["usage"]["prompt_tokens"] == 4993 and full["usage"]["cache_creation_input_tokens"] == 4990
    hit = [
        {"type": "message_start", "message": {"usage": {"input_tokens": 3, "cache_creation_input_tokens": 16, "cache_read_input_tokens": 4990}}},
        {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "pong"}},
        {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 1}},
        {"type": "message_stop"},
    ]
    second = await subs.collect_completion(claude_mod.messages_events_to_chunks(_lines(hit), model="m"), model="m")
    assert second["usage"]["prompt_tokens"] == 5009 and second["usage"]["prompt_tokens_details"]["cached_tokens"] == 4990
    already_total = [
        {"type": "message_start", "message": {"usage": {"input_tokens": 67550, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 22078}}},
        {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 1}},
        {"type": "message_stop"},
    ]
    third = await subs.collect_completion(claude_mod.messages_events_to_chunks(_lines(already_total), model="m"), model="m")
    assert third["usage"]["prompt_tokens"] == 67550


def test_claude_prompt_cache_without_tools_marks_identity_and_the_user_turn() -> None:
    out, _ = claude_mod.chat_to_messages({"model": "claude-haiku-4-5-20251001", "messages": [{"role": "user", "content": "hi"}]})
    assert len(out["system"]) == 2
    assert out["system"][1]["cache_control"]["ttl"] == "1h"
    assert out["messages"][0]["content"][-1]["cache_control"]["type"] == "ephemeral"
    assert _cache_control_count(out) == 2


async def test_a_vision_request_reaches_claude_with_its_picture_its_budget_and_no_thinking_asked() -> None:
    # A look that came back empty could have been the picture lost on the way or the budget spent
    # thinking; the route keeps the picture, sends the whole budget and asks for no thinking itself.
    body = {
        "model": "claude-haiku-5-5",
        "max_tokens": 16384,
        "messages": [
            {"role": "system", "content": "You are the eyes of another AI agent."},
            {"role": "user", "content": [{"type": "text", "text": "Request: read it"}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]},
        ],
    }
    out, _ = claude_mod.chat_to_messages(body)
    images = [block["source"] for message in out["messages"] for block in message["content"] if block.get("type") == "image"]
    assert images == [{"type": "base64", "media_type": "image/png", "data": "AAAA"}]
    assert out["max_tokens"] == 16384 and out["thinking"] == {"type": "adaptive", "display": "omitted"} and "output_config" not in out
    stopped = [
        {"type": "message_start", "message": {"usage": {"input_tokens": 1600}}},
        {"type": "message_delta", "delta": {"stop_reason": "max_tokens"}, "usage": {"output_tokens": 800}},
        {"type": "message_stop"},
    ]
    full = await subs.collect_completion(claude_mod.messages_events_to_chunks(_lines(stopped), model="m"), model="m")
    # Thinking that filled the budget arrives as a cut-off reply with no text, told apart by its reason.
    assert full["choices"][0]["finish_reason"] == "length" and not full["choices"][0]["message"].get("content")
    assert full["usage"]["completion_tokens"] == 800


async def test_proxy_routes_codex_and_grok(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen: list[httpx.Request] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        url = str(request.url)
        if url.endswith("/codex/responses"):
            sse = "\n".join([
                "event: response.output_text.delta", "data: " + json.dumps({"type": "response.output_text.delta", "delta": "PONG"}), "",
                "event: response.completed", "data: " + json.dumps({"type": "response.completed", "response": {"status": "completed", "usage": {"input_tokens": 5, "output_tokens": 1}}}), "",
            ])
            return httpx.Response(200, content=sse.encode(), headers={"content-type": "text/event-stream"})
        if url.endswith("/wham/usage"):
            return httpx.Response(200, json={"plan_type": "plus", "rate_limit": {"primary_window": {"used_percent": 1}}, "model_usage": {"gpt-5.6-terra": {}}})
        if "cli-chat-proxy.grok.com" in url:
            return httpx.Response(200, json={"echo": dict(request.headers)})
        return httpx.Response(404)

    codex_file = tmp_path / "codex.json"
    codex_file.write_text(json.dumps({"tokens": {"access_token": "eyJ.e30.x", "refresh_token": "r", "account_id": "acct"}}))
    grok_file = tmp_path / "grok.json"
    grok_file.write_text(json.dumps({"https://auth.x.ai::c": {"key": "grok-token", "refresh_token": "r", "expires_at": "2999-01-01T00:00:00Z", "oidc_client_id": "c"}}))
    monkeypatch.setattr(proxy, "CODEX_AUTH", subs.CodexAuth(codex_file))
    monkeypatch.setattr(proxy, "GROK_AUTH", subs.GrokAuth(grok_file))
    monkeypatch.setattr(proxy, "CLAUDE_AUTH", claude_mod.ClaudeAuth(tmp_path / "missing-claude.json"))
    monkeypatch.setattr(subs, "_jwt_claims", lambda token: {"exp": 4102444800, "https://api.openai.com/auth": {"chatgpt_account_id": "acct"}})
    app = proxy.make_app()
    await app["client"].aclose()
    app["client"] = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    async with TestClient(TestServer(app)) as client:
        plain = await client.post("/codex/v1/chat/completions", json={"model": "gpt-5.6-terra", "reasoning_effort": "high", "messages": [{"role": "user", "content": "hi"}]})
        data = await plain.json()
        assert data["choices"][0]["message"]["content"] == "PONG" and data["usage"]["prompt_tokens"] == 5
        sent = [r for r in seen if str(r.url).endswith("/codex/responses")][0]
        assert sent.headers["authorization"] == "Bearer eyJ.e30.x" and sent.headers["chatgpt-account-id"] == "acct" and sent.headers["originator"] == "codex_exec"
        assert sent.headers["user-agent"] == f"codex_exec/{clients_mod.version('codex')} (Ubuntu 24.4.0; x86_64) xterm-256color (codex_exec; {clients_mod.version('codex')})" and "openai-beta" not in sent.headers
        assert sent.headers["x-codex-beta-features"] == "remote_compaction_v2" and sent.headers["session-id"] == sent.headers["thread-id"]
        body = json.loads(sent.content)
        assert body["reasoning"]["context"] == "all_turns" and body["client_metadata"]["session_id"] == sent.headers["session-id"]
        assert json.loads(sent.content)["store"] is False
        streamed = await client.post("/codex/v1/chat/completions", json={"model": "gpt-5.6-terra", "stream": True, "messages": [{"role": "user", "content": "hi"}]})
        text = await streamed.text()
        assert '"content": "PONG"' in text and text.strip().endswith("data: [DONE]")
        models = await (await client.get("/codex/v1/models")).json()
        assert {m["id"] for m in models["data"]} >= {"gpt-6-astra", "gpt-5.6-luna", "gpt-5.6-terra"}
        grok = await (await client.get("/grok/v1/models")).json()
        echoed = grok["echo"]
        assert echoed["authorization"] == "Bearer grok-token" and echoed["x-grok-client-identifier"] == "grok-shell" and echoed["x-xai-token-auth"] == "xai-grok-cli"
        assert echoed["x-grok-client-version"] == subs.grok_version() and subs.grok_version() != "0.2.101"
        assert echoed["user-agent"] == f"grok-shell/{subs.grok_version()} (linux)"
        assert str([r for r in seen if "grok.com" in str(r.url)][0].url) == "https://cli-chat-proxy.grok.com/v1/models"
        await client.post("/grok/v1/chat/completions", json={"model": "grok-4.7", "messages": [{"role": "user", "content": "hi"}]})
        posted = [r for r in seen if str(r.url).endswith("/chat/completions")][0]
        assert posted.headers["x-grok-model-override"] == "grok-4.7"
        usage = await (await client.get("/subscriptions/usage")).json()
        assert usage["codex"]["plan"] == "plus" and usage["grok"]["logged_in"] is True and usage["claude"]["logged_in"] is False


async def test_proxy_routes_claude(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen: list[httpx.Request] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        url = str(request.url)
        if url.endswith("/v1/messages") or "/v1/messages?" in url:
            sse = "\n".join([
                "event: content_block_delta", "data: " + json.dumps({"type": "content_block_delta", "delta": {"type": "text_delta", "text": "PONG"}}), "",
                "event: message_delta", "data: " + json.dumps({"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 1}}), "",
                "event: message_stop", "data: " + json.dumps({"type": "message_stop"}), "",
                "event: message_start", "data: " + json.dumps({"type": "message_start", "message": {"usage": {"input_tokens": 5}}}), "",
            ])
            return httpx.Response(200, content=sse.encode(), headers={"content-type": "text/event-stream"})
        if url.endswith("/v1/models"):
            return httpx.Response(200, json={"data": [{"id": "claude-opus-5"}]})
        if url.endswith("/api/oauth/usage"):
            return httpx.Response(200, json={"five_hour": {"utilization": 3}, "seven_day": {"utilization": 12}, "extra_usage": {"is_enabled": False}})
        if url.endswith("/api/oauth/profile"):
            return httpx.Response(200, json={"organization": {"rate_limit_tier": "default_claude_max_20x"}})
        return httpx.Response(404)

    cred = tmp_path / ".credentials.json"
    cred.write_text(json.dumps({"claudeAiOauth": {"accessToken": "sk-ant-oat-test", "refreshToken": "r", "expiresAt": 4102444800000}}))
    monkeypatch.setattr(proxy, "CLAUDE_AUTH", claude_mod.ClaudeAuth(cred))
    monkeypatch.setattr(proxy, "CODEX_AUTH", subs.CodexAuth(tmp_path / "no-codex.json"))
    monkeypatch.setattr(proxy, "GROK_AUTH", subs.GrokAuth(tmp_path / "no-grok.json"))
    app = proxy.make_app()
    await app["client"].aclose()
    app["client"] = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    async with TestClient(TestServer(app)) as client:
        plain = await client.post("/claude/v1/chat/completions", json={"model": "claude-opus-5", "messages": [{"role": "system", "content": "Be terse."}, {"role": "user", "content": "hi"}], "tools": [{"type": "function", "function": {"name": "Read", "parameters": {"type": "object", "properties": {}}}}]})
        data = await plain.json()
        assert data["choices"][0]["message"]["content"] == "PONG"
        sent = [r for r in seen if "/v1/messages" in str(r.url)][0]
        payload = json.loads(sent.content)
        assert sent.headers["authorization"] == "Bearer sk-ant-oat-test" and sent.headers["x-app"] == "cli"
        assert payload["system"][0]["text"].startswith("x-anthropic-billing-header:") and payload["tools"][0]["name"] == "Read"
        assert payload["system"][2]["text"] == "Be terse."
        assert "cache_control" not in payload["tools"][-1] and payload["system"][1].get("cache_control") is None
        assert payload["system"][2]["cache_control"]["scope"] == "global"
        assert payload["messages"][0]["content"][-1]["cache_control"]["type"] == "ephemeral"
        assert sent.headers["anthropic-beta"] == claude_mod.request_betas(payload) and sent.headers["x-stainless-package-version"] == "0.128.0"
        assert "prompt-caching-scope-2026-01-05" in sent.headers["anthropic-beta"] and "per-turn-control-2026-07-01" not in sent.headers["anthropic-beta"]
        assert sent.headers["x-claude-code-session-id"] and sent.headers["metadata" if False else "x-client-request-id"]
        assert sent.headers["user-agent"] == f"claude-cli/{clients_mod.version('claude')} (external, sdk-cli)" and sent.headers["x-stainless-retry-count"] == "0"
        models = await (await client.get("/claude/v1/models")).json()
        assert "claude-opus-5" in {m["id"] for m in models["data"]}
        usage = await (await client.get("/subscriptions/usage")).json()
        assert usage["claude"]["plan"] == "default_claude_max_20x" and usage["claude"]["windows"][0]["used_percent"] == 3.0


async def test_an_expired_claude_login_is_refreshed_the_way_the_cli_refreshes_it(tmp_path: Path) -> None:
    """The token endpoint answers a refresh under the ``claude-code/<version>`` agent with a 429 whatever the token."""
    cred = tmp_path / ".credentials.json"
    cred.write_text(json.dumps({"claudeAiOauth": {"accessToken": "old", "refreshToken": "r1", "expiresAt": 1000, "scopes": ["user:inference"]}}))
    seen: list[httpx.Request] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"access_token": "new", "refresh_token": "r2", "expires_in": 28800})

    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client:
        assert await claude_mod.ClaudeAuth(cred).token(client) == "new"

    (request,) = seen
    assert str(request.url) == "https://platform.claude.com/v1/oauth/token"
    assert request.headers["user-agent"].startswith("axios/")
    assert request.headers["content-type"] == "application/json"
    body = json.loads(request.content)
    assert body["grant_type"] == "refresh_token" and body["refresh_token"] == "r1"
    assert body["client_id"] == claude_mod.CLAUDE_CLIENT_ID and "user:inference" in body["scope"].split()
    stored = json.loads(cred.read_text())["claudeAiOauth"]
    assert stored["accessToken"] == "new" and stored["refreshToken"] == "r2" and stored["expiresAt"] > time.time() * 1000


async def test_a_refused_refresh_still_serves_a_token_inside_the_early_refresh_margin(tmp_path: Path) -> None:
    import time

    cred = tmp_path / ".credentials.json"
    soon = int((time.time() + 60) * 1000)
    cred.write_text(json.dumps({"claudeAiOauth": {"accessToken": "still-good", "refreshToken": "r1", "expiresAt": soon}}))
    refused = httpx.MockTransport(lambda request: httpx.Response(429, json={"error": {"type": "rate_limit_error"}}))

    async with httpx.AsyncClient(transport=refused) as client:
        assert await claude_mod.ClaudeAuth(cred).token(client) == "still-good"
        cred.write_text(json.dumps({"claudeAiOauth": {"accessToken": "gone", "refreshToken": "r1", "expiresAt": 1000}}))
        with pytest.raises(subs.SubscriptionError, match="HTTP 429"):
            await claude_mod.ClaudeAuth(cred).token(client)


async def test_claude_usage_429_falls_back_to_profile_and_cache(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    hits = {"usage": 0}

    def upstream(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/api/oauth/usage"):
            hits["usage"] += 1
            if hits["usage"] == 1:
                return httpx.Response(200, json={"five_hour": {"utilization": 7}, "seven_day": {"utilization": 12}, "extra_usage": {"is_enabled": False}})
            return httpx.Response(429, json={"error": {"type": "rate_limit_error", "message": "Rate limited"}}, headers={"Retry-After": "0"})
        if url.endswith("/api/oauth/profile"):
            return httpx.Response(200, json={"organization": {"rate_limit_tier": "default_claude_max_20x"}})
        return httpx.Response(404)

    cred = tmp_path / ".credentials.json"
    cred.write_text(json.dumps({"claudeAiOauth": {"accessToken": "sk-ant-oat-test", "refreshToken": "r", "expiresAt": 4102444800000}}))
    monkeypatch.setattr(proxy, "CLAUDE_AUTH", claude_mod.ClaudeAuth(cred))
    monkeypatch.setattr(proxy, "CODEX_AUTH", subs.CodexAuth(tmp_path / "no-codex.json"))
    monkeypatch.setattr(proxy, "GROK_AUTH", subs.GrokAuth(tmp_path / "no-grok.json"))
    monkeypatch.setattr(proxy, "USAGE_CACHE_SECONDS", 0.0)
    monkeypatch.setattr(proxy, "_usage_cache", {})
    monkeypatch.setattr(proxy, "_claude_usage_retry_at", {})
    app = proxy.make_app()
    await app["client"].aclose()
    app["client"] = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    async with TestClient(TestServer(app)) as client:
        first = await (await client.get("/subscriptions/usage")).json()
        assert first["claude"]["windows"][0]["used_percent"] == 7.0 and "error" not in first["claude"]
        second = await (await client.get("/subscriptions/usage")).json()
        assert second["claude"]["windows"][0]["used_percent"] == 7.0 and "error" not in second["claude"]
        assert hits["usage"] == 2
        # backoff: a third call must not hit the usage endpoint again
        third = await (await client.get("/subscriptions/usage")).json()
        assert third["claude"]["windows"][0]["used_percent"] == 7.0 and hits["usage"] == 2


def test_opencode_usage_view_reads_the_three_windows() -> None:
    subs = _load("subscriptions")
    view = subs.opencode_usage_view({"usage": {"rolling": {"status": "ok", "percent": 12.5, "resetsAt": "2026-09-11T01:24:47.169Z"}, "weekly": {"status": "ok", "percent": 3, "resetsAt": "2026-09-14T00:00:00.169Z"}, "monthly": {"status": "exceeded", "percent": 100, "resetsAt": "2026-10-10T20:19:58.169Z"}}})
    assert view["provider"] == "opencode" and view["plan"] == "OpenCode Go"
    assert [w["name"] for w in view["windows"]] == ["5 h", "weekly", "monthly"]
    assert view["windows"][0]["used_percent"] == 12.5 and view["windows"][0]["resets_at"].startswith("2026-09-11")
    assert view["limit_reached"] is True


async def _through_proxy(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, method: str, path: str, **kwargs: Any) -> httpx.Request:
    seen: list[httpx.Request] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"data": []})

    monkeypatch.setattr(proxy, "CLAUDE_AUTH", claude_mod.ClaudeAuth(tmp_path / "no-claude.json"))
    monkeypatch.setattr(proxy, "CODEX_AUTH", subs.CodexAuth(tmp_path / "no-codex.json"))
    monkeypatch.setattr(proxy, "GROK_AUTH", subs.GrokAuth(tmp_path / "no-grok.json"))
    app = proxy.make_app()
    await app["client"].aclose()
    app["client"] = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    async with TestClient(TestServer(app)) as client:
        assert (await client.request(method, path, **kwargs)).status == 200
    return seen[0]


async def test_anthropic_key_goes_in_x_api_key_and_the_version_header_is_added(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    monkeypatch.delenv("KEYPROXY_AUTH_ANTHROPIC", raising=False)
    sent = await _through_proxy(monkeypatch, tmp_path, "GET", "/anthropic/models", headers={"authorization": "Bearer caller-token"})
    assert str(sent.url) == "https://api.anthropic.com/v1/models"
    assert sent.headers["x-api-key"] == "sk-ant-test"
    assert "authorization" not in sent.headers  # the caller's own credential never travels on
    assert sent.headers["anthropic-version"] == "2023-06-01"


async def test_a_caller_chosen_anthropic_version_is_kept(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    sent = await _through_proxy(monkeypatch, tmp_path, "GET", "/anthropic/models", headers={"Anthropic-Version": "2099-01-01"})
    assert sent.headers["anthropic-version"] == "2099-01-01"


async def test_an_anthropic_key_completion_reaches_the_messages_api_with_cache_breakpoints(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # Anthropic's OpenAI-compatible endpoint caches nothing: the first day on the key re-sent every agent step's
    # whole prompt at the full price. The call must reach /v1/messages, marked like the Claude login's, without
    # the login's identity, and come back with the cache read and write in its usage.
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    monkeypatch.delenv("KEYPROXY_AUTH_ANTHROPIC", raising=False)
    monkeypatch.setattr(proxy, "AGENT_API", "")
    seen: list[httpx.Request] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        sse = "\n".join([
            "event: message_start", "data: " + json.dumps({"type": "message_start", "message": {"usage": {"input_tokens": 7, "cache_read_input_tokens": 9000, "cache_creation_input_tokens": 300}}}), "",
            "event: content_block_delta", "data: " + json.dumps({"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "PONG"}}), "",
            "event: message_delta", "data: " + json.dumps({"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 2}}), "",
            "event: message_stop", "data: " + json.dumps({"type": "message_stop"}), "",
        ])
        return httpx.Response(200, content=sse.encode(), headers={"content-type": "text/event-stream"})

    monkeypatch.setattr(proxy, "CLAUDE_AUTH", claude_mod.ClaudeAuth(tmp_path / "no-claude.json"))
    app = proxy.make_app()
    await app["client"].aclose()
    app["client"] = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    body = {
        "model": "claude-sonnet-5-5", "reasoning_effort": "low", "temperature": 0.2,
        "messages": [{"role": "system", "content": "Be terse."}, {"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}, {"role": "user", "content": "again"}],
        "tools": [{"type": "function", "function": {"name": name, "parameters": {"type": "object", "properties": {}}}} for name in ("Read", "Exec")],
    }
    async with TestClient(TestServer(app)) as client:
        answer = await client.post("/anthropic/chat/completions", json=body, headers={"authorization": "Bearer caller-token"})
        data = await answer.json()
    assert answer.status == 200 and answer.headers["x-keyproxy-upstream"] == "anthropic"
    assert data["choices"][0]["message"]["content"] == "PONG"
    assert data["usage"]["cache_read_input_tokens"] == 9000 and data["usage"]["cache_creation_input_tokens"] == 300
    assert data["usage"]["prompt_tokens"] == 9307
    sent = seen[0]
    assert str(sent.url) == "https://api.anthropic.com/v1/messages"
    assert sent.headers["x-api-key"] == "sk-ant-test" and "authorization" not in sent.headers
    assert sent.headers["anthropic-version"] == "2023-06-01"
    betas = sent.headers["anthropic-beta"].split(",")
    assert "oauth-2025-04-20" not in betas and "claude-code-20250219" not in betas
    assert "effort-2025-11-24" in betas and "context-management-2025-06-27" in betas
    payload = json.loads(sent.content)
    assert payload["system"] == [{"type": "text", "text": "Be terse."}]  # no billing stamp, no CLI identity
    assert [tool["name"] for tool in payload["tools"]] == ["Read", "Exec"]  # no mcp_ prefix
    assert payload["tools"][-1]["cache_control"] == {"type": "ephemeral", "ttl": "1h"} and "cache_control" not in payload["tools"][0]
    assert payload["messages"][-1]["content"][-1]["cache_control"]["type"] == "ephemeral"
    assert payload["output_config"] == {"effort": "low"} and "temperature" not in payload


def test_a_keyed_body_without_tools_marks_the_system_prompt() -> None:
    out, names = claude_mod.chat_to_messages({"model": "claude-haiku-5-5", "messages": [{"role": "system", "content": "S"}, {"role": "user", "content": "hi"}]}, login=False)
    assert out["system"] == [{"type": "text", "text": "S", "cache_control": {"type": "ephemeral", "ttl": "1h"}}] and names == {}
    bare, _ = claude_mod.chat_to_messages({"model": "claude-haiku-5-5", "messages": [{"role": "user", "content": "hi"}]}, login=False)
    assert "system" not in bare


def test_a_metered_call_reports_its_cache_write() -> None:
    usage = {"prompt_tokens": 100, "completion_tokens": 2, "cache_read_input_tokens": 60, "cache_creation_input_tokens": 30}
    tokens = proxy.parse_usage(json.dumps({"model": "m", "usage": usage}).encode(), "application/json")[1]
    assert tokens["cache_read_tokens"] == 60 and tokens["cache_creation_input_tokens"] == 30


def test_anthropic_auth_scheme_defaults_to_x_api_key_and_can_be_overridden(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("KEYPROXY_AUTH_ANTHROPIC", raising=False)
    assert proxy.auth_scheme("anthropic") == "x-api-key"
    assert proxy.auth_scheme("openai") == proxy.BEARER
    monkeypatch.setenv("KEYPROXY_AUTH_ANTHROPIC", "bearer")
    assert proxy.auth_scheme("anthropic") == proxy.BEARER


def test_key_status_lists_anthropic_and_a_keyless_local_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("KEYPROXY_KEY_LOCAL", raising=False)
    assert proxy.key_status()["anthropic"] == {"configured": False, "kind": proxy.API_KEY}
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    monkeypatch.setenv("KEYPROXY_UPSTREAM_LOCAL", "http://127.0.0.1:11434/v1")
    status = proxy.key_status()
    assert status["anthropic"]["configured"] is True
    assert status["local"] == {"configured": True, "kind": proxy.ENDPOINT}
    monkeypatch.setenv("KEYPROXY_KEY_LOCAL", "k")
    assert proxy.key_status()["local"]["kind"] == proxy.API_KEY


@pytest.mark.parametrize("body,free", [
    (b'{"model": "vendor/model:free"}', True),
    (b'{"model": "space-bunny-free"}', True),
    (b'{"model": "deepseek-flash"}', False),
    (b'not json', False),
    (b'[]', False),
])
def test_a_free_model_passes_the_daily_flag(body: bytes, free: bool) -> None:
    assert proxy.free_model_request(body) is free


async def test_one_opencode_key_serves_go_and_zen_on_their_own_routes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("OPENCODE_API_KEY", "oc-test")
    monkeypatch.delenv("KEYPROXY_UPSTREAM_OPENCODE_ZEN", raising=False)
    go = await _through_proxy(monkeypatch, tmp_path, "GET", "/opencode/models")
    zen = await _through_proxy(monkeypatch, tmp_path, "GET", "/opencode_zen/models")
    assert str(go.url) == "https://opencode.ai/zen/go/v1/models"
    assert str(zen.url) == "https://opencode.ai/zen/v1/models"
    assert go.headers["authorization"] == zen.headers["authorization"] == "Bearer oc-test"
    assert proxy.key_status()["opencode_zen"] == {"configured": True, "kind": proxy.API_KEY}


async def test_the_daily_flag_refuses_zen_but_not_the_prepaid_go_plan(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("OPENCODE_API_KEY", "oc-test")
    monkeypatch.delenv("KEYPROXY_UPSTREAM_OPENCODE_ZEN", raising=False)
    flag = tmp_path / "BUDGET_EXCEEDED"
    flag.write_text("priced daily cap")
    monkeypatch.setattr(proxy, "BUDGET_FLAG", flag)
    body = json.dumps({"model": "kimi-k3", "messages": []})
    sent = await _through_proxy(monkeypatch, tmp_path, "POST", "/opencode/chat/completions", data=body)
    assert str(sent.url) == "https://opencode.ai/zen/go/v1/chat/completions"
    app = proxy.make_app()
    await app["client"].aclose()
    # A refused call never leaves the proxy; an upstream that answers would mean it had.
    app["client"] = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(500)))
    async with TestClient(TestServer(app)) as client:
        refused = await client.post("/opencode_zen/chat/completions", data=body)
        assert refused.status == 402
        assert (await refused.json())["error"]["type"] == "budget_exceeded"


def test_every_plan_the_host_calls_prepaid_passes_the_daily_flag() -> None:
    """The host and the proxy must agree on which keyed upstreams are plans: the proxy once exempted only OpenCode
    Go, so a spent daily budget refused the Z.AI, MiniMax and Kimi plans that the host records at $0."""
    from daedalus.config import RuntimeConfig

    providers = RuntimeConfig().providers
    plans = {name for name, provider in providers.items() if provider.billing == "subscription" and name in proxy.DEFAULT_UPSTREAMS}
    assert plans and plans == set(proxy.PREPAID_UPSTREAMS)


async def test_claude_silent_thinking_forwards_keepalive_comments() -> None:
    # display "omitted" yields no thinking text, so these events are the only sign of life
    # during a long think; dropping them let the caller's idle watchdog kill a healthy stream.
    events = [
        {"type": "message_start", "message": {"usage": {"input_tokens": 3}}},
        {"type": "ping"},
        {"type": "content_block_start", "index": 0, "content_block": {"type": "thinking", "thinking": ""}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": ""}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "signature_delta", "signature": "sig"}},
        {"type": "content_block_stop", "index": 0},
        {"type": "content_block_start", "index": 1, "content_block": {"type": "tool_use", "id": "t1", "name": "Read"}},
        {"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": "{}"}},
        {"type": "content_block_stop", "index": 1},
        {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 2}},
        {"type": "message_stop"},
    ]
    out = [c async for c in claude_mod.messages_events_to_chunks(_lines(events), model="m")]
    keepalives = [i for i, c in enumerate(out) if c == subs.KEEPALIVE]
    assert subs.KEEPALIVE.startswith(":") and subs.KEEPALIVE.endswith("\n\n")
    assert keepalives[:5] == [0, 1, 2, 3, 4]
    data = [json.loads(c[6:]) for c in out if c.startswith("data: {")]
    # The thinking block's stop carries the block itself, kept for the next request.
    assert data[0]["choices"][0]["delta"]["reasoning_details"][0]["signature"] == "sig"
    assert data[1]["choices"][0]["delta"]["tool_calls"][0]["function"]["name"] == "Read"
    assert data[2]["choices"][0]["delta"]["tool_calls"][0]["function"]["arguments"] == "{}"
    assert data[-1]["choices"][0]["finish_reason"] == "tool_calls"
    full = await subs.collect_completion(claude_mod.messages_events_to_chunks(_lines(events), model="m"), model="m")
    call = full["choices"][0]["message"]["tool_calls"][0]
    assert call["id"] == "t1" and call["function"] == {"name": "Read", "arguments": "{}"}
    assert full["choices"][0]["finish_reason"] == "tool_calls"


async def test_claude_silent_upstream_stays_silent() -> None:
    assert [c async for c in claude_mod.messages_events_to_chunks(_lines([]), model="m") if c == subs.KEEPALIVE] == []


async def test_codex_reasoning_phase_forwards_keepalive_comments() -> None:
    events = [
        {"type": "response.created", "response": {}},
        {"type": "response.in_progress", "response": {}},
        {"type": "response.output_item.added", "item": {"type": "reasoning", "id": "rs_1"}},
        {"type": "response.reasoning_summary_part.added", "item_id": "rs_1"},
        {"type": "response.output_item.done", "item": {"type": "reasoning", "id": "rs_1"}},
        {"type": "response.output_text.delta", "delta": "Hi"},
        {"type": "response.completed", "response": {"status": "completed", "usage": {}}},
    ]
    out = [c async for c in subs.responses_events_to_chunks(_lines(events), model="m")]
    assert out[:5] == [subs.KEEPALIVE] * 5
    assert json.loads(out[5][6:])["choices"][0]["delta"]["content"] == "Hi"
    full = await subs.collect_completion(subs.responses_events_to_chunks(_lines(events), model="m"), model="m")
    assert full["choices"][0]["message"]["content"] == "Hi"


def test_claude_header_windows_read_the_unified_rate_limit_headers() -> None:
    headers = httpx.Headers({
        "anthropic-ratelimit-unified-5h-utilization": "0.23",
        "anthropic-ratelimit-unified-5h-reset": "1791714000",
        "anthropic-ratelimit-unified-7d-utilization": "0.84",
        "anthropic-ratelimit-unified-7d-reset": "1791835200",
    })
    windows = claude_mod.claude_header_windows(headers)
    assert windows == [
        {"name": "5h", "used_percent": 23.0, "resets_at": 1791714000.0},
        {"name": "weekly", "used_percent": 84.0, "resets_at": 1791835200.0},
    ]
    assert claude_mod.claude_header_windows(httpx.Headers({})) == []


async def test_claude_usage_429_after_a_restart_shows_the_reply_headers(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # A fresh proxy has no snapshot, and the usage endpoint refusing left the screen with no bars at all.
    def upstream(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/api/oauth/usage"):
            return httpx.Response(429, json={"error": {"type": "rate_limit_error", "message": "Rate limited"}}, headers={"Retry-After": "0"})
        if url.endswith("/api/oauth/profile"):
            return httpx.Response(200, json={"organization": {"rate_limit_tier": "default_claude_max_20x"}})
        return httpx.Response(404)

    cred = tmp_path / ".credentials.json"
    cred.write_text(json.dumps({"claudeAiOauth": {"accessToken": "sk-ant-oat-test", "refreshToken": "r", "expiresAt": 4102444800000}}))
    monkeypatch.setattr(proxy, "CLAUDE_AUTH", claude_mod.ClaudeAuth(cred))
    monkeypatch.setattr(proxy, "CODEX_AUTH", subs.CodexAuth(tmp_path / "no-codex.json"))
    monkeypatch.setattr(proxy, "GROK_AUTH", subs.GrokAuth(tmp_path / "no-grok.json"))
    monkeypatch.setattr(proxy, "USAGE_CACHE_SECONDS", 0.0)
    monkeypatch.setattr(proxy, "_usage_cache", {})
    monkeypatch.setattr(proxy, "_claude_usage_retry_at", {})
    monkeypatch.setattr(proxy, "_claude_header_snapshots", {"": {"windows": [{"name": "5h", "used_percent": 23.0, "resets_at": 1.0}, {"name": "weekly", "used_percent": 100.0, "resets_at": 2.0}], "at": 5.0}})
    app = proxy.make_app()
    await app["client"].aclose()
    app["client"] = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    async with TestClient(TestServer(app)) as client:
        usage = await (await client.get("/subscriptions/usage")).json()
    claude = usage["claude"]
    assert [w["name"] for w in claude["windows"]] == ["5h", "weekly"] and claude["windows"][0]["used_percent"] == 23.0
    assert claude["limit_reached"] is True and "error" not in claude


ZAI_LITE = {
    # The shape the vendor answered for a Lite plan, its counts kept: nothing spent in the 5-hour window (which
    # has no reset until its first call opens it) and 40 % of the week.
    "code": 200, "msg": "Operation successful", "success": True,
    "data": {"level": "lite", "limits": [
        {"type": "CREDIT_LIMIT", "unit": 3, "number": 5, "usage": 2000, "currentValue": 0, "remaining": 2000, "percentage": 0},
        {"type": "CREDIT_LIMIT", "unit": 6, "number": 1, "usage": 10000, "currentValue": 4052, "remaining": 5947, "percentage": 40, "nextResetTime": 1797182244997},
    ]},
}


def test_zai_usage_view_reads_the_five_hour_and_weekly_windows() -> None:
    view = subs.zai_usage_view(ZAI_LITE)
    assert view["provider"] == "zai_coding" and view["plan"] == "GLM Coding Lite" and view["limit_reached"] is False
    five, week = view["windows"]
    assert five == {"name": "5h", "used_percent": 0.0, "resets_at": None, "window_seconds": 18000}
    assert week["name"] == "weekly" and week["window_seconds"] == 7 * 86400
    assert week["used_percent"] == 40.52, "the share is taken from the counts, not the whole-number percentage"
    assert week["resets_at"] == 1797182244.997, "milliseconds become the seconds every other window is given in"


def test_zai_usage_view_names_the_tool_calls_and_an_older_token_limit() -> None:
    view = subs.zai_usage_view({"code": 200, "success": True, "data": {"level": "pro", "limits": [
        {"type": "TOKENS_LIMIT", "unit": 3, "number": 5, "percentage": 100, "nextResetTime": 1797182244997},
        {"type": "TOKENS_LIMIT", "unit": 6, "number": 1, "percentage": 12},
        {"type": "TIME_LIMIT", "unit": 5, "number": 1, "usage": 1000, "currentValue": 250, "percentage": 25},
    ]}})
    assert [w["name"] for w in view["windows"]] == ["5h", "weekly", "tools"]
    assert view["windows"][2]["used_percent"] == 25.0 and view["plan"] == "GLM Coding Pro"
    assert view["limit_reached"] is True
    unknown = subs.zai_usage_view({"success": True, "data": {"limits": [{"type": "CREDIT_LIMIT", "unit": 9, "number": 1, "percentage": 3}, {"type": "CREDIT_LIMIT", "percentage": 4}]}})
    assert [w["name"] for w in unknown["windows"]] == ["5h", "weekly"], "a unit not known yet is named by its place"


@pytest.mark.parametrize(("answer", "words"), [
    ({"code": 1000, "msg": "身份验证失败。", "success": False}, "z.ai refused the key (code 1000)"),
    ({"code": 1309, "msg": "plan expired", "success": False}, "z.ai usage: plan expired (code 1309)"),
    ({"code": 200, "success": True, "data": {"limits": []}}, "z.ai: this key has no Coding Plan"),
])
def test_zai_usage_view_says_why_there_are_no_windows(answer: dict[str, Any], words: str) -> None:
    with pytest.raises(subs.SubscriptionError) as caught:
        subs.zai_usage_view(answer)
    assert str(caught.value).startswith(words)


async def test_proxy_reads_the_zai_plan_of_every_account(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen: list[httpx.Request] = []

    def vendor(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path != "/api/monitor/usage/quota/limit":
            return httpx.Response(404)
        if request.headers["authorization"] == "zai-work":
            return httpx.Response(200, json={"code": 1001, "msg": "expired", "success": False})
        if request.headers["authorization"] == "zai-gone":
            return httpx.Response(401, json={"error": "no"})
        return httpx.Response(200, json=ZAI_LITE)

    monkeypatch.setenv("ZAI_CODING_API_KEY", "zai-main")
    monkeypatch.setenv("ZAI_CODING_API_KEY__WORK", "zai-work")
    monkeypatch.setenv("ZAI_CODING_API_KEY__OLD", "zai-gone")
    monkeypatch.setattr(proxy, "CODEX_AUTH", subs.CodexAuth(tmp_path / "no-codex.json"))
    monkeypatch.setattr(proxy, "GROK_AUTH", subs.GrokAuth(tmp_path / "no-grok.json"))
    monkeypatch.setattr(proxy, "CLAUDE_AUTH", claude_mod.ClaudeAuth(tmp_path / "no-claude.json"))
    monkeypatch.setattr(proxy, "_usage_cache", {})
    app = proxy.make_app()
    await app["client"].aclose()
    app["client"] = httpx.AsyncClient(transport=httpx.MockTransport(vendor))
    async with TestClient(TestServer(app)) as client:
        usage = await (await client.get("/subscriptions/usage")).json()
        again = await (await client.get("/subscriptions/usage")).json()
    zai = usage["zai_coding"]
    assert zai["logged_in"] is True and zai["plan"] == "GLM Coding Lite" and [w["name"] for w in zai["windows"]] == ["5h", "weekly"]
    assert zai["accounts"]["work"]["error"].startswith("z.ai refused the key (code 1001)") and zai["accounts"]["work"]["logged_in"] is True
    assert zai["accounts"]["old"]["error"] == "z.ai refused the key (HTTP 401): it is wrong or expired"
    first = seen[0]
    assert str(first.url) == "https://api.z.ai/api/monitor/usage/quota/limit"
    assert first.headers["authorization"] == "zai-main", "the bare key, as the vendor's own usage plugin sends it"
    assert again["zai_coding"]["windows"] == zai["windows"] and len([r for r in seen if r.headers["authorization"] == "zai-main"]) == 1, "a minute's readings come from the cache"


async def test_proxy_reads_the_zai_plan_where_its_address_points(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen: list[str] = []

    def vendor(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json=ZAI_LITE)

    monkeypatch.setenv("ZAI_CODING_API_KEY", "zai-main")
    monkeypatch.setenv("KEYPROXY_UPSTREAM_ZAI_CODING", "https://open.bigmodel.cn/api/coding/paas/v4")
    monkeypatch.setattr(proxy, "CODEX_AUTH", subs.CodexAuth(tmp_path / "no-codex.json"))
    monkeypatch.setattr(proxy, "GROK_AUTH", subs.GrokAuth(tmp_path / "no-grok.json"))
    monkeypatch.setattr(proxy, "CLAUDE_AUTH", claude_mod.ClaudeAuth(tmp_path / "no-claude.json"))
    monkeypatch.setattr(proxy, "_usage_cache", {})
    app = proxy.make_app()
    await app["client"].aclose()
    app["client"] = httpx.AsyncClient(transport=httpx.MockTransport(vendor))
    async with TestClient(TestServer(app)) as client:
        usage = await (await client.get("/subscriptions/usage")).json()
    assert usage["zai_coding"]["windows"][1]["used_percent"] == 40.52
    assert seen == ["https://open.bigmodel.cn/api/monitor/usage/quota/limit"]


async def test_proxy_reports_a_zai_plan_without_a_key_as_not_connected(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("ZAI_CODING_API_KEY", raising=False)
    monkeypatch.setattr(proxy, "CODEX_AUTH", subs.CodexAuth(tmp_path / "no-codex.json"))
    monkeypatch.setattr(proxy, "GROK_AUTH", subs.GrokAuth(tmp_path / "no-grok.json"))
    monkeypatch.setattr(proxy, "CLAUDE_AUTH", claude_mod.ClaudeAuth(tmp_path / "no-claude.json"))
    app = proxy.make_app()
    await app["client"].aclose()
    app["client"] = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(500)))
    async with TestClient(TestServer(app)) as client:
        usage = await (await client.get("/subscriptions/usage")).json()
    assert usage["zai_coding"] == {"provider": "zai_coding", "logged_in": False}


def _no_logins(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(proxy, "CODEX_AUTH", subs.CodexAuth(tmp_path / "no-codex.json"))
    monkeypatch.setattr(proxy, "GROK_AUTH", subs.GrokAuth(tmp_path / "no-grok.json"))
    monkeypatch.setattr(proxy, "CLAUDE_AUTH", claude_mod.ClaudeAuth(tmp_path / "no-claude.json"))
    monkeypatch.setattr(proxy, "_usage_cache", {})


async def _usage_through_proxy(vendor: Any, *, times: int = 1) -> dict[str, Any]:
    """The proxy's ``/subscriptions/usage`` answer against ``vendor``, asked ``times`` times; the last answer."""
    app = proxy.make_app()
    await app["client"].aclose()
    app["client"] = httpx.AsyncClient(transport=httpx.MockTransport(vendor))
    async with TestClient(TestServer(app)) as client:
        for _ in range(times):
            answer = await (await client.get("/subscriptions/usage")).json()
    return answer


MINIMAX_COUNTS = {
    # MiniMax's own CLI test fixture (MiniMax-AI/cli, test/fixtures/quota-response.json), its first entry as
    # published and a speech entry of the same keys: the older count shape, times in milliseconds, and
    # ``usage_count`` the calls LEFT (228 of 1500 left is 84.8 % spent).
    "base_resp": {"status_code": 0, "status_msg": "success"},
    "model_remains": [
        {"model_name": "MiniMax-M*", "start_time": 1776355200000, "end_time": 1776373200000, "remains_time": 7151954,
         "current_interval_total_count": 1500, "current_interval_usage_count": 228,
         "current_weekly_total_count": 0, "current_weekly_usage_count": 0,
         "weekly_start_time": 1776009600000, "weekly_end_time": 1776614400000, "weekly_remains_time": 248351954},
        {"model_name": "speech-hd", "start_time": 1776297600000, "end_time": 1776384000000, "remains_time": 18000000,
         "current_interval_total_count": 4000, "current_interval_usage_count": 3000,
         "current_weekly_total_count": 0, "current_weekly_usage_count": 0},
    ],
}

MINIMAX_PERCENT = {
    # CodexBar's test of the current Token Plan answer (steipete/CodexBar, MiniMaxCurrentTokenPlanResponseTests.swift),
    # with the ``video`` entry MiniMax's CLI issue #173 pasted for a model outside the plan (status 3, nothing
    # allowed). The counts are 0 and the shares LEFT are the figures; one share arrives as a string, as there.
    "model_remains": [
        {"start_time": 1780279200000, "end_time": 1780297200000, "remains_time": 16659830,
         "current_interval_total_count": 0, "current_interval_usage_count": 0, "model_name": "general",
         "current_weekly_total_count": 0, "current_weekly_usage_count": 0,
         "weekly_start_time": 1780243200000, "weekly_end_time": 1780848000000, "weekly_remains_time": 567459830,
         "current_interval_status": 1, "current_interval_remaining_percent": "96",
         "current_weekly_status": 1, "current_weekly_remaining_percent": 99},
        {"model_name": "video", "start_time": 1780848000000, "end_time": 1780934400000, "remains_time": 23965834,
         "current_interval_total_count": 0, "current_interval_usage_count": 0,
         "current_weekly_total_count": 0, "current_weekly_usage_count": 0,
         "current_interval_status": 3, "current_weekly_status": 3,
         "current_interval_remaining_percent": 100, "current_weekly_remaining_percent": 100},
    ],
    "base_resp": {"status_code": 0, "status_msg": "success"},
}


def test_minimax_usage_view_reads_the_shares_left_of_the_current_plan() -> None:
    view = subs.minimax_usage_view(MINIMAX_PERCENT)
    assert view["provider"] == "minimax_plan" and view["limit_reached"] is False
    assert view["windows"] == [
        {"name": "5h", "used_percent": 4.0, "resets_at": 1780297200.0, "window_seconds": 18000},
        {"name": "weekly", "used_percent": 1.0, "resets_at": 1780848000.0, "window_seconds": 7 * 86400},
    ], "a model outside the plan (status 3, nothing allowed) has no bar"


def test_minimax_usage_view_reads_usage_count_as_what_is_left() -> None:
    view = subs.minimax_usage_view(MINIMAX_COUNTS)
    five, speech = view["windows"]
    assert five == {"name": "5h", "used_percent": 84.8, "resets_at": 1776373200.0, "window_seconds": 18000}
    assert speech["name"] == "speech-hd · 1d" and speech["used_percent"] == 25.0
    assert [w["name"] for w in view["windows"]] == ["5h", "speech-hd · 1d"], "a weekly window with no allowance and no share is not drawn"


def test_minimax_usage_view_takes_a_wrapped_answer_a_spent_window_and_no_times() -> None:
    wrapped = {"data": {"base_resp": {"status_code": 0}, "model_remains": [
        {"model_name": "general", "current_interval_status": 2, "current_weekly_status": 1, "current_weekly_remaining_percent": 30},
    ]}}
    view = subs.minimax_usage_view(wrapped)
    assert view["windows"] == [
        {"name": "5h", "used_percent": 100.0, "resets_at": None, "window_seconds": None},
        {"name": "weekly", "used_percent": 70.0, "resets_at": None, "window_seconds": 7 * 86400},
    ]
    assert view["limit_reached"] is True
    weekly_only = subs.minimax_usage_view({"model_remains": [{"model_name": "general", "current_interval_status": 3, "current_weekly_remaining_percent": 55}]})
    assert [w["name"] for w in weekly_only["windows"]] == ["weekly"], "a plan with no 5-hour limit has no 5-hour bar"


@pytest.mark.parametrize(("answer", "words"), [
    # The codes are MiniMax's error table (platform.minimax.io/docs/api-reference/errorcode); the 1004 body is
    # the one CodexBar's tests hold.
    ({"base_resp": {"status_code": 1004, "status_msg": "cookie is missing, log in again"}}, "MiniMax refused the key (code 1004)"),
    ({"base_resp": {"status_code": 2049, "status_msg": "invalid api key"}}, "MiniMax refused the key (code 2049)"),
    ({"base_resp": {"status_code": 2057, "status_msg": "not token plan token"}}, "MiniMax refused the key (code 2057): it is not a plan key"),
    ({"base_resp": {"status_code": 2062, "status_msg": "x"}}, "MiniMax: no active plan behind this key"),
    ({"base_resp": {"status_code": 1002, "status_msg": "rate limit"}}, "MiniMax usage: rate limit (code 1002)"),
    ({"base_resp": {"status_code": 0}}, "MiniMax: could not read the plan's usage: the answer has no model_remains list"),
    ({"model_remains": [{"model_name": "general"}, "junk"]}, "MiniMax: could not read the plan's usage: no model in the answer has a limit"),
    ({"model_remains": [{"model_name": "general", "current_interval_total_count": 0, "current_interval_usage_count": 0}]}, "MiniMax: could not read the plan's usage"),
])
def test_minimax_usage_view_says_why_there_are_no_windows(answer: dict[str, Any], words: str) -> None:
    with pytest.raises(subs.SubscriptionError) as caught:
        subs.minimax_usage_view(answer)
    assert str(caught.value).startswith(words)


async def test_proxy_reads_the_minimax_plan_of_every_account_and_falls_back_to_the_old_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen: list[httpx.Request] = []

    def vendor(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        key = request.headers["authorization"]
        new = request.url.path == "/v1/token_plan/remains"
        if key == "Bearer mm-old":
            # An older plan's key: refused on the new path (Pulse's notes), read on the old one.
            return httpx.Response(401) if new else httpx.Response(200, json=MINIMAX_COUNTS)
        if key == "Bearer mm-payg":
            return httpx.Response(200, json={"base_resp": {"status_code": 2057, "status_msg": "not token plan token"}})
        return httpx.Response(200, json=MINIMAX_PERCENT) if new else httpx.Response(404)

    monkeypatch.setenv("MINIMAX_PLAN_API_KEY", "mm-main")
    monkeypatch.setenv("MINIMAX_PLAN_API_KEY__OLD", "mm-old")
    monkeypatch.setenv("MINIMAX_PLAN_API_KEY__PAYG", "mm-payg")
    _no_logins(monkeypatch, tmp_path)
    usage = await _usage_through_proxy(vendor, times=2)
    minimax = usage["minimax_plan"]
    assert minimax["logged_in"] is True and [w["name"] for w in minimax["windows"]] == ["5h", "weekly"]
    assert minimax["accounts"]["old"]["windows"][0]["used_percent"] == 84.8
    assert minimax["accounts"]["payg"]["error"].startswith("MiniMax refused the key (code 2057)"), "the documented path's reason is the one shown"
    assert str(seen[0].url) == "https://api.minimax.io/v1/token_plan/remains" and seen[0].headers["authorization"] == "Bearer mm-main"
    assert [r.url.path for r in seen if r.headers["authorization"] == "Bearer mm-old"] == ["/v1/token_plan/remains", "/v1/api/openplatform/coding_plan/remains"]
    assert len([r for r in seen if r.headers["authorization"] == "Bearer mm-main"]) == 1, "a minute's readings come from the cache"


async def test_proxy_reads_the_minimax_plan_on_its_mainland_host(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen: list[str] = []

    def vendor(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json=MINIMAX_PERCENT)

    monkeypatch.setenv("MINIMAX_PLAN_API_KEY", "mm-main")
    monkeypatch.setenv("KEYPROXY_UPSTREAM_MINIMAX_PLAN", "https://api.minimaxi.com/v1")
    _no_logins(monkeypatch, tmp_path)
    usage = await _usage_through_proxy(vendor)
    assert usage["minimax_plan"]["windows"][0]["used_percent"] == 4.0
    assert seen == ["https://api.minimaxi.com/v1/token_plan/remains"]


KIMI_POOLS = {
    # Moonshot's own client test (MoonshotAI/kimi-code, packages/oauth/test/managed-usage.test.ts): the current
    # ratio pools, a used fraction and an ISO reset each. ``limit_month_code`` is the code share inside the
    # monthly total, which the vendor client subtracts from it rather than showing as an allowance.
    "goods_version": 2,
    "usages": {
        "limit_5h": {"used_ratio": 0.3, "reset_time": "2026-09-11T18:00:00Z"},
        "limit_7d": {"used_ratio": 0.2, "reset_time": "2026-09-17T00:00:00Z"},
        "limit_month_total": {"used_ratio": 0.4, "reset_time": "2026-10-01T00:00:00Z"},
        "limit_month_code": {"used_ratio": 0.25, "reset_time": "2026-10-01T00:00:00Z"},
    },
}

KIMI_BOTH = {
    # A live answer a community tool kept as its fixture (bernardopg/AiOverviewControl, kimi-code-live-usages.json):
    # both shapes in one body, the 5-hour pool at 0 while its counts said 68 of 100, a nanosecond reset.
    "limits": [{"window": {"duration": 300, "timeUnit": "TIME_UNIT_MINUTE"}, "detail": {"limit": "100", "used": "68", "remaining": "32", "resetTime": "2026-09-30T04:20:09.284739Z"}}],
    "usages": {"limit_5h": {"used_ratio": 0, "reset_time": "2026-09-30T04:20:09Z"},
               "limit_month_total": {"used_ratio": 0.2252, "reset_time": "2026-10-21T00:00:00Z"},
               "limit_month_code": {"used_ratio": 0, "reset_time": "2026-10-21T00:00:00Z"}},
}

KIMI_COUNTS = {
    # The older count shape as CodexBar documents it (steipete/CodexBar, docs/kimi.md): ``usage`` is what Moonshot's
    # Python CLI labelled the weekly limit; ``used`` is missing from the limit here on purpose, to be taken
    # from ``remaining``.
    "usage": {"limit": "2048", "used": "214", "remaining": "1834", "resetTime": "2026-01-09T15:23:13.716839300Z"},
    "limits": [{"window": {"duration": 300, "timeUnit": "TIME_UNIT_MINUTE"}, "detail": {"limit": "200", "remaining": "61", "resetTime": "2026-01-06T13:33:02.717479433Z"}}],
}


def test_kimi_usage_view_reads_the_ratio_pools() -> None:
    view = subs.kimi_usage_view(KIMI_POOLS)
    assert view["provider"] == "kimi_coding" and view["limit_reached"] is False
    assert [(w["name"], w["used_percent"], w["window_seconds"]) for w in view["windows"]] == [("5h", 30.0, 18000), ("weekly", 20.0, 7 * 86400), ("monthly", 40.0, 30 * 86400)]
    assert view["windows"][0]["resets_at"] == 1789149600.0


def test_kimi_usage_view_prefers_the_counts_where_both_shapes_name_a_window() -> None:
    view = subs.kimi_usage_view(KIMI_BOTH)
    assert [(w["name"], w["used_percent"]) for w in view["windows"]] == [("5h", 68.0), ("monthly", 22.52)]
    assert view["windows"][0]["resets_at"] == pytest.approx(1790742009.284739), "nanoseconds are cut, not refused"


def test_kimi_usage_view_reads_the_older_counts() -> None:
    view = subs.kimi_usage_view(KIMI_COUNTS)
    five, week = view["windows"]
    assert five["name"] == "5h" and five["used_percent"] == 69.5, "used is the limit less what remains"
    assert week == {"name": "weekly", "used_percent": 10.45, "resets_at": pytest.approx(1767972193.716839), "window_seconds": 7 * 86400}


def test_kimi_usage_view_ignores_what_it_does_not_know() -> None:
    view = subs.kimi_usage_view({"usages": {"limit_5h": {"used_ratio": "1"}, "limit_quarter": {"used_ratio": 0.5}, "limit_7d": {"used_ratio": None}},
                                 "limits": [{"window": {"duration": 3, "timeUnit": "TIME_UNIT_FORTNIGHT"}, "detail": {"limit": "1", "used": "1"}}, "junk"]})
    assert view["windows"] == [{"name": "5h", "used_percent": 100.0, "resets_at": None, "window_seconds": 18000}]
    assert view["limit_reached"] is True


@pytest.mark.parametrize("answer", [{"usages": {}}, {"usages": {"limit_month_code": {"used_ratio": 0.1}}}, {"limits": [{"window": {}, "detail": {}}]}, []])
def test_kimi_usage_view_says_it_could_not_read_an_answer_without_limits(answer: Any) -> None:
    # ``{"usages": {}}`` is what the vendor's own test kit answers for an account with nothing to show.
    with pytest.raises(subs.SubscriptionError) as caught:
        subs.kimi_usage_view(answer)
    assert str(caught.value).startswith("Kimi Code: could not read the plan's usage:")


async def test_proxy_reads_the_kimi_plan_of_every_account(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen: list[httpx.Request] = []

    def vendor(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        key = request.headers["authorization"]
        if key == "Bearer kimi-expired":
            # The body Moonshot's test kit stubs for a refused token.
            return httpx.Response(401, json={"message": "invalid access token"})
        if key == "Bearer kimi-removed":
            return httpx.Response(400, json={"error": {"message": "business member removed", "code": "REASON_BUSINESS_MEMBER_REMOVED"}})
        if key == "Bearer kimi-page":
            return httpx.Response(200, text="<html>not json</html>")
        return httpx.Response(200, json=KIMI_POOLS)

    monkeypatch.setenv("KIMI_CODING_API_KEY", "kimi-main")
    monkeypatch.setenv("KIMI_CODING_API_KEY__OLD", "kimi-expired")
    monkeypatch.setenv("KIMI_CODING_API_KEY__TEAM", "kimi-removed")
    monkeypatch.setenv("KIMI_CODING_API_KEY__ODD", "kimi-page")
    _no_logins(monkeypatch, tmp_path)
    usage = await _usage_through_proxy(vendor)
    kimi = usage["kimi_coding"]
    assert kimi["logged_in"] is True and [w["name"] for w in kimi["windows"]] == ["5h", "weekly", "monthly"]
    assert kimi["accounts"]["old"]["error"].startswith("Kimi Code refused the key (HTTP 401)")
    assert kimi["accounts"]["team"]["error"] == "Kimi Code usage: HTTP 400: business member removed"
    assert kimi["accounts"]["odd"]["error"] == "Kimi Code: could not read the plan's usage: the answer is not JSON (text/plain; charset=utf-8)"
    first = seen[0]
    assert str(first.url) == "https://api.kimi.ai/coding/v1/usages"
    assert first.headers["authorization"] == "Bearer kimi-main" and first.headers["accept"] == "application/json"


async def test_proxy_reads_the_kimi_plan_where_its_address_points(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen: list[str] = []

    def vendor(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(404, json={"message": "not found"})

    monkeypatch.setenv("KIMI_CODING_API_KEY", "kimi-main")
    monkeypatch.setenv("KEYPROXY_UPSTREAM_KIMI_CODING", "https://api.kimi.com/coding/v1/")
    _no_logins(monkeypatch, tmp_path)
    usage = await _usage_through_proxy(vendor)
    assert seen == ["https://api.kimi.com/coding/v1/usages"]
    assert usage["kimi_coding"]["error"] == "Kimi Code usage: HTTP 404: the plan's address should end in /coding/v1"


async def test_proxy_reports_minimax_and_kimi_plans_without_a_key_as_not_connected(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("MINIMAX_PLAN_API_KEY", raising=False)
    monkeypatch.delenv("KIMI_CODING_API_KEY", raising=False)
    _no_logins(monkeypatch, tmp_path)
    usage = await _usage_through_proxy(lambda request: httpx.Response(500))
    assert usage["minimax_plan"] == {"provider": "minimax_plan", "logged_in": False}
    assert usage["kimi_coding"] == {"provider": "kimi_coding", "logged_in": False}
