"""Native mode over HTTP: what each vendor's client is ready for, the operator's choice between the
client and the direct route, and the door a client's tool relay calls Daedalus's tools through.

The status is asked of the clients themselves. Whether one is installed is whether its executable is
there; its version is what ``--version`` prints; whether it is signed in is what its own status command
says (``claude auth status``, ``codex login status``, ``agy models``). Nothing here opens a client's
login folder: the tokens are the client's, and Daedalus reading them is the thing native mode exists
to stop.

The two tool routes are not the operator's. They are called by the relay a client starts
(``python -m daedalus.native.mcp_stdio``), which proves itself with the token the host minted for that
one client and put in its environment, and they reach only that chat's tools.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import re
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Literal

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from daedalus.config import (
    NATIVE_LABELS,
    NATIVE_MODEL_SEEDS,
    NATIVE_PROVIDERS,
    native_preset_entry,
    native_provider_entry,
    preset_id_for,
)
from daedalus.host.gitrun import child_environment
from daedalus.native.contract import VENDORS, NativeToolCall
from daedalus.native.runner import executable

if TYPE_CHECKING:
    from daedalus.app import Application

logger = logging.getLogger(__name__)

STATUS_TTL_SECONDS = 60.0
"""How long one reading of the clients stands. Each reading starts a few processes, and one of them
asks its vendor for the model list; the settings page asks for the status every time it is opened."""
PROBE_TIMEOUT_SECONDS = 15.0

LOGIN_HINTS = {"claude": "claude auth login", "codex": "codex login", "agy": "agy"}
"""The command that signs each client in, run by the operator on the machine whose login the client uses."""
INSTALL_HINTS = {
    "claude": "install Claude Code, then: claude auth login",
    "codex": "install the Codex CLI, then: codex login",
    "agy": "install the Antigravity CLI, then run agy once and sign in",
}
EFFORTS: dict[str, list[str]] = {"claude": ["low", "medium", "high", "xhigh", "max"], "codex": ["low", "medium", "high", "xhigh"], "agy": []}
"""The efforts each client takes beside a model. Antigravity has none: its model ids carry the effort."""
DIRECT_VENDORS = ("claude", "codex")
"""The vendors that have a direct route through the key proxy at all. Antigravity never did."""

Probe = Callable[[list[str]], Any]


class ModeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    vendor: str
    mode: Literal["native", "direct"]
    acknowledge_risk: bool = False


class ToolCallBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    call_id: str = Field(min_length=1, max_length=200)
    name: str = Field(min_length=1, max_length=200)
    arguments: dict[str, Any] = Field(default_factory=dict)


async def run_probe(argv: list[str]) -> tuple[int, str]:
    """One of a client's own commands: its exit code and what it printed. ``(-1, "")`` when it could
    not be run or did not answer in time."""
    try:
        process = await asyncio.create_subprocess_exec(
            *argv, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            # The allowlist every child of the host gets: the client finds its own login under the home,
            # and none of the host's keys are in its environment.
            env=child_environment(),
        )
    except OSError:
        return -1, ""
    try:
        out, _ = await asyncio.wait_for(process.communicate(), PROBE_TIMEOUT_SECONDS)
    except TimeoutError:
        process.kill()
        await process.wait()
        return -1, ""
    return int(process.returncode or 0), out.decode("utf-8", "replace")


def parse_version(text: str) -> str:
    found = re.search(r"\d+\.\d+\.\d+(?:[-.\w]*)", text)
    return found.group(0) if found else ""


def parse_agy_models(text: str) -> list[dict[str, Any]]:
    """``agy models`` prints one ``id<TAB>label`` line per model, after a line that says it is fetching."""
    models: list[dict[str, Any]] = []
    for line in text.splitlines():
        model_id, tab, label = line.partition("\t")
        if tab and model_id.strip() and " " not in model_id.strip():
            models.append({"id": model_id.strip(), "label": label.strip() or model_id.strip(), "efforts": []})
    return models


async def read_client(vendor: str, path: str | None, probe: Probe) -> dict[str, Any]:
    """What ``vendor``'s client says of itself: installed, its version, signed in or not, its models if it lists them."""
    if path is None:
        return {"installed": False, "version": "", "logged_in": False, "login_hint": INSTALL_HINTS[vendor], "models": []}
    code, out = await probe([path, "--version"])
    version = parse_version(out) if code == 0 else ""
    logged_in: bool | None
    models: list[dict[str, Any]] = []
    if vendor == "claude":
        code, out = await probe([path, "auth", "status"])
        try:
            # One field of the client's own answer; the account it names is not kept or passed on.
            logged_in = bool(json.loads(out).get("loggedIn")) if code == 0 else False
        except (ValueError, AttributeError):
            logged_in = None
    elif vendor == "codex":
        code, _out = await probe([path, "login", "status"])
        logged_in = None if code == -1 else code == 0
    else:
        code, out = await probe([path, "models"])
        models = parse_agy_models(out) if code == 0 else []
        # Its list of models is the one thing this client only tells an account that is signed in.
        logged_in = None if code == -1 else bool(models)
    # ``logged_in`` is null when the client could not be asked: unknown until its first turn, which says so
    # itself if it is not. The hint is the command alone either way, since the app offers it to be copied.
    hint = "" if logged_in else LOGIN_HINTS[vendor]
    return {"installed": True, "version": version, "logged_in": logged_in, "login_hint": hint, "models": models}


def register(api: FastAPI, app: Application, auth: Callable[..., Any], *, probe: Probe | None = None) -> None:
    probe = probe or run_probe
    cache: dict[str, Any] = {"at": 0.0, "clients": {}}

    def runs() -> Any:
        manager = getattr(app, "manager", None)
        found = getattr(manager, "native", None)
        if found is None:
            raise HTTPException(503, "native mode is not kept by this process")
        return found

    def models_of(vendor: str, read: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """The models the pickers offer: the client's own list once it has given one, else the presets
        the operator has for it, else the seed."""
        reported = read or runs().models.get(vendor) or []
        if reported:
            return [{"id": m["id"], "label": m["label"], "efforts": m.get("efforts") or EFFORTS[vendor]} for m in reported]
        provider_id = next(pid for pid, v in NATIVE_PROVIDERS.items() if v == vendor)
        configured = [{"id": p.model, "label": p.label or p.model, "efforts": EFFORTS[vendor]} for p in app.config.presets.values() if p.provider == provider_id and p.model]
        return configured or [{"id": model, "label": label, "efforts": EFFORTS[vendor]} for model, label, _window in NATIVE_MODEL_SEEDS[vendor]]

    async def clients(refresh: bool) -> dict[str, dict[str, Any]]:
        if refresh or not cache["clients"] or time.monotonic() - cache["at"] > STATUS_TTL_SECONDS:
            settings = app.settings
            read = await asyncio.gather(*(read_client(vendor, executable(vendor, settings), probe) for vendor in VENDORS))
            cache["clients"] = dict(zip(VENDORS, read, strict=True))
            cache["at"] = time.monotonic()
        return cache["clients"]

    @api.get("/api/native/status")
    async def status(refresh: bool = False, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        modes = await runs().modes()
        vendors: dict[str, Any] = {}
        for vendor, read in (await clients(refresh)).items():
            vendors[vendor] = {
                **read,
                "models": models_of(vendor, read["models"]),
                "mode": modes[vendor] if vendor in DIRECT_VENDORS else "native",
                "direct_allowed": vendor in DIRECT_VENDORS,
            }
        return {"vendors": vendors}

    @api.put("/api/native/mode")
    async def set_mode(body: ModeBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        if body.vendor not in VENDORS:
            raise HTTPException(400, f"no such vendor {body.vendor!r}")
        if body.vendor not in DIRECT_VENDORS:
            raise HTTPException(400, f"{NATIVE_LABELS[body.vendor]} has no direct route: it runs through its own client only")
        if body.mode == "direct" and not body.acknowledge_risk:
            raise HTTPException(400, "the direct route signs requests with the client's login, which the vendor may suspend the account for; confirm with acknowledge_risk")
        closed = await runs().set_mode(body.vendor, body.mode, acknowledged=body.acknowledge_risk)
        if body.mode == "native":
            await ensure_models(body.vendor)
        logger.warning("%s now runs %s%s", body.vendor, "through its own client" if body.mode == "native" else "on the direct route (risk acknowledged)",
                       f"; {len(closed)} native session(s) stopped" if closed else "")
        return {"vendor": body.vendor, "mode": body.mode, "stopped_sessions": closed}

    async def ensure_models(vendor: str) -> None:
        """Give an installation that was never seeded the vendor's native provider and a preset per known
        model, so choosing the client is all it takes to have a model to pick."""
        provider_id = next(pid for pid, v in NATIVE_PROVIDERS.items() if v == vendor)
        if provider_id in app.config.providers:
            return
        raw = app.config.model_dump(mode="json")
        raw.setdefault("providers", {})[provider_id] = native_provider_entry(vendor)
        for model, label, window in NATIVE_MODEL_SEEDS[vendor]:
            raw.setdefault("presets", {}).setdefault(preset_id_for(provider_id, model), native_preset_entry(provider_id, vendor, model, label, window))
        await app.save_config(type(app.config).model_validate(raw))

    def relay_host(session_id: str, token: str | None) -> Any:
        """The tool host of the chat whose relay is calling, once the relay has proved it is that chat's."""
        native = runs()
        expected = native.tokens.get(session_id)
        if not token or expected is None or not hmac.compare_digest(token.encode(), expected.encode()):
            # One answer whether the chat has no client or the token is wrong: the route says nothing
            # about which chats are running to a caller that cannot prove it is one of them.
            raise HTTPException(401, "not a running native session, or not its token")
        return native.hosts[session_id]

    @api.post("/api/native/sessions/{session_id}/tools/list")
    async def tools_list(session_id: str, x_native_token: str | None = Header(default=None)) -> dict[str, Any]:
        host = relay_host(session_id, x_native_token)
        return {"tools": [{"name": spec.name, "description": spec.description, "input_schema": spec.input_schema} for spec in host.specs()]}

    @api.post("/api/native/sessions/{session_id}/tools/call")
    async def tools_call(session_id: str, body: ToolCallBody, x_native_token: str | None = Header(default=None)) -> dict[str, Any]:
        """Run one tool call for the chat's client. Holds while an approval is pending, as the call does."""
        host = relay_host(session_id, x_native_token)
        result = await host.call(NativeToolCall(body.call_id, body.name, body.arguments))
        return {"content": list(result.content), "is_error": result.is_error}


__all__ = ["EFFORTS", "LOGIN_HINTS", "parse_agy_models", "parse_version", "read_client", "register", "run_probe"]
