from __future__ import annotations

import contextlib
import faulthandler
import os
import signal
import sys
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from daedalus.config import RuntimeConfig, Settings
from daedalus.stores.database import Database
from tests.support.models import model_config

REPO_ROOT = Path(__file__).resolve().parents[1]


def pytest_collection_finish(session: pytest.Session) -> None:
    """Take everything that exists once the tests are collected out of the collector's sight.

    By then every module of the code base and of the suite is imported, which is well over a million
    objects that live until the process ends. The cyclic collector walks all of them on every full
    collection, and it runs one every so often for the whole of a suite that allocates constantly:
    measured over a third of the suite, thirty-one full collections took twenty seconds between them,
    and each one costs more as the run goes on. ``gc.freeze`` moves what exists now into a generation
    the collector never scans; what the tests themselves allocate is collected exactly as before.
    """
    import gc

    gc.collect()
    gc.freeze()


LONGEST_TESTS = (
    "tests/unit/test_public_text.py::test_the_public_audit_refuses_a_committed_binary_and_a_machine_path",
    "tests/unit/test_atlas_pipeline.py::test_a_compiler_that_wants_to_ask_about_every_drop_leaves_at_most_the_budget_open",
)
"""The tests that take longest on their own (the audit of the whole history, five hundred drops through the
pipeline), by the order of their cost and nothing else. Run in parallel, a test that is picked up last holds
the end of the suite for as long as it takes while every other worker is done, so these are started first."""


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Start the longest tests first. The order of the others, and so every worker's collection, is unchanged."""
    rank = {nodeid: place for place, nodeid in enumerate(LONGEST_TESTS)}
    items.sort(key=lambda item: rank.get(item.nodeid, len(rank)))


TEST_TIMEOUT_SECONDS = float(os.environ.get("DAEDALUS_TEST_TIMEOUT", "300"))
"""How long one phase of one test (setup, the test, teardown) may run before it is failed with every
thread's stack. A run of the Telegram tests once sat for two hours and forty-five minutes with nothing on
the terminal until it was killed, and the next run passed: a hang that only kills the run says nothing
about where it was. 0 switches the guard off."""


class TestTimedOut(Exception):
    """Raised inside a test that ran past :data:`TEST_TIMEOUT_SECONDS`, where it was when the time ran out."""

    __test__ = False


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_setup(item: pytest.Item) -> Iterator[None]:
    with _watched(item, "setup"):
        yield


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_call(item: pytest.Item) -> Iterator[None]:
    with _watched(item, "call"):
        yield


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_teardown(item: pytest.Item) -> Iterator[None]:
    with _watched(item, "teardown"):
        yield


@contextlib.contextmanager
def _watched(item: pytest.Item, phase: str) -> Iterator[None]:
    """Fail the phase with a traceback if it outlasts the limit.

    A timer signal, not a thread: the exception has to be raised in the test's own thread, where the event
    loop sits blocked in ``select`` or a coroutine spins, so it unwinds through the test and is reported as
    its failure, the stack of every thread written first. The suite then goes on to the next test."""
    if TEST_TIMEOUT_SECONDS <= 0 or threading.current_thread() is not threading.main_thread() or not hasattr(signal, "setitimer"):
        yield
        return

    def expired(signum: int, frame: object) -> None:
        sys.stderr.write(f"\n{item.nodeid} ({phase}) ran past {TEST_TIMEOUT_SECONDS:g} s; every thread's stack:\n")
        faulthandler.dump_traceback(file=sys.stderr, all_threads=True)
        raise TestTimedOut(f"{item.nodeid} ({phase}) ran past {TEST_TIMEOUT_SECONDS:g} s")

    previous = signal.signal(signal.SIGALRM, expired)
    signal.setitimer(signal.ITIMER_REAL, TEST_TIMEOUT_SECONDS)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def rebuilder_at(tmp_path: Path) -> Path:
    """A trigger directory with a fresh heartbeat in it: what a running rebuilder looks like.

    The capability probe asks whether something is on the other end of that directory, so a test that
    wants the full self-development surface has to put a rebuilder there rather than rely on the
    compose file naming one (it always does; the service is behind a profile that is off by default).
    """
    directory = tmp_path / "rebuild-trigger"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "alive").write_text("")
    return directory


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    os.environ.setdefault("OWNER_USER_ID", "1")
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        state_dir=tmp_path / "state",
        workspaces_dir=tmp_path / "workspaces",
        bot_repo_dir=REPO_ROOT,
        core_repo_dir=REPO_ROOT.parent / "protocore-exp",
        owner_user_id=1,
        telegram_bot_token="123:abc",
        # The self-development prerequisites, stubbed: the checkouts are really there in the repository
        # under test, and these two stand in for the token and for a running rebuilder, so the capability
        # probe resolves to server mode and the suite exercises the full surface.
        github_token="stub-token-for-the-capability-probe",
        rebuild_trigger_dir=rebuilder_at(tmp_path),
    )


@pytest.fixture
def config() -> RuntimeConfig:
    """A configuration that can run: the shipped defaults carry no model at all."""
    return model_config()


@pytest.fixture
async def db(settings: Settings) -> Database:
    database = Database(settings.db_path, workspaces_dir=settings.workspaces_dir)
    await database.open()
    yield database  # type: ignore[misc]
    await database.close()


@pytest.fixture(scope="session", autouse=True)
def package_cache_of_the_suite(tmp_path_factory: pytest.TempPathFactory) -> None:
    """The shared package caches every command is pointed at, made in a folder of the suite's own.

    Without it a test running a command would make the installation's cache folder (``/srv/cache`` in a
    container, the user's cache folder natively) and link the machine's browsers into it.
    """
    os.environ["DAEDALUS_PACKAGE_CACHE"] = str(tmp_path_factory.mktemp("package-cache"))


@pytest.fixture(autouse=True)
def fresh_sandbox_probe() -> None:
    """Each test asks for the sandbox afresh. The probe's answer lasts a minute, and one made while a test stood
    in for ``bwrap_path`` ("not installed") would otherwise outlive it and fail the next test that uses the real one."""
    from daedalus.tools import shell  # Lazy: the suite's environment is set before the tools are imported.

    shell.invalidate_bwrap()


@pytest.fixture(scope="session", autouse=True)
def migrated_template(tmp_path_factory: pytest.TempPathFactory) -> object:
    """Every new database in the suite starts as a copy of one migrated once, not as an empty file.

    Running the hundred-odd migrations on an empty file costs about 0.2 s, and nearly every test that
    touches the host opens a fresh database — directly, through ``DaedalusApp`` or through a session
    manager — so the suite spent minutes replaying the same schema. The copy is made by the very same
    ``Database.open`` on an empty path, and ``open`` still runs on the copy (pragmas, the version
    check, ``_migrate`` finding nothing left to do), so what a test sees is byte for byte what it
    would have built itself. The migrations on an empty database insert nothing that depends on the
    workspaces folder or the environment, which is why one template serves every test.

    The copy is skipped whenever a test has replaced ``MIGRATIONS`` (to stop at an older schema or to
    break one step) or the path already exists (a test that built an old database by hand): those
    tests are about migrating, and they get the real walk from wherever they start.
    """
    import asyncio
    import shutil

    from daedalus.stores import database as database_module

    template = tmp_path_factory.mktemp("migrated-template") / "template.sqlite"

    async def build() -> None:
        database = Database(template, workspaces_dir=template.parent / "workspaces")
        await database.open()
        await database.close()  # the last connection closing folds the write-ahead log into the file

    asyncio.run(build())
    migrations, count = database_module.MIGRATIONS, len(database_module.MIGRATIONS)
    real_open = Database.open

    async def open_from_template(self: Database) -> None:
        if database_module.MIGRATIONS is migrations and len(migrations) == count and not self.path.exists():
            self.path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(template, self.path)
        await real_open(self)

    Database.open = open_from_template  # type: ignore[method-assign]
    try:
        yield template
    finally:
        Database.open = real_open  # type: ignore[method-assign]


@pytest.fixture
def bare_sandbox(monkeypatch: pytest.MonkeyPatch) -> None:
    """A guest's command in the sandbox alone, without the box around it, which takes root and a cgroup of its own.
    For tests of what a command can see; what it can use has its own tests and a proof in the image."""
    from daedalus.host import session_runner
    from daedalus.tools import shell

    for module in (shell, session_runner):
        monkeypatch.setattr(module, "guest_limits_status", lambda: "ok")
    monkeypatch.setattr(shell, "guest_box_argv", shell.guest_sandbox_argv)


@pytest.fixture(autouse=True)
def no_push_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    """The doctor's push dry run is answered in place for every test, not sent to the remote.

    It runs in a git subprocess, which the socket guard below cannot see: every test that ran the
    doctor in server mode asked GitHub twice, about a second each. See ``tests/support/doctor.py``.
    """
    from tests.support.doctor import answer_the_push_probe

    answer_the_push_probe(monkeypatch)


class NetworkBlocked(OSError):
    """Raised in place of a connection the test suite is not allowed to make.

    An ``OSError`` on purpose, and not something exotic: every client in this code base already has a
    path for "the network did not answer", and that path is what a test on a machine with no route
    out would take. Refusing the connection this way exercises it rather than bypassing it.
    """


BLOCKED: list[str] = []
"""Every non-loopback address something tried to reach, in order, for when a test has to be found."""


def _loopback(address: object) -> bool:
    """Whether an address is this machine talking to itself, which the suite does constantly.

    The launcher fake, the model host fake, the supervisor's TCP port and every ASGI client are real
    sockets on 127.0.0.1 or a unix path, so the ban is on leaving the machine and not on sockets.
    """
    if not isinstance(address, tuple) or not address:
        return True  # a unix socket, or something with no host in it at all
    host = str(address[0] or "")
    return host in ("", "::", "0.0.0.0") or host.startswith("127.") or host in ("localhost", "::1", "::ffff:127.0.0.1")


@pytest.fixture(scope="session", autouse=True)
def no_network() -> object:
    """The suite may not leave the machine, and an attempt is refused rather than waited out.

    This is not tidiness. A real outbound call in a unit test is a test whose result depends on
    somebody else's server: it fails when that server is down, it leaks the machine's address to it,
    and — the reason this exists — it can hang. ``SessionManager.start`` refreshes model prices from
    models.dev on its first tick, so *every* test that starts a manager opened an HTTPS connection;
    when one of those was left half-closed the suite stopped dead, with the sockets in CLOSE-WAIT and
    nothing on the terminal, for as long as anybody was willing to wait.

    Patched at ``socket.socket.connect``, which is underneath httpx, aiohttp, asyncio's own
    ``create_connection`` and the standard library alike, so there is no client left to forget.
    """
    import socket

    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex

    def guard(self: socket.socket, address: object) -> object:
        if _loopback(address):
            return real_connect(self, address)  # type: ignore[arg-type]
        BLOCKED.append(str(address))
        raise NetworkBlocked(f"the test suite may not open a connection to {address!r}")

    def guard_ex(self: socket.socket, address: object) -> int:
        if _loopback(address):
            return real_connect_ex(self, address)  # type: ignore[arg-type]
        BLOCKED.append(str(address))
        raise NetworkBlocked(f"the test suite may not open a connection to {address!r}")

    socket.socket.connect = guard  # type: ignore[method-assign]
    socket.socket.connect_ex = guard_ex  # type: ignore[method-assign]
    try:
        yield None
    finally:
        socket.socket.connect = real_connect  # type: ignore[method-assign]
        socket.socket.connect_ex = real_connect_ex  # type: ignore[method-assign]


@pytest.fixture(scope="session", autouse=True)
def shared_route_schemas() -> object:
    """The app's routes are built from schemas that are built once, not once for every test that builds the app.

    See ``tests/support/route_schemas.py``: about a third of the suite's time went to generating the same
    few hundred pydantic schemas for the same routes."""
    from tests.support.route_schemas import restore, share_type_adapters

    shared = share_type_adapters()
    try:
        yield None
    finally:
        restore(shared)


@pytest.fixture(scope="session", autouse=True)
def no_disk_flush() -> object:
    """Nothing the suite writes waits for the disk to confirm it.

    Every durable write in the host (an atomic file replace, a blob, a secret, a key) ends in ``os.fsync``,
    and a test that imports a few hundred pages made fifteen hundred of them, each one waiting for the
    drive: a second on a quiet machine and far more on one that is building something. A database a test
    builds by hand to be migrated flushes four times for every row it commits, the same way. All of it
    lives in a temporary folder that goes with the test, so there is nothing for a flush to protect: a
    connection opened here does not flush (a process dying still leaves everything it wrote, which is all a
    test can ask), and ``os.fsync`` only checks that it was given an open descriptor. A test of what a write does around its flush replaces
    ``os.fsync`` itself and is not affected."""
    import sqlite3

    real_fsync = os.fsync
    real_connect = sqlite3.connect

    def connect(*args: object, **kwargs: object) -> sqlite3.Connection:
        connection = real_connect(*args, **kwargs)  # type: ignore[call-overload]
        with contextlib.suppress(sqlite3.Error):
            connection.execute("PRAGMA synchronous=OFF")
        return connection

    os.fsync = os.fstat  # type: ignore[assignment]  # still refuses a closed descriptor or a path, as a flush would
    sqlite3.connect = connect  # type: ignore[assignment]
    try:
        yield None
    finally:
        os.fsync = real_fsync
        sqlite3.connect = real_connect


@pytest.fixture(scope="session", autouse=True)
def no_price_refresh() -> object:
    """A session manager started by a test does not go to models.dev for prices.

    The guard above refused the connection, but only after the name had been looked up: every test
    whose manager lived past the first tick of the daily refresh resolved models.dev through the
    machine's resolver, which the guard cannot see, and then logged "models.dev prices not
    refreshed". The background refresh is the only caller; a test about prices patches
    ``modelsdev.fetch_catalog`` and calls ``refresh_prices`` itself, which this leaves alone.
    """
    from daedalus.host.session_runner import SessionManager

    real_refresh = SessionManager._refresh_prices_daily

    async def refresh_nothing(self: SessionManager) -> None:
        return None

    SessionManager._refresh_prices_daily = refresh_nothing  # type: ignore[method-assign]
    try:
        yield None
    finally:
        SessionManager._refresh_prices_daily = real_refresh  # type: ignore[method-assign]
