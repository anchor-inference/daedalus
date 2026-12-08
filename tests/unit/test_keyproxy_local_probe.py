"""The local probe: the sidecar's measured file, and the key proxy consuming it without trusting a shape."""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

KEYPROXY_DIR = Path(__file__).resolve().parents[2] / "deploy" / "keyproxy"
if str(KEYPROXY_DIR) not in sys.path:
    sys.path.insert(0, str(KEYPROXY_DIR))


def _load(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, KEYPROXY_DIR / f"{name}.py")
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    sys.modules[name] = module
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


clients = _load("clients")
probe = _load("probe")


def _profile(version: str = "2.1.339") -> dict[str, str]:
    return {
        "version": version,
        "stainless_package_version": "0.129.0",
        "stainless_runtime_version": "v26.13.0",
        "stainless_os": "Linux",
        "stainless_arch": "x64",
        "betas": "claude-code-20250219,oauth-2025-04-20",
    }


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for spec in clients.SPECS.values():
        monkeypatch.delenv(spec.pin_variable, raising=False)
        monkeypatch.delenv(spec.variable, raising=False)
    monkeypatch.delenv("KEYPROXY_PROBE_DIRS", raising=False)
    monkeypatch.setenv("KEYPROXY_PROBE_DIR", str(tmp_path / "probe"))
    clients._probe_bad_version.clear()
    yield
    clients._probe_bad_version.clear()


def _write(folder: Path, value: dict[str, Any]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "claude.json").write_text(json.dumps(value), encoding="utf-8")


def test_a_complete_local_profile_is_used_whole(tmp_path: Path) -> None:
    _write(tmp_path / "probe", {"schema": 1, "client": "claude", "fields": _profile()})
    current = clients.profile("claude")
    assert current["version"] == "2.1.339" and current["source"] == "probe"
    assert current["stainless_runtime_version"] == "v26.13.0" and current["betas"] == "claude-code-20250219,oauth-2025-04-20"


def test_an_incomplete_local_profile_is_ignored(tmp_path: Path) -> None:
    _write(tmp_path / "probe", {"schema": 1, "client": "claude", "fields": {"version": "2.1.339", "betas": "x"}})
    current = clients.profile("claude")
    assert current["version"] != "2.1.339" and current["source"] == "default"


def test_a_refused_local_profile_falls_back_for_an_hour(tmp_path: Path) -> None:
    _write(tmp_path / "probe", {"schema": 1, "client": "claude", "fields": _profile()})
    assert clients.profile("claude")["source"] == "probe"
    clients.mark_probe_bad("claude")
    current = clients.profile("claude")
    assert current["source"] == "default" and current["version"] == clients.SPECS["claude"].defaults["version"]


def test_the_probe_capture_yields_the_fields_the_proxy_needs() -> None:
    captured = {
        "headers": [
            "Accept: application/json",
            "User-Agent: claude-cli/2.1.339 (external, sdk-cli)",
            "x-stainless-package-version: 0.129.0",
            "x-stainless-runtime-version: v26.13.0",
            "x-stainless-os: Linux",
            "x-stainless-arch: x64",
            "anthropic-beta: claude-code-20250219,oauth-2025-04-20",
        ],
        "body": "{}",
    }
    fields = probe.profile_from_capture(captured)
    assert fields == _profile()
    assert probe.profile_from_capture({"headers": ["User-Agent: something"]}) == {}


def test_newest_version_accepts_the_file_layout_the_cli_uses(tmp_path: Path) -> None:
    for version in ("2.1.331", "2.1.337", "2.1.339"):
        (tmp_path / version).write_text("binary")
    (tmp_path / "notes").write_text("not a version")
    assert probe.newest_version(tmp_path) == "2.1.339"


def test_the_codex_capture_yields_the_entrypoint_platform_and_terminal() -> None:
    captured = {
        "headers": [
            "originator: codex_exec",
            "user-agent: codex_exec/0.167.0 (Ubuntu 24.4.0; x86_64) xterm-256color (codex_exec; 0.167.0)",
        ]
    }
    assert probe.profile_from_codex(captured) == {
        "version": "0.167.0",
        "originator": "codex_exec",
        "mode": "codex_exec",
        "platform": "(Ubuntu 24.4.0; x86_64)",
        "terminal": "xterm-256color",
    }


def test_codex_binaries_are_found_under_an_nvm_layout(tmp_path: Path) -> None:
    binary = tmp_path / "versions" / "node" / "v24" / "lib" / "node_modules" / "@openai" / "codex" / "node_modules" / "@openai" / "codex-linux-x64" / "vendor" / "x86_64-unknown-linux-musl" / "bin" / "codex"
    binary.parent.mkdir(parents=True)
    binary.write_text("binary")
    assert probe.codex_binaries(str(tmp_path)) == [binary.resolve()]


def test_two_probe_directories_choose_the_newer_measurement(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    one, two = tmp_path / "one", tmp_path / "two"
    _write(one, {"schema": 1, "client": "claude", "fields": _profile("2.1.338")})
    _write(two, {"schema": 1, "client": "claude", "fields": _profile("2.1.339")})
    monkeypatch.setenv("KEYPROXY_PROBE_DIRS", f"{one}{os.pathsep}{two}")
    current = clients.profile("claude")
    assert current["version"] == "2.1.339" and current["source"] == "probe"
