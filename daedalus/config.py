"""Configuration: immutable environment settings and the mutable runtime config.

Two layers, deliberately separate:

* :class:`Settings` — secrets and machine facts, read once from the environment
  (``.env`` in development, container env in production). Never edited by the agent.
* :class:`RuntimeConfig` — everything the owner may change while the bot runs
  (model, thinking, spend thresholds, approval mode, ...). Stored as ``config.toml``
  on the state volume and edited through the bot commands and the Mini App.
"""

from __future__ import annotations

import logging
import os
import re
import sys
import tempfile
import tomllib
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import tomli_w
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from daedalus.model_capabilities import known_image_input
from daedalus.slugs import is_page_slug

logger = logging.getLogger(__name__)

_REPO_ROOT = Path(__file__).resolve().parents[1]


def inherited_environment(names: Iterable[str]) -> dict[str, str]:
    """The named variables of this process's environment that are set, to hand on to a child
    process (an MCP server) that would otherwise not see them. Read here, the one place the
    environment is read, rather than by the caller."""
    return {name: os.environ[name] for name in names if name in os.environ}


def native_mode() -> bool:
    """Whether this process is the agent running on the operator's own machine rather than in a
    container. The launcher sets ``DAEDALUS_NATIVE`` when it starts the supervisor natively.

    It is read from the environment and not from the configuration: the difference it makes is what
    the paths and the defaults are, and those are decided before a configuration file is read.
    """
    return os.environ.get("DAEDALUS_NATIVE", "").strip().lower() in ("1", "true", "yes", "on")


def package_cache_root() -> Path:
    """The folder of the package caches every operator command shares (:mod:`daedalus.tools.package_cache`).

    ``DAEDALUS_PACKAGE_CACHE`` when set; in a container ``/srv/cache``, a volume of its own; natively this
    platform's cache folder. Read from the environment for the reason :func:`native_mode` is: a command's
    environment is built where no configuration is at hand.
    """
    if configured := os.environ.get("DAEDALUS_PACKAGE_CACHE", "").strip():
        return Path(configured)
    if not native_mode():
        return Path("/srv/cache")
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Caches"
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return base / "daedalus-packages"


def installed_browsers() -> str:
    """The read-only folder of Playwright browsers this installation came with (``PLAYWRIGHT_BROWSERS_PATH``), or empty."""
    return os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "").strip()


def native_sandbox_default() -> str:
    """Whether Exec is confined by default on this installation.

    Natively on Linux, where bubblewrap is installed **and can actually create a namespace**, it is.
    Outside Docker bubblewrap needs no added capability and no relaxed seccomp profile, and there is
    no container around the agent to be the boundary in its place, so the one wall that is available
    is up by default.

    The presence of the binary is not the question, and asking it that way made a fresh installation
    dead on arrival: Ubuntu 24.04 and Debian 13 forbid unprivileged user namespaces by default and
    pull ``bwrap`` in with flatpak, Steam and half the desktops, and the sandbox fails closed — so
    every Exec was refused on a machine that had never been asked about a sandbox at all. So the
    default is decided by a real probe, run once and cached for the life of the process, and a
    machine that cannot sandbox starts with the sandbox off and the policy rules, which is what
    macOS, Windows and a container get too.
    """
    if not (native_mode() and sys.platform.startswith("linux")):
        return "off"
    from daedalus.tools.shell import bwrap_status  # Lazy: the tools package imports this module

    return "workspace" if bwrap_status() == "ok" else "off"


def env_path(name: str) -> Path | None:
    """A path the launcher put in the environment, or ``None`` where it did not."""
    raw = os.environ.get(name, "").strip()
    return Path(raw) if raw else None


CONTAINER_KEYPROXY_BASE = "http://keyproxy:3200"
"""Where the key proxy answers inside a compose project: a service name on a private network."""

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "0.0.0.0"}
"""Addresses that mean "this machine", where a key proxy is indistinguishable from anything else."""


def keyproxy_configured() -> bool:
    """Whether this process was told where its key proxy is, rather than assuming the container's."""
    return bool(os.environ.get("KEYPROXY_BASE_URL", "").strip())


def keyproxy_base() -> str:
    """Where the key proxy answers. In a container it is a service name on a private network; on a
    machine it is a port on the loopback interface, and the launcher says which."""
    return os.environ.get("KEYPROXY_BASE_URL", "").strip().rstrip("/") or CONTAINER_KEYPROXY_BASE


def is_keyproxy_url(url: str) -> bool:
    """Whether a base URL is an address on this installation's key proxy — and nothing else.

    The bot sends the proxy its own API token, so this decides where a credential goes and is
    written as such: an address is the proxy's when it is under the one base this process was
    given, and the word ``keyproxy`` appearing anywhere in a URL means nothing at all. Testing for
    the word sent the token to whatever host an operator typed into *Add a model* — and, before
    that, made every native install look as if it held its own keys, because a loopback address
    says nothing about what is behind it and the proxy was never asked.
    """
    if not url:
        return False
    base = keyproxy_base()
    return url == base or url.startswith(base + "/")


def keyproxy_unresolved(url: str) -> bool:
    """Whether this may be the key proxy at an address this process was never told about.

    A native installation reaches the proxy on a loopback port that the launcher passes in the
    environment. A bot started without it — a unit file, a bare ``python -m daedalus``, a shell
    that did not come from the launcher — cannot tell a proxy port from any other local server, and
    the honest answer about such an endpoint is that nobody knows. It is not asked for keys and it
    is not called ready; the doctor says why.
    """
    if not url or is_keyproxy_url(url) or keyproxy_configured():
        return False
    host = urlsplit(url).hostname or ""
    return host in LOOPBACK_HOSTS or host == "keyproxy"


def keyproxy_upstream(url: str) -> str:
    """The upstream name a key-proxy base URL addresses (``…:3200/deepseek`` → ``deepseek``), or ""."""
    if not is_keyproxy_url(url):
        return ""
    tail = url[len(keyproxy_base()) :].strip("/")
    return tail.split("/", 1)[0] if tail else ""


LOGIN_UPSTREAMS = ("codex", "grok", "claude")
"""The key proxy's routes behind a CLI login. Plans in fact, though the provider's billing may read ``metered``."""


def login_route(base_url: str) -> bool:
    """Whether ``base_url`` is a CLI login behind the key proxy: a plan, not a price nobody knows."""
    return keyproxy_upstream(base_url) in LOGIN_UPSTREAMS


def _runtime_paths() -> list[str]:
    """The directories this installation is made of, as the environment has them.

    The container's are fixed, so a constant could name them. A native installation's are wherever
    the operator dropped the launcher, and a constant naming ``/srv`` there would protect nothing
    while looking exactly as if it did.
    """
    named = [
        os.environ.get("STATE_DIR", "/srv/state"),
        os.environ.get("BOT_REPO_DIR", "/srv/daedalus"),
    ]
    if runtime_dir := os.environ.get("DAEDALUS_RUNTIME", "").strip():
        named.append(runtime_dir)
    if local_dir := os.environ.get("DAEDALUS_LOCAL", "").strip():
        named.append(local_dir)
    return [str(Path(path)) for path in named if path.strip()]


SYSTEM_NEVER_WRITABLE = ("/etc/ssl", "/usr/local", "/var/lib", "/opt/launcher", "/opt/agent-python", "/opt/dependency-recipe", "/run/daedalus", "/run/daedalus-rebuild")
"""Directories of the machine or the image that a sandbox is never opened onto, whichever mode this is."""


def sandbox_never_writable() -> frozenset[str]:
    """Directories the sandbox may never be told to write, for this installation.

    The agent's own state, its checkouts and the runtime it runs out of, plus the system paths above.
    Computed rather than written down, because in native mode the first three move with the
    installation and a fixed list would name directories that are not there.
    """
    return frozenset(SYSTEM_NEVER_WRITABLE) | frozenset(_runtime_paths())

ReasoningEffort = Literal["low", "medium", "high", "xhigh", "max"]
REASONING_EFFORTS: tuple[ReasoningEffort, ...] = ("low", "medium", "high", "xhigh", "max")
"""Efforts a preset or a session may ask for; with thinking off, the six levels the app offers. A model
that lacks one is sent the nearest it has (:mod:`daedalus.providers.effort`)."""
TaskEffort = Literal["", "none", "low", "medium", "high", "xhigh", "max"]
TASK_EFFORTS: tuple[TaskEffort, ...] = ("", "none", *REASONING_EFFORTS)
"""How hard a task that names a model preset has its model think: empty for the task's default, ``none``
for no thinking, or one of the reasoning efforts. What the default is depends on the task, and
:mod:`daedalus.host.task_effort` is the one place that says: a one-shot helper call does not think, a
task that runs a whole agent run keeps the preset's own thinking and effort."""
ApprovalMode = Literal["manual", "auto"]
ScheduleTopicMode = Literal["per_task", "per_run"]
TelegramMode = Literal["topics", "private"]

ProviderKind = Literal["deepseek", "openrouter", "opencode", "vllm", "llamacpp", "openai_compat", "native"]
PROVIDER_KINDS: tuple[ProviderKind, ...] = ("deepseek", "openrouter", "opencode", "vllm", "llamacpp", "openai_compat", "native")
"""``opencode`` is the OpenCode Go / Zen gateway: OpenAI-compatible, wants a stable session id per conversation in
``x-opencode-session`` for routing and prompt caching, and passes DeepSeek's thinking fields through as they are.
``native`` is not an endpoint at all: a chat on it runs its turns through the vendor's own client
(:mod:`daedalus.native`), which signs in by itself, so no request and no login of it passes through here."""

NATIVE_PROVIDERS: dict[str, str] = {"native-claude": "claude", "native-codex": "codex", "native-agy": "agy"}
"""The provider ids whose chats run through a vendor's own client, and which client each one is. Fixed
ids rather than a field of the provider: there is one client per vendor on a machine, and the key
proxy, the app and the status page all name a vendor by the same word."""


def native_vendor(provider_id: str | None) -> str:
    """The vendor whose own client runs ``provider_id``'s chats, "" for every ordinary endpoint."""
    return NATIVE_PROVIDERS.get(provider_id or "", "")
ProviderBilling = Literal["metered", "subscription"]
ContextWindowSource = Literal["manual", "provider", "catalog", "table", "error", "default"]


class Settings(BaseSettings):
    """Environment-only settings."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    @field_validator("owner_user_id", "api_port", "services_door_port", "guest_door_port", "remote_door_port", "remote_lan_port", mode="before")
    @classmethod
    def _blank_means_default(cls, value: object, info: Any) -> object:
        """``OWNER_USER_ID=`` in an env file is an unset value, not the number "".

        A setup that writes every key it knows (the desktop launcher, a copied env.example) leaves the
        Telegram ones blank on an installation without Telegram; the bot must start on that."""
        if isinstance(value, str) and not value.strip():
            return cls.model_fields[info.field_name].default
        return value

    @field_validator("boot_id", mode="before")
    @classmethod
    def _stripped(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value

    telegram_bot_token: str = ""
    bench_state_dir: Path | None = None
    """State directory the Harbor adapter uses (``BENCH_STATE_DIR``): its own config.toml and database, never the bot's."""
    atlas_tg_api_id: str = Field(default="", validation_alias=AliasChoices("DAEDALUS_TG_API_ID", "TELEGRAM_API_ID"))
    """The Telegram application Atlas reads the operator's account as (my.telegram.org); Telegram's usual
    variable names are accepted second, so an existing setup needs no renaming."""
    atlas_tg_api_hash: str = Field(default="", repr=False, validation_alias=AliasChoices("DAEDALUS_TG_API_HASH", "TELEGRAM_API_HASH"))
    telegram_api_base: str = "https://api.telegram.org"
    telegram_local_mode: bool = False
    """True when ``telegram_api_base`` points at a local Bot API server (``--local``)."""
    owner_user_id: int = 0

    deepseek_api_key: str = ""
    openrouter_api_key: str = ""
    vllm_base_url: str = ""
    vllm_api_key: str = ""
    github_token: str = ""
    github_daedalus_token: str = ""
    """A token for the agent's own GitHub organisation (repositories it creates for its work)."""
    daedalus_github_org: str = ""
    """That organisation's login; empty = the agent has no organisation of its own."""
    daedalus_clients_dir: Path = Path("/opt/native")
    """Where a container has the operator's own installs of the native clients mounted (``bin``, ``claude``,
    ``node``); looked in after ``PATH`` and the home (:func:`daedalus.native.runner.executable`)."""
    daedalus_native_home: str = ""
    """The home the native clients' login folders are mounted under in a container, at the path they have on
    the server (their own settings name files by absolute path); empty = this process's own home."""
    daedalus_claude_bin: str = ""
    daedalus_codex_bin: str = ""
    daedalus_agy_bin: str = ""
    """The executable of a native client, named outright, for an install none of the usual places hold."""
    telegram_api_hash: str = Field(default="", repr=False)
    """Only the local Bot API server needs it; the bot reads it so the redactor can mask it."""

    native: bool = Field(default_factory=native_mode)
    """True when the agent is a process on the operator's machine rather than a container. It changes
    what the defaults are — the paths, the address services are reached at, the sandbox — and what the
    doctor has to say about the checks that only mean something inside a container."""

    state_dir: Path = Path("/srv/state")
    workspaces_dir: Path = Path("/srv/workspaces")
    bot_repo_dir: Path = _REPO_ROOT
    supervisor_socket: Path = Path("/run/daedalus/supervisor.sock")
    supervisor_tcp: str = ""
    """``host:port`` the supervisor listens on where a unix socket will not do — Windows, and a socket
    path too long for the system (a deep folder on macOS); empty otherwise, and then the socket above
    is what is used. One or the other, never both."""
    boot_id: str = Field(default="", validation_alias="DAEDALUS_BOOT_ID")
    """The id the desktop launcher gives each start of the supervisor, which the bot inherits and
    echoes on /app: how the launcher tells this process's answer from one by a stack a crashed
    launcher left on the same port. Random per start, not a secret; empty elsewhere. Read from
    ``DAEDALUS_BOOT_ID`` only: without the alias the settings would also take a bare ``BOOT_ID``
    from whatever environment the process inherited."""
    runtime_dir: Path | None = Field(default_factory=lambda: env_path("DAEDALUS_RUNTIME"))
    """The portable runtime a native installation runs out of: the interpreter executing this process,
    the environment it imports from, and the binaries the tools call. ``None`` in a container, where
    the image carries all three and no directory of the installation's own has to be named."""
    local_dir: Path | None = Field(default_factory=lambda: env_path("DAEDALUS_LOCAL"))
    """The native installation's local state, outside the data folder beside the runtime: the logs,
    the terminal and browser daemons' endpoints and tokens, the browser profiles with their logins.
    Sealed like the runtime; ``None`` in a container."""
    secrets_override: Path | None = Field(default_factory=lambda: env_path("DAEDALUS_SECRETS"))
    """Where the launcher keeps the provider keys, when that is not the default place under the state
    directory. Natively they sit beside the checkouts instead, so that no project root and no mount
    can reach them; the launcher says where, because the launcher is what wrote the file."""
    launcher_path: Path | None = Field(default_factory=lambda: env_path("DAEDALUS_LAUNCHER"))
    """The launcher's own executable, natively. It starts this process, restarts it and can replace
    it, which is the whole reason the agent is not allowed to touch it."""
    env_file_path: Path | None = Field(default_factory=lambda: env_path("DAEDALUS_ENV_FILE"))
    """The environment file the launcher owns, natively. It holds the Telegram bot token and the API
    hash — full control of one of the two front doors — and is therefore the installation's, not the
    agent's. ``None`` in a container, where the file is interpolated into a compose project the agent
    cannot reach anyway."""

    remote_ssh_identity_file: Path | None = Field(default=None, validation_alias="DAEDALUS_REMOTE_SSH_IDENTITY_FILE")
    """Operator-provided client key for explicitly paired remote hosts; absent disables SSH probes and transfers."""

    rebuild_trigger_dir: Path = Path("/run/daedalus-rebuild")
    """Shared with the rebuilder sidecar — the only container that can reach Docker. It is a rebuild
    channel only while something is on the other end of it, which the sidecar says by keeping a
    heartbeat in this directory fresh."""

    chrome_path: str = ""
    """The headless Chromium the browser skills drive (``CHROME_PATH``). Set by the image tag that
    carries one and empty in the one that does not; outside a container it names a browser already
    installed, or stays empty and the skills say the tools are not there."""
    playwright_browsers_path: str = ""
    """Where Playwright keeps its browsers (``PLAYWRIGHT_BROWSERS_PATH``); empty = its own default,
    which is a cache directory under the home folder."""

    api_host: str = "127.0.0.1"
    api_port: int = 8765
    api_trusted_proxies: str = ""
    """The peers allowed to say who the client is through ``X-Forwarded-For`` and ``X-Forwarded-Proto``:
    addresses or networks, comma separated. Empty trusts nobody, and every client is the peer that
    connected. That is the safe mistake: behind a proxy everyone shares one failed-attempt bucket,
    where trusting the wrong peer would let a visitor name any address they like. uvicorn's own
    default trusts loopback, which is also where a tunnel's client connects from."""
    services_port_range: str = "8100-8119"
    """Ports a session's services may listen on; the compose file publishes the same range from the container."""
    host_services_port_range: str = "8140-8159"
    """Ports a service started on the host (by a session working in a host folder, through the host
    terminal daemon) listens on. Not ``services_port_range``: in a container installation the Docker
    host holds every port of that range for the container it publishes, so none of them is free there."""
    services_public_host: str = Field(default_factory=lambda: "localhost" if native_mode() else "")
    """The address the operator reaches those ports at (the docker host on the LAN); empty = shown as <host>.
    Natively there is no host but this one: a service the agent starts listens on the loopback interface
    of the operator's own machine. ``localhost`` and not the ``127.0.0.1`` the app opens on, because
    cookies ignore ports: on the same name, opening a service sends it the operator's session cookie."""
    services_door_port: int = 8766
    """The port of the listener that serves shared services and nothing else, on the same interface as
    the API; 0 turns it off. ``daedalus.extensions.api_services_door`` says why it exists."""
    services_public_url: str = ""
    """The address that listener is reached at when it is not this host's own port: the name a reverse
    proxy gives it, or later a tunnel. Must be another origin than ``miniapp_public_url``."""
    guest_door_port: int = 8764
    """The port of the guest door (``deploy/guestd``), a process of its own. Only addresses are built
    from it here: this process never connects to it, it talks to the door over ``guest_run_dir``."""
    guest_public_url: str = ""
    """The address the guest door is reached at: the name a reverse proxy gives it, or later a tunnel.
    Must be another origin than ``miniapp_public_url``."""
    remote_door_port: int = 8767
    """Natively, the loopback port of the remote door: the one thing the tunnel's app front reaches, and the
    way to the whole app from the operator's phone while remote access is on. 0 turns it off; a server has
    an address of its own and never opens it (``daedalus.extensions.api_remote_access``)."""
    remote_lan_port: int = 8763
    """Natively, the https port of the remote door on the home network, on every interface, open only while
    its switch is on. 0 turns it off. The launcher plans it with the installation's other ports and moves it
    when another program holds it; 8770, its first default, was the launcher's own page."""
    guest_run_dir: Path | None = None
    """The guest door's run directory, with its control socket. ``None`` when no door was set up."""
    guest_token_dir: Path | None = None
    """Where this process writes the token that opens that socket, a directory the door can only read.
    The door's own directory is the door's to fill, so nothing in it is ever opened from here."""
    guest_door_uid: int = 1002
    """The user the door runs as. The socket is held to it: a path in a directory the door writes can be
    made to point at any other daemon's socket here."""
    guest_door_wall: str = ""
    """What the launcher got the door to run inside, natively: ``namespaces``, ``seatbelt``, ``seatbelt-hygiene``, or nothing at all."""
    guest_listen: str = "unix"
    """How the door's sockets are reached: ``tcp`` natively where unix sockets cannot be had."""
    agent_talk_private_addresses: bool = False
    """Whether AgentTalk may dial plain http and addresses that are not on the public internet. Off, because the
    address comes from a link, and a link that names this machine's own ports is how a stranger reaches them."""
    guest_model_upstreams: str = ""
    """The key proxy's upstreams a stand-in may use, comma separated, as ``KEYPROXY_GUEST_UPSTREAMS`` tells the proxy."""
    miniapp_public_url: str = ""

    terminals_container_dir: Path | None = None
    """The run directory of the terminal daemon of the ``container`` environment (a volume this
    container shares with the terminals service): its endpoint, its token and its socket. Unset = no
    container terminals on this installation."""
    terminals_host_dir: Path | None = None
    """The same for the ``host`` environment: the operator's own machine, reached through a directory
    bind-mounted from it, or natively a directory the launcher gives the daemon. An empty directory
    reads as "not installed"."""
    terminals_port_range: str = "8120-8139"
    """Ports a server started in a container terminal is published on; the compose file publishes the
    same range from the terminals service. The agent's own services use ``services_port_range``."""
    browser_container_dir: Path | None = None
    """The run directory of the browser daemon of the ``container`` environment (a volume this
    container shares with the ``browser`` compose service): its endpoint, its token and its socket.
    Unset = no container browser; an empty directory = the service is not running."""
    browser_host_dir: Path | None = None
    """The same for the ``host`` environment: natively, a directory the launcher gives the browser
    daemon it starts beside the agent."""
    browser_user_dir: Path | None = None
    """The same for the ``user`` environment: the daemon that launches no browser and drives the
    operator's own Chrome through the Daedalus extension. Natively the launcher starts it beside the
    ``host`` one; on a server it is the ``browser-user`` compose service, whose run directory is
    mounted here. Unset = no "Your Chrome" on this installation."""
    computer_host_dir: Path | None = None
    """The run directory of the desktop daemon (``deskd``) the launcher starts in a native installation:
    its endpoint, the host's token and its socket. Unset or empty = no computer use. The operator's own
    token, the one that grants control, is never here: the launcher keeps it in its own state."""

    @property
    def supervisor_address(self) -> str:
        """Where the supervisor is asked for a restart, a rebuild or a rollback: a unix socket path,
        or ``tcp://host:port`` where the platform has no unix sockets."""
        if tcp := self.supervisor_tcp.strip():
            return f"tcp://{tcp}"
        return str(self.supervisor_socket)

    @property
    def sandbox_never_writable(self) -> frozenset[str]:
        """This installation's own directories, which a sandbox is never opened onto."""
        return frozenset(SYSTEM_NEVER_WRITABLE) | {str(self.state_dir), str(self.bot_repo_dir)}

    @property
    def config_path(self) -> Path:
        return self.state_dir / "config.toml"

    @property
    def db_path(self) -> Path:
        return self.state_dir / "daedalus.sqlite"

    @property
    def blobs_dir(self) -> Path:
        return self.state_dir / "blobs"

    @property
    def checkpoints_dir(self) -> Path:
        """The workspaces' snapshot stores, one per workspace. Inside the sealed state directory on
        purpose: a store in the workspace was a git directory the agent could plant hooks in."""
        return self.state_dir / "checkpoints"

    @property
    def snapshots_dir(self) -> Path:
        return self.state_dir / "snapshots"

    @property
    def secrets_dir(self) -> Path:
        return self.secrets_override or self.state_dir / "secrets"

    @property
    def atlas_dir(self) -> Path:
        return self.state_dir / "atlas"

    @property
    def worktrees_dir(self) -> Path:
        """Where self-development cuts its worktrees: beside the state directory, never inside it.

        A worktree is the agent's work — it edits, tests and commits there, and the session that
        opened it writes to it under the sandbox. The state directory is the installation, sealed
        whole so that the database, the journal, ``config.toml`` and the sign-in link cannot be read
        or written by the agent at all. Putting the work inside the sealed tree makes the two
        statements contradict each other, and the seal is the one that wins: every read, write and
        command in the worktree is refused. So the worktrees sit next to the state directory rather
        than in it, which is also where the workspaces and the checkouts already are.
        """
        return self.state_dir.parent / "worktrees"

    @property
    def supervisor_token_path(self) -> Path:
        """The shared secret the restart channel is opened with, where that channel is a loopback port
        rather than a socket file. A file with an owner is what a port does not have."""
        return self.state_dir / "supervisor.token"

    @property
    def sealed_paths(self) -> tuple[Path, ...]:
        """What the agent may neither read nor write: the parts of the installation that are the
        installation rather than its work.

        The provider keys, the whole state directory, the launcher's own executable, the file it
        keeps the Telegram credentials in, and the runtime the process is executing out of. In a
        container none of this needs saying — the keys are in another container, the state is a
        volume the policy already refuses to write, and there is no launcher binary to protect. On
        the operator's machine the agent runs as the operator, and a file mode protects nothing from
        a process that owns it.

        The state directory is sealed whole rather than by naming the files inside it. Enumerating
        them sealed the database and left beside it the rollback journal that holds the same rows,
        ``config.toml``, the session files and the one-shot link that signs the operator in — the
        installation itself, none of which is the agent's work.
        """
        paths = [self.secrets_dir, self.state_dir]
        if self.runtime_dir is not None:
            paths.append(self.runtime_dir)
        if self.local_dir is not None:
            paths.append(self.local_dir)
        if self.launcher_path is not None:
            paths.append(self.launcher_path)
        if self.env_file_path is not None:
            paths.append(self.env_file_path)
        # The launcher's handover file. It carries the token that authorises start, stop, update,
        # apply and the runtime extras — the whole installation — and it sits beside the state
        # directory rather than inside it, so sealing the state directory does not cover it. The app
        # reads it to ask the launcher for a component; the agent asks the app. Sealed in a container too,
        # where no launcher runs: one planted there would be believed by whatever asks for a launcher.
        paths.append(self.state_dir.parent / "launcher.json")
        if self.native:
            # What the launcher keeps to put the data back after an update: the verified backups and
            # the upgrade's own folder inside the data folder, and beside it the control folder of the
            # fenced switch, whose kept copies are whole copies of the data folder — the provider keys,
            # the state directory and launcher.json among them. Sealing the live files and leaving
            # their copies readable one folder over would seal nothing.
            data = self.state_dir.parent
            paths.extend((data / "backups", data / "upgrade", data.parent / ".daedalus-update"))
            # A copy a switch left beside the data folder (.<data>-slot-<op>) is a whole copy too. One
            # exists only while a switch runs — the agent is stopped then — or after a crash, when
            # nothing starts until `update resolve` has filed it under the control folder above; the
            # ones present at a start are named, and that is every one the agent could ever meet.
            paths.extend(sorted(data.parent.glob(f".{data.name}-slot-*")))
        paths.extend(self.sealed_everywhere)
        return tuple(paths)

    @property
    def sealed_everywhere(self) -> tuple[Path, ...]:
        """The part of the sealed set a command may not name even inside a container.

        The terminal daemons' and the browser daemons' run directories. A terminal daemon's token
        opens a shell — on the host environment, a shell on the operator's own machine, outside every
        wall the agent's container is. A browser daemon's token drives browsers holding the logins
        made in them, with none of the policy's confirmations, and reads what any of them shows. The
        desktop daemon's token sees the operator's screens and, inside a lease, moves their mouse. So
        unlike the rest of the sealed set, a container is no boundary for them: the directories are
        mounted into this container precisely so the app can reach the daemons. The guest door's token
        admits strangers and revokes links: an agent holding it could wave its own guest through.
        In a container, also the folders the native clients keep their logins in
        (:data:`daedalus.tools.shell.CLIENT_LOGIN_FOLDERS`).
        """
        dirs = (self.terminals_container_dir, self.terminals_host_dir, self.browser_container_dir, self.browser_host_dir, self.browser_user_dir, self.computer_host_dir, self.guest_run_dir, self.guest_token_dir)
        from daedalus.tools.shell import CLIENT_LOGIN_FOLDERS  # Lazy: the tools package imports this module

        # In a container the native clients' login folders are mounted for the clients alone, and a
        # command that names one is after a token or the operator's own history with that client.
        homes = {Path.home(), *([Path(self.daedalus_native_home)] if self.daedalus_native_home else [])}
        logins = () if self.native else tuple(folder for home in sorted(homes) for name in CLIENT_LOGIN_FOLDERS if (folder := home / name).is_dir())
        return (*(p for p in dirs if p is not None), *logins)

    @property
    def skills_dir(self) -> Path:
        return self.bot_repo_dir / "skills"


NO_MODEL_MESSAGE = "No model is configured yet. Add one in the app: Settings \u2192 Models \u2192 Add a model."
"""What every entry point says when the preset table is empty. A fresh install ships no model:
which one to run is the operator's first decision, not a guess made for them."""


class NoModelConfigured(RuntimeError):
    """Raised where a model is needed and none is configured. A RuntimeError, so the callers that
    already turn a "this run cannot start" into a message (the API's 409, the chat reply) need
    nothing new."""

    def __init__(self, message: str = NO_MODEL_MESSAGE) -> None:
        super().__init__(message)


class ModelConfig(BaseModel):
    """Which model preset runs by default, and whether another may stand in when it fails."""

    preset: str = ""
    """Empty until the operator adds one; the first preset in the table stands in for it."""
    chain: list[str] = Field(default_factory=list)
    """Fallback preset ids, retained even while automatic fallback is off."""
    auto_fallback: bool = False
    """Only an explicit opt-in may move a running session to another model after a failure."""
    fallback_to_session: bool = True
    """When an auxiliary model (the summary model, the vision model) is not set or refuses, do its
    work with the session's own model and warn, rather than fail. On by default: a summary or a look
    at a picture made by the session's model is worth more than an error the operator must chase."""


CLAUDE_MODEL_RE = re.compile(r"^(?:anthropic/)?claude-(?:opus|sonnet|haiku|fable|mythos)-\d+(?:-\d+)?(?:-\d{8})?$")
"""An Anthropic model id as Anthropic spells it. A gateway's own variant (``claude-opus-5-5-medium``) is another
backend with limits of its own and does not match."""

CLAUDE_OUTPUT_LIMITS = (("claude-haiku-4-5", 64_000), ("claude-", 128_000))
"""The most one reply may be, as Anthropic documents it per family; the first prefix that matches wins."""

STREAMING_OUTPUT_DEFAULT = 64_000
"""What a preset of a model with a documented limit asks for: streamed calls have no timeout to stay under,
and a cap below what a file takes cuts the call that writes it. The documented maximum is not asked for by
default, since thinking spends the same budget and a runaway reply bills to the cap."""

OLD_OUTPUT_DEFAULT = 32_000
"""What every preset got before the defaults followed the model; the one number the migration rewrites."""


def default_output_tokens(model: str) -> int | None:
    """The reply cap a preset of ``model`` gets when none was set, or ``None`` when the host does not know the
    model's limit. Only limits the provider documents are used; for any other model the generic default stays,
    which is the provider's to refuse or lower, and is never a guess at a maximum."""
    if not CLAUDE_MODEL_RE.match(model):
        return None
    bare = model.removeprefix("anthropic/")
    limit = next(limit for prefix, limit in CLAUDE_OUTPUT_LIMITS if bare.startswith(prefix))
    return min(STREAMING_OUTPUT_DEFAULT, limit)


class ModelPresetConfig(BaseModel):
    """A named model: a client (provider endpoint), a model id and everything about how it is run.

    Presets are the unit the operator picks, as the global default and per session; provider
    entries only describe endpoints (URL, key, timeout, prices).
    """

    provider: str = ""
    model: str = ""
    label: str = ""
    """Display label; empty shows ``provider/model``."""
    thinking: bool = True
    reasoning_effort: ReasoningEffort = "medium"
    images: bool = False
    """The model accepts images (needed for ImageView and for photos sent in chat)."""
    favourite: bool = False
    """Starred by the operator: the model picker's first tab lists these. A mark on the preset and nothing
    more, so a model removed takes its star with it."""
    free_only: bool = False
    """A free-catalog preset must stop on failure instead of entering the paid fallback chain."""
    context_window: int = Field(default=128_000, ge=8_000, le=4_000_000)
    """Tokens of history a run may hold before compaction; set below the model's real window to keep runs cheap."""
    context_window_source: ContextWindowSource = "default"
    """Where ``context_window`` came from. ``manual`` is the operator's number and nothing replaces it.
    Every other value belongs to the resolver (:mod:`daedalus.providers.context_window`), which rewrites
    the window when it learns better: ``provider`` (the endpoint's own model listing), ``catalog``
    (models.dev), ``table`` (the bundled table of model families), ``error`` (the limit a refusal
    stated) and ``default`` (nothing known yet; the number is the starting guess)."""
    max_output_tokens: int = Field(default=OLD_OUTPUT_DEFAULT, ge=1_024, le=1_000_000)
    """Cap on one reply (``max_tokens``); thinking tokens count against it. Unset, it follows the model
    (:func:`default_output_tokens`)."""
    on_demand_tool_groups: bool | None = None
    """Whether the tool groups set to load on demand are held back for runs on this model. ``False`` gives
    every such group its tools up front ("when it fits"), except where a session chose on demand for a
    group itself; ``None`` takes the model's known behaviour (:func:`on_demand_tool_groups_for`). Some
    models load a held-back group when a task needs it; others never look, and do the job with a shell,
    git or another server's tools instead, which costs more than the definitions saved."""
    openrouter_providers: list[str] = Field(default_factory=list)
    """OpenRouter's endpoint slugs (``deepinfra/fp8``) this model is limited to; empty leaves the routing to
    OpenRouter. One choice per endpoint and model, like the price it decides: the adapter sees only those two, so
    the API writes it to every preset of the pair. See :mod:`daedalus.providers.openrouter_routes`."""
    openrouter_providers_gone: list[str] = Field(default_factory=list)
    """Which of those the listing no longer offers, for the model's settings to say. Written by the daily check
    and after a refusal; the choice itself stays, because a provider that comes back should be used again."""
    account: str = ""
    """The subscription account this model's calls go out on (an id from Settings → Subscription accounts), "" for the
    upstream's default account. Like the OpenRouter route it is one choice per endpoint and model, written to
    every preset of the pair; an id that no longer exists is the default again (``SubscriptionAccounts.chain``)."""

    def display(self, preset_id: str = "") -> str:
        if self.label:
            return self.label
        return f"{self.provider}/{self.model}" if self.provider else preset_id

    @model_validator(mode="after")
    def _output_for_the_model(self) -> ModelPresetConfig:
        if "max_output_tokens" not in self.model_fields_set and (known := default_output_tokens(self.model)) is not None:
            self.max_output_tokens = known
        return self


class ProviderConfig(BaseModel):
    """One configured provider endpoint (all OpenAI-compatible)."""

    kind: ProviderKind = "openai_compat"
    name: str = ""
    """Optional display name for this endpoint; empty shows its configuration id."""
    base_url: str = ""
    api_key: str = ""
    """Optional key for this endpoint, stored in ``config.toml`` on the state volume
    (masked in the Mini App, never echoed back). Empty means "no key" for self-hosted
    endpoints and "use the environment key" for the built-in kinds (deepseek, openrouter, vllm)."""
    timeout_seconds: float = 600.0
    first_byte_timeout_seconds: float | None = Field(default=None, ge=0, le=600)
    """How long a streamed request may get no byte back at all — no headers and no line of the body, a
    keepalive comment included — before it is abandoned and sent again unchanged, so the prompt cache
    still holds. ``None`` takes :func:`first_byte_timeout_for`; 0 never abandons. Keep it under the core's
    90 s idle baseline, or the core cuts a request that asked for no thinking before this ever fires."""
    first_byte_retries: int = Field(default=1, ge=0, le=3)
    """How many times a request that got no byte back is sent again before the silence is a timeout the run's
    fallback chain answers. One: a stuck request is usually alone, and a second silent one says the endpoint is
    sick, which a sibling provider answers better than a third wait."""
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    """Sampling temperature sent with every request to this endpoint; ``None`` leaves the core's default. Pin it for benchmarks."""
    max_advertised_tools: int | None = Field(default=None, ge=0)
    """The most tools this endpoint accepts in one request; ``None`` takes the known limit of the model
    (:func:`max_advertised_tools_for`), 0 means no limit. Past it the core holds tool groups back behind
    ToolSearch, MCP servers first, rather than send a request the endpoint refuses."""
    pricing: dict[str, dict[str, Any]] = Field(default_factory=dict)
    """Per-model USD per 1M tokens overriding the built-in table (``daedalus.providers.pricing``):
    ``{"model": {"input", "output", "cache_hit"[, "cache_write", "*_off_peak", "peak_utc", "peak_weekdays_only"]}}``.
    A model with no price anywhere is recorded with an unknown cost."""
    reasoning_replay: Literal["never", "when_present", "required"] | None = None
    """Whether an assistant turn's reasoning text (``reasoning_content``) goes back to this endpoint on later
    requests: ``never`` for a server that refuses a field it does not know, ``when_present`` on the turns that
    have some, ``required`` on every turn while thinking is on (DeepSeek refuses a thinking request whose earlier
    turns lack it). ``None`` takes :func:`reasoning_replay_for`."""
    billing: ProviderBilling = "metered"
    """``subscription`` is a prepaid plan (OpenCode Go, Z.AI Coding Plan, MiniMax Token Plan, Kimi Code): its calls are recorded at $0, never count against a
    dollar cap, and the plan's own allowance is what limits them, read from the key proxy beside the other
    subscriptions. Any per-token price for it is ignored, so a list price cannot become a charge. ``metered``
    is everything billed per token, priced or not."""


FIRST_BYTE_TIMEOUT_SECONDS = 60.0
"""The default wait for a hosted endpoint's first byte, read off a week of the operator's own runs (8 to 15
October 2026). The time to first *visible* output — hidden thinking included — had a p99 of 52.6 s on Claude
Opus, 53.3 s on Sonnet, 30.4 s on GPT-6.1, 22.9 s on Grok 4.7, 12.3 s on GPT-6 and 11 s on DeepSeek; the
first *byte* comes sooner still, because the key proxy forwards every upstream event a thinking model sends as
a keepalive. Only one Grok request in 479 went past 60 s, at 103.7 s, and it is the stuck request this exists
for. Cold requests of 128k tokens answer in 8 to 13 s, so the margin is four to seven times a cold start."""


def first_byte_timeout_for(provider: ProviderConfig) -> float:
    """The first-byte watchdog for ``provider``: its own setting, else off for the operator's own hardware.

    A llama.cpp or vLLM server processes a long prompt before it streams anything, and on a home GPU that
    can take minutes that are no fault; sending it again would start the work over. The key proxy's
    ``local`` upstream is the same kind of machine behind an OpenAI-compatible name.
    """
    if provider.first_byte_timeout_seconds is not None:
        return provider.first_byte_timeout_seconds
    if provider.kind in ("llamacpp", "vllm") or keyproxy_upstream(provider.base_url) == "local":
        return 0.0
    return FIRST_BYTE_TIMEOUT_SECONDS


def reasoning_replay_for(provider: ProviderConfig) -> str:
    """The reasoning replay for ``provider``: its own setting, else ``required`` for the DeepSeek dialect
    (DeepSeek and OpenCode Go, which passes DeepSeek's fields through) and ``when_present`` for the rest, which
    is what every endpoint was sent before the setting existed."""
    if provider.reasoning_replay is not None:
        return provider.reasoning_replay
    return "required" if provider.kind in ("deepseek", "opencode") else "when_present"


KNOWN_TOOL_LIMITS: tuple[tuple[str, int], ...] = (("grok", 350), ("gemini", 128))
"""Models whose API refuses a request with more tools than this, by a word of the model id. Grok answers
"Maximum tools limit reached" above 350; Gemini accepts at most 128 function declarations. Reached through
any endpoint (a router, a key proxy), so it is the model that decides, not the provider's kind."""


def max_advertised_tools_for(provider: ProviderConfig | None, model: str) -> int:
    """The most tools one request to ``model`` on ``provider`` may carry, 0 for no limit."""
    if provider is not None and provider.max_advertised_tools is not None:
        return provider.max_advertised_tools
    lowered = model.lower()
    return min((limit for word, limit in KNOWN_TOOL_LIMITS if word in lowered), default=0)


ON_DEMAND_GROUPS_OFF: tuple[str, ...] = ("qwen",)
"""Models that do worse with tool groups held back until asked for, by a word of the model id, as
``KNOWN_TOOL_LIMITS`` names models by one. Given the choice, Qwen did the job the long way — git in a
shell for a pull request against itself, a list of subagents for "pause the loop", another server's
browser — often enough to lose more tasks than the saved definitions are worth, where with the tools in
front of it it used them. Grok and DeepSeek load the group and do as well either way, for half the input."""


def on_demand_tool_groups_for(preset: ModelPresetConfig | None, model: str) -> bool:
    """Whether runs on ``model`` hold the on-demand groups back: the preset's own choice, else the model's.

    ``preset`` is the one the run was configured from, and its choice counts only while it describes the
    model that runs — a provider and model picked by hand run with the default preset's settings, and that
    preset's switch is about another model.
    """
    if preset is not None and preset.on_demand_tool_groups is not None and preset.model == model:
        return preset.on_demand_tool_groups
    lowered = model.lower()
    return not any(word in lowered for word in ON_DEMAND_GROUPS_OFF)


class PromptConfig(BaseModel):
    """Operator-editable part of the system prompt."""

    rules: str = ""
    """Working rules appended after the persona; empty means the built-in default text."""


class VisionConfig(BaseModel):
    """Model used by the ImageView tool (cheap, fast, image-capable)."""

    preset: str = ""
    """A preset with ``images = true``; empty = the cheapest safe one that takes images
    (:mod:`daedalus.host.helper_models`)."""
    effort: TaskEffort = ""
    """How hard the vision model thinks: ``none`` or a reasoning effort. Empty is no thinking, as a short helper call wants."""
    max_output_tokens: int = Field(default=2000, ge=100, le=32_000)
    image_view: Literal["native", "describe"] = "native"
    """How ImageView shows a picture when the agent names no mode: ``native`` puts it in the session
    model's own context (when that model takes images; otherwise it is described anyway), ``describe``
    has the vision model above answer in words."""
    keep_images: int = Field(default=4, ge=1, le=16)
    """How many of the newest pictures tools returned (ImageView, a document's pages, screenshots) still
    ride in each request; older ones leave it in batches and are named in their result's text instead.
    Each costs the model 1,500 to 4,800 tokens on every request it rides in. DocView shows at most this
    many pages in one call, so a call's pages all reach the model at least once. The computer tools'
    screenshots are tool pictures too and share this number, since the core keeps one retention for every
    tool picture: the core's own default kept three screenshots, this keeps four, one more picture on each
    request of a computer-use run."""


class SearxngSearchConfig(BaseModel):
    """A self-hosted SearXNG instance (``deploy/searxng``), reached over the private network."""

    url: str = "http://searxng:8080"
    engines: str = ""
    """Comma-separated engine names sent with every query; empty = the instance's own defaults
    (``deploy/searxng/settings.yml`` already narrows them to the engines that answer)."""
    categories: str = "general"
    safesearch: int = Field(default=0, ge=0, le=2)


class DuckDuckGoSearchConfig(BaseModel):
    """DuckDuckGo's HTML page, scraped directly; the fallback that needs nothing installed."""

    url: str = "https://html.duckduckgo.com/html/"
    region: str = "wt-wt"


class SerperSearchConfig(BaseModel):
    """Google results through serper.dev; the key lives in the key proxy (``KEYPROXY_KEY_SERPER``)."""

    base_url: str = Field(default_factory=lambda: keyproxy_base() + "/serper")
    gl: str = ""
    """Country code for Google (``ru``, ``us``); empty = Google's default."""
    hl: str = ""
    """Interface language when the query names none."""


class KeenableSearchConfig(BaseModel):
    base_url: str = Field(default_factory=lambda: keyproxy_base() + "/keenable")
    snippet_max_length: int = Field(default=600, ge=180, le=10_000)


class TavilySearchConfig(BaseModel):
    base_url: str = Field(default_factory=lambda: keyproxy_base() + "/tavily")
    depth: Literal["basic", "advanced", "fast", "ultra-fast"] = "basic"


class ExaSearchConfig(BaseModel):
    base_url: str = Field(default_factory=lambda: keyproxy_base() + "/exa")
    type: Literal["auto", "instant", "fast", "deep"] = "auto"


class PerplexitySearchConfig(BaseModel):
    base_url: str = Field(default_factory=lambda: keyproxy_base() + "/perplexity")


class WebSearchConfig(BaseModel):
    """Which search backend answers ``WebSearch`` and what to try when it fails.

    Every backend maps onto the same tool contract, so switching here changes nothing the
    model sees. Keyed backends point at the key proxy and stay unavailable until the key
    is in ``keyproxy.env``.

    The default is the one that needs nothing installed. SearXNG answers better, but it is a
    download and a process of its own, so it is a choice an operator makes (``--profile search``,
    or the SearXNG card in Settings → Components) rather than the price of having a search tool at
    all; where it runs, it is the first fallback, and an install from the card makes it the backend.
    """

    backend: str = "duckduckgo"
    fallback: list[str] = Field(default_factory=lambda: ["searxng"])
    """Tried in order when the backend errors or returns nothing."""
    results: int = Field(default=8, ge=1, le=30)
    timeout_seconds: float = Field(default=30.0, ge=1, le=600)
    searxng: SearxngSearchConfig = Field(default_factory=SearxngSearchConfig)
    duckduckgo: DuckDuckGoSearchConfig = Field(default_factory=DuckDuckGoSearchConfig)
    serper: SerperSearchConfig = Field(default_factory=SerperSearchConfig)
    keenable: KeenableSearchConfig = Field(default_factory=KeenableSearchConfig)
    tavily: TavilySearchConfig = Field(default_factory=TavilySearchConfig)
    exa: ExaSearchConfig = Field(default_factory=ExaSearchConfig)
    perplexity: PerplexitySearchConfig = Field(default_factory=PerplexitySearchConfig)


class WebToolsConfig(BaseModel):
    """WebFetch / WebSearch behaviour."""

    fetch_timeout_seconds: float = Field(default=60.0, ge=1, le=600)
    proxy: str = ""
    """HTTP(S)/SOCKS proxy URL for WebFetch and the directly scraped search backends, e.g. ``socks5://127.0.0.1:1080``; empty = direct."""
    user_agent: str = "Mozilla/5.0 (compatible; Daedalus/0.1; +https://github.com/anchor-inference/daedalus)"
    """What a fetch says it is. A browser's string with no name or address of the client is what Wikimedia's
    policy refuses (HTTP 403): a Wikipedia link, among the commonest things saved, was never read. A client name,
    its version and the project's public address are what the policy asks for; nothing personal goes in it."""
    fetch_max_chars: int = Field(default=40_000, ge=1_000, le=500_000)
    download_max_bytes: int = Field(default=200 << 20, ge=1 << 20, le=2 << 30)
    """The largest file WebFetch saves with ``save_to``; a larger answer is cut off and nothing is kept."""
    search: WebSearchConfig = Field(default_factory=WebSearchConfig)


SANDBOX_NEVER_WRITABLE = frozenset({"/srv/state", "/srv/daedalus"}) | frozenset(SYSTEM_NEVER_WRITABLE)
"""The container's version of the list, kept as the name the rest of the code and the tests know.
The one the validator really asks is :func:`sandbox_never_writable`, which adds this installation's
own directories — in a container they are the same two."""


class ExecToolsConfig(BaseModel):
    """Exec / Read / Find output handling, and when a foreground command moves to the background (the
    call's own timeout is ``limits.tool_timeout_seconds``)."""

    max_output_chars: int = Field(default=60_000, ge=2_000, le=1_000_000)
    background_after_seconds: float = Field(default=120.0, ge=1.0)
    """How long a foreground Exec runs before the still-running command becomes a background job of
    the session, the same process carrying on, and the call returns with its output so far. Kept well
    under ``limits.tool_timeout_seconds``: that timeout cancels the call, and a command it reached used
    to be killed with it, so a long build started in the foreground had to run again from the start."""
    sandbox: Literal["off", "workspace"] = Field(default_factory=native_sandbox_default)
    """``workspace``: run Exec inside bubblewrap with the whole filesystem read-only except the session
    workspace and a private /tmp, in its own PID namespace. Needs ``bwrap`` in the image; falls back to
    an unsandboxed run with a warning when it is missing. It defaults to ``workspace`` on a native
    Linux installation, where nothing else stands between Exec and the operator's machine, and to
    ``off`` where a container does."""
    sandbox_extra_writable: list[str] = Field(default_factory=list)
    """Extra paths the sandbox may write (e.g. the bot repository worktrees for self-development)."""

    @field_validator("sandbox_extra_writable")
    @classmethod
    def _writable_paths_are_specific(cls, value: list[str]) -> list[str]:
        for raw in value:
            path = Path(raw)
            if not path.is_absolute():
                raise ValueError(f"sandbox_extra_writable entries must be absolute paths: {raw!r}")
            if len(path.parts) < 3 or str(path) in (SANDBOX_NEVER_WRITABLE | sandbox_never_writable()):
                raise ValueError(f"{raw!r} would open too much to the sandbox; name a specific directory")
        return value


class ResultToolsConfig(BaseModel):
    """What happens to a tool result once the agent has moved past it.

    ``[tools.exec] max_output_chars`` bounds what ONE call returns. It says
    nothing about the twenty results already in the transcript, which the
    request carries again on every turn — which is how a handful of large reads
    fills the window. These four bound that: past the fresh window, a long
    result is cut to its head in the request only, and the whole result stays
    in the stored history.
    """

    fresh_count: int = Field(default=6, ge=0, le=200)
    """How many of the newest tool results are always shown whole — the window in which the
    agent is still working from what it read."""
    stale_max_chars: int = Field(default=2_000, ge=200, le=100_000)
    """Head kept of an older result that is longer than this; shorter ones are never cut."""
    trim_batch_chars: int = Field(default=40_000, ge=0, le=5_000_000)
    """How much trimmable excess must build up before any trimming happens. Every trim moves the
    prompt prefix and costs a cache miss on the whole request, so it is done in batches."""
    trim_min_share: float = Field(default=0.25, ge=0.0, le=1.0)
    """The smallest share of the request a trim must save. The cache breakpoints sit on the system
    prompt and the last messages, and a hit is found only there or a few blocks short, so a trim
    further back loses the whole conversation: the provider writes it into its cache again at 1.25
    times the input price instead of reading it at 0.1. A trim measured on a 465,000-token request
    saved 42,000 characters of 1.6 million and was served only the system prompt from the cache —
    repaid after hundreds of calls, if ever. At 0.25 a trim pays back within about fifty; 0 leaves
    only the batch threshold."""
    trim_window_share: float = Field(default=0.075, ge=0.0, le=1.0)
    """The trimmable excess must also reach this share of the model's context window, counted at four
    characters a token: 294,000 characters on a 980k window, and no more than ``trim_batch_chars`` on
    128k. The share rule alone let a run that keeps reading long documents trim again each time the
    stale excess grew back to a quarter of a small view: a reviewer on a 980k window, never above 150k
    tokens, trimmed seven times in 68 calls and each time the provider wrote 40–60k tokens into its
    cache again. Replayed over 24 recent runs, this threshold cut the trims from 18 to 4 at the same
    weighted price, and that run to one; 0 leaves only the two rules above."""


class JobsToolsConfig(BaseModel):
    """What the background job watcher says about a job that is still running, ``[tools.jobs]``.

    The end of every job is reported regardless; these are the two reminders a running one can earn,
    each sent once. A job started as a service, and a JobWait wait, are spared both."""

    quiet_minutes: float = Field(default=15.0, ge=0, le=24 * 60)
    """A running job whose log has not grown for this long is reported as possibly stuck; 0 never."""
    max_hours: float = Field(default=6.0, ge=0, le=24 * 30)
    """A job running longer than this is reported as overdue; 0 never."""


class ToolGroupConfig(BaseModel):
    """The operator's choice for one group of host tools, ``[tools.groups.<name>]``."""

    model_config = ConfigDict(extra="forbid")
    load: Literal["eager", "auto", "lazy"]
    """``eager``: always in the tool list. ``auto``: in the list while the definitions fit the window,
    held back behind ToolSearch first when they do not. ``lazy``: only the group's catalogue line is
    in the prompt and the model loads it with ToolSearch when a task needs it."""


class ToolsConfig(BaseModel):
    web: WebToolsConfig = Field(default_factory=WebToolsConfig)
    exec: ExecToolsConfig = Field(default_factory=ExecToolsConfig)
    results: ResultToolsConfig = Field(default_factory=ResultToolsConfig)
    jobs: JobsToolsConfig = Field(default_factory=JobsToolsConfig)
    nested_rules: bool = True
    """Show the ``AGENTS.md`` (and ``CLAUDE.md``) of a folder below the workspace root at the head of the
    first file tool result in a run that reaches into it (``daedalus.host.nested_rules``). Off, only the
    root's files are read, at the start of each run."""
    groups: dict[str, ToolGroupConfig] = Field(default_factory=dict)
    """Only the groups the operator changed; the rest keep the default their declaration carries
    (``daedalus.tools.TOOL_GROUPS``), so a better default reaches every installation that never chose."""

    @field_validator("groups", mode="before")
    @classmethod
    def _known_groups(cls, value: Any) -> Any:
        """Drop the entries for groups this version does not have, with a warning.

        Refused, a group renamed or removed in an update failed the whole configuration: the
        installation could not load its settings at all over a choice about something that no longer
        exists. Dropped before the entry itself is read, so whatever it held cannot fail either."""
        if not isinstance(value, dict):
            return value
        from daedalus.tools import TOOL_GROUPS  # Lazy: config is a leaf the launcher reads without the core

        unknown = sorted(str(name) for name in value if name not in TOOL_GROUPS)
        if unknown:
            logger.warning("ignoring [tools.groups] for unknown tool group(s) %s; known: %s", ", ".join(unknown), ", ".join(sorted(TOOL_GROUPS)))
        return {name: entry for name, entry in value.items() if name in TOOL_GROUPS}


class McpOAuthConfig(BaseModel):
    """OAuth 2.1 (authorization code + PKCE) for remote MCP servers that require it.

    The flow is interactive: the owner opens an authorization URL (from Settings, or one the
    agent hands over), approves on the server's own page, and the server redirects back to
    ``redirect_uri`` — the app's own callback when a public address is set, which finishes the
    link by itself; otherwise a loopback address whose final URL is pasted back through
    ``McpOAuthFinish``. Tokens live on the state volume (0600), never in chat or tool arguments.
    """

    issuer: str = ""
    """The authorization server; empty = the one the MCP server names in its protected-resource
    metadata, else the origin of the server URL."""
    scopes: list[str] = Field(default_factory=list)
    """OAuth scopes requested, e.g. ``["board:read", "board:write"]``."""
    redirect_uri: str = ""
    """Where the server sends the owner back; empty = the app's callback, or the loopback address."""
    client_name: str = ""
    """Client name sent during dynamic client registration (default: ``"<server> MCP client"``)."""
    client_id: str = ""
    """A client registered by hand, for a server without dynamic registration; empty = register."""
    client_secret: str = ""
    """That client's secret, when the server issued one."""


McpApproval = Literal["auto", "ask", "allow", "deny"]


McpLocation = Literal["server", "host"]


class McpServerConfig(BaseModel):
    transport: Literal["stdio", "http"] = "stdio"
    command: str = ""
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    location: McpLocation = "server"
    """Where a stdio server's process runs. ``server`` is where Daedalus runs: its container in Docker,
    the machine itself natively. ``host`` is the operator's machine, reached through the host terminal
    daemon, for a server that needs what only the machine has (``adb`` and a paired phone, a CLI signed
    in there). Natively the two are the same place and ``host`` starts it here as ``server`` does."""
    url: str = ""
    headers: dict[str, str] = Field(default_factory=dict)
    description: str = ""
    timeout_seconds: float = 120.0
    oauth: McpOAuthConfig | None = None
    """When set, the HTTP transport authenticates with OAuth bearer tokens instead of static headers."""
    approval: McpApproval = "auto"
    """Whether a call to this server's tools is asked about first. ``auto`` reads each tool's own
    annotations (:func:`daedalus.mcp.manager.annotation_approval`): a tool that says it only reads
    runs, and one that may destroy or reach the outside world — or says nothing, which by the
    protocol means it may — is asked about. ``ask`` and ``allow`` decide every tool of the server, and
    ``deny`` refuses every call to it without asking: the server stays connected for the tools the
    operator allows one by one in ``tool_approval``."""
    tool_approval: dict[str, McpApproval] = Field(default_factory=dict)
    """The same, for one tool by its name on the server; it beats ``approval``, and ``auto`` here
    hands the tool back to the server's setting."""


class McpConfig(BaseModel):
    servers: dict[str, McpServerConfig] = Field(default_factory=dict)
    """Configured servers; every session starts with all of them switched off."""


class SelfChangeConfig(BaseModel):
    mode: Literal["auto", "off", "local", "server"] = "auto"
    """Whether this installation can change its own code, and how. ``server`` = worktree, pull
    request, approval, merge, rebuild; ``local`` = a checkout edited in place and applied by a
    restart; ``off`` = not at all. ``auto`` resolves it at startup from the prerequisites that are
    really present (see ``daedalus.host.capabilities``); an explicit value wins, and the doctor says
    so when what it needs is missing. A change takes effect on the next restart."""
    approval: ApprovalMode = "manual"
    auto_rebuild: bool = True
    rebuild_wait_minutes: int = Field(default=30, ge=1)
    """How long an automatic rebuild waits for the active runs to finish before restarting anyway."""
    """Trigger a rebuild automatically after a merge."""


class LimitsConfig(BaseModel):
    max_iterations: int = Field(default=0, ge=0)
    """Model calls in one run; 0 = no cap. The agent is not told how far to go: a run ends when the
    work is done, the operator stops it, or a spend, time or token cap below is reached. A default
    cap here once stopped real work part-way, which is why it is off unless the operator sets one."""
    tool_timeout_seconds: float = 900.0
    usd_per_day: float = Field(default=0.0, ge=0)
    """Cap on priced spend across the installation in one UTC day; 0 = none. Set in Settings → Budget
    like every other cap. It once lived in the supervisor's environment, where the operator could not
    change it from the app and a run stopped at a cap they believed they had raised."""
    usd_per_run: float = Field(default=5.0, ge=0)
    """Spend cap for one run; the run is stopped after the model call that crosses it. 0 = no cap.
    Calls without a known price (self-hosted models) cannot count towards it."""
    usd_total: float = Field(default=0.0, ge=0)
    """Cap on priced spend across every session and provider since ``total_since``; 0 = none."""
    usd_total_per_provider: dict[str, float] = Field(default_factory=dict)
    """The same kind of cap per provider id (e.g. ``{"deepseek": 20}``); 0 or absent = none."""
    total_since: str = ""
    """ISO timestamp the total counters start from (Settings → reset); empty = every recorded call."""
    max_run_minutes: int = Field(default=0, ge=0)
    """Wall-clock cap for one run; the run is stopped after the model call that crosses it. 0 = no cap."""
    max_run_tokens: int = Field(default=0, ge=0)
    """Cap on tokens (input + output, every call) for one run; a runaway loop stops here even on a free model. 0 = no cap."""


class BalanceConfig(BaseModel):
    enabled: bool = True
    poll_seconds: int = 60
    thresholds_usd: list[float] = Field(default_factory=lambda: [5.0, 2.0, 0.5])


class PolicyRuleConfig(BaseModel):
    """One operator rule: a regular expression over a tool's canonical text (a shell command, a URL, or the
    arguments as JSON) and what to do on a match. Rules can deny or ask; ``allow`` only lifts an ``ask``."""

    id: str = ""
    tool: str = "*"
    pattern: str = ""
    action: Literal["allow", "ask", "deny"] = "ask"
    note: str = ""


class PolicyConfig(BaseModel):
    """Tool policy beyond the built-in rules (see ``daedalus.host.policy``)."""

    rules: list[PolicyRuleConfig] = Field(default_factory=list)
    egress_allow: list[str] = Field(default_factory=list)
    """Hosts the agent may reach without asking (``example.com`` or ``*.example.com``). Empty = every host, logged."""


ACTION_CATEGORIES = ("message", "publish", "payment", "delete", "external_write", "self_change")
"""What an action does in the world, as the operator's rules name it (``daedalus/host/action_rules.py``
maps tool calls onto them): sending to people, making something public, paying, destroying,
writing to an outside service, changing the agent's own code or settings."""
ACTION_LEVELS = ("auto", "on_command", "ask", "handoff")
"""How far the agent may go with a category on its own, least to most restrictive: do it; do it only
when the operator's request asked for it; ask first; hand it to the operator to do themselves."""
ActionLevel = Literal["auto", "on_command", "ask", "handoff"]
DEFAULT_ACTION_LEVELS: dict[str, str] = {
    "message": "auto",
    "publish": "auto",
    "payment": "ask",
    "delete": "auto",
    "external_write": "auto",
    "self_change": "auto",
}
"""What an installation starts with: everything the agent did before these rules existed it still
does, except paying, which the browser already asked about; the review stands behind the three
categories whose mistakes reach other people or money."""


class ActionRulesConfig(BaseModel):
    """The operator's levels for what the agent does in the world, and the review before it does it.

    Policy (``[policy]``) decides what a call may touch; these rules decide how much of what it does
    in the world the agent decides alone. They only ever tighten: a call the policy refuses or asks
    about is refused or asked about whatever level its category has.
    """

    levels: dict[str, ActionLevel] = Field(default_factory=lambda: dict(DEFAULT_ACTION_LEVELS))
    """Category → level. A category left out keeps its default."""
    review: list[str] = Field(default_factory=lambda: ["message", "publish", "payment"])
    """Categories a small model reviews before an action at ``auto`` runs: it reads the operator's
    request and the action and answers allow, block or ask. ``on_command`` is always reviewed — the
    review is what checks that the operator asked — and is asked about when no review can be had."""
    review_preset: str = ""
    """The model preset the review asks; empty = chosen by price (:mod:`daedalus.host.helper_models`), and
    with nothing safe the review cannot be made and the action becomes a question to the operator. A fast, cheap model: it
    answers one word and a sentence, and the action waits for it."""
    review_effort: TaskEffort = ""
    """How hard the review's model thinks. Empty is no thinking, as a short helper call wants."""
    review_timeout_seconds: float = Field(default=20.0, gt=0, le=120)
    """How long an action waits for the review. A review that does not answer in time asks the
    operator: a check that cannot be made has not said yes."""
    injection_model: bool = False
    """Whether WebFetch also asks a small model whether a page talks to the agent, beyond the
    patterns every fetched or browsed page is scanned for. Off by default: a model call per fetch."""
    injection_preset: str = ""
    """The model preset that check asks; empty = chosen by price (:mod:`daedalus.host.helper_models`)."""
    injection_effort: TaskEffort = ""
    """How hard that check's model thinks. Empty is no thinking, as a short helper call wants."""

    @field_validator("levels")
    @classmethod
    def _known_levels(cls, value: dict[str, str]) -> dict[str, str]:
        unknown = sorted(set(value) - set(ACTION_CATEGORIES))
        if unknown:
            raise ValueError(f"unknown action categories {unknown}; known: {', '.join(ACTION_CATEGORIES)}")
        return {**DEFAULT_ACTION_LEVELS, **value}

    @field_validator("review")
    @classmethod
    def _known_review(cls, value: list[str]) -> list[str]:
        unknown = sorted(set(value) - set(ACTION_CATEGORIES))
        if unknown:
            raise ValueError(f"unknown action categories {unknown}; known: {', '.join(ACTION_CATEGORIES)}")
        return [c for c in ACTION_CATEGORIES if c in value]

    def level(self, category: str) -> str:
        return self.levels.get(category) or DEFAULT_ACTION_LEVELS.get(category, "auto")


class HooksConfig(BaseModel):
    """Operator scripts around the agent's actions: JSON on stdin, verdict by exit code.

    ``pre_tool`` gets ``{"tool_name", "arguments", "session_id", "run_id"}``; exit 2 denies the call with
    the script's output as the reason, and a JSON object on stdout with ``"arguments"`` replaces them.
    ``post_tool`` gets the result too and may replace ``"tool_output"``. ``run_finished`` gets the run's
    status and is not waited for. Scripts run on the bot's host with the shell environment of tools.
    """

    pre_tool: str = ""
    post_tool: str = ""
    run_finished: str = ""
    timeout_seconds: float = Field(default=20.0, gt=0, le=300)


class MemoryConfig(BaseModel):
    """What the host does with memory beyond the Remember/Recall tools."""

    classify_preset: str = ""
    """Preset id of the model that names a memory's category and topics when Remember was given
    none, and double-checks it for sensitive subjects; empty = word lists only, which cost nothing
    and are right most of the time. One short call per such Remember."""
    classify_effort: TaskEffort = ""
    """How hard the classifier thinks. Empty is no thinking, as a short helper call wants."""
    sensitive_allowed: list[Literal["health", "finances", "intimate", "identity_documents", "precise_location"]] = Field(default_factory=list)
    """Sensitive subjects Remember may store. Everything not listed is refused, and the refusal tells
    the model why, so a diagnosis, a card number or a home address is never kept by accident."""
    consolidate: bool = True
    """Tidy memory in the background: find near-duplicates and records a newer one contradicts."""
    auto_merge: bool = True
    """Apply the tidying the comparison is sure of (each change can be undone from the Memory screen);
    off, every finding waits as a suggestion."""
    search_chats: bool = True
    """Let the agent search and list the operator's other chats (ChatSearch, RecentChats) when they refer
    to an earlier conversation. Off, neither tool is offered; HistorySearch still searches the current chat."""
    generate: bool = True
    """Learn from the operator's chats in the background: the pass that files what was said into the
    memory entries (:mod:`daedalus.memory.synthesis`). Off, memory changes only when the agent is told
    to remember or the operator edits it; chats said meanwhile are read when it is turned back on."""
    synthesis_preset: str = ""
    """Preset id of the model the background pass and the Memory screen's "tell it what to change" use;
    any configured preset. Empty = the recommended cheap model when it is configured, else the
    classifier's, the summariser's or a middle preset — the Memory settings say which one runs."""
    synthesis_effort: TaskEffort = ""
    """How hard memory's model thinks. Empty is no thinking, as a short helper call wants."""
    synthesis_usd_per_day: float = Field(default=0.5, ge=0)
    """What memory's model calls may spend in a day (UTC); the background pass stops for the day when
    it is reached. A model that costs nothing (a subscription, a local one) is not stopped by it.
    0 = no background pass at all."""
    paused: bool = False
    """Memory kept but not used: nothing is handed to the agent, the agent's Remember and Recall are
    refused, and nothing is learned from chats. Chats said during the pause are marked read, so they are
    never learned from afterwards. The operator's own notes (the Memory screen, ``/remember``) still save."""


class CompactionConfig(BaseModel):
    """Whole-history compaction the host performs between runs (the core's tiers stay as the mid-run fallback).

    When the last prompt reached ``auto_ratio`` of the window, everything but the most recent
    messages is replaced by one structured summary: fixed English headings (the carrier that
    kept the most identifiers in the compaction-representation study), operator messages quoted
    verbatim by code rather than paraphrased by the model, and an identifier list.
    """

    auto_ratio: float = Field(default=0.8, ge=0.0, le=1.0)
    """Prompt size, as a share of the window, above which a finished run triggers compaction; 0 = manual only.
    It is the ceiling: a smaller window compacts earlier, leaving ``COMPACTION_HEADROOM_TOKENS`` free (see
    :func:`compaction_ratio`). At 0.5 a 1M-token session compacted nine times in a day and a half, each
    compaction a chance to lose something, where the program it was imported from compacted five times
    in two weeks."""
    keep_recent_messages: int = Field(default=6, ge=0, le=60)
    """Messages at the end of the history kept as they are (cut at a turn boundary, never inside a tool exchange)."""
    max_words: int = Field(default=1200, ge=200, le=6000)
    """Length budget for the summary body, without the quoted operator messages."""
    chunk_tokens: int = Field(default=30_000, ge=5_000)
    """Longer transcripts are summarised in parallel chunks first, then merged."""
    min_messages: int = Field(default=12, ge=2)
    """Fewer messages than this are never compacted automatically."""
    call_timeout_seconds: float = Field(default=90.0, ge=10)
    """How long a summariser call may stay silent, before its first byte or between two, before it counts
    as stalled and is asked once more. The host streams its summaries, so a call that is still writing is
    never cut by this: a 120 s limit on the whole call once killed a final merge two minutes into its
    answer and started it again from nothing. The core's own passes inside a run do not stream and take
    it as the bound on the whole call."""
    parallel_calls: int = Field(default=12, ge=1, le=64)
    """Part summaries in flight at once (never more than there are parts). Six made a 980k-token history
    five waves of calls; a rate limit halves the width for the rest of that compaction."""
    background_share: float = Field(default=0.7, ge=0.0, lt=1.0)
    """Share of the trigger at which the summary of the history so far starts being written in the
    background, between turns, so that reaching the trigger only adopts it; 0 = never in advance."""
    core_trigger_ratio: float = Field(default=0.85, gt=0.0, lt=1.0)
    """Where the core's own mid-run compaction starts; above the host's ratio so runs boundaries compact first."""
    preset: str = ""
    """Preset id the summariser runs on; empty = the session's own model. A cheaper model here saves on every long session."""
    effort: TaskEffort = ""
    """How hard the summariser thinks. Empty is no thinking, as a short helper call wants."""


COMPACTION_HEADROOM_TOKENS = 80_000
"""What an automatic compaction leaves free of the window: the answer (output caps run to 64k) and a
long run's tool output before the next check between runs. On 400k and more the ratio's ceiling
decides; on 128k this gives the floor, 0.5."""
COMPACTION_RATIO_FLOOR = 0.5
CORE_TRIGGER_SLACK = 0.05
"""How far below the cliff (the window less the output cap) the core's mid-run trigger sits. The core
checks after each tool batch, with the batch already counted, so this covers only the estimate's
error; it was 0.15 while the estimate ran 45% high, which made the core compact a 400k session at 200k."""
CORE_TRIGGER_FLOOR = 0.3
HOST_BELOW_CORE = 0.03
"""The between-runs trigger stays this far under the core's, so a run boundary compacts first."""


def core_compaction_trigger(cfg: CompactionConfig, window: int, output_cap: int) -> float:
    """Where the core's own mid-run compaction starts, as a share of the window.

    A server that reserves the output budget inside the window (vLLM) rejects a prompt above window −
    max output, so the trigger sits below that cliff, not only below the window."""
    if window <= 0:
        return cfg.core_trigger_ratio
    return min(cfg.core_trigger_ratio, max(CORE_TRIGGER_FLOOR, round(1 - output_cap / window - CORE_TRIGGER_SLACK, 2)))


def compaction_ratio(cfg: CompactionConfig, window: int, output_cap: int = 0) -> float:
    """The share of ``window`` at which a finished run compacts: ``auto_ratio`` on a large window, less on a small one.

    A fixed share is wrong at both ends. Half of a million tokens throws away half a window nothing
    needed, and four fifths of 128k leaves no room for one more run. Never at or above the core's own
    trigger, which would otherwise compact in the middle of the run that crossed it."""
    if cfg.auto_ratio <= 0 or window <= 0:
        return cfg.auto_ratio
    by_window = max(COMPACTION_RATIO_FLOOR, 1.0 - COMPACTION_HEADROOM_TOKENS / window)
    return min(cfg.auto_ratio, by_window, core_compaction_trigger(cfg, window, output_cap) - HOST_BELOW_CORE)


class SchedulerConfig(BaseModel):
    topic_mode: ScheduleTopicMode = "per_task"
    catch_up_missed: bool = True
    max_failures: int = Field(default=3, ge=1)
    """A recurring task that failed this many times in a row is switched off (an inbox entry says so)."""
    question_timeout_minutes: int = Field(default=120, ge=1)
    """An unattended run (schedule, heartbeat) that asks a question waits this long, then continues on its own judgement."""
    lazy_ttl_hours: int = Field(default=24, ge=1)
    """A lazy reminder not yet seen by the operator after this long becomes an agent task."""
    require_approval: bool = False
    """Whether a schedule the agent creates waits for the operator's Accept. Off, ScheduleCreate sets
    it at once and its card in the chat says so; on, the card and the Inbox carry Accept and Decline.
    Off is the default because a proposal nobody was shown is a reminder that silently never rings."""


NotifyCell = Literal["on", "off", "urgent"]
"""One cell of the notification matrix: always, never, or only for urgent notifications."""

NOTIFICATION_CATEGORIES = (
    "run_finished",
    "question",
    "permission",
    "run_failed",
    "staff_turn",
    "staff_review",
    "orchestrator_report",
    "agent_notify",
    "reminder",
    "assistant",
    "spend",
    "system",
)
"""Every kind of thing that may want the operator. ``spend`` (a balance under its threshold, the day's
budget gone) is its own row because it is the one installation notice the operator wants in the
General topic, while a service that is down or a change waiting for review stays off Telegram.
``assistant`` is Atlas speaking first (its suggestions and the morning brief): in the app only unless
the operator turns a channel on, because nothing he did not ask for may ping his phone by default."""


class NotifyCells(BaseModel):
    in_app: NotifyCell = "on"
    push: NotifyCell = "on"
    desktop: NotifyCell = "on"
    telegram: NotifyCell = "off"


def _default_matrix() -> dict[str, NotifyCells]:
    quiet_outside_app = NotifyCells(push="off", desktop="off")
    return {
        "run_finished": NotifyCells(),
        "question": NotifyCells(telegram="on"),
        "permission": NotifyCells(telegram="on"),
        "run_failed": NotifyCells(telegram="on"),
        "staff_turn": quiet_outside_app,
        "staff_review": NotifyCells(),
        # The orchestrator posts its reports to its project's topic itself; the router never does.
        "orchestrator_report": NotifyCells(telegram="on"),
        "agent_notify": NotifyCells(telegram="urgent"),
        "reminder": NotifyCells(telegram="on"),
        "assistant": NotifyCells(push="off", desktop="off", telegram="off"),
        "spend": NotifyCells(telegram="on"),
        "system": NotifyCells(),
    }


class NotificationsConfig(BaseModel):
    """What happens to the things that want the operator's attention, and where each one goes."""

    matrix: dict[str, NotifyCells] = Field(default_factory=_default_matrix)
    """Per category, which channels carry it. A category the file does not name keeps its default."""
    finished_min_seconds: int = Field(default=30, ge=0)
    """A finished run is announced only when it took at least this long: a quick answer the
    operator waited for in front of the screen needs no notification."""
    quiet_hours: str = ""
    """``HH:MM-HH:MM`` in the operator's time zone, which may wrap midnight; empty means none.
    Inside it nothing below urgent pushes, raises a desktop notification or goes to Telegram."""
    muted_projects: dict[str, str] = Field(default_factory=dict)
    """Project id → the ISO moment the mute ends, or "" for until it is lifted."""
    quick_actions: bool = True
    """Allow, deny and answer from a notification without opening the app, where the request allows it."""
    telegram_covers_push: bool = True
    """Nothing is pushed or raised on the desktop that Telegram already delivered: one phone, one buzz."""
    keep_days: int = Field(default=30, ge=1)
    """Seen (or quiet) notifications older than this are pruned; one still waiting for an answer never is."""
    push_per_session: int = Field(default=6, ge=1)
    push_window_minutes: int = Field(default=10, ge=1)
    push_per_hour: int = Field(default=60, ge=1)
    """The ceiling across every session, against a loop that has gone wrong."""
    notify_tool_per_session: int = Field(default=5, ge=1)
    """How many times one session may call ``Notify`` within ``notify_tool_window_minutes``. Stricter
    than the push budget, because an agent that decides to talk to the operator outside its chat is
    the one producer that can decide to do it in a loop."""
    notify_tool_window_minutes: int = Field(default=10, ge=1)
    notify_tool_urgent_per_hour: int = Field(default=2, ge=0)
    """Urgent breaks through quiet hours, so one session gets few of them; 0 takes urgent away from agents."""
    orchestrator_hold_seconds: int = Field(default=60, ge=0)
    """How long a staff member's question waits for its orchestrator before it reaches the operator."""

    @field_validator("matrix")
    @classmethod
    def _complete_matrix(cls, value: dict[str, NotifyCells]) -> dict[str, NotifyCells]:
        unknown = sorted(set(value) - set(NOTIFICATION_CATEGORIES))
        if unknown:
            raise ValueError(f"unknown notification categories: {', '.join(unknown)}")
        return {**_default_matrix(), **value}

    @field_validator("quiet_hours")
    @classmethod
    def _quiet_hours_shape(cls, value: str) -> str:
        value = value.strip()
        if value and parse_quiet_hours(value) is None:
            raise ValueError("quiet hours are HH:MM-HH:MM, for example 23:00-07:30")
        return value

    def cells(self, category: str) -> NotifyCells:
        return self.matrix.get(category) or _default_matrix().get(category) or NotifyCells()


def parse_quiet_hours(spec: str) -> tuple[int, int] | None:
    """``"23:00-07:30"`` → minutes after midnight of the start and the end; ``None`` when malformed."""
    start, sep, end = spec.strip().partition("-")
    if not sep:
        return None
    minutes = []
    for part in (start, end):
        hours, colon, mins = part.strip().partition(":")
        if not colon or not hours.isdigit() or not mins.isdigit() or len(mins) != 2:
            return None
        h, m = int(hours), int(mins)
        if not (0 <= h <= 23 and 0 <= m <= 59):
            return None
        minutes.append(h * 60 + m)
    return minutes[0], minutes[1]


class AsrConfig(BaseModel):
    """Speech-to-text for voice notes: any OpenAI-compatible ``/audio/transcriptions`` endpoint."""

    provider: str = ""
    """A configured provider id (``openrouter``, a ``vllm`` endpoint with a Whisper model, …): its base URL and
    key are used, so the key stays where the provider keeps it; empty = ``url``/``api_key`` below."""
    url: str = ""
    """Base URL (``https://api.openai.com/v1``, a local faster-whisper server, …); empty = voice notes arrive as files only."""
    api_key: str = ""
    model: str = "whisper-1"
    language: str = ""
    """ISO code hint; empty = auto."""
    timeout_seconds: float = Field(default=120.0, ge=5)
    max_seconds: int = Field(default=600, ge=5)
    """Longer voice notes are not transcribed."""
    autosend: bool = False
    """Send the transcript to the agent without the confirm step (dictation is error-prone; off by default)."""
    transcriber: str = "cloud"
    """What turns a voice note into words: ``cloud`` is the endpoint above, anything else is the id of a
    local model installed on the Voice page. With ``cloud`` and no endpoint set, the Voice page's own
    model is used if one is installed, which is what an installation without a key always had."""
    fallback: str = ""
    """What is tried when the transcriber fails: empty for nothing, ``cloud``, or a local model id. A
    recording is never thrown away on a failure either way; this decides whether one is retried by itself."""
    chunk_seconds: int = Field(default=180, ge=20, le=290)
    """A recording longer than this goes to the endpoint in pieces of at most this length, cut in the
    pauses. The hosted endpoint in use refuses anything over five minutes, and anything over about ten
    megabytes, with a bare HTTP 400; three minutes of the site's 16 kHz recording is under six."""
    cleanup: bool = False
    """Whether a transcript is tidied by a model before anyone reads it: punctuation, paragraphs, the fillers and
    false starts taken out, in the speaker's own language and words (:mod:`daedalus.speech.tidy`). Off by
    default: it is one more model call on every voice note, and a recogniser's raw words were what dictation
    always gave."""
    cleanup_preset: str = ""
    """The model that tidies; empty = chosen by price (:mod:`daedalus.host.helper_models`)."""
    cleanup_effort: TaskEffort = ""
    """How hard it thinks. Empty is no thinking: tidying is a careful copy, not a problem to reason about."""


class SttConfig(BaseModel):
    """Speech recognition that runs here, with no endpoint and no key.

    Empty ``local_model`` is the default and means nothing changes: the voice page uses the
    browser's own recognition, or the configured ``[asr]`` endpoint for a recorded utterance.
    Naming a catalog model is the voice page's live listener. Voice notes in the composer and
    Telegram follow ``[asr].transcriber`` and ``[asr].fallback``, which may name this model or
    another installed one.
    """

    local_model: str = ""
    """A catalog id (``gigaam-ru``, ``parakeet-unified-en``, …). Empty = no local recognition."""
    local_language: str = "auto"
    """ISO code the model is loaded for. "auto" lets a multilingual model decide and pins a
    Whisper-class one to English, which is what it does with no hint anyway."""
    local_threads: int = Field(default=2, ge=1, le=16)
    """Decoding threads. Two is enough to run many times faster than real time on an ordinary CPU;
    more buys little and takes cores away from the rest of the process."""


class TtsConfig(BaseModel):
    """How the voice page speaks, in the order it tries: a voice that runs here, then an endpoint.

    ``local_voice`` names an entry from :mod:`daedalus.speech.tts_catalog` — a Piper, Kokoro or
    KittenTTS voice downloaded into the state directory — and is the whole switch: set it and the
    answer is synthesised on this machine's processor, clear it and nothing changes anywhere else.
    Past that, an OpenAI-compatible ``/audio/speech`` endpoint if one is configured, and past that the
    browser's own synthesiser, which every modern browser has and none of them do well.
    """

    local_voice: str = ""
    """A catalog id (``ru-dmitri``, ``en-amy``, …). Empty = no local synthesis."""
    local_speaker: str = ""
    """Which voice inside a multi-speaker archive (``af_sarah``, ``expr-voice-4-f``). Empty = the first.
    Ignored by the single-voice models, which is most of them."""
    local_speed: float = Field(default=1.0, ge=0.5, le=2.0)
    """How fast it talks. 1.0 is the voice as trained; the bounds are what stays intelligible."""
    local_threads: int = Field(default=2, ge=1, le=16)
    """Synthesis threads. Two is enough for every voice in the catalog that keeps up with speech at
    all, and the two that do not are not rescued by more."""

    provider: str = ""
    """A configured provider id whose base URL and key are used, exactly as ``[asr]`` does; empty = ``url``/``api_key``."""
    url: str = ""
    """Base URL (``https://api.openai.com/v1``, a local speech server, …); empty = the browser's own synthesiser."""
    api_key: str = ""
    model: str = "gpt-4o-mini-tts"
    voice: str = "alloy"
    format: Literal["mp3", "opus", "pcm"] = "mp3"
    timeout_seconds: float = Field(default=60.0, ge=5)


AVATAR_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")


class AvatarConfig(BaseModel):
    """The companion's face: four parameters a small SVG is drawn from, in the app and on the desktop.

    Parameters rather than a picture, so every place that shows it — the page header, the Agents
    list, the desktop's tray — draws the same face at its own size from forty bytes of settings.
    """

    shape: Literal["orb", "drop", "square", "star", "cloud"] = "orb"
    color: str = "#7c6cf0"
    eyes: Literal["dots", "wide", "sleepy", "happy", "visor"] = "dots"
    accessory: Literal["none", "antenna", "halo", "hat", "glasses", "bow"] = "none"

    @field_validator("color")
    @classmethod
    def _color(cls, value: str) -> str:
        value = value.strip()
        if not AVATAR_COLOR.match(value):
            raise ValueError("the colour is a #rrggbb hex value")
        return value.lower()


class CompanionConfig(BaseModel):
    """The companion: the operator's standing personal agent, talked to by text and by voice.

    It owns goals over time, hands real work to agent sessions and reports back. It never reads,
    writes or runs anything itself; that is enforced by the host, not by this section.

    Two models, because the two kinds of turn want different things. ``preset`` answers a live voice
    turn and should name a model that answers in a second or two — a conversation stalls where a
    thinking model would merely be slow; empty falls back to the default preset when that is fast
    enough. ``background_preset`` answers typed messages, agent reports and goal checks, which nobody
    is waiting on out loud; empty is the default preset.
    """

    enabled: bool = True
    name: str = Field(default="Daedalus", min_length=1, max_length=40)
    """What the companion is called, in the app and in its own brief."""
    avatar: AvatarConfig = Field(default_factory=AvatarConfig)
    preset: str = ""
    """The model for live voice turns; pick a fast one (no thinking, or low effort). Empty = the default preset."""
    effort: TaskEffort = ""
    """How hard the voice model thinks. Empty is the model preset's own thinking and effort."""
    background_preset: str = ""
    """The model for typed messages, agent reports and goal checks. Empty = the default preset."""
    background_effort: TaskEffort = ""
    """How hard the background model thinks. Empty is the model preset's own thinking and effort."""
    progress: bool = True
    """Whether an agent's mid-run words are relayed to the companion at all. Off leaves the final answer
    and the questions, which is the quieter conversation and the cheaper one."""
    progress_window_seconds: float = Field(default=20.0, ge=0)
    """How long an agent's newest interim waits before it is relayed. An agent writes a line, calls a tool,
    writes another: the window lets the later line replace the earlier one instead of spending a turn on each."""
    progress_min_gap_seconds: float = Field(default=60.0, ge=0)
    """The floor between two interims of the same agent. A busy agent narrates every few seconds; a
    conversation interrupted that often is unusable, so the newest line waits for the gap and the rest are
    superseded. Finals and questions do not pass through here and are never held back by it."""
    progress_max_per_minute: int = Field(default=3, ge=0)
    """Interims relayed in any one minute across *all* the agents together. The gap above is per agent, and
    twenty agents each obeying it is still twenty spoken turns a minute — twenty model calls, each one
    growing the companion's context. Past this cap the line is dropped rather than queued: an interim is
    superseded by the agent's next paragraph and by its final answer, so a late one is worth nothing.
    ``0`` relays no interims at all, which is what ``progress = false`` says more plainly."""
    goal_min_interval_minutes: int = Field(default=15, ge=1)
    """The shortest cadence a goal may be checked at. Every check is a model turn; a goal checked every
    minute is a bill, not a goal."""
    tts: TtsConfig = Field(default_factory=TtsConfig)


class AtlasConfig(BaseModel):
    """The personal wiki: how something dropped into it becomes pages and links (:mod:`daedalus.atlas.ingest`),
    and the nightly pass that keeps it tidy (:mod:`daedalus.atlas.lint`)."""

    enabled: bool = True
    """The mode at all. Off, the host starts no watcher, queue or nightly pass, answers 404 on every Atlas
    route and offers no Atlas tool; the vault and the database rows stay as they were."""
    concurrent_drops: int = Field(default=2, ge=1, le=8)
    """Drops compiled at the same time. An import of thousands of messages queues them all and still
    makes at most this many model calls at once."""
    compile_preset: str = ""
    """Preset id of the model that reads a drop and decides which pages it is about, which to write and how
    they link. Empty = the helper preset the next-message guess uses, a middle one of the table; with no
    model at all a drop is kept as one page and waits for the operator to confirm it."""
    compile_effort: TaskEffort = ""
    """How hard the compiling model thinks. Empty is no thinking, as a short helper call wants."""
    auto_usd_per_mtok: float = Field(default=2.0, ge=0)
    """With ``compile_preset`` empty, the dearest a model chosen for the operator may be, in dollars per
    million tokens (the dearer of input and output; a plan model at the API price published for it). The choice goes to ``[translation]``'s model, then
    ``[vision]``'s, then the cheapest; one over this, or with no known price, is never chosen silently, and
    with nothing under it the drops wait until a model is chosen (:mod:`daedalus.atlas.spend`). Two dollars
    lets in the cheap helper models (DeepSeek's flash model writes at $1.20) and keeps out every model priced
    like a strong one (Claude Opus writes at $25)."""
    usd_per_day: float = Field(default=1.0, ge=0)
    """What Atlas's model calls may cost in a UTC day, summed from Usage. Reached, compiling pauses, the
    drops stay queued, and the Drops page offers to continue; 0 = no cap."""
    usd_per_import: float = Field(default=3.0, ge=0)
    """What compiling one import may cost; reached, that import's drops wait the same way. 0 = no cap."""
    confirm_import_usd: float = Field(default=0.5, ge=0)
    """An import whose estimated compiling cost is above this asks to be confirmed before it starts."""
    vision_preset: str = ""
    """A preset with ``images = true`` that reads a dropped picture; empty = the one ``[vision]`` names, as
    ImageView uses. Whatever text the picture holds is what this model reads off it: there is no separate OCR."""
    vision_effort: TaskEffort = ""
    """How hard the picture's model thinks; empty = ``[vision] effort``."""
    max_file_mb: int = Field(default=25, ge=1, le=2048)
    """The largest file a drop takes. A larger one is refused before anything is written, so one upload
    cannot fill the state volume or keep the transcriber busy for an hour."""
    max_drop_mb: int = Field(default=100, ge=1, le=8192)
    """The most one drop of several files takes in all; the upload is refused past it before it is read whole."""
    max_pdf_pages: int = Field(default=300, ge=1, le=10_000)
    """Pages of a PDF whose text is read; the rest of the file is kept in ``raw/`` untouched."""
    max_page_mb: int = Field(default=5, ge=1, le=100)
    """The largest web page a dropped link is copied from."""
    picture_edge: int = Field(default=2048, ge=256, le=8192)
    """A dropped picture is scaled down to this many pixels on its long side before a model reads it;
    the original stays in ``raw/`` at full size."""
    clarify_below: float = Field(default=0.80, ge=0.0, le=1.0)
    """A compiled drop less certain than this is filed anyway and marked ``settled: false`` with its doubt,
    for the settle pass to re-file; it never waits for the operator."""
    questions_open: int = Field(default=5, ge=0, le=100)
    """The question budget: at most this many questions wait at once (only a date still to come, offered
    for the calendar, is asked at all, after its pages are written). Past it the wiki decides alone; 0 = never ask."""
    question_every: int = Field(default=100, ge=1, le=100_000)
    """At most one question among this many drops, so an import or a busy day does not become a queue."""
    nightly: bool = True
    """Run the nightly hygiene: the four checks, the clusters recomputed, a forgotten page or two brought back."""
    nightly_hour: int = Field(default=3, ge=0, le=23)
    """The local hour the nightly hygiene starts at."""
    stale_days: int = Field(default=180, ge=7)
    """A page not touched for this long while an active page still links to it is reported as stale."""
    serendipity_count: int = Field(default=2, ge=0, le=10)
    """How many forgotten pages the nightly pass brings back beside what was touched recently; 0 = none."""
    life: bool = True
    """The background work between requests: episodes, roll-ups, the map, the profile, the brief. Off, only
    compiling and the nightly hygiene run."""
    life_usd_per_day: float = Field(default=0.25, ge=0)
    """What the background work may cost over a rolling 24 hours, apart from compiling's ``usd_per_day``;
    reached, a job stops as capped and the rest waits for the next wake. 0 = no model calls at all."""
    life_tokens_per_day: int = Field(default=400_000, ge=0)
    """The same bound for a plan or a local model, which has no price to sum: tokens over a rolling 24 hours."""
    material_quiet_minutes: int = Field(default=20, ge=1, le=24 * 60)
    """New drops wake the background work only once none has arrived for this long, so a burst is read once."""
    material_min_hours: float = Field(default=2.0, ge=0.25, le=48)
    """The least time between two runs woken by new drops; more drops never bring one forward."""
    brief: bool = True
    """Prepare a morning brief on Today: dates, reminders, open threads, what was reorganised overnight."""
    brief_time: str = Field(default="08:30", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    """Local time the brief is published at (earlier if the operator arrives after a night away)."""
    review_day: Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"] = "sun"
    """The day of the weekly review."""
    review_time: str = Field(default="18:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    """Local time of the weekly review."""
    nudges_per_day: int = Field(default=3, ge=0, le=20)
    """Suggestions shown in a local day, besides the brief and reminders the operator asked for."""
    nudge_repeat_days: int = Field(default=30, ge=1, le=365)
    """A suggestion about the same thing is not shown again for this long unless what it is about changed."""
    brief_telegram: bool = False
    """Send the brief to Telegram as well. It leaves the machine, so it carries only titles of ordinary pages
    and dates, never page text, quotes, the profile or anything private or sensitive; off unless chosen."""
    brief_push: bool = False
    """Send a push notification when the brief is ready; off unless chosen."""
    chat_preset: str = ""
    """The model the Atlas conversation answers with; empty = the default preset. The operator's visible choice:
    background jobs never use it."""
    read_chats: bool = False
    """Let the Atlas conversation search ordinary chats' history, beyond their memory. That history holds tool
    output, code and pasted keys, so it stays off unless chosen, and no background pass ever reads it."""
    helpers: bool = True
    """Let the assistant start a helper: an ordinary agent with the whole tool set (shell, files, browser, web,
    code) for a task its own closed tools cannot do. The assistant itself never gets those tools; the helper is
    a separate session that reports back to it."""
    helpers_where: Literal["container", "host"] = "container"
    """Where a helper runs when neither the operator nor the task says: the sandbox, or the operator's machine."""
    helpers_host_unasked: bool = False
    """Start a helper on the operator's machine without the approval card. Off, the assistant (which reads
    imported text nobody vetted) needs one press for every host helper the operator did not ask for himself."""
    helpers_usd_per_day: float = Field(default=1.0, ge=0)
    """What the assistant's helpers may cost together over a rolling 24 hours. Reached, no helper starts, and
    a running one stops at its share; 0 = no helper may spend at all."""
    batch_messages: int = Field(default=25, ge=1, le=200)
    """Imported messages of one day filed in one compiling call, at most."""
    batch_chars: int = Field(default=12_000, ge=1000, le=200_000)
    """The most text one batch of imported messages may carry; a longer day is split."""
    enrich: bool = True
    """Look a drop's links and forwarded posts up before filing it. A saved message that is only a link said
    nothing to the compiler, which filed "a link to a profile" instead of what the link is about."""
    enrich_public_channels: bool = True
    """Read the public channels the operator's saved posts come from: the forwarded post itself, the few posts
    after it (a "part two"), the channel's description. Only a channel anyone can read without joining; the
    deny list still wins, and nothing is joined or marked read."""
    enrich_search_drops: bool = True
    """One web search for a hand drop that is only a bare name (a tool, a product) with nothing to open."""
    enrich_search_imports: bool = False
    """The same search for imported messages. Off: an import of thousands would fire thousands of searches."""
    enrich_fetches_per_drop: int = Field(default=4, ge=0, le=20)
    """Pages and posts read for one message, at most."""
    enrich_fetches_per_import: int = Field(default=300, ge=0, le=100_000)
    """Pages and posts read for one import job in all; past it the rest is filed from its own words."""
    enrich_kb_per_drop: int = Field(default=600, ge=16, le=20_000)
    """The most text kept from what one message's lookups bring back, in kilobytes."""
    enrich_seconds_per_drop: int = Field(default=30, ge=5, le=300)
    """How long one message's lookups may take together before the rest is given up."""
    enrich_channel_posts: int = Field(default=5, ge=0, le=20)
    """Posts read after a forwarded post to find its continuation."""
    enrich_channel_hours: int = Field(default=24, ge=1, le=24 * 30)
    """How far after a forwarded post its continuation is looked for."""


class AssistConfig(BaseModel):
    """The small helpers around the operator's own messages: the next message guessed after an
    answer, and notes made from a meeting's audio."""

    predict: bool = True
    """Whether the composer offers the operator's likely next message after an answer settles."""
    predict_preset: str = ""
    """The model preset that guesses it; empty = chosen by price (:mod:`daedalus.host.helper_models`)."""
    predict_effort: TaskEffort = ""
    """How hard the guess's model thinks. Empty is no thinking, as a short helper call wants."""
    predict_max_messages: int = Field(default=400, ge=10)
    """A session with more messages than this gets no guess: the context the guess would be sent is
    the whole conversation's tail, and a long session is where it is least needed and most costly."""
    predict_usd_per_day: float = Field(default=0.2, ge=0)
    """What the guesses may cost in a day, summed from Usage under their own label. Reached, the
    composer stays empty until tomorrow; ``0`` turns the guesses off for paid models."""
    auto_usd_per_mtok: float = Field(default=2.0, ge=0)
    """For every background role left empty (this guess, the goal's judge, translation, the action review,
    the injection checks, the browser's page reading, memory's synthesis, the picture reader), the dearest a
    model chosen for the operator may be, in dollars per million tokens (the dearer of input and output). A
    plan model is weighed at the API price published for it, since it spends a quota; a local one at nothing.
    A model over it, or one with no known cost, is never chosen silently
    (:mod:`daedalus.host.helper_models`). Two dollars lets in the cheap helper models (DeepSeek's flash model
    writes at $1.20) and keeps out every model priced like a strong one (Claude Opus writes at $25)."""
    meeting_max_seconds: int = Field(default=3 * 3600, ge=60)
    """The longest recording made into meeting notes. Longer than a voice note's limit, since a
    meeting is the reason the feature exists, and still bounded so one upload cannot occupy the
    transcriber for a day."""
    meeting_preset: str = ""
    """The model that writes meeting notes; empty = the conversation's own model, which is what the operator
    chose to read long text for that session."""
    meeting_effort: TaskEffort = ""
    """How hard the notes' model thinks; empty is no thinking."""


class TranslationConfig(BaseModel):
    """Talking to the agent in one language while it works in another: the operator writes and reads in
    their own, and a separate, cheap model translates in both directions (:mod:`daedalus.host.translation`).

    The agent's working language is chosen per session in the composer; ``agent_language`` is only what a
    session that never chose follows. The transcript the model reads holds the agent's language alone, so a
    translation never reaches the model and the prompt cache is not broken by it."""

    operator_language: str = "ru"
    """The language the operator writes and reads in, as a code (``ru``, ``en`` …): what answers are translated into."""
    agent_language: str = ""
    """What a session that never chose works in; empty means no translation."""
    preset: str = ""
    """The translator's model preset; empty = chosen by price (:mod:`daedalus.host.helper_models`)."""
    effort: TaskEffort = ""
    """How hard the translator thinks. Empty is no thinking, as a short helper call wants."""
    fallback_preset: str = ""
    """Where a translation still unanswered after the hedge time is asked a second time, with no thinking.
    Empty is automatic: the same model on another provider, else the cheapest safe preset on another route
    (:mod:`daedalus.host.helper_models`), else the translator's own (:func:`daedalus.host.translation.fallback_preset`)."""
    blocking_timeout_seconds: int = Field(default=30, ge=5, le=300)
    """How long the operator's message waits for its translation before it goes to the agent as written.
    The agent waits on it, so this is short: an agent reads the operator's language anyway, and a route that
    queued one translation for two minutes once held a message back for all of them."""
    timeout_seconds: int = Field(default=120, ge=5, le=900)
    """How long a translation made for display may take — an answer, a question, a text translated on
    request — before the original is shown instead. Nothing waits on these, so they keep the longer limit."""


class GoalConfig(BaseModel):
    """A chat's goal (``/goal``): after each turn of a session with one, a small judge reads the goal
    against the conversation and the work goes on until it is reached, out of reach, or a cap stops it.

    The caps are safety stops, not a limit on how the agent answers: each is checked when the judge
    would start another turn, so a goal reached on its last allowed turn is still reported done. A
    stopped goal can be resumed, which gives it its caps afresh."""

    preset: str = ""
    """The judge's model preset; empty = the one the next-message guess uses, since the judge reads
    the same tail of the conversation and wants the same cheap model."""
    effort: TaskEffort = ""
    """How hard the judge thinks. Empty is no thinking, as a short helper call wants."""
    max_turns: int = Field(default=20, ge=1, le=200)
    """Turns the host may start toward one goal by itself. Twenty is a long afternoon's work for one
    objective; a goal still going past it is more often going in circles than nearly there."""
    max_minutes: int = Field(default=180, ge=1, le=24 * 60)
    """How long one goal may keep the work going, from when it was set or resumed."""
    usd_per_goal: float = Field(default=5.0, ge=0)
    """What the session's model calls may cost while one goal keeps going, its judge's included; a
    model that costs nothing (a plan, a local one) never reaches it. ``0`` means no cap of its own:
    the session's and the installation's spend caps still hold."""
    stall_turns: int = Field(default=3, ge=2, le=20)
    """Turns in a row that called no tool before the goal stops as stalled: an agent that only talks
    is not getting nearer, and the judge, reading words, can be talked into one more turn."""
    usd_per_day: float = Field(default=0.2, ge=0)
    """What the judge's own calls may cost in a day, summed from Usage under their label. Reached, an
    active goal pauses with that reason rather than going on unjudged; ``0`` stops the judge on paid models."""


CHAT_SEARCH_TOOLS = ["ChatSearch", "RecentChats"]
"""The tools that reach the operator's other chats; offered only while ``[memory] search_chats`` is on."""

COMPANION_ONLY_TOOLS = ["Delegate", "Agents", "AgentResult", "StopAgent", "Projects", "GoalCreate", "GoalUpdate", "GoalList", "GoalReport"]
"""The tools that exist for the companion alone; every other session is blocked from them (it has SpawnAgent)."""

COMPANION_TOOLS = [
    *COMPANION_ONLY_TOOLS,
    "WebSearch",
    "Remember",
    "Recall",
    "Forget",
    "ChatSearch",
    "RecentChats",
    "HistoryExpand",
    "ScheduleCreate",
    "ScheduleList",
    "ScheduleDelete",
    "Notify",
    "CalendarEvents",
    "CalendarList",
    "CalendarFindTime",
]
"""Everything the companion may call: hand work to an agent and follow it, own goals, keep its own notes and
schedules, find and read back an earlier chat the operator refers to, tell the operator something, read the
calendar and answer a quick factual question itself. Nothing
that reads or writes a file, runs a command or drives a browser — that is what its agents are for. The
schedule tools are scoped to the session that proposes them and every schedule waits for the operator's
approval; the calendar is read, never written."""

PROMPT_COACH_ONLY_TOOLS = ["SavePrompt"]
"""The tool that exists for a prompt coach alone; every other session is blocked from it. It writes into
another session's workspace, which no ordinary agent should be able to do by a second route."""

PROMPT_COACH_TOOLS = [*PROMPT_COACH_ONLY_TOOLS, "AskUser", "Read", "Find", "Search"]
"""Everything a prompt coach may call: ask the operator (the blocking question card), look at the main
session's project to tailor the prompt to it, and save the result. Nothing that writes a file of its own
choosing, runs a command, browses or hands work to another agent: a coach that could would stop being a
quiet helper beside the chat and become a second agent working in the operator's folder."""

BTW_TOOLS = ["Read", "Find", "Search"]
"""Everything a side question (``/btw``) may call: look at its chat's project when the conversation it was
handed does not settle the answer. Nothing that writes, runs, browses, asks a blocking question or reaches
anyone: a side question is answered beside the work and must leave no mark on it."""

STAFF_BLOCKED_TOOLS = [
    "AskUser",
    "SideQuestion",
    "DropSideQuestion",
    "SpawnAgent",
    "ScheduleCreate",
    "ScheduleList",
    "ScheduleDelete",
    "LoopNext",
    "LoopPause",
    "LoopResume",
    "LoopStatus",
    "LoopStop",
    "IntentCreate",
    "IntentDelete",
    "IntentList",
    "SelfPropose",
    "SelfApply",
    "SelfRebuild",
    "SelfRollback",
    "SelfWorkspace",
    "Notify",
    "SettingsChange",
]
"""What a staff member of a project may not call. It asks the orchestrator, not the operator
(``AskOrchestrator``), reports to the orchestrator rather than notifying the operator itself, works
on the task it was given rather than starting agents, schedules, loops or intents of its own, and
never changes the installation. Its questions for later go in its reports, not the operator's panel. Enforced by the host beside the companion rule,
not through a mode, so editing a mode cannot hand a staff member any of them."""

STAFF_ONLY_TOOLS = ["Report", "AskOrchestrator"]
"""The tools that exist for staff alone; every other session is blocked from them."""

AGENT_MESH_TOOLS = ["ListAgents", "ReadAgent", "SendToAgent"]
"""The tools that reach the other agents of a project. A project's staff and its orchestrator have
them; every other session is blocked from them, having no team to talk to."""

SUBAGENT_BLOCKED_TOOLS = ["Notify", "SettingsChange", "AskUser", "SideQuestion", "DropSideQuestion", "AskPeer", "PeerList", "SendMessageToThread", "SubAgent", "SpawnAgent",
                          "QuickAgent", *AGENT_MESH_TOOLS]
"""What a subagent may not call, whoever its leader is. Its work reaches the operator through the
agent that started it, which decides what is worth the operator's attention; a subagent that could
notify on its own would put a dozen workers' progress on the operator's phone, and one that changed
the settings would post its card in a chat the operator does not read. It asks nobody but its
leader, in its report — a question that can wait included, which its leader may leave in the operator's
panel if it is worth their time: a subagent told to "notify the host when done" once found the peer list,
asked a session of an unrelated project to forward a client's deployment details, and put them in
that project's transcript. It starts no agents of its own, as its brief says. Enforced by the host
beside the staff rule, so no mode or leader can hand it back."""

SUBAGENT_ONLY_TOOLS = ["ReportToLeader"]
"""What only a subagent may call: a message to the session that started it. A session without a
leader has nobody to report to, and the tool on its surface would be a distraction it can only fail."""

QUICK_AGENT_BLOCKED_TOOLS = ["ReportToLeader"]
"""What a quick agent may not call on top of a subagent's refusals. Its leader is blocked in the very
call that waits for it, so a message on the way would only arrive after the result it belongs to. The
browser's requests to the operator (a hand-over, the private sign-in, the move into their Chrome) are
not refused: in a quick agent they wait inside the call for the answer, which an ended turn could not."""

ORCHESTRATOR_ONLY_TOOLS = [
    "Brief",
    "Folders",
    "Journal",
    "Team",
    "Hire",
    "StaffEdit",
    "Dismiss",
    "Assign",
    "Require",
    "ReviewResult",
    "Explore",
    "Decide",
    "Tell",
    "ReadStaff",
    "StaffSessions",
    "Answer",
    "Interrupt",
    "Pause",
    "Release",
    "Peek",
    "Tasks",
    "WakeMe",
    "Watch",
    "Unwatch",
    "AskOperator",
    "WithdrawQuestions",
    "ProjectReport",
    "ProjectExtension",
    "Harnesses",
]
"""The tools that exist for a project's orchestrator alone; every other session is blocked from them.
Names that are not registered on this installation yet are simply absent from every list. ``Harnesses``
is here too: only the orchestrator hires, and an ordinary session would pay for its description on
every turn."""

ORCHESTRATOR_TOOLS = [*ORCHESTRATOR_ONLY_TOOLS, *AGENT_MESH_TOOLS, "Notify", "StaySilent", "HistorySearch", "HistoryExpand", "ChatSearch", "RecentChats", "Recall", "SendFile", "AttachMedia"]
"""Everything an orchestrator may call. It runs the team and never does the work itself: no shell, no
file writes, no subagents. An allowlist rather than a list of refusals, so a tool added later is not
an orchestrator's until someone decides it should be.

SendFile and AttachMedia only deliver: the operator asked an orchestrator to attach a member's
document to its answer and it had no way to, so the result sat in a worktree the operator could not
open. In an orchestrator they read inside the project's folders and its staff's worktrees alone
(:mod:`daedalus.host.deliverables`)."""


DISPATCHER_TOOLS = ["Projects", "Delegate", "Progress", "Cancel", "CreateProject", "Answer", "Files", "Notify", "StaySilent", "HistorySearch", "HistoryExpand", "ChatSearch", "RecentChats", "Recall"]
"""Everything the main orchestrator may call. It routes the operator's words to projects and follows
what it handed over; it never touches files, staff or a board itself, and it never blocks on a
question (no AskUser: a main orchestrator paused on a question could not hear its projects report).
Its own tools share names with other roles' tools (the companion's Delegate and Projects, the
project orchestrator's Answer), so they live in a registry of their own and this list is the whole of it."""

ATLAS_TOOLS = [
    "RawStore", "MediaAnalyze", "WebClip", "WikiSearch", "WikiList", "WikiRead", "WikiCreate", "WikiPatch", "WikiMerge", "WikiReshape",
    "Timeline", "GraphLink", "GraphNeighbors", "GraphCommunities", "WikiLint", "BridgeCalendar", "BridgeDelegate", "SuggestNext",
    "RemindMe", "WikiRemove", "Profile", "MemoryLookup", "ChatLookup",
    "TgListChats", "TgReadChat", "TgSearchMessages", "TgDownloadMedia", "TgImportSavedMessages",
    "HistorySearch", "HistoryExpand", "WebSearch", "Helper", "HelperKeep", "WikiCount",
    "WikiStrike", "WikiBulk", "WikiUndo", "RawRead", "LifeRun", "Widget",
]
"""Everything the assistant of Atlas may call: the wiki's tools, the read-only Telegram ones, reading Daedalus's
memory (never writing it), and reading back its own conversation. No shell, no file tools, no web beyond
WebClip and WebSearch, no subagents of the ordinary kind, no MCP, no memory writes, no tool search, and no AskUser: it keeps its wiki for itself
and decides rather than asks. What it cannot do with these it hands to a ``Helper``, a separate ordinary
session that reports back. It reads sensitive pages, and anything else on its surface would be a way for
them to leave. Its tools live in a registry of their own, so a tool added to the host later never reaches it
by default; this list is the whole of that registry. ``ChatLookup`` is on the list but refused by the session's
tool policy while ``[atlas] read_chats`` is off. ``Widget`` is on it because it runs nothing of the assistant's: the
document it writes is drawn in a frame of the operator's own browser with no network at all (no fetch, no request
of any kind, no navigation), so what it shows of a sensitive page cannot leave through it."""


class WebhookConfig(BaseModel):
    """One inbound webhook provider: how it is authenticated and where its events run."""

    secret: str = ""
    """HMAC-SHA256 secret (GitHub style ``X-Hub-Signature-256``) or bearer token; empty = the endpoint refuses."""
    scheme: Literal["github", "bearer"] = "bearer"
    session: str = ""
    """Session id (or title) the events run in; empty = a standing session named after the provider."""
    prompt: str = ""
    """What to do with an event; the flattened payload follows it."""
    enabled: bool = True
    deliver: Literal["session", "events"] = "session"
    """``session`` runs the event in its session as before; ``events`` only publishes it, for the
    projects' watches (a pull request, a CI result) to act on, and starts no run."""


class BoardConfig(BaseModel):
    wip_limit: int = Field(default=3, ge=1)
    """How many tasks one agent (a session with its subagents) may hold in 'doing' at once."""
    stale_hours: int = Field(default=6, ge=1)
    """A 'doing' task whose session has been quiet this long is handed back to 'todo'."""


class PeersConfig(BaseModel):
    max_depth: int = Field(default=3, ge=1)
    """How many AskPeer or SendMessageToThread hops may chain (a peer asking a peer …) before the call is refused."""
    wait_timeout_minutes: int = Field(default=30, ge=1)


class EditBoardConfig(BaseModel):
    """Who is editing which file, for agents that share one folder (stores/edit_board.py)."""

    enabled: bool = True
    lease_seconds: int = Field(default=60, ge=5)
    """How long one edit keeps a file marked as the agent's; every further edit extends it. Long
    enough to cover the pause between two edits of one change, short enough that a file somebody
    left is not reported for long after."""
    reshow_minutes: int = Field(default=45, ge=1)
    """How long an agent is not shown the same note again. A compaction may fold the first one away,
    and after this long the agent may well have lost it."""


class SubagentModels(BaseModel):
    """Which presets a session's helpers may run on, unless the session chooses for itself
    (:mod:`daedalus.host.subagent_models`)."""

    mode: Literal["all", "session", "chosen"] = "all"
    """``all`` is every preset that can run; ``session`` only the leader's own model; ``chosen`` the list below."""
    presets: list[str] = Field(default_factory=list)
    """For ``chosen``. A preset deleted later drops out of it rather than making the setting invalid."""
    effort: TaskEffort = ""
    """How hard a subagent thinks, whichever of these presets it runs on. Empty is the model preset's own thinking and effort."""


class SubagentsConfig(BaseModel):
    models: SubagentModels = Field(default_factory=SubagentModels)
    max_active: int = Field(default=10, ge=1, le=32)
    """Running subagents one leader may have at a time. Settings → Limits edits it, and the next
    SubAgent call reads the new value. Four turned out too few for a leader fanning one task out, and
    past about thirty-two the machine, not the cap, is what stops them."""
    wait_timeout_minutes: int = Field(default=30, ge=1)
    linger_remind_minutes: int = Field(default=30, ge=0)
    """How long a finished subagent sits idle before its leader is asked, once, whether it still needs
    it. A helper used a minute ago is between jobs, not forgotten; one left for half an hour usually is,
    and kept helpers otherwise pile up in a session for weeks."""
    quick_models: list[str] = Field(default_factory=list)
    """The presets QuickAgent may run on, the first being the one it takes when the call names none.
    Empty turns the tool off: a quick agent is only worth its call on a model that is fast and cheap,
    and which ones are is the operator's to say. A session may choose its own list."""
    quick_effort: TaskEffort = ""
    """How hard a quick agent thinks. Empty is the model preset's own thinking and effort."""
    quick_wait_minutes: int = Field(default=15, ge=1, le=120)
    """How long a QuickAgent call waits before it stops the helper and returns what it had done. The
    leader's turn is held for the whole call, so it is shorter than a subagent's wait. Time the helper
    spends waiting for the operator in the browser does not count against it."""
    operator_wait_minutes: int = Field(default=10, ge=1, le=60)
    """How long a quick agent waits, inside its tool call, for the operator to do in the browser what
    only they may (a CAPTCHA, a sign-in, a payment, the move into their Chrome). Past it the request is
    withdrawn and the helper wraps up with what it has: the leader is held for the whole wait, and an
    operator away from the screen would otherwise hold it for good."""


class StaffConfig(BaseModel):
    """The named members of a project's team: how much of them is kept, and how their signals are paced."""

    notes_max_chars: int = Field(default=8000, ge=500)
    """What a staff member carries from one session to the next. Past it the oldest lines go: notes
    are read at the start of every session, so an unbounded file would slowly become the whole prompt."""
    launch_stagger_seconds: int = Field(default=5, ge=0)
    """The gap between two launches of one project, so a queue that frees six slots at once does not
    start six processes in the same second."""
    silence_minutes: int = Field(default=10, ge=1)
    """A working staff member with no signal for this long is shown as silent rather than working."""
    ask_escalate_minutes: int = Field(default=10, ge=1)
    """A request left with the orchestrator this long goes to the operator: a blocked worker must not
    wait on a model that is itself failing."""
    read_default_chars: int = Field(default=4000, ge=200)
    read_max_chars: int = Field(default=16000, ge=1000)
    report_summary_chars: int = Field(default=300, ge=40)
    signal_write_seconds: int = Field(default=5, ge=0)
    """The least time between two writes of a staff session's last signal. Every event of a busy
    session is a signal, and a row rewritten on each one is write load that tells nobody anything new."""


class DispatcherConfig(BaseModel):
    """The main orchestrator: the one session that hands the operator's requests to projects."""

    preset: str = ""
    """Its model preset; empty is a mid-tier preset (:meth:`RuntimeConfig.middle_preset`). It routes and
    follows, which a mid-tier model does as well as the strongest, and it runs on every report."""
    effort: TaskEffort = ""
    """How hard the main orchestrator thinks. Empty is the model preset's own thinking and effort."""
    batch_seconds: int = Field(default=10, ge=1, le=600)
    """Reports on dispatches arriving together are told in one turn."""
    max_wakes_per_hour: int = Field(default=20, ge=1)
    stalled_minutes: int = Field(default=30, ge=5, le=24 * 60)
    """An open dispatch with nothing happening on it this long, while nobody in its project works, is stalled."""
    state_max_chars: int = Field(default=4000, ge=1000, le=20_000)
    max_iterations: int = Field(default=20, ge=5)
    """Model calls in one of its turns: it routes and ends its turn."""
    usd_per_run: float | None = Field(default=None, ge=0)
    container_roots: list[str] = Field(default_factory=list)
    """Where ``CreateProject`` may find or make a container folder. Empty: the folders that already
    hold container projects (the parents of their folders), which are the mounts the operator set up."""


class OrchestratorConfig(BaseModel):
    """A project's orchestrator: which model it runs by default, how its wake-ups are batched, and what bounds a turn."""

    preset: str = ""
    """The model preset of a project orchestrator whose project names none; empty is the strongest
    preset (:meth:`RuntimeConfig.strongest_preset`). A project's own choice overrides it."""
    effort: TaskEffort = ""
    """How hard a project orchestrator thinks when its project chose no effort of its own. Empty is the model preset's own thinking and effort."""
    batch_seconds: int = Field(default=20, ge=1, le=600)
    """Routine events wait this long after the first of them, so one wake-up carries several."""
    batch_max_lines: int = Field(default=30, ge=5, le=200)
    """Lines of one wake-up batch; the rest is counted, and the team and board say what they were."""
    state_max_chars: int = Field(default=8000, ge=1000, le=40_000)
    """The project state re-sent at every turn. It is paid for on every turn, so it is bounded."""
    max_iterations: int = Field(default=40, ge=5)
    """Model calls in one orchestrator turn. It hands work over and ends its turn; forty is a lot of that."""
    usd_per_run: float | None = Field(default=None, ge=0)
    """Spend cap of one orchestrator turn; ``None`` is ``limits.usd_per_run``."""
    max_wakes_per_hour: int = Field(default=30, ge=1)
    """Past this, routine batches wait for the next hour and the operator is told; urgent ones still go."""
    default_concurrency: int = Field(default=1, ge=1)
    """How many staff of a project work at once when the operator first switches its orchestrator on."""
    default_concurrency_cap: int = Field(default=10, ge=1)
    """The ceiling the orchestrator may raise that to, when first switched on; the operator moves it."""
    max_concurrency_cap: int = Field(default=32, ge=1)
    """The most any project's ceiling may be set to."""
    wakeups_max: int = Field(default=20, ge=1, le=200)
    """Wake-ups one project may hold at once, whoever set them."""
    wake_cron_min_minutes: int = Field(default=10, ge=1, le=1440)
    """The shortest gap a recurring wake-up may have. A fired wake-up is urgent and passes the hourly
    cap, so this is what keeps a cron from buying a turn every minute."""
    explore_usd_per_attempt: float = Field(default=1.0, gt=0, le=100)
    """What an exploration reserves for each of its attempts when the orchestrator names no budget of
    its own. The whole reservation is held against the project's goal budget until the attempts are
    done, so an exploration the budget cannot cover is refused before anything starts."""
    explore_deadline_minutes: int = Field(default=120, ge=5, le=1440)
    """How long an exploration's attempts may work before the orchestrator is asked to choose among
    what has reported; the ones still working are stopped then."""


class WatchesConfig(BaseModel):
    """What bounds a project's watches ("when X, do Y"), so none can cost more than it is worth."""

    tick_seconds: int = Field(default=30, ge=5, le=600)
    """How often silences are measured and the watched folders' branches are due for a look."""
    git_poll_seconds: int = Field(default=60, ge=15, le=3600)
    """How often a folder named by a commit watch has its branch heads read; only those folders are read."""
    min_cooldown_seconds: int = Field(default=60, ge=10, le=86_400)
    """The shortest time a watch may be set to wait between two fires."""
    max_fires_per_hour: int = Field(default=12, ge=1, le=120)
    """Past this a watch switches itself off and the journal says so: a watch whose action causes its
    own event would otherwise go round for as long as the cooldown lets it."""
    max_per_project: int = Field(default=50, ge=1, le=500)
    regex_max_chars: int = Field(default=200, ge=10, le=1000)


class HarnessConfig(BaseModel):
    """Command-line agents as staff: how long to wait on them, and how carefully to type into them."""

    no_signal_after_s: int = Field(default=300, ge=30, le=3600)
    """A working session with neither a structured signal nor terminal output for this long has its
    screen checked; what the screen cannot settle is shown as silent, never as failed."""
    reconcile_gap_ms: int = Field(default=1500, ge=200, le=10_000)
    """Between the two screen readings that must agree before a turn end is inferred from the screen."""
    idle_settle_s: int = Field(default=60, ge=5, le=3600)
    """A session shown working whose CLI has sent no signal for this long has its screen read, output
    or not; an idle prompt read twice the same ends the turn. A missed turn end otherwise waited for
    ``no_signal_after_s`` of a silent terminal, which a status line that redraws never gives, and a
    member sat "working" at an empty prompt with its next task queued behind a turn long over."""
    ready_timeout_s: float = Field(default=30.0, ge=5, le=600)
    """How long a launched CLI may take to say it is ready before the session is shown as failed,
    with the screen it was stuck on; the terminal is left running for the operator to look at."""
    ready_poll_ms: int = Field(default=300, ge=50, le=5000)
    """How often the readiness gate reads the screen for a dialog it answers."""
    ack_timeout_s: float = Field(default=8.0, ge=1, le=120)
    """How long a submitted message may go unacknowledged before it is looked for on screen and in
    the transcript."""
    enter_retries: int = Field(default=3, ge=0, le=5)
    """Enters sent again when the composer still holds the message. Never more: a message that is
    neither in the composer nor in the transcript is reported failed, not resent."""
    submit_settle_ms: int = Field(default=1000, ge=100, le=10_000)
    """How long after an Enter the composer may still hold the message before that Enter counts as
    lost and another is sent. Each retry waits twice as long as the one before it: a TUI that is
    slow to take a prompt is given longer, never flooded with Enters."""
    paste_confirm_s: float = Field(default=30.0, ge=1, le=300)
    """How long a pasted message may take to show in the composer before it is reported as not
    arrived. A TUI that has sat idle for a while, or runs on a loaded machine, has drawn a large
    paste seconds late; the delivery gave up at five, pressed no Enter, and the message sat unsent in
    the prompt with its receipt saying it never arrived."""
    enter_delay_base_ms: int = Field(default=400, ge=0, le=5000)
    enter_delay_per_kib_ms: int = Field(default=60, ge=0, le=1000)
    enter_delay_max_ms: int = Field(default=2000, ge=0, le=10_000)
    """The pause between a paste and its Enter grows with the paste, up to this: a TUI still reading
    a large paste takes an early Enter as part of it."""
    paste_chunk_bytes: int = Field(default=4096, ge=256, le=65_536)
    pointer_threshold_bytes: int = Field(default=16_384, ge=1024, le=1 << 20)
    """A message longer than this goes as a file in the launch directory with a one-line pointer:
    TUIs collapse, truncate or choke on large pastes."""
    interrupt_timeout_s: float = Field(default=15.0, ge=1, le=300)
    answer_confirm_s: float = Field(default=5.0, ge=0.5, le=60)
    """How long an answer typed into a dialog may take to show its effect before it counts as not
    delivered and the operator is asked to answer in the terminal."""
    ask_hold_s: int = Field(default=300, ge=10, le=3600)
    """How long a staff member's question to the orchestrator is held open before the tool returns
    "pending" and the answer, when it comes, is delivered as a message instead."""
    report_hold_s: int = Field(default=15, ge=1, le=120)
    """How long a Report waits for the team's word on it ("commit first" is one). A CLI's own timeout
    on a tool call is set above this and above ``ask_hold_s``."""
    permission_hold_s: int = Field(default=300, ge=0, le=3600)
    """How long a CLI's own permission or question is held open at its hook for an answer from the
    app or the orchestrator. The CLI's dialog is on screen meanwhile where it draws one, so the
    operator can answer there as well; 0 answers only on screen."""
    team_hello_s: float = Field(default=30.0, ge=1, le=600)
    """How long after a CLI is ready its team tools may take to say they loaded before the member is
    shown with its team tools not connected."""
    stop_grace_s: float = Field(default=10.0, ge=0, le=120)
    """Between asking a CLI to exit and killing its terminal."""
    outage_retry_attempts: int = Field(default=6, ge=0, le=20)
    """Turns a member's CLI is given again, in a row, after its provider or its account refused one
    (a usage limit, a rate limit, an overloaded service); 0 leaves such a turn failed."""
    outage_retry_base_s: float = Field(default=30.0, ge=0.1, le=3600)
    """The wait before the first of those when the CLI named no reset; it doubles each time up to
    ``outage_retry_max_s``."""
    outage_retry_max_s: float = Field(default=600.0, ge=0.1, le=86_400)
    quota_wait_max_h: float = Field(default=192.0, ge=1, le=744)
    """The longest a member waits for a usage window the CLI said resets later: a weekly window can
    be days away, and a reset further out than this is taken for a misreading and not waited for."""
    idle_suspend_minutes: int = Field(default=20, ge=0, le=1440)
    """A command-line member idle this long, with nothing assigned, asked or on its way to it, has
    its CLI stopped and its native session kept; the next message or assignment launches it again on
    that session. Each idle CLI holds hundreds of megabytes, and the provider's prompt cache has
    usually expired by then anyway. 0 never suspends."""
    catalog_ttl_s: int = Field(default=21_600, ge=300)
    """How often each environment is looked at again for what is installed, signed in, and which
    agents and models each CLI offers. Never an update: a version changes only when the operator asks."""
    latest_ttl_s: int = Field(default=21_600, ge=300)
    """How long a known latest version is trusted before the release feeds are asked again."""
    update_timeout_s: int = Field(default=600, ge=60, le=3600)
    """A CLI's own updater, or npm installing a newer version, is given this long."""
    install_timeout_s: int = Field(default=900, ge=60, le=3600)
    """An install runs in a terminal the operator can watch; past this it is reported as failed and
    the terminal is left for the operator to read."""
    allow_untested: bool = True
    """Launch a CLI whose version is outside the adapter's tested range, when its self-check passed."""
    self_check_model_turn: bool = True
    """The self-check after an update sends one tiny prompt on the cheapest model, which costs a few
    tokens of the subscription and is the only proof that a prompt still gets through."""
    opencode_port_range: str = Field(default="18300-18399", pattern=r"^\d{4,5}-\d{4,5}$")
    """Loopback ports OpenCode's embedded server may take, one per launch."""
    max_output_tokens: int = Field(default=64_000, ge=0, le=1_000_000)
    """The output-token ceiling of one model call handed to OpenCode
    (``OPENCODE_EXPERIMENTAL_OUTPUT_TOKEN_MAX``) and Claude Code (``CLAUDE_CODE_MAX_OUTPUT_TOKENS``).
    Their defaults of about 32 k cut a large file written in one call; 0 leaves each CLI its own."""

    @field_validator("opencode_port_range")
    @classmethod
    def _outside_reserved_ports(cls, value: str) -> str:
        # The agent hands 8100–8119 to its own preview servers and 8120–8139 to container terminals'
        # servers; an OpenCode server on one of those would take a port someone else was promised.
        low, high = (int(part) for part in value.split("-"))
        if not 1024 <= low <= high <= 65535:
            raise ValueError("a port range is low-high within 1024-65535")
        if low <= 8139 and high >= 8100:
            raise ValueError("the range must stay clear of 8100-8139")
        return value


class DiskConfig(BaseModel):
    """The disk guard: how big a workspace may grow before its agent and the operator hear of it,
    how little free disk is too little, and which throwaway directories are swept once they go stale.

    A single session once filled the host disk with hundreds of full repository copies made for
    experiments and never deleted; nothing in the installation looked at the sizes. The guard
    measures every top-level directory under the workspaces root (a session's home or a managed
    project folder) and says so once per threshold crossed, not once per measurement."""

    check_minutes: int = Field(default=15, ge=1)
    """How often the guard looks. A workspace whose owner has not run since its last measurement and
    which was well under the limit is measured again only every ``idle_recheck_hours``."""
    idle_recheck_hours: int = Field(default=6, ge=1)
    workspace_soft_limit_gb: float = Field(default=20.0, ge=0)
    """The size, in decimal gigabytes, past which a workspace's agent is asked to clean up and the
    operator is told; told again at twice the size. 0 turns the per-workspace warning off. It is the
    default only: the operator can give one workspace a limit of its own, or none, in its Disk usage."""
    min_free_gb: float = Field(default=20.0, ge=0)
    """Free space on the workspaces volume below which the operator is told, whoever filled it."""
    min_free_percent: float = Field(default=5.0, ge=0, le=100)
    """The same as a share of the volume; whichever of the two is crossed first counts."""
    cleanup_after_days: int = Field(default=7, ge=0)
    """A throwaway directory nothing inside has changed in for this long is deleted. 0 = never."""
    throwaway_patterns: list[str] = Field(default_factory=lambda: [
        "scratch*", "_scratch*", "*-scratch", "*_scratch", "tmp", ".tmp*",
        ".uv-cache", "_uvcache", ".uvcache*", "_uv-cache", ".npm-cache", ".pip-cache",
    ])
    """Directory names (shell patterns) taken for throwaway. Only directories inside a workspace
    under the managed root match, never one holding a file git tracks."""
    walk_max_entries: int = Field(default=2_000_000, ge=1000)
    """The most directory entries one measurement of one workspace may visit; past it the size is
    reported as a lower bound. It is what keeps a pass over a runaway workspace bounded."""


class LoopsConfig(BaseModel):
    """Loop agents: a session woken up for one standing task, on an interval or when it asks."""

    min_interval_seconds: int = Field(default=60, ge=10)
    """The shortest cadence a loop may run at, and the floor for a delay the agent picks."""
    max_delay_seconds: int = Field(default=7 * 24 * 3600, ge=60)
    """The longest delay a dynamically paced loop may ask for."""
    tick_seconds: int = Field(default=20, ge=5)
    """How often due loops are looked for."""


class OpsConfig(BaseModel):
    """Operational thresholds: boot-loop guard, delivery ledger, doctor."""

    boot_loop_window_minutes: int = Field(default=10, ge=1)
    boot_loop_threshold: int = Field(default=3, ge=2)
    """Unclean boots inside the window after which boot recovery is skipped once."""
    delivery_max_attempts: int = Field(default=3, ge=1)
    delivery_max_age_hours: int = Field(default=24, ge=1)
    delivery_keep_days: int = Field(default=7, ge=1)
    events_keep_per_run: int = Field(default=300, ge=10)
    """Core events kept per finished run (the transcript is the record; events feed the live view)."""
    events_keep_days: int = Field(default=7, ge=1)
    """Age past which a finished run's events are dropped. Per-run trimming bounds a run, not the table:
    runs accumulate for as long as the installation does."""
    events_max_rows: int = Field(default=100_000, ge=1000)
    """Hard ceiling on the event log, whatever the age sweep left."""
    db_maintenance_minutes: int = Field(default=60, ge=5)
    """How often the event sweep and the incremental vacuum run."""
    doctor_min_free_gb: float = Field(default=1.0, ge=0)
    doctor_workspaces_warn_gb: float = Field(default=20.0, ge=0)
    doctor_stale_snapshot_hours: int = Field(default=24, ge=1)
    doctor_probe_timeout_seconds: float = Field(default=6.0, ge=1)
    checkpoint_max_gb: float = Field(default=2.0, ge=0)
    """Workspaces larger than this are not snapshotted (revert then restores the history only)."""
    checkpoint_keep_days: int = Field(default=30, ge=1)
    """Age past which a workspace snapshot is dropped. Nothing bounded the stores before: they grew
    for as long as the installation did."""
    checkpoint_total_max_gb: float = Field(default=2.0, ge=0)
    """Ceiling on every snapshot store together; over it, the oldest go first. 0 = no size bound."""
    checkpoint_keep_last: int = Field(default=50, ge=1)
    """Snapshots every session keeps whatever the two bounds say, so the undo the operator reaches
    for cannot be taken away by a store somebody else filled."""
    learning_digest_days: int = Field(default=7, ge=1)
    learning_repeat_threshold: int = Field(default=3, ge=2)
    """A failure or an ask seen this many times in a digest window becomes an improvement candidate."""
    provider_retry_max_attempts: int = Field(default=6, ge=0)
    """Runs driven again after the model provider failed one, in a row; 0 leaves a failed run failed."""
    provider_retry_base_seconds: float = Field(default=30.0, ge=1)
    """The wait before the first of those attempts; it doubles each time up to ``provider_retry_max_seconds``."""
    provider_retry_max_seconds: float = Field(default=600.0, ge=1)
    settle_wait_seconds: float = Field(default=180.0, ge=1)
    """How long anything that rewrites a session waits for the last turn's snapshot before it gives
    up and says so. A snapshot is a commit into the workspace; a network mount can make it slow, but
    a wait with no bound is a session wedged with nothing on the screen to say why."""
    shutdown_grace_seconds: float = Field(default=20.0, ge=0)
    """How long a shutdown gives the housekeeping of a run that has just ended — the snapshot and the
    handover to the other fronts — before it is cancelled. 0 cancels at once, which loses them."""
    app_events_keep_days: int = Field(default=7, ge=1)
    """Age past which an event on the bus is dropped from its ring. A client or subscriber whose
    cursor is older than that is told to re-read its lists rather than replayed."""
    app_events_max_rows: int = Field(default=200_000, ge=1000)
    """Hard ceiling on the bus's ring, whatever the age sweep left."""
    event_subscriber_queue: int = Field(default=1024, ge=4)
    """Live events one subscriber may leave unread before it stops receiving them and reads what it
    missed from the ring instead. It bounds memory per subscriber; it never makes a publisher wait."""
    event_replay_max: int = Field(default=5000, ge=100)
    """Events a reconnecting client may be behind and still be caught up. Further behind, it is told
    to re-read its lists, which is cheaper than streaming it a day of history."""
    presence_ttl_seconds: float = Field(default=60.0, ge=5)
    """How long one window's report of what it shows counts. The app re-sends it every 20 s while
    visible, so a window that stopped reporting (a phone locked without a word) is away after this."""
    presence_grace_seconds: float = Field(default=5.0, ge=0)
    """How long a window still counts after its event stream dropped: long enough for a reconnect,
    far shorter than the report's own lifetime."""


MEMORY_CAP_MIN_GB = 0.25
"""The smallest cap in GB the daemon takes (its 256 MiB): below it a shell and a compiler cannot start."""


def memory_cap_request(value: str) -> dict[str, Any]:
    """``terminals.host_memory_cap`` as the daemon's ``memory.set_cap`` takes it: ``{"percent": 60}``,
    ``{"bytes": n}`` or ``{"unlimited": true}``. A ``ValueError`` for a value out of range."""
    if value == "none":
        return {"unlimited": True}
    if value.endswith("%"):
        percent = float(value[:-1])
        if not 1 <= percent <= 100:
            raise ValueError("a share of the machine's memory is between 1% and 100%")
        return {"percent": percent}
    gigabytes = float(value[:-1])
    if gigabytes < MEMORY_CAP_MIN_GB:
        raise ValueError(f"the cap is at least {MEMORY_CAP_MIN_GB} GB")
    return {"bytes": int(gigabytes * (1 << 30))}


class TerminalsConfig(BaseModel):
    """Terminals: real shells and CLI programs run by a terminal daemon per environment."""

    running_cap: int = Field(default=20, ge=1)
    """Terminals that may run at once across the whole machine, both environments together. It has
    no upper bound on purpose: the load estimate warns when a value is more than the machine can
    carry, and the operator decides. An agent's launch waits for a free place; the operator may go
    past it after confirming."""
    ring_bytes: int = Field(default=8 << 20, ge=1 << 20, le=64 << 20)
    """Output each terminal keeps for a late reader or a reattaching browser."""
    snapshot_scrollback_lines: int = Field(default=2000, ge=0, le=10_000)
    input_idle_ms: int = Field(default=10_000, ge=0, le=600_000)
    """How long an agent's write waits after the last human keystroke, so it never lands mid-word."""
    kill_grace_ms: int = Field(default=2000, ge=0, le=30_000)
    """Between the hang-up and the kill when a terminal is ended."""
    exited_retention_hours: int = Field(default=72, ge=1)
    """How long an ended terminal's row, with its last screen, stays listed."""
    audit_retention_days: int = Field(default=90, ge=1)
    ticket_ttl_seconds: int = Field(default=30, ge=5, le=300)
    shell: str = ""
    """The program a shell terminal runs; empty = the environment's login shell."""
    preview_poll_ms: int = Field(default=3000, ge=500)
    """How often the Terminals screen refreshes its previews while it is visible."""
    agent_launch_wait_seconds: float = Field(default=600.0, ge=0)
    """How long an agent's launch waits in line for a free place under the cap before it gives up."""
    agent_reads_host: bool = False
    """Whether a session's agent may read the host terminals of its own session. Off by default: a
    host terminal is the operator's own machine, where a screen can hold what was never meant for a
    model — a password prompt's surroundings, another project's secrets."""
    host_memory_cap: str = Field(default="60%", pattern=r"^(none|\d{1,3}(\.\d+)?%|\d{1,5}(\.\d+)?G)$")
    """The memory every program run on the host through its terminal daemon may use together: a share
    of the machine's memory ("60%"), a size in GB ("24G"), or "none". At the cap the kernel kills the
    largest of those programs, not the server: eight agents building a Rust workspace at once once
    filled a server's memory and froze every service on it for an hour. The daemon is sent it at
    every connection and whenever it changes (see :func:`memory_cap_request`)."""

    @field_validator("host_memory_cap")
    @classmethod
    def _memory_cap_in_range(cls, value: str) -> str:
        memory_cap_request(value)
        return value


class PagesConfig(BaseModel):
    """Custom pages: the operator's own screens, kept as files in the state volume and served at
    ``/pages/<slug>/``. The caps exist only so a runaway writer cannot fill the disk; they are never
    meant to shape what a page may be, so they are generous and 0 lifts each one entirely."""

    max_page_bytes: int = Field(default=2 << 30, ge=0)
    """The most one page's draft may hold, all files together. 0 = no limit."""
    max_files: int = Field(default=0, ge=0)
    """The most files one page's draft may hold. 0 = no limit."""
    keep_versions: int = Field(default=20, ge=1)
    """Published versions kept per page for rollback; older ones are deleted at the next publish.
    The live version is always kept, whatever its age."""
    storage_value_max_bytes: int = Field(default=0, ge=0)
    """The largest value a page may keep under one key of its storage. 0 = no limit."""


class BrowserRuleConfig(BaseModel):
    """An operator's rule about sensitive browser actions on one site: ``allow`` lets the kinds named
    through without asking, ``deny`` refuses them, ``ask`` asks where nothing else would."""

    domain: str = Field(min_length=1, max_length=253)
    """A host (``shop.example.com``) or every host under one (``*.example.com``)."""
    kinds: list[Literal["credentials", "purchase", "send", "destroy", "accept", "upload", "cross_origin_post", "submit"]] = Field(default_factory=list)
    """Empty = every kind."""
    action: Literal["allow", "ask", "deny"] = "deny"
    note: str = ""


class BrowserUserConfig(BaseModel):
    """The operator's own Chrome as a browser the agent may be given (``[browser.user]``).

    Stricter than the agent's browser by default, because every site the operator is signed in to is
    one navigation away from it: the injection monitor and watch mode are on, and a request's response
    body (a logged-in API's answer is personal data) is refused unless the operator turns it on here.
    """

    enabled: bool = True
    """Whether a conversation may be switched to the operator's Chrome at all. Off hides the switch;
    the daemon and the extension are left as they are."""
    granted_sites: list[str] = Field(default_factory=list, max_length=200)
    """Sites (``example.com``, which covers its subdomains) the agent may open in the operator's Chrome
    in any conversation without asking. Every other site asks once per conversation."""
    monitor: bool = True
    """The injection monitor, for pages read in the operator's Chrome, whatever ``[browser]
    injection_monitor`` says for the agent's own browser."""
    watch: bool = True
    """Watch mode on the watched sites (``[browser] watch_domains``), in the operator's Chrome."""
    bodies: bool = False
    """Whether BrowserNetwork may read a response body there, and then only on a granted site."""
    read_only: bool = True
    """Whether a form the agent submits by POST there waits for the operator's approval, as a purchase
    does. Reading and moving between pages stay free; what a posted form does is filed under the
    operator's name (an application, a draft), whatever the agent meant to do."""
    close_tabs: bool = False
    """Whether the agent's tabs there are closed when its turn ends, unless it waits for the operator
    (a question, an approval, a handoff) or the operator holds the browser. Off by default: a turn
    often ends by asking the operator in plain words to check or confirm what is on the page, and
    closing the tabs then threw away the very page the agent had filled in for them."""

    @field_validator("granted_sites")
    @classmethod
    def _sites(cls, value: list[str]) -> list[str]:
        out: list[str] = []
        for item in value:
            site = item.strip().lower().strip(".")
            if site.startswith("*."):
                site = site[2:]
            if not site or not re.fullmatch(r"[a-z0-9.-]{1,253}", site) or "." not in site:
                raise ValueError(f"{item!r} is not a site like example.com")
            if site not in out:
                out.append(site)
        return out


class BrowserConfig(BaseModel):
    """The agent's browser: Chromium run by a browser daemon per environment."""

    env: Literal["auto", "container", "host"] = "auto"
    """Where an agent's browser runs: ``auto`` is the container's browser service where there is one
    and the operator's machine otherwise (a native installation)."""
    running_cap: int = Field(default=2, ge=1, le=32)
    """Browsers that may run at once in one environment. The host gives it to each daemon on every
    connection and whenever it changes, so it is the daemon's own limit; the load bar projects it."""
    idle_close_minutes: int = Field(default=10, ge=0, le=24 * 60)
    """A browser with no agent call, no person's input and nobody watching for this long is closed;
    its profile, and so its logins, stay on disk. 0 = never."""
    agent_wait_seconds: float = Field(default=60.0, ge=0, le=600)
    """How long an agent's BrowserOpen waits in line when every browser is busy before it gives up."""
    control_wait_seconds: float = Field(default=20.0, ge=0, le=60)
    """How long an agent's call waits for a person who holds the browser to give it back."""
    ticket_ttl_seconds: int = Field(default=30, ge=5, le=300)
    audit_retention_days: int = Field(default=90, ge=1)
    closed_retention_hours: int = Field(default=72, ge=1)
    """How long a closed group's row stays listed."""
    local_sites: Literal["services", "ask", "allow"] = "ask"
    """The other ports of the machine the agent runs on — the operator's local apps and the dev
    servers coding members start: ``services`` opens only the agent's own services ranges, ``ask``
    asks about each port, ``allow`` opens them all. The installation's own doors (the API, the key
    proxy, the daemons, the launcher) stay shut whatever it says."""
    lan_allow: list[str] = Field(default_factory=list)
    """Addresses or prefixes on the local network the browser may reach after a yes (the network wall
    asks about each; it never lets metadata addresses through). A link-local address is askable only
    when listed here."""
    lan_sites: Literal["listed", "ask"] = "ask"
    """The rest of the local network — a router's page, a printer, a NAS: ``listed`` refuses every
    private address outside ``lan_allow``, ``ask`` asks about each like a listed one, so an agent that
    needs one asks rather than meeting a refusal nobody can lift. A staff member's request goes to its
    orchestrator, which allows what the operator already allowed for the work and escalates the rest;
    anyone else's goes to the operator. A yes opens that host and port for the asking browser for an
    hour."""
    rules: list[BrowserRuleConfig] = Field(default_factory=list)
    """The operator's rules about sensitive actions by site. A rule never allows ``credentials``:
    typing into a sign-in is the operator's, however the site is trusted."""
    record_frames: bool = False
    """Whether a new browser records keyframes (one after every action, one every few seconds while
    the page changes) for the action log's replay. Each browser can be switched from its panel; the
    agent cannot switch it. The action log itself is always kept."""
    record_takeover: bool = False
    """Whether a recording goes on while the operator drives. Off: what a person does in the browser
    is not pictured, as what they type is never recorded."""
    record_retention_days: int = Field(default=7, ge=1, le=365)
    record_max_mb: int = Field(default=500, ge=10, le=100_000)
    """All the recorded keyframes of one environment together; past it the oldest go first."""
    watch_mode: bool = False
    """Watch mode: on the sites in ``watch_domains`` the agent acts only while the operator has the
    browser open and in view. Off by default; the list is there to switch on."""
    watch_domains: list[str] = Field(
        default_factory=lambda: [
            "mail.google.com",
            "outlook.live.com",
            "outlook.office.com",
            "*.mail.yahoo.com",
            "mail.yandex.ru",
            "e.mail.ru",
            "*.paypal.com",
            "online.sberbank.ru",
            "*.tbank.ru",
            "*.gosuslugi.ru",
            "*.gov.uk",
            "*.irs.gov",
        ],
        max_length=200,
    )
    """Hosts (``mail.example.com``) or everything under a domain (``*.example.com``) watch mode covers."""
    injection_monitor: bool = False
    """A small model reads the text of every page the agent opens on a site new to its session, before
    the agent does, and pauses the browser and asks the operator when the page looks like it is
    talking to the agent. Off by default: it costs a model call per new site."""
    injection_monitor_preset: str = ""
    """The model preset the monitor asks; empty = chosen by price (:mod:`daedalus.host.helper_models`),
    which is what reading one page for one word needs."""
    injection_monitor_effort: TaskEffort = ""
    """How hard the monitor's model thinks. Empty is no thinking, as a short helper call wants."""
    extract_preset: str = ""
    """The model preset ``BrowserText(query=…)`` reads a page with, part by part, to hand the agent
    only what it asked for; empty = chosen by price, as for the monitor. Its answer is
    fenced as page content: the model read the page, so it speaks for the page, not the operator."""
    extract_effort: TaskEffort = ""
    """How hard the reading model thinks. Empty is no thinking, as a short helper call wants."""
    point_clicks: bool = False
    """Whether the agent may click, hover or double-click at a point of the viewport rather than on a
    ref, for what the outline does not name (a canvas, a map). Off by default: a point is harder for
    the operator to read in the action log. The element found at the point is hit-tested and
    classified as a ref's would be, so a sensitive one is still asked about."""
    webgl_allow: Literal["ask", "software", "gpu"] = "gpu"
    """Which WebGL the agent may turn on in its own browser without asking (``BrowserOpen(webgl=…)``):
    ``ask`` asks the operator for either mode, ``software`` lets the CPU renderer through and asks
    for the GPU, ``gpu`` lets both through. Turning it off never asks. ``gpu`` by default, the
    operator's own choice: an agent that asked before every 3D page tested its scenes on the CPU at a
    few frames a second instead. The browser still starts with WebGL off until the agent asks for a mode,
    so a page it merely reads does not reach the GPU's driver. Guests have no browser tool at all. Either mode widens what a page
    can do in the browser's GPU process, which runs outside Chromium's sandbox in the container; the
    GPU mode needs the GPU passed into the browser service (``BROWSER_GPU_*`` in the env file)."""
    user: BrowserUserConfig = Field(default_factory=BrowserUserConfig)
    """The operator's own Chrome (``[browser.user]``)."""


NAV_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")
"""A built-in screen's name (``inbox``); a page is ``page:`` and its slug, in any script."""


def _nav_id(item: str) -> bool:
    """Whether ``item`` names a navigation destination: a screen, or ``page:<slug>`` (``page:dosing``).

    A page id the older, Latin-only rule accepted still passes, so a saved navigation never stops
    the settings from loading."""
    if item.startswith("page:") and is_page_slug(item[5:]):
        return True
    return bool(NAV_ID.match(item[5:] if item.startswith("page:") else item))
NAV_ICON = re.compile(r"^[a-z][a-z0-9-]{0,39}$")
NAV_LIST_MAX = 200


class NavigationConfig(BaseModel):
    """Where each destination of the app sits: pinned in the sidebar (the phone's drawer is that sidebar) or in its More launcher.

    Every list empty is the layout the app ships with. An id the app does not know (a page that was
    removed, a screen of an older build) is kept here and ignored where it is drawn, so removing a
    page never makes the saved navigation invalid. A malformed id is refused: the agent may write
    this section, and a typo that silently vanished would read as a change that did not take.
    """

    pinned: list[str] = Field(default_factory=list)
    """Pinned under New chat at the top of the sidebar, top to bottom. A built-in place not
    listed anywhere keeps its usual spot. A phone's drawer is the same sidebar, so it follows this list."""
    more: list[str] = Field(default_factory=list)
    """Items in the sidebar's More launcher, in order within their group."""
    hidden: list[str] = Field(default_factory=list)
    """Never shown, on any device. It wins over the two lists above."""
    icons: dict[str, str] = Field(default_factory=dict)
    """Item id → the name of a built-in icon to draw in place of its own."""

    @field_validator("pinned", "more", "hidden")
    @classmethod
    def _ids(cls, value: list[str]) -> list[str]:
        if len(value) > NAV_LIST_MAX:
            raise ValueError(f"at most {NAV_LIST_MAX} items")
        seen: list[str] = []
        for item in value:
            item = item.strip()
            if not _nav_id(item):
                raise ValueError(f"{item!r} is not a screen name or page:<slug>")
            if item not in seen:
                seen.append(item)
        return seen

    @field_validator("icons")
    @classmethod
    def _icons(cls, value: dict[str, str]) -> dict[str, str]:
        if len(value) > NAV_LIST_MAX:
            raise ValueError(f"at most {NAV_LIST_MAX} icons")
        for key, name in value.items():
            if not _nav_id(key):
                raise ValueError(f"{key!r} is not a screen name or page:<slug>")
            if not NAV_ICON.match(name):
                raise ValueError(f"{name!r} is not an icon name")
        return value


class HeartbeatConfig(BaseModel):
    """A periodic unattended check driven by the HEARTBEAT.md file on the state volume."""

    enabled: bool = False
    interval_minutes: int = Field(default=60, ge=5)
    active_hours: str = Field(default="08:00-23:00", pattern=r"^\d{2}:\d{2}-\d{2}:\d{2}$")
    """UTC window ``HH:MM-HH:MM`` in which heartbeats run; may wrap past midnight."""
    preset: str = ""
    """Model preset for heartbeat runs; empty = the default preset."""
    effort: TaskEffort = ""
    """How hard a heartbeat run thinks. Empty is the model preset's own thinking and effort."""
    max_runs_per_day: int = Field(default=24, ge=1)


class AgentSettingsConfig(BaseModel):
    """What the agent's SettingsChange may apply without asking, and how long a request waits for an answer.

    Everything else the agent may change goes to the operator as an Apply / Reject card. What it may
    never touch is not here at all: that list is code (``daedalus/host/agent_settings.py``), so no
    change through this section can widen it, and this section itself always waits for the operator.
    """

    auto_apply: list[str] = Field(default_factory=lambda: ["navigation", "answer_language", "compaction"])
    """Sections a change of the agent's applies at once, the operator told afterwards in the chat. The
    defaults change how things look and read, never what the agent may do or spend: the sidebar's
    pinned rows, the language of the answers, and when and how long the history is summarised."""
    proposal_hours: int = Field(default=24, ge=1, le=24 * 14)
    """How long a change waiting for the operator stays open; then it expires and the agent is told."""


class TelegramConfig(BaseModel):
    mode: TelegramMode | None = None
    """Where sessions live in Telegram. ``topics``: one forum topic per session in the bound
    supergroup. ``private``: every session lives in the operator's private chat, which is a window
    onto one of them at a time (/sessions, /use). Unset means the shape follows the installation —
    topics once a group was bound, the private chat otherwise."""
    forum_chat_id: int = 0
    """Supergroup with topics; 0 means "not bound yet"."""
    general_topic_id: int = 0
    status_edit_interval_seconds: float = 1.0
    status_edit_tiers: list[tuple[float, float]] = Field(default_factory=lambda: [(60, 1), (300, 2), (900, 5), (0, 10)])
    """``[[run age in seconds, multiplier], …]``: the status message is edited less often as a run ages
    (the last entry, age 0, applies beyond the previous one). Multiplies ``status_edit_interval_seconds``."""
    slow_tool_seconds: int = Field(default=60, ge=5)
    """A tool call running longer than this is marked as slow in the status message."""
    inbound_merge_window_seconds: float = 1.5
    photo_caption_wait_seconds: float = 8.0
    """A photo without a caption waits this long for the message that usually follows it (a voice note, the text)."""
    stale_after_seconds: int = Field(default=300, ge=0)
    """Messages older than this when received (queued while the bot was down) are acknowledged, not executed. 0 = off."""
    max_inbound_file_mb: int = Field(default=1500, ge=1)
    """Files larger than this are refused before download."""
    forward_unknown_commands: bool = True
    """``/anything`` that is not a bot command goes to the agent as text."""
    reactions: bool = True
    """React to the operator's messages with the run's state (👀 received, 🔥 done, 💔 failed)."""
    topic_status_emoji: bool = True
    """Prefix a session's topic name with its state (🟢 running, ❓ waiting, ✅ done, 💥 failed)."""
    verbosity: int = 1
    """0 = final answers only, 1 = tool summaries, 2 = everything."""
    streaming: bool = True
    """Stream the answer as a live draft (sendMessageDraft) while it is generated; private chats only."""
    draft_interval_seconds: float = 0.35

    def session_mode(self) -> TelegramMode:
        """The mode in force: the explicit choice, or topics for an installation that bound a group."""
        return self.mode or ("topics" if self.forum_chat_id else "private")


class RuntimeConfig(BaseModel):
    seeded: list[str] = Field(default_factory=list)
    """Seeds already applied to this file (``claude-subscription`` …). A seed adds a provider or presets once;
    listed here it is never applied again, so what the operator removes stays removed."""
    model: ModelConfig = Field(default_factory=ModelConfig)
    presets: dict[str, ModelPresetConfig] = Field(default_factory=dict)
    """Named models keyed by id. Empty on a fresh install: a provider endpoint is not a model, and
    which model to run — and pay for — is the operator's to pick. The app asks for one at first login
    (Settings → Models and providers → Add a model); ``deploy/config.example.toml`` shows the shape of an entry."""
    providers: dict[str, ProviderConfig] = Field(
        default_factory=lambda: {
            "deepseek": ProviderConfig(kind="deepseek", base_url=keyproxy_base() + "/deepseek"),
            "openrouter": ProviderConfig(kind="openrouter", base_url=keyproxy_base() + "/openrouter"),
            "vllm": ProviderConfig(kind="vllm", base_url=""),
            "grok": ProviderConfig(kind="openai_compat", base_url=keyproxy_base() + "/grok/v1", timeout_seconds=900.0, pricing={"grok": {"input": 0.0, "output": 0.0, "cache_hit": 0.0}}),
            "codex": ProviderConfig(kind="openai_compat", base_url=keyproxy_base() + "/codex/v1", timeout_seconds=900.0, pricing={"gpt": {"input": 0.0, "output": 0.0, "cache_hit": 0.0}}),
            "claude": ProviderConfig(kind="openai_compat", base_url=keyproxy_base() + "/claude/v1", timeout_seconds=900.0, pricing={"claude": {"input": 0.0, "output": 0.0, "cache_hit": 0.0}}),
            "opencode": ProviderConfig(kind="opencode", name="OpenCode Go", base_url=keyproxy_base() + "/opencode", timeout_seconds=900.0, billing="subscription"),
            "opencode_zen": ProviderConfig(kind="opencode", name="OpenCode Zen", base_url=keyproxy_base() + "/opencode_zen", timeout_seconds=900.0),
            "openai": ProviderConfig(kind="openai_compat", name="OpenAI API", base_url=keyproxy_base() + "/openai"),
            "anthropic": ProviderConfig(kind="openai_compat", base_url=keyproxy_base() + "/anthropic"),
            "zai": ProviderConfig(name="Z.AI API", base_url=keyproxy_base() + "/zai"),
            "zai_coding": ProviderConfig(name="Z.AI Coding Plan", base_url=keyproxy_base() + "/zai_coding", billing="subscription"),
            "minimax": ProviderConfig(name="MiniMax API", base_url=keyproxy_base() + "/minimax"),
            "minimax_plan": ProviderConfig(name="MiniMax Token Plan", base_url=keyproxy_base() + "/minimax_plan", billing="subscription"),
            "moonshot": ProviderConfig(name="Moonshot AI API", base_url=keyproxy_base() + "/moonshot"),
            "kimi_coding": ProviderConfig(name="Kimi Code", base_url=keyproxy_base() + "/kimi_coding", billing="subscription"),
        }
    )
    prompt: PromptConfig = Field(default_factory=PromptConfig)
    vision: VisionConfig = Field(default_factory=VisionConfig)
    tools: ToolsConfig = Field(default_factory=ToolsConfig)
    mcp: McpConfig = Field(default_factory=McpConfig)
    self_change: SelfChangeConfig = Field(default_factory=SelfChangeConfig)
    limits: LimitsConfig = Field(default_factory=LimitsConfig)
    balance: BalanceConfig = Field(default_factory=BalanceConfig)
    scheduler: SchedulerConfig = Field(default_factory=SchedulerConfig)
    notifications: NotificationsConfig = Field(default_factory=NotificationsConfig)
    compaction: CompactionConfig = Field(default_factory=CompactionConfig)
    memory: MemoryConfig = Field(default_factory=MemoryConfig)
    policy: PolicyConfig = Field(default_factory=PolicyConfig)
    action_rules: ActionRulesConfig = Field(default_factory=ActionRulesConfig)
    hooks: HooksConfig = Field(default_factory=HooksConfig)
    heartbeat: HeartbeatConfig = Field(default_factory=HeartbeatConfig)
    ops: OpsConfig = Field(default_factory=OpsConfig)
    disk: DiskConfig = Field(default_factory=DiskConfig)
    asr: AsrConfig = Field(default_factory=AsrConfig)
    stt: SttConfig = Field(default_factory=SttConfig)
    companion: CompanionConfig = Field(default_factory=CompanionConfig)
    assist: AssistConfig = Field(default_factory=AssistConfig)
    atlas: AtlasConfig = Field(default_factory=AtlasConfig)
    goal: GoalConfig = Field(default_factory=GoalConfig)
    translation: TranslationConfig = Field(default_factory=TranslationConfig)
    board: BoardConfig = Field(default_factory=BoardConfig)
    peers: PeersConfig = Field(default_factory=PeersConfig)
    edit_board: EditBoardConfig = Field(default_factory=EditBoardConfig)
    subagents: SubagentsConfig = Field(default_factory=SubagentsConfig)
    staff: StaffConfig = Field(default_factory=StaffConfig)
    orchestrator: OrchestratorConfig = Field(default_factory=OrchestratorConfig)
    dispatcher: DispatcherConfig = Field(default_factory=DispatcherConfig)
    watches: WatchesConfig = Field(default_factory=WatchesConfig)
    harness: HarnessConfig = Field(default_factory=HarnessConfig)
    loops: LoopsConfig = Field(default_factory=LoopsConfig)
    terminals: TerminalsConfig = Field(default_factory=TerminalsConfig)
    browser: BrowserConfig = Field(default_factory=BrowserConfig)
    navigation: NavigationConfig = Field(default_factory=NavigationConfig)
    pages: PagesConfig = Field(default_factory=PagesConfig)
    webhooks: dict[str, WebhookConfig] = Field(default_factory=dict)
    telegram: TelegramConfig = Field(default_factory=TelegramConfig)
    agent_settings: AgentSettingsConfig = Field(default_factory=AgentSettingsConfig)
    answer_language: str = "auto"
    """"auto" answers in the language of the request; otherwise a language name."""
    answer_style: Literal["rich", "plain"] = "rich"
    """How answers are shaped: ``rich`` reaches for the blocks the app draws (cards, figures, a timeline,
    a chart, a flow) wherever the content fits one; ``plain`` keeps to ordinary Markdown. See
    :mod:`daedalus.host.answer_style`."""

    @property
    def has_model(self) -> bool:
        """Whether anything can run at all. False on a fresh install until the operator adds a model."""
        return bool(self.presets)

    def openrouter_route(self, provider_id: str, model: str) -> tuple[str, ...]:
        """The OpenRouter providers a call of ``model`` on this endpoint is limited to; empty for no limit."""
        for preset in self.presets.values():
            if preset.provider == provider_id and preset.model == model and preset.openrouter_providers:
                return tuple(preset.openrouter_providers)
        return ()

    def default_preset(self, preset_id: str | None = None) -> tuple[str, ModelPresetConfig] | None:
        """The named preset, the default one, or None when the table is empty.

        The form for everything that only shows a model — a list, a settings line, a status chip.
        Use :meth:`preset` where the caller genuinely needs one and cannot go on without it.
        """
        if preset_id and preset_id in self.presets:
            return preset_id, self.presets[preset_id]
        if self.model.preset in self.presets:
            return self.model.preset, self.presets[self.model.preset]
        if self.presets:
            first = next(iter(self.presets))
            return first, self.presets[first]
        return None

    def preset(self, preset_id: str | None = None) -> tuple[str, ModelPresetConfig]:
        """The named preset, or the default one when the id is empty/unknown.

        Raises :class:`NoModelConfigured` when there is no model at all; its message is the one the
        operator reads, so it may be handed straight to a chat reply or an HTTP body.
        """
        found = self.default_preset(preset_id)
        if found is None:
            raise NoModelConfigured
        return found

    def strongest_preset(self) -> str | None:
        """The preset most likely to be the strongest model, for work that is judgement rather than typing.

        The host cannot know which model is stronger, and prices say little when several models are
        on a subscription. What a preset does say is how hard it is asked to think and how much it
        may hold: the highest reasoning effort with thinking on wins, then the larger window, then the
        longer reply, and a tie goes to the default preset, then to the order of the table. It is a
        guess the operator corrects once, in Settings → Models and providers.
        """
        if not self.presets:
            return None
        effort = {name: rank for rank, name in enumerate(REASONING_EFFORTS)}
        order = list(self.presets)

        def strength(pid: str) -> tuple[int, int, int, int, int, int]:
            p = self.presets[pid]
            return (int(p.thinking), effort.get(p.reasoning_effort, 0), p.context_window, p.max_output_tokens, int(pid == self.model.preset), -order.index(pid))

        return max(order, key=strength)

    def middle_preset(self) -> str | None:
        """A preset in the middle of the table by the same measure as :meth:`strongest_preset`: for
        work that is routing and following rather than judgement, where the strongest is waste. With
        two presets the weaker one; with one, that one."""
        if not self.presets:
            return None
        strongest = self.strongest_preset()
        effort = {name: rank for rank, name in enumerate(REASONING_EFFORTS)}
        order = list(self.presets)

        def strength(pid: str) -> tuple[int, int, int, int, int]:
            p = self.presets[pid]
            return (int(p.thinking), effort.get(p.reasoning_effort, 0), p.context_window, p.max_output_tokens, -order.index(pid))

        ranked = sorted(order, key=strength)
        if len(ranked) > 1 and ranked[-1] != strongest:
            ranked.remove(strongest)  # type: ignore[arg-type]
            ranked.append(strongest)  # type: ignore[arg-type]
        return ranked[(len(ranked) - 1) // 2]

    def dispatcher_preset(self) -> str | None:
        """The preset the main orchestrator runs: the one chosen in Settings, else a mid-tier one."""
        if self.dispatcher.preset and self.dispatcher.preset in self.presets:
            return self.dispatcher.preset
        return self.middle_preset()

    def orchestrator_preset(self, project_choice: str = "") -> str | None:
        """The preset a project orchestrator runs: its project's choice, else the Settings default, else the strongest."""
        for pid in (project_choice, self.orchestrator.preset):
            if pid and pid in self.presets:
                return pid
        return self.strongest_preset()

    def vision_preset(self) -> tuple[str, ModelPresetConfig] | None:
        if self.vision.preset and self.vision.preset in self.presets and self.presets[self.vision.preset].images:
            return self.vision.preset, self.presets[self.vision.preset]
        from daedalus.host.helper_models import automatic  # Lazy: helper_models imports this module

        # The first preset that took pictures used to be the answer, whatever it cost; the picture reader is
        # a background helper like the others, so an empty one is chosen by the same price rule.
        found = automatic(self, images=True)
        return (found.preset, self.presets[found.preset]) if found is not None else None

    @classmethod
    def load(cls, path: Path) -> RuntimeConfig:
        if not path.exists():
            # A seed adds presets to a config written before that seed existed. A file created now
            # is not one of those: every seed counts as applied, so a fresh install stays empty.
            config = cls(seeded=list(SEEDS))
            # What the setup wizard wrote to the environment is not an upgrade seed: it applies to a
            # new file too, which is the file the wizard's first run creates.
            raw = config.model_dump(mode="json")
            if _seed_from_setup(raw):
                config = cls.model_validate(raw)
            config.save(path)
            return config
        with path.open("rb") as fh:
            raw = tomllib.load(fh)
        if _migrate(raw):
            config = cls.model_validate(raw)
            config.save(path)
            return config
        return cls.model_validate(raw)

    def save(self, path: Path) -> None:
        """Write the settings that differ from the defaults, readable by the owner alone.

        Every default used to be written on the first save, so a default changed in the code never
        reached an installation that had once saved, and the file holding the bot's configuration
        was world-readable. The file is written whole each time: comments and layout the operator
        added by hand are not kept, as no comment-preserving TOML writer is a dependency here.
        """
        path.parent.mkdir(parents=True, exist_ok=True)
        body = tomli_w.dumps(_without_none(_overrides(self, type(self)(), self.model_dump(mode="json"))))
        descriptor, temporary = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
        try:
            # mkstemp creates the file 0600, so the settings are never readable by others even briefly.
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(body)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise


_MISSING = object()


def _overrides(model: BaseModel, default: Any, dumped: dict[str, Any]) -> dict[str, Any]:
    """The part of ``dumped`` (``model`` as JSON) that differs from ``default``, section by section.

    A section is compared field by field. A map whose default has entries (the providers) is written
    whole whenever it is set at all: the seeds and migrations edit such a map in the file as if it
    were all there, and a map left out would come back holding only the entry a seed added, with
    every other default entry gone; written partially, an entry the operator deleted would return.
    """
    out: dict[str, Any] = {}
    default_dump = default.model_dump(mode="json") if isinstance(default, BaseModel) else {}
    for name in type(model).model_fields:
        if name not in dumped:
            continue
        value = getattr(model, name)
        base = getattr(default, name, None) if isinstance(default, BaseModel) else None
        if isinstance(value, BaseModel) and type(base) is type(value):
            nested = _overrides(value, base, dumped[name])
            if nested:
                out[name] = nested
        elif (isinstance(base, dict) and base) or dumped[name] != default_dump.get(name, _MISSING):
            out[name] = dumped[name]
    return out


def _without_none(value: Any) -> Any:
    """TOML has no null: optional sections that are unset are simply omitted."""
    if isinstance(value, dict):
        return {k: _without_none(v) for k, v in value.items() if v is not None}
    if isinstance(value, list):
        return [_without_none(v) for v in value if v is not None]
    return value


def preset_id_for(provider_id: str, model: str) -> str:
    slug = "".join(ch if ch.isalnum() or ch in "._-" else "-" for ch in model).strip(".-") or "model"
    return f"{provider_id}.{slug}"


def free_preset_id_for(provider_id: str, model: str) -> str:
    """Keep long catalog IDs within the API limit without merging different models."""
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", model).strip(".-") or "model"
    preset_id = f"{provider_id}.{slug}"
    if len(preset_id) <= 64:
        return preset_id
    digest = 2166136261
    for byte in f"{provider_id}/{model}".encode():
        digest = ((digest ^ byte) * 16777619) & 0xFFFFFFFF
    return f"{preset_id[:55]}-{digest:08x}"


LEGACY_PROVIDER_KEYS = ("default_model", "supports_images", "supports_thinking")
LEGACY_MODEL_KEYS = ("provider", "name", "thinking", "reasoning_effort", "context_window", "max_output_tokens")


def _seed_presets(raw: dict[str, Any]) -> bool:
    """Convert configs written before presets carried the model settings.

    Provider ``default_model``/``supports_*`` and the global ``[model]`` thinking/window
    fields become presets (one per provider default model, plus the active pair), the
    chain of provider ids becomes a chain of preset ids, ``[vision]`` points at a preset,
    and the legacy keys are dropped. Returns True when anything changed.
    """
    model = dict(raw.get("model") or {})
    providers = raw.get("providers") or {}
    legacy = any(k in model for k in LEGACY_MODEL_KEYS) or any(
        isinstance(p, dict) and any(k in p for k in LEGACY_PROVIDER_KEYS) for p in providers.values()
    ) or any(k in (raw.get("vision") or {}) for k in ("provider", "model"))
    if not legacy:
        return False
    presets: dict[str, Any] = {pid: dict(p) for pid, p in (raw.get("presets") or {}).items() if isinstance(p, dict)}
    base = {
        "thinking": bool(model.get("thinking", True)),
        "reasoning_effort": model.get("reasoning_effort") or "medium",
        "context_window": int(model.get("context_window") or 128_000),
        "max_output_tokens": int(model.get("max_output_tokens") or 32_000),
    }
    by_provider: dict[str, str] = {}
    for provider_id, provider in providers.items():
        if not isinstance(provider, dict):
            continue
        default_model = str(provider.pop("default_model", "") or "").strip()
        images = bool(provider.pop("supports_images", False))
        provider.pop("supports_thinking", None)
        if default_model:
            pid = next((k for k, v in presets.items() if v.get("provider") == provider_id and v.get("model") == default_model), None)
            if pid is None:
                pid = preset_id_for(provider_id, default_model)
                presets[pid] = {"provider": provider_id, "model": default_model, "label": ""}
            presets[pid].setdefault("images", images)
            by_provider.setdefault(provider_id, pid)
    active_provider, active_name = model.get("provider") or "", (model.get("name") or "").strip()
    default_pid = model.get("preset") or ""
    if active_provider and active_name:
        default_pid = next((k for k, v in presets.items() if v["provider"] == active_provider and v["model"] == active_name), "")
        if not default_pid:
            default_pid = preset_id_for(active_provider, active_name)
            presets[default_pid] = {"provider": active_provider, "model": active_name, "label": ""}
        by_provider.setdefault(active_provider, default_pid)
    vision = dict(raw.get("vision") or {})
    v_provider, v_model = vision.pop("provider", ""), vision.pop("model", "")
    if v_provider and v_model:
        vpid = next((k for k, v in presets.items() if v["provider"] == v_provider and v["model"] == v_model), None)
        if vpid is None:
            vpid = preset_id_for(v_provider, v_model)
            presets[vpid] = {"provider": v_provider, "model": v_model, "label": "", "thinking": False}
        presets[vpid]["images"] = True
        vision["preset"] = vpid
    for preset in presets.values():
        for key, value in base.items():
            preset.setdefault(key, value)
        preset.setdefault("images", False)
    chain = [by_provider[p] for p in (model.get("chain") or []) if isinstance(p, str) and p in by_provider and by_provider[p] != default_pid]
    chain += [c for c in (model.get("chain") or []) if isinstance(c, str) and c in presets and c not in chain and c != default_pid]
    raw["model"] = {"preset": default_pid or (next(iter(presets)) if presets else ""), "chain": chain}
    raw["vision"] = vision
    raw["presets"] = presets
    return True


SEEDS = ("claude-subscription", "openai-anthropic-keys", "more-provider-endpoints", "opencode-go-subscription", "known-image-models", "compaction-ratio-by-window", "context-window-source", "coding-plan-subscriptions", "output-cap-by-model", "effort-top-is-max")
"""Every seed a config can have had applied, in the order they were introduced. The seeds that follow
the setup wizard's environment (``voice-cloud``, ``local-model:<id>``) are not listed: a new file
should get them, because the wizard's answers are about this installation."""


def _seed_claude_subscription(raw: dict[str, Any]) -> bool:
    """Add the Claude Code subscription endpoint and presets to a config that has never had them.

    Once: the seed is recorded in ``seeded`` and never applied again, so an operator who removes the
    presets (or the provider) keeps them removed across restarts.
    """
    seeded = raw.setdefault("seeded", [])
    if not isinstance(seeded, list):
        seeded = raw["seeded"] = []
    if "claude-subscription" in seeded:
        return False
    seeded.append("claude-subscription")
    changed = True
    providers = raw.setdefault("providers", {})
    presets = raw.setdefault("presets", {})
    if isinstance(providers, dict) and "claude" not in providers:
        providers["claude"] = {
            "kind": "openai_compat",
            "base_url": keyproxy_base() + "/claude/v1",
            "timeout_seconds": 900.0,
            "pricing": {"claude": {"input": 0.0, "output": 0.0, "cache_hit": 0.0}},
        }
        changed = True
    seeds = {
        "claude.sonnet-5": {"provider": "claude", "model": "claude-sonnet-5", "label": "Claude Sonnet 5 (Claude Code subscription)", "thinking": True, "reasoning_effort": "high", "images": True, "context_window": 200_000, "context_window_source": "manual"},
        "claude.opus-5": {"provider": "claude", "model": "claude-opus-5", "label": "Claude Opus 5 (Claude Code subscription)", "thinking": True, "reasoning_effort": "medium", "images": True, "context_window": 1_000_000, "context_window_source": "manual"},
        "claude.fable-5.1": {"provider": "claude", "model": "claude-fable-5-1", "label": "Claude Fable 5.1 (Claude Code subscription)", "thinking": True, "reasoning_effort": "medium", "images": True, "context_window": 1_000_000, "context_window_source": "manual"},
    }
    if isinstance(presets, dict):
        for pid, spec in seeds.items():
            if pid not in presets:
                presets[pid] = spec
                changed = True
    return changed


NATIVE_LABELS = {"claude": "Claude Code", "codex": "Codex", "agy": "Antigravity"}

NATIVE_MODEL_SEEDS: dict[str, tuple[tuple[str, str, int], ...]] = {
    "claude": (("claude-opus-5-5", "Claude Opus 5.5", 1_000_000), ("claude-sonnet-5-5", "Claude Sonnet 5.5", 1_000_000),
               ("claude-fable-5-2", "Claude Fable 5.2", 1_000_000), ("claude-haiku-5-5", "Claude Haiku 5.5", 200_000)),
    "codex": (("gpt-6-luna", "GPT-6 Luna", 400_000),),
    # The ids the client offers a session, which are not the ones its ``models`` command prints: those
    # carry a level after the name, and a session asked for one of them keeps its own model instead.
    "agy": (("gemini-4-hydrogen", "Gemini 4 Hydrogen", 1_000_000), ("gemini-4-carbon", "Gemini 4 Carbon", 1_000_000),
            ("gemini-4-neon", "Gemini 4 Neon", 1_000_000), ("claude-opus-5-5", "Claude Opus 5.5", 1_000_000),
            ("claude-sonnet-5-5", "Claude Sonnet 5.5", 1_000_000)),
}
"""``(model id, label, context window)`` per vendor: what the pickers offer before a client has been
run once and reported its own list, which then replaces this in the status page. A guess a client
may refuse; the window is only what the app draws the meter against, since the client compacts itself.

Nothing puts these in a configuration on its own. An installation whose operator has none of the
three clients would be handed three providers and eight models it cannot use; the provider and a
model's preset are written the first time a chat is put on one (``NativeRuns.adopt``)."""


def native_provider_entry(vendor: str) -> dict[str, Any]:
    """The provider entry of ``vendor``'s own client: a plan and nothing else, since the client is the
    vendor's, signed in to the operator's own subscription."""
    return {"kind": "native", "name": f"{NATIVE_LABELS[vendor]} (its own client)", "billing": "subscription"}


def native_preset_entry(provider_id: str, vendor: str, model: str, label: str, window: int = 1_000_000) -> dict[str, Any]:
    return {
        "provider": provider_id, "model": model, "label": f"{label} ({NATIVE_LABELS[vendor]})", "thinking": True,
        "reasoning_effort": "medium", "images": True, "context_window": window, "context_window_source": "manual",
    }



def _seed_openai_anthropic_keys(raw: dict[str, Any]) -> bool:
    """Add the ``openai`` and ``anthropic`` providers, whose keys the key proxy holds, once.

    A provider here is only an address on the proxy: it is usable the moment a key is written to the
    proxy's environment, and shows "no key" until then. Once, like the Claude seed, so a provider the
    operator deletes stays deleted.
    """
    seeded = raw.setdefault("seeded", [])
    if not isinstance(seeded, list):
        seeded = raw["seeded"] = []
    if "openai-anthropic-keys" in seeded:
        return False
    seeded.append("openai-anthropic-keys")
    providers = raw.setdefault("providers", {})
    if isinstance(providers, dict):
        for name in ("openai", "anthropic"):
            providers.setdefault(name, {"kind": "openai_compat", "base_url": keyproxy_base() + "/" + name})
    return True


def _seed_from_setup(raw: dict[str, Any]) -> bool:
    """Apply the first-run wizard's answers, which the launcher writes to the app's environment.

    ``DAEDALUS_LOCAL_MODEL``: a model served by the endpoint the wizard registered with the key proxy
    as ``local``. ``DAEDALUS_VOICE``: ``cloud`` transcribes through the ``openai`` provider; ``local``
    needs nothing here (the launcher installs the speech extra natively; a container has it in its
    image), and ``off`` is the empty default. ``DAEDALUS_STT_MODEL``: the local model the wizard's
    speech step chose, made the voice-note transcriber exactly as Settings → Voice input makes
    it; :func:`daedalus.speech.setup_model.fetch_setup_model` downloads it once the app is up.

    Each answer is applied once and recorded in ``seeded``: deleting the preset or clearing the ASR
    provider afterwards sticks, while choosing another model in a later setup run adds that one.
    """
    changed = False
    seeded = raw.setdefault("seeded", [])
    if not isinstance(seeded, list):
        seeded = raw["seeded"] = []
    model = os.environ.get("DAEDALUS_LOCAL_MODEL", "").strip()
    marker = f"local-model:{model}"
    if model and marker not in seeded:
        seeded.append(marker)
        changed = True
        providers = raw.setdefault("providers", {})
        presets = raw.setdefault("presets", {})
        if isinstance(providers, dict):
            local = providers.get("local")
            if local is None:
                local = providers["local"] = {"kind": "openai_compat", "name": "Local endpoint", "base_url": keyproxy_base() + "/local", "timeout_seconds": 600.0, "pricing": {}}
            # A model on the operator's own machine costs nothing; priced per model id because a
            # later setup run may add another, and a provider that already exists keeps its own table.
            if isinstance(local, dict) and isinstance(local.get("pricing"), dict):
                local["pricing"].setdefault(model, {"input": 0.0, "output": 0.0, "cache_hit": 0.0})
        if isinstance(presets, dict):
            pid = preset_id_for("local", model)
            if pid not in presets:
                # 32k, not the 128k default: a local server usually loads a small context, and a run
                # compacts against this number.
                presets[pid] = {"provider": "local", "model": model, "label": f"{model} (local)", "thinking": False, "context_window": 32_000}
            chosen = raw.get("model")
            if not isinstance(chosen, dict):
                chosen = raw["model"] = {}
            if not chosen.get("preset"):
                chosen["preset"] = pid
    free_provider = os.environ.get("DAEDALUS_FREE_PROVIDER", "").strip()
    free_model = os.environ.get("DAEDALUS_FREE_MODEL", "").strip()
    free_marker = f"free-model:{free_provider}:{free_model}"
    if free_provider in ("kilo", "openrouter", "opencode_zen") and free_model and free_marker not in seeded:
        seeded.append(free_marker)
        changed = True
        providers = raw.setdefault("providers", {})
        presets = raw.setdefault("presets", {})
        if isinstance(providers, dict) and isinstance(presets, dict):
            if free_provider == "kilo":
                providers.setdefault("kilo", {"kind": "openai_compat", "name": "Kilo Gateway", "base_url": keyproxy_base() + "/kilo"})
            if free_provider == "opencode_zen":
                providers.setdefault("opencode_zen", {"kind": "opencode", "name": "OpenCode Zen", "base_url": keyproxy_base() + "/opencode_zen"})
            pid = free_preset_id_for(free_provider, free_model)
            presets.setdefault(pid, {"provider": free_provider, "model": free_model, "label": free_model,
                                     "thinking": False, "context_window": 128_000, "max_output_tokens": 8_192,
                                     "free_only": True})
            chosen = raw.setdefault("model", {})
            if isinstance(chosen, dict) and not chosen.get("preset"):
                chosen["preset"] = pid
    if os.environ.get("DAEDALUS_VOICE", "").strip().lower() == "cloud" and "voice-cloud" not in seeded:
        seeded.append("voice-cloud")
        changed = True
        asr = raw.get("asr")
        if not isinstance(asr, dict):
            asr = raw["asr"] = {}
        if not asr.get("provider") and not asr.get("url"):
            asr["provider"] = "openai"
    stt_model = os.environ.get("DAEDALUS_STT_MODEL", "").strip()
    stt_marker = f"stt-model:{stt_model}"
    if stt_model and stt_marker not in seeded:
        from daedalus.speech.catalog import BY_ID as SPEECH_MODELS  # Lazy: the catalog is only read here

        if stt_model in SPEECH_MODELS:
            seeded.append(stt_marker)
            changed = True
            asr = raw.get("asr")
            if not isinstance(asr, dict):
                asr = raw["asr"] = {}
            # The two fields the Settings card writes for a local transcriber, and nothing else: the
            # endpoint stays configured for whoever switches back to it.
            asr["transcriber"] = stt_model
            if asr.get("fallback") == stt_model:
                asr["fallback"] = ""
    changed = _seed_search(raw, seeded) or changed
    return changed


SETUP_SEARCH_BACKENDS = ("searxng", "duckduckgo", "keenable", "serper", "tavily", "exa", "perplexity")
"""The backends the wizard's search step can name. Anything else in the environment is ignored rather
than written into the configuration, where it would only fail at the first search."""


def _seed_search(raw: dict[str, Any], seeded: list[Any]) -> bool:
    """The wizard's search step: ``DAEDALUS_SEARCH_BACKEND`` and ``DAEDALUS_SEARCH_FALLBACK``.

    The launcher derives both from what the step was given — SearXNG first when it was chosen, then
    every search API with a key, then DuckDuckGo — and the keys themselves stay in the key proxy's
    file. Applied once per distinct answer, so a backend changed in Settings afterwards sticks until
    the wizard is run again with a different answer.
    """
    backend = os.environ.get("DAEDALUS_SEARCH_BACKEND", "").strip()
    fallback = [name.strip() for name in os.environ.get("DAEDALUS_SEARCH_FALLBACK", "").split(",") if name.strip()]
    if backend not in SETUP_SEARCH_BACKENDS or any(name not in SETUP_SEARCH_BACKENDS for name in fallback):
        return False
    marker = f"search:{backend}:{','.join(fallback)}"
    if marker in seeded:
        return False
    seeded.append(marker)
    tools = raw.setdefault("tools", {})
    web = tools.setdefault("web", {}) if isinstance(tools, dict) else None
    search = web.setdefault("search", {}) if isinstance(web, dict) else None
    if not isinstance(search, dict):
        return True
    search["backend"] = backend
    search["fallback"] = [name for name in fallback if name != backend]
    return True


def _seed_provider_endpoints(raw: dict[str, Any]) -> bool:
    """Offer the new endpoints once, leaving later operator removals alone."""
    seeded = raw.setdefault("seeded", [])
    if not isinstance(seeded, list):
        seeded = raw["seeded"] = []
    if "more-provider-endpoints" in seeded:
        return False
    seeded.append("more-provider-endpoints")
    providers = raw.setdefault("providers", {})
    if isinstance(providers, dict):
        for provider_id, name in (
            ("openai", "OpenAI API"),
            ("zai", "Z.AI API"),
            ("zai_coding", "Z.AI Coding Plan"),
            ("minimax", "MiniMax API"),
            ("minimax_plan", "MiniMax Token Plan"),
            ("moonshot", "Moonshot AI API"),
            ("kimi_coding", "Kimi Code"),
        ):
            providers.setdefault(provider_id, {"kind": "openai_compat", "name": name, "base_url": keyproxy_base() + "/" + provider_id})
    return True


def _opencode_go_route(base_url: str) -> bool:
    """Whether an address reaches OpenCode Go: the key proxy's ``/opencode`` route, or the vendor's ``/zen/go``."""
    url = base_url.rstrip("/")
    return url.endswith("/opencode") or "/zen/go" in url


def _seed_opencode_go_subscription(raw: dict[str, Any]) -> bool:
    """Make OpenCode Go the subscription it is, and offer OpenCode Zen beside it, once.

    Go carried its list prices as per-token pricing, so every call was recorded as dollars spent and
    counted against the operator's caps, though the plan is prepaid and a call costs nothing extra.
    Every ``opencode`` endpoint on the Go route becomes a subscription and loses that table; Zen, the
    pay-per-token gateway, is added (or turned from a generic endpoint into the ``opencode`` kind, so
    it gets Zen's published prices) and stays metered.
    """
    seeded = raw.setdefault("seeded", [])
    if not isinstance(seeded, list):
        seeded = raw["seeded"] = []
    if "opencode-go-subscription" in seeded:
        return False
    seeded.append("opencode-go-subscription")
    providers = raw.setdefault("providers", {})
    if not isinstance(providers, dict):
        return True
    for provider in providers.values():
        if isinstance(provider, dict) and provider.get("kind") == "opencode" and _opencode_go_route(str(provider.get("base_url") or "")):
            provider["billing"] = "subscription"
            provider.pop("pricing", None)
            if not provider.get("name"):  # an empty name, as the setup wizard writes it, is no name
                provider["name"] = "OpenCode Go"
    zen = providers.setdefault("opencode_zen", {"name": "OpenCode Zen", "base_url": keyproxy_base() + "/opencode_zen", "timeout_seconds": 900.0})
    if isinstance(zen, dict) and zen.get("kind", "openai_compat") == "openai_compat" and not _opencode_go_route(str(zen.get("base_url") or "")):
        zen["kind"] = "opencode"
    return True


CODING_PLAN_ROUTES = ("zai_coding", "minimax_plan", "kimi_coding")
"""The key proxy's routes for the coding plans: a key issued by a monthly plan, not by a pay-per-token
balance, so each is a subscription the way OpenCode Go is."""


def _seed_coding_plan_subscriptions(raw: dict[str, Any]) -> bool:
    """Make the coding-plan endpoints the subscriptions they are, once.

    They were seeded metered, so every call was priced against the operator's dollar caps although the
    plan is prepaid; the setup wizard files their keys under "subscription plan key", and the app's
    labels followed the host's word, not the wizard's.
    """
    seeded = raw.setdefault("seeded", [])
    if not isinstance(seeded, list):
        seeded = raw["seeded"] = []
    if "coding-plan-subscriptions" in seeded:
        return False
    seeded.append("coding-plan-subscriptions")
    providers = raw.get("providers")
    if not isinstance(providers, dict):
        return True
    for provider_id, provider in providers.items():
        if not isinstance(provider, dict):
            continue
        route = str(provider.get("base_url") or "").rstrip("/").rsplit("/", 1)[-1]
        if provider_id in CODING_PLAN_ROUTES or route in CODING_PLAN_ROUTES:
            provider["billing"] = "subscription"
            provider.pop("pricing", None)
    return True


def _seed_known_image_models(raw: dict[str, Any]) -> bool:
    """Turn Images on, once, for presets whose model is known to read pictures.

    Add a model prefilled the switch only from what the endpoint said, and the subscription routes
    say nothing but ids: every Claude, GPT and Grok model added through them was saved with Images
    off, so the vision fallback refused to let a session's Claude Opus look at a screenshot. The file
    does not record whether the operator chose that off or merely accepted it, so only the families in
    :func:`known_image_input` are turned on. Once, recorded in ``seeded``: a switch the operator turns
    off again afterwards stays off.
    """
    seeded = raw.setdefault("seeded", [])
    if not isinstance(seeded, list):
        seeded = raw["seeded"] = []
    if "known-image-models" in seeded:
        return False
    seeded.append("known-image-models")
    for preset in (raw.get("presets") or {}).values():
        if isinstance(preset, dict) and not preset.get("images") and known_image_input(str(preset.get("model") or "")):
            preset["images"] = True
    return True


def _seed_context_window_source(raw: dict[str, Any]) -> bool:
    """Say, once, where each existing preset's window came from, so the resolver knows which to leave alone.

    Before the window could be found automatically every preset carried a number and nothing said
    whether a person had chosen it. The 128K default is taken as nobody's choice, and so is a number
    the bundled table gives for the model (the seeds and a prefilled form wrote those); anything else
    was typed by someone and is kept as theirs. Once, recorded in ``seeded``.
    """
    seeded = raw.setdefault("seeded", [])
    if not isinstance(seeded, list):
        seeded = raw["seeded"] = []
    if "context-window-source" in seeded:
        return False
    seeded.append("context-window-source")
    from daedalus.providers.context_window import (  # Lazy: the provider package imports this module.
        DEFAULT_WINDOW,
        table_window,
    )

    for preset in (raw.get("presets") or {}).values():
        if not isinstance(preset, dict) or preset.get("context_window_source"):
            continue
        tokens = preset.get("context_window")
        if tokens is None or tokens == DEFAULT_WINDOW:
            preset["context_window_source"] = "default"
        elif table_window(str(preset.get("model") or "")) == tokens:
            preset["context_window_source"] = "table"
        else:
            preset["context_window_source"] = "manual"
    return True


def _migrate_web_search(raw: dict[str, Any]) -> bool:
    """The DuckDuckGo-only fields of ``[tools.web]`` became the ``search`` section with a backend choice."""
    web = (raw.get("tools") or {}).get("web")
    if not isinstance(web, dict) or not any(k in web for k in ("search_url", "search_region", "search_results", "search_timeout_seconds")):
        return False
    search = web.get("search")
    if not isinstance(search, dict):
        search = web["search"] = {}
    ddg = search.get("duckduckgo")
    if not isinstance(ddg, dict):
        ddg = search["duckduckgo"] = {}
    if "search_url" in web:
        ddg["url"] = web.pop("search_url")
    if "search_region" in web:
        ddg["region"] = web.pop("search_region")
    if "search_results" in web:
        search["results"] = web.pop("search_results")
    if "search_timeout_seconds" in web:
        search["timeout_seconds"] = web.pop("search_timeout_seconds")
    return True


def _migrate_keyproxy_base(raw: dict[str, Any], base: str = "") -> bool:
    """Move a container's key-proxy address to this machine's, wherever it was written down.

    ``keyproxy_base()`` only decides a *default*, and the first run persists what it decided. An
    installation whose ``config.toml`` was written against a compose project — or written by a
    launcher whose checkout still held the container default — keeps eleven base URLs pointing at a
    host that does not resolve here, and every provider and every search backend answers
    ConnectError with a remedy about the network. Rewriting the prefix is idempotent: after it there
    is no container address left to find.
    """
    base = base or keyproxy_base()
    if not native_mode() or base == CONTAINER_KEYPROXY_BASE:
        return False
    changed = False

    def walk(node: Any) -> Any:
        nonlocal changed
        if isinstance(node, dict):
            return {k: walk(v) for k, v in node.items()}
        if isinstance(node, list):
            return [walk(v) for v in node]
        if isinstance(node, str) and node.startswith(CONTAINER_KEYPROXY_BASE):
            changed = True
            return base + node[len(CONTAINER_KEYPROXY_BASE) :]
        return node

    raw.update(walk(raw))
    return changed


def _migrate_inbox_retention(raw: dict[str, Any]) -> bool:
    """``[scheduler] inbox_keep_days`` became ``[notifications] keep_days`` when the inbox did."""
    scheduler = raw.get("scheduler")
    if not isinstance(scheduler, dict) or "inbox_keep_days" not in scheduler:
        return False
    days = scheduler.pop("inbox_keep_days")
    notifications = raw.get("notifications")
    if not isinstance(notifications, dict):
        notifications = raw["notifications"] = {}
    notifications.setdefault("keep_days", days)
    return True


def _migrate_compaction_ratio(raw: dict[str, Any]) -> bool:
    """The written-down old default of ``[compaction] auto_ratio`` becomes the new one.

    Every default is persisted on the first save, so 0.5 in a file is the old default far more often
    than a choice. Once, recorded in ``seeded``: a 0.5 the operator sets afterwards stays."""
    seeded = raw.setdefault("seeded", [])
    if not isinstance(seeded, list):
        seeded = raw["seeded"] = []
    if "compaction-ratio-by-window" in seeded:
        return False
    seeded.append("compaction-ratio-by-window")
    compaction = raw.get("compaction")
    if isinstance(compaction, dict) and compaction.get("auto_ratio") == 0.5:
        compaction["auto_ratio"] = 0.8
    return True


def _drop_phone_drawer(raw: dict[str, Any]) -> bool:
    """``[navigation] drawer`` is gone: the phone's drawer is the sidebar and follows ``pinned``.

    The key is removed rather than left to be ignored, so the file does not keep advertising a list
    nothing reads. It runs before the renames below, which no longer look at it.
    """
    navigation = raw.get("navigation")
    return isinstance(navigation, dict) and navigation.pop("drawer", None) is not None


def _migrate_voice_to_companion(raw: dict[str, Any]) -> bool:
    """``[voice]`` became ``[companion]`` when the voice concierge became the standing companion.

    Every key carries over as it was — the model, the relay limits and the whole ``tts`` table — and
    the navigation's ``voice`` entry becomes ``companion`` wherever the operator placed it, so the
    page keeps its spot where the operator placed it rather than falling back to where a new screen ships.
    """
    changed = False
    voice = raw.pop("voice", None)
    if isinstance(voice, dict):
        companion = raw.get("companion")
        if not isinstance(companion, dict):
            companion = raw["companion"] = {}
        for key, value in voice.items():
            companion.setdefault(key, value)
        changed = True
    navigation = raw.get("navigation")
    if isinstance(navigation, dict):
        for field in ("rail", "more", "hidden"):
            items = navigation.get(field)
            if isinstance(items, list) and "voice" in items:
                renamed = ["companion" if item == "voice" else item for item in items]
                navigation[field] = list(dict.fromkeys(renamed))
                changed = True
        icons = navigation.get("icons")
        if isinstance(icons, dict) and "voice" in icons:
            icons.setdefault("companion", icons.pop("voice"))
            changed = True
    return changed


def _migrate_canvas_to_artifacts(raw: dict[str, Any]) -> bool:
    """The Diagrams screen became Canvas, and the canvases became design artifacts. Wherever the
    operator placed ``diagrams`` or ``canvas`` in the navigation, ``artifacts`` takes its place, so the
    boards keep their spot instead of falling back to where the Artifacts screen ships (once only: the
    list keeps the first). A hidden one is simply dropped: hiding the old screen said nothing about the
    Artifacts screen, which also holds pages and designs. A custom icon goes with it."""
    navigation = raw.get("navigation")
    if not isinstance(navigation, dict):
        return False
    changed = False
    old = ("diagrams", "canvas")
    for field in ("rail", "pinned", "more", "hidden"):
        items = navigation.get(field)
        if isinstance(items, list) and any(item in old for item in items):
            if field == "hidden":
                navigation[field] = [item for item in items if item not in old]
            else:
                navigation[field] = list(dict.fromkeys("artifacts" if item in old else item for item in items))
            changed = True
    icons = navigation.get("icons")
    if isinstance(icons, dict) and any(name in icons for name in old):
        for name in old:
            if name in icons:
                icons.setdefault("artifacts", icons.pop(name))
        changed = True
    return changed


def _migrate_rail_to_pinned(raw: dict[str, Any]) -> bool:
    """The desktop's rail of icons became the rows pinned at the top of the sidebar, and ``[navigation]
    rail`` became ``pinned``. The list carries over as it was, so what the operator put on the rail is
    what is pinned now. Runs after the renames above, which still read ``rail`` in the files they fix.
    """
    navigation = raw.get("navigation")
    if not isinstance(navigation, dict) or "rail" not in navigation:
        return False
    rail = navigation.pop("rail")
    navigation.setdefault("pinned", rail)
    return True


def _drop_session_modes(raw: dict[str, Any]) -> bool:
    """Session modes and the per-message depth sort are gone; their tables leave the file.

    Every default used to be written on the first save, so ``[modes.*]`` and the ``[assist]`` depth
    keys sit in files that never chose them. The loader would ignore them, but the file would keep
    advertising limits nothing applies, so they are removed and the file is written again.
    """
    changed = raw.pop("modes", None) is not None
    assist = raw.get("assist")
    if isinstance(assist, dict):
        for key in ("depth_preset", "depth_timeout_seconds"):
            if assist.pop(key, None) is not None:
                changed = True
    return changed


def _autopilot_to_goal(raw: dict[str, Any]) -> bool:
    """``[autopilot]`` is gone; a chat's goal took its place, and its judge the autopilot judge's.

    The judge's model, its effort and its daily allowance mean the same for the goal's judge and move
    to ``[goal]``; the master switch and the turns after one message have no counterpart (a goal is set
    per chat by the operator, and its turns count per goal) and are dropped with the table."""
    pilot = raw.pop("autopilot", None)
    if pilot is None:
        return False
    if isinstance(pilot, dict):
        goal = raw.get("goal")
        if not isinstance(goal, dict):
            goal = raw["goal"] = {}
        for key in ("preset", "effort", "usd_per_day"):
            if key in pilot:
                goal.setdefault(key, pilot[key])
        if not goal:
            raw.pop("goal")
    return True


def _seed_output_caps(raw: dict[str, Any]) -> bool:
    """Give each preset still at the old flat default the reply cap its model is documented for.

    Every preset used to get 32,000 whatever the model, and a model that takes 128,000 was cut at the
    32,000th token in the middle of a file. Only a preset at exactly the old default is touched: any other
    number is one the operator chose. Once, recorded in ``seeded``.
    """
    seeded = raw.setdefault("seeded", [])
    if not isinstance(seeded, list):
        seeded = raw["seeded"] = []
    if "output-cap-by-model" in seeded:
        return False
    seeded.append("output-cap-by-model")
    for preset in (raw.get("presets") or {}).values():
        if not isinstance(preset, dict) or int(preset.get("max_output_tokens") or OLD_OUTPUT_DEFAULT) != OLD_OUTPUT_DEFAULT:
            continue
        if (known := default_output_tokens(str(preset.get("model") or ""))) is not None:
            preset["max_output_tokens"] = known
    return True


EFFORT_TOP_SEED = "effort-top-is-max"


def _migrate_top_effort(raw: dict[str, Any]) -> bool:
    """The app's top level, labelled "Max", was stored as ``xhigh``; the real ``max`` is a level of its own now.

    What the operator chose as the top level stays the top level he gets: every effort setting at ``xhigh``
    (a preset's ``reasoning_effort``, a task's ``effort`` or ``*_effort``) becomes ``max``. Once, recorded
    in ``seeded``, since ``xhigh`` chosen after this is the new level below the top and is meant.
    """
    seeded = raw.setdefault("seeded", [])
    if not isinstance(seeded, list):
        seeded = raw["seeded"] = []
    if EFFORT_TOP_SEED in seeded:
        return False
    seeded.append(EFFORT_TOP_SEED)

    def lift(node: Any) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if isinstance(value, str) and value == "xhigh" and (key in ("effort", "reasoning_effort") or key.endswith("_effort")):
                    node[key] = "max"
                else:
                    lift(value)
        elif isinstance(node, list):
            for item in node:
                lift(item)

    lift(raw)
    return True


def _migrate(raw: dict[str, Any]) -> bool:
    """Rewrite config shapes older versions wrote; returns True when something changed."""
    changed = _seed_presets(raw)
    changed = _migrate_top_effort(raw) or changed
    changed = _seed_output_caps(raw) or changed
    changed = _migrate_compaction_ratio(raw) or changed
    changed = _migrate_inbox_retention(raw) or changed
    changed = _migrate_keyproxy_base(raw) or changed
    changed = _seed_claude_subscription(raw) or changed
    changed = _seed_openai_anthropic_keys(raw) or changed
    changed = _seed_provider_endpoints(raw) or changed
    changed = _seed_opencode_go_subscription(raw) or changed
    changed = _seed_coding_plan_subscriptions(raw) or changed
    changed = _seed_known_image_models(raw) or changed
    changed = _seed_context_window_source(raw) or changed
    changed = _seed_from_setup(raw) or changed
    changed = _migrate_web_search(raw) or changed
    changed = _drop_phone_drawer(raw) or changed
    changed = _migrate_voice_to_companion(raw) or changed
    changed = _drop_session_modes(raw) or changed
    changed = _autopilot_to_goal(raw) or changed
    changed = _migrate_canvas_to_artifacts(raw) or changed
    changed = _migrate_rail_to_pinned(raw) or changed
    for provider in (raw.get("providers") or {}).values():
        pricing = provider.get("pricing") if isinstance(provider, dict) else None
        if not isinstance(pricing, dict):
            continue
        for model, entry in list(pricing.items()):
            if isinstance(entry, dict) and "off_peak_utc" in entry and "peak_utc" not in entry:
                # The seeded DeepSeek tables used an off-peak window; the built-in schedule replaces them.
                del pricing[model]
                changed = True
    return changed


__all__ = [
    "NO_MODEL_MESSAGE",
    "NoModelConfigured",
    "preset_id_for",
    "native_vendor",
    "ApprovalMode",
    "AgentSettingsConfig",
    "BalanceConfig",
    "LimitsConfig",
    "McpConfig",
    "McpOAuthConfig",
    "McpServerConfig",
    "ModelConfig",
    "NotificationsConfig",
    "ModelPresetConfig",
    "KNOWN_TOOL_LIMITS",
    "ON_DEMAND_GROUPS_OFF",
    "NATIVE_PROVIDERS",
    "PROVIDER_KINDS",
    "PromptConfig",
    "ProviderConfig",
    "ContextWindowSource",
    "ProviderBilling",
    "ProviderKind",
    "ReasoningEffort",
    "RuntimeConfig",
    "SchedulerConfig",
    "SelfChangeConfig",
    "Settings",
    "TelegramConfig",
    "ToolsConfig",
    "WebToolsConfig",
    "WebSearchConfig",
    "ExecToolsConfig",
    "AsrConfig",
    "SttConfig",
    "BoardConfig",
    "PeersConfig",
    "StaffConfig",
    "OrchestratorConfig",
    "DispatcherConfig",
    "DISPATCHER_TOOLS",
    "HarnessConfig",
    "HeartbeatConfig",
    "OpsConfig",
    "DiskConfig",
    "WebhookConfig",
    "VisionConfig",
    "AvatarConfig",
    "CompanionConfig",
    "TtsConfig",
    "CHAT_SEARCH_TOOLS",
    "COMPANION_TOOLS",
    "COMPANION_ONLY_TOOLS",
    "STAFF_BLOCKED_TOOLS",
    "STAFF_ONLY_TOOLS",
    "AGENT_MESH_TOOLS",
    "SUBAGENT_BLOCKED_TOOLS",
    "SUBAGENT_ONLY_TOOLS",
    "QUICK_AGENT_BLOCKED_TOOLS",
    "compaction_ratio",
    "core_compaction_trigger",
    "ORCHESTRATOR_TOOLS",
    "ORCHESTRATOR_ONLY_TOOLS",
    "max_advertised_tools_for",
    "on_demand_tool_groups_for",
]
