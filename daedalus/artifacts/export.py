"""Exports of an artifact and the agent's look at one: what the app's download and the agent's tools
share.

Formats: ``png`` (an artboard or a page, at scale 1 or 2; ``whole_canvas`` lays a design's page out
as the canvas does), ``pdf`` (Chromium's vector print, one page per artboard, merged), ``svg``
(vector, by dom-to-svg inside the page), ``html`` (one self-contained file) and ``zip`` (the source
as a hand-off bundle). Several artboards in a picture format come as a zip of one file each; a PDF
merges them in order instead.

A render always reads one version: the one asked for, or the live one at the moment the export
starts, pinned in the signed address so a write landing mid-export cannot mix two versions into one
file. One render runs at a time per installation; a second waits its turn rather than doubling
the browsers on a machine that may be busy.
"""

from __future__ import annotations

import asyncio
import io
import re
import time
import zipfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, unquote

from daedalus.artifacts import bundle, render, serving
from daedalus.artifacts import types as artifact_types
from daedalus.artifacts.bundle import ExportError, Target
from daedalus.stores.artifacts import ArtifactStore, store_for

FORMATS = ("png", "pdf", "svg", "html", "zip")
RENDERED = ("png", "pdf", "svg")
CONTENT_TYPES = {"png": "image/png", "pdf": "application/pdf", "svg": "image/svg+xml", "html": "text/html", "zip": "application/zip"}
ADDRESS_SECONDS = 900
EXPORT_SECONDS = 300.0
TARGETS_MAX = 60
"""Boards in one render: a design with more is exported a page or a few boards at a time."""


@dataclass(frozen=True, slots=True)
class Request:
    format: str
    version: int | None = None
    paths: list[str] | None = None
    scale: float = 2.0
    paper: str | None = None
    whole_canvas: bool = False
    page: str | None = None


@dataclass(slots=True)
class Exported:
    data: bytes
    content_type: str
    filename: str
    readable: str
    version: int
    notes: list[str] = field(default_factory=list)


@dataclass(slots=True)
class Checked:
    artifact: dict[str, Any]
    version: int
    targets: list[Target]
    looks: list[render.Look]


class Exporter:
    """Exports and checks over one installation's store, signer and door. ``renderer`` makes the
    browser; tests hand in a fake."""

    def __init__(self, manager: Any, renderer: Callable[[], Any] = render.Renderer) -> None:
        self.manager = manager
        self.renderer = renderer
        self.lock = asyncio.Lock()

    @property
    def store(self) -> ArtifactStore:
        return store_for(self.manager)

    def availability(self) -> str:
        return render.availability(self.manager.settings)

    async def _pinned(self, artifact_id: str, version: int | None) -> tuple[dict[str, Any], dict[str, Any]]:
        artifact = await self.store.require(artifact_id)
        n = artifact["version"] if version is None else version
        if n == 0:
            raise ExportError("the artifact has no files yet, so there is nothing to export")
        return artifact, await self.store.version(artifact_id, n)

    async def _index(self, artifact: dict[str, Any], n: int, files: set[str]) -> dict[str, Any] | None:
        if artifact["type"] != "design" or artifact_types.INDEX not in files:
            return None
        found = await self.store.read(artifact["id"], artifact_types.INDEX, n)
        try:
            return artifact_types.check_index(found[0]) if found else None
        except artifact_types.TypeRuleError as exc:
            raise ExportError(str(exc)) from None

    async def _base(self, artifact_id: str, n: int) -> tuple[str, str]:
        """The door's origin and a signed address of version ``n`` on it. The address names the
        door's own origin as the page allowed to frame it, which is where the composition page is
        served from."""
        origin = render.door_origin(self.manager.settings)
        address = serving.Address(artifact_id, n, int(time.time()) + ADDRESS_SECONDS, origin)
        token = await serving.signer_for(self.manager).sign(address)
        return origin, f"{origin}{serving.PREFIX}{token}/"

    async def export(self, artifact_id: str, request: Request) -> Exported:
        if request.format not in FORMATS:
            raise ExportError(f"format is one of {', '.join(FORMATS)}")
        if request.paper is not None and request.paper not in render.PAPER:
            raise ExportError(f"paper is one of {', '.join(render.PAPER)}")
        artifact, version = await self._pinned(artifact_id, request.version)
        n = version["n"]
        files = {file["path"] for file in version["files"]}
        index = await self._index(artifact, n, files)
        if request.format == "zip":
            return await self._zip(artifact, n, version)
        if request.whole_canvas:
            if request.format != "png":
                raise ExportError("the whole canvas is exported as png")
            if index is None:
                raise ExportError("only a design has a canvas; export a page as png without whole_canvas")
            return await self._rendered(lambda renderer, origin, base: self._canvas(renderer, origin, base, artifact, n, index, files, request), artifact_id, n)
        chosen = bundle.targets(artifact["type"], index, files, request.paths)
        if len(chosen) > TARGETS_MAX:
            raise ExportError(f"{len(chosen)} boards are more than one export takes ({TARGETS_MAX}); name some with paths")
        if request.format == "html":
            return await self._html(artifact, n, chosen)
        return await self._rendered(lambda renderer, origin, base: self._each(renderer, base, artifact, n, chosen, request), artifact_id, n)

    async def _rendered(self, work: Callable[[Any, str, str], Awaitable[Any]], artifact_id: str, n: int) -> Any:
        reason = self.availability()
        if reason != "ok":
            raise render.Unavailable(reason)
        async with self.lock:
            origin, base = await self._base(artifact_id, n)
            async with asyncio.timeout(EXPORT_SECONDS):
                async with self.renderer() as renderer:
                    renderer.allow.append(base)
                    return await work(renderer, origin, base)

    async def _each(self, renderer: Any, base: str, artifact: dict[str, Any], n: int, chosen: list[Target], request: Request) -> Exported:
        kind = request.format
        notes: list[str] = []
        outputs: list[tuple[Target, bytes]] = []
        for target in chosen:
            url = f"{base}{quote(target.path)}?dae-capture"
            if kind == "png":
                scale = render.fit_scale(target.width, target.height, request.scale)
                if scale < request.scale:
                    notes.append(f"{target.path} was drawn at scale {scale:g}, the most a picture of its size can take")
                data, look = await renderer.png(url, target.path, target.width, target.height, scale, full_page=not target.fixed)
            elif kind == "pdf":
                data, look = await renderer.pdf(url, target.path, target.width, target.height, fixed=target.fixed, paper=request.paper)
            else:
                data, look = await renderer.svg(url, target.path, target.width, target.height, fixed=target.fixed)
                text, more = await bundle.localise_svg(data.decode("utf-8"), base, *self._readers(artifact["id"], n))
                data = text.encode("utf-8")
                notes.extend(more)
            notes.extend(look.notes)
            outputs.append((target, data))
        if kind == "pdf":
            merged = _merged([(target.path, data) for target, data in outputs], base)
            return self._named(artifact, n, "pdf", merged, notes, part=_part(artifact, outputs[0][0]) if len(outputs) == 1 else "")
        return self._one_or_zip(artifact, n, kind, outputs, notes)

    async def _canvas(self, renderer: Any, origin: str, base: str, artifact: dict[str, Any], n: int,
                      index: dict[str, Any], files: set[str], request: Request) -> Exported:
        pages = bundle.canvas_pages(index)
        if request.page is not None:
            pages = [page for page in pages if page["id"] == request.page]
            if not pages:
                raise ExportError(f"the canvas has no page {request.page!r}")
        notes: list[str] = []
        outputs: list[tuple[str, bytes]] = []
        for number, page in enumerate(pages):
            try:
                laid = bundle.composition(index, base, page["id"], files)
            except ExportError:
                if len(pages) > 1:
                    notes.append(f"the canvas page {page['name']!r} is empty and was left out")
                    continue
                raise
            scale = render.fit_scale(laid.width, laid.height, request.scale)
            if scale < request.scale:
                notes.append(f"the canvas{' page ' + repr(page['name']) if page['name'] else ''} was drawn at scale {scale:g}, the most a picture of its size can take")
            url = f"{origin}/__export/canvas-{number}.html"
            renderer.serve(url, laid.html)
            data, look = await renderer.composed(url, laid.width, laid.height, scale)
            notes.extend(look.notes)
            outputs.append((page["name"] or "canvas", data))
        if not outputs:
            raise ExportError("every page of the canvas is empty")
        if len(outputs) == 1:
            return self._named(artifact, n, "png", outputs[0][1], notes, part="" if len(pages) == 1 else outputs[0][0])
        return self._named(artifact, n, "zip", _zipped([(f"{name}.png", data) for name, data in outputs]), notes)

    def _readers(self, aid: str, n: int) -> tuple[bundle.Fetch, bundle.Asset]:
        store = self.store

        async def fetch(path: str) -> tuple[bytes, str] | None:
            return await store.read(aid, path, n)

        async def asset(asset_id: str) -> tuple[bytes, str] | None:
            return await store.asset(aid, asset_id)

        return fetch, asset

    async def _html(self, artifact: dict[str, Any], n: int, chosen: list[Target]) -> Exported:
        fetch, asset = self._readers(artifact["id"], n)
        notes: list[str] = []
        outputs: list[tuple[Target, bytes]] = []
        runtime = serving.runtime()
        for target in chosen:
            found = await fetch(target.path)
            if found is None:
                raise ExportError(f"the version has no {target.path}")
            data, more = await bundle.single_file(target.path, found[0], fetch, asset, runtime)
            notes.extend(more)
            outputs.append((target, data))
        return self._one_or_zip(artifact, n, "html", outputs, notes)

    async def _zip(self, artifact: dict[str, Any], n: int, version: dict[str, Any]) -> Exported:
        files: dict[str, bytes] = {}
        for entry in version["files"]:
            found = await self.store.read(artifact["id"], entry["path"], n)
            if found is not None:
                files[entry["path"]] = found[0]
        assets = []
        for asset in await self.store.assets(artifact["id"]):
            found = await self.store.asset(artifact["id"], asset["id"])
            if found is not None:
                assets.append({**asset, "data": found[0]})
        return self._named(artifact, n, "zip", bundle.handoff_zip(artifact, n, files, assets, serving.runtime()), [])

    def _one_or_zip(self, artifact: dict[str, Any], n: int, ext: str, outputs: list[tuple[Target, bytes]], notes: list[str]) -> Exported:
        if len(outputs) == 1:
            target, data = outputs[0]
            return self._named(artifact, n, ext, data, notes, part=_part(artifact, target))
        entries = [(f"{target.path.rsplit('.', 1)[0]}.{ext}", data) for target, data in outputs]
        return self._named(artifact, n, "zip", _zipped(entries), notes)

    @staticmethod
    def _named(artifact: dict[str, Any], n: int, ext: str, data: bytes, notes: list[str], part: str = "") -> Exported:
        plain, readable = bundle.download_name(artifact["title"], n, ext, part)
        return Exported(data, CONTENT_TYPES[ext], plain, readable, n, list(dict.fromkeys(notes)))

    async def check(self, artifact_id: str, paths: list[str] | None, *, screenshot: bool) -> Checked:
        """Each artboard (or the page) loaded as the app loads it, with what went wrong on the way."""
        artifact, version = await self._pinned(artifact_id, None)
        n = version["n"]
        files = {file["path"] for file in version["files"]}
        chosen = bundle.targets(artifact["type"], await self._index(artifact, n, files), files, paths)
        if len(chosen) > TARGETS_MAX:
            raise ExportError(f"{len(chosen)} boards are more than one check takes ({TARGETS_MAX}); name some with paths")

        async def work(renderer: Any, _origin: str, base: str) -> list[render.Look]:
            return [await renderer.look(f"{base}{quote(target.path)}?dae-capture", target.path, target.width, target.height,
                                        shot=screenshot, full_page=not target.fixed) for target in chosen]

        looks = await self._rendered(work, artifact_id, n)
        return Checked(artifact, n, chosen, looks)


def _part(artifact: dict[str, Any], target: Target) -> str:
    """What a file of one board or page adds to the download's name: the board's title, or the
    page's file when it is not the index."""
    if artifact["type"] == "design":
        return target.title
    return "" if target.path == "index.html" else target.path.rsplit(".", 1)[0]


def _zipped(entries: list[tuple[str, bytes]]) -> bytes:
    buffer = io.BytesIO()
    used: set[str] = set()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries:
            stem, dot, ext = name.rpartition(".")
            unique, count = name, 1
            while unique in used:
                count += 1
                unique = f"{stem}-{count}{dot}{ext}"
            used.add(unique)
            archive.writestr(unique, data)
    return buffer.getvalue()


def _merged(documents: list[tuple[str, bytes]], base: str) -> bytes:
    """The boards' PDFs as one, in the order given. Chromium writes a link as the absolute address
    the page was loaded from, the signed door address: a credential, and dead a quarter of an hour
    later. A link to a board in this PDF becomes a jump to its page, as the prototype would play it;
    any other link into the artifact is dropped. Links to other sites stay."""
    from pypdf import PdfWriter  # Lazy: only a PDF export needs it, and it is slow to import
    from pypdf.generic import ArrayObject, DictionaryObject, NameObject  # Lazy: as above

    writer = PdfWriter()
    first: dict[str, int] = {}
    for path, document in documents:
        first.setdefault(path, len(writer.pages))
        writer.append(io.BytesIO(document))
    for page in writer.pages:
        annotations = page.get("/Annots")
        if not annotations:
            continue
        kept = ArrayObject()
        for reference in annotations.get_object():
            annotation = reference.get_object()
            action = annotation.get("/A")
            uri = action.get_object().get("/URI") if action is not None else None
            if isinstance(uri, str) and uri.startswith(base):
                path = unquote(re.split(r"[?#]", uri[len(base):], maxsplit=1)[0])
                if path not in first:
                    continue
                annotation[NameObject("/A")] = DictionaryObject({
                    NameObject("/S"): NameObject("/GoTo"),
                    NameObject("/D"): ArrayObject([writer.pages[first[path]].indirect_reference, NameObject("/Fit")]),
                })
            kept.append(reference)
        page[NameObject("/Annots")] = kept
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def overflow(target: Target, look: render.Look) -> str:
    """Whether the content spills out of the frame, in words; empty when it fits. An artboard is
    measured on both sides; a page only across, since a page that scrolls down is a page."""
    report = look.report
    if not report:
        return ""
    wide = int(report.get("scroll_w") or 0) - target.width
    tall = int(report.get("scroll_h") or 0) - target.height
    said = []
    if wide > 1:
        said.append(f"{wide} px too wide ({report.get('scroll_w')} for {target.width})")
    if target.fixed and tall > 1:
        said.append(f"{tall} px too tall ({report.get('scroll_h')} for {target.height})")
    return "; ".join(said)


HOOK = "artifact_exporter"


def exporter_for(manager: Any) -> Exporter:
    found = manager.service_hooks.get(HOOK)
    if isinstance(found, Exporter):
        return found
    made = Exporter(manager)
    manager.service_hooks[HOOK] = made
    return made


__all__ = ["CONTENT_TYPES", "FORMATS", "Checked", "Exported", "Exporter", "Request", "exporter_for", "overflow"]
