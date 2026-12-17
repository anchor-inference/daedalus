"""Bound CPU, memory and output independently of what a remote PDF declares."""

import asyncio
import contextlib
import json
import os
import signal
import sys
import tempfile
from pathlib import Path

from daedalus.processes import shell_exited

PARSE_SECONDS = 25
"""How long one document may take to read. A slower one is killed and counts as unreadable."""


async def pages(data: bytes) -> dict:
    if b"%PDF-" not in data[:1024]:
        raise ValueError("invalid PDF")
    with tempfile.TemporaryDirectory(prefix="research-") as root:
        path = Path(root) / "source.pdf"
        await asyncio.to_thread(path.write_bytes, data)
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-I", "-m", "daedalus.research.pdf", str(path),
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, env={"PATH": os.defpath, "HOME": root},
            start_new_session=True,
        )
        try:
            async with asyncio.timeout(PARSE_SECONDS):
                output, _ = await proc.communicate()
        finally:
            if proc.returncode is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                # Not a bare ``proc.wait()``: it resolves only once stdout is closed too, and a reader
                # killed mid-output leaves the pipe paused with its rest unread, so nothing ever saw
                # the end. A ten-megabyte handbook held a research run's verification that way for
                # good. The rest is read so the pipe closes, within a bound in case it never does.
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(5):
                        await proc.stdout.read()
                await shell_exited(proc)
        if proc.returncode:
            raise ValueError("unreadable PDF")
        return json.loads(output)


def extract(path: Path):
    import resource  # Lazy: only the isolated reader needs POSIX limits

    resource.setrlimit(resource.RLIMIT_AS, (768 << 20, 768 << 20))
    resource.setrlimit(resource.RLIMIT_CPU, (15, 16))
    resource.setrlimit(resource.RLIMIT_FSIZE, (4 << 20, 4 << 20))
    from pypdf import PdfReader  # Lazy: load document parsers only after setting resource limits

    from daedalus.tools import documents  # Lazy: keep extraction dependencies inside the child

    pdf = PdfReader(path)
    count = len(pdf.pages)
    meta = pdf.metadata
    numbers = list(range(1, min(count, 200) + 1))
    result = documents.extract(path, numbers, count)
    text = [result.texts.get(i, "").strip() for i in numbers]
    if not any(text) or sum(map(len, text)) > 2_000_000:
        raise ValueError("no readable text within limits")
    return dict(pages=text, total=count, title=str(meta.title or "")[:300] if meta else "",
                author=str(meta.author or "")[:300] if meta else "")


if __name__ == "__main__":
    print(json.dumps(extract(Path(sys.argv[1]))))
