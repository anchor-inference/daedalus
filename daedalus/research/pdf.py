"""Bound CPU, memory and output independently of what a remote PDF declares."""

import asyncio
import json
import os
import signal
import sys
import tempfile
from pathlib import Path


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
            async with asyncio.timeout(25):
                output, _ = await proc.communicate()
        finally:
            if proc.returncode is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                await proc.wait()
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
