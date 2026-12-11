"""Rendering an artifact in a headless Chromium, for exports and for the agent's check.

The page is loaded from the services door at its signed address, ``/a/<token>/<path>``, exactly as
the app's frame loads it: the same bytes, the same runtime, the same policy and sandbox. An export
that rendered the files some other way would drift from what the operator sees the first time the
door's serving changed.

The browser is Playwright's headless shell in this process, the one the browser skills already
drive, rather than the agent's browser daemon: the daemon has no PDF printing and lives in a
container of its own behind a network wall, while the door is on this machine's loopback. Being in
this process puts the page inside the host's network instead, beside the API, the key proxy and
every other local service, so the page gets a wall of its own: every request of every frame, and
every navigation, popups included, goes through a route that lets through only the signed
addresses of this render and Google Fonts, and refuses the rest. The policy's ``sandbox`` does not
stop a page navigating itself, which is what the route is for.

A design's whole canvas is drawn by the app, not by a page of the artifact: the app's build carries
a read-only canvas renderer, and the route answers it and its assets from the build on disk
(:meth:`Renderer.mount`), under the door's origin, which the artboards' ``frame-ancestors`` accepts.
Nothing is added to the door itself for it.

Where the headless shell is not installed (the default runtime image, a native installation
without the browser component), :class:`Unavailable` says so in a sentence; the exports that need
no browser, a single HTML file and the zip, work everywhere.
"""

from __future__ import annotations

import asyncio
import contextlib
import math
import mimetypes
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from daedalus.config import native_mode
from daedalus.host import toolchain

VENDOR = Path(__file__).parent / "runtime" / "vendor" / "dom-to-svg.js"
LAUNCH_SECONDS = 45.0
LOAD_SECONDS = 30.0
CAPTURE_SECONDS = 40.0
COMPOSE_SECONDS = 45.0
SIDE_MAX = 16000
"""Chromium refuses a picture wider or taller than about 16 384 device pixels."""
PIXELS_MAX = 64_000_000
"""A quarter of a gigabyte of raster: past it the scale is lowered rather than the machine's memory."""
PDF_SIDE_MAX = 19000
"""A PDF page is at most 200 inches a side; at 96 CSS pixels an inch that is 19 200."""
FONT_HOSTS = ("https://fonts.googleapis.com/", "https://fonts.gstatic.com/")
PAPER = {"a4": ("A4", 210.0), "letter": ("Letter", 215.9)}
"""Paper by name: Chromium's format name and the sheet's width in millimetres."""
PAPER_MARGIN_MM = 10.0
PDF_SCALE_MIN = 0.1
"""The least Chromium's print takes as its scale."""
CANVAS_VIEW = (1280, 800)
"""The window the canvas renderer is first loaded in. The page sizes its document to what it draws,
and the window is then grown to the document: see :meth:`Renderer._composed` for why it must be."""
COMPOSE_POLL_SECONDS = 0.1
MOUNT_TYPES = {
    ".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css", ".html": "text/html; charset=utf-8",
    ".json": "application/json", ".svg": "image/svg+xml", ".woff2": "font/woff2", ".wasm": "application/wasm",
}
"""The types a file of the app's build is answered with, named here rather than left to the
platform's table: on Windows that table comes from the registry, where ``.js`` is often
``text/plain``, and a browser refuses to run a module script labelled so."""

CAPTURE = """async () => {
  if (window.__daeCapture) return Object.assign({ runtime: true }, await window.__daeCapture());
  // A page whose runtime did not run (it names support.js somewhere and still does not load it):
  // the same waits, from here.
  const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const within = (promise, ms) => Promise.race([Promise.resolve(promise).catch(() => null), pause(ms)]);
  if (document.fonts) await within(document.fonts.ready, 8000);
  const images = Array.from(document.images);
  await within(Promise.all(images.map((image) => (image.decode ? image.decode() : null))), 8000);
  await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
  const root = document.documentElement;
  const body = document.body;
  return {
    runtime: false, ready: true, title: document.title.slice(0, 200), w: root.clientWidth, h: root.clientHeight,
    scroll_w: Math.max(root.scrollWidth, body ? body.scrollWidth : 0), scroll_h: Math.max(root.scrollHeight, body ? body.scrollHeight : 0),
    fonts: document.fonts ? document.fonts.status : "",
    broken_images: images.filter((image) => image.complete && image.naturalWidth === 0).map((image) => image.currentSrc || image.src).slice(0, 20),
  };
}"""

VIOLATIONS = """(() => {
  const seen = [];
  Object.defineProperty(window, "__daeBlocked", { value: seen });
  addEventListener("securitypolicyviolation", (event) => {
    if (seen.length < 50) seen.push(`${event.effectiveDirective || event.violatedDirective}: ${event.blockedURI || "inline"}`);
  }, true);
})();"""
"""Every load attempt the page's policy refused, as the page itself sees it. An init script runs in
every frame before the page's own scripts and outside its policy."""

SVG = """async ([width, height, fixed, cut]) => {
  const api = window.__daeDomToSvg;
  const options = cut ? { captureArea: new DOMRect(cut.x, cut.y, cut.width, cut.height) } : fixed ? { captureArea: new DOMRect(0, 0, width, height) } : {};
  const svg = api.documentToSVG(document, options);
  await api.inlineResources(svg.documentElement);
  return new XMLSerializer().serializeToString(svg);
}"""


ELEMENT_BOX = """(address) => {
  let node = document.body;
  for (const index of address.split("/")) node = node ? node.children[Number(index)] : null;
  if (!node) return null;
  const box = node.getBoundingClientRect();
  return { x: box.x + window.scrollX, y: box.y + window.scrollY, width: box.width, height: box.height };
}"""
"""The box of one element in the page's own coordinates. Its address is the one the app's editor
names an element by: the child-element indices from ``<body>`` down, joined by ``/``."""


COMPOSING = """() => {
  const root = document.documentElement;
  const body = document.body;
  return [window.__daeComposed || null, Math.max(root.scrollWidth, body ? body.scrollWidth : 0), Math.max(root.scrollHeight, body ? body.scrollHeight : 0)];
}"""
"""What the canvas renderer has reported, if it has yet, and how large its document is now."""


class Unavailable(Exception):
    """This installation cannot render: no headless Chromium, or no door to load the page through."""


class RenderFailed(Exception):
    """The browser started, and the page could not be rendered; the message says where it stopped."""


@dataclass(slots=True)
class Look:
    """What one load of one file saw."""

    path: str
    width: int
    height: int
    report: dict[str, Any] = field(default_factory=dict)
    console: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    blocked: list[str] = field(default_factory=list)
    shot: bytes | None = None
    notes: list[str] = field(default_factory=list)


def door_origin(settings: Any) -> str:
    """Where this process reaches the door: its own listener on loopback, whatever address the
    operator's browser uses for it."""
    port = int(getattr(settings, "services_door_port", 0) or 0)
    if not port:
        return ""
    host = str(getattr(settings, "api_host", "") or "").strip()
    if host in ("", "0.0.0.0", "::", "[::]"):
        host = "127.0.0.1"
    elif ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"http://{host}:{port}"


def availability(settings: Any) -> str:
    """``"ok"``, or why pictures, PDFs and SVGs cannot be made here, in one sentence to show as is."""
    if not door_origin(settings):
        return ("the services door is switched off (SERVICES_DOOR_PORT), and pictures, PDFs and SVGs are rendered "
                "through it; html and zip exports still work")
    if toolchain.status("playwright") != "ok":
        where = ("install the Browser component in Settings → Components" if native_mode()
                 else "run the :browser tag of the agent image, which carries it")
        return f"this installation has no headless Chromium, which pictures, PDFs and SVGs are rendered in: {where}; html and zip exports still work"
    return "ok"


def fit_scale(width: float, height: float, scale: float) -> float:
    """``scale``, lowered as far as the picture needs to stay within Chromium's sides and the
    memory a render may take."""
    limit = min(SIDE_MAX / max(width, 1), SIDE_MAX / max(height, 1), math.sqrt(PIXELS_MAX / max(width * height, 1)))
    return scale if scale <= limit else max(0.05, math.floor(limit * 100) / 100)


def mounted_file(root: Path, relative: str) -> Path | None:
    """The file of ``root`` that a request for ``relative`` (the address past the mount's prefix) is
    answered with, or None: nothing there, a folder, or a path that leaves ``root``. The browser
    folds ``..`` out of an address before it asks, but not an escaped one (``..%2f``), so the path is
    resolved after unescaping and must still be inside."""
    bare = unquote(re.split(r"[?#]", relative, maxsplit=1)[0])
    if not bare or "\x00" in bare:
        return None
    try:
        inside = root.resolve()
        found = (inside / bare).resolve()
        return found if found.is_relative_to(inside) and found.is_file() else None
    except (OSError, ValueError):
        return None


class Renderer:
    """One headless Chromium for one export or one check. Every load gets a fresh context, sized
    and scaled for it, so nothing one board leaves behind reaches the next.

    ``allow`` holds the address prefixes this render may load from the network. :meth:`serve` adds
    a page answered from memory and :meth:`mount` a folder answered from disk, both at addresses of
    the door's origin: the app's canvas renderer, whose frames the door's ``frame-ancestors`` must
    accept."""

    def __init__(self) -> None:
        self.allow: list[str] = []
        self.served: dict[str, str] = {}
        self.mounts: list[tuple[str, Path]] = []
        self._playwright: Any = None
        self._browser: Any = None

    async def __aenter__(self) -> Renderer:
        try:
            from playwright.async_api import async_playwright  # Lazy: an optional extra, absent from the default image
        except ImportError:
            raise Unavailable("Playwright is not installed here, so there is no headless Chromium to render in") from None
        self._playwright = await async_playwright().start()
        try:
            self._browser = await self._playwright.chromium.launch(headless=True, timeout=LAUNCH_SECONDS * 1000)
        except Exception as exc:
            await self._playwright.stop()
            first = (str(exc).strip().splitlines() or [type(exc).__name__])[0][:300]
            raise Unavailable(f"the headless Chromium did not start: {first}") from None
        return self

    async def __aexit__(self, *_: object) -> None:
        with contextlib.suppress(Exception):
            if self._browser is not None:
                await self._browser.close()
        with contextlib.suppress(Exception):
            if self._playwright is not None:
                await self._playwright.stop()

    def serve(self, url: str, html: str) -> None:
        self.served[url] = html

    def mount(self, prefix: str, root: Path) -> None:
        """Answer every address under ``prefix`` with the file of ``root`` it names, and refuse
        the ones that name none."""
        self.mounts.append((prefix, root))

    @contextlib.asynccontextmanager
    async def _loaded(self, url: str, path: str, width: int, height: int, scale: float, *, capture: bool = True) -> AsyncIterator[tuple[Any, Look]]:
        look = Look(path, width, height)
        # No ``service_workers="block"``: the sandbox and ``worker-src 'none'`` already keep them out,
        # and Playwright's way of blocking them reads navigator.serviceWorker, which throws in an
        # opaque origin and was reported as the page's own uncaught error on every board.
        context = await self._browser.new_context(
            viewport={"width": width, "height": height}, device_scale_factor=scale, accept_downloads=False, color_scheme="light",
        )
        try:
            await context.add_init_script(VIOLATIONS)

            async def refuse(route: Any, address: str) -> None:
                if len(look.blocked) < 50:
                    look.blocked.append(f"refused by the renderer: {address[:300]}")
                await route.abort("blockedbyclient")

            async def wall(route: Any) -> None:
                address = route.request.url
                if address in self.served:
                    await route.fulfill(status=200, content_type="text/html; charset=utf-8", body=self.served[address], headers={"Cache-Control": "no-store"})
                    return
                for prefix, root in self.mounts:
                    if address.startswith(prefix):
                        found = mounted_file(root, address[len(prefix):])
                        if found is None:
                            # A hole in the build would otherwise be a blank picture and no word why.
                            _keep(look.notes, f"the app's build has no {unquote(address[len(prefix):])[:200]}, which the canvas renderer asked for")
                            await refuse(route, address)
                        else:
                            kind = MOUNT_TYPES.get(found.suffix.lower()) or mimetypes.guess_type(found.name)[0] or "application/octet-stream"
                            await route.fulfill(status=200, content_type=kind, path=found, headers={"Cache-Control": "no-store"})
                        return
                if address.startswith(tuple(self.allow)) or address.startswith(FONT_HOSTS):
                    await route.continue_()
                else:
                    await refuse(route, address)

            await context.route("**/*", wall)
            page = await context.new_page()
            page.on("console", lambda message: _console(look, message))
            page.on("pageerror", lambda exc: _keep(look.console, f"uncaught: {exc}"))
            page.on("requestfailed", lambda request: _failed(look, request))
            page.on("response", lambda response: _keep(look.failed, f"{response.status} {response.url[:300]}") if response.status >= 400 else None)
            try:
                await page.goto(url, wait_until="load", timeout=LOAD_SECONDS * 1000)
            except Exception as exc:
                raise RenderFailed(f"{path} did not load: {_first_line(exc)}") from None
            if capture:
                try:
                    look.report = await asyncio.wait_for(page.evaluate(CAPTURE), CAPTURE_SECONDS) or {}
                except Exception as exc:
                    look.notes.append(f"{path}: the page did not settle for the capture ({_first_line(exc)}); taken as it was")
            yield page, look
            with contextlib.suppress(Exception):
                for blocked in await page.evaluate("Array.from(window.__daeBlocked || [])"):
                    _keep(look.blocked, f"refused by the page's policy: {blocked}")
        finally:
            with contextlib.suppress(Exception):
                await context.close()

    async def look(self, url: str, path: str, width: int, height: int, *, shot: bool = False, full_page: bool = False, scale: float = 1.0) -> Look:
        """Load the file and say what happened: the capture's report, console errors, failed and
        refused requests, and with ``shot`` a picture."""
        async with self._loaded(url, path, width, height, scale) as (page, look):
            if shot:
                look.shot = await self._shot(page, look, full_page, scale)
        return look

    async def png(self, url: str, path: str, width: int, height: int, scale: float, *, full_page: bool, element: str | None = None) -> tuple[bytes, Look]:
        """A picture of the file, or with ``element`` of that one element of it, cut to its box."""
        async with self._loaded(url, path, width, height, scale) as (page, look):
            if element is None:
                data = await self._shot(page, look, full_page, scale)
            else:
                cut = await self._cut(page, look, element, scale)
                try:
                    data = await page.screenshot(type="png", clip=cut, full_page=True, animations="disabled", caret="hide", timeout=CAPTURE_SECONDS * 1000)
                except Exception as exc:
                    raise RenderFailed(f"{look.path}: the screenshot failed: {_first_line(exc)}") from None
        return data, look

    async def _cut(self, page: Any, look: Look, element: str, scale: float) -> dict[str, float]:
        """The box of the element at ``element`` in whole pixels, or a refusal when the page has no
        such element or it takes no room. Nothing outside the page is in the picture: a box that
        starts above or left of it is cut at the page's edge."""
        try:
            box = await page.evaluate(ELEMENT_BOX, element)
        except Exception as exc:
            raise RenderFailed(f"{look.path}: the element could not be measured: {_first_line(exc)}") from None
        if not box:
            raise RenderFailed(f"{look.path} has no element at {element}")
        left, top = max(0, math.floor(box["x"])), max(0, math.floor(box["y"]))
        limit = int(SIDE_MAX / scale)
        wide = min(limit, math.ceil(box["x"] + box["width"]) - left)
        tall = min(limit, math.ceil(box["y"] + box["height"]) - top)
        if wide < 1 or tall < 1:
            raise RenderFailed(f"{look.path}: the element at {element} takes no room on the page, so there is nothing to draw")
        return {"x": left, "y": top, "width": wide, "height": tall}

    async def _shot(self, page: Any, look: Look, full_page: bool, scale: float) -> bytes:
        clip = {"x": 0, "y": 0, "width": look.width, "height": look.height}
        if full_page:
            tall = int(look.report.get("scroll_h") or look.height)
            limit = int(SIDE_MAX / scale)
            if tall > limit:
                look.notes.append(f"{look.path} is {tall} px tall; the picture stops at {limit} px")
            clip["height"] = max(look.height, min(tall, limit))
        try:
            return await page.screenshot(type="png", clip=clip, full_page=full_page, animations="disabled", caret="hide", timeout=CAPTURE_SECONDS * 1000)
        except Exception as exc:
            raise RenderFailed(f"{look.path}: the screenshot failed: {_first_line(exc)}") from None

    async def pdf(self, url: str, path: str, width: int, height: int, *, fixed: bool, paper: str | None) -> tuple[bytes, Look]:
        """Chromium's own print to PDF: vector, with text that can be selected and searched. An
        artboard is one page of exactly its size; a page is one page as tall as its content, or
        sheets of ``paper`` (``a4``, ``letter``) with the content scaled to the sheet's width.
        Media is the screen's, so the PDF shows what the app shows, not a print style sheet."""
        async with self._loaded(url, path, width, height, 1.0) as (page, look):
            await page.emulate_media(media="screen")
            tall = height if fixed else int(look.report.get("scroll_h") or height)
            if not paper and tall > PDF_SIDE_MAX:
                look.notes.append(f"{path} is {tall} px tall, past what one PDF page holds; printed on A4 sheets instead")
                paper = "a4"
            try:
                if paper:
                    name, sheet_mm = PAPER[paper]
                    printable = (sheet_mm - 2 * PAPER_MARGIN_MM) / 25.4 * 96
                    margin = f"{PAPER_MARGIN_MM}mm"
                    data = await page.pdf(format=name, print_background=True, scale=max(0.1, min(1.0, printable / width)),
                                          margin={"top": margin, "bottom": margin, "left": margin, "right": margin})
                else:
                    data = await page.pdf(width=f"{width}px", height=f"{tall}px", print_background=True, page_ranges="1",
                                          margin={"top": "0", "bottom": "0", "left": "0", "right": "0"})
            except Exception as exc:
                raise RenderFailed(f"{path}: printing to PDF failed: {_first_line(exc)}") from None
        return data, look

    async def svg(self, url: str, path: str, width: int, height: int, *, fixed: bool, element: str | None = None) -> tuple[bytes, Look]:
        """A vector SVG of the page as laid out, by dom-to-svg run inside it: real ``<text>``,
        ``<rect>`` and paths, not a picture wrapped in SVG. Pictures and fonts it can fetch from the
        artifact are inlined as data. With ``element`` the drawing is that element's box only."""
        async with self._loaded(url, path, width, height, 1.0) as (page, look):
            cut = await self._cut(page, look, element, 1.0) if element is not None else None
            try:
                await page.evaluate("() => {\n" + VENDOR.read_text(encoding="utf-8") + "\n}")
                text = await asyncio.wait_for(page.evaluate(SVG, [width, height, fixed, cut]), CAPTURE_SECONDS)
            except Exception as exc:
                raise RenderFailed(f"{path}: drawing it as SVG failed: {_first_line(exc)}") from None
        return text.encode("utf-8"), look

    @contextlib.asynccontextmanager
    async def _composed(self, url: str, label: str, scale: float) -> AsyncIterator[tuple[Any, Look, float]]:
        """The canvas renderer at ``url``, loaded and waited for, with the scale it was loaded at:
        ``scale``, or the most a canvas of its size can take. The page sets
        ``window.__daeComposed`` once every artboard's frame has answered the capture or its own
        wait ran out; the look's size becomes the document's, as the page reports it, or as it
        measures if the page never reported.

        While it waits, the window is grown to the document. An artboard is a frame of another
        origin, and Chromium does not run the animation frames of such a frame while it is outside
        the window, so an artboard to the right of a window of 1280 never finished getting ready:
        the canvas waited out its patience and reported it missing. With the window over the whole
        canvas every artboard runs, and loads its lazy pictures, as one the operator is looking at.

        A canvas too large for ``scale`` is known as soon as the document is that large, and is
        loaded once more at the scale that fits: a context's scale cannot be changed once it is
        made, and waiting first would only be for frames the window cannot reach."""
        for last in (False, True):
            async with self._loaded(url, label, CANVAS_VIEW[0], CANVAS_VIEW[1], scale, capture=False) as (page, look):
                fitted = await self._settled(page, look, label, scale)
                if fitted >= scale:
                    yield page, look, scale
                    return
            if last:
                raise RenderFailed(f"{label} was larger on its second load than on its first, so no scale was found for it")
            scale = fitted

    async def _settled(self, page: Any, look: Look, label: str, scale: float) -> float:
        """Wait for the canvas to compose, growing the window to its document on the way. Returns
        the scale a canvas of the size seen can take: under ``scale`` means stop, this load cannot
        show it."""
        view = list(CANVAS_VIEW)
        reach = int(SIDE_MAX / scale)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + COMPOSE_SECONDS
        width = height = 0.0
        while True:
            try:
                found, width, height = await page.evaluate(COMPOSING)
                if fit_scale(width, height, scale) < scale:
                    return fit_scale(width, height, scale)
                wanted = [min(reach, max(view[0], math.ceil(width))), min(reach, max(view[1], math.ceil(height)))]
                if wanted != view:
                    view = wanted
                    await page.set_viewport_size({"width": view[0], "height": view[1]})
            except Exception as exc:
                look.notes.append(f"{label} did not finish loading ({_first_line(exc)}); taken as it was")
                break
            if isinstance(found, dict):
                look.report = found
                break
            if loop.time() >= deadline:
                look.notes.append(f"{label} did not finish loading (no word from it in {COMPOSE_SECONDS:g} s); taken as it was")
                break
            await asyncio.sleep(COMPOSE_POLL_SECONDS)
        missing = [str(path) for path in look.report.get("missing") or []]
        if missing:
            look.notes.append(f"not ready when {label} was taken: {', '.join(missing[:10])}")
        reported = _number(look.report.get("width")), _number(look.report.get("height"))
        if reported[0] > 0 and reported[1] > 0:
            width, height = reported
        look.width, look.height = max(1, math.ceil(width)), max(1, math.ceil(height))
        return fit_scale(look.width, look.height, scale)

    async def canvas_png(self, url: str, label: str, scale: float) -> tuple[bytes, Look]:
        """A picture of everything the canvas renderer drew, cut to the document's size: a
        full-page shot alone is never smaller than the window, and a selection of one small note
        would come out as a window with the note in its corner."""
        async with self._composed(url, label, scale) as (page, look, used):
            try:
                data = await page.screenshot(type="png", full_page=True, clip={"x": 0, "y": 0, "width": look.width, "height": look.height},
                                             animations="disabled", caret="hide", timeout=COMPOSE_SECONDS * 1000)
            except Exception as exc:
                raise RenderFailed(f"{label}: the screenshot failed: {_first_line(exc)}") from None
            if used < scale:
                look.notes.append(f"{label} was drawn at scale {used:g}, the most a picture of its size can take")
        return data, look

    async def canvas_pdf(self, url: str, label: str) -> tuple[bytes, Look]:
        """The canvas as one PDF page of its own size, vector, in the screen's media. A canvas
        past what a PDF page holds is printed smaller, to the largest page there is."""
        async with self._composed(url, label, 1.0) as (page, look, _):
            await page.emulate_media(media="screen")
            scale = min(1.0, PDF_SIDE_MAX / look.width, PDF_SIDE_MAX / look.height)
            if scale < 1.0:
                fits = math.floor(scale * 1000) / 1000
                scale = max(PDF_SCALE_MIN, fits)
                look.notes.append(f"{label} is {look.width} by {look.height} px, past what one PDF page holds; printed at {scale:g} of its size"
                                  + ("" if fits >= PDF_SCALE_MIN else ", the least a print takes, and cut off where the page ends"))
            try:
                data = await page.pdf(width=f"{min(PDF_SIDE_MAX, math.ceil(look.width * scale))}px", height=f"{min(PDF_SIDE_MAX, math.ceil(look.height * scale))}px",
                                      scale=scale, print_background=True, page_ranges="1", margin={"top": "0", "bottom": "0", "left": "0", "right": "0"})
            except Exception as exc:
                raise RenderFailed(f"{label}: printing to PDF failed: {_first_line(exc)}") from None
        return data, look

    async def canvas_svg(self, url: str, label: str) -> tuple[bytes, Look]:
        """The canvas as dom-to-svg draws the renderer's page. The artboards are frames of another
        origin, which a script of this page cannot read, so each comes out as an empty group: the
        caller draws every artboard on its own and nests it where ``report["boards"]`` says."""
        async with self._composed(url, label, 1.0) as (page, look, _):
            try:
                await page.evaluate("() => {\n" + VENDOR.read_text(encoding="utf-8") + "\n}")
                text = await asyncio.wait_for(page.evaluate(SVG, [look.width, look.height, True]), CAPTURE_SECONDS)
            except Exception as exc:
                raise RenderFailed(f"{label}: drawing it as SVG failed: {_first_line(exc)}") from None
        return text.encode("utf-8"), look


def _number(value: Any) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else 0.0


def _keep(into: list[str], text: str) -> None:
    if len(into) < 50:
        into.append(text[:1000])


def _console(look: Look, message: Any) -> None:
    if message.type != "error":
        return
    text = message.text
    # The policy's refusals are also printed as errors; they are counted once, as refusals.
    if text.startswith(("Refused to", "Failed to load resource: net::ERR_BLOCKED_BY_CLIENT")):
        return
    _keep(look.console, text)


def _failed(look: Look, request: Any) -> None:
    reason = request.failure or ""
    if "ERR_BLOCKED_BY_CLIENT" in reason or "ERR_BLOCKED_BY_CSP" in reason:
        return
    _keep(look.failed, f"{request.url[:300]} ({reason or 'failed'})")


def _first_line(exc: BaseException) -> str:
    return (str(exc).strip().splitlines() or [type(exc).__name__])[0][:300]


__all__ = ["PAPER", "Look", "RenderFailed", "Renderer", "Unavailable", "availability", "door_origin", "fit_scale", "mounted_file"]
