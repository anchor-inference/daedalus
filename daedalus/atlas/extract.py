"""Text out of whatever was dropped into the wiki: a picture, a voice note, a web page, a PDF, a document.

Each kind of reading sits behind a small interface (:class:`PictureReader`, :class:`Transcriber`,
:class:`PageFetcher`) so the tests run against fakes, and each real one is the host's own way of doing
it, never a second copy: a picture goes to the vision model ImageView uses, a voice note to the
transcriber the Voice settings chose, a link through WebFetch's guard against private addresses.

What comes back is always an :class:`Extracted`: the words, a one-line description, and a ``note``
when nothing could be read, so a drop of an unreadable file still keeps its original and says why
instead of failing.
"""

from __future__ import annotations

import asyncio
import io
import logging
import re
import zipfile
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urljoin, urlsplit

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class Extracted:
    """The words a raw item yields, and what kind of thing it was."""

    text: str
    form: str
    """``text``, ``picture``, ``voice``, ``link``, ``pdf``, ``document`` or ``binary``: what the compiler is told it read."""
    description: str = ""
    """One line on what the item is (a picture's description, a page's title, a PDF's page count)."""
    meta: dict[str, Any] = field(default_factory=dict)
    note: str = ""
    """Why nothing (or only part) was read; empty when everything was."""
    unread: str = ""
    """What kept the item from being read, as one of :data:`UNREAD_REASONS`; empty when it was read. The
    pipeline keeps an unread drop as a page of its kind rather than failing it, and the app says why in
    the operator's language from this word, not from ``note`` (which is the reader's own English)."""


UNREAD_REASONS = (
    "no_transcriber", "transcription_failed", "no_vision", "vision_failed", "bad_picture", "pdf_no_text", "pdf_password",
    "pdf_unreadable", "link_unreachable", "link_not_page", "unknown_type", "document_unreadable", "no_model", "model_failed",
    "video_not_read",
)
"""Why a drop was kept unread. The ones in :data:`LASTING_REASONS` do not change by trying again; the
others may, once a transcriber or a model is set up or a site answers, and the nightly pass retries them."""
LASTING_REASONS = frozenset({"bad_picture", "pdf_no_text", "pdf_password", "pdf_unreadable", "unknown_type", "document_unreadable", "link_not_page",
                             "video_not_read"})


class ExtractionError(Exception):
    """The item could not be read at all: corrupt, refused, or too large. The pipeline keeps the drop unread
    with this message; ``reason`` is the word of :data:`UNREAD_REASONS` the app explains it by."""

    def __init__(self, message: str, reason: str = "") -> None:
        super().__init__(message)
        self.reason = reason


class PictureReader(Protocol):
    async def read(self, data: bytes, mime: str) -> tuple[str, str]:
        """The text on the picture, quoted, and a description of what it shows."""
        ...


class Transcriber(Protocol):
    async def transcribe(self, path: Path) -> str:
        """The words of a recording."""
        ...


@dataclass(slots=True)
class FetchedPage:
    url: str
    """Where the page was read from after redirects."""
    status: int
    content_type: str
    body: bytes


class PageFetcher(Protocol):
    async def fetch(self, url: str) -> FetchedPage:
        """The page at ``url``; raises :class:`ExtractionError` when it is refused or unreachable."""
        ...


# -- pictures -------------------------------------------------------------------------------------


PICTURE_TASK = (
    "This picture was dropped into a personal knowledge base. Answer with two parts. First a line "
    "'DESCRIPTION:' and one or two sentences on what it shows (a receipt, a screenshot of a chat, a "
    "whiteboard, a photo of a place). Then a line 'TEXT:' and every piece of text on it quoted verbatim, "
    "in its own language, keeping dates, sums, names and numbers exactly; 'TEXT: none' when there is none."
)


def downscale_picture(data: bytes, max_edge: int) -> tuple[bytes, str, dict[str, Any]]:
    """The picture turned upright and scaled to ``max_edge`` on its long side, as PNG or JPEG.

    A phone photo is 4000 pixels wide and 5 MB; every vision provider scales it down anyway, and
    sending the original only costs the upload. The original stays in ``raw/`` untouched.
    Raises :class:`ExtractionError` for bytes that are no picture or a decompression bomb."""
    from PIL import Image, ImageOps  # Lazy: only a dropped picture needs the imaging library

    try:
        with Image.open(io.BytesIO(data)) as opened:
            source_format = (opened.format or "").upper()
            picture = ImageOps.exif_transpose(opened)
            picture.load()
    except (OSError, Image.DecompressionBombError, ValueError) as exc:
        raise ExtractionError(f"the picture could not be read: {exc}", "bad_picture") from exc
    width, height = picture.size
    meta: dict[str, Any] = {"width": width, "height": height, "format": source_format}
    if max(width, height) > max_edge:
        scale = max_edge / max(width, height)
        picture = picture.resize((max(1, round(width * scale)), max(1, round(height * scale))), Image.Resampling.LANCZOS)
    meta["sent_width"], meta["sent_height"] = picture.size
    has_alpha = picture.mode in ("RGBA", "LA") or (picture.mode == "P" and "transparency" in picture.info)
    buffer = io.BytesIO()
    if source_format == "JPEG" and not has_alpha:
        picture.convert("RGB").save(buffer, format="JPEG", quality=88)
        return buffer.getvalue(), "image/jpeg", meta
    picture.convert("RGBA" if has_alpha else "RGB").save(buffer, format="PNG")
    return buffer.getvalue(), "image/png", meta


def split_picture_answer(answer: str) -> tuple[str, str]:
    """The vision model's answer as (text on the picture, description). A model that ignored the
    two-part shape is taken whole as the description, which is what it most likely wrote."""
    match = re.search(r"DESCRIPTION:\s*(?P<description>.*?)\s*TEXT:\s*(?P<text>.*)\Z", answer, re.DOTALL | re.IGNORECASE)
    if match is None:
        return "", answer.strip()
    text = match.group("text").strip()
    if text.casefold().rstrip(".") in ("none", "нет", ""):
        text = ""
    return text, match.group("description").strip()


class HostVision:
    """A picture read by the vision model the host already uses for ImageView.

    ``[atlas] vision_preset`` chooses another image-capable preset; otherwise the global vision model
    answers, with ImageView's fallback to the session model when that is switched on."""

    def __init__(self, manager: Any) -> None:
        self.manager = manager

    def _route(self) -> Any:
        config = self.manager.config
        wanted = config.atlas.vision_preset
        preset = config.presets.get(wanted) if wanted else None
        if preset is not None and preset.images:
            from daedalus.host.engine_factory import TENANT  # Lazy: the engine factory pulls the whole host in

            try:
                provider = self.manager.providers.get(preset.provider)
            except KeyError:
                logger.warning("atlas vision preset %s names provider %s, which has no live endpoint", wanted, preset.provider)
            else:
                return provider, preset.model, self.manager.blobs, TENANT, config.atlas.vision_effort or config.vision.effort
        return self.manager.vision_model(None)

    async def read(self, data: bytes, mime: str) -> tuple[str, str]:
        from daedalus.tools.vision import VisionUnavailable, look  # Lazy: the tool module loads the tool decorators

        try:
            answer, _model = await look(self._route(), self.manager, data, mime, PICTURE_TASK, detail="full")
        except VisionUnavailable as exc:
            raise ExtractionError(str(exc), "no_vision") from exc
        return split_picture_answer(answer)


# -- voice ----------------------------------------------------------------------------------------


_FILLERS = re.compile(
    r"(?:,\s*)?(?<![\w-])(?:"
    r"э+(?:-э+)*м*|а+м+|м+|гм+|хм+|ну+(?=,)|типа|короче|как бы|это самое|в общем-то|значит(?=,)|"
    r"u+h+|u+m+|e+r+m*|h+m+|you know|i mean|like(?=,)"
    r")(?![\w-])[,.]?\s*",
    re.IGNORECASE,
)
_SPACES = re.compile(r"[ \t]{2,}")
_SPACE_BEFORE_PUNCTUATION = re.compile(r"\s+([,.!?;:])")
_DOUBLE_COMMA = re.compile(r",\s*,+")
_LEADING_PUNCTUATION = re.compile(r"^[\s,.;:]+")


def clean_transcript(text: str) -> str:
    """A transcript with the hesitations taken out: "э-э", "ну", "типа", "короче", "uh", "you know".

    Light on purpose: a word that is a filler in one sentence carries the meaning in another, so
    "ну", "значит" and "like" go only when a comma follows them ("ну, давай" loses it, "ну и что"
    keeps it). A wrong deletion loses what the operator said; a filler left in costs nothing."""
    cleaned = _FILLERS.sub(" ", text)
    cleaned = _DOUBLE_COMMA.sub(",", cleaned)
    cleaned = _SPACE_BEFORE_PUNCTUATION.sub(r"\1", cleaned)
    cleaned = _SPACES.sub(" ", cleaned)
    lines = [_LEADING_PUNCTUATION.sub("", line).strip() for line in cleaned.splitlines()]
    result = "\n".join(line for line in lines if line)
    return result[:1].upper() + result[1:] if result else ""


class HostSpeech:
    """A recording heard by the transcriber Settings → Voice chose: the local sherpa-onnx model when it is
    installed and picked, the cloud one only when the operator chose that, the same as for a Telegram
    voice note (:func:`daedalus.speech.service.transcribe_recording`)."""

    def __init__(self, speech: Any, config: Any, manager: Any) -> None:
        self.speech = speech
        self.config = config
        self.manager = manager

    async def transcribe(self, path: Path) -> str:
        from daedalus.speech.service import (  # Lazy: the speech stack loads only for a voice note
            note_transcribers,
            transcribe_recording,
        )

        # The host always hands the pipeline this reader, so "no transcriber" is a fact of the settings, not
        # of the reader's absence: asked without one, the voice note read "could not be transcribed" when
        # the truth, and what the operator can act on, is that nothing is set up to hear it.
        # The settings as they are now: the ones this reader was built with go stale at the first save.
        config = getattr(self.manager, "config", None) or self.config
        if not note_transcribers(self.speech, config):
            raise ExtractionError("no speech recognition is set up", "no_transcriber")
        try:
            return await transcribe_recording(self.speech, config, self.manager, path)
        except Exception as exc:  # noqa: BLE001 — TranscriptionError and the engine's own errors read the same here
            raise ExtractionError(f"the recording could not be transcribed: {exc}", "transcription_failed") from exc


# -- web pages ------------------------------------------------------------------------------------


_DROPPED_TAGS = ("script", "style", "noscript", "iframe", "svg", "canvas", "form", "template", "button")
_CHROME_TAGS = ("nav", "footer", "aside", "header")


def html_to_markdown(html: str, base_url: str = "") -> tuple[str, dict[str, str]]:
    """A page's readable part as Markdown, and its title, description and canonical address.

    The article (``<article>``, ``<main>``, GitHub's ``.markdown-body``) when the page marks one, else
    the body without its navigation. Code keeps its indentation in fenced blocks; links are absolute.
    A GitHub or video page comes out as plain as any other: its title and description, and whatever
    text the server sent — nothing is executed, so a page that draws itself in a script yields little."""
    from bs4 import BeautifulSoup, NavigableString, Tag  # Lazy: only a dropped link needs the parser

    soup = BeautifulSoup(html, "html.parser")
    meta: dict[str, str] = {}
    if soup.title and soup.title.string:
        meta["title"] = " ".join(soup.title.string.split())
    for key, names in (("title", ("og:title",)), ("description", ("og:description", "description")), ("site", ("og:site_name",))):
        for name in names:
            tag = soup.find("meta", attrs={"property": name}) or soup.find("meta", attrs={"name": name})
            content = tag.get("content") if isinstance(tag, Tag) else None
            if isinstance(content, str) and content.strip() and (key != "title" or "title" not in meta):
                meta[key] = " ".join(content.split())
                break
    canonical = soup.find("link", attrs={"rel": "canonical"})
    if isinstance(canonical, Tag) and isinstance(canonical.get("href"), str):
        meta["canonical"] = urljoin(base_url, str(canonical["href"]))
    for tag in soup.find_all(_DROPPED_TAGS):
        tag.decompose()
    root = soup.find("article") or soup.find("main") or soup.select_one(".markdown-body") or soup.body or soup
    if root is soup.body or root is soup:
        for tag in root.find_all(_CHROME_TAGS):
            tag.decompose()

    def inline(node: Any) -> str:
        if isinstance(node, NavigableString):
            return re.sub(r"\s+", " ", str(node))
        if not isinstance(node, Tag):
            return ""
        inner = "".join(inline(child) for child in node.children)
        if node.name == "code":
            return f"`{node.get_text()}`"
        if node.name in ("strong", "b"):
            return f"**{inner.strip()}**" if inner.strip() else ""
        if node.name in ("em", "i"):
            return f"*{inner.strip()}*" if inner.strip() else ""
        if node.name == "a" and isinstance(node.get("href"), str):
            href = urljoin(base_url, str(node["href"]))
            label = inner.strip() or href
            return f"[{label}]({href})" if not href.startswith(("javascript:", "#")) else label
        if node.name == "br":
            return "\n"
        if node.name == "img":
            alt = node.get("alt")
            return f"[image: {alt}]" if isinstance(alt, str) and alt.strip() else ""
        return inner

    blocks: list[str] = []

    def block(node: Any, depth: int = 0) -> None:
        if isinstance(node, NavigableString):
            text = re.sub(r"\s+", " ", str(node)).strip()
            if text:
                blocks.append(text)
            return
        if not isinstance(node, Tag):
            return
        name = node.name
        if name in ("h1", "h2", "h3", "h4", "h5", "h6"):
            text = inline(node).strip()
            if text:
                blocks.append("#" * int(name[1]) + " " + text)
        elif name == "pre":
            code = node.find("code")
            classes = (code.get("class") if isinstance(code, Tag) else None) or node.get("class") or []
            language = next((c.split("-", 1)[1] for c in classes if isinstance(c, str) and c.startswith(("language-", "lang-"))), "")
            body = node.get_text().strip("\n")
            blocks.append(f"```{language}\n{body}\n```")
        elif name in ("p", "figcaption", "dt", "dd"):
            text = inline(node).strip()
            if text:
                blocks.append(text)
        elif name == "blockquote":
            text = inline(node).strip()
            if text:
                blocks.append("\n".join(f"> {line.strip()}" for line in text.splitlines() if line.strip()))
        elif name in ("ul", "ol"):
            items = [child for child in node.find_all("li", recursive=False)]
            for index, item in enumerate(items, start=1):
                marker = f"{index}." if name == "ol" else "-"
                text = inline(item).strip()
                if text:
                    blocks.append("  " * depth + f"{marker} {text}")
        elif name == "table":
            rows = []
            for row in node.find_all("tr"):
                cells = [inline(cell).strip().replace("|", "\\|") for cell in row.find_all(("th", "td"))]
                if cells:
                    rows.append("| " + " | ".join(cells) + " |")
            if rows:
                width = rows[0].count("|") - 1
                rows.insert(1, "|" + " --- |" * width)
                blocks.append("\n".join(rows))
        elif name == "hr":
            blocks.append("---")
        else:
            for child in node.children:
                block(child, depth)

    block(root)
    markdown = "\n\n".join(blocks)
    return re.sub(r"\n{3,}", "\n\n", markdown).strip(), meta


class PublicWebFetcher:
    """A page read from the public internet only, with WebFetch's own guard.

    Every hop — the first address and each redirect — is resolved and pinned by
    :func:`daedalus.tools.web._pinned`, which refuses a name with any address that is not public
    (this machine, the local network, the cloud's metadata address, an IPv4 address written as
    IPv6). A dropped link is someone else's address, and a page that redirects to the router must
    not have the wiki copy the router's page."""

    def __init__(self, *, user_agent: str, timeout_seconds: float = 20.0, max_bytes: int = 5_000_000, proxy: str = "", client: Any = None) -> None:
        self.user_agent = user_agent
        self.timeout_seconds = timeout_seconds
        self.max_bytes = max_bytes
        self.proxy = proxy
        self.client = client
        """An ``httpx.AsyncClient`` the tests hand in with a fake transport; otherwise one per fetch."""

    async def fetch(self, url: str) -> FetchedPage:
        import httpx  # Lazy: only a dropped link makes a request

        from daedalus.tools.web import DOWNLOAD_REDIRECTS, DownloadRefused, _pinned  # Lazy: loads the tool decorators

        own = self.client is None
        client = self.client or httpx.AsyncClient(
            follow_redirects=False, timeout=self.timeout_seconds, headers={"user-agent": self.user_agent}, proxy=self.proxy or None, trust_env=False
        )
        current = url
        try:
            for _hop in range(DOWNLOAD_REDIRECTS + 1):
                target, headers, extensions = await _pinned(current, self.proxy)
                # Sent on every request, not only by a client this fetcher made: a client handed in (the host's
                # checks, the evaluation) otherwise went out as httpx's own "python-httpx", which sites refuse.
                headers = {"user-agent": self.user_agent, **headers}
                async with client.stream("GET", target, headers=headers, extensions=extensions) as response:
                    if response.is_redirect and response.headers.get("location"):
                        current = urljoin(current, response.headers["location"])
                        continue
                    declared = int(response.headers.get("content-length") or 0)
                    if declared > self.max_bytes:
                        raise ExtractionError(f"the page is {declared} bytes, past the {self.max_bytes} a link is copied from", "link_not_page")
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        body.extend(chunk)
                        if len(body) > self.max_bytes:
                            raise ExtractionError(f"the page is larger than the {self.max_bytes} bytes a link is copied from", "link_not_page")
                    return FetchedPage(current, response.status_code, response.headers.get("content-type", ""), bytes(body))
            raise ExtractionError(f"more than {DOWNLOAD_REDIRECTS} redirects from {url}; nothing was read", "link_unreachable")
        except DownloadRefused as exc:
            raise ExtractionError(str(exc), "link_unreachable") from exc
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            raise ExtractionError(f"the page could not be fetched: {exc}", "link_unreachable") from exc
        finally:
            if own:
                await client.aclose()


def page_kind(url: str) -> str:
    """``github``, ``video`` or ``web``: recorded so the wiki can tell them apart later; all three are
    read the same way today."""
    host = (urlsplit(url).hostname or "").lower()
    if host == "github.com" or host.endswith(".github.com"):
        return "github"
    if host.endswith(("youtube.com", "youtu.be", "vimeo.com", "rutube.ru", "vk.com")) and ("watch" in url or "youtu.be" in host or "video" in url):
        return "video"
    return "web"


def page_markdown(page: FetchedPage) -> tuple[str, str, dict[str, Any]]:
    """The fetched page as the Markdown copy kept in ``raw/``: a header with the address and when it was
    read, then the readable text. Returns (copy, title, meta)."""
    content_type = page.content_type.split(";", 1)[0].strip().lower()
    text = page.body.decode(_charset(page.content_type) or "utf-8", errors="replace")
    meta: dict[str, Any] = {"url": page.url, "status": page.status, "content_type": content_type, "site_kind": page_kind(page.url)}
    if "html" in content_type or text.lstrip()[:15].lower().startswith(("<!doctype html", "<html")):
        body, head = html_to_markdown(text, page.url)
        meta.update(head)
    elif content_type.startswith("text/") or "json" in content_type or "xml" in content_type:
        body = text.strip()
    else:
        raise ExtractionError(f"the link is a {content_type or 'binary'} file, not a page; drop the file itself instead", "link_not_page")
    title = str(meta.get("title") or page.url)
    header = [f"# {title}", "", f"Source: <{page.url}>"]
    if meta.get("description"):
        header += ["", f"> {meta['description']}"]
    return "\n".join(header) + "\n\n" + body + "\n", title, meta


def _charset(content_type: str) -> str:
    match = re.search(r"charset=([\w-]+)", content_type, re.IGNORECASE)
    return match.group(1) if match else ""


# -- documents ------------------------------------------------------------------------------------


def pdf_text(data: bytes, max_pages: int) -> tuple[str, dict[str, Any]]:
    """The text of a PDF page by page (``## Page N``), and its page count and document title.

    A scanned PDF has pages with no text layer; they come back empty and the meta says how many,
    so the operator learns the scan was kept but not read."""
    from pypdf import PdfReader  # Lazy: only a dropped PDF needs the reader
    from pypdf.errors import PdfReadError  # Lazy: as the reader above

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise ExtractionError("the PDF is protected by a password; it is kept, but its text could not be read", "pdf_password")
        total = len(reader.pages)
        parts: list[str] = []
        empty = 0
        for number, page in enumerate(reader.pages[:max_pages], start=1):
            text = (page.extract_text() or "").strip()
            if not text:
                empty += 1
                continue
            parts.append(f"## Page {number}\n\n{text}")
        info = reader.metadata
        title = str(info.title) if info is not None and info.title else ""
    except (PdfReadError, ValueError, KeyError, TypeError, OSError) as exc:
        raise ExtractionError(f"the PDF could not be read: {exc}", "pdf_unreadable") from exc
    return "\n\n".join(parts), {"pages": total, "pages_read": min(total, max_pages), "pages_without_text": empty, "title": title}


_TEXT_TYPES = ("application/json", "application/xml", "application/x-yaml", "application/yaml", "application/toml", "application/csv")
_WORD_TEXT = re.compile(r"<w:t[^>]*>([^<]*)</w:t>|</w:p>")


def document_text(data: bytes, mime: str, name: str) -> tuple[str, str]:
    """The text of a document where reading it is trivial, and a note when it is not.

    Plain text in any of its forms is decoded; a Word ``.docx`` is a zip whose paragraphs are read
    from ``word/document.xml``. Anything else (a spreadsheet, a presentation, an archive) is kept in
    ``raw/`` as it is, and the note says so, rather than half-reading it badly."""
    lowered = name.lower()
    if mime.startswith("text/") or mime in _TEXT_TYPES or lowered.endswith((".txt", ".md", ".csv", ".json", ".yaml", ".yml", ".toml", ".xml", ".log", ".tsv")):
        for encoding in ("utf-8", "cp1251"):
            try:
                return data.decode(encoding), ""
            except UnicodeDecodeError:
                continue
        return data.decode("utf-8", errors="replace"), "the file is not valid text in UTF-8 or Windows-1251; unreadable characters were replaced"
    if lowered.endswith(".docx") or mime == "application/vnd.openxmlformats-officedocument.wordprocessingml.document":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                # A few megabytes of zip can inflate to gigabytes; a real document's text is far below this.
                if archive.getinfo("word/document.xml").file_size > 64 * 1024 * 1024:
                    return "", "the Word document is too large to read; it is kept as it is"
                xml = archive.read("word/document.xml").decode("utf-8", errors="replace")
        except (zipfile.BadZipFile, KeyError, OSError) as exc:
            return "", f"the Word document could not be opened ({exc}); it is kept as it is"
        pieces: list[str] = []
        for match in _WORD_TEXT.finditer(xml):
            pieces.append(match.group(1) if match.group(1) is not None else "\n")
        import html as html_module  # Lazy: entities appear only in documents

        return html_module.unescape("".join(pieces)).strip(), ""
    return "", f"a {mime or 'binary'} file is kept as it is; its text is not read"


# -- dispatch -------------------------------------------------------------------------------------


AUDIO_SUFFIXES = (".ogg", ".oga", ".opus", ".mp3", ".m4a", ".wav", ".flac", ".aac", ".amr", ".weba")
PICTURE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".heic", ".bmp", ".tiff")


def form_of(mime: str, name: str) -> str:
    """Which reader a raw item goes to, from its type and, when the type is missing, its name."""
    lowered = name.lower()
    if mime == "text/uri-list":
        return "link"
    if mime.startswith("image/") or lowered.endswith(PICTURE_SUFFIXES):
        return "picture"
    if mime.startswith("audio/") or lowered.endswith(AUDIO_SUFFIXES) or mime in ("video/ogg", "application/ogg"):
        return "voice"
    if mime == "application/pdf" or lowered.endswith(".pdf"):
        return "pdf"
    if mime.startswith("video/") or lowered.endswith((".mp4", ".mov", ".webm", ".mkv")):
        return "video"
    if mime in ("text/plain", "text/markdown") and not name:
        return "text"
    return "document"


@dataclass(slots=True)
class Extractors:
    """The readers one installation has. A missing reader is not an error: the item is kept and the
    note says what would have read it."""

    pictures: PictureReader | None = None
    speech: Transcriber | None = None
    pages: PageFetcher | None = None
    picture_edge: int = 2048
    max_pdf_pages: int = 300

    async def extract(self, data: bytes, *, mime: str, name: str, path: Path, url: str = "") -> Extracted:
        form = "link" if url else form_of(mime, name)
        if form == "text":
            return Extracted(data.decode("utf-8", errors="replace"), "text")
        if form == "picture":
            return await self._picture(data)
        if form == "voice":
            return await self._voice(path)
        if form == "pdf":
            try:
                text, meta = await asyncio.to_thread(pdf_text, data, self.max_pdf_pages)
            except ExtractionError as exc:
                return Extracted("", "pdf", "", {}, str(exc), exc.reason or "pdf_unreadable")
            note, unread = "", ""
            if not text:
                note, unread = "the PDF has no text layer (a scan?); it is kept, and its pages were not read", "pdf_no_text"
            elif meta["pages"] > meta["pages_read"]:
                note = f"only the first {meta['pages_read']} of {meta['pages']} pages were read"
            return Extracted(text, "pdf", meta.get("title") or f"PDF, {meta['pages']} pages", meta, note, unread)
        if form == "link":
            raise ExtractionError("a link is read by fetch_page, not extract")
        if form == "video":
            # A Telegram video note is a round .mp4, and nothing here watches a video: it is kept as it is and
            # said so, rather than read as a document and reported as "an unknown kind of file".
            return Extracted("", "video", "", {"mime": mime, "name": name}, "a video is kept as it is; nothing here watches videos", "video_not_read")
        text, note = await asyncio.to_thread(document_text, data, mime, name)
        unread = "" if text else "document_unreadable" if note.startswith("the Word document") else "unknown_type"
        return Extracted(text, "document" if text else "binary", name, {"mime": mime}, note, unread)

    async def _picture(self, data: bytes) -> Extracted:
        try:
            scaled, mime, meta = await asyncio.to_thread(downscale_picture, data, self.picture_edge)
        except ExtractionError as exc:
            # Bytes that are no picture the imaging library knows (a HEIC, a damaged file) are still the
            # operator's: kept, and said so, rather than ending the drop.
            return Extracted("", "picture", "", {}, str(exc), "bad_picture")
        if self.pictures is None:
            return Extracted("", "picture", "", meta, "no vision model is configured, so the picture was kept but not read", "no_vision")
        try:
            text, description = await self.pictures.read(scaled, mime)
        except ExtractionError as exc:
            return Extracted("", "picture", "", meta, f"the picture was kept but not read: {exc}", "no_vision" if exc.reason == "no_vision" else "vision_failed")
        except Exception as exc:  # noqa: BLE001 — a vision model that errors is a picture not read, not a lost drop
            return Extracted("", "picture", "", meta, f"the picture was kept but not read: {type(exc).__name__}: {exc}", "vision_failed")
        return Extracted(text, "picture", description, meta)

    async def _voice(self, path: Path) -> Extracted:
        if self.speech is None:
            return Extracted("", "voice", "", {}, "no speech recognition is set up, so the recording was kept but not transcribed", "no_transcriber")
        try:
            heard = await self.speech.transcribe(path)
        except ExtractionError as exc:
            return Extracted("", "voice", "", {}, f"the recording was kept but not transcribed: {exc}", exc.reason or "transcription_failed")
        except Exception as exc:  # noqa: BLE001 — as for a picture: the recording stays, unheard
            return Extracted("", "voice", "", {}, f"the recording was kept but not transcribed: {type(exc).__name__}: {exc}", "transcription_failed")
        cleaned = clean_transcript(heard)
        return Extracted(cleaned, "voice", "voice note", {"raw_transcript": heard})

    async def fetch_page(self, url: str) -> tuple[str, str, dict[str, Any]]:
        """The Markdown copy of a dropped link, its title and meta."""
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ExtractionError(f"only an http or https address is copied, not {url!r}", "link_unreachable")
        if self.pages is None:
            raise ExtractionError("no web fetcher is configured", "link_unreachable")
        page = await self.pages.fetch(url)
        if page.status >= 400:
            raise ExtractionError(f"the page answered HTTP {page.status}", "link_unreachable")
        return page_markdown(page)


def describe(extracted: Extracted) -> Mapping[str, Any]:
    """What the drop's trace records about a reading: never the text itself, which may be long or private."""
    return {"form": extracted.form, "chars": len(extracted.text), "description": extracted.description[:200], "note": extracted.note,
            "unread": extracted.unread}


__all__ = [
    "AUDIO_SUFFIXES",
    "LASTING_REASONS",
    "UNREAD_REASONS",
    "PICTURE_SUFFIXES",
    "PICTURE_TASK",
    "Extracted",
    "ExtractionError",
    "Extractors",
    "FetchedPage",
    "HostSpeech",
    "HostVision",
    "PageFetcher",
    "PictureReader",
    "PublicWebFetcher",
    "Transcriber",
    "clean_transcript",
    "describe",
    "document_text",
    "downscale_picture",
    "form_of",
    "html_to_markdown",
    "page_kind",
    "page_markdown",
    "pdf_text",
    "split_picture_answer",
]
