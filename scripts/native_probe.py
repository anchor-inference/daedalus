"""Drive one real turn of a native chat: the vendor's own client, through the host's own pieces.

    uv run python scripts/native_probe.py claude
    uv run python scripts/native_probe.py codex --model <model> --effort high
    uv run python scripts/native_probe.py agy --tool          # ask for a Daedalus tool call as well
    uv run python scripts/native_probe.py claude --fake       # the scripted adapter: the host's half alone

It builds a throwaway installation in a temporary folder (its own database, workspace and API on a
free loopback port), makes a chat on the vendor's native provider, sends one message, and prints
every session event the app would be sent, then what was kept: the run, the client's session id,
the usage row. The client is the operator's installed one with the operator's login, so a real turn
spends a little of the plan; nothing here reads the login.

Exit code 0 when the turn completed (and, with ``--tool``, the tool was called), 1 otherwise.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import socket
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import uvicorn

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from daedalus.config import (  # noqa: E402 — after the path, so the script runs from any folder
    NATIVE_MODEL_SEEDS,
    NATIVE_PROVIDERS,
    ModelConfig,
    ModelPresetConfig,
    ProviderConfig,
    RuntimeConfig,
    Settings,
    preset_id_for,
)
from daedalus.extensions.api import build_app  # noqa: E402
from daedalus.host.session_runner import SessionManager  # noqa: E402
from daedalus.native.contract import (  # noqa: E402
    VENDORS,
    FakeAdapter,
    NativeToolCall,
    TextDelta,
    TurnEnded,
    Usage,
)
from daedalus.native.runner import executable  # noqa: E402
from daedalus.stores.database import Database  # noqa: E402

PROMPT = "Reply with the single word PONG and nothing else."
TOOL_PROMPT = "Call the NotesList tool once, then reply with the single word DONE."
QUIET = {"content_block_delta"}
"""Printed as the text they carry rather than one line each."""


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def brief(payload: dict[str, Any]) -> str:
    text = json.dumps(payload, ensure_ascii=False, default=str)
    return text if len(text) <= 220 else text[:217] + "..."


async def probe(args: argparse.Namespace) -> int:
    vendor = args.vendor
    provider_id = next(pid for pid, named in NATIVE_PROVIDERS.items() if named == vendor)
    model = args.model or NATIVE_MODEL_SEEDS[vendor][0][0]
    preset_id = preset_id_for(provider_id, model)
    root = Path(tempfile.mkdtemp(prefix="daedalus-native-probe-"))
    os.environ.setdefault("OWNER_USER_ID", "1")
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        state_dir=root / "state", workspaces_dir=root / "workspaces", bot_repo_dir=ROOT, owner_user_id=1,
        api_host="127.0.0.1", api_port=free_port(),
    )
    config = RuntimeConfig(
        model=ModelConfig(preset=preset_id, auto_fallback=False),
        providers={provider_id: ProviderConfig(kind="native", billing="subscription")},
        presets={preset_id: ModelPresetConfig(provider=provider_id, model=model, **({"reasoning_effort": args.effort} if args.effort else {}))},
    )
    found = executable(vendor, settings)
    print(f"vendor   {vendor}\nclient   {found or 'not found'}\nmodel    {model} ({args.effort or 'default effort'})\nstate    {root}")
    if found is None and not args.fake:
        print("the client is not installed here; nothing to probe")
        return 1

    db = Database(settings.db_path, workspaces_dir=settings.workspaces_dir)
    await db.open()
    manager = SessionManager(settings, config, db=db)
    await manager.start()
    if args.fake:
        call = [NativeToolCall("probe-1", "NotesList", {})] if args.tool else []
        script = [TextDelta("b1", "PO"), *call, TextDelta("b2" if call else "b1", "NG"), Usage(12, 3, raw={}), TurnEnded()]
        manager.native.adapter_factory = lambda named: FakeAdapter([script], named)
    # The relay's door: a client that takes the tools through its relay calls back over HTTP.
    app = SimpleNamespace(settings=settings, config=config, db=db, manager=manager, front=None, extensions={}, guard=None, create_session=manager.create_session)
    server = uvicorn.Server(uvicorn.Config(build_app(app, "probe-token"), host="127.0.0.1", port=settings.api_port, log_level="warning"))  # type: ignore[arg-type]
    serving = asyncio.create_task(server.serve())

    seen: list[tuple[str, dict[str, Any]]] = []
    said: list[str] = []

    async def sink(session_id: str, event: Any) -> None:
        kind = event.type.value if hasattr(event.type, "value") else str(event.type)
        payload = dict(event.payload or {})
        seen.append((kind, payload))
        if kind == "content_block_delta":
            delta = payload.get("delta") or {}
            if delta.get("type") == "text_delta":
                said.append(str(delta.get("text") or ""))
            return
        print(f"  {kind:<22} {brief(payload)}")

    manager.add_sink(sink)
    status = "never started"
    try:
        state = await manager.create_session("native probe")
        session_id = state.session.id
        print(f"session  {session_id}\n")
        await manager.submit(session_id, args.prompt or (TOOL_PROMPT if args.tool else PROMPT))
        waited = 0.0
        while state.running or (state.housekeeping is not None and not state.housekeeping.done()):
            await asyncio.sleep(0.1)
            waited += 0.1
            if state.metadata.get("policy_pending") or state.pending is not None:
                # Nobody is at the app to answer a card here; a probe that waited on one would never end.
                print("\nthe turn is waiting on an approval or a question; stopping it")
                await manager.stop(session_id)
            if waited > args.seconds:
                print(f"\nno end of turn after {args.seconds:.0f} s; stopping it")
                await manager.stop(session_id)
                waited = float("-inf")
        run = await db.fetchone("SELECT id, status FROM runs WHERE session_id = ? ORDER BY created_at DESC, rowid DESC LIMIT 1", (session_id,))
        status = str(run["status"]) if run is not None else "no run"
        kept = await db.fetchone("SELECT vendor, provider_session_id, model, effort, open_run_id FROM native_sessions WHERE session_id = ?", (session_id,))
        usage = await db.fetchall("SELECT input_tokens, output_tokens, cache_read_tokens, cost_usd FROM usage_events WHERE session_id = ? AND purpose = 'native'", (session_id,))
        tools = [(payload.get("tool_name"), payload.get("origin", "daedalus")) for kind, payload in seen if kind == "tool_use_start"]
        print(f"\nanswer   {''.join(said).strip()!r}")
        print(f"run      {status}")
        print(f"tools    {tools or 'none'}")
        print(f"session  {dict(kept) if kept is not None else 'no row'}")
        print(f"usage    {[dict(row) for row in usage] or 'no row'}")
        called = any(origin == "daedalus" for _name, origin in tools)
        return 0 if status == "completed" and (called or not args.tool) else 1
    finally:
        await manager.close()
        server.should_exit = True
        await serving
        await db.close()
        if not args.keep:
            shutil.rmtree(root, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Drive one real turn of a native chat through the host.")
    parser.add_argument("vendor", choices=VENDORS)
    parser.add_argument("--model", default="", help="the client's model id; default: the first seeded one")
    parser.add_argument("--effort", default="", help="the reasoning effort, where the client takes one")
    parser.add_argument("--prompt", default="", help="the message to send")
    parser.add_argument("--tool", action="store_true", help="ask for a Daedalus tool call and require one")
    parser.add_argument("--fake", action="store_true", help="the scripted adapter in place of the client")
    parser.add_argument("--keep", action="store_true", help="keep the temporary installation")
    parser.add_argument("--seconds", type=float, default=180.0, help="how long to wait for the end of the turn")
    return asyncio.run(probe(parser.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
