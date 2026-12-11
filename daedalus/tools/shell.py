"""``exec`` — run a shell command in the session workspace."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from protocore.contracts.tools import ToolContext
from protocore.contracts.types import ToolResult
from protocore.tools.decorator import tool

from daedalus.host.filesystem import machine_of
from daedalus.processes import end_tree, read_until_exit
from daedalus.security import operator_secrets
from daedalus.tools import guest_box, package_cache, sandbox_health, search_hint
from daedalus.tools._common import FRAME_CHARS, clip, error, ok, plain_output, services_for, tool_config
from daedalus.tools.job_guard import WAIT_TIMED_OUT, orphan_note, self_match_reason, wait_script

_warned_missing_bwrap = False
_bwrap_state: str | None = None
"""Cached result of :func:`bwrap_status`: "ok", or the reason the sandbox cannot run here."""
_bwrap_probed_at = 0.0
PROBE_SECONDS = 60.0
"""How long a probe's answer is kept, either way. A success used to be kept for the life of the process,
and when the container's /proc was swapped from outside every command failed for hours while the host
still called the sandbox fine. A command that fails in bubblewrap itself drops the answer at once."""
SANDBOX_FLAGS = ("--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp", "--unshare-pid", "--die-with-parent", "--new-session")
"""What every sandboxed command starts with; the probe runs exactly these, so it answers for what Exec does."""


DRI_DIR = Path("/dev/dri")
"""Where the kernel puts a GPU's device nodes."""
CHROMIUM_GPU_ENV = "DAEDALUS_CHROMIUM_GPU"
"""Set to ``1`` in the agent's container when the operator passed a GPU into it. The image's wrapper around
Playwright's Chromium (``deploy/chromium-gpu.sh``) reads it and starts that Chromium on the GPU; the browser
service runs the same image without it, because there browserd chooses how its browser draws."""


def render_nodes(dri: Path | None = None) -> list[Path]:
    """The GPU render nodes this process can see: character devices named ``renderD*``, in order.

    A render node is the half of a GPU that draws and computes. The other half, ``card*``, sets display modes,
    and nothing a command does needs it: Mesa's Vulkan driver and Chromium on it open only the render node.
    """
    found: list[Path] = []
    for node in sorted((dri or DRI_DIR).glob("renderD*")):
        try:
            if stat.S_ISCHR(node.stat().st_mode):
                found.append(node)
        except OSError:
            continue
    return found


def gpu_binds(dri: Path | None = None) -> list[str]:
    """What gives a sandboxed command the GPU: each render node bound in as a device.

    ``--dev /dev`` gives the sandbox a fresh ``/dev`` with only the standard nodes, so a GPU the container was
    given is not there unless it is bound back. Without it Chromium in a command fell back to SwiftShader, the CPU
    renderer, and a three.js page with 40 000 points drew at 1 to 3 frames a second while other work held the
    processors. Only nodes that exist are named: a bind of a missing node makes bubblewrap refuse every command.
    Never for a guest's turn: that sandbox is built by :func:`guest_sandbox_args` and gets no device at all.
    """
    return [arg for node in render_nodes(dri) for arg in ("--dev-bind", str(node), str(node))]


def chromium_gpu(dri: Path | None = None) -> bool:
    """Whether a Chromium a command starts draws WebGL on the GPU: the image's wrapper is asked to
    (:data:`CHROMIUM_GPU_ENV`) and there is a render node for it."""
    return os.environ.get(CHROMIUM_GPU_ENV, "").strip() == "1" and bool(render_nodes(dri))


class SandboxUnavailable(RuntimeError):
    """The configured sandbox cannot be created here; commands do not run unsandboxed instead."""


def _native() -> bool:
    """Whether this process is the agent on the operator's own machine. Read from the environment
    rather than from :mod:`daedalus.config`, which imports this module for the sandbox default."""
    return os.environ.get("DAEDALUS_NATIVE", "").strip().lower() in ("1", "true", "yes", "on")


def shell_argv(command: str, *, windows: bool | None = None) -> list[str]:
    """The program and arguments that run one shell command on this platform.

    Everywhere but Windows it is ``bash -lc``, as it has always been. Windows has no bash of its own:
    what the portable runtime's MinGit brings is ``usr/bin/sh.exe``, and that is what Exec runs there.
    In the non-busybox MinGit it is an MSYS2 bash under another name, but it is run as ``sh -c`` and
    the tool's description promises no more than a POSIX shell — a command written with arrays or
    ``[[ ]]`` may work and is not something to rely on. Under-promising here is deliberate: the
    busybox flavour of MinGit really does ship an ash, and which one is on the machine is not known.
    """
    if windows is None:
        windows = os.name == "nt"
    if not windows and (agent_bin := os.environ.get("DAEDALUS_AGENT_BIN", "")):
        # A login shell resets PATH after subprocess env was supplied. Activate only inside the
        # tool shell, never in the host interpreter which must retain its own locked dependencies.
        command = f"export PATH={shlex.quote(agent_bin)}:\"$PATH\"; {command}"
    if not windows:
        return ["bash", "-lc", command]
    return [windows_shell(), "-c", command]


def windows_shell() -> str:
    """The POSIX shell on a Windows installation: the one in the portable runtime's git, else
    whatever a git already on the machine brings with it, else the bare name and a clear failure."""
    if runtime := os.environ.get("DAEDALUS_RUNTIME", "").strip():
        candidate = Path(runtime) / "git" / "usr" / "bin" / "sh.exe"
        if candidate.exists():
            return str(candidate)
    if git := shutil.which("git"):
        candidate = Path(git).resolve().parent.parent / "usr" / "bin" / "sh.exe"
        if candidate.exists():
            return str(candidate)
    return "sh.exe"


def native_sandbox_note() -> str:
    """What the operator is told about isolation on a machine with no container around the agent.

    Said once, plainly, in the doctor, on the launcher's status page and in the README: what is gone
    and what is not. The policy engine, the approval gates, the protected paths, the network allowlist
    and the spend caps are in the agent and all still apply. The wall behind them is what a container
    was, and what stands where it stood is a question the operator answers.
    """
    if not sys.platform.startswith("linux"):
        return "native mode: no container boundary and no bubblewrap on this platform; the policy asks before leaving the project, and the approval gates are what stands behind it."
    status = bwrap_status()
    if status != "ok":
        return f"native mode: no container boundary, and no sandbox for Exec on this machine ({status}); the policy asks before leaving the project, and the approval gates are what stands behind it."
    # What the sandbox is and is not: it binds / read-only, so it confines what a command writes and
    # not what it reads. The launcher's local state and its handover file are hidden; every other file on
    # the machine, the rest of the sealed set included, is readable inside it. What refuses those is the
    # policy, and saying otherwise here would offer a wall that is not there.
    return "native mode: no container boundary; the policy asks before leaving the project, and bubblewrap confines what Exec writes while tools.exec.sandbox = workspace (the default here). It binds the filesystem read-only rather than hiding it, so it is a wall against writing, not against reading, apart from the launcher's own folder and token, which it hides."


BWRAP_LOCATIONS = ("/usr/bin/bwrap", "/bin/bwrap", "/usr/local/bin/bwrap", "/usr/sbin/bwrap", "/run/current-system/sw/bin/bwrap")
"""Where a system package puts bubblewrap. Nothing else is trusted: the sandbox was started as
whatever ``bwrap`` came first on ``PATH``, and ``PATH`` includes folders a session writes (a
virtualenv, ``~/.local/bin``), so a command could plant a ``bwrap`` that only pretended to be a wall
and every later sandboxed command would run through it."""

_bwrap_path: str | None = None
_bwrap_path_resolved = False


def bwrap_path() -> str | None:
    """The absolute path of the system's bubblewrap, or None; resolved once and remembered.

    A candidate counts only when it is a regular executable file owned by root and writable by no
    one else, in a folder of the same kind, so neither the file nor its folder can be swapped by
    the user the agent runs as.
    """
    global _bwrap_path, _bwrap_path_resolved
    if _bwrap_path_resolved:
        return _bwrap_path
    _bwrap_path = next((candidate for candidate in BWRAP_LOCATIONS if _trusted_executable(Path(candidate))), None)
    _bwrap_path_resolved = True
    return _bwrap_path


def _trusted_executable(path: Path) -> bool:
    try:
        resolved = path.resolve(strict=True)
        for node in (resolved, resolved.parent):
            info = node.stat()
            if info.st_uid != 0 or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
                return False
        return resolved.is_file() and os.access(resolved, os.X_OK)
    except OSError:
        return False


def bwrap_status() -> str:
    """Whether bubblewrap can create namespaces here: "ok", or why not.

    In a container the usual answer is Docker's default seccomp profile; on a machine it is a kernel
    that forbids unprivileged user namespaces, which Ubuntu 24.04 and Debian 13 do out of the box. A
    third is a ``/proc`` that is not this process's own (:mod:`daedalus.tools.sandbox_health`), which is
    checked first and, in the agent's container, put right. The probe runs the sandbox's own flags, so
    what it answers is what the sandbox would do, and the answer is kept for :data:`PROBE_SECONDS`.

    Blocking (it runs a subprocess): call it through ``asyncio.to_thread`` from the event loop.
    """
    global _bwrap_state, _bwrap_probed_at
    if _bwrap_state is not None and time.monotonic() - _bwrap_probed_at < PROBE_SECONDS:
        return _bwrap_state
    _bwrap_probed_at = time.monotonic()
    if not sys.platform.startswith("linux"):
        # bubblewrap is a Linux facility built on user namespaces. There is nothing to probe for on
        # macOS or Windows, and probing anyway would report it as missing software rather than as
        # the platform it is.
        _bwrap_state = f"bubblewrap is a Linux facility; {sys.platform} has no sandbox for Exec"
        return _bwrap_state
    bwrap = bwrap_path()
    if bwrap is None:
        _bwrap_state = "bwrap is not installed (looked for a root-owned one in " + ", ".join(BWRAP_LOCATIONS) + ")"
        return _bwrap_state
    if sandbox_health.proc_view_problem():
        repaired = sandbox_health.repair_proc_view()
        if problem := sandbox_health.proc_view_problem():
            # Not left to the probe: with a foreign /proc it passes whenever the child's number happens
            # to be a live process of the other namespace, and fails the next command.
            _bwrap_state = problem + (f"; {repaired}" if repaired else "")
            return _bwrap_state
    code, output = _probe([bwrap, *SANDBOX_FLAGS, "true"], timeout=20)
    if code == 0:
        _bwrap_state = "ok"
        return _bwrap_state
    remedy = (
        "this machine restricts unprivileged user namespaces, so a fresh installation starts with tools.exec.sandbox = off; allowing them (sysctl kernel.apparmor_restrict_unprivileged_userns=0) and setting it back to workspace is what turns the sandbox on"
        if _native()
        else "the container needs cap_add SYS_ADMIN and an unconfined seccomp profile"
    )
    _bwrap_state = f"bwrap probe failed: {output}" if code is None else f"bwrap cannot create namespaces here: {output.strip()[:160]} ({remedy})"
    return _bwrap_state


def _probe(argv: list[str], *, timeout: float) -> tuple[int | None, str]:
    """Run a sandbox once and return its exit code (None when it could not run or hung) and its output.

    In a group of its own, with the output in a file and the group killed afterwards: a bubblewrap that
    dies half-way leaves its child blocked and holding whatever it was given, and a probe reading a pipe
    would wait for it to the timeout and then leave it behind.
    """
    with tempfile.TemporaryFile() as output:
        try:
            proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT, start_new_session=True)  # noqa: S603
        except OSError as exc:
            return None, type(exc).__name__
        try:
            code: int | None = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            code = None
        finally:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
        output.seek(0)
        text = output.read(4000).decode("utf-8", "replace")
    return code, text if code is not None else f"TimeoutExpired after {timeout:.0f}s {text}".strip()


def invalidate_bwrap() -> None:
    """Forget the probe's answer, so the next caller probes again."""
    global _bwrap_state
    _bwrap_state = None


def mark_bwrap_broken(reason: str) -> None:
    """Remember that a real command failed in bubblewrap itself, whatever the last probe said, for one probe period."""
    global _bwrap_state, _bwrap_probed_at
    _bwrap_state, _bwrap_probed_at = reason, time.monotonic()


def operator_git_dirs(checkouts: Sequence[Path] | None = None) -> list[Path]:
    """The git directories of the operator's checkouts, which no sandboxed command may write.

    ``checkouts`` defaults to the one this installation runs from, as the environment names it. A
    checkout whose ``.git`` is a file (itself a worktree) has two directories to seal: its own and
    the common one its ``commondir`` names.
    """
    if checkouts is None:
        checkouts = [Path(os.environ.get("BOT_REPO_DIR", "/srv/daedalus"))]
    found: list[Path] = []
    for checkout in checkouts:
        dotgit = checkout / ".git"
        if dotgit.is_dir():
            found.append(dotgit)
            continue
        try:
            text = dotgit.read_text(encoding="utf-8") if dotgit.is_file() else ""
        except OSError:
            text = ""
        if not text.startswith("gitdir:"):
            continue
        gitdir = Path(text.split(":", 1)[1].strip())
        found.append(gitdir)
        try:
            common = (gitdir / "commondir").read_text(encoding="utf-8").strip()
        except OSError:
            common = ""
        if common:
            found.append(Path(os.path.normpath(gitdir / common)))
    return [path for path in dict.fromkeys(found) if path.is_dir()]


GUEST_SYSTEM_PATHS = ("/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/etc/alternatives", "/etc/ssl", "/etc/ca-certificates", "/etc/ld.so.cache", "/etc/passwd", "/etc/group")
"""What a guest's command sees of the machine, read-only. A list of what is there, not of what is hidden: the
ordinary sandbox binds the whole disk and hides what it knows of, and anything it does not know of (a state
file, a token beside a socket, an SSH key) was one built path away."""
GUEST_LIMITS = ("--fsize=2147483648", "--cpu=600", "--core=0")
"""What each process of a guest's command may take: a 2 GiB file, ten minutes of processor. The bounds on the command
as a whole, memory among them, are in :mod:`daedalus.tools.guest_box`. An address space limit stood here and is gone
on purpose: it bounded one process only, and at 8 GiB it broke ``vite`` and ``vitest``, because V8 reserves about
10 GiB of address space, not memory, for one WebAssembly instance. The cgroup counts what is really used."""
GUEST_ENVIRONMENT = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/tmp", "LANG": "C.UTF-8", "TERM": "dumb"}
"""A guest's command starts from these and nothing else, so no credential of the bot's can be inherited."""
_guest_sandbox_state: str | None = None
_guest_limits_state: str | None = None


def is_guest_turn(session_id: str | None) -> bool:
    store = operator_secrets.shared()
    return bool(session_id) and store is not None and store.is_held_back(session_id or "")


def guest_sandbox_args(*, writable: Sequence[Path] = (), readable: Sequence[Path] = (), layers: Sequence[str] = (), tmp: str = "") -> list[str]:
    """The sandbox of a guest's command: an empty root with the system binaries and this chat's folder.

    No network namespace is shared, which is what takes the key proxy, the app's API, the door and the
    LAN out of reach at once, by name or by address. The environment is cleared, and the process tree dies
    with the command, so nothing a guest starts can still be running when the turn is over.

    ``layers`` and ``tmp`` are what :mod:`daedalus.tools.guest_box` made, one layer per real ``writable`` path in
    order: the sandbox shows each at the folder's own path, and its ``/tmp`` comes from the same capped space.
    """
    # Each namespace by name, and not ``--unshare-all``: that one asks for a user namespace too, and inside
    # Docker the kernel will not mount /proc in one, because Docker masks parts of it. Measured in the image:
    # the sandbox could not be made at all, where it matters most. As root, capabilities go by hand instead.
    argv = [
        "--unshare-pid", "--unshare-ipc", "--unshare-uts", "--unshare-cgroup-try", "--cap-drop", "ALL", "--die-with-parent", "--new-session", "--clearenv",
        "--tmpfs", "/", "--dev", "/dev", "--proc", "/proc", *(("--bind", tmp, "/tmp") if tmp else ("--tmpfs", "/tmp")),
    ]
    if not _guest_network_outside():
        argv.insert(0, "--unshare-net")
    for path in (*GUEST_SYSTEM_PATHS, sys.prefix):
        argv += ["--ro-bind-try", path, path]
    for name, value in GUEST_ENVIRONMENT.items():
        argv += ["--setenv", name, value]
    bound: set[str] = set()
    for index, path in enumerate(_real_folders(writable)):
        bound.add(str(path))
        argv += ["--bind", layers[index] if layers else str(path), str(path)]
    for path in readable:
        if not path.is_symlink() and path.is_dir() and str(path) not in bound:
            bound.add(str(path))
            argv += ["--ro-bind", str(path), str(path)]
    return argv


def _real_folders(paths: Sequence[Path]) -> list[Path]:
    """The paths that can be bound, each once. A bind needs a real directory at both ends."""
    return list({str(path): path for path in paths if not path.is_symlink() and path.is_dir()}.values())


def _guest_network_outside() -> bool:
    """Whether the empty network namespace is made around bubblewrap rather than by it.

    As root in a container it has to be. Bubblewrap's own ``--unshare-net`` brings up loopback, which needs
    ``NET_ADMIN``, and the agent's container has only ``SYS_ADMIN``, which is enough to make a namespace.
    Giving the whole container ``NET_ADMIN`` for this would be the wrong trade: a namespace nobody set
    up has no interface up at all, not even loopback, which is exactly what is wanted here.
    """
    return os.geteuid() == 0


def guest_sandbox_argv(bwrap: str, *, writable: Sequence[Path] = (), readable: Sequence[Path] = ()) -> list[str]:
    """The command prefix of a guest's sandbox."""
    prefix = [shutil.which("unshare") or "/usr/bin/unshare", "--net"] if _guest_network_outside() else []
    # Around bwrap and not inside: the limits are inherited, and a binary the sandbox does not hold cannot fail here.
    limits = [shutil.which("prlimit") or "/usr/bin/prlimit", *GUEST_LIMITS]
    return [*prefix, *limits, bwrap, *guest_sandbox_args(writable=writable, readable=readable)]


def guest_box_argv(bwrap: str, *, writable: Sequence[Path] = (), readable: Sequence[Path] = (), limits: dict[str, int] | None = None) -> list[str]:
    """The command prefix a guest's command really runs with: its limits as a whole around that sandbox.

    ``--mount`` is what keeps the capped layers and the writable cgroup view away from everything else the agent
    runs, and takes them down with the command. The sandbox is the box's child, so it holds the per-process limits
    and the box, which still has work to do when the command ends, does not.
    """
    folders = _real_folders(writable)
    layers = [guest_box.layer_paths(index)[2] for index in range(len(folders))]
    sandbox = [shutil.which("prlimit") or "/usr/bin/prlimit", *GUEST_LIMITS, bwrap, *guest_sandbox_args(writable=folders, readable=readable, layers=layers, tmp=guest_box.TMP)]
    spec = {"folders": [str(path) for path in folders], **({"limits": limits} if limits else {})}
    return [shutil.which("unshare") or "/usr/bin/unshare", "--net", "--mount", sys.executable, "-I", "-S", guest_box.__file__, json.dumps(spec), *sandbox]


def guest_sandbox_status() -> str:
    """``ok`` when that sandbox can really be made here, or why not. Stricter than :func:`bwrap_status`,
    which does not ask for a network namespace. Blocking: call it through ``asyncio.to_thread``."""
    global _guest_sandbox_state
    if _guest_sandbox_state == "ok":
        return _guest_sandbox_state
    status = bwrap_status()
    bwrap = bwrap_path()
    if status != "ok" or bwrap is None:
        return status
    try:
        probe = subprocess.run([*guest_sandbox_argv(bwrap), "/bin/sh", "-c", "true"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"bwrap probe failed: {type(exc).__name__}"
    _guest_sandbox_state = "ok" if probe.returncode == 0 else f"the guest sandbox cannot be made here: {(probe.stderr or probe.stdout).strip()[:120]}"
    return _guest_sandbox_state


def guest_limits_status() -> str:
    """``ok`` when a command can really be held to the bounds of :mod:`daedalus.tools.guest_box` here, or why not.

    The probe is the real thing, one empty command through it, so this answers for this kernel, this cgroup setup
    and this container and not for a list of what ought to work. The first one, once per container, is also what
    moves the container's processes aside. A native installation does not get that far: it has no cgroup to give
    away and is not root, and nothing here takes root's place. Blocking: call it through ``asyncio.to_thread``.
    """
    global _guest_limits_state
    if _guest_limits_state == "ok":
        return _guest_limits_state
    if _native() or not sys.platform.startswith("linux") or os.geteuid() != 0:
        return "the limits on a guest's command need the agent's container: a cgroup of its own, and root in it"
    bwrap = bwrap_path()
    if bwrap is None:
        return "no sandbox to put limits around"
    try:
        probe = subprocess.run([*guest_box_argv(bwrap), "/bin/sh", "-c", "true"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"limits probe failed: {type(exc).__name__}"
    _guest_limits_state = "ok" if probe.returncode == 0 else f"the limits on a guest's command cannot be set here: {(probe.stderr or probe.stdout).strip()[:200]}"
    return _guest_limits_state


def folders_with_keys(state: str) -> list[Path]:
    """The folder of the provider keys and every folder the launcher keeps a copy of it in.

    The folder and not the file: the key proxy saves a key by renaming a new file over the old one, and the
    kernel drops a mount from a name that is renamed over, in every namespace. Measured with a real sandbox: a
    command already running when a key was saved read ``/dev/null`` before the save and the new keys after it.
    Nothing in a sandbox needs this folder: the proxy that reads and writes the file is outside it, and the ssh
    material in it reaches a command through ``~/.ssh``, where the supervisor copies it at start.

    The copies are the sealed set's (:attr:`daedalus.config.Settings.sealed_paths`), named again because that
    module imports this one. A backup is an archive of the data folder, keys included, one built path away.
    Resolved, because bubblewrap cannot mount over a name that is a link, and would refuse every command.
    """
    secrets = os.environ.get("DAEDALUS_SECRETS", "").strip()
    found = [Path(secrets)] if secrets else []
    if state:
        data = Path(state).parent
        found += [Path(state) / "secrets", data / "backups", data / "upgrade", data.parent / ".daedalus-update", *sorted(data.parent.glob(f".{data.name}-slot-*"))]
    return [folder.resolve() for folder in found if folder.is_dir()]


def hidden_installation_paths(state: str) -> tuple[list[Path], list[Path]]:
    """What a native installation hides from a sandboxed command: folders, covered by an empty one, and files,
    covered by an empty file. Resolved, and only what is there, for the reasons :func:`folders_with_keys` gives.

    The state folder whole, as the policy seals it whole (:attr:`daedalus.config.Settings.sealed_paths`): the
    database with the app's API token in it, ``config.toml``, the sign-in link. A folder because the database
    and its journal are written by rename and by new files, which a cover on a file does not survive. The
    environment file the launcher keeps the Telegram token and the API hash in is a file at the top of the data
    folder, beside the workspaces, so it can only be covered as a file; the launcher writes it in place
    (``os.WriteFile``), which keeps the cover on, and a test reads the launcher to keep it so.
    """
    folders: list[Path] = []
    if state and Path(state).is_dir():
        folders.append(Path(state).resolve())
    folders += folders_with_keys(state)
    files: list[Path] = []
    for named in (os.environ.get("DAEDALUS_ENV_FILE", "").strip(),):
        if named and Path(named).is_file():
            files.append(Path(named).resolve())
    return folders, files


DAEMON_RUN_DIRS = ("TERMINALS_CONTAINER_DIR", "TERMINALS_HOST_DIR", "BROWSER_CONTAINER_DIR", "BROWSER_HOST_DIR", "BROWSER_USER_DIR", "COMPUTER_HOST_DIR", "GUEST_RUN_DIR", "GUEST_TOKEN_DIR")
"""The environment names of the daemons' run directories, the set :attr:`daedalus.config.Settings.sealed_everywhere`
reads, named again because that module imports this one. Each holds a token: a terminal daemon's opens a shell (on
the host environment, one on the operator's machine), a browser daemon's drives browsers with their logins, the
desktop daemon's sees the screens, the guest door's admits strangers."""
CONTAINER_PRIVATE_FOLDERS = ("/var/lib/telegram-bot-api",)
"""What the agent's container holds that no command of it needs: the local Bot API server's files, in a folder
named after the bot's token. The host copies a file it was sent from there into the workspace's inbox itself."""
CLIENT_LOGIN_FOLDERS = (".claude", ".codex", ".gemini/antigravity-cli")
"""The folders, under the home, the native clients keep their logins in. The agent's container has them
mounted so that the clients it starts are signed in; the tokens in them are the clients' and no command of
the agent's has a use for them, nor for the history of the operator's own work with those clients that lies
beside them. Whole folders, because a client saves a refreshed token by renaming a new file over the old."""
STATE_SHOWN_BACK = ("skill-drafts",)
"""Folders of the state folder a sandboxed command is shown again, read-only, under the cover: the skill drafts
(:data:`daedalus.host.skills.DRAFTS_DIR`), which SkillDraft writes there and then tells the agent to copy into a
worktree. They are the agent's own writing, already redacted, and the copy is a ``cp -r`` in Exec."""


def hidden_everywhere(state: str) -> tuple[list[Path], list[Path], list[Path]]:
    """What no sandboxed command sees, in the agent's container as natively: folders covered by an empty one,
    files covered by an empty file, and folders inside the covers shown again read-only. Resolved, and only what
    is there, for the reasons :func:`folders_with_keys` gives.

    In the container the agent runs as root beside the state volume, so a file mode protects nothing and the
    policy's reading of a command's words was all that stood between a command and ``daedalus.sqlite`` with
    the app's API token, its journal, ``config.toml``, ``supervisor.token`` and ``secrets/``. The state folder
    is covered whole, as natively, because the database and its journal are written by rename and by new files.
    Beside it: the daemons' run directories and their tokens; the supervisor's socket, which restarts and
    rebuilds the installation and is the host's to dial; the Bot API server's files; and the checkouts'
    ``.env``, where compose keeps the Telegram token and the GitHub tokens. That one is a file in the checkout
    the agent reads, so it can only be covered as a file. Natively the launcher's own file is
    ``DAEDALUS_ENV_FILE`` (:func:`hidden_installation_paths`).
    """
    folders: list[Path] = []
    files: list[Path] = []
    shown: list[Path] = []
    if state and Path(state).is_dir():
        folders.append(Path(state).resolve())
        shown += [Path(state).resolve() / name for name in STATE_SHOWN_BACK if (Path(state) / name).is_dir()]
    named = [os.environ.get(name, "").strip() for name in DAEMON_RUN_DIRS]
    if not _native():
        # Natively the supervisor is the launcher, reached over loopback with a token in the state folder, and
        # a socket's folder there could be the operator's whole runtime directory. The container's is its own.
        socket = os.environ.get("SUPERVISOR_SOCKET", "").strip()
        parent = Path(socket).parent if socket else None
        named += [str(parent) if parent is not None and parent not in (Path("/"), Path("/run"), Path("/var/run"), Path("/tmp")) else "", *CONTAINER_PRIVATE_FOLDERS]
        # Natively the home is the operator's own and these folders are theirs to use from any command; in
        # the container they are there for the clients alone.
        named += [str(Path.home() / folder) for folder in CLIENT_LOGIN_FOLDERS]
    folders += [Path(raw).resolve() for raw in named if raw and Path(raw).is_absolute() and Path(raw).is_dir()]
    checkout = os.environ.get("BOT_REPO_DIR", "").strip()
    if checkout and (Path(checkout) / ".env").is_file():
        files.append((Path(checkout) / ".env").resolve())
    return list(dict.fromkeys(folders)), list(dict.fromkeys(files)), shown


def hidden_installation(writable: Sequence[str] = (), readable: Sequence[str] = ()) -> list[str]:
    """What covers the installation's private files in a command's sandbox: :func:`hidden_everywhere` always,
    and natively the launcher's files beside it (:func:`hidden_installation_paths`). Nothing here may fail a
    command over a path that is not there, so each one is named only when it is.

    ``writable`` is what the sandbox bound writable before this: a path of it inside a hidden folder is bound
    again after the cover, because the host opened it for the command, and a cover laid over it would leave
    the command an empty directory where its work is. None is inside the keys' folders or the real state
    folder, which the policy seals; a benchmark's state folder holds its own workspaces. ``readable`` goes the
    same way read-only: a session whose folder is read-only has its command logs in the state folder
    (:func:`daedalus.host.services.session_scratch_dir`), and its commands read them there."""
    argv: list[str] = []
    local = os.environ.get("DAEDALUS_LOCAL", "").strip()
    if local and Path(local).is_dir():
        argv += ["--tmpfs", local]
    state = os.environ.get("STATE_DIR", "").strip() or os.environ.get("DAEDALUS_STATE", "").strip()
    handover = Path(state).parent / "launcher.json" if state else None
    if _native() and handover is not None and handover.is_file():
        argv += ["--ro-bind", "/dev/null", str(handover)]
    folders, files = hidden_installation_paths(state) if _native() else ([], [])
    everywhere, covered, shown = hidden_everywhere(state)
    folders = list(dict.fromkeys([*folders, *everywhere]))
    files = list(dict.fromkeys([*files, *covered]))
    for folder in folders:
        argv += ["--tmpfs", str(folder)]
    for file in files:
        argv += ["--ro-bind", "/dev/null", str(file)]
    keys = folders_with_keys(state)

    def under_a_cover(path: Path) -> bool:
        return any(path == f or f in path.parents for f in folders) and not any(path == k or k in path.parents for k in keys)

    # Read-only first, so that a writable path inside a read-only one is bound over it and stays writable.
    for path in [*shown, *(Path(raw).resolve() for raw in readable)]:
        if under_a_cover(path) and path.is_dir():
            argv += ["--ro-bind", str(path), str(path)]
    for raw in writable:
        path = Path(raw).resolve()
        if under_a_cover(path):
            argv += ["--bind", str(path), str(path)]
    return argv


def _readable(services: Any) -> list[Path]:
    """What a session's command reads beside the root: its workspace, and its command logs where the host keeps
    them for a read-only folder, in the state folder the sandbox otherwise covers."""
    log_root = getattr(services, "log_root", None)
    return [services.workspace_dir, *([log_root] if log_root is not None else [])]


async def sandbox_argv(
    command: str, exec_config: Any, *, writable: Sequence[Path], sealed: Sequence[Path] | None = None, session_id: str | None = None, readable: Sequence[Path] = (),
) -> tuple[list[str], bool]:
    """The argv to run ``command`` with: plain bash, or bash inside bubblewrap when the sandbox is on.

    The sandbox binds the whole filesystem read-only, makes ``writable`` (the session's writable
    walls and the paths the host opened for it, from ``SessionServices.sandbox_writable``) and any
    configured extra path writable, gives the command a private /tmp and PID namespace, and dies
    with the parent so a timeout kill cannot leave it behind. Everything else is entered read-only.
    The GPU's render nodes the container was given are bound in as devices (:func:`gpu_binds`).

    The session's workspace is not bound on its own account: a workspace in a folder marked
    read-only must stay read-only here too, and whether it is writable is the walls' answer.

    The operator's checkouts' git directories (``sealed``, by default :func:`operator_git_dirs`) are
    bound read-only last, over whatever the writable binds opened, so no wall, opened worktree or
    configured extra path can make them writable. A session once rewrote a worktree's ``commondir``
    inside the operator's ``.git`` through exactly such a bind, and every ``git fetch`` in the
    checkout failed until the entries were removed by hand. Self-development's worktrees belong to a
    repository of the agent's own, so nothing a session legitimately does needs these directories.

    The folder of the operator's secrets' files is hidden behind an empty one, and only the scopes
    ``session_id`` draws from are bound back, read-only: the read-only root bind would otherwise show a
    session every other chat's and project's secrets.

    The launcher's local state goes the same way, its handover file is covered, and so are the provider
    keys' folder with the copies of it, the state folder and the launcher's environment file: the first
    holds the tokens of the public address and of the daemons, the second a token that runs the
    installation, the third ``keyproxy.env``, the fourth the database with the app's API token, the last
    the Telegram token. The policy refuses a command that names them, by matching words, and a command
    that builds the path is not one it can read. Here there is simply nothing at that path. In the agent's
    container the state volume, the daemons' run directories, the supervisor's socket and the checkouts'
    ``.env`` are covered the same way (:func:`hidden_everywhere`); the policy there does not even read the
    words for the state folder.
    """
    global _warned_missing_bwrap
    plain = shell_argv(command)
    if is_guest_turn(session_id):
        # Whatever the operator chose for their own commands: this one is a stranger's, and there is no
        # plain path. A guest's turn never runs a command it cannot wall in.
        status = await asyncio.to_thread(guest_sandbox_status)
        bwrap = bwrap_path()
        if status != "ok" or bwrap is None:
            raise SandboxUnavailable(f"a guest's turn runs commands only in the sandbox, and it cannot be made here: {status}")
        limits = await asyncio.to_thread(guest_limits_status)
        if limits != "ok":
            raise SandboxUnavailable(f"a guest's turn runs commands only within its limits: {limits}")
        return [*guest_box_argv(bwrap, writable=writable, readable=readable), *plain], True
    if getattr(exec_config, "sandbox", "off") != "workspace" or sandbox_health.suspended:
        return plain, False
    status = await asyncio.to_thread(bwrap_status)
    if status != "ok":
        if not _warned_missing_bwrap:
            logging.getLogger(__name__).warning("tools.exec.sandbox=workspace but the sandbox is unavailable (%s); commands are refused until it is", status)
            _warned_missing_bwrap = True
        # Fail closed: a sandbox the operator asked for and did not get is not a warning, it is a missing wall.
        await sandbox_health.report_down(status)
        raise SandboxUnavailable(status)
    await sandbox_health.report_up()
    bwrap = bwrap_path()
    if bwrap is None:
        raise SandboxUnavailable("no root-owned bwrap was found in " + ", ".join(BWRAP_LOCATIONS))
    # The GPU right after the fresh /dev it would otherwise be missing from (gpu_binds): the operator passed it
    # into the container for their agent's commands, so a browser test draws on it rather than on the CPU.
    argv = [bwrap, *SANDBOX_FLAGS, *gpu_binds()]
    # The shared package caches are writable here and nowhere else: uv, npm and Playwright write their
    # cache on every install, and with the root bound read-only `uv add` failed on ~/.cache/uv.
    paths = [*writable, *package_cache.writable_dirs(), *[Path(p) for p in getattr(exec_config, "sandbox_extra_writable", [])]]
    bound: set[str] = set()
    for path in paths:
        # A bind needs a real directory at both ends: a symlink or a file here makes bubblewrap refuse the
        # whole command, which is a broken sandbox for everything, not one path left read-only.
        if path.is_symlink() or not path.is_dir() or str(path) in bound:
            continue
        bound.add(str(path))
        argv += ["--bind", str(path), str(path)]
    for path in operator_git_dirs() if sealed is None else sealed:
        if not path.is_symlink() and path.is_dir():
            argv += ["--ro-bind", str(path), str(path)]
    store = operator_secrets.shared()
    if store is not None and store.files_dir is not None and store.files_dir.is_dir():
        argv += ["--tmpfs", str(store.files_dir)]
        for scope in store.scope_dirs(session_id or ""):
            if scope.is_dir():
                argv += ["--ro-bind", str(scope), str(scope)]
    return argv + hidden_installation(sorted(bound), [str(path) for path in readable]) + shell_argv(command), True


# Environment names a tool's subprocess may inherit. Everything else —
# including any secret name the bot's environment gains later — stays in
# the bot's process unless the caller passes it explicitly through the
# tool's ``env`` parameter.
_SAFE_ENV_BASE = frozenset({
    # process basics
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "TERM", "HOSTNAME", "PWD", "SHLVL",
    "TMPDIR", "TEMP", "TMP",
    # locale / timezone
    "LANG", "LANGUAGE", "LC_ALL", "LC_CTYPE", "TZ",
    # editor / pager preferences (harmless)
    "EDITOR", "VISUAL", "PAGER",
    # apt in the sandbox
    "DEBIAN_FRONTEND",
    # python / uv runtime (the bot's toolchain)
    "PYTHONUNBUFFERED", "PYTHONPATH", "PYTHONDONTWRITEBYTECODE",
    # network: a proxy or a private CA the container was given must reach every client
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "NODE_EXTRA_CA_CERTS",
    # git over ssh
    "SSH_AUTH_SOCK",
    # git authentication: the supervisor's credential helper reads GH_TOKEN, and gh reads it too.
    # Kept on purpose: the operator wants the shell able to fetch, push and use gh; the token is
    # the agent's own (a fine-grained PAT scoped to its repositories).
    "GH_TOKEN", "GH_ORG_TOKEN",
    # The headless Chromium the browser skills drive (Playwright's browser store, Lighthouse's binary).
    "PLAYWRIGHT_BROWSERS_PATH", "CHROME_PATH",
})
"""Names inherited by a tool's subprocess. Prefixes in :data:`_SAFE_ENV_PREFIXES` are inherited as well."""

_SAFE_ENV_PREFIXES = ("GIT_", "UV_", "PIP_", "NPM_CONFIG_", "NODE_", "LC_", "XDG_", "DAEDALUS_", "CARGO_", "GOPATH", "GOFLAGS", "JAVA_")
"""Variable families a toolchain reads; none of them carries the bot's own credentials."""

_SECRET_ENV = re.compile(r"^(TELEGRAM_.*|KEYPROXY_.*|.*_API_KEY|.*_SECRET|.*_PASSWORD|GITHUB_TOKEN)$")
"""Never inherited even when a prefix would admit them."""


def _own_checkout(cwd: str | Path | None) -> bool:
    """Whether ``cwd`` lies in the checkout this installation runs from."""
    if cwd is None:
        return False
    return Path(cwd).resolve().is_relative_to(Path(os.environ.get("BOT_REPO_DIR", "/srv/daedalus")).resolve())


def shell_environment(session_id: str, extra: dict[str, str] | None = None, *, cwd: str | Path | None = None) -> dict[str, str]:
    """The environment a tool's subprocess gets: what a shell and its toolchains need, without the bot's own credentials.

    The operator's secrets the session may use are in it (``DAEDALUS_SECRET_<NAME>`` and ``…_FILE``): this
    is the one door every command, job, check, service and hook script of a session goes through.

    This is hygiene, not containment: the bot's Telegram and provider credentials do not
    propagate into child processes and their logs, but a shell in the same container can still
    read the parent's environment through ``/proc``. A caller that needs a specific value passes
    it through the tool's ``env`` parameter.

    The package caches are the shared ones of :mod:`daedalus.tools.package_cache`, outside every
    workspace and writable in the sandbox; a guest's turn gets none of them.

    ``UV_PROJECT_ENVIRONMENT`` names the bot's own virtualenv and goes only to a command running in
    the bot's own checkouts (``cwd``). Handed to every command, it made ``uv add`` in any workspace
    project install into that virtualenv instead of the project's ``.venv``, which the sandbox
    mounts read-only: the agent saw "Read-only file system" and could not add a library at all.
    """
    if is_guest_turn(session_id):
        # Not the list below with some names taken out. That list keeps GH_TOKEN on purpose, for the
        # operator's own commands, and a list of what to remove is short of the next credential.
        return dict(GUEST_ENVIRONMENT)
    env = {k: v for k, v in os.environ.items() if (k in _SAFE_ENV_BASE or k.startswith(_SAFE_ENV_PREFIXES)) and not _SECRET_ENV.match(k)}
    if not _own_checkout(cwd):
        env.pop("UV_PROJECT_ENVIRONMENT", None)
    # Never one of the host's own: the prefix is the operator's handed-over secrets', and only the session's
    # own go in, below.
    env = {k: v for k, v in env.items() if not k.startswith(operator_secrets.ENV_PREFIX)}
    if (store := operator_secrets.shared()) is not None:
        env.update(store.environment(session_id))
    # Over whatever the host was started with: the image's browser folder and the launcher's own uv
    # cache are read-only to a command, and a cache a command cannot write is one `uv add` fails on.
    env.update(package_cache.environment())
    env.update(extra or {})
    if agent_bin := os.environ.get("DAEDALUS_AGENT_BIN", ""):
        env["PATH"] = agent_bin + os.pathsep + env.get("PATH", "")
    env["DAEDALUS_SESSION_ID"] = session_id
    return env


def _with_secrets(session_id: str, command: str, env: dict[str, str] | None, *, remote: bool, tool: str = "Exec") -> tuple[str, dict[str, str] | None]:
    """The command with the operator's secrets' placeholders turned into their variables, and the
    environment it runs with. A local command gets the variables from :func:`shell_environment`; a
    command on another machine (the operator's host) gets them here, without the file paths, which name
    files on this one. Whatever the command names is recorded as a use."""
    store = operator_secrets.shared()
    if store is None:
        return command, env
    command, named = store.rewrite_command(command, session_id)
    if named:
        store.record_use(named, f"{tool} in {session_id}")
    if remote and (variables := store.environment(session_id, files=False)):
        env = {**variables, **(env or {})}
    return command, env


@search_hint(
    "run shell command bash terminal script execute install output "
    "выполнить выполни запустить запусти команду баш шелл скрипт консоль шелле"
)
@tool(
    name="Exec",
    description=(
        "Run a shell command with bash. The working directory defaults to the session "
        "workspace. Output (stdout and stderr, interleaved) is returned; very long output "
        "is clipped to its head and tail and the whole of it is kept in a file the result names. "
        "A command still running after a couple of minutes is not stopped: it moves to the background "
        "by itself, the same process carrying on as a job, and the result gives its job id and its "
        "output so far. timeout_seconds sets how long this call blocks before that happens; it never "
        "kills the command (put `timeout 30 …` in the command for a hard deadline). "
        "background=true starts the command as a job and returns at once with a job id — the right "
        "call for what you know will run long or never end (a dev server, a watcher, a long build "
        "you do not need to watch start). JobOutput reads a job's output, JobKill stops it, JobList "
        "shows the jobs. When a job ends you are woken with its outcome and the last lines of its "
        "log, whether you are mid-turn or idle, so end your turn or do other work rather than wait. "
        "Never poll it, never start it with `nohup … &` (nothing reports such a process), never wait "
        "with `pgrep -f` (it matches its own shell); JobWait waits for a pid, a file, a log line or a "
        "port. service=true starts a server as a job that is expected to keep running."
    ),
)
async def exec_command(
    context: ToolContext,
    command: str,
    cwd: str | None = None,
    timeout_seconds: int | None = None,
    env: dict[str, str] | None = None,
    background: bool = False,
    service: bool = False,
) -> ToolResult:
    if (reason := self_match_reason(command)) is not None:
        return error(context, f"refused: {reason}")
    if service or background:
        return await start_job(context, command, cwd, env, kind="service" if service else "job")
    result = await _run(context, command, cwd, timeout_seconds, env)
    note = orphan_note(command, sandboxed="sandbox=workspace" in result.content.split("\n", 1)[0])
    return result.model_copy(update={"content": result.content + note}) if note else result


async def start_job(context: ToolContext, command: str, cwd: str | None, env: dict[str, str] | None, *, kind: str = "job", label: str = "") -> ToolResult:
    """Start ``command`` as a background job of the session, wherever its commands run."""
    services = services_for(context)
    workdir = services.resolve(cwd)
    command, env = _with_secrets(context.session_id, command, env, remote=services.exec_backend is not None)
    if services.exec_backend is not None:
        return await _start_remote_job(context, services, command, workdir, env, kind=kind, label=label)
    if not workdir.exists():
        return error(context, f"working directory does not exist: {workdir}")
    return await _start_job(context, services, command, workdir, env, kind=kind, label=label)


def _foreground_seconds(context: ToolContext, services: Any, timeout_seconds: int | None) -> float:
    """How long a command holds the call before it moves to the background.

    An explicit ``timeout_seconds`` is how long the model is willing to block on this command, not a
    deadline to kill it at: the command is kept at that moment like any other. Killing it would throw
    away the work the operator wanted kept, and a model that asked for more time was asking to wait
    longer, never to lose the build at the end of the wait; a command that must not outlive a
    deadline says so itself (``timeout 30 make``). Either way the wait is held under the tool's own
    timeout, which cancels the call, and a cancelled call still kills its command.
    """
    asked = float(timeout_seconds) if timeout_seconds else float(tool_config(context).exec.background_after_seconds)
    room = max(1.0, float(services.tool_timeout_seconds) - FOREGROUND_WAIT_MARGIN)
    return max(0.1, min(asked, room))


def _hands_over(backend: Any) -> bool:
    """Whether the machine a session's commands run on can keep one past its foreground time."""
    can = getattr(backend, "can_hand_over", None)
    return callable(can) and bool(can()) and callable(getattr(backend, "run_or_hand_over", None))


def _new_job(services: Any, context: ToolContext | None = None) -> tuple[str, Path]:
    """A job id unique in the session, and the log its output goes to.

    Given the tool call, the id comes from the call's own id, so the same call made again gets the
    same one: a remote conversation's call parked by a dropped link is made again when the terminal is
    back, and the terminal, which may already have taken the first request and kept its command as a
    job, knows that job by the id the first request named. Elsewhere the clock tells jobs apart.
    """
    jobs = _jobs(services)
    call = str(context.metadata.get("tool_call_id") or "") if context is not None else ""
    tag = int(hashlib.sha1(call.encode()).hexdigest()[:8], 16) % 1000000 if call else int(time.time() * 1000) % 1000000
    job_id = f"job-{len(jobs) + 1}-{tag}"
    return job_id, services.logs_dir(".jobs") / f"{job_id}.log"


def _on(job: RemoteJob) -> str:
    """Where a job of another machine runs, as a result says it."""
    where = job.where
    if where == "host":
        return " on the host"
    return " on the operator's terminal" if where.startswith("device:") else f" on {where}"


def _moved_header(elapsed: float, workdir: Path, job: Job | RemoteJob, *, where: str = "") -> str:
    """The first lines of a result whose command went on as a job: what happened, and what not to do now."""
    pid = job.pid if isinstance(job, RemoteJob) else (job.process.pid if job.process is not None else 0)
    return (
        f"still running after {elapsed:.1f}s cwd={workdir}{where} — moved to the background as {job.id} (pid {pid}), "
        f"the same process carrying on; its output so far is below and all of it, with what follows, is in {job.log}.\n"
        f"You are woken with its outcome when it ends: end your turn or get on with other work, and do not poll it "
        f"or wait for it. JobOutput reads it, JobKill stops it."
    )


GUEST_RAN_OUT_NOTE = "[this command ran past its {seconds:.0f} seconds and was stopped. A stopped command keeps nothing: what it wrote in the folder is gone. Give it a longer timeout_seconds.]"


async def _run(context: ToolContext, command: str, cwd: str | None, timeout_seconds: int | None, env: dict[str, str] | None, *, kind: str = "job", label: str = "") -> ToolResult:
    """One command in the foreground, to its end, or to its foreground time and on as a job of ``kind``.

    A command bubblewrap itself refused never started, so it is safe to run again: the probe is dropped,
    asked again, and when it passes the command is run once more. A second refusal, or a probe that fails,
    is the sandbox being down, and the agent is told so in place of a failed command — a raw ``bwrap:``
    line with ``exit_code=1`` read as its own mistake, and sent one model off converting a video in a
    browser for dozens of steps because "the shell is broken".
    """
    result = await _run_once(context, command, cwd, timeout_seconds, env, kind=kind, label=label)
    reason = bwrap_refusal(command, result)
    if reason is None or is_guest_turn(context.session_id):
        return result
    invalidate_bwrap()
    if await asyncio.to_thread(bwrap_status) == "ok":
        result = await _run_once(context, command, cwd, timeout_seconds, env, kind=kind, label=label)
        if (again := bwrap_refusal(command, result)) is None:
            return result
        reason = again
    status = await asyncio.to_thread(bwrap_status)
    if status == "ok":
        # The probe passes and the command still cannot be walled in: kept as the answer for a while, so
        # the next commands are refused at once rather than each paying for two failed attempts.
        mark_bwrap_broken(f"commands fail in bwrap itself although its probe passes: {reason}")
        status = await asyncio.to_thread(bwrap_status)
    return await sandbox_unavailable(context, status)


def bwrap_refusal(command: str, result: ToolResult) -> str | None:
    """The line bubblewrap died with, when a sandboxed command failed in bubblewrap before it ran; else None.

    Everything bubblewrap says of its own is one ``bwrap: …`` line, written before the command is started.
    A command that runs bubblewrap itself is the one case where such a line can be the command's, and it is
    left alone.
    """
    if not result.is_error or "bwrap" in command:
        return None
    header, _, body = result.content.partition("\n")
    if "sandbox=workspace" not in header or not header.startswith("exit_code="):
        return None
    lines = [line for line in body.strip().splitlines() if line.strip()]
    if not lines or not lines[0].startswith("bwrap: ") or len(lines) > 3:
        return None
    return lines[0].strip()


async def sandbox_unavailable(context: ToolContext, reason: str) -> ToolResult:
    """The agent's answer when no command can be walled in: not a failed command, and what to do instead."""
    outage = await sandbox_health.report_down(reason)
    return error(context, sandbox_health.agent_text(outage), sandbox_unavailable=True)


async def _run_once(context: ToolContext, command: str, cwd: str | None, timeout_seconds: int | None, env: dict[str, str] | None, *, kind: str = "job", label: str = "") -> ToolResult:
    """:func:`_run` without the second attempt."""
    services = services_for(context)
    workdir = services.resolve(cwd)
    command, env = _with_secrets(context.session_id, command, env, remote=services.exec_backend is not None)
    guest = is_guest_turn(context.session_id)
    if services.exec_backend is not None:
        if guest:
            return error(context, "a guest's turn runs no command on the operator's machine")
        return await _run_elsewhere(context, services, command, workdir, timeout_seconds, env, kind=kind, label=label)
    if not workdir.exists():
        return error(context, f"working directory does not exist: {workdir}")
    after = _foreground_seconds(context, services, timeout_seconds)
    started = time.monotonic()
    environment = shell_environment(context.session_id, env, cwd=workdir)
    try:
        argv, sandboxed = await sandbox_argv(command, tool_config(context).exec, writable=services.sandbox_writable(), session_id=context.session_id, readable=_readable(services))
    except SandboxUnavailable as exc:
        return error(context, str(exc)) if guest else await sandbox_unavailable(context, str(exc))
    proc = await asyncio.create_subprocess_exec(
        *argv,
        cwd=str(workdir),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        env=environment,
        start_new_session=True,
    )
    # The budget belongs to the whole result, so the head and the tail are sized
    # against what is left once the exit-code header and the omitted-bytes note
    # have had their room.
    limit_chars = max(services.max_tool_output_chars - FRAME_CHARS, FRAME_CHARS)
    head_chars = int(limit_chars * 0.7)
    tail_chars = int(limit_chars * 0.25)
    # Bytes, and deliberately generous: one character costs up to 4 of them, so
    # these caps are what it takes to be sure the head and tail buffers hold
    # enough. They bound MEMORY, not the answer — the answer is cut in
    # characters below, which is the unit the model's budget is counted in.
    head_cap = head_chars * 4
    tail_cap = tail_chars * 4
    chunks: list[bytes] = []
    tail_chunks: deque[bytes] = deque()
    tail_size = 0
    total = 0
    spill = _spill_path(services, context)
    spill_fh = None
    spill_written = 0
    spill_capped = False

    async def _pump() -> None:
        nonlocal total, tail_size, spill_fh, spill_written, spill_capped
        assert proc.stdout is not None
        last_progress = time.monotonic()
        while True:
            chunk = await proc.stdout.read(4096)
            if not chunk:
                return
            if total + len(chunk) > head_cap:
                # Past the head: the whole stream goes to a file (up to a cap) and a ring keeps the tail for the answer.
                if spill_fh is None and spill_written == 0:
                    try:
                        spill.parent.mkdir(parents=True, exist_ok=True)
                        _prune_spills(spill.parent)
                        spill_fh = spill.open("wb")
                        spill_fh.write(b"".join(chunks))
                        spill_written = sum(len(c) for c in chunks)
                    except OSError:
                        spill_fh = None
                if spill_fh is not None:
                    if spill_written + len(chunk) <= SPILL_MAX_BYTES:
                        try:
                            spill_fh.write(chunk)
                            spill_written += len(chunk)
                        except OSError:
                            spill_fh.close()
                            spill_fh = None
                            spill_capped = True
                    else:
                        spill_fh.write(b"\n[... spill capped at %d bytes ...]\n" % SPILL_MAX_BYTES)
                        spill_fh.close()
                        spill_fh = None
                        spill_capped = True
            if total < head_cap:
                chunks.append(chunk[: head_cap - total])
            else:
                tail_chunks.append(chunk)
                tail_size += len(chunk)
                while tail_size > tail_cap and len(tail_chunks) > 1:
                    tail_size -= len(tail_chunks.popleft())
            total += len(chunk)
            if services.progress is not None and time.monotonic() - last_progress > 2.0:
                last_progress = time.monotonic()
                tail = chunk.decode("utf-8", "replace").strip().splitlines()
                if tail:
                    await services.progress(tail[-1][:160])

    def _so_far() -> bytes:
        """Everything the command wrote before it moved to the background, as far as it was kept."""
        if total <= head_cap:
            return b"".join(chunks)
        if spill_fh is not None:
            spill_fh.flush()
        if spill_written == total and not spill_capped:
            try:
                return spill.read_bytes()
            except OSError:
                pass
        kept = sum(len(c) for c in chunks) + tail_size
        return b"".join(chunks) + b"\n[... %d bytes written before this went to the background were not kept ...]\n" % max(0, total - kept) + b"".join(tail_chunks)

    output_ended = True
    job: Job | None = None
    ran_out = False
    pump = asyncio.create_task(_pump())
    reading = asyncio.ensure_future(read_until_exit(proc, pump))
    try:
        done, _ = await asyncio.wait({reading}, timeout=after)
        if not done and proc.returncode is not None:
            # The shell has ended and only the short wait for its last output is left: let it finish,
            # so a child left holding the pipe is still named rather than a job made of a dead shell.
            done, _ = await asyncio.wait({reading})
        if done:
            output_ended = reading.result()
        else:
            # Stopped where it stands, between two reads: whatever it read is counted, and the pipe
            # holds the rest for the job's reader.
            reading.cancel()
            pump.cancel()
            await asyncio.gather(reading, pump, return_exceptions=True)
            if spill_fh is not None:
                spill_fh.close()
                spill_fh = None
            # Nothing of a guest's is left running: past its time the command ends, in the cleanup below.
            ran_out = guest
            job = None if guest else _keep_as_job(context, services, proc, command, workdir, sandboxed, _so_far(), started=started, kind=kind, label=label)
    finally:
        if not reading.done():
            reading.cancel()
            await asyncio.gather(reading, return_exceptions=True)
        if not pump.done():
            pump.cancel()
            await asyncio.gather(pump, return_exceptions=True)
        if job is None and proc.returncode is None:
            # A cancelled run (the operator's stop, a steer, a withdrawn message) or a failed write: a
            # command the run no longer wants dies with the call. Only its foreground time running out
            # keeps it, as the job above; it was killed then too, and a long build had to start over.
            try:
                end_tree(proc.pid, hard=True)
            except ProcessLookupError:
                pass
            await proc.wait()
        if spill_fh is not None:
            spill_fh.close()
    elapsed = time.monotonic() - started
    head_text = b"".join(chunks).decode("utf-8", "replace")[:head_chars]
    tail_text = b"".join(tail_chunks).decode("utf-8", "replace")[-tail_chars:] if tail_chars else ""
    # What the model is actually shown, measured back in bytes so the figure
    # below and the spill file speak the same unit as the stream they describe.
    shown = len(head_text.encode("utf-8", "replace")) + len(tail_text.encode("utf-8", "replace"))
    head_text, tail_text = plain_output(head_text), plain_output(tail_text)  # after the count: the figure speaks of the raw stream
    if total > shown:
        if job is not None:
            where = f"all of it is in {job.log}"
        else:
            where = f"full output in {spill}" if spill_written else "the rest was not kept; write the output to a file"
            if spill_written and spill_written < total:
                where = f"the first {spill_written} bytes are in {spill}; write the output to a file for the rest"
        body = head_text + f"\n\n[... {total - shown} of {total} bytes omitted — {where} ...]\n\n" + tail_text
    else:
        body = head_text + tail_text
    if job is not None:
        await _track(services, context.session_id, job)
        header = _moved_header(elapsed, workdir, job, where=" sandbox=workspace" if sandboxed else "")
        return ok(context, f"{header}\n{body}".rstrip(), job_id=job.id, pid=proc.pid, handed_over=True, running=True)
    header = f"exit_code={proc.returncode} elapsed={elapsed:.1f}s cwd={workdir}" + (" sandbox=workspace" if sandboxed else "")
    if not output_ended and sandboxed:
        # Nothing the command started can outlive it in the sandbox: its PID namespace ends with it. What
        # still holds the output is bubblewrap's own child, left blocked when bubblewrap died before
        # letting it go, and it is in this group because it never got as far as a session of its own. It
        # was once named to the agent as "a background process it started", which it had not.
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)
    elif not output_ended:
        body = (body + "\n" if body else "") + BACKGROUND_HOLDER_NOTE.format(group=proc.pid)
    if ran_out:
        body = (body + "\n" if body else "") + GUEST_RAN_OUT_NOTE.format(seconds=after)
    text = f"{header}\n{body}" if body else header
    if (proc.returncode or 0) != 0:
        return error(context, text, exit_code=proc.returncode)
    return ok(context, text, exit_code=proc.returncode)


def _keep_as_job(context: ToolContext, services: Any, proc: asyncio.subprocess.Process, command: str, workdir: Path, sandboxed: bool, so_far: bytes, *, started: float, kind: str, label: str) -> Job:
    """Make a foreground command that is still running a background job of the session, as it runs.

    Its log starts with what it wrote so far, and a reader of its own copies the rest of the pipe in
    as it comes, until the command ends; the job counts as running until that reader is done, so the
    report of its end never misses its last lines. Synchronous on purpose: the caller's cleanup kills
    a command that is not a job yet, and a cancellation landing in an await here would have killed
    the job this was making.
    """
    job_id, log = _new_job(services)
    log.parent.mkdir(parents=True, exist_ok=True)
    _prune_spills(log.parent)
    fh = log.open("wb")
    try:
        fh.write(so_far)
        fh.flush()
    except OSError:
        pass
    # Its age counts from the command's start, not from the moment it was kept: "ended after 4m" is
    # how long the build took.
    job = Job(id=job_id, command=command, cwd=workdir, log=log, process=proc, started=started, sandboxed=sandboxed,
              started_at=time.time() - (time.monotonic() - started), kind=kind, label=label, grown_at=time.monotonic())
    job.drain = asyncio.create_task(_drain(proc, fh), name=f"job-drain:{job_id}")
    _jobs(services)[job_id] = job
    return job


async def _drain(proc: asyncio.subprocess.Process, fh: Any) -> None:
    """Copy a kept command's output into its log until the command has ended and its output with it.

    A write that fails (the disk is full) stops the copying but not the reading: a pipe nobody reads
    fills up and stalls the command, which would turn a full disk into a hung build.
    """
    assert proc.stdout is not None
    stream = proc.stdout
    writing = True

    async def _copy() -> None:
        nonlocal writing
        while chunk := await stream.read(65536):
            if writing:
                try:
                    fh.write(chunk)
                    fh.flush()
                except OSError:
                    writing = False

    try:
        await read_until_exit(proc, asyncio.create_task(_copy()))
    except Exception:  # noqa: BLE001 — the job's end is still seen from the process; only its last lines may be short
        logging.getLogger(__name__).debug("the output of a kept command stopped being read", exc_info=True)
    finally:
        await proc.wait()
        fh.close()


async def _run_elsewhere(context: ToolContext, services: Any, command: str, workdir: Path, timeout_seconds: int | None, env: dict[str, str] | None, *, kind: str, label: str) -> ToolResult:
    """One command on the machine the session drives: kept as a job of that machine at its foreground
    time where the machine can keep one, ended at the call's timeout where it cannot."""
    backend = services.exec_backend
    started = time.monotonic()
    budget = max(services.max_tool_output_chars - FRAME_CHARS, FRAME_CHARS)
    if _hands_over(backend):
        job_id, log = _new_job(services, context)
        after = _foreground_seconds(context, services, timeout_seconds)
        outcome = await backend.run_or_hand_over(command, cwd=str(workdir), env=env, after=after, job_id=job_id, log=str(log), output_chars=budget)
        elapsed = time.monotonic() - started
        if outcome.handed_over:
            job = RemoteJob(id=job_id, command=command, cwd=workdir, log=log, pid=outcome.pid, started=time.monotonic() - elapsed, backend=backend, started_at=time.time() - elapsed, kind=kind, label=label, grown_at=time.monotonic())
            _jobs(services)[job_id] = job
            await _track(services, context.session_id, job)
            body = clip(plain_output(outcome.output), budget, note=f"all of it is in {log}")
            header = _moved_header(elapsed, workdir, job, where=_on(job))
            return ok(context, f"{header}\n{body}".rstrip(), job_id=job_id, pid=outcome.pid, handed_over=True, running=True)
        limit = after
    else:
        limit = float(timeout_seconds or services.tool_timeout_seconds)
        outcome = await backend.run(command, cwd=str(workdir), env=env, timeout=limit)
        elapsed = time.monotonic() - started
    body = clip(plain_output(outcome.output), budget, note="write to a file for the full output")
    header = f"exit_code={outcome.exit_code} elapsed={elapsed:.1f}s cwd={workdir}"
    if outcome.timed_out:
        # Only a machine that cannot keep a command gets here: a benchmark's container, or a terminal
        # client too old to run jobs, ends it with the call.
        header += f" TIMED OUT after {limit:.0f}s: this machine ends a command with its call"
    text = f"{header}\n{body}" if body else header
    if outcome.timed_out or outcome.exit_code != 0:
        return error(context, text, exit_code=outcome.exit_code, timed_out=outcome.timed_out)
    return ok(context, text, exit_code=outcome.exit_code)


BACKGROUND_HOLDER_NOTE = (
    "[the shell exited, but a background process it started (process group {group}) still holds its output, "
    "so the output was read no further and the pipe was closed; a process that writes to it now may die of SIGPIPE. "
    "To keep something running, start it with background=true (a job you are woken about), or send its output "
    "to a file (`cmd > log 2>&1 &`); to stop it, `kill -- -{group}`]"
)
"""Said when a command's ``&`` child outlives the shell: the call returns instead of waiting for the
child to close the pipe, which a server never does."""

SPILL_MAX_BYTES = 20 * 1024 * 1024
"""The most of one command's output kept on disk; beyond it the file says it was capped."""
SPILL_KEEP_FILES = 30
"""How many spill files a workspace keeps; older ones go when a new one is opened."""


def _prune_spills(directory: Path) -> None:
    try:
        files = sorted((p for p in directory.iterdir() if p.suffix == ".log"), key=lambda p: p.stat().st_mtime)
        for old in files[: max(0, len(files) - SPILL_KEEP_FILES + 1)]:
            old.unlink(missing_ok=True)
    except OSError:
        pass


def _spill_path(services: Any, context: ToolContext) -> Path:
    call = re.sub(r"[^A-Za-z0-9_-]", "", str(context.metadata.get("tool_call_id") or "")) or f"{int(time.time())}"
    return services.logs_dir(".exec") / f"{call}.log"


JOB_KINDS = ("job", "wait", "service")
"""What a background job is for. A ``wait`` is a JobWait waiter, whose exit 124 means it timed out; a
``service`` is a long-lived server, which the watcher never calls quiet or overdue — running is its
work — though its end is still reported, since a server that dies is news."""


@dataclass(slots=True)
class Job:
    """A background job of this process: a child it waits for, gone with the process.

    ``ended`` is the wall-clock moment the job was first seen finished, and ``reported`` whether the
    agent knows how it ended — it read the end itself, or was woken with it. The watcher in
    :mod:`daedalus.extensions.jobs` wakes the session once for every finished job that is not.

    ``process`` is None for a job read back from the record of an earlier process of the bot: its child
    died with that process (or is no longer anyone's child), so it is ``lost`` — nobody can tell how it
    ended, and saying so is the report.
    """

    id: str
    command: str
    cwd: Path
    log: Path
    process: asyncio.subprocess.Process | None
    started: float
    sandboxed: bool = False
    ended: float | None = None
    reported: bool = False
    started_at: float = 0.0
    kind: str = "job"
    label: str = ""
    """What the reports call the job instead of its command: a wait's condition, in words."""
    stopped_by: str = ""
    """Who ended it on purpose — "agent" (JobKill) or "operator" (the app's stop button) — or empty."""
    lost: bool = False
    flags: list[str] = field(default_factory=list)
    """The nudges already sent about it while it ran ("quiet", "overdue"): each is sent once."""
    log_size: int = -1
    grown_at: float = 0.0
    """The monotonic moment the log was last seen to grow: the clock of the "possibly stuck" nudge."""
    drain: asyncio.Task[None] | None = None
    """For a foreground command kept as a job, the reader that copies its pipe into the log. A job
    started in the background writes its log itself and has none."""

    @property
    def running(self) -> bool:
        # A kept command counts as running until its last output is in the log, so the note of its end
        # quotes the lines it ended with, not the ones before them.
        if self.process is None:
            return False
        return self.process.returncode is None or (self.drain is not None and not self.drain.done())

    async def wait_ended(self, timeout: float) -> None:
        """Wait up to ``timeout`` seconds for the job to end, its log complete."""
        if self.process is None:
            return
        waits: set[asyncio.Future[Any]] = {asyncio.ensure_future(self.process.wait())}
        if self.drain is not None:
            waits.add(self.drain)
        try:
            await asyncio.wait(waits, timeout=timeout, return_when=asyncio.ALL_COMPLETED)
        finally:
            for waiting in waits:
                if waiting is not self.drain and not waiting.done():
                    waiting.cancel()

    @property
    def exit_code(self) -> int | None:
        return self.process.returncode if self.process is not None else None

    @property
    def where(self) -> str:
        return "local"


@dataclass(slots=True)
class RemoteJob:
    """A background job on the machine a session drives (the host), run detached by the shell there.

    Nothing of it lives in this process: its status is asked of the other machine each time, from the
    process id and the file its wrapper writes the exit code into when the command ends.
    """

    id: str
    command: str
    cwd: Path
    log: Path
    pid: int
    started: float
    backend: Any
    exit_code: int | None = None
    ended: float | None = None
    reported: bool = False
    started_at: float = 0.0
    """The wall-clock start, which a record kept across a restart of this process is read back from:
    ``started`` is this process's monotonic clock and means nothing to the next one."""
    kind: str = "job"
    label: str = ""
    stopped_by: str = ""
    lost: bool = False
    """The process is gone and its wrapper wrote no exit code: killed together with its group from
    outside, or the machine restarted under it. It used to be told as "was killed", which blamed a
    kill nobody made when the host had rebooted."""
    flags: list[str] = field(default_factory=list)
    log_size: int = -1
    grown_at: float = 0.0

    @property
    def running(self) -> bool:
        return self.exit_code is None and not self.lost

    @property
    def where(self) -> str:
        """The machine it runs on, as the backend names it (``host``, ``device:<id>``)."""
        return machine_of(self.backend) or "host"

    async def refresh(self) -> None:
        """Ask the other machine whether the job still runs; a finished one keeps its exit code.

        The exit file is asked first and the process id only after it. A record read back after a
        restart of this process can name a process id the host has since given to something else,
        and asked first, ``kill -0`` called that stranger the job and kept a finished job running
        forever. The file's time is when the job ended, which the agent is told as its duration.
        """
        if not self.running:
            return
        if callable(getattr(self.backend, "job_status", None)):
            await self._refresh_owned()
            return
        done = shlex.quote(f"{self.log}.exit")
        log = shlex.quote(str(self.log))
        size = f"$(stat -c %s {log} 2>/dev/null || stat -f %z {log} 2>/dev/null || echo -1)"
        outcome = await self.backend.run(
            f"if [ -s {done} ]; then echo \"$(cat {done}) $(stat -c %Y {done} 2>/dev/null || stat -f %m {done} 2>/dev/null)\"; "
            f"elif kill -0 {self.pid} 2>/dev/null; then echo \"running {size}\"; else echo gone; fi",
            cwd=None, env=None, timeout=30.0,
        )
        answer = outcome.output.strip().splitlines()[-1:] if outcome.exit_code == 0 else []
        if not answer:
            return
        words = answer[0].split()
        if words[0] == "running":
            if len(words) > 1 and words[1].lstrip("-").isdigit():
                grew(self, int(words[1]))
            return
        if words[0] == "gone":
            # No code was written: the wrapper died along with the command. A kill this side made is
            # a kill; anything else is a loss nobody here can explain.
            self.exit_code = -1 if self.stopped_by else None
            self.lost = not self.stopped_by
            if self.ended is None:
                self.ended = time.time()
            return
        self.exit_code = int(words[0]) if words[0].lstrip("-").isdigit() else -1
        if self.ended is None:
            self.ended = float(words[1]) if len(words) > 1 and words[1].isdigit() else time.time()

    async def _refresh_owned(self) -> None:
        """Ask a machine that runs its jobs itself (the operator's terminal client) how this one stands.

        A machine that is not reachable now says nothing, and the job stays running until it can be
        asked. One that answers it holds no such job has lost it: the client was restarted, and its
        jobs end with it.
        """
        try:
            answer = await self.backend.job_status(self.id)
        except LookupError:
            answer = {"state": "lost"}
        except (ConnectionError, OSError, TimeoutError):
            return
        state = str(answer.get("state") or "")
        if state == "running":
            size = answer.get("size")
            if isinstance(size, int):
                grew(self, size)
            return
        if state == "lost":
            self.exit_code = -1 if self.stopped_by else None
            self.lost = not self.stopped_by
            if self.ended is None:
                self.ended = time.time()
            return
        code = answer.get("exit_code")
        self.exit_code = int(code) if isinstance(code, int) else -1
        if self.ended is None:
            ended = answer.get("ended_at")
            self.ended = float(ended) if isinstance(ended, int | float) and ended > 0 else time.time()

    async def kill(self) -> None:
        """The hangup to the job's group (or to the job alone where it has none), the kill after a grace."""
        await self.refresh()
        if not self.running:
            return
        if callable(getattr(self.backend, "job_kill", None)):
            try:
                await self.backend.job_kill(self.id)
            except (LookupError, ConnectionError, OSError, TimeoutError):
                pass
            await self.refresh()
            return
        pid = self.pid
        await self.backend.run(
            f"kill -TERM -- -{pid} 2>/dev/null || kill -TERM {pid} 2>/dev/null; "
            f"for _ in 1 2 3 4 5 6 7 8 9 10; do kill -0 {pid} 2>/dev/null || exit 0; sleep 0.5; done; "
            f"kill -KILL -- -{pid} 2>/dev/null || kill -KILL {pid} 2>/dev/null; true",
            cwd=None, env=None, timeout=30.0,
        )
        await self.refresh()

    async def tail(self, lines: int) -> str:
        if callable(getattr(self.backend, "job_tail", None)):
            try:
                return plain_output(await self.backend.job_tail(self.id, max(1, lines))).rstrip("\n")
            except LookupError:
                return ""
            except (ConnectionError, OSError, TimeoutError) as exc:
                return f"[the log could not be read now: {exc}]"
        outcome = await self.backend.run(f"tail -n {max(1, lines)} {shlex.quote(str(self.log))} 2>/dev/null", cwd=None, env=None, timeout=30.0)
        return plain_output(outcome.output).rstrip("\n")


def grew(job: Job | RemoteJob, size: int) -> None:
    """Note the log's size; a change restarts the clock of the "possibly stuck" nudge."""
    if size != job.log_size:
        job.log_size = size
        job.grown_at = time.monotonic()


def outcome(job: Job | RemoteJob) -> str | None:
    """How a job ended, as one word the app and the reports share; None while it runs.

    ``succeeded``, ``failed``, ``killed`` (by a signal, or stopped by the agent or the operator),
    ``timed_out`` (a wait that ran out of time) or ``lost`` (the process vanished without a code).
    """
    if job.running:
        return None
    code = job.exit_code
    if job.lost or code is None:
        return "lost"
    if job.kind == "wait" and code == WAIT_TIMED_OUT:
        return "timed_out"
    if code == 0:
        return "succeeded"
    if code < 0 or job.stopped_by or code in (128 + 1, 128 + 2, 128 + 9, 128 + 15):
        return "killed"
    return "failed"


def outcome_words(job: Job | RemoteJob) -> str:
    """The outcome as the agent reads it, with the code and who stopped it where that is known."""
    word = outcome(job)
    code = job.exit_code
    if word is None:
        return "is running"
    if word == "succeeded":
        return "succeeded"
    if word == "timed_out":
        return "timed out"
    if word == "lost":
        if isinstance(job, RemoteJob) and job.where.startswith("device:"):
            return "was lost: the operator's terminal client exited or restarted while it ran, and a client's jobs end with it"
        if isinstance(job, RemoteJob):
            return "vanished without an exit code (killed from outside together with its group, or the machine restarted)"
        return "was lost: the bot restarted while it ran, and a job of the bot's own process does not outlive it"
    if word == "killed":
        by = {"agent": " by you (JobKill)", "operator": " by the operator"}.get(job.stopped_by, "")
        return f"was killed{by}" + (f" (exit code {code})" if code is not None and code != -1 else "")
    return f"failed with exit code {code}"


def title(job: Job | RemoteJob) -> str:
    return job.label or job.command


def _jobs(services: Any) -> dict[str, Any]:
    return services.extra.setdefault("jobs", {})


REMOTE_JOB_START = (
    "mkdir -p {logdir} && "
    "if command -v setsid >/dev/null 2>&1; then detach=setsid; else detach=; fi; "
    "$detach nohup bash -c 'bash -c \"$0\"; echo $? > \"$1.exit\"' {command} {log} > {log} 2>&1 < /dev/null & echo $!"
)
"""Starts a job on the other machine and prints its process id. ``nohup`` so the end of the one-shot
call does not take it along, ``setsid`` where there is one (not on macOS) so it leads a process group
of its own that ``JobKill`` can end whole, and a wrapper that writes the exit code next to the log,
because nothing on this side is the job's parent and could wait for it."""


async def _start_remote_job(context: ToolContext, services: Any, command: str, workdir: Path, env: dict[str, str] | None, *, kind: str = "job", label: str = "") -> ToolResult:
    jobs = _jobs(services)
    backend = services.exec_backend
    owned = callable(getattr(backend, "job_status", None))
    job_id, log = _new_job(services, context if owned else None)
    if owned:
        # A machine that runs its jobs itself (the terminal client) starts one as a command handed
        # over at once; the shell wrapper below would be a job nobody there knows of.
        if not _hands_over(backend):
            return error(context, "the operator's terminal client is too old to run background jobs; ask them to update daedalus-cli")
        outcome = await backend.run_or_hand_over(command, cwd=str(workdir), env=env, after=0.0, job_id=job_id, log=str(log))
        if not outcome.handed_over:
            return error(context, f"the job did not start: {outcome.output.strip() or f'exit code {outcome.exit_code}'}")
        pid = outcome.pid
    else:
        start = REMOTE_JOB_START.format(logdir=shlex.quote(str(log.parent)), command=shlex.quote(command), log=shlex.quote(str(log)))
        outcome = await backend.run(start, cwd=str(workdir), env=env, timeout=60.0)
        last = outcome.output.strip().splitlines()[-1:] if outcome.output.strip() else []
        if outcome.exit_code != 0 or not last or not last[0].isdigit():
            return error(context, f"the job did not start: {outcome.output.strip() or f'exit code {outcome.exit_code}'}")
        pid = int(last[0])
    job = RemoteJob(id=job_id, command=command, cwd=workdir, log=log, pid=pid, started=time.monotonic(), backend=backend, started_at=time.time(), kind=kind, label=label, grown_at=time.monotonic())
    jobs[job_id] = job
    await _track(services, context.session_id, job)
    await asyncio.sleep(0.3)  # long enough for an immediate failure (a typo, a missing binary) to show up in the answer
    await job.refresh()
    head = (await job.tail(40))[:1500]
    status = f"running (pid {job.pid})" if job.running else outcome_words(job)
    job.reported = not job.running  # the answer below is how it ended
    return ok(context, f"{job_id}: {status}{_on(job)}; output in {log} ({_promise(job)}; the job outlives a restart of the bot)\n{head}".rstrip(), job_id=job_id, pid=job.pid)


def _promise(job: Job | RemoteJob) -> str:
    """What the start of a job tells the agent about hearing of it again: the contract, in one clause."""
    if not job.running:
        return "it has already ended"
    if job.kind == "service":
        return "a service: you are told if it stops; it is never reported as stuck"
    return "you are woken with its outcome when it ends, so end your turn rather than wait"


async def _start_job(context: ToolContext, services: Any, command: str, workdir: Path, env: dict[str, str] | None, *, kind: str = "job", label: str = "") -> ToolResult:
    jobs = _jobs(services)
    job_id, log = _new_job(services)
    log.parent.mkdir(parents=True, exist_ok=True)
    _prune_spills(log.parent)  # the same bound as the spill directory: the newest logs stay
    try:
        argv, sandboxed = await sandbox_argv(command, tool_config(context).exec, writable=services.sandbox_writable(), session_id=context.session_id, readable=_readable(services))
    except SandboxUnavailable as exc:
        return error(context, str(exc)) if is_guest_turn(context.session_id) else await sandbox_unavailable(context, str(exc))
    fh = log.open("wb")
    try:
        process = await asyncio.create_subprocess_exec(
            *argv, cwd=str(workdir), stdout=fh, stderr=subprocess.STDOUT, env=shell_environment(context.session_id, env, cwd=workdir), start_new_session=True
        )
    finally:
        fh.close()
    job = Job(id=job_id, command=command, cwd=workdir, log=log, process=process, started=time.monotonic(), sandboxed=sandboxed, started_at=time.time(), kind=kind, label=label, grown_at=time.monotonic())
    jobs[job_id] = job
    await _track(services, context.session_id, job)
    await asyncio.sleep(0.3)  # long enough for an immediate failure (a typo, a missing binary) to show up in the answer
    status = f"running (pid {process.pid})" if process.returncode is None else outcome_words(job)
    job.reported = not job.running  # the answer below is how it ended
    head = log.read_text(encoding="utf-8", errors="replace")[:1500]
    where = " in the sandbox" if sandboxed else ""
    return ok(context, f"{job_id}: {status}{where}; output in {log} ({_promise(job)}; a restart of the bot ends it, and you are told it was lost)\n{head}".rstrip(), job_id=job_id, pid=process.pid)


async def _track(services: Any, session_id: str, job: Job | RemoteJob) -> None:
    """Hand a job to the watcher at once, so its record is kept before anything can restart.

    The watcher would find it on its next round anyway; this closes the seconds in between, in which a
    restart lost a host job that outlives it, and a job of this process that a restart ends without
    anybody being told it was lost.
    """
    manager = services.extra.get("manager")
    hook = getattr(manager, "service_hooks", {}).get("jobs") if manager is not None else None
    if hook is None:
        return
    try:
        await hook("track", session_id=session_id, job=job)
    except Exception:  # noqa: BLE001 — the job runs whether or not its record was written now
        logging.getLogger(__name__).warning("could not record host job %s of session %s", job.id, session_id, exc_info=True)


def _tail(path: Path, lines: int) -> str:
    try:
        data = path.read_bytes()
    except OSError:
        return ""
    # Cleaned before the split: splitlines() also splits on a carriage return, so every redraw of a
    # progress bar used to take one of the lines asked for.
    return "\n".join(plain_output(data.decode("utf-8", "replace")).splitlines()[-max(1, lines):])


def _age(job: Job | RemoteJob) -> float:
    return ((job.ended or time.time()) - job.started_at) if job.started_at else time.monotonic() - job.started


def _status(job: Job | RemoteJob) -> str:
    return "running" if job.running else outcome_words(job)


@search_hint(
    "background job output progress status last lines of job log "
    "вывод фоновой задачи что пишет джоба как там прогресс команды в фоне сборка"
)
@tool(name="JobOutput", description="The latest output of a background job started with Exec(background=true): its status and the last lines of its log.")
async def job_output(context: ToolContext, job_id: str, tail_lines: int = 100) -> ToolResult:
    services = services_for(context)
    job = _jobs(services).get(job_id)
    if job is None:
        return error(context, f"no job {job_id!r}; JobList shows the jobs of this session")
    if isinstance(job, RemoteJob):
        await job.refresh()
        tail = await job.tail(tail_lines)
    else:
        tail = _tail(job.log, tail_lines)
    text = f"{job.id}: {_status(job)} after {_age(job):.0f}s — `{title(job)[:200]}`\n{tail}"
    _seen(job)
    return ok(context, clip(text, services.max_tool_output_chars), running=job.running, exit_code=job.exit_code)


def _seen(job: Job | RemoteJob) -> None:
    """The agent has just read how a job ended, so being woken with the same news would be noise."""
    if not job.running:
        job.reported = True


@search_hint(
    "kill background job stop process group abort command "
    "убить убей джобу остановить фоновую команду прибить прибей оборвать"
)
@tool(name="JobKill", description="Stop a background job (its whole process group). Returns the job's final status.")
async def job_kill(context: ToolContext, job_id: str) -> ToolResult:
    services = services_for(context)
    job = _jobs(services).get(job_id)
    if job is None:
        return error(context, f"no job {job_id!r}")
    await stop_job(job, by="agent")
    _seen(job)
    return ok(context, f"{job.id}: {outcome_words(job)}; log in {job.log}", exit_code=job.exit_code)


async def stop_job(job: Job | RemoteJob, *, by: str) -> None:
    """End a job's whole process group, gently and then not, and remember who ended it."""
    if not job.running:
        return
    job.stopped_by = by
    if isinstance(job, RemoteJob):
        await job.kill()
        return
    assert job.process is not None
    try:
        end_tree(job.process.pid, hard=False)
    except ProcessLookupError:
        pass
    try:
        await asyncio.wait_for(job.process.wait(), timeout=5)
    except TimeoutError:
        try:
            end_tree(job.process.pid, hard=True)
        except ProcessLookupError:
            pass
        await job.process.wait()
    await job.wait_ended(5)


@search_hint(
    "background jobs list what commands run in background "
    "фоновые джобы фоновые задачи список что крутится в фоне какие команды"
)
@tool(name="JobList", description="The background jobs of this session: id, status, age, command.")
async def job_list(context: ToolContext) -> ToolResult:
    services = services_for(context)
    jobs = _jobs(services)
    if not jobs:
        return ok(context, "no background jobs in this session")
    for job in jobs.values():
        if isinstance(job, RemoteJob):
            await job.refresh()
    lines = [f"- {j.id}{' (' + j.kind + ')' if j.kind != 'job' else ''}: {_status(j)}, {_age(j):.0f}s, `{title(j)[:120]}` → {j.log}" for j in jobs.values()]
    for job in jobs.values():
        _seen(job)
    return ok(context, "\n".join(lines), count=len(jobs))


WAIT_POLL_SECONDS = 2.0
"""How often a foreground wait for a job looks at it; a host job's look is one command on the host."""
FOREGROUND_WAIT_MARGIN = 15.0
"""Seconds of the tool timeout a foreground wait leaves free, so it answers before the call is cut."""


@search_hint(
    "wait until process exits file appears log line port open job finishes block until ready "
    "подождать дождаться пока процесс завершится файл появится порт откроется строка в логе"
)
@tool(
    name="JobWait",
    description=(
        "Wait for one thing instead of writing a polling loop: a background job to end (job_id), a line "
        "matching a regular expression in a log (log + pattern, or job_id + pattern for a job's own log), a "
        "process to exit (pid — checked through /proc, never by matching command lines), a file to appear "
        "(path), or a TCP port to accept connections (port, host defaults to 127.0.0.1). timeout_seconds "
        "bounds the wait. In the foreground it answers when the thing happens or the time is up; "
        "background=true starts the wait as a job and returns at once — you are woken when it ends, "
        "succeeded or timed out, like any job. A wait longer than the tool timeout goes to the background "
        "by itself. A job of yours already wakes you when it ends: wait for it only when you want its end "
        "inside this turn."
    ),
)
async def job_wait(
    context: ToolContext,
    job_id: str | None = None,
    pid: int | None = None,
    path: str | None = None,
    log: str | None = None,
    pattern: str | None = None,
    port: int | None = None,
    host: str = "127.0.0.1",
    timeout_seconds: int = 600,
    background: bool = False,
) -> ToolResult:
    services = services_for(context)
    timeout = max(1, int(timeout_seconds))
    job = None
    if job_id is not None:
        job = _jobs(services).get(job_id)
        if job is None:
            return error(context, f"no job {job_id!r}; JobList shows the jobs of this session")
        if pid is not None or path is not None or port is not None or log is not None:
            return error(context, "with job_id, name nothing else to wait for but an optional pattern for its log")
        if pattern is not None:
            log = str(job.log)
    room = max(1.0, float(services.tool_timeout_seconds) - FOREGROUND_WAIT_MARGIN)
    if job is not None and pattern is None:
        if background:
            return error(context, f"{job.id} already wakes you when it ends; end your turn instead of starting a wait for it")
        return await _wait_for_job(context, job, min(float(timeout), room))
    try:
        if path is not None:
            path = str(services.resolve(path)) if not Path(path).is_absolute() else path
        if log is not None:
            log = str(services.resolve(log)) if not Path(log).is_absolute() else log
        script, label = wait_script(timeout=timeout, pid=pid, path=path, log=log, pattern=pattern, port=port, host=host)
    except ValueError as exc:
        return error(context, str(exc))
    moved = ""
    if not background and timeout > room:
        background = True
        moved = f"(a {timeout}s wait is longer than one call may last, so it runs as a job)\n"
    if background:
        started = await start_job(context, script, None, None, kind="wait", label=label)
        return started if started.is_error else started.model_copy(update={"content": moved + started.content})
    result = await _run(context, script, None, timeout + 10, None, kind="wait", label=label)
    if isinstance(result.metadata, dict) and result.metadata.get("handed_over"):
        return result
    code = result.metadata.get("exit_code") if isinstance(result.metadata, dict) else None
    body = result.content.split("\n", 1)[1] if "\n" in result.content else ""
    if code == 0:
        return ok(context, f"{label}: done\n{body}".rstrip(), satisfied=True)
    if code == WAIT_TIMED_OUT:
        return error(context, f"{label}: timed out after {timeout}s\n{body}".rstrip(), satisfied=False, timed_out=True)
    return error(context, f"{label}: the wait itself failed\n{result.content}", satisfied=False)


async def _wait_for_job(context: ToolContext, job: Job | RemoteJob, limit: float) -> ToolResult:
    deadline = time.monotonic() + limit
    while True:
        if isinstance(job, RemoteJob):
            await job.refresh()
        if not job.running:
            break
        if time.monotonic() >= deadline:
            return ok(context, f"{job.id} is still running after {limit:.0f}s of waiting; it wakes you when it ends, so end your turn rather than wait again", running=True)
        if isinstance(job, Job) and job.process is not None:
            await job.wait_ended(min(WAIT_POLL_SECONDS * 5, max(0.1, deadline - time.monotonic())))
        else:
            await asyncio.sleep(min(WAIT_POLL_SECONDS, max(0.1, deadline - time.monotonic())))
    tail = await job.tail(20) if isinstance(job, RemoteJob) else _tail(job.log, 20)
    _seen(job)
    return ok(context, f"{job.id} {outcome_words(job)} after {_age(job):.0f}s — `{title(job)[:200]}`\n{tail}".rstrip(), running=False, exit_code=job.exit_code)


TOOLS = [exec_command, job_output, job_kill, job_list, job_wait]

__all__ = ["JOB_KINDS", "TOOLS", "Job", "RemoteJob", "exec_command", "job_kill", "job_list", "job_output", "job_wait", "outcome", "outcome_words", "start_job", "stop_job", "title"]
