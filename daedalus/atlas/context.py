"""What is always in the Atlas assistant's context, and what it is told again when that changes.

The block rides in the turn context of the session's first run, never in the system prompt, so the cached
prefix stays the same bytes; later turns carry only the sections whose hash moved, each resent whole, the way
:mod:`daedalus.memory.render` sends the memory block.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from daedalus.atlas.model import ContextBlock


async def assistant_context(service: Any, *, now: datetime) -> ContextBlock:
    raise NotImplementedError


def delta(told: Mapping[str, str], current: ContextBlock) -> tuple[str, dict[str, str]]:
    raise NotImplementedError


__all__ = ["assistant_context", "delta"]
