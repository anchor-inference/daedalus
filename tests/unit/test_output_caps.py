"""The reply cap: what a preset asks for by default, what an old flat default becomes, and what the key proxy sends.

A preset of a model that takes 128,000 output tokens was given 32,000, and the key proxy clamped every
Claude request to 32,000 again whatever the preset said: a file larger than that was cut mid-call and lost.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest
import tomli_w

from daedalus.config import ModelPresetConfig, RuntimeConfig, default_output_tokens

KEYPROXY_DIR = Path(__file__).resolve().parents[2] / "deploy" / "keyproxy"
if str(KEYPROXY_DIR) not in sys.path:
    sys.path.insert(0, str(KEYPROXY_DIR))


def _load(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, KEYPROXY_DIR / f"{name}.py")
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    sys.modules[name] = module
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


_load("subscriptions")
claude = _load("claude")


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("claude-opus-5-5", 64_000), ("claude-sonnet-5-5", 64_000), ("claude-haiku-5-5", 64_000), ("claude-fable-5-2", 64_000),
        ("claude-haiku-4-5", 64_000), ("claude-haiku-4-5-20251001", 64_000), ("anthropic/claude-sonnet-5", 64_000),
        # A gateway's variant of the name, and every other family: the host does not know their limit.
        ("claude-opus-5-5-medium", None), ("gpt-6-luna", None), ("deepseek-flash", None), ("Qwen3.6", None),
    ],
)
def test_a_documented_family_gets_a_streaming_default_and_any_other_model_none(model: str, expected: int | None) -> None:
    assert default_output_tokens(model) == expected


def test_an_unset_cap_follows_the_model_and_a_set_one_is_kept() -> None:
    assert ModelPresetConfig(provider="claude", model="claude-opus-5-5").max_output_tokens == 64_000
    assert ModelPresetConfig(provider="x", model="some-local-model").max_output_tokens == 32_000
    assert ModelPresetConfig(provider="claude", model="claude-opus-5-5", max_output_tokens=20_000).max_output_tokens == 20_000


def test_the_migration_rewrites_only_the_old_flat_default_of_a_known_model_and_only_once(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    presets = {
        "a": {"provider": "claude", "model": "claude-haiku-5-5", "max_output_tokens": 32_000},
        "b": {"provider": "claude", "model": "claude-sonnet-5-5", "max_output_tokens": 42_000},
        "c": {"provider": "vllm", "model": "Qwen3.6", "max_output_tokens": 32_000},
    }
    path.write_text(tomli_w.dumps({"seeded": ["claude-subscription"], "presets": presets, "model": {"preset": "a"}}))
    config = RuntimeConfig.load(path)
    assert [config.presets[p].max_output_tokens for p in "abc"] == [64_000, 42_000, 32_000]
    assert "output-cap-by-model" in config.seeded
    # Set back by hand afterwards, it stays.
    config.presets["a"].max_output_tokens = 32_000
    config.save(path)
    assert RuntimeConfig.load(path).presets["a"].max_output_tokens == 32_000


def _translated(model: str, **extra: Any) -> dict[str, Any]:
    body = {"model": model, "stream": True, "messages": [{"role": "user", "content": "write it"}],
            "tools": [{"type": "function", "function": {"name": "Write", "parameters": {"type": "object", "properties": {}}}}], **extra}
    out, _ = claude.chat_to_messages(body, login=False)
    return out


def test_the_proxy_passes_the_callers_cap_and_lowers_only_what_the_family_cannot_take() -> None:
    assert _translated("claude-opus-5-5", max_tokens=64_000)["max_tokens"] == 64_000
    assert _translated("claude-opus-5-5", max_tokens=500_000)["max_tokens"] == 128_000
    assert _translated("claude-haiku-4-5", max_tokens=100_000)["max_tokens"] == 64_000
    assert _translated("claude-opus-5-5", max_completion_tokens=50_000)["max_tokens"] == 50_000
    assert _translated("claude-opus-5-5")["max_tokens"] == claude.DEFAULT_OUTPUT


def test_the_proxy_asks_for_tool_arguments_to_stream_as_they_are_written() -> None:
    """Held back until whole, a Write's body cut by the cap never arrived: only its path did."""
    tools = _translated("claude-opus-5-5", max_tokens=64_000)["tools"]
    assert tools and all(tool["eager_input_streaming"] is True for tool in tools)
    json.dumps(tools)
