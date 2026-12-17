"""A research subprocess that runs out of time must free its caller, whatever its pipes still hold."""

import asyncio
import os
import signal
import types
from pathlib import Path

import pytest

from daedalus.research import experiments, pdf


def script(path: Path, body: str) -> Path:
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)
    return path


@pytest.mark.skipif(os.name != "posix", reason="process groups")
def test_a_pdf_reader_killed_mid_output_does_not_hold_its_caller(tmp_path, monkeypatch):
    # The reader is still writing when its time runs out. Reading stopped with the cancelled
    # communicate, the transport stayed paused on a full buffer, the pipe never reached its end, and
    # waiting for the process waited for that pipe forever.
    reader = script(tmp_path / "reader", "exec cat /dev/zero\n")
    monkeypatch.setattr(pdf, "sys", types.SimpleNamespace(executable=str(reader)))
    monkeypatch.setattr(pdf, "PARSE_SECONDS", 0.5)

    async def run():
        async with asyncio.timeout(15):
            with pytest.raises(TimeoutError):
                await pdf.pages(b"%PDF-1.4\n")

    asyncio.run(run())


@pytest.mark.skipif(os.name != "posix", reason="process groups")
def test_an_experiment_that_leaves_its_group_still_times_out(tmp_path):
    marker = tmp_path / "escaped.pid"
    run = script(tmp_path / "run", f"setsid sh -c 'echo $$ > {marker}; exec sleep 60' &\nsleep 60\n")

    async def go():
        async with asyncio.timeout(15):
            return await experiments.execute([str(run)], tmp_path, 0.5)

    try:
        outcome = asyncio.run(go())
        assert outcome.timed_out
    finally:
        if marker.exists():
            try:
                os.kill(int(marker.read_text()), signal.SIGKILL)
            except (ProcessLookupError, ValueError):
                pass
