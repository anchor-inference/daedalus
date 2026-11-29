"""The wiki's background work between requests: wakes decided by a pure :func:`due`, jobs run one at a time.

Jobs are registered by name on :class:`Life`, which :class:`daedalus.extensions.atlas.AtlasService` owns as
``service.life``; the episodes, the map, the profile, the suggestions and the brief each register their own,
so this module never imports theirs. A job is a narrow structured call where the model proposes and code
applies, which is how "never act outside the wiki without the operator" holds by construction.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from daedalus.atlas.model import JobResult, RunContext, Wake

JobRun = Callable[[RunContext], Awaitable[JobResult]]


@dataclass(slots=True)
class Job:
    name: str
    needs_model: bool
    run: JobRun


def due(now: datetime, state: Any, config: Any) -> list[Wake]:
    """The wakes due at ``now``: pure, so the interval rules are tested as a table."""
    raise NotImplementedError


class Budget:
    """The background work's spend gate, over a rolling 24 hours and apart from compiling's daily cap."""

    def __init__(self, service: Any) -> None:
        self.service = service

    async def allow(self, purpose: str, estimate_usd: float) -> bool:
        raise NotImplementedError

    @contextmanager
    def booked(self, purpose: str) -> Iterator[None]:
        raise NotImplementedError
        yield


class Life:
    """The registry of background jobs and the clock that runs them."""

    def __init__(self, service: Any) -> None:
        self.service = service
        self.jobs: dict[str, Job] = {}

    def register(self, name: str, *, needs_model: bool, run: JobRun) -> None:
        """Adds or replaces the job called ``name``. A job that needs a model is skipped, not failed, while no
        safe compiling model is chosen."""
        self.jobs[name] = Job(name, needs_model, run)

    async def tick(self, now: datetime) -> None:
        raise NotImplementedError

    async def run_now(self, wake: str) -> str:
        raise NotImplementedError


__all__ = ["Budget", "Job", "JobRun", "Life", "due"]
