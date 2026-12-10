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

Where the headless shell is not installed (the default runtime image, a native installation
without the browser component), :class:`Unavailable` says so in a sentence; the exports that need
no browser, a single HTML file and the zip, work everywhere.
"""

from __future__ import annotations

import asyncio
import contextlib
import math
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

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

SVG = """async ([width, height, fixed]) => {
  const api = window.__daeDomToSvg;
  const options = fixed ? { captureArea: new DOMRect(0, 0, width, height) } : {};
  const svg = api.documentToSVG(document, options);
  await api.inlineResources(svg.documentElement);
  return new XMLSerializer().serializeToString(svg);
}"""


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


class Renderer:
    """One headless Chromium for one export or one check. Every load gets a fresh context, sized
    and scaled for it, so nothing one board leaves behind reaches the next.

    ``allow`` holds the address prefixes this render may load; :meth:`serve` adds a page served
    from memory at an address of the door's origin (the whole-canvas composition, whose frames the
    door's ``frame-ancestors`` must accept)."""

    def __init__(self) -> None:
        self.allow: list[str] = []
        self.served: dict[str, str] = {}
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

            async def wall(route: Any) -> None:
                address = route.request.url
                if address in self.served:
                    await route.fulfill(status=200, content_type="text/html; charset=utf-8", body=self.served[address], headers={"Cache-Control": "no-store"})
                elif address.startswith(tuple(self.allow)) or address.startswith(FONT_HOSTS):
                    await route.continue_()
                else:
                    if len(look.blocked) < 50:
                        look.blocked.append(f"refused by the renderer: {address[:300]}")
                    await route.abort("blockedbyclient")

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

    async def png(self, url: str, path: str, width: int, height: int, scale: float, *, full_page: bool) -> tuple[bytes, Look]:
        async with self._loaded(url, path, width, height, scale) as (page, look):
            data = await self._shot(page, look, full_page, scale)
        return data, look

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

    async def svg(self, url: str, path: str, width: int, height: int, *, fixed: bool) -> tuple[bytes, Look]:
        """A vector SVG of the page as laid out, by dom-to-svg run inside it: real ``<text>``,
        ``<rect>`` and paths, not a picture wrapped in SVG. Pictures and fonts it can fetch from the
        artifact are inlined as data."""
        async with self._loaded(url, path, width, height, 1.0) as (page, look):
            try:
                await page.evaluate("() => {\n" + VENDOR.read_text(encoding="utf-8") + "\n}")
                text = await asyncio.wait_for(page.evaluate(SVG, [width, height, fixed]), CAPTURE_SECONDS)
            except Exception as exc:
                raise RenderFailed(f"{path}: drawing it as SVG failed: {_first_line(exc)}") from None
        return text.encode("utf-8"), look

    async def composed(self, url: str, width: int, height: int, scale: float) -> tuple[bytes, Look]:
        """A picture of the composition page served at ``url``, once each of its frames has
        answered the capture or the wait ran out."""
        async with self._loaded(url, "canvas", width, height, scale, capture=False) as (page, look):
            try:
                await page.wait_for_function("() => window.__daeComposed", timeout=COMPOSE_SECONDS * 1000)
                look.report = await page.evaluate("() => window.__daeComposed") or {}
            except Exception as exc:
                look.notes.append(f"the canvas did not finish loading ({_first_line(exc)}); taken as it was")
            missing = look.report.get("missing") or []
            if missing:
                look.notes.append(f"not ready when the canvas was taken: {', '.join(missing[:10])}")
            try:
                data = await page.screenshot(type="png", full_page=True, animations="disabled", caret="hide", timeout=COMPOSE_SECONDS * 1000)
            except Exception as exc:
                raise RenderFailed(f"the canvas screenshot failed: {_first_line(exc)}") from None
        return data, look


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


__all__ = ["PAPER", "Look", "RenderFailed", "Renderer", "Unavailable", "availability", "door_origin", "fit_scale"]
