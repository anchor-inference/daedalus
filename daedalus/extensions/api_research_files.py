"""User files guide planning. They never count as independent sources or become search uploads."""

import asyncio
import io
from typing import Any

from fastapi import HTTPException, UploadFile
from PIL import Image, ImageOps

from daedalus.atlas.extract import document_text
from daedalus.host.engine_factory import TENANT
from daedalus.providers.image_fit import sniffed_mime
from daedalus.research import pdf
from daedalus.security.redact import redact
from daedalus.security.untrusted import inert, injection_signs

MAX_BYTES = 24 * 1024 * 1024


def picture(data: bytes) -> bytes:
    # Strip location metadata and bound decoded size before asking the configured vision model.
    with Image.open(io.BytesIO(data), formats=["JPEG", "PNG", "WEBP", "GIF"]) as image:
        if image.width * image.height > 32_000_000 or getattr(image, "is_animated", False):
            raise ValueError
        image.thumbnail((2048, 2048))
        frame = ImageOps.exif_transpose(image).convert("RGBA")
        base = Image.new("RGB", frame.size, "white")
        base.paste(frame, mask=frame.getchannel("A"))
        out = io.BytesIO()
        base.save(out, format="JPEG", quality=92)
        return out.getvalue()


async def prepare(files: list[UploadFile]) -> tuple[list[str], list[bytes]]:
    if not 1 <= len(files) <= 6:
        raise HTTPException(422, "Choose one to six attachments")
    texts, images = [], []
    remaining = MAX_BYTES
    for file in files:
        data = await file.read(remaining + 1)
        remaining -= len(data)
        if remaining < 0:
            raise HTTPException(413, "Research attachments exceed 24 MiB")
        try:
            if sniffed_mime(data, "").startswith("image/"):
                images.append(await asyncio.to_thread(picture, data))
                continue
            if data.startswith(b"%PDF-"):
                pages = await pdf.pages(data)
                text = "\n".join(pages["pages"])
            else:
                # The same reader as Atlas's: plain text in UTF-8 or Windows-1251 and Word paragraphs.
                # A Word file was refused here while the rest of the app read it.
                text, note = document_text(data.removeprefix(b"\xef\xbb\xbf"), file.content_type or "", file.filename or "")
                if note or not text.strip():
                    raise HTTPException(415, "Use an image, a PDF with selectable text, a Word document or a text file")
            text = " ".join(inert(text).split())
            if not text or redact(text) != text or any(injection_signs(text[i:i+200000]) for i in range(0, len(text), 199800)):
                raise ValueError
            texts.append(text)
        except (ValueError, OSError, Image.DecompressionBombError, SyntaxError) as exc:
            raise HTTPException(422, "Unreadable or unsafe research attachment") from exc
    return texts, images


async def store(manager: Any, images: list[bytes]) -> list[tuple[str, str]]:
    refs = []
    for data in images:
        meta = await manager.blobs.put(TENANT, data, content_type="image/jpeg")
        refs.append((meta.ref, "image/jpeg"))
    return refs
