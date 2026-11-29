"""``DocView`` — read a PDF by pages: its text layer fast, and a page as a picture when the text is not enough."""

from __future__ import annotations

import asyncio
import logging
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from protocore.contracts.tools import ToolContext
from protocore.contracts.types import ToolResult, ToolResultImage
from protocore.tools.decorator import tool

from daedalus.tools import search_hint
from daedalus.tools._common import (
    FETCH_MAX_BYTES,
    call_id,
    clip,
    error,
    local_copy,
    output_limit,
    refuse_protected,
    services_for,
)
from daedalus.tools.vision import session_sees

logger = logging.getLogger(__name__)

MODES = ("auto", "extract", "native")

MAX_PDF_BYTES = 100 << 20
"""The largest PDF opened. Read locally, size only costs the time to bring it over; past this a file is a
scanned book, and a page range of a split copy is the better request."""

MAX_TEXT_PAGES = 50
"""Pages one call extracts. The result is clipped to the session's per-call budget anyway; more pages
than this in one call only produce a clip in the middle of a page the agent then has to ask for again."""

DEFAULT_TEXT_PAGES = 20
"""Pages read when the agent names none: the start of the document, and the count of the rest."""

PAGE_LONG_EDGE = 1568
"""The long side a page is rendered at. An A4 page comes out 1109x1568: body text of a scan stays
readable, and it is the size every Claude model keeps without scaling (about 1,550 visual tokens),
which is also what Anthropic's own PDF support spends on a page's image."""

NO_TEXT_CHARS = 16
"""A page with fewer characters than this in its text layer is a scan or a picture, not text."""

RENDER_SECONDS = 60
EXTRACT_SECONDS = 60


@dataclass
class Pages:
    """What one call read: the document's page count, the pages asked for and their text layers."""

    count: int
    numbers: list[int]
    texts: dict[int, str] = field(default_factory=dict)

    def empty(self) -> list[int]:
        return [n for n in self.numbers if len(self.texts.get(n, "").strip()) < NO_TEXT_CHARS]


@search_hint(
    "pdf document read pdf pages scan scanned statement report paper extract text from pdf page image "
    "пдф документ прочитать pdf страницы скан отчёт методичка вытащить текст из pdf страница картинкой"
)
@tool(
    name="DocView",
    description=(
        "Read a PDF by pages. pages='1-5' or '3,7,10-12' (1-based; default the first 20 for text and the first few for pictures, at most 50 a call). "
        "mode='extract' returns each page's text layer, fast and cheap (about 500-800 tokens a page) — the "
        "right choice for a text PDF; the result names pages that have no text layer. mode='native' shows the "
        "pages to you as pictures, one picture a page, together with their text: for scans, tables, charts, "
        "layout, or checking a PDF you produced; it costs about 1,500 tokens a page and shows at most a few "
        "pages a call, so ask for the pages you need, never the whole file. mode='auto' (the default) extracts, "
        "and shows as pictures the requested pages that turn out to be scans, within the same page limit. "
        "Native needs a model that takes images; otherwise the text is returned and the result says so. "
        "For .docx, .xlsx and other office files convert to PDF first; for plain text files use Read."
    ),
)
async def doc_view(context: ToolContext, path: str, pages: str = "", mode: str = "auto") -> ToolResult:
    services = services_for(context)
    target = services.resolve(path)
    if refusal := refuse_protected(context, services, target, "read"):
        return refusal
    wanted = (mode or "auto").strip().lower()
    if wanted not in MODES:
        return error(context, f"mode is one of {', '.join(MODES)}, not {mode!r}")
    fs = services.fs
    if not await fs.is_file(target):
        return error(context, f"no such file: {target}")
    size = await fs.size(target)
    if size > MAX_PDF_BYTES:
        return error(context, f"{target} is {size} bytes, past the {MAX_PDF_BYTES} DocView opens; split it first "
                              "(qpdf --split-pages, or pdfseparate) and open the part you need")
    try:
        local = await local_copy(services, target, limit=min(MAX_PDF_BYTES, FETCH_MAX_BYTES))
        head = await asyncio.to_thread(_head, local)
    except (OSError, ValueError) as exc:
        return error(context, str(exc))
    if not head.startswith(b"%PDF"):
        return error(context, f"{target} is not a PDF; DocView reads PDF files. Convert an office file to PDF first "
                              "(libreoffice --headless --convert-to pdf), and read a text file with Read")
    try:
        count = await asyncio.to_thread(page_count, local)
    except DocumentError as exc:
        return error(context, f"{target}: {exc}")
    manager = services.extra.get("manager")
    keep = _page_budget(manager)
    try:
        # Native with no pages named starts at the first page and shows what one call may, rather than
        # refusing the default it would itself have chosen.
        numbers = parse_pages(pages, count, limit=MAX_TEXT_PAGES, default=keep if wanted == "native" else DEFAULT_TEXT_PAGES)
    except ValueError as exc:
        return error(context, str(exc))
    if wanted == "native" and len(numbers) > keep:
        return error(context, f"mode='native' shows at most {keep} pages a call and {len(numbers)} were asked for; "
                              f"ask for a range of at most {keep} pages, or use mode='extract' for the text of more")
    try:
        read = await asyncio.to_thread(extract, local, numbers, count)
    except DocumentError as exc:
        return error(context, f"{target}: {exc}")
    sees, why = await session_sees(manager, context.session_id)
    if wanted == "native":
        shown = numbers
    elif wanted == "auto":
        shown = read.empty()[:keep]
    else:
        shown = []
    notes: list[str] = []
    if shown and not sees:
        notes.append(f"[pages not shown as pictures: {why}; the text layer is all there is here — ImageView with "
                     "mode='describe' on a page rendered with pdftoppm has a vision model read it]")
        shown = []
    images: list[ToolResultImage] = []
    if shown:
        try:
            images = await asyncio.to_thread(render_pages, local, shown, str(target))
        except DocumentError as exc:
            notes.append(f"[pages not shown as pictures: {exc}]")
    return ToolResult(
        tool_call_id=call_id(context),
        content=clip(_text(str(target), read, [image.metadata["page"] for image in images], notes, wanted, keep),
                     output_limit(context), note="one call returns at most this much; ask for fewer pages"),
        images=tuple(images),
        metadata={"document": str(target), "pages": _ranges(numbers), "page_count": count,
                  "shown": _ranges([image.metadata["page"] for image in images]), "mode": wanted},
    )


def _page_budget(manager: Any) -> int:
    """At most as many pages a call as requests keep pictures, so every page shown reaches the model."""
    vision = getattr(getattr(manager, "config", None), "vision", None)
    return max(1, int(getattr(vision, "keep_images", 4) or 4))


def _head(path: Path) -> bytes:
    with path.open("rb") as handle:
        return handle.read(1024).lstrip()


def _text(name: str, read: Pages, shown: list[int], notes: list[str], mode: str, keep: int) -> str:
    lines = [f"{name}: {read.count} pages; pages {_ranges(read.numbers)}"
             + (f", pages {_ranges(shown)} shown as pictures after this text" if shown else "")]
    lines.extend(notes)
    rest = [n for n in read.empty() if n not in shown]
    if rest:
        lines.append(f"[no text layer on pages {_ranges(rest)} (a scan or a picture): DocView with mode='native' "
                     f"and pages='{_ranges(rest[:keep])}' shows them]")
    for number in read.numbers:
        text = read.texts.get(number, "").rstrip()
        lines.append(f"\n--- page {number} ---\n{text or '[no text]'}")
    if read.numbers and read.numbers[-1] < read.count and mode != "native":
        lines.append(f"\n[pages {read.numbers[-1] + 1}-{read.count} not read: ask with pages='{read.numbers[-1] + 1}-"
                     f"{min(read.count, read.numbers[-1] + DEFAULT_TEXT_PAGES)}']")
    return "\n".join(lines)


class DocumentError(Exception):
    """The PDF could not be read; the message says why, in words the agent can act on."""


def parse_pages(spec: str, count: int, *, limit: int, default: int) -> list[int]:
    """``'1-5'``, ``'3,7,10-12'`` or ``''`` as the sorted page numbers they name, within ``1..count``.

    A ``ValueError`` names what is wrong: a page past the end, a range backwards, more pages than ``limit``."""
    text = re.sub(r"\s+", "", str(spec or ""))
    if not text:
        return list(range(1, min(count, default) + 1))
    numbers: set[int] = set()
    for part in text.split(","):
        match = re.fullmatch(r"(\d+)(?:-(\d+)?)?", part)
        if match is None:
            raise ValueError(f"pages is a list of numbers and ranges such as '1-5' or '3,7,10-12', not {spec!r}")
        first = int(match.group(1))
        last = int(match.group(2)) if match.group(2) else (count if part.endswith("-") else first)
        if first < 1 or last < first:
            raise ValueError(f"page range {part!r} is backwards or starts before page 1")
        if first > count:
            raise ValueError(f"the document has {count} pages; page {first} is past its end")
        numbers.update(range(first, min(last, count) + 1))
        if len(numbers) > limit:
            raise ValueError(f"at most {limit} pages a call; ask for a shorter range")
    return sorted(numbers)


def _ranges(numbers: list[int]) -> str:
    """``[1, 2, 3, 7]`` as ``'1-3,7'``."""
    out: list[str] = []
    for number in sorted(numbers):
        if out and number == int(out[-1].split("-")[-1]) + 1:
            out[-1] = f"{out[-1].split('-')[0]}-{number}"
        else:
            out.append(str(number))
    return ",".join(out)


def page_count(path: Path) -> int:
    """The number of pages, read by pypdf, which ships with the host: counting needs no page parsed."""
    from pypdf import PdfReader  # Lazy: only a PDF read needs the reader
    from pypdf.errors import PdfReadError  # Lazy: as the reader above

    try:
        reader = PdfReader(path)
        if reader.is_encrypted:
            try:
                if not reader.decrypt(""):
                    raise DocumentError("the PDF is encrypted with a password; decrypt it first (qpdf --decrypt --password=...)")
            except NotImplementedError as exc:
                raise DocumentError(f"the PDF is encrypted in a way that cannot be opened here: {exc}") from exc
        return len(reader.pages)
    except PdfReadError as exc:
        raise DocumentError(f"not a readable PDF: {exc}") from exc


def extract(path: Path, numbers: list[int], count: int) -> Pages:
    """The text layers of pages ``numbers``, by the fastest extractor present.

    ``pdftotext`` (poppler) when it is installed: it reads a 300-page text PDF in well under a second and
    keeps the columns of a table apart with ``-layout``. Otherwise pypdf, which the host always has and
    which is several times slower but needs nothing installed — a session must never have to install a
    library to read a PDF, which once took longer than the reading itself."""
    read = Pages(count=count, numbers=numbers)
    binary = shutil.which("pdftotext")
    if binary is not None:
        try:
            for first, last in _runs(numbers):
                pieces = _pdftotext(binary, path, first, last)
                # One form feed ends every page, so the pages of a run are its pieces in order.
                for offset, piece in enumerate(pieces[: last - first + 1]):
                    read.texts[first + offset] = piece
            return read
        except _ExtractorFailed as exc:
            logger.info("pdftotext failed on %s (%s); reading with pypdf", path, exc)
            read.texts.clear()
    from pypdf import PdfReader  # Lazy: as in page_count
    from pypdf.errors import PdfReadError  # Lazy: as in page_count

    try:
        reader = PdfReader(path)
        if reader.is_encrypted:
            reader.decrypt("")
        for number in numbers:
            read.texts[number] = reader.pages[number - 1].extract_text() or ""
    except (PdfReadError, ValueError, KeyError) as exc:
        raise DocumentError(f"the text could not be extracted: {exc}") from exc
    return read


class _ExtractorFailed(Exception):
    pass


def _runs(numbers: list[int]) -> list[tuple[int, int]]:
    """Sorted page numbers as their runs of consecutive pages, so '3,40' reads two pages, not thirty-eight."""
    runs: list[tuple[int, int]] = []
    for number in numbers:
        if runs and number == runs[-1][1] + 1:
            runs[-1] = (runs[-1][0], number)
        else:
            runs.append((number, number))
    return runs


def _pdftotext(binary: str, path: Path, first: int, last: int) -> list[str]:
    try:
        done = subprocess.run([binary, "-layout", "-enc", "UTF-8", "-f", str(first), "-l", str(last), str(path), "-"],
                              capture_output=True, timeout=EXTRACT_SECONDS, check=False)
    except subprocess.TimeoutExpired as exc:
        raise DocumentError(f"extracting the text of pages {first}-{last} took over {EXTRACT_SECONDS} s; ask for fewer pages") from exc
    if done.returncode != 0:
        raise _ExtractorFailed(done.stderr.decode("utf-8", "replace")[:200])
    return done.stdout.decode("utf-8", "replace").split("\f")


def render_pages(path: Path, numbers: list[int], name: str) -> list[ToolResultImage]:
    """Pages ``numbers`` as one picture each, by ``pdftoppm``, scaled to :data:`PAGE_LONG_EDGE`.

    One page to a picture, never a strip of several: a model given six pages stitched together read
    them as one and invented a title none of them had."""
    binary = shutil.which("pdftoppm")
    if binary is None:
        raise DocumentError("rendering a page needs poppler's pdftoppm, which is not installed here")
    from PIL import Image  # Lazy: only a rendered page needs the imaging library

    images: list[ToolResultImage] = []
    with tempfile.TemporaryDirectory(prefix="docview-") as folder:
        for number in numbers:
            stem = Path(folder) / f"p{number}"
            try:
                done = subprocess.run([binary, "-png", "-singlefile", "-f", str(number), "-l", str(number),
                                       "-scale-to", str(PAGE_LONG_EDGE), str(path), str(stem)],
                                      capture_output=True, timeout=RENDER_SECONDS, check=False)
            except subprocess.TimeoutExpired as exc:
                raise DocumentError(f"rendering page {number} took over {RENDER_SECONDS} s") from exc
            picture = stem.with_suffix(".png")
            if done.returncode != 0 or not picture.is_file():
                raise DocumentError(f"page {number} could not be rendered: {done.stderr.decode('utf-8', 'replace')[:200]}")
            data = picture.read_bytes()
            with Image.open(picture) as probe:
                width, height = probe.size
            images.append(ToolResultImage(data=data, mime_type="image/png", width=width, height=height,
                                          metadata={"source": "DocView", "path": name, "page": number}))
    return images


TOOLS = [doc_view]

__all__ = ["MODES", "TOOLS", "DocumentError", "extract", "page_count", "parse_pages", "render_pages"]
