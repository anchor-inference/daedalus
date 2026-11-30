"""Atlas end to end: a real host from this tree, a scripted model, the built app it serves, a real Chromium.

The operator's first evening with the mode, asserted on what the page shows:

- the mode is chosen from the sidebar; a typed drop runs its steps and ends with the page it made; the page
  opens in the wiki, is edited, and the edit is undone;
- a picture and a PDF dropped together, and a link (served by a loopback page behind a public name: the
  fetcher's own guard is left as it is, only the name's answer and the connection are pointed home);
- a drop the compiler is unsure of, and one with a date, answered in their cards; the date's calendar
  option makes an event the Calendar screen shows;
- the same bytes dropped twice make no second page;
- the graph: the new pages and the edge with its why; an edge added by hand; the clusters recomputed;
- the Archivist: a scripted turn calling ``WikiSearch``, ``WikiCreate`` and ``GraphLink``, the tool steps
  named, the answer's wikilink opening the page, a new conversation;
- hygiene: a duplicate merged, the wiki following, the merge undone with its edges and links back;
- a sensitive page: shown in the mode; absent from an ordinary chat's ``AtlasAsk``, refused by name in a
  ``BridgeDelegate`` hand-over, absent from the export without the flag; a live link of an ordinary
  session offers no Atlas tool and cannot reach ``/api/atlas/*``;
- Sources → Telegram against the fake client of the unit tests (put in place of Telethon's in this
  process, as the model is): QR sign-in, one channel allowed, Saved Messages imported with an album and
  a voice note, paused and resumed, the drops and pages arriving, signed out;
- the capture box from an ordinary chat screen; the Quick Drop page;
- Settings → Atlas: the nightly hour and the concurrent drops kept after a reload; the mode switched off
  (gone from the mode menu, the routes 404) and on again;
- a host stopped with a drop compiling and an import running, and both finished by the next host;
- the main path at a phone's width.

    CHROMIUM=... .venv/bin/python tests/browser/check_atlas_e2e.py
    LANG_UI=en ONLY=drops,graph .venv/bin/python tests/browser/check_atlas_e2e.py

The parts above live in ``atlas_e2e_parts/base.py``. Every other module in ``atlas_e2e_parts/`` is one
package's part, named by its module, with ``run(host, browser, word)``: it runs on the first host after the
base parts, opens its own browser contexts, and raises on a failure. A part that must outlive a restart also has
``before_restart(host)``, called on the first host just before it stops, and ``after_restart(host, browser, state,
word)``, called on the next host with what the first returned. ``PACKAGES`` fixes the order of the ones
it names (each may lean on what an earlier one built); any other module runs after them, by name. A package
adds its module and edits nothing here.

``ONLY`` names the parts to run, base parts and package modules alike (each part starts from what the ones
before it left, so the order is fixed); ``SHOTS`` names a folder for screenshots. The app must be built
(``npm run build``) first.
"""

from __future__ import annotations

import importlib
import pkgutil
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import ModuleType
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from playwright.sync_api import Page, sync_playwright  # noqa: E402

from daedalus.config import RuntimeConfig  # noqa: E402
from tests.browser import atlas_e2e_parts, offline  # noqa: E402
from tests.browser.atlas_e2e_parts.base import (  # noqa: E402
    AFTER,
    CHROMIUM,
    CURRENT,
    LANG,
    ONLY,
    PARTS,
    Clip,
    Host,
    Model,
    after_restart,
    before_restart,
    free_port,
    part_started_off,
    part_telegram,
    word,
)
from tests.support import fake_telegram  # noqa: E402

PACKAGES = ["memory", "life", "nudges", "assistant"]
"""The order the packages' parts run in, when they are there: the memory model first, the assistant's screens
last, because the screens are checked against what the others made."""


def packages() -> list[ModuleType]:
    names = [info.name for info in pkgutil.iter_modules(atlas_e2e_parts.__path__) if info.name != "base"]
    ordered = [name for name in PACKAGES if name in names] + sorted(name for name in names if name not in PACKAGES)
    return [importlib.import_module(f"{atlas_e2e_parts.__name__}.{name}") for name in ordered]


def main(then: Callable[[Host, Any], None] | None = None) -> int:
    """The whole run; ``then`` is handed the first host and the browser after every package has run, for a
    tool that wants the screens over what the host really made (``atlas_shots.py``) without the restart."""
    offline.refuse_the_network()
    clip = ThreadingHTTPServer(("127.0.0.1", free_port()), Clip)
    threading.Thread(target=clip.serve_forever, daemon=True).start()
    with tempfile.TemporaryDirectory(prefix="atlas-e2e-") as scratch, sync_playwright() as playwright:
        root = Path(scratch)
        print(f"  encoder: {'copied from this machine' if offline.seed_encoder(root / 'state') else 'none (search by words)'}")
        model = Model()
        telegram = fake_telegram.FakeFactory()
        browser = playwright.chromium.launch(executable_path=CHROMIUM, headless=True, args=["--no-sandbox"])
        host = Host(root, model, clip.server_address[1], telegram)
        CURRENT[:] = [host]
        errors: list[str] = []
        cut: dict[str, Any] = {}

        def run(page: Page, live: Host, parts: list[tuple[str, Callable[[Page, Host], None]]]) -> None:
            for name, part in parts:
                if ONLY and name not in ONLY:
                    continue
                started = time.monotonic()
                part(page, live)
                print(f"  {name}: ok ({time.monotonic() - started:.1f} s)")

        carried: list[tuple[str, ModuleType, Any]] = []
        with host:
            context = browser.new_context(viewport={"width": 1440, "height": 900}, color_scheme="dark")
            page = context.new_page()
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            run(page, host, PARTS)
            for module in packages():
                name = module.__name__.rsplit(".", 1)[-1]
                if ONLY and name not in ONLY:
                    continue
                started = time.monotonic()
                module.run(host, browser, word)
                print(f"  {name}: ok ({time.monotonic() - started:.1f} s)")
                if then is None and hasattr(module, "before_restart"):
                    carried.append((name, module, None))
            if then is not None:
                then(host, browser)
                context.close()
                browser.close()
                clip.shutdown()
                return 0
            # Last, so what a part leaves for the next host does not stand in the way of the parts after it.
            carried = [(name, module, module.before_restart(host)) for name, module, _ in carried]
            restart = not ONLY or "restart" in ONLY
            if restart:
                if ONLY and "telegram" not in ONLY:
                    part_telegram(page, host)
                cut = before_restart(page, host)
            context.close()
        model.hold.set()
        second = Host(root, model, clip.server_address[1], telegram)
        CURRENT[:] = [second]
        with second:
            context = browser.new_context(viewport={"width": 1440, "height": 900}, color_scheme="dark")
            page = context.new_page()
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            if cut:
                started = time.monotonic()
                after_restart(page, second, cut)
                print(f"  restart: ok ({time.monotonic() - started:.1f} s)")
            for name, module, state in carried:
                started = time.monotonic()
                module.after_restart(second, browser, state, word)
                print(f"  {name} after the restart: ok ({time.monotonic() - started:.1f} s)")
            run(page, second, AFTER)
            context.close()
        if not ONLY or "started_off" in ONLY:
            path = second.settings().config_path
            config = RuntimeConfig.load(path)
            config.model_copy(update={"atlas": config.atlas.model_copy(update={"enabled": False})}).save(path)
            third = Host(root, model, clip.server_address[1], telegram)
            CURRENT[:] = [third]
            with third:
                context = browser.new_context(viewport={"width": 1440, "height": 900}, color_scheme="dark")
                page = context.new_page()
                page.on("pageerror", lambda exc: errors.append(str(exc)))
                started = time.monotonic()
                part_started_off(page, third)
                print(f"  started_off: ok ({time.monotonic() - started:.1f} s)")
                context.close()
        assert not errors, f"the page threw: {errors[:3]}"
        browser.close()
    clip.shutdown()
    offline.assert_offline("check_atlas_e2e")
    print(f"check_atlas_e2e ({LANG}): ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
