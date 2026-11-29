"""What the agent's commands can use on this machine: the converters on its PATH and the libraries in its Python.

An agent that does not know what is installed finds out the expensive way. Asked to read a PDF, one ran
``pdftotext``, got "command not found", and spent three minutes on ``uv add pymupdf`` (two hundred
megabytes, an ONNX runtime among them); asked to check a document's layout, it unpacked LibreOffice from
distribution packages into its session folder. One line in the prompt, taken from what is really there,
turns that into a choice made before the first command.

Probed once per process: the answer only changes when the image does, which restarts the process, and a
line that changed between runs would cost the provider's cache of everything after it.
"""

from __future__ import annotations

import functools
import json
import logging
import shutil
import subprocess

from daedalus.tools.shell import shell_environment

logger = logging.getLogger(__name__)

COMMANDS = ("pdftotext", "pdftoppm", "pdfinfo", "soffice", "pandoc", "file", "ffmpeg", "tesseract", "magick", "rg", "node", "uv")
"""Converters and tools a document or data task reaches for first."""

LIBRARIES = {
    "docx": "python-docx",
    "openpyxl": "openpyxl",
    "pptx": "python-pptx",
    "pypdf": "pypdf",
    "fitz": "pymupdf",
    "matplotlib": "matplotlib",
    "PIL": "pillow",
    "pandas": "pandas",
    "numpy": "numpy",
    "reportlab": "reportlab",
}
"""Import name to package name, for the libraries such a task imports."""

PROBE_TIMEOUT = 10.0

_PROBE = "import importlib.util, json, sys; print(json.dumps([m for m in sys.argv[1:] if importlib.util.find_spec(m)]))"


def _search_path() -> str:
    """The PATH an Exec command gets, the agent's own bin first: asked of the function that builds it."""
    return shell_environment("").get("PATH", "")


def _libraries(python: str | None) -> list[str]:
    if python is None:
        return []
    try:
        done = subprocess.run([python, "-c", _PROBE, *LIBRARIES], capture_output=True, text=True, timeout=PROBE_TIMEOUT, check=False)
        found = json.loads(done.stdout or "[]")
    except (OSError, subprocess.SubprocessError, ValueError):
        logger.warning("could not ask %s which libraries it has", python, exc_info=True)
        return []
    return [LIBRARIES[name] for name in LIBRARIES if name in found]


@functools.cache
def environment_facts() -> str:
    """One prompt line naming what is installed and what is not, or ``""`` when nothing could be probed."""
    path = _search_path()
    have = [name for name in COMMANDS if shutil.which(name, path=path)]
    missing = [name for name in COMMANDS if name not in have]
    python = shutil.which("python3", path=path)
    libraries = _libraries(python)
    absent = [package for package in LIBRARIES.values() if package not in libraries]
    if not have and not libraries:
        return ""
    parts = [", ".join(have) or "none of the usual converters"]
    if python is not None:
        parts.append(f"Python libraries {', '.join(libraries) or 'none of the document ones'}")
    gone = ", ".join(missing + absent)
    hint = " (pdftotext reads a text PDF in a second)" if "pdftotext" in have else ""
    if "pdftoppm" in have:
        # The pages of a PDF, its scans above all, can be looked at by the model itself; without this an
        # agent rendered pages to files and asked a helper to describe them.
        hint += "; DocView reads a PDF by pages and shows a page to you as a picture, ImageView shows you any rendered page or image"
    return (
        f"- Installed for your commands: {'; '.join(parts)}." + (f" Not installed: {gone}." if gone else "")
        + f" Use what is here before installing anything{hint}, and install only what is missing"
        # A session ran ``uv init`` and ``uv add pymupdf python-docx`` for a library the image's python3
        # already had: three minutes of downloads and a 368 MB ``.venv`` left in its folder.
        + (". Call the python3 that is here for these libraries; do not `uv init`, `uv add` or make a virtual"
           " environment in the session folder for them" if libraries else "")
    )


__all__ = ["environment_facts"]
