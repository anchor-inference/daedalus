"""A chat run whose engine is a subscription model's own client.

The session runner starts every run the same way: it records the run, announces it, and hands a task
the driving. For a chat on a native provider the task comes here instead of to the core. One client per
chat is opened (or reopened by the client's own session id), the operator's message goes to it, and
what it reports is drawn as the session's ordinary events and written to the transcript as ordinary
messages, so everything around the run — the app, the transcript, undo, the queue, the fronts — sees a
run like any other.

What is the client's stays the client's: its login, its loop, its context and its compaction. Daedalus
gives it its own tools and the operator's answers (:mod:`daedalus.native.tools`), a short account of
who it is working for, and the turn's context when that changed.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import os
import re
import secrets
import shlex
import shutil
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from protocore.contracts.types import IMAGE_REFS_METADATA_KEY, Message, MessageRole, TextBlock

from daedalus.config import (
    NATIVE_MODEL_SEEDS,
    NATIVE_PROVIDERS,
    is_keyproxy_url,
    keyproxy_base,
    native_preset_entry,
    native_provider_entry,
    native_vendor,
    preset_id_for,
)
from daedalus.host import attached_files, prompts
from daedalus.host.engine_factory import TENANT
from daedalus.native.approvals import HeldCalls
from daedalus.native.contract import (
    VENDORS,
    Failed,
    NativeAdapter,
    NativeDelta,
    NativeStart,
    PromptBlock,
    ProviderSession,
    RateLimits,
    Usage,
    Vendor,
)
from daedalus.native.events import EventMapper
from daedalus.native.tools import NativeToolHost
from daedalus.providers.openai_compat import UsageRecord
from daedalus.stores import quota

logger = logging.getLogger(__name__)

IDLE_CLOSE_SECONDS = 900.0
"""How long a client that is not in a turn is kept open. Reopening costs a process start and a resume
of the conversation; keeping one costs its memory for as long as the chat sits there."""

MAX_IDLE_CLIENTS = 4
"""How many clients may sit open between turns. Each is a process of a few hundred megabytes, and a
machine with a dozen chats open must not hold a dozen of them: past this the longest idle one is closed."""

CANCEL_GRACE_SECONDS = 15.0
"""How long a stopped turn is given to say it stopped before its run is ended under it."""

CONTEXT_OPEN, CONTEXT_CLOSE = "<daedalus-context>", "</daedalus-context>"
HISTORY_OPEN, HISTORY_CLOSE = "<daedalus-history>", "</daedalus-history>"

HISTORY_TAIL_CHARS = 12_000
"""How much of the conversation's end is quoted to a new client session when no model could summarise it."""

NATIVE_NOTE = f"""\
You are running inside Daedalus through your own client. Your own tools do the files, the shell and the web. The Daedalus \
tools you are given do what only Daedalus has: the board, notes, artifacts, pages, the calendar, the browser, memory, \
helpers, skills, schedules and questions to the operator (AskUser). Use them for those things rather than files of your own.
A block in {CONTEXT_OPEN} tags at the head of a message is Daedalus's account of the state of things as the turn starts, \
and a block in {HISTORY_OPEN} tags is its summary of the conversation before this client session. Neither is the \
operator's words or a request.
When an action needs the operator's approval, a card is shown to them and the call waits for the answer; do not ask \
for the approval in words as well.
"""

NATIVE_RULES = """\
Working rules:
- Act first; ask with AskUser only when a choice is genuinely the operator's to make.
- Verify results by running them. Report facts, not intentions.
- Answer in the language the operator wrote in; keep internal notes, code and file names in English.
- The working directory is the session's workspace and the place for your files. Files the operator sends are in its inbox/ directory; deliver results with SendFile.
"""
"""The working rules a native client is given when the operator wrote none: the built-in ones, less
everything that names a tool the client does not have or describes a loop it does not run."""

BINARIES: dict[str, str] = {"claude": "claude", "codex": "codex", "agy": "agy"}

INSTALL_PATTERNS: dict[str, tuple[str, ...]] = {
    "claude": (".local/share/claude/versions/*", "claude/versions/*"),
    "codex": (
        ".nvm/versions/node/*/lib/node_modules/@openai/codex/node_modules/@openai/codex-*/vendor/*/bin/codex",
        "node/*/lib/node_modules/@openai/codex/node_modules/@openai/codex-*/vendor/*/bin/codex",
    ),
    "agy": (".local/bin/agy", "bin/agy"),
}
"""Where a client's real executable is found when its name on ``PATH`` is not one: under the home, and
under the directory a container has the operator's installs mounted at, in that order per pattern pair.
Claude Code's launcher is a link to an absolute path that does not exist inside a container, and Codex's
is a Node script in an image that has no Node; both ship a self-contained binary beside it."""


def _version_key(path: Path) -> tuple[tuple[int, ...], str]:
    numbers = tuple(int(part) for part in re.findall(r"\d+", "/".join(path.parts[-8:])))
    return numbers, str(path)


LOGIN_FOLDERS: dict[str, str] = {"claude": ".claude", "codex": ".codex", "agy": ".gemini/antigravity-cli"}
"""Where each client keeps its login, under the home; the compose stack mounts the operator's own there."""
WRAPPERS_DIR = Path("/run/daedalus-native")


def native_home(settings: Any) -> Path:
    """The home whose login folders the clients use: the mounted server home in a container, else ours."""
    named = str(getattr(settings, "daedalus_native_home", "") or "").strip()
    return Path(named) if named and Path(named).is_dir() else Path.home()


def as_login_owner(vendor: str, real: str, *, home: Path | None = None, wrappers: Path = WRAPPERS_DIR) -> str:
    """The command that runs ``real`` as the user who owns its login folder, when this process is root.

    The host runs as root in its container, and the login folders are the operator's own, mounted from
    the server's home. A client that refreshes its token writes a new file and renames it over the old;
    run as root, that file would come out root's and mode 600, and from then on the operator's own client
    on the server, the key proxy and anything else running as the operator could no longer read their
    login. So the client runs as the folder's owner, through a small script that drops to that user with
    the mounted home as its home. In a container that home is a folder Docker made for the mounts, as
    root; it is handed to the same user, because Claude Code keeps its ``.claude.json`` at the top of the
    home (pointing it elsewhere with ``CLAUDE_CONFIG_DIR`` would leave a stray copy in the operator's
    own ``~/.claude``).

    Anywhere else (not root, a folder that is root's, no folder) the client is run as it is.
    """
    home = home or Path.home()
    folder = home / LOGIN_FOLDERS[vendor]
    if os.name != "posix" or os.geteuid() != 0:
        return real
    try:
        owner = folder.stat()
    except OSError:
        return real
    if owner.st_uid == 0:
        return real
    # The client must reach its folder through the home, and Antigravity writes beside its own folder.
    with contextlib.suppress(OSError):
        if home != Path.home() and home.stat().st_uid == 0:
            os.chown(home, owner.st_uid, owner.st_gid)
        if vendor == "agy" and folder.parent.stat().st_uid == 0:
            os.chown(folder.parent, owner.st_uid, owner.st_gid)
    env = [f"HOME={home}"]
    if vendor == "codex":
        env.append(f"CODEX_HOME={folder}")
    script = (
        "#!/bin/sh\n"
        f"exec setpriv --reuid={owner.st_uid} --regid={owner.st_gid} --clear-groups "
        f"env {' '.join(shlex.quote(item) for item in env)} {shlex.quote(real)} \"$@\"\n"
    )
    wrappers.mkdir(parents=True, exist_ok=True)
    target = wrappers / vendor
    if not target.is_file() or target.read_text(encoding="utf-8") != script:
        temporary = target.with_suffix(".new")
        temporary.write_text(script, encoding="utf-8")
        temporary.chmod(0o755)
        temporary.replace(target)
    return str(target)


def executable(vendor: str, settings: Any) -> str | None:
    """The path of ``vendor``'s client on this machine, or ``None`` when it is not installed.

    The operator's own install, never one of Daedalus's: the client that runs is the one they signed in
    with and keep up to date. ``DAEDALUS_<VENDOR>_BIN`` names it outright.
    """
    named = str(getattr(settings, f"daedalus_{vendor}_bin", "") or "").strip()
    if named:
        return named if os.access(named, os.X_OK) else None
    found = shutil.which(BINARIES[vendor])
    if found:
        resolved = Path(found).resolve()
        # A Node script is only a client where there is a Node to run it.
        if resolved.is_file() and (resolved.suffix != ".js" or shutil.which("node")):
            return found
    home, mounted = Path.home(), Path(settings.daedalus_clients_dir)
    patterns = INSTALL_PATTERNS[vendor]
    candidates: list[Path] = []
    for index, pattern in enumerate(patterns):
        root = home if index % 2 == 0 else mounted
        candidates.extend(path for path in root.glob(pattern) if path.is_file() and os.access(path, os.X_OK))
    return str(max(candidates, key=_version_key)) if candidates else None


DIRECT_ROUTES = {"claude": "/claude", "codex": "/codex"}
"""The paths the key proxy serves a vendor's subscription on, which it refuses while the vendor is native."""


def direct_route_vendor(base_url: str) -> str:
    """The vendor whose direct route at the key proxy ``base_url`` is, "" for any other address."""
    if not is_keyproxy_url(base_url):
        return ""
    path = base_url[len(keyproxy_base()):].rstrip("/")
    return next((vendor for vendor, route in DIRECT_ROUTES.items() if path == route or path.startswith(route + "/")), "")


def _helper_references(raw: dict[str, Any], presets: set[str]) -> list[tuple[Any, str]]:
    """Every place outside the preset and provider tables and the default model that names one of
    ``presets``: a ``*_preset`` setting, or a fallback ``chain`` holding one."""
    found: list[tuple[Any, str]] = []

    def walk(node: Any, top: bool) -> None:
        if not isinstance(node, dict):
            return
        for key, value in node.items():
            if top and key in ("presets", "providers"):
                continue
            if isinstance(value, dict):
                walk(value, False)
            elif key.endswith("_preset") and value in presets:
                found.append((node, key))
            elif key == "chain" and isinstance(value, list) and any(item in presets for item in value):
                found.append((node, key))

    walk(raw, True)
    return found


def default_adapter(vendor: Vendor, settings: Any) -> NativeAdapter:
    """The real adapter for ``vendor``, around the operator's installed client."""
    path = executable(vendor, settings)
    if path is not None:
        path = as_login_owner(vendor, path, home=native_home(settings))
    if vendor == "claude":
        from daedalus.native.claude import (
            ClaudeAdapter,  # Lazy: pulls in the vendor's SDK, which only a Claude chat needs
        )

        return ClaudeAdapter(cli_path=path)
    if vendor == "codex":
        from daedalus.native.codex import CodexAdapter  # Lazy: only a Codex chat needs its protocol client

        return CodexAdapter(binary=path or BINARIES[vendor])
    from daedalus.native.acp import AcpAdapter  # Lazy: only an Antigravity chat needs the ACP client

    return AcpAdapter((path or BINARIES[vendor], "acp"))


@dataclass(frozen=True)
class NativeTarget:
    """What a chat's model choice means for a native run."""

    vendor: Vendor
    provider_id: str
    model: str
    effort: str | None


@dataclass
class NativeClient:
    """One chat's open client and what the run needs to remember about it between turns."""

    session_id: str
    target: NativeTarget
    cwd: str
    adapter: NativeAdapter
    host: NativeToolHost
    stream: AsyncIterator[NativeDelta]
    resume_id: str = ""
    context_digest: str = ""
    running: bool = False
    resumed: bool = False
    """Opened on a conversation the client was asked to take up again, rather than a new one."""
    turns: int = 0
    """The turns this client has ended without failing."""
    retired: bool = False
    """Closed as soon as its turn ends: the vendor was moved to the direct route under it."""
    last_used: float = field(default_factory=time.monotonic)


class NativeRuns:
    """Every chat's native client, and the parts of a run the session runner hands over to it."""

    def __init__(self, manager: Any, *, adapter_factory: Callable[[Vendor], NativeAdapter] | None = None) -> None:
        self.manager = manager
        self.adapter_factory = adapter_factory or (lambda vendor: default_adapter(vendor, manager.settings))
        self.held = HeldCalls()
        self.clients: dict[str, NativeClient] = {}
        self.tokens: dict[str, str] = {}
        """The secret each open client's tool relay proves itself with, by session; gone when the client is."""
        self.hosts: dict[str, NativeToolHost] = {}
        self.models: dict[str, list[dict[str, Any]]] = {}
        self.save_config: Callable[[Any], Awaitable[None]] | None = None
        """How a configuration is saved, set by the application that owns the file. Without one a
        native model the configuration does not hold cannot be taken up (:meth:`adopt`)."""
        """Each vendor's model list as its client last reported it, for the status page."""
        self.idle_seconds = IDLE_CLOSE_SECONDS
        self._reaper: asyncio.Task[None] | None = None

    # -- which chats are native ---------------------------------------------------------------------

    async def target(self, state: Any) -> NativeTarget | None:
        """The native run this chat's model choice asks for, or ``None`` for a chat the core runs."""
        manager = self.manager
        overrides = await manager._link_overrides(state, manager.task_overrides(state, await manager.live.load(state.session.id)))  # noqa: SLF001
        provider_id, model = manager._session_target(overrides)  # noqa: SLF001
        vendor = native_vendor(provider_id)
        provider = manager.config.providers.get(provider_id)
        if not vendor or provider is None or provider.kind != "native" or not model:
            return None
        preset = next((p for p in manager.config.presets.values() if p.provider == provider_id and p.model == model), None)
        thinking = overrides.get("thinking_enabled")
        if thinking is None:
            thinking = preset.thinking if preset is not None else True
        effort = str(overrides.get("reasoning_effort") or (preset.reasoning_effort if preset is not None else "") or "") or None
        return NativeTarget(vendor=vendor, provider_id=provider_id, model=model, effort=effort if thinking else None)  # type: ignore[arg-type]

    async def adopt(self, preset_id: str) -> bool:
        """Write the provider and the preset of a native model a chat was put on, if ``preset_id`` names one.

        The pickers offer the models a client reports, as ``native-<vendor>.<model>``, and a client
        reports more than any configuration lists. The first chat put on one is what makes it a
        preset, so that everything that reads a chat's model reads this one as it reads any other."""
        manager = self.manager
        provider_id, _, slug = preset_id.partition(".")
        vendor = native_vendor(provider_id)
        if not vendor or not slug or self.save_config is None:
            return False
        known = [(str(m["id"]), str(m.get("label") or m["id"])) for m in self.models.get(vendor, ())]
        known += [(model, label) for model, label, _window in NATIVE_MODEL_SEEDS[vendor]]
        # A model id is not always its own slug; one that is neither reported nor seeded is taken as written.
        model, label = next(((m, lab) for m, lab in known if preset_id_for(provider_id, m) == preset_id or m == slug), (slug, slug))
        raw = manager.config.model_dump(mode="json")
        raw.setdefault("providers", {}).setdefault(provider_id, native_provider_entry(vendor))
        raw.setdefault("presets", {})[preset_id] = native_preset_entry(provider_id, vendor, model, label)
        await self.save_config(type(manager.config).model_validate(raw))
        return preset_id in manager.config.presets

    async def take_over_direct_chats(self) -> dict[str, str]:
        """Move what still runs on a vendor's direct route at the key proxy onto its own client.

        With a vendor native, the proxy answers its direct route with a refusal, so a chat left on a
        ``claude.*`` or ``codex.*`` preset would fail on its next message. Each such chat is put on
        the native preset of the same model, written here if the configuration lacks it, and so is
        the default model. A helper (the action review, the memory synthesis, the vision model) cannot
        run on a client's agent loop at all, so one on a direct-route preset is moved to the default
        model, as long as that is an ordinary one, and a chat's own vision choice is cleared to the
        default. Run at every start: once nothing is left on a direct route it changes nothing, and
        a vendor the operator put back on the direct route is left alone. Returns the presets moved.
        """
        manager = self.manager
        config = manager.config
        modes = await self.modes()
        providers = {vendor: provider_id for provider_id, vendor in NATIVE_PROVIDERS.items()}
        moved: dict[str, str] = {}
        for preset_id, preset in config.presets.items():
            provider = config.providers.get(preset.provider)
            vendor = direct_route_vendor(str(provider.base_url or "")) if provider is not None else ""
            if vendor and modes.get(vendor) == "native" and preset.model:
                moved[preset_id] = preset_id_for(providers[vendor], preset.model)
        if not moved:
            return {}
        marks = ",".join("?" * len(moved))
        chats = await manager.db.fetchall(f"SELECT session_id, preset FROM live_control WHERE preset IN ({marks})", tuple(moved))
        raw = config.model_dump(mode="json")
        default = str(raw.get("model", {}).get("preset") or "")
        helpers = _helper_references(raw, set(moved))
        if not chats and default not in moved and not helpers:
            return {}
        used = {str(row["preset"]) for row in chats} | ({default} if default in moved else set())
        for old in sorted(used):
            new, vendor = moved[old], NATIVE_PROVIDERS[moved[old].partition(".")[0]]
            raw.setdefault("providers", {}).setdefault(new.partition(".")[0], native_provider_entry(vendor))
            if new not in raw.setdefault("presets", {}):
                model = config.presets[old].model
                label = next((lab for m, lab, _window in NATIVE_MODEL_SEEDS[vendor] if m == model), config.presets[old].label or model)
                raw["presets"][new] = native_preset_entry(new.partition(".")[0], vendor, model, label)
        if default in moved:
            raw["model"]["preset"] = moved[default]
        fallback = raw["model"]["preset"]
        for container, key in helpers:
            if isinstance(container[key], list):
                container[key] = [item for item in container[key] if item not in moved]
            elif fallback not in moved.values():
                container[key] = fallback
        if self.save_config is None:
            return {}
        await self.save_config(type(config).model_validate(raw))
        for row in chats:
            await manager.db.execute("UPDATE live_control SET preset = ? WHERE session_id = ?", (moved[str(row["preset"])], str(row["session_id"])))
        await manager.db.execute(f"UPDATE live_control SET vision_preset = NULL WHERE vision_preset IN ({marks})", tuple(moved))
        logger.info("moved %d chats and %d helper settings off the direct routes onto the native clients", len(chats), len(helpers))
        return {old: moved[old] for old in used}

    # -- the operator's choice per vendor -----------------------------------------------------------

    async def mode(self, vendor: str) -> str:
        row = await self.manager.db.fetchone("SELECT mode FROM native_modes WHERE vendor = ?", (vendor,))
        return str(row["mode"]) if row is not None else "native"

    async def modes(self) -> dict[str, str]:
        rows = await self.manager.db.fetchall("SELECT vendor, mode FROM native_modes")
        chosen = {str(row["vendor"]): str(row["mode"]) for row in rows}
        return {vendor: chosen.get(vendor, "native") for vendor in VENDORS}

    async def set_mode(self, vendor: str, mode: str, *, acknowledged: bool) -> list[str]:
        """Record the choice; switching to the direct route ends the vendor's native sessions. Returns
        the sessions whose client was closed."""
        now = datetime.now(UTC).isoformat()
        await self.manager.db.execute(
            "INSERT INTO native_modes(vendor, mode, acknowledged_at, updated_at) VALUES (?, ?, ?, ?)"
            " ON CONFLICT(vendor) DO UPDATE SET mode = excluded.mode, acknowledged_at = excluded.acknowledged_at, updated_at = excluded.updated_at",
            (vendor, mode, now if acknowledged and mode == "direct" else None, now),
        )
        if mode != "direct":
            return []
        closed: list[str] = []
        for session_id, client in list(self.clients.items()):
            if client.target.vendor != vendor:
                continue
            if client.running:
                # Its turn is stopped the way Stop stops it, so what it said is kept; the run closes it.
                client.retired = True
                await self.cancel(session_id)
            else:
                await self._drop(client)
            closed.append(session_id)
        return closed

    # -- the client's place on disk -----------------------------------------------------------------

    async def _row(self, session_id: str) -> dict[str, Any] | None:
        row = await self.manager.db.fetchone("SELECT * FROM native_sessions WHERE session_id = ?", (session_id,))
        return dict(row) if row is not None else None

    async def _save(self, client: NativeClient, **changes: Any) -> None:
        """Write the chat's row whole: every start, every session id the client reports, every turn's end."""
        now = datetime.now(UTC).isoformat()
        values = {
            "vendor": client.target.vendor, "provider_session_id": client.resume_id, "cwd": client.cwd, "model": client.target.model,
            "effort": client.target.effort or "", "context_digest": client.context_digest,
        }
        columns = {**values, **changes}
        names = ", ".join(columns)
        marks = ", ".join("?" for _ in columns)
        updates = ", ".join(f"{name} = excluded.{name}" for name in columns)
        await self.manager.db.execute(
            f"INSERT INTO native_sessions(session_id, {names}, created_at, updated_at) VALUES (?, {marks}, ?, ?)"
            f" ON CONFLICT(session_id) DO UPDATE SET {updates}, updated_at = excluded.updated_at",
            (client.session_id, *columns.values(), now, now),
        )

    async def forget(self, session_id: str) -> None:
        """The chat's history no longer matches what its client remembers (a revert, a clear, a turn run
        by the core): close the client and drop its session id, so the next turn opens a new one with
        Daedalus's summary of what is left."""
        client = self.clients.get(session_id)
        if client is not None and not client.running:
            await self._drop(client)
        await self.manager.db.execute("UPDATE native_sessions SET provider_session_id = '', last_run_id = '' WHERE session_id = ?", (session_id,))

    # -- one run ------------------------------------------------------------------------------------

    async def drive(self, state: Any, run_id: str, message: Message | None, target: NativeTarget) -> str:
        """Run one turn through the chat's client; how it ended: ``completed``, ``cancelled`` or ``failed``."""
        manager = self.manager
        session_id = state.session.id
        mapper = EventMapper(
            run_id, target.model,
            stamp={"provider": target.provider_id, "model": target.model, "configured": f"{target.provider_id}:{target.model}"},
        )
        if await self.mode(target.vendor) != "native":
            await self._emit(state, mapper, Failed(
                f"{target.vendor} is set to the direct route, so its own client is not used; choose a model of the direct provider, "
                "or switch the vendor back to its client in Settings",
            ))
            return mapper.status
        client: NativeClient | None = None
        try:
            if message is not None:
                # The working history a later core run would read holds the operator's message too.
                await manager.persist_native(state, [message])
            client, preface = await self._client(state, run_id, target, message)
            mapper.rich = client.host.claim
            client.running = True
            client.host.begin_run()
            blocks = await self._blocks(state, client, message, preface)
            # From here the client has this turn, whether or not it lives to end it: the next start
            # reads ``last_run_id`` to tell whether the client saw every turn of the chat.
            await self._save(client, open_run_id=run_id, last_run_id=run_id)
            await client.adapter.prompt(blocks)
            while not mapper.status:
                try:
                    delta = await anext(client.stream)
                except StopAsyncIteration:
                    delta = Failed("the client closed before the turn ended")
                await self._keep(state, client, run_id, delta)
                await self._emit(state, mapper, delta)
        except asyncio.CancelledError:
            # The run is being ended under the client: a stop it did not confirm, or the process going
            # down. What it said so far is kept, and the client is closed rather than left mid-turn.
            for event in mapper.interrupted():
                await manager._dispatch_event(state, event)  # noqa: SLF001
            await self._written(state, mapper)
            if client is not None:
                await self._drop(client, keep_open_run=manager.shutting_down)
            raise
        except Exception as exc:  # noqa: BLE001 — said to the operator as the run's own failure
            logger.exception("native run %s of session %s failed", run_id, session_id)
            if not mapper.status:
                await self._emit(state, mapper, Failed(f"{type(exc).__name__}: {exc}"))
        finally:
            self.held.release(session_id)
            if state.pending is not None and state.pending.run_id == run_id:
                # A question still on its card when the turn ended has nobody left to read the answer.
                await manager.retire_native_question(state, state.pending.tool_call_id)
            if client is not None:
                client.running = False
                client.last_used = time.monotonic()
        if client is not None:
            failed = mapper.status == "failed"
            if failed or client.retired:
                # A client that said it cannot go on is not one to send the next message to: some
                # failures end the client and some only the turn, and nothing in a failure says which.
                # The conversation is kept either way, and the next turn takes it up in a new client.
                await self._drop(client)
            # Except a conversation that failed the moment it was taken up again, with nothing said and
            # no sign-in asked for: it is one the client no longer has, and resuming it would fail every
            # turn after this one. The next turn starts a new one from the chat's own history.
            lost = failed and client.resumed and client.turns == 0 and not mapper.spoke and not mapper.login_hint
            if not failed:
                client.turns += 1
            if client.resume_id and not lost:
                await self._save(client, open_run_id="", last_run_id=run_id)
            else:
                await manager.db.execute("UPDATE native_sessions SET open_run_id = '', provider_session_id = '' WHERE session_id = ?", (session_id,))
        await self._close_idle()
        return mapper.status

    async def _emit(self, state: Any, mapper: EventMapper, delta: NativeDelta) -> None:
        for event in mapper.feed(delta):
            await self.manager._dispatch_event(state, event)  # noqa: SLF001 — the run's events go out the way the core's do
        await self._written(state, mapper)

    async def _written(self, state: Any, mapper: EventMapper) -> None:
        """Write the steps that have ended: a turn of many steps is on disk step by step, as the core's is."""
        fresh = mapper.take_messages()
        if fresh:
            await self.manager.persist_native(state, fresh)

    async def _keep(self, state: Any, client: NativeClient, run_id: str, delta: NativeDelta) -> None:
        """What a delta leaves behind besides what is drawn: the client's session id, usage, quota."""
        if isinstance(delta, ProviderSession):
            if delta.resume_id and delta.resume_id != client.resume_id:
                client.resume_id = delta.resume_id
                await self._save(client)
        elif isinstance(delta, Usage):
            await self._record_usage(state, client, run_id, delta)
        elif isinstance(delta, RateLimits):
            try:
                await quota.record(self.manager.db, client.target.vendor, rate_limit_windows(delta.raw), source="cli")
            except Exception:  # noqa: BLE001 — a reading of the plan's windows is not what a turn fails on
                logger.warning("could not keep %s's rate limits", client.target.vendor, exc_info=True)

    async def _record_usage(self, state: Any, client: NativeClient, run_id: str, usage: Usage) -> None:
        # The client reports fresh input and cached input apart; the usage table counts both as input
        # and names the cached share beside it, as every other provider's rows do.
        if not (usage.input_tokens or usage.output_tokens or usage.cache_read_tokens or usage.cache_write_tokens):
            # A client that reports how full its context is and no counts (Antigravity) has said nothing
            # this table holds, and a row of zeros would read as a turn that cost nothing.
            return
        normalized = {
            "input_tokens": usage.input_tokens + usage.cache_read_tokens + usage.cache_write_tokens,
            "output_tokens": usage.output_tokens,
            "cache_read_tokens": usage.cache_read_tokens,
        }
        try:
            await self.manager.usage.record(UsageRecord(
                provider_id=client.target.provider_id, model=client.target.model, purpose="native", raw=dict(usage.raw),
                normalized=normalized,
                # Zero and not unknown: the plan is paid for, and an unknown price would read as unmetered spend.
                cost_usd=0.0, duration_ms=0, run_id=run_id, session_id=state.session.id,
                effort=client.target.effort or "",
            ))
        except Exception:  # noqa: BLE001 — the turn goes on; a count that was not kept is a line missing from a table
            logger.warning("could not record usage of native run %s", run_id, exc_info=True)

    # -- opening a client -----------------------------------------------------------------------

    async def _client(self, state: Any, run_id: str, target: NativeTarget, message: Message | None) -> tuple[NativeClient, str]:
        """The chat's client for this turn, and what a new client session must be told of the past."""
        manager = self.manager
        session_id = state.session.id
        cwd = str(manager.work_dir(state))
        row = await self._row(session_id)
        previous = await manager.db.fetchone(
            "SELECT id FROM runs WHERE session_id = ? AND id != ? ORDER BY created_at DESC, rowid DESC LIMIT 1", (session_id, run_id),
        )
        # The client's own memory of the chat is good only while every turn since went through it,
        # in the same folder: a turn the core ran, or a revert, is something it never saw.
        in_step = (
            row is not None and row["vendor"] == target.vendor and row["cwd"] == cwd and bool(row["provider_session_id"])
            and (previous is None or row["last_run_id"] == previous["id"])
        )
        client = self.clients.get(session_id)
        if client is not None and (client.target.vendor != target.vendor or client.cwd != cwd or not in_step):
            await self._drop(client)
            client = None
        if client is not None:
            if (client.target.model, client.target.effort) != (target.model, target.effort):
                # Within one vendor the model and the effort change in place: the conversation goes on.
                await client.adapter.set_model(target.model, target.effort)
                client.target = target
                await self._save(client)
            return client, ""
        resume_id = str(row["provider_session_id"]) if in_step and row is not None else ""
        preface = "" if resume_id else await self._history_preface(state, message)
        host = NativeToolHost(manager, state, target.vendor, self.held)
        token = secrets.token_urlsafe(32)
        settings = manager.settings
        address = "127.0.0.1" if settings.api_host in ("", "0.0.0.0", "::") else settings.api_host  # noqa: S104 — read, not bound
        start = NativeStart(
            session_id=session_id, vendor=target.vendor, model=target.model, effort=target.effort, cwd=Path(cwd),
            system_append=self.system_append(), tools=host.specs(), resume_id=resume_id or None,
            # What a client's tool relay needs to reach this host, for every vendor: a client that will not
            # take the tools in its own way is given them through the relay instead. Never a login.
            env={
                "DAEDALUS_NATIVE_URL": f"http://{address}:{settings.api_port}",
                "DAEDALUS_NATIVE_TOKEN": token,
                "DAEDALUS_NATIVE_SESSION": session_id,
            },
        )
        adapter = self.adapter_factory(target.vendor)
        self.tokens[session_id] = token
        self.hosts[session_id] = host
        try:
            await adapter.start(start, host)
        except BaseException:
            self.tokens.pop(session_id, None)
            self.hosts.pop(session_id, None)
            raise
        client = NativeClient(
            session_id=session_id, target=target, cwd=cwd, adapter=adapter, host=host, stream=adapter.events().__aiter__(),
            resume_id=resume_id, context_digest=str(row["context_digest"]) if resume_id and row is not None else "",
            resumed=bool(resume_id),
        )
        self.clients[session_id] = client
        self._note_models(target.vendor, adapter)
        self._watch_idle()
        return client, preface

    def system_append(self) -> str:
        """Who the client is working for and how, added to its own prompt and never in place of it."""
        config = self.manager.config
        rules = prompts.rules_section(config.prompt.rules) if config.prompt.rules.strip() else NATIVE_RULES
        sections = [prompts.PERSONA, rules, prompts.language_section(config.answer_language), NATIVE_NOTE]
        return "\n".join(section.strip() for section in sections if section.strip()) + "\n"

    async def _history_preface(self, state: Any, message: Message | None) -> str:
        """Daedalus's summary of the chat so far, for a client session that starts in the middle of it."""
        manager = self.manager
        own = manager.sessions.transcript_key(message) if message is not None else ""
        history = [m for m in await manager.sessions.list_messages(state.session.id, TENANT, limit=10_000) if manager.sessions.transcript_key(m) != own]
        if not any(m.role is MessageRole.assistant for m in history):
            return ""
        try:
            summary = await manager.summarise_with_fallback(state, history)
        except Exception:  # noqa: BLE001 — a chat whose only models are native has nobody to summarise it; its end is quoted instead
            logger.info("no model could summarise session %s for its new client session; quoting its end", state.session.id)
            summary = history_tail(history)
        return f"{HISTORY_OPEN}\nThis conversation began before this client session. What happened so far:\n{summary.strip()}\n{HISTORY_CLOSE}"

    async def _blocks(self, state: Any, client: NativeClient, message: Message | None, preface: str) -> list[PromptBlock]:
        """The operator's message as the client takes it: words, then each attachment by its path."""
        manager = self.manager
        text = next((block.text for block in message.content_blocks if isinstance(block, TextBlock)), "") if message is not None else ""
        said = prompts.without_turn_context(text)
        parts = [preface] if preface else []
        context = turn_context_body(text)
        digest = context_digest(context)
        if digest != client.context_digest:
            # Only when it changed: the client keeps the last one in its own context, and repeating
            # the board and the notes on every message spends the plan on words it already has. One
            # that has come down to the clock alone is remembered and not sent: it says nothing.
            if context_lines(context):
                parts.append(f"{CONTEXT_OPEN}\n{context}\n{CONTEXT_CLOSE}")
            client.context_digest = digest
        parts.append(said if said.strip() or message is not None else "Continue.")
        blocks = [PromptBlock(kind="text", text="\n\n".join(part for part in parts if part))]
        if message is None:
            return blocks
        inbox = manager.inbox_of(state)
        for entry in attached_files.of(message.metadata, said):
            stored = str(entry.get("file") or "")
            if not stored:
                continue
            mime = str(entry.get("mime") or "")
            blocks.append(PromptBlock(kind="image" if mime.startswith("image/") else "file", path=inbox / stored, mime=mime, name=str(entry.get("name") or stored)))
        for index, ref in enumerate(message.metadata.get(IMAGE_REFS_METADATA_KEY) or ()):
            # A picture sent in the chat is kept as a blob; a client takes pictures by path.
            blob, mime = str(ref.get("blob_ref") or ""), str(ref.get("mime_type") or "image/png")
            if not blob:
                continue
            try:
                data = await manager.blobs.get(TENANT, blob)
                inbox.mkdir(parents=True, exist_ok=True)
                path = inbox / f"picture-{blob[:16]}.{mime.rsplit('/', 1)[-1].replace('jpeg', 'jpg')}"
                if not path.exists():
                    path.write_bytes(data)
            except Exception:  # noqa: BLE001 — the words still go; the picture is named as missing rather than the turn lost
                logger.warning("picture %d of a message to session %s could not be handed to its client", index, state.session.id, exc_info=True)
                continue
            blocks.append(PromptBlock(kind="image", path=path, mime=mime, name=path.name))
        return blocks

    def _note_models(self, vendor: str, adapter: NativeAdapter) -> None:
        """Keep the model list an adapter offers, when it has one to offer (an optional ``models``)."""
        reported = getattr(adapter, "models", None)
        listed = reported.get("availableModels") if isinstance(reported, dict) else reported
        models: list[dict[str, Any]] = []
        for item in listed or ():
            if isinstance(item, dict) and (model_id := item.get("id") or item.get("modelId")):
                models.append({"id": str(model_id), "label": str(item.get("label") or item.get("name") or model_id), "efforts": [str(e) for e in item.get("efforts") or ()]})
        if models:
            self.models[vendor] = models

    # -- stop, steer, model -----------------------------------------------------------------------

    def active(self, session_id: str) -> NativeClient | None:
        client = self.clients.get(session_id)
        return client if client is not None and client.running else None

    async def cancel(self, session_id: str) -> bool:
        """Stop the chat's turn: tell the client, end every wait on a card, and end the run under it
        if the client does not say it stopped."""
        client = self.active(session_id)
        if client is None:
            return False
        self.held.release(session_id)
        try:
            await client.adapter.cancel()
        except Exception:  # noqa: BLE001 — the watchdog below ends the run all the same
            logger.warning("the client of session %s did not take the stop", session_id, exc_info=True)
        state = self.manager.live_state(session_id)
        task = getattr(state, "task", None)

        async def watchdog() -> None:
            await asyncio.sleep(CANCEL_GRACE_SECONDS)
            if client.running and task is not None and not task.done():
                logger.warning("the client of session %s did not confirm the stop; ending its run", session_id)
                task.cancel()

        self.manager._spawn_background(watchdog(), f"native-stop:{session_id}")  # noqa: SLF001
        return True

    async def steer(self, session_id: str, text: str, *, interrupt: bool) -> bool:
        """Hand the running turn a message the operator sent meanwhile; ``False`` when no turn is running.

        The core reads its queue between steps. A client has no such step to wait for: it is told now,
        and whether that breaks into what it is doing is ``interrupt``, the operator's choice.
        """
        client = self.active(session_id)
        if client is None:
            return False
        await client.adapter.steer([PromptBlock(kind="text", text=text)], interrupt=interrupt)
        return True

    async def set_model(self, state: Any) -> None:
        """The chat's model choice changed. A running turn on the same vendor takes it at once; anything
        else is read when the next turn starts."""
        client = self.active(state.session.id)
        target = await self.target(state)
        if client is None or target is None or target.vendor != client.target.vendor:
            return
        if (client.target.model, client.target.effort) != (target.model, target.effort):
            await client.adapter.set_model(target.model, target.effort)
            client.target = target
            await self._save(client)

    # -- closing --------------------------------------------------------------------------------

    async def _drop(self, client: NativeClient, *, keep_open_run: bool = False) -> None:
        if self.clients.get(client.session_id) is client:
            del self.clients[client.session_id]
            self.tokens.pop(client.session_id, None)
            self.hosts.pop(client.session_id, None)
        self.held.release(client.session_id)
        try:
            await asyncio.wait_for(client.adapter.close(), CANCEL_GRACE_SECONDS)
        except Exception:  # noqa: BLE001 — a client that will not close is its adapter's to kill; nothing here waits on it
            logger.warning("the client of session %s did not close cleanly", client.session_id, exc_info=True)
        if not keep_open_run:
            await self.manager.db.execute("UPDATE native_sessions SET open_run_id = '' WHERE session_id = ?", (client.session_id,))

    async def close(self, session_id: str) -> None:
        """Close the chat's client if it is not in a turn; its session id stays for the next start."""
        client = self.clients.get(session_id)
        if client is not None and not client.running:
            await self._drop(client)

    async def discard(self, session_id: str) -> None:
        """The chat is being deleted: its client goes whatever it is doing."""
        client = self.clients.get(session_id)
        if client is not None:
            await self._drop(client)

    async def close_all(self) -> None:
        """The process is going down: every client closes, and a turn still open keeps its mark for the next start."""
        if self._reaper is not None:
            self._reaper.cancel()
            self._reaper = None
        for client in list(self.clients.values()):
            await self._drop(client, keep_open_run=client.running)

    async def _close_idle(self) -> None:
        now = time.monotonic()
        idle = sorted((client for client in self.clients.values() if not client.running), key=lambda client: client.last_used)
        expired = [client for client in idle if now - client.last_used >= self.idle_seconds]
        surplus = [client for client in idle if client not in expired][: max(0, len(idle) - len(expired) - MAX_IDLE_CLIENTS)]
        for client in [*expired, *surplus]:
            logger.info("closing the idle %s client of session %s", client.target.vendor, client.session_id)
            await self._drop(client)

    def _watch_idle(self) -> None:
        if self._reaper is not None and not self._reaper.done():
            return

        async def reap() -> None:
            while self.clients:
                await asyncio.sleep(min(60.0, max(1.0, self.idle_seconds / 4)))
                await self._close_idle()

        self._reaper = asyncio.create_task(reap(), name="native-idle")

    # -- after a restart ----------------------------------------------------------------------------

    async def settle_unfinished(self) -> set[str]:
        """Close every native turn the last process died in, with a line in its chat; the sessions it did that for.

        A core run is resumed from its snapshot. A client's turn cannot be: the process that was
        answering is gone with whatever it had not said yet. What it did say is in the transcript, the
        client's own session id is kept, and the operator's next message goes on from there.
        """
        manager = self.manager
        rows = await manager.db.fetchall("SELECT session_id, open_run_id, vendor FROM native_sessions WHERE open_run_id != ''")
        settled: set[str] = set()
        for row in rows:
            session_id, run_id = str(row["session_id"]), str(row["open_run_id"])
            try:
                await manager.settle_native_restart(session_id, run_id, str(row["vendor"]))
            except Exception:  # noqa: BLE001 — one chat's leftover must not keep the others from being settled
                logger.exception("could not settle the unfinished native turn of session %s", session_id)
            await manager.db.execute("UPDATE native_sessions SET open_run_id = '' WHERE session_id = ?", (session_id,))
            settled.add(session_id)
        return settled


RESTART_NOTE = "⚠️ Daedalus restarted while {client} was answering, so that turn was cut short. What it had said is above; send a message to go on."
CLIENT_NAMES = {"claude": "Claude Code", "codex": "Codex", "agy": "Antigravity"}


def turn_context_body(text: str) -> str:
    """The lines of the turn context the host put at the end of ``text``, without its tags; "" when there is none."""
    match = prompts.TURN_CONTEXT_RE.search(text)
    if match is None:
        return ""
    body = match.group(0).strip()
    return body.removeprefix(prompts.TURN_CONTEXT_OPEN).removesuffix(prompts.TURN_CONTEXT_CLOSE).strip()


def context_lines(context: str) -> list[str]:
    """What a turn context says apart from its heading and the clock, which is different every time."""
    return [line for line in context.splitlines() if line.startswith("- ") and not line.startswith("- Date/time:") or line.startswith((" ", "\t"))] if context else []


def context_digest(context: str) -> str:
    """The identity of a turn context for "did it change": everything in it but the clock."""
    lines = [line for line in context.splitlines() if not line.startswith("- Date/time:")]
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()[:16] if context else ""


def history_tail(history: Sequence[Message], limit: int = HISTORY_TAIL_CHARS) -> str:
    """The end of a conversation, quoted: who said what, newest last, within ``limit`` characters."""
    lines: list[str] = []
    used = 0
    for message in reversed(history):
        if message.role not in (MessageRole.user, MessageRole.assistant):
            continue
        text = "\n".join(block.text for block in message.content_blocks if isinstance(block, TextBlock)).strip()
        text = prompts.without_turn_context(text)
        if not text:
            continue
        line = f"{'Operator' if message.role is MessageRole.user else 'Assistant'}: {text}"
        if used + len(line) > limit:
            lines.append(line[: max(0, limit - used)] + " […]")
            break
        lines.append(line)
        used += len(line)
    return "(no summary could be written; the end of the conversation, verbatim)\n" + "\n\n".join(reversed(lines))


def rate_limit_windows(raw: dict[str, Any]) -> list[dict[str, Any]]:
    """A client's rate-limit report as the quota table's windows: Codex's ``primary`` and ``secondary``."""
    names = {300: "5h", 10_080: "weekly", 43_200: "monthly"}
    windows: list[dict[str, Any]] = []
    for slot in ("primary", "secondary"):
        window = raw.get(slot)
        if not isinstance(window, dict):
            continue
        used = window.get("usedPercent", window.get("used_percent"))
        minutes = window.get("windowDurationMins", window.get("window_minutes"))
        if not isinstance(used, int | float) or isinstance(used, bool):
            continue
        entry: dict[str, Any] = {"name": names.get(int(minutes), f"{int(minutes)} min") if isinstance(minutes, int | float) and minutes else slot, "used_percent": float(used)}
        if isinstance(minutes, int | float) and minutes:
            entry["window_seconds"] = int(minutes) * 60
        resets = window.get("resetsAt", window.get("resets_at"))
        if resets:
            entry["resets_at"] = resets
        windows.append(entry)
    return windows


__all__ = [
    "CLIENT_NAMES",
    "NATIVE_PROVIDERS",
    "RESTART_NOTE",
    "NativeClient",
    "NativeRuns",
    "NativeTarget",
    "context_digest",
    "default_adapter",
    "executable",
    "history_tail",
    "rate_limit_windows",
    "turn_context_body",
]
