"""Keep a real-host check off the network, and give its host the encoder this machine already has.

A host's first start fetches the conversation index's encoder (125 MB) from its release address into its
state directory. A check must not reach out: it would depend on the network and on a third party, and it
would hide the moment a host starts calling home. ``seed_encoder`` copies an encoder already on this
machine into the new state (``DAEDALUS_CHECK_ENCODER`` names a directory laid out as a host's
``models/embeddings``: ``installed.json`` and the model's own directory), and ``refuse_the_network``
makes every connection that is not to this machine fail and be recorded, so the check can assert there
was none. Without an encoder to copy the host runs as one that has not downloaded it yet: search by words.
"""

from __future__ import annotations

import ipaddress
import os
import shutil
import socket
from pathlib import Path
from typing import Any

REFUSED: list[str] = []
"""Every non-loopback address something in this process tried to connect to."""


def _loopback(address: Any) -> bool:
    if isinstance(address, (str, bytes)):
        return True  # a Unix socket
    host = str(address[0]) if isinstance(address, tuple) and address else ""
    if host in ("localhost", ""):
        return True
    try:
        return ipaddress.ip_address(host.split("%", 1)[0]).is_loopback
    except ValueError:
        return False


def refuse_the_network() -> None:
    original_connect, original_connect_ex = socket.socket.connect, socket.socket.connect_ex

    def connect(self: socket.socket, address: Any) -> Any:
        if not _loopback(address):
            REFUSED.append(str(address))
            raise ConnectionRefusedError(f"a check does not reach the network ({address})")
        return original_connect(self, address)

    def connect_ex(self: socket.socket, address: Any) -> Any:
        if not _loopback(address):
            REFUSED.append(str(address))
            return 111
        return original_connect_ex(self, address)

    socket.socket.connect = connect  # type: ignore[method-assign]
    socket.socket.connect_ex = connect_ex  # type: ignore[method-assign]


def seed_encoder(state_dir: Path) -> bool:
    """Copy the machine's encoder into ``state_dir``; False when ``DAEDALUS_CHECK_ENCODER`` names none."""
    source = Path(os.environ.get("DAEDALUS_CHECK_ENCODER", "")).expanduser()
    if not str(source) or not (source / "installed.json").is_file():
        return False
    target = state_dir / "models" / "embeddings"
    if not (target / "installed.json").exists():
        shutil.copytree(source, target, dirs_exist_ok=True)
    return True


OFFLINE_ATLAS = {"enrich_search_drops": False}
"""What a check's host sets in ``[atlas]`` so that filing stays on this machine: no web search for a dropped
name (the host's search chain fell through to a public engine on the network). A link's own lookup goes to
the fetcher :func:`keep_home` points home."""


_HOME: dict[str, Any] = {}


def keep_home(app: Any, transport: Any) -> list[str]:
    """Hold a check's ``app`` to this machine where it would otherwise reach out by itself, and return the list
    the encoder's asks are kept in. Called before ``app.start()``, by every check that starts a host, so the
    checks cannot drift apart:

    - every page fetcher the Atlas mode builds, now or later (a service started again when the mode is switched
      off and on, a second host), sends through ``transport`` (an ``httpx`` async transport) instead of the network;
    - with no encoder copied in (``DAEDALUS_CHECK_ENCODER`` unset), the conversation index's ask for its model is
      kept and no download is made: the index fetched it from the project's release whenever it got round to a
      step with rows queued, so a check failed its "no network" assertion on some runs only."""
    import httpx  # Lazy: imported by the checks after they put the tree on the path

    from daedalus.atlas import extract  # Lazy: as above

    _HOME["transport"] = transport
    if "built" not in _HOME:
        built = _HOME["built"] = extract.PublicWebFetcher.__init__

        def home_fetcher(fetcher: Any, **kwargs: Any) -> None:
            client = kwargs.get("client") or httpx.AsyncClient(transport=_HOME["transport"], follow_redirects=False)
            built(fetcher, **{**kwargs, "client": client})

        extract.PublicWebFetcher.__init__ = home_fetcher  # type: ignore[method-assign]
    asked: list[str] = []
    if not (Path(app.settings.state_dir) / "models" / "embeddings" / "installed.json").exists():
        app.search.downloads.start = lambda model_id, **_: asked.append(model_id)
    return asked


def assert_offline(name: str) -> None:
    assert not REFUSED, f"{name} tried to reach the network: {REFUSED[:5]}"
