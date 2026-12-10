"""The host's event bus: one in-process publish/subscribe with a persisted, resumable ring.

Everything that happens to a session, a terminal, a staff member or a notification is published
here once, and everything that wants to know — the app's stream, the notification router, an
orchestrator's wake queue, the desktop launcher — subscribes here rather than polling a table.

What the bus promises:

- **Order.** A persisted event is numbered by ``seq`` (``AUTOINCREMENT``, so a number is never
  handed out twice, not after a prune and not after a restart), and every subscriber receives the
  persisted events in ``seq`` order. An ephemeral event has ``seq == 0`` and arrives in publish
  order among the live ones.
- **Durability before delivery.** A persisted event is in ``app_events`` before any subscriber sees
  it, so whatever a subscriber has seen it can replay after a restart with ``after=<its cursor>``.
- **A publisher never waits for a subscriber.** A subscriber that falls behind its bounded buffer
  stops receiving live events, reads what it missed from the table, and rejoins; only ephemeral
  events can be lost that way. A cursor older than retention yields one ``bus.gap`` item first.
- **One contract.** Every event type is registered below with a ``TypedDict`` for its payload, and
  ``publish`` refuses an unknown type, a missing required key, or a value JSON cannot carry. Extra
  keys pass, so an owner can add optional keys to its types; nobody renames or removes one.

This module deliberately does not use ``from __future__ import annotations``: with postponed
annotations a ``TypedDict`` sees ``NotRequired[...]`` as a string and reports every key as required,
which would make ``publish`` refuse payloads that are perfectly valid.
"""

import asyncio
import json
import logging
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, NotRequired, TypedDict

import aiosqlite

from daedalus.security import redact
from daedalus.stores.database import Database

logger = logging.getLogger(__name__)


# -- payloads ------------------------------------------------------------------------------------
#
# One ``TypedDict`` per event type. The ids an event concerns (project, session, staff member,
# terminal) are not in the payload: they are columns, so a filter can select on them in SQL.


class RunStarted(TypedDict):
    run_id: str
    origin: str
    title: str


class RunFinished(TypedDict):
    run_id: str
    status: Literal["completed", "failed", "cancelled"]
    duration_s: float
    watched: bool
    """Whether some client was attending the session when the run ended."""
    origin: str
    operator_facing: bool
    telegram: bool
    """Whether the answer was delivered to a Telegram topic."""
    title: str
    summary: NotRequired[str]
    error: NotRequired[str]
    translating: NotRequired[bool]
    """The answer is being translated into the operator's language; ``answer.translated`` follows."""
    controlling: NotRequired[list[str]]
    """What the session controlled as the run ended (``chrome``, ``computer``). Taken before the end
    closes the run's tabs in the operator's Chrome, so the notification of this end still goes where
    the run was working, though the control is gone by the time it is posted."""


class AnswerTranslated(RunFinished):
    """A finished run's answer went through the translator (or could not): the finished-run payload again,
    its ``summary`` now in the operator's language. ``run.finished`` of such a run said ``translating``
    and left the summary out, so whoever announces answers waits for this one instead."""

    translation: Literal["done", "failed", "none"]


class SessionStatus(TypedDict):
    status: Literal["idle", "running", "waiting", "compacting", "failed"]
    run_id: NotRequired[str]


class SessionUnreadResult(TypedDict):
    unread: bool
    run_id: NotRequired[str]


class SessionControlling(TypedDict):
    """What the session controls right now changed (``chrome``, ``computer``, ``remote``; empty when
    nothing): the sidebar moves it into or out of the Browser, Computer and Remote tabs without waiting
    for the next poll.
    Its kind, what it was made for, never changes (:mod:`daedalus.host.control_marks`)."""

    controlling: list[str]


class SessionBypass(TypedDict):
    """The operator switched the session's "Bypass all checks" on or off (``SessionManager.set_bypass``).
    Kept with the other events, so when the checks were lifted, and from where, stays on the record."""

    on: bool
    via: str


class SessionGoal(TypedDict):
    """The session's goal changed: set, paused, resumed, reached, out of reach, stopped at a cap or
    cleared (:mod:`daedalus.extensions.session_goal`). The app reads the goal again on it; ``status``
    is ``cleared`` when there is none left."""

    status: str
    via: str


class SessionCreated(TypedDict):
    """A session exists. Without it a chat the agent, a subagent, an import or a fork made, or one
    made without a first message, reached the open lists only at their next minute's poll."""

    title: str
    parent: NotRequired[str]
    """The session a subagent works for, so that session's Jobs list hears of its new child."""


class SessionDeleted(TypedDict):
    title: str


class SessionJobs(TypedDict):
    """A background job of the session started, ended, was stopped or was flagged as stuck. The job's
    end is only seen by the watcher's round, so the Jobs list hears it from here rather than by asking."""

    job_id: str
    change: Literal["started", "ended", "stopped", "flagged"]
    running: int


class SessionChanges(TypedDict):
    """The operator reverted or committed files of the session's working tree from its Changes tab, so
    the open lists of those files read them again. ``commit`` is the new commit's hash."""

    change: Literal["reverted", "committed"]
    files: int
    commit: NotRequired[str]


class AskOption(TypedDict):
    label: str
    description: str


class AskQuestion(TypedDict):
    question: str
    options: list[AskOption]
    multi: bool
    custom: bool


class AskPending(TypedDict):
    request_id: str
    request_ref: str
    """``<kind>:<scope>:<id>``, e.g. ``ask:<session>:<tool call id>``; the prefix selects the resolver."""
    run_id: str
    title: str
    questions: list[AskQuestion]
    operator_facing: bool
    telegram: bool


class AskRouted(TypedDict):
    """A request handed to someone else to answer (the orchestrator escalating to the operator)."""

    request_id: str
    request_ref: str
    routed_to: str


class AskAnswered(TypedDict):
    request_id: str
    request_ref: str
    via: str
    """app · telegram · notification · push · timeout · cli · orchestrator"""


class AskBatch(TypedDict):
    batch_id: str
    ask_ids: list[str]
    """The requests of one project the operator answered together, each already resolved and each
    announced by its own ``ask.answered`` / ``permission.resolved``. This event is what wakes the
    project's orchestrator, once for the whole batch instead of once per answer."""
    by: str
    via: str


class PermissionPending(TypedDict):
    request_id: str
    request_ref: str
    kind: str
    """policy · harness · handoff (the operator's rules keep the action for the operator to do) · …
    A front that does not know a kind draws it as a plain question."""
    title: str
    tool: str
    text: str
    risk: Literal["routine", "elevated"]
    quick: bool
    """Whether it may be answered from a notification without opening the app."""
    telegram: bool
    expires_at: NotRequired[str]
    routed_to: NotRequired[str]
    """``operator`` for a request only the operator may answer, whatever a team's routing says."""
    blocked: NotRequired[dict[str, str]]
    """A call the auto-review blocked, held for the operator's "Allow anyway": the reviewer's
    ``reason``, the ``category`` and its ``level``."""


class ApprovalsChanged(TypedDict):
    """A request opened or closed in a helper under the event's session: the conversation the operator
    looks at reads its list of waiting requests again. The helper's own ``permission.*`` and
    ``browser.*`` events name the helper, which no screen of the operator's follows."""

    owner_session_id: str
    """The helper whose request it is, where its answer goes."""
    request_id: str
    change: Literal["pending", "resolved"]


class PermissionResolved(TypedDict):
    request_id: str
    request_ref: str
    decision: Literal["allow", "deny", "expired", "done"]
    """``done``: a handoff the operator did themselves (or put aside)."""
    via: str
    by: NotRequired[str]
    scope: NotRequired[str]
    """``project`` when the answer was "allow similar calls in this project", which outlives the chat."""
    rule_id: NotRequired[str]
    """The project's standing approval the answer created."""


class TerminalCreated(TypedDict):
    env: str
    owner_kind: str
    """session · staff · project · free"""
    owner_id: str | None
    title: str
    cwd: str
    profile: str
    """``shell`` or ``harness:<name>``"""
    sandbox: bool


class TerminalExited(TypedDict):
    exit_code: int | None
    signal: NotRequired[str]
    lost: NotRequired[bool]
    """The terminal's daemon went away with it, so there is no exit status to report."""


class TerminalTitle(TypedDict):
    title: str


class TerminalCwd(TypedDict):
    cwd: str


class TerminalCommand(TypedDict):
    exit_code: int | None
    command: NotRequired[str]
    duration_ms: NotRequired[int]
    mark_seq: NotRequired[int]


class TerminalBell(TypedDict):
    pass


class TerminalNotify(TypedDict):
    title: str
    body: str


class TerminalProgress(TypedDict):
    state: str
    percent: NotRequired[int]


class ImportProgress(TypedDict):
    """How far a session import from another program got: its stage and counts, and, once it is
    done, the session it made or why it failed. The same shape ``GET /api/imports/{job_id}`` answers."""

    job_id: str
    state: str
    stage: str
    harness: NotRequired[str]
    id: NotRequired[str]
    stages: NotRequired[list[str]]
    counts: NotRequired[dict[str, int]]
    session_id: NotRequired[str | None]
    error: NotRequired[dict[str, Any] | None]
    started_at: NotRequired[str]
    finished_at: NotRequired[str | None]


class BrowserOpened(TypedDict):
    """An agent's browser group opened (or came back after its browser had closed): the app's cue to
    offer the Browser tab and the corner preview for its owner."""

    group_id: str
    env: str
    profile: str
    owner_kind: str
    """session · staff"""
    owner_id: str
    url: str
    fresh: bool
    """A throwaway context whose cookies go with it."""


class BrowserLoginAsk(TypedDict):
    """A request for the operator's private sign-in, as the event carries it: never a value."""

    id: str
    site: str
    saved: bool
    """A sign-in is saved for the site, and the form offers it."""


class BrowserNeedsYou(TypedDict):
    """The agent handed the browser to the operator, or the page asked for what only a person gives: a
    password, a one-time code, a CAPTCHA, an HTTP sign-in."""

    group_id: str
    reason: str
    """login · captcha · two_factor · payment · confirm · other · field_forbidden · basic_auth"""
    what: str
    url: str
    title: str
    """Who asks, as a person reads it: the session's title or the staff member's name."""
    by: NotRequired[str]
    """``agent`` (a handoff) or ``daemon`` (a secret field, a CAPTCHA, an HTTP sign-in)."""
    login: NotRequired[BrowserLoginAsk]
    """The agent asked for the private sign-in (``BrowserLogin``): the app draws its form."""


class BrowserReturned(TypedDict):
    """The operator gave the browser back; the owner is woken with where it now is."""

    group_id: str
    url: str
    title: str
    tabs: int
    by: str
    note: NotRequired[str]


class BrowserControl(TypedDict):
    """Who holds a browser's controls now: ``agent``, ``human`` or ``paused``. Ephemeral: the app's
    lists re-read on it, and the listing is the truth."""

    group_id: str
    owner: str
    reason: str


class BrowserActivity(TypedDict):
    """The agent acted on its browser: the app's pulsing dot and its corner preview. Ephemeral."""

    group_id: str
    kind: str
    element: str
    at: str


class BrowserWorkflow(TypedDict):
    """A recording of the operator's steps started, stopped, was drafted or discarded: the app reads
    the group's recordings again. Ephemeral."""

    group_id: str
    id: str
    state: str


class BrowserUser(TypedDict):
    """One of the operator's Chromes and the ``user`` daemon: ``connected``, ``lost``, or ``check`` (the
    operator pressed "Check connection" in the extension's popup, which the app shows as a toast).
    Ephemeral: the status the card reads is the truth."""

    kind: str
    profile_name: str
    chrome: NotRequired[str]
    reason: NotRequired[str]


class BrowserClosed(TypedDict):
    group_id: str
    reason: str
    """closed · idle · crashed · memory · shutdown · lost · owner_gone"""
    by: str


class DevicePairing(TypedDict):
    """A terminal asked to pair, or its request was decided or ran out (``daedalus.remote.devices``).
    The app shows the approval card on ``pending`` and takes it down on anything else."""

    id: str
    user_code: str
    name: str
    hostname: str
    os: str
    address: str
    expires_at: str
    state: Literal["pending", "approved", "denied", "delivered", "expired"]


class DeviceChanged(TypedDict):
    """The list of paired terminals changed: a device was paired, renamed or revoked."""

    device_id: str
    change: Literal["paired", "renamed", "revoked"]


class DeviceConnection(TypedDict):
    """A paired terminal's relay came up or went down; ``disconnected_at`` is when it went down (None
    when it came up), so a window that did not watch the drop can tell reconnecting from offline."""

    device_id: str
    connected: bool
    disconnected_at: str | None


class RemoteGuard(TypedDict):
    """The local guard a terminal reports for a session it shows (``ask``, ``auto``, ``plan``)."""

    device_id: str
    guard: Literal["ask", "auto", "plan"]


class RemoteWaiting(TypedDict):
    """A remote session's turn started or stopped waiting for its device to come back: its tool calls
    are held until the device reconnects (``docs/architecture/remote-hands.md``)."""

    waiting: bool
    device_id: str
    since: NotRequired[str]
    calls: NotRequired[list[dict[str, Any]]]


class StaffStatus(TypedDict):
    status: Literal["starting", "working", "turn_done_unseen", "idle", "question", "permission", "error", "exited", "no_signal"]
    previous: str | None
    waiting_for: NotRequired[str]
    detail: NotRequired[str]
    actor: NotRequired[str]
    actor_id: NotRequired[str]


class FileRef(TypedDict):
    """A kept file an event hands on (``daedalus.stores.files``): its handle is ``att:<id>``."""

    id: str
    name: str
    mime: str
    size: int


class StaffReport(TypedDict):
    kind: Literal["checkpoint", "needs_input", "stuck", "done", "turn_done"]
    """``turn_done`` is only ever implicit: a command-line member's turn that ended with no report."""
    text: str
    refs: NotRequired[list[str]]
    actor: NotRequired[str]
    call_id: NotRequired[str]
    """The command-line member's call it came from; a replay of the same call is not reported again."""
    implicit: NotRequired[bool]
    """Made by the host from the turn's last message because the member did not report; ``needs_input``
    when that message ends by asking something."""
    refused: NotRequired[str]
    """On an implicit report: why the host refused the report the member did make in that turn, whose
    note then leads the text."""
    files: NotRequired[list[FileRef]]
    """The artifacts the host took in from the member's folder, kept as the project's files."""
    acknowledged: NotRequired[list[str]]
    """The task's requirements (``R2`` …) the member confirmed it took into its plan."""
    evidence: NotRequired[list[dict[str, str]]]
    """A done report's word on each check it names: ``{item, how, result}``, ``item`` a check or a requirement."""
    unproven: NotRequired[list[str]]
    """The checks and requirements a done report gave no evidence for."""
    operator_steps: NotRequired[dict[str, Any]]
    """Steps the member wrote for the operator (``operator_steps.OperatorSteps.view``) and the file they are kept in."""


class StaffChannel(TypedDict):
    """Whether a command-line member's team tools are connected: its CLI started ``ptyd team-mcp``
    and read the tools. ``missing`` after the wait means its reports and questions cannot arrive,
    though hooks, the screen and messages still work."""

    team_tools: Literal["connected", "missing"]
    detail: NotRequired[str]


class StaffMessage(TypedDict):
    message_id: str
    state: str
    origin: NotRequired[str]
    error: NotRequired[str]
    actor: NotRequired[str]


# ``from`` is a keyword, so these are spelled in the functional form.
AgentMessageEvent = TypedDict(
    "AgentMessageEvent",
    {
        "message_id": str,
        "kind": str,
        "state": str,
        "from": str,
        "to": str,
        "hop": int,
        "text": str,
        "wait": NotRequired[bool],
        "parent_id": NotRequired[str],
        "detail": NotRequired[str],
        "from_staff_id": NotRequired[str],
        "to_staff_id": NotRequired[str],
    },
)
"""One agent of a project messaging another (SendToAgent): sent, refused, failed, or a reply."""

TaskChange = TypedDict(
    "TaskChange",
    {
        "task_id": str,
        "title": str,
        "from": NotRequired[str],
        "to": NotRequired[str],
        "assignee_staff_id": NotRequired[str],
        "assignee_operator": NotRequired[bool],
        "due_at": NotRequired[str],
        "actor": NotRequired[str],
        "actor_id": NotRequired[str],
        "result_id": NotRequired[str],
        "verdict_id": NotRequired[str],
        "contract_revision": NotRequired[int],
        "attempt_id": NotRequired[str | None],
        "receipt_id": NotRequired[str],
        "error": NotRequired[str],
        "head_sha": NotRequired[str],
        "check_name": NotRequired[str],
        "failed_checks": NotRequired[list[str]],
        "run_id": NotRequired[str],
        "run_attempt": NotRequired[int],
        "link": NotRequired[str],
        "ci_key": NotRequired[str],
    },
)

class AskUpdated(TypedDict):
    """An open question of the orchestrator's reworded in place: the app redraws the same card."""

    request_id: str
    short_id: str
    routed_to: NotRequired[str]


class AskSide(TypedDict):
    """A session's side questions changed: one was left, answered, taken back by the agent or put
    aside by the operator. Its own event rather than ``ask.pending`` / ``ask.answered``, which wake
    orchestrators and notify the operator; a side question does neither, it only redraws the list."""

    change: Literal["opened", "answered", "withdrawn", "dismissed"]
    ask_ids: list[str]
    reason: NotRequired[str]
    """The agent's few words when it took a question back ("found it in the README")."""


class OpenResults(TypedDict):
    """The team's results no decision of the orchestrator has followed: said to it once, when a turn
    of its ended with them still open (see :mod:`daedalus.extensions.orchestrator_loops`)."""

    loops: list[int]
    lines: list[str]


class ExplorationNews(TypedDict):
    """An exploration's attempts are done, or its deadline or budget stopped them: the one event its
    orchestrator is woken by, with the attempts side by side (see :mod:`daedalus.extensions.explorations`)."""

    exploration_id: str
    task_id: str
    state: str
    reason: str
    lines: list[str]


BusGap = TypedDict("BusGap", {"from": int, "to": int})


class ScheduleFired(TypedDict):
    schedule_id: str
    name: str
    kind: str
    note: NotRequired[str]
    """A wake-up's note: what its orchestrator is to look at."""
    set_by: NotRequired[str]
    """A wake-up's author: ``orchestrator`` or ``operator``."""


class WatchFired(TypedDict):
    watch_id: str
    delivery_id: NotRequired[str]
    fire_count: NotRequired[int]
    pattern: NotRequired[dict[str, Any]]
    actor: NotRequired[str]
    action: NotRequired[str]
    """``wake`` · ``tell`` · ``notify``: only a ``wake`` is for the orchestrator's queue."""
    note: NotRequired[str]
    detail: NotRequired[str]
    """What happened, in one line: "Max finished a turn", "CI failure in shop/web on main"."""
    error: NotRequired[str]


class WebhookReceived(TypedDict):
    provider: str
    event: str
    delivery_id: NotRequired[str]
    summary: NotRequired[str]
    repo: NotRequired[str]
    action: NotRequired[str]
    conclusion: NotRequired[str]
    """A pull request's outcome (``opened``, ``merged`` …) or a CI run's (``success``, ``failure`` …)."""
    branch: NotRequired[str]
    title: NotRequired[str]
    repository_id: NotRequired[str]
    head_sha: NotRequired[str]
    run_id: NotRequired[str]
    check_name: NotRequired[str]


class ProjectChanged(TypedDict):
    change: NotRequired[str]
    actor: NotRequired[str]
    receipt_id: NotRequired[str]


class DispatchCreated(TypedDict):
    dispatch_id: str
    seq: int
    title: str
    text: str
    kind: str
    """``work``, or ``setup``: the survey that writes a new project's brief."""
    from_session: NotRequired[str]
    files: NotRequired[list[FileRef]]
    """Files the main orchestrator handed over with it, now the project's."""


class DispatchMessage(TypedDict):
    dispatch_id: str
    author: str
    """``dispatcher`` (a follow-up for the project) · ``orchestrator`` (a progress report) · ``operator`` · ``system``."""
    kind: str
    text: str
    files: NotRequired[list[FileRef]]


class DispatchUpdated(TypedDict):
    dispatch_id: str
    status: str
    change: NotRequired[str]


class DispatchClosed(TypedDict):
    dispatch_id: str
    status: str
    """``done`` · ``blocked`` · ``cancelled``."""
    result: str
    by: NotRequired[str]
    files: NotRequired[list[FileRef]]


class DispatchStalled(TypedDict):
    dispatch_id: str
    minutes: int


class NotifyDeliver(TypedDict):
    push: bool
    desktop: bool
    telegram: bool


class NotifySummary(TypedDict):
    unseen: int
    needs_you: int


class Notify(TypedDict):
    notification: dict[str, Any]
    toast: bool
    deliver: NotifyDeliver
    merged: bool
    summary: NotifySummary


class NotifySeen(TypedDict):
    ids: list[int] | Literal["all"]
    summary: NotifySummary


class NotifyUnseen(TypedDict):
    ids: list[int]
    summary: NotifySummary


class NotifyResolved(TypedDict):
    id: int
    request_ref: str
    resolution: str
    via: str
    summary: NotifySummary


class Presence(TypedDict):
    client: str
    visible: bool
    focused: bool
    sessions: list[str]
    terminals: list[str]
    projects: list[str]
    attended: bool
    """Whether this window is visible and focused, so what it lists is being looked at."""
    newly_attended: NotRequired[dict[str, list[str]]]
    """``sessions`` / ``terminals`` / ``projects`` that no window attended before this change and
    one does now, across every window: what a subscriber acts on when the operator opens something."""


class HarnessUpdated(TypedDict):
    env: str
    harness: str
    version: str
    previous: NotRequired[str]
    error: NotRequired[str]


class HarnessCheck(TypedDict):
    env: str
    harness: str
    ok: bool
    error: NotRequired[str]


class HarnessModels(TypedDict):
    env: str
    harness: str
    models: list[str] | None
    """The models now offered; None when every one is."""


class PagesChanged(TypedDict):
    slug: str
    change: Literal["created", "updated", "draft", "published", "rolled_back", "removed"]
    version: int | None
    """The live version after the change; None for a page with nothing published, or removed."""


class PagesEmit(TypedDict):
    slug: str
    event: str
    data: Any
    """Whatever the agent (or a script) pushed to the open page: the app hands it to the page's
    ``Daedalus.on(event)`` unchanged."""


class AtlasDropUpdated(TypedDict):
    drop_id: str
    status: str
    """``queued`` · ``processing`` · ``done`` · ``needs_clarification`` · ``failed``."""
    step: str
    created_nodes: list[str]
    """Slugs the drop made; a patched page is ``patched:<slug>``."""


class AtlasNodeChanged(TypedDict):
    slug: str
    action: str
    """``created`` · ``updated`` · ``deleted`` and the store's other verbs (merge, undo)."""
    version: int
    kind: str


class AtlasGraphChanged(TypedDict):
    edge_count: int
    cluster_count: int
    reason: str
    """``link:<relation>`` · ``unlink`` · ``clusters`` · ``merge``."""


class AtlasImportProgress(TypedDict):
    job_id: str
    status: str
    processed_count: int
    total_estimated: int
    last_message_id: int
    flood_wait_seconds: int | float
    flood_wait_until: NotRequired[str | None]
    chat_id: NotRequired[str]
    chat_title: NotRequired[str]
    stats: NotRequired[dict[str, Any]]
    error: NotRequired[str]


class AtlasLintReady(TypedDict):
    open_count: int
    conflicts: int
    orphans: int
    duplicates: int
    stale: int


class AtlasToday(TypedDict):
    changed: bool


class AtlasNudge(TypedDict):
    id: str
    status: str


class AtlasRun(TypedDict):
    """A background run of the wiki ended: its row in ``atlas_runs`` and how it ended."""

    id: str
    status: str


class AtlasTelegramLogin(TypedDict):
    """The Telegram login's state, exactly the ``Login`` shape the routes answer; never a secret."""

    state: str
    method: NotRequired[str | None]
    qr_svg: NotRequired[str]
    expires_at: NotRequired[str]
    phone_masked: NotRequired[str]
    code_via: NotRequired[str]
    password_hint: NotRequired[str]
    error: NotRequired[dict[str, Any] | None]
    updated_at: NotRequired[str]


class CalendarChanged(TypedDict):
    change: str
    """``created`` · ``updated`` · ``deleted`` · ``blocks`` · ``status`` · ``type`` · ``group`` · ``synced``."""
    event_id: NotRequired[str]
    event_ids: NotRequired[list[str]]
    group_id: NotRequired[str]
    type_id: NotRequired[str]


class GroupsChanged(TypedDict):
    change: str
    """``created`` · ``updated`` · ``order`` · ``deleted`` · ``placed`` · ``pins`` (the pinned block reordered)."""
    group_id: NotRequired[str]
    project_id: NotRequired[str]


class NotesChanged(TypedDict):
    scope: Literal["chat", "project"]
    scope_id: str
    change: str
    """``created`` · ``updated`` · ``meta`` · ``order`` · ``deleted`` · ``restored`` · ``moved`` · ``files``."""
    by: Literal["operator", "agent"]
    note_id: NotRequired[str]
    file_id: NotRequired[str]
    version: NotRequired[int]
    """The note's version after the change, so an open editor can tell its own save from another's."""


class CanvasChanged(TypedDict):
    canvas_id: str
    scope: Literal["chat", "project"]
    scope_id: str
    change: str
    """``created`` · ``updated`` · ``deleted`` · ``moved`` · ``shared``."""
    by: Literal["operator", "agent"]
    version: NotRequired[int]
    """The canvas's version after the change, so an open board can tell its own save from another's."""


class ArtifactChanged(TypedDict):
    id: str
    version: int
    """The live version after the change; 0 for an artifact with no files yet."""
    author: Literal["operator", "agent"]
    paths: list[str]
    """The files the write put or removed, at most the first 64; empty for a change of the artifact itself."""
    change: NotRequired[str]
    """``created`` · ``updated`` · ``renamed`` · ``deleted``."""
    scope: NotRequired[Literal["chat", "project"]]
    scope_id: NotRequired[str]


class ArtifactComments(TypedDict):
    id: str
    """The artifact whose threads changed."""
    thread_id: str
    change: str
    """``created`` · ``replied`` · ``resolved`` · ``reopened`` · ``deleted`` · ``sent`` (a message went to the agent)."""
    author: Literal["operator", "agent"]
    scope: NotRequired[Literal["chat", "project"]]
    scope_id: NotRequired[str]


@dataclass(frozen=True, slots=True)
class EventSpec:
    payload: type
    """The ``TypedDict`` the payload follows; its required keys are checked at publish."""
    persist: bool = True
    """Written to ``app_events`` and numbered. An ephemeral event is delivered live only."""
    stream: bool = True
    """Sent on ``/api/events`` by default. An in-process-only event is never sent to a client."""


REGISTRY: dict[str, EventSpec] = {
    "run.started": EventSpec(RunStarted),
    "run.finished": EventSpec(RunFinished),
    # In-process only: the fronts that announce answers (notifications, Telegram) wait for it. The app
    # learns of the translation from the session's own stream, which reads the changed row.
    "answer.translated": EventSpec(AnswerTranslated, persist=False, stream=False),
    "session.status": EventSpec(SessionStatus),
    "session.unread_result": EventSpec(SessionUnreadResult),
    "session.controlling": EventSpec(SessionControlling),
    "session.created": EventSpec(SessionCreated),
    "session.bypass": EventSpec(SessionBypass),
    "session.goal": EventSpec(SessionGoal),
    "session.deleted": EventSpec(SessionDeleted),
    "session.jobs": EventSpec(SessionJobs),
    "session.changes": EventSpec(SessionChanges),
    "ask.pending": EventSpec(AskPending),
    "ask.answered": EventSpec(AskAnswered),
    "ask.routed": EventSpec(AskRouted),
    "ask.batch": EventSpec(AskBatch),
    "ask.updated": EventSpec(AskUpdated),
    "ask.side": EventSpec(AskSide),
    "permission.pending": EventSpec(PermissionPending),
    "permission.resolved": EventSpec(PermissionResolved),
    # Not persisted: a screen that missed it reads the list on its next look, and a replay would only
    # make every screen read it again.
    "approvals.changed": EventSpec(ApprovalsChanged, persist=False),
    "terminal.created": EventSpec(TerminalCreated),
    "terminal.exited": EventSpec(TerminalExited),
    "terminal.title": EventSpec(TerminalTitle),
    "terminal.cwd": EventSpec(TerminalCwd),
    "terminal.command": EventSpec(TerminalCommand),
    "terminal.bell": EventSpec(TerminalBell),
    "terminal.notify": EventSpec(TerminalNotify),
    # Progress changes many times a second while a bar moves; only the latest value is worth anything.
    "terminal.progress": EventSpec(TerminalProgress, persist=False),
    "import.progress": EventSpec(ImportProgress, persist=False),
    "browser.opened": EventSpec(BrowserOpened),
    "browser.needs_you": EventSpec(BrowserNeedsYou),
    "browser.returned": EventSpec(BrowserReturned),
    "browser.closed": EventSpec(BrowserClosed),
    # Many a minute while an agent works, and worth nothing once read: delivered live, never stored.
    "browser.control": EventSpec(BrowserControl, persist=False),
    "browser.activity": EventSpec(BrowserActivity, persist=False),
    "browser.workflow": EventSpec(BrowserWorkflow, persist=False),
    "browser.user": EventSpec(BrowserUser, persist=False),
    "device.pairing": EventSpec(DevicePairing),
    "device.changed": EventSpec(DeviceChanged),
    "device.connection": EventSpec(DeviceConnection),
    "remote.guard": EventSpec(RemoteGuard),
    "remote.waiting": EventSpec(RemoteWaiting),
    "staff.status": EventSpec(StaffStatus),
    "staff.report": EventSpec(StaffReport),
    "staff.message": EventSpec(StaffMessage),
    "staff.channel": EventSpec(StaffChannel),
    "agent.message": EventSpec(AgentMessageEvent),
    "task.created": EventSpec(TaskChange),
    "task.changed": EventSpec(TaskChange),
    "task.moved": EventSpec(TaskChange),
    "task.assigned": EventSpec(TaskChange),
    "task.accepted": EventSpec(TaskChange),
    "task.merge_failed": EventSpec(TaskChange),
    "task.ci_failed": EventSpec(TaskChange),
    "task.launch_waiting": EventSpec(TaskChange),
    "orchestrator.open_results": EventSpec(OpenResults),
    "orchestrator.exploration": EventSpec(ExplorationNews),
    "schedule.fired": EventSpec(ScheduleFired),
    "watch.fired": EventSpec(WatchFired),
    "webhook.received": EventSpec(WebhookReceived),
    "project.changed": EventSpec(ProjectChanged),
    "dispatch.created": EventSpec(DispatchCreated),
    "dispatch.message": EventSpec(DispatchMessage),
    "dispatch.updated": EventSpec(DispatchUpdated),
    "dispatch.closed": EventSpec(DispatchClosed),
    "dispatch.stalled": EventSpec(DispatchStalled),
    "notify": EventSpec(Notify),
    "notify.seen": EventSpec(NotifySeen),
    "notify.unseen": EventSpec(NotifyUnseen),
    "notify.resolved": EventSpec(NotifyResolved),
    # What each window shows is the host's business alone: it decides whether to notify, and a
    # client has no use for another client's focus.
    "presence": EventSpec(Presence, persist=False, stream=False),
    "harness.updated": EventSpec(HarnessUpdated),
    "harness.check": EventSpec(HarnessCheck),
    "harness.models": EventSpec(HarnessModels),
    "pages.changed": EventSpec(PagesChanged),
    # Live only: a page opened later reads lasting state from its storage, and a replay after a
    # reconnect would hand an open page an instruction ("reload the model") that is long stale.
    "pages.emit": EventSpec(PagesEmit, persist=False),
    # Live only: it tells an open calendar to read again, and a calendar opened later reads anyway.
    "calendar.changed": EventSpec(CalendarChanged, persist=False),
    # Live only: it tells every open sidebar to read the listing again, which carries the groups, and a
    # sidebar opened or reconnected later reads it anyway.
    "groups.changed": EventSpec(GroupsChanged, persist=False),
    # Live only: an open panel reads its notes again, and one opened or reconnected later reads anyway.
    # Stored, an editor's autosave would write a row about every second of typing.
    "notes.changed": EventSpec(NotesChanged, persist=False),
    # Live only, for the same reason: an open board reads the canvas again, one opened later reads anyway.
    "canvas.changed": EventSpec(CanvasChanged, persist=False),
    # Live only, for the same reason: an open view reads the artifact again, one opened later reads anyway.
    "artifact.changed": EventSpec(ArtifactChanged, persist=False),
    "artifact.comments": EventSpec(ArtifactComments, persist=False),
    # Live only: the page re-reads the drop it names, and a drop moves through half a dozen steps, so a
    # Telegram import of thousands of messages would write tens of thousands of rows nobody replays.
    "atlas.drop.updated": EventSpec(AtlasDropUpdated, persist=False),
    "atlas.node.changed": EventSpec(AtlasNodeChanged),
    "atlas.graph.changed": EventSpec(AtlasGraphChanged),
    # Live only: progress is a ticker, not history; the job row is the record.
    "atlas.import.progress": EventSpec(AtlasImportProgress, persist=False),
    "atlas.lint.ready": EventSpec(AtlasLintReady),
    # Live only: Today reads itself again on either; the nudge rows and the brief are the record.
    "atlas.today": EventSpec(AtlasToday, persist=False),
    "atlas.nudge": EventSpec(AtlasNudge, persist=False),
    # Live only: the run's row is the record, and the page reads it again on this.
    "atlas.run": EventSpec(AtlasRun, persist=False),
    # Live only: a login under way lives in memory and a restart forgets it.
    "atlas.telegram.login": EventSpec(AtlasTelegramLogin, persist=False),
}

GAP = "bus.gap"
"""The synthetic item a subscription yields when its cursor is older than what retention kept.
It is never published and never stored; its payload is :class:`BusGap`."""

_HELD = "SELECT event_seq FROM staff_report_records"
"""The events retention keeps past its window: each is the announcement an immutable report record
points at."""

MAX_PAYLOAD_BYTES = 64 * 1024
"""Events are lifecycle-sized. A payload past this is a producer shipping content through the bus
(a transcript, a screen) that belongs in its own store, and every subscriber and every client
connection would carry it."""


class UnknownEventType(ValueError):
    """The type is not in :data:`REGISTRY`."""


class EventPayloadError(ValueError):
    """The payload misses a required key, is not a JSON object, or is too large."""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


@dataclass(frozen=True, slots=True)
class AppEvent:
    seq: int
    """0 for an ephemeral event."""
    at: str
    """ISO-8601 in UTC."""
    type: str
    payload: Mapping[str, Any]
    project_id: str | None = None
    session_id: str | None = None
    staff_id: str | None = None
    terminal_id: str | None = None

    def wire(self) -> dict[str, Any]:
        """The JSON object the stream and a replay hand out."""
        return {
            "seq": self.seq,
            "at": self.at,
            "type": self.type,
            "project_id": self.project_id,
            "session_id": self.session_id,
            "staff_id": self.staff_id,
            "terminal_id": self.terminal_id,
            "payload": dict(self.payload),
        }


ID_COLUMNS = ("project_id", "session_id", "staff_id", "terminal_id")


@dataclass(frozen=True, slots=True)
class EventFilter:
    types: tuple[str, ...] = ()
    """Exact names, or prefixes ending in ``.`` (``"terminal."``); empty means every type."""
    project_id: str | None = None
    session_id: str | None = None
    staff_id: str | None = None
    terminal_id: str | None = None

    def matches(self, event: AppEvent) -> bool:
        if self.types and not any(event.type.startswith(t) if t.endswith(".") else event.type == t for t in self.types):
            return False
        return all(getattr(self, column) is None or getattr(self, column) == getattr(event, column) for column in ID_COLUMNS)

    def sql(self) -> tuple[str, list[Any]]:
        """The same test as :meth:`matches`, as a WHERE fragment and its parameters.

        A prefix is compared with ``substr`` rather than ``LIKE``: an underscore in a type name
        (``unread_result``) is a ``LIKE`` wildcard, and escaping it everywhere is a trap.
        """
        clauses: list[str] = []
        params: list[Any] = []
        if self.types:
            parts: list[str] = []
            for name in self.types:
                if name.endswith("."):
                    parts.append("substr(type, 1, ?) = ?")
                    params.extend((len(name), name))
                else:
                    parts.append("type = ?")
                    params.append(name)
            clauses.append("(" + " OR ".join(parts) + ")")
        for column in ID_COLUMNS:
            value = getattr(self, column)
            if value is not None:
                clauses.append(f"{column} = ?")
                params.append(value)
        return (" AND ".join(clauses) or "1"), params


def _row_event(row: Any) -> AppEvent:
    return AppEvent(
        seq=int(row["seq"]),
        at=str(row["at"]),
        type=str(row["type"]),
        payload=json.loads(row["payload_json"]),
        project_id=row["project_id"],
        session_id=row["session_id"],
        staff_id=row["staff_id"],
        terminal_id=row["terminal_id"],
    )


CATCH_UP_PAGE = 500
"""Rows a lagging subscription reads from the table per query while it catches up."""


class Subscription:
    """An async iterator of :class:`AppEvent` for one subscriber; also an async context manager.

    Registered with the bus the moment it is created, so nothing published between ``subscribe()``
    and the first ``anext`` is missed. ``last_seq`` is the cursor to persist to resume after a
    restart; ``lagging`` says it is reading from the table instead of the live feed; ``dropped``
    counts the ephemeral events it lost while it was.
    """

    def __init__(self, bus: "EventBus", flt: EventFilter, *, after: int | None, name: str, queue_size: int) -> None:
        self.bus = bus
        self.filter = flt
        self.name = name
        self.queue_size = max(1, queue_size)
        self.last_seq = bus.head if after is None else max(0, after)
        # A cursor is served exactly like a subscriber that fell behind: from the table until it
        # has caught up, then from the live feed. One path, so the seam is tested once.
        self.lagging = after is not None
        self.dropped = 0
        self.closed = False
        self._buffer: deque[AppEvent] = deque()
        self._pending: deque[AppEvent] = deque()
        self._wake = asyncio.Event()

    def _offer(self, event: AppEvent) -> None:
        """Called by the bus under its ordering lock. Never blocks and never raises."""
        if self.closed or not self.filter.matches(event):
            return
        if self.lagging:
            # A persisted event will be read from the table; an ephemeral one is lost.
            if not event.seq:
                self.dropped += 1
            return
        if len(self._buffer) >= self.queue_size:
            if event.seq:
                self.lagging = True
                logger.warning("event subscriber %s fell %d events behind; it reads the rest from the table", self.name, len(self._buffer))
            else:
                self.dropped += 1
            self._wake.set()
            return
        self._buffer.append(event)
        self._wake.set()

    def __aiter__(self) -> "Subscription":
        return self

    async def __anext__(self) -> AppEvent:
        while True:
            if self.closed:
                raise StopAsyncIteration
            if self._pending:
                event = self._pending.popleft()
                if event.type != GAP:
                    self.last_seq = event.seq
                return event
            if self._buffer:
                event = self._buffer.popleft()
                if event.seq:
                    if event.seq <= self.last_seq:
                        continue
                    self.last_seq = event.seq
                return event
            if self.lagging:
                await self._catch_up()
                continue
            self._wake.clear()
            await self._wake.wait()

    async def _catch_up(self) -> None:
        """Read the next page of what was missed; rejoin the live feed once the table has no more.

        The last read happens under the bus's ordering lock, so no event can be published between
        "the table has nothing past my cursor" and "deliver me the live ones": no gap and no
        duplicate at the seam. Earlier pages are read without it so a long catch-up never holds
        publishers back.
        """
        oldest = self.bus.oldest
        if self.last_seq < oldest - 1:
            self._pending.append(AppEvent(seq=0, at=_now(), type=GAP, payload={"from": self.last_seq, "to": oldest - 1}))
            self.last_seq = oldest - 1
            return
        page = await self.bus.replay(self.last_seq, self.filter, limit=CATCH_UP_PAGE)
        if len(page) == CATCH_UP_PAGE:
            self._pending.extend(page)
            return
        async with self.bus._order:
            if self.closed:
                return
            page = await self.bus.replay(self.last_seq, self.filter, limit=CATCH_UP_PAGE)
            self._pending.extend(page)
            if len(page) < CATCH_UP_PAGE:
                self.lagging = False
                if not page:
                    # Nothing past the cursor matched. Moving it to the head (safe only here, under
                    # the lock, with the buffer empty) keeps a later catch-up from scanning the
                    # same stretch again and a later prune from mistaking it for a gap.
                    self.last_seq = max(self.last_seq, self.bus.head)

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.bus._subscriptions.discard(self)
        self._buffer.clear()
        self._pending.clear()
        self._wake.set()

    async def __aenter__(self) -> "Subscription":
        return self

    async def __aexit__(self, *_: object) -> None:
        self.close()


Handler = Callable[[AppEvent], Awaitable[None]]


@dataclass(slots=True)
class _Outgoing:
    type: str
    payload: Mapping[str, Any]
    ids: dict[str, str | None] = field(default_factory=dict)


class EventBus:
    """The bus. Built by the session manager; ``start`` before the first publish, ``close`` last."""

    def __init__(self, db: Database, *, redactor: redact.Redactor | None = None, queue_size: int = 1024, replay_max: int = 5000) -> None:
        self.db = db
        self.redactor = redactor or redact.shared()
        self.queue_size = queue_size
        """Live events one subscriber may have unread before it falls back to reading the table."""
        self.replay_max = replay_max
        """Events a reconnecting client may be behind and still be caught up, rather than told to resync."""
        self._order = asyncio.Lock()
        self._subscriptions: set[Subscription] = set()
        self._handlers: set[asyncio.Task[None]] = set()
        self._outbox: asyncio.Queue[_Outgoing | None] = asyncio.Queue()
        self._outbox_task: asyncio.Task[None] | None = None
        self._head = 0
        self._oldest = 1
        self.closed = False

    @property
    def head(self) -> int:
        """The newest ``seq`` handed out (0 before the first persisted event)."""
        return self._head

    @property
    def oldest(self) -> int:
        """The oldest ``seq`` still stored; ``head + 1`` when retention has emptied the table."""
        return self._oldest

    async def start(self) -> None:
        await self._read_bounds()
        if self._outbox_task is None:
            self._outbox_task = asyncio.create_task(self._drain_outbox(), name="event-outbox")

    async def _read_bounds(self) -> None:
        # The table may be empty after a prune while the sequence has moved on: the head is what
        # AUTOINCREMENT remembers, not what happens to be left.
        row = await self.db.fetchone("SELECT seq FROM sqlite_sequence WHERE name = 'app_events'")
        self._head = int(row["seq"]) if row else 0
        # Measured over the events retention may take: one a report still holds is an island below
        # the run of history a replay can trust, and counting it would hide the gap above it.
        row = await self.db.fetchone(f"SELECT min(seq) AS oldest FROM app_events WHERE seq NOT IN ({_HELD})")
        self._oldest = int(row["oldest"]) if row and row["oldest"] is not None else self._head + 1

    @asynccontextmanager
    async def transaction_guard(self) -> AsyncIterator[None]:
        """Hold event sequence ordering across a caller-owned domain transaction and its announcement."""
        async with self._order:
            yield

    async def persist_in(self, conn: aiosqlite.Connection, event_type: str,
                         payload: Mapping[str, Any], *, project_id: str | None = None,
                         session_id: str | None = None, staff_id: str | None = None,
                         terminal_id: str | None = None) -> AppEvent:
        """Insert a durable event in the caller's transaction, with no subscriber side effect yet."""
        ids = {"project_id": project_id, "session_id": session_id,
               "staff_id": staff_id, "terminal_id": terminal_id}
        spec, cleaned, encoded = self._validated(event_type, payload, ids)
        if not spec.persist:
            raise EventPayloadError("a transactional event must be durable")
        at = _now()
        cursor = await conn.execute(
            "INSERT INTO app_events(at,type,project_id,session_id,staff_id,terminal_id,payload_json)"
            " VALUES (?,?,?,?,?,?,?)",
            (at, event_type, project_id, session_id, staff_id, terminal_id, encoded))
        seq = int(cursor.lastrowid or 0)
        await cursor.close()
        return AppEvent(seq=seq, at=at, type=event_type, payload=cleaned, **ids)

    def announce_committed(self, event: AppEvent) -> None:
        """Fan out an already committed event while its transaction guard still holds ordering."""
        if not self._order.locked():
            raise RuntimeError("an event transaction guard is required")
        self._head = max(self._head, event.seq)
        if self._oldest > event.seq:
            self._oldest = event.seq
        if not self.closed:
            for subscription in list(self._subscriptions):
                subscription._offer(event)

    # -- publishing ------------------------------------------------------------------------

    def _validated(self, event_type: str, payload: Mapping[str, Any], ids: Mapping[str, str | None]) -> tuple[EventSpec, dict[str, Any], str]:
        spec = REGISTRY.get(event_type)
        if spec is None:
            raise UnknownEventType(f"{event_type!r} is not a registered event type")
        if not isinstance(payload, Mapping):
            raise EventPayloadError(f"{event_type}: the payload must be a mapping, not {type(payload).__name__}")
        missing = sorted(spec.payload.__required_keys__ - payload.keys())  # type: ignore[attr-defined]
        if missing:
            raise EventPayloadError(f"{event_type}: missing {', '.join(missing)}")
        for column, value in ids.items():
            if value is not None and not isinstance(value, str):
                raise EventPayloadError(f"{event_type}: {column} must be a string, not {type(value).__name__}")
        cleaned = self.redactor.redact_any(dict(payload))
        try:
            text = json.dumps(cleaned, ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise EventPayloadError(f"{event_type}: {exc}") from exc
        if len(text.encode("utf-8")) > MAX_PAYLOAD_BYTES:
            raise EventPayloadError(f"{event_type}: the payload is {len(text)} characters; events carry references, not content")
        return spec, cleaned, text

    async def publish(
        self,
        event_type: str,
        payload: Mapping[str, Any],
        *,
        project_id: str | None = None,
        session_id: str | None = None,
        staff_id: str | None = None,
        terminal_id: str | None = None,
    ) -> AppEvent:
        """Store the event (unless its type is ephemeral), then hand it to every matching subscriber.

        Raises :class:`UnknownEventType` or :class:`EventPayloadError`; never raises because of a
        subscriber. After :meth:`close` the event is logged and dropped: a publisher must not fail
        because the host is on its way down, and nobody is left to receive it.
        """
        ids = {"project_id": project_id, "session_id": session_id, "staff_id": staff_id, "terminal_id": terminal_id}
        spec, cleaned, text = self._validated(event_type, payload, ids)
        at = _now()
        if self.closed:
            logger.info("event %s published after the bus closed; dropped", event_type)
            return AppEvent(seq=0, at=at, type=event_type, payload=cleaned, **ids)
        async with self._order:
            seq = 0
            if spec.persist:
                async with self.db.transaction() as conn:
                    cursor = await conn.execute(
                        "INSERT INTO app_events(at, type, project_id, session_id, staff_id, terminal_id, payload_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (at, event_type, project_id, session_id, staff_id, terminal_id, text),
                    )
                    seq = int(cursor.lastrowid or 0)
                    await cursor.close()
            event = AppEvent(seq=seq, at=at, type=event_type, payload=cleaned, **ids)
            # No await from here to the end of the fan-out: a subscription created meanwhile either
            # reads the old head and receives this event, or reads the new one and does not.
            if seq:
                self._head = seq
                if self._oldest > seq:
                    self._oldest = seq
            for subscription in list(self._subscriptions):
                subscription._offer(event)
        return event

    def publish_soon(
        self,
        event_type: str,
        payload: Mapping[str, Any],
        *,
        project_id: str | None = None,
        session_id: str | None = None,
        staff_id: str | None = None,
        terminal_id: str | None = None,
    ) -> None:
        """Publish from synchronous code (the policy gate): queued, published in call order.

        The type and payload are checked here, so a caller that gets them wrong hears about it at its
        own call site; a failure to store the event later is logged.
        """
        ids = {"project_id": project_id, "session_id": session_id, "staff_id": staff_id, "terminal_id": terminal_id}
        self._validated(event_type, payload, ids)
        if self.closed:
            logger.info("event %s published after the bus closed; dropped", event_type)
            return
        self._outbox.put_nowait(_Outgoing(event_type, payload, ids))
        if self._outbox_task is None:
            self._outbox_task = asyncio.create_task(self._drain_outbox(), name="event-outbox")

    async def _drain_outbox(self) -> None:
        while True:
            item = await self._outbox.get()
            if item is None:
                return
            try:
                await self.publish(item.type, item.payload, **item.ids)
            except Exception:  # noqa: BLE001 — one bad event must not stop the ones queued behind it
                logger.exception("publishing %s from the outbox failed", item.type)

    # -- subscribing -----------------------------------------------------------------------

    def subscribe(self, flt: EventFilter | None = None, *, after: int | None = None, name: str = "") -> Subscription:
        """``after=None`` is live from now; ``after=N`` replays every matching ``seq > N`` first."""
        subscription = Subscription(self, flt or EventFilter(), after=after, name=name or "anonymous", queue_size=self.queue_size)
        if self.closed:
            subscription.closed = True
            return subscription
        self._subscriptions.add(subscription)
        return subscription

    def on(self, flt: EventFilter | None, handler: Handler, *, name: str, after: int | None = None) -> asyncio.Task[None]:
        """Run ``handler`` for every matching event on a task of its own. A handler that raises is
        logged and the loop goes on; the task returns when the bus closes."""

        async def loop() -> None:
            async with self.subscribe(flt, after=after, name=name) as subscription:
                async for event in subscription:
                    try:
                        await handler(event)
                    except Exception:  # noqa: BLE001 — one failed event must not unsubscribe the handler
                        logger.exception("event handler %s failed on %s", name, event.type)

        task = asyncio.create_task(loop(), name=f"events:{name}")
        self._handlers.add(task)
        task.add_done_callback(self._handlers.discard)
        return task

    async def replay(self, after: int, flt: EventFilter | None = None, *, limit: int = 500) -> list[AppEvent]:
        """Stored events with ``seq > after`` that match, oldest first, at most ``limit``."""
        where, params = (flt or EventFilter()).sql()
        rows = await self.db.fetchall(
            f"SELECT * FROM app_events WHERE seq > ? AND {where} ORDER BY seq LIMIT ?",
            (after, *params, max(1, limit)),
        )
        return [_row_event(row) for row in rows]

    async def latest(self, flt: EventFilter | None = None, *, limit: int = 10) -> list[AppEvent]:
        """The newest stored events that match, at most ``limit``, oldest first among them."""
        where, params = (flt or EventFilter()).sql()
        rows = await self.db.fetchall(
            f"SELECT * FROM (SELECT * FROM app_events WHERE {where} ORDER BY seq DESC LIMIT ?) ORDER BY seq",
            (*params, max(1, limit)),
        )
        return [_row_event(row) for row in rows]

    async def count_after(self, after: int, flt: EventFilter | None = None, *, cap: int) -> int:
        """How many stored events match past ``after``, counting no further than ``cap``."""
        where, params = (flt or EventFilter()).sql()
        row = await self.db.fetchone(
            f"SELECT count(*) AS n FROM (SELECT 1 FROM app_events WHERE seq > ? AND {where} LIMIT ?)",
            (after, *params, cap),
        )
        return int(row["n"]) if row else 0

    # -- retention and lifetime ------------------------------------------------------------

    async def prune(self, *, keep_days: int, max_rows: int, now: datetime | None = None) -> int:
        """Drop events older than ``keep_days`` and then all but the newest ``max_rows``; returns how many."""
        cutoff = _stamp((now or datetime.now(UTC)) - timedelta(days=keep_days))
        before = await self.db.fetchone("SELECT count(*) AS n FROM app_events")
        # A member's report record is immutable and points at the event that announced it; deleting
        # that event failed the foreign key, and the whole hourly maintenance with it, from the day
        # the first report grew older than the retention window.
        await self.db.execute(f"DELETE FROM app_events WHERE at < ? AND seq NOT IN ({_HELD})", (cutoff,))
        await self.db.execute(
            "DELETE FROM app_events WHERE seq <= (SELECT seq FROM app_events ORDER BY seq DESC LIMIT 1 OFFSET ?)"
            f" AND seq NOT IN ({_HELD})",
            (max(0, max_rows),),
        )
        after = await self.db.fetchone("SELECT count(*) AS n FROM app_events")
        await self._read_bounds()
        return (int(before["n"]) if before else 0) - (int(after["n"]) if after else 0)

    async def close(self) -> None:
        """Publish what is still queued, then end every subscription and handler."""
        if self.closed:
            return
        if self._outbox_task is not None:
            self._outbox.put_nowait(None)
            with suppress(TimeoutError):
                async with asyncio.timeout(5):
                    await asyncio.gather(self._outbox_task, return_exceptions=True)
            if not self._outbox_task.done():
                self._outbox_task.cancel()
        self.closed = True
        for subscription in list(self._subscriptions):
            subscription.close()
        handlers = list(self._handlers)
        if handlers:
            # A handler in the middle of its own work gets a moment to finish it; one that does not
            # return is cancelled, because a shutdown that waits on a subscriber never ends.
            _done, stuck = await asyncio.wait(handlers, timeout=5)
            for task in stuck:
                task.cancel()
            if stuck:
                await asyncio.gather(*stuck, return_exceptions=True)


# -- the SSE stream ------------------------------------------------------------------------------

KEEPALIVE_SECONDS = 15.0


def _frame(event: str, data: Mapping[str, Any], *, event_id: int | None = None) -> str:
    head = f"id: {event_id}\n" if event_id else ""
    return f"{head}event: {event}\ndata: {json.dumps(data, ensure_ascii=False, separators=(',', ':'))}\n\n"


VISITOR_TYPES: frozenset[str] = frozenset({
    "run.started", "run.finished",
    "session.status", "session.unread_result", "session.controlling", "session.created", "session.bypass",
    "session.deleted", "session.jobs", "session.changes",
    "ask.pending", "ask.answered", "ask.routed", "ask.batch", "ask.updated", "ask.side",
    "permission.pending", "permission.resolved",
    "terminal.created", "terminal.exited", "terminal.title", "terminal.cwd", "terminal.command", "terminal.bell",
    "terminal.notify", "terminal.progress",
    "browser.opened", "browser.needs_you", "browser.returned", "browser.closed", "browser.control",
    "browser.activity", "browser.workflow", "browser.user",
    "notes.changed", "canvas.changed", "artifact.changed",
})
"""What a live link's visitor's stream may carry, already narrowed to the link's session: the conversation's
own run, questions, approvals, terminals, agent's browser, notes, canvases and artifacts. Everything else goes, whatever
session it names: the operator's notifications (they quote other chats and the operator's own business),
devices and remote terminals, staff, tasks, dispatches and projects (a project's work beyond the chat), the
CLI harnesses, schedules, watches and webhooks (their payloads are the operator's), pages, calendar, imports,
the wiki and agent-to-agent messages. A type added tomorrow is not on this list, so it is not sent until
somebody decides it may be."""


def visitor_keeps(terminals: str, container_terminals: set[str] | None = None) -> Callable[["AppEvent"], bool]:
    """Whether an event of the link's session reaches its visitor, under the link's ``terminals`` setting.

    ``none`` takes every terminal event away (their titles, commands and working folders name what runs in
    the terminals the link hides). ``container`` keeps only the events of the session's container terminals,
    by the rule the terminal listing uses: ``container_terminals`` holds the ids of those that existed when
    the stream opened, and a ``terminal.created`` of a container terminal adds its id as it arrives. Before,
    only ``none`` was narrowed, so the host terminals' commands and folders reached a visitor whose listing
    and sockets left those terminals out. A project's notes, canvases and artifacts are the project's, not the chat's."""
    known = container_terminals if container_terminals is not None else set()

    def keep(event: "AppEvent") -> bool:
        if event.type not in VISITOR_TYPES:
            return False
        if terminals == "none" and event.type.startswith("terminal."):
            return False
        if terminals == "container" and event.type.startswith("terminal."):
            if event.type == "terminal.created" and event.payload.get("env") == "container" and event.terminal_id:
                known.add(event.terminal_id)
            if event.terminal_id not in known:
                return False
        if event.type in ("notes.changed", "canvas.changed", "artifact.changed") and event.payload.get("scope") != "chat":
            return False
        return True

    return keep


def streamed_types() -> tuple[str, ...]:
    """What ``/api/events`` sends when the client names no types."""
    return tuple(name for name, spec in REGISTRY.items() if spec.stream)


async def event_stream(
    bus: EventBus,
    flt: EventFilter,
    *,
    after: int | None,
    is_disconnected: Callable[[], Awaitable[bool]],
    client: str = "",
    kind: str = "browser",
    on_open: Callable[[], Awaitable[None]] | None = None,
    on_close: Callable[[], Awaitable[None]] | None = None,
    keepalive: float = KEEPALIVE_SECONDS,
    keep: Callable[[AppEvent], bool] | None = None,
) -> AsyncIterator[str]:
    """The text of ``/api/events``: ``hello``, then the events, with a comment line as keepalive.

    With no cursor the stream is live from the head. With one it replays what matches past it and
    goes live without a seam. A cursor older than retention, ahead of the head, or further behind
    than ``bus.replay_max`` gets one ``resync`` frame and continues live from the head; the client
    re-reads its lists. A type whose spec says ``stream=False`` is never sent, whatever was asked, nor an
    event ``keep`` turns down (what a live link's visitor may not see: :func:`visitor_keeps`).

    It lives here and not beside the route so a test can drive it with a fake ``is_disconnected``:
    a test client never disconnects a stream it holds open.
    """
    resync: str | None = None
    if after is not None:
        if after > bus.head:
            resync = "cursor_ahead"
        elif after < bus.oldest - 1:
            resync = "expired"
        elif await bus.count_after(after, flt, cap=bus.replay_max + 1) > bus.replay_max:
            resync = "too_far"
    subscription = bus.subscribe(flt, after=None if resync else after, name=f"stream:{kind}:{client or 'anonymous'}")
    pending: asyncio.Future[AppEvent] | None = None
    opened = False
    try:
        hello_head = subscription.last_seq if after is None or resync else bus.head
        yield _frame("hello", {"head": hello_head, "oldest": bus.oldest, "server_time": _now(), "client": client})
        if resync:
            yield _frame("resync", {"reason": resync, "head": subscription.last_seq})
        if on_open is not None:
            await on_open()
        opened = True
        while True:
            if pending is None:
                pending = asyncio.ensure_future(anext(subscription))
            done, _ = await asyncio.wait({pending}, timeout=keepalive)
            if not done:
                if await is_disconnected():
                    return
                yield ": keepalive\n\n"
                continue
            try:
                event = pending.result()
            except StopAsyncIteration:
                return  # the bus closed: the host is stopping
            finally:
                pending = None
            if event.type == GAP:
                # Retention overtook the cursor between the check above and the replay.
                yield _frame("resync", {"reason": "expired", "head": bus.head})
                continue
            spec = REGISTRY.get(event.type)
            if spec is None or not spec.stream or (keep is not None and not keep(event)):
                continue
            yield _frame(event.type, event.wire(), event_id=event.seq or None)
            if await is_disconnected():
                return
    finally:
        if pending is not None and not pending.done():
            pending.cancel()
        subscription.close()
        # Only a stream that was opened is closed: a client gone before its first frame was read would
        # otherwise take away a presence connection it never added.
        if on_close is not None and opened:
            await on_close()


__all__ = [
    "GAP",
    "MAX_PAYLOAD_BYTES",
    "REGISTRY",
    "AppEvent",
    "EventBus",
    "EventFilter",
    "EventPayloadError",
    "EventSpec",
    "Subscription",
    "UnknownEventType",
    "VISITOR_TYPES",
    "event_stream",
    "streamed_types",
    "visitor_keeps",
]
