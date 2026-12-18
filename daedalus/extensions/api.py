"""HTTP API for the Mini App (FastAPI, served in-process by uvicorn)."""

from __future__ import annotations

import asyncio
import base64
import dataclasses
import fnmatch
import hashlib
import hmac
import json
import logging
import math
import mimetypes
import os
import posixpath
import re
import secrets
import shutil
import subprocess
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager, asynccontextmanager, closing, nullcontext, suppress
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING, Any, Literal, get_args
from urllib.parse import parse_qsl, quote, urlencode, urlsplit

import httpx
import uvicorn
from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from protocore.contracts.llm import LLMError, LLMObservabilityContext, LLMRateLimitError, LLMRequest
from protocore.contracts.types import Message, MessageRole, TextBlock, ToolResultBlock, ToolUseBlock
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.gzip import GZipMiddleware
from starlette.websockets import WebSocket, WebSocketDisconnect

from daedalus import core_version, public_address
from daedalus.artifacts import view_context
from daedalus.browser.model import USER as BROWSER_USER
from daedalus.browser.panel import EXTENSION_ID, hold_in_chrome, mark_panel_session
from daedalus.config import (
    NO_MODEL_MESSAGE,
    NOTIFICATION_CATEGORIES,
    PROVIDER_KINDS,
    HeartbeatConfig,
    ModelPresetConfig,
    NotificationsConfig,
    ProviderConfig,
    ReasoningEffort,
    TaskEffort,
    is_keyproxy_url,
    keyproxy_base,
    keyproxy_unresolved,
    keyproxy_upstream,
    on_demand_tool_groups_for,
)
from daedalus.doctor import DoctorContext, render_text, run_checks, summarize
from daedalus.extensions import (
    api_action_rules,
    api_agent_messages,
    api_agent_talk,
    api_artifact_comments,
    api_artifact_shares,
    api_artifacts,
    api_atlas,
    api_atlas_chat,
    api_atlas_life,
    api_atlas_removal,
    api_atlas_telegram,
    api_atlas_today,
    api_attempt_diagnostics,
    api_board,
    api_browser_user,
    api_browsers,
    api_btw,
    api_calendar,
    api_capacity,
    api_card_image,
    api_ci,
    api_comparisons,
    api_computer,
    api_contacts,
    api_control,
    api_coordinator_authority,
    api_disk,
    api_explorations,
    api_favicon,
    api_files,
    api_folder_browser,
    api_folder_move,
    api_goal_budget,
    api_groups,
    api_guest,
    api_harnesses,
    api_integrations,
    api_issue_sync,
    api_knowledge,
    api_lifecycle,
    api_link_export,
    api_link_flows,
    api_mcp,
    api_meetings,
    api_memory,
    api_mirror,
    api_native,
    api_notes,
    api_pages,
    api_pane_ops,
    api_panel,
    api_plugins,
    api_project_approvals,
    api_project_environment,
    api_project_start,
    api_projects,
    api_prompt_coach,
    api_provider_holds,
    api_public_address,
    api_recurring,
    api_remote,
    api_remote_access,
    api_remote_relay,
    api_research,
    api_resource_profiles,
    api_reveal,
    api_runtime,
    api_runtime_handoff,
    api_secrets,
    api_services_door,
    api_session_changes,
    api_session_goal,
    api_session_import,
    api_session_share,
    api_settings_changes,
    api_skill_quality,
    api_staff,
    api_staff_reports,
    api_subscription_accounts,
    api_terminal_side,
    api_two_factor,
    api_update_drains,
    api_user_style,
    api_widgets,
    api_workflows,
    api_workspace_archive,
    api_worktrees,
    guest_door,
    keyproxy_clients,
    launcher_updates,
    share_policy,
)
from daedalus.extensions import commands as slash
from daedalus.extensions.api_host_pane import HostPane
from daedalus.extensions.api_origin import CookieOriginGuard
from daedalus.extensions.api_proxy import forward_http, forward_websocket
from daedalus.extensions.artifact_headers import artifact_headers
from daedalus.extensions.calendar_sync import sync_loop
from daedalus.extensions.ci_observations import record_signed_delivery
from daedalus.extensions.ci_wake import CiFailures, ci_link
from daedalus.extensions.companion import model_options, tts_configured
from daedalus.extensions.heartbeat import TEMPLATE as HEARTBEAT_TEMPLATE
from daedalus.extensions.inbound import PAYLOAD_MAX_CHARS, flatten_payload, verify_signature
from daedalus.extensions.notifications import ActionConflict, ActionRefused, Draft, NotificationService
from daedalus.extensions.pet import ACTIONS as PET_ACTIONS
from daedalus.extensions.pet import EMOTIONS as PET_EMOTIONS
from daedalus.extensions.pet import PROPS as PET_PROPS
from daedalus.extensions.pet import normalize_reaction
from daedalus.extensions.push import PushRefused, PushService
from daedalus.extensions.quota_sampler import fetch_subscriptions
from daedalus.extensions.review import ReviewRefused
from daedalus.extensions.services import (
    PHONE_COOKIE_PREFIX,
    SHARE_COOKIE_PREFIX,
    SHARE_MODES,
    dial_address,
    unreachable_hint,
)
from daedalus.extensions.session_heads import HostHeads
from daedalus.extensions.socket_limits import SERVER_MAX_BYTES, SocketLimits
from daedalus.harness import conditions as member_conditions
from daedalus.harness.capabilities import CAPABILITIES
from daedalus.host import (
    attached_files,
    background_roles,
    capabilities,
    component_install,
    escalation,
    git_branch,
    launcher_bridge,
    model_health,
    quick_agent,
    session_attachments,
    share_turns,
    subagent_models,
    task_effort,
    translation,
)
from daedalus.host import components as component_list
from daedalus.host.config_validation import UNKNOWN_REFERENCE_PATHS, ConfigConflict, config_revision, validate_candidate
from daedalus.host.deliverables import WORKTREE_PANE, parse_worktree_pane, secret_part, worktree_root
from daedalus.host.deliverables import locate as locate_deliverable
from daedalus.host.dependencies import DependencyPlanner
from daedalus.host.events import EventFilter, event_stream, streamed_types, visitor_keeps
from daedalus.host.filesystem import foreign_paths, machine_of
from daedalus.host.host_exec import BRIDGE_DOWN
from daedalus.host.installation_reach import secrets_hidden_from_commands
from daedalus.host.job_log import read_job_log
from daedalus.host.policy import BYPASS_KEEPS, SERVER_GRANT_DEFAULT_HOURS, SERVER_GRANT_HOURS, sealed_root
from daedalus.host.predict import Predictor
from daedalus.host.presence import MAX_ID_LENGTH, MAX_PROJECTS, MAX_SESSIONS, MAX_TERMINALS, PresenceReport
from daedalus.host.prompt_changes import PromptChangePlanner
from daedalus.host.prompts import DEFAULT_RULES, without_turn_context
from daedalus.host.reveal import came_through, platform_family
from daedalus.host.rules_history import stale_copy
from daedalus.host.services import SCRATCH_DIR_NAME
from daedalus.host.session_import import imported_view
from daedalus.host.session_runner import TENANT, Attachment, FolderUnworkable, HostUnreachable, clip_title
from daedalus.host.setting_refs import LOCAL_SPEECH_MODEL, SPEECH_RECOGNITION, SettingProblem, SettingRef, setting_of
from daedalus.host.transcript_view import full_tool_result, message_view
from daedalus.memory import privacy
from daedalus.model_capabilities import known_image_input
from daedalus.processes import end_tree
from daedalus.providers import connection_probe, openrouter_routes
from daedalus.providers import effort as effort_levels
from daedalus.providers.context_window import catalog_window, table_window, window_from_entry
from daedalus.providers.free_catalog import approved_endpoint, probe_agent_cycle
from daedalus.providers.free_catalog import catalog as free_catalog
from daedalus.providers.image_fit import sniffed_mime
from daedalus.providers.llamacpp import discover_llamacpp
from daedalus.providers.openai_compat import UsageRecord
from daedalus.providers.openrouter_routes import per_million
from daedalus.remote import door as remote_door
from daedalus.remote.turns import EXTERNAL_CALL
from daedalus.search.service import ConversationSearch, SearchBusy
from daedalus.security import redact
from daedalus.speech import catalog as speech_catalog
from daedalus.speech import models as speech_models
from daedalus.speech import service as speech_service
from daedalus.speech import tidy, tts_catalog
from daedalus.speech.embedding_catalog import MODEL as SEARCH_MODEL
from daedalus.speech.engine import CACHE as ENGINE_CACHE
from daedalus.speech.engine import SAMPLE_RATE, SpeechError, clamp_rate
from daedalus.speech.service import CLOUD, note_transcribers, recogniser_available, transcribe_recording
from daedalus.speech.tts_engine import CACHE as VOICE_CACHE
from daedalus.speech.tts_engine import MAX_SPEED, MIN_SPEED, TtsError
from daedalus.speech.tts_service import MEDIA_TYPE_HEADER, SEQUENCE_TYPE
from daedalus.speech.tts_service import frame as speech_frame
from daedalus.staff_runtime import LiveSession
from daedalus.stores import pairing
from daedalus.stores.calendar import CalendarStore
from daedalus.stores.control import ControlConflict, ControlDenied, Principal
from daedalus.stores.database import Database
from daedalus.stores.files import FileRefused
from daedalus.stores.harness import HarnessStore
from daedalus.stores.inference_budget import InferenceBudget
from daedalus.stores.media import MEDIA_TENANT, intact
from daedalus.stores.projects import Project, ProjectError
from daedalus.stores.provider_speed import MAX_WINDOW_HOURS, RATE_SQL, provider_speed, run_speeds
from daedalus.stores.quota import quota_forecast
from daedalus.stores.remote_access import COOKIE as REMOTE_COOKIE
from daedalus.stores.sidebar_groups import GroupError, SidebarGroups
from daedalus.stores.sqlite import ReceiptConflict, message_text
from daedalus.stores.staff import ACTIVE_STATUSES, HARNESSES, Staff, StaffBusy, StaffError
from daedalus.terminals.gateway import Gateway, SocketGone, ticket_who
from daedalus.terminals.model import EnvUnavailable, TerminalError, TerminalSpec, is_device_env
from daedalus.terminals.model import Owner as TerminalOwner
from daedalus.tools import TOOL_GROUPS, websearch
from daedalus.transport.telegram.front import TelegramBusy, TelegramOutbox, TelegramRefused
from daedalus.transport.telegram.markdown import split_message
from daedalus.transport.telegram.voice import (
    TranscriptionError,
    asr_configured,
    effective_asr,
    voice_note_text,
)

if TYPE_CHECKING:
    from daedalus.app import Application
    from daedalus.config import RuntimeConfig
    from daedalus.terminals.service import Terminals

logger = logging.getLogger(__name__)

INIT_DATA_MAX_AGE = 24 * 3600
KEYPROXY_CACHE_SECONDS = 5.0
"""How long the key proxy's answer about its upstreams is reused. It is read once per app load and a
proxy that does not answer costs the whole timeout; a few seconds is well inside a first screen."""


def no_credential(kind: str, name: str) -> str:
    """Why an endpoint could not be listed, in the terms of what is actually missing.

    Written as a function rather than a table keyed by credential kind: a constant whose keys are
    ``api_key`` and the like is a dictionary of secret-named keys, and the redactor the agent reads
    its own source through masks the values under those.
    """
    if kind == "cli_login":
        return f"{name} is not signed in on this machine, so it cannot be asked what it serves. Sign in with its command-line tool and try again."
    if kind == "endpoint":
        return f"{name} did not answer, and it holds no credential to retry with."
    return f"{name} has no key in the key proxy, so it cannot be asked what it serves. Add one and restart, or add the endpoint and its own key below."


LOGIN_WIDGET_MAX_AGE = 24 * 3600
SESSION_COOKIE = "daedalus_session"
SESSION_TTL = 30 * 24 * 3600
SESSION_PAGE = 200
"""How many sessions the listing's first page carries. The sidebar (a phone's drawer too) draws what
it holds, and at thirty most titles sat behind "More": a title costs a row, the column scrolls and
is windowed, so two hundred are shown at once and the cursor walks on past them."""
VOICE_AUDIO_MAX = 25 << 20
"""One spoken utterance, not a recording session: anything larger is a mistake, not speech."""
VOICE_NOTE_MAX = 50 << 20
"""A composer voice note. The site sends 16 kHz WAV, so this is over twenty minutes of talking."""
SENT_FROM_MACHINE_MAX = 50 << 20
"""The largest file a remote conversation sent that is read back whole from the operator's machine."""
KEPT_RECORDINGS = ".voice-notes"
"""Where, under a session's inbox, a voice note waits until its words are in the composer."""
KEPT_NAME = re.compile(r"[0-9a-f]{12}\.[a-z0-9]{1,5}")
"""What a kept recording is called; a name from the client that is not this is not looked up."""
KEPT_RECORDING_DAYS = 7
"""A kept recording nobody retried or discarded is let go after this long."""


def forget_old_recordings(kept: Path) -> None:
    """Delete kept voice notes older than :data:`KEPT_RECORDING_DAYS`, so the folder does not grow forever."""
    if not kept.is_dir():
        return
    horizon = time.time() - KEPT_RECORDING_DAYS * 86400
    for path in kept.iterdir():
        with suppress(OSError):
            if path.is_file() and path.stat().st_mtime < horizon:
                path.unlink()


VOICE_SAY_MAX_CHARS = 4000
"""One utterance in words. Dictation runs long, a pasted document is not speech: past this it is refused."""

LISTEN_CHUNK_MAX = 2 << 20
"""Largest PCM chunk one POST may carry — about a minute of 16 kHz mono. A page sends a fifth of a
second at a time; anything near this is a client that stopped streaming and started uploading."""

LISTEN_IDLE_SECONDS = 120.0
"""A listening stream nobody has fed for this long is abandoned and its engine handle released."""

LISTEN_MAX_STREAMS = 4
"""More open streams than this means a page that never closes them; the oldest idle one goes."""

STT_ENGINE_WAIT_SECONDS = 600.0
"""How long ``POST /api/stt/engine`` waits for the engine before it answers that it is still going.
The installer's own bound is longer, so without this the picker's request would be held past any
sensible answer and the caller could not tell a slow install from a stuck one."""

VOICE_TTS_MAX_CHARS = 2000
"""One sentence to read aloud. The page only ever sends what ``split_sentences`` cut, and the speech
endpoint is usually metered by the character, so an unbounded body is somebody else's bill."""


def validate_login_widget(data: dict[str, Any], bot_token: str, *, max_age: int = LOGIN_WIDGET_MAX_AGE) -> dict[str, Any]:
    """Verify what Telegram's Login Widget handed the page (id, first_name, …, auth_date, hash) and return it."""
    fields = {k: v for k, v in data.items() if k != "hash" and v is not None}
    received = str(data.get("hash") or "")
    if not received or not fields.get("id") or not fields.get("auth_date"):
        raise ValueError("incomplete login data")
    check = "\n".join(f"{k}={fields[k]}" for k in sorted(fields))
    secret = hashlib.sha256(bot_token.encode()).digest()
    expected = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, received):
        raise ValueError("bad signature")
    if time.time() - int(fields["auth_date"]) > max_age:
        raise ValueError("login data expired")
    return fields


def session_cookie_value(secret: bytes, user_id: int, *, ttl: int = SESSION_TTL) -> str:
    """A signed, expiring statement that the browser holding it is the owner."""
    payload = base64.urlsafe_b64encode(json.dumps({"uid": int(user_id), "exp": int(time.time()) + ttl}).encode()).decode().rstrip("=")
    signature = hmac.new(secret, payload.encode(), hashlib.sha256).hexdigest()
    return f"{payload}.{signature}"


def verify_session_cookie(secret: bytes, value: str) -> int | None:
    """The user id a session cookie vouches for, or None when it is forged or expired."""
    payload, _, signature = (value or "").partition(".")
    if not payload or not signature:
        return None
    if not hmac.compare_digest(hmac.new(secret, payload.encode(), hashlib.sha256).hexdigest(), signature):
        return None
    try:
        data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (ValueError, TypeError):
        return None
    if int(data.get("exp", 0)) < time.time():
        return None
    if "uid" not in data:
        return None
    # Zero is the owner of an installation with no Telegram account behind it, so it is an answer
    # like any other: only a forged or expired cookie has none.
    return int(data["uid"])


def validate_init_data(init_data: str, bot_token: str, *, max_age: int = INIT_DATA_MAX_AGE) -> dict[str, Any]:
    """Verify Telegram Mini App ``initData`` and return its fields."""
    pairs = dict(parse_qsl(init_data, keep_blank_values=True))
    received = pairs.pop("hash", None)
    if not received:
        raise ValueError("missing hash")
    check_string = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    expected = hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, received):
        raise ValueError("bad signature")
    auth_date = int(pairs.get("auth_date", "0"))
    if time.time() - auth_date > max_age:
        raise ValueError("initData expired")
    if "user" in pairs:
        pairs["user"] = json.loads(pairs["user"])
    return pairs


class ReplyTo(BaseModel):
    seq: int
    excerpt: str = Field(default="", max_length=600)


class SendMessageBody(BaseModel):
    text: str
    steer: bool = False
    interrupt: bool = False
    """With ``steer``: break off the tool calls under way so the message is read at once."""
    follow_up: bool = False
    expected_running: bool | None = None
    client_message_id: str = Field(default="", max_length=64)
    reply_to: ReplyTo | None = None
    """What in the chat the message answers: a report, an event line, a reply of the agent's."""
    secrets: list[str] = Field(default_factory=list, max_length=20)
    """Names of the operator's secrets the message carries (stored first through ``POST /api/secrets``)."""
    artifact_context: Any = None
    """What the operator had open in an artifact (``daedalus.artifacts.view_context``). Typed loosely on
    purpose: a context out of shape is dropped by the host, never a reason to refuse the message."""


class VoiceSayBody(BaseModel):
    text: str


class VoiceSpeakBody(BaseModel):
    text: str
    turn: str = ""
    """Which answer this sentence belongs to, as the ``say`` event named it. The page sends it back so
    the wait between the words and the sound can be attributed to the turn that waited; a request
    without one is still spoken, it is simply not timed."""


class CompanionModelBody(BaseModel):
    """Which model presets the companion answers with; empty means the default one, missing means unchanged."""

    preset: str | None = None
    background_preset: str | None = None
    effort: TaskEffort | None = None
    """How hard the voice model thinks; empty is its preset's own."""
    background_effort: TaskEffort | None = None


class CompanionProfileBody(BaseModel):
    """The companion's name and face; what is left out stays as it is."""

    name: str | None = Field(default=None, max_length=40)
    avatar: dict[str, str] | None = None


class CompanionPauseBody(BaseModel):
    paused: bool


class CompanionCallBody(BaseModel):
    on: bool


class CompanionMessageBody(BaseModel):
    """A text turn for the companion, from any client: the app, the desktop's quick chat, a relay."""

    text: str = Field(default="", max_length=20000)
    attachments: list[str] = Field(default_factory=list, max_length=10)
    """Ids from ``POST /api/companion/attachments``."""
    source: Literal["quick_chat", "app", "voice", "telegram"] = "app"


class CompanionGoalBody(BaseModel):
    title: str = Field(max_length=200)
    brief: str = Field(default="", max_length=4000)
    cadence: str = Field(default="", max_length=120)


class CompanionGoalPatch(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    brief: str | None = Field(default=None, max_length=4000)
    status: str | None = None
    cadence: str | None = Field(default=None, max_length=120)


class KeyproxySettingBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    value: str = Field(default="", max_length=4096)


class KeyproxyClientUpdateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: str = Field(default="", max_length=40, pattern=r"^[0-9.]*$")
    """The release to move to; empty is the newest the key proxy knows of."""


class AnswerBody(BaseModel):
    answers: list[dict[str, Any]]


class PresenceBody(BaseModel):
    """One window's account of itself: whether it is seen, and what it shows."""

    client: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    kind: Literal["browser", "pwa", "telegram", "window", "cli"] = "browser"
    """``cli`` is the terminal client, ``daedalus-cli``."""
    visible: bool
    focused: bool
    sessions: list[str] = []
    terminals: list[str] = []
    projects: list[str] = []
    screen: str = Field("", max_length=64)
    lang: str = Field("", max_length=16)
    tz: str = Field("", max_length=64)


class SpaFiles(StaticFiles):
    """The built app with its screens in the URL: a path that is not a file is the app itself.

    Every answer says who may frame it. ``/app/panel`` is the extension's side panel and is framed by
    that extension alone, the one page that hands it a credential. The rest of the app had no such
    header, so any site could frame it; a framer met only the signed-out app, because the owner's
    cookie is ``SameSite=Lax``, but that held by accident rather than by intent. It is framed by itself
    and by Telegram's web client, which shows a Mini App in a frame. ``X-Frame-Options`` cannot name
    either list, so the policy alone says it; every browser the app supports reads it.
    """

    async def get_response(self, path: str, scope: Any) -> Any:
        try:
            response = await super().get_response(path, scope)
        except StarletteHTTPException as exc:
            if exc.status_code == 404 and "." not in path.rsplit("/", 1)[-1]:
                response = await super().get_response("index.html", scope)
            else:
                raise
        response.headers["Content-Security-Policy"] = frame_policy(path)
        return response


def frame_policy(path: str) -> str:
    """The ``frame-ancestors`` of one path under ``/app``."""
    if path.strip("/") == "panel":
        return f"frame-ancestors chrome-extension://{EXTENSION_ID}"
    return "frame-ancestors 'self' https://web.telegram.org"


class HireBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    role: str = ""
    harness: str = "daedalus"
    agent: str = ""
    model: str = ""
    effort: str = ""
    permission_mode: str = ""
    env: str = ""
    folder_id: str | None = None
    isolation: str | None = None
    """Omitted: an own worktree where the folder is a git repository, the shared folder otherwise."""
    instructions: str = ""
    one_off: bool = False
    color: str = ""


class StaffPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: str | None = None
    agent: str | None = None
    model: str | None = None
    effort: str | None = None
    permission_mode: str | None = None
    env: str | None = None
    folder_id: str | None = None
    """An empty string clears it: the member then works in the project's primary folder."""
    isolation: str | None = None
    instructions: str | None = None
    notes: str | None = None
    color: str | None = None


class AssignBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str
    resume_from: str | None = None
    effort: str | None = None
    client_operation_id: str = Field(min_length=1, max_length=160)
    expected_entity_revision: int = Field(ge=1, strict=True)


class ReleaseBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    keep_worktree: bool = True


class AskAnswerBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    allow: bool | None = None
    always: bool = False
    server: bool = False
    """With ``always``: every tool of the asked tool's MCP server, not the one tool."""
    text: str | None = None
    selected: list[str] | None = None
    window: Literal["main", "project"] | None = None
    """Which chat of the app the card was answered in, so every other window can say where."""


class TeamReportBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_operation_id: str = Field(min_length=1, max_length=160)
    kind: str
    note: str
    artifacts: list[str] | None = None
    remember: str | None = None
    evidence: list[dict[str, str]] | None = None
    acknowledged: list[str] | None = None
    operator_steps: dict[str, Any] | None = None


class TeamAskBody(BaseModel):
    question: str
    options: list[str] | None = None
    context: str = ""


class NewSessionBody(BaseModel):
    title: str = ""
    """Empty when the chat is started by its first message; a clip of that message stands in."""
    autotitle: bool = False
    """Name the chat from its first message. A chat given a title here is left as the operator named it."""
    prompt: str | None = None
    project_id: str | None = None
    """The project to work in: its folder becomes the session's workspace and the limit of its reach."""
    folder_id: str | None = None
    """One of the project's folders to work in; empty is its primary folder."""
    own_directory: bool = False
    """Work in a private child of the project rather than its shared root."""
    tools_off: list[str] = Field(default_factory=list)
    """Tools this session does not get (by name); everything else stays on."""
    preset: str | None = None
    """The model preset the session starts on; empty = the global default."""
    loop: LoopBody | None = None
    """Make it a loop agent: woken up for this instruction on an interval or when it says so."""
    env: Literal["container", "host"] | None = None
    """Where a chat that names no project runs: ``host`` puts its scratch folder on the host and runs
    every command there through the host terminal daemon. Only a Docker installation offers it."""
    kind: Literal["chat", "computer", "chrome", "remote"] = "chat"
    """What the conversation is made for, fixed from here on. ``chrome`` also moves it to the operator's
    Chrome: choosing a Chrome conversation is their yes, as pressing "new" in the side panel is.
    ``remote`` is a conversation whose tools run on a paired terminal (``daedalus.remote``)."""
    cwd: str = Field(default="", max_length=api_remote.CWD_MAX)
    """A remote conversation's folder on its device, absolute, as the device spells it."""
    device_id: str = Field(default="", max_length=64)
    """The device a remote conversation is bound to, when the operator (not the device) starts it."""
    guard: Literal["ask", "auto", "plan"] | None = None
    """The device's local guard for the new conversation, as its client starts it."""
    private: bool = False
    """A private chat: kept, but never learned from, indexed, handed memory or found from another chat.
    Only here, at creation: no route changes it later (:mod:`daedalus.memory.privacy` says why)."""
    group_id: str = Field(default="", max_length=64)
    """The sidebar group a chat started outside any project joins: one begun while the group is shown
    alone, or from "New chat in group". A chat started in a project is the project's and joins nothing."""


class MoveSessionBody(BaseModel):
    project_id: str
    """The project to move the session into."""
    own_directory: bool = False
    """Use a private child inside the destination project rather than its shared root."""


class ToolsOffBody(BaseModel):
    tools_off: list[str] = Field(default_factory=list)


class QuickModelsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    presets: list[str] | None = Field(default=None, max_length=200)
    """``None`` returns the session to the default from Settings; an empty list turns QuickAgent off here."""


class SubagentModelsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["all", "session", "chosen"] | None = None
    """``None`` returns the session to the default from Settings."""
    presets: list[str] = Field(default_factory=list, max_length=200)


class ToolGroupLoadBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    load: Literal["eager", "auto", "lazy"] | None = None
    """``None`` goes back to the layer below: the default for the settings, the settings for a session."""
    base_revision: str | None = None
    """The configuration revision the Settings screen was showing, for the installation's mode: a
    change made in another window since is refused rather than overwritten. A session's mode is not
    configuration and ignores it."""


class ShareBody(BaseModel):
    mode: str = Field(pattern="^(local|public|key)$")
    rotate_key: bool = False


class LoopBody(BaseModel):
    instruction: str = Field(min_length=1, max_length=4000)
    mode: str = "interval"
    interval_minutes: int | None = Field(default=None, ge=1)
    max_runs: int | None = Field(default=None, ge=1)
    start_now: bool = True


class LoopActionBody(BaseModel):
    action: str
    reason: str = ""


class DecisionBody(BaseModel):
    decision: str
    reason: str = ""


class NotificationsSeenBody(BaseModel):
    """Which notifications the operator has seen: the listed ids, every one, or every one of a session."""

    ids: list[int] | None = Field(default=None, max_length=1000)
    all: bool = False
    session_id: str | None = Field(default=None, max_length=64)
    model_config = {"extra": "forbid"}


class NotificationsUnseenBody(BaseModel):
    """Which notifications the operator wants back as unread: the listed ids."""

    ids: list[int] = Field(min_length=1, max_length=1000)
    model_config = {"extra": "forbid"}


class NotificationActBody(BaseModel):
    """One of a notification's actions: ``allow``, ``deny``, ``answer:<i>``, ``open``, or ``answer`` with the words.

    From a lock screen the service worker has no sign-in of its own; it sends the ``token`` that came
    inside the pushed message instead, and names its own subscription ``endpoint`` so the
    withdrawal that follows the answer skips the device that gave it.
    """

    action: str = Field(min_length=1, max_length=64)
    value: str | None = Field(default=None, max_length=4000)
    via: Literal["notification", "push"] = "notification"
    token: str | None = Field(default=None, max_length=200)
    endpoint: str | None = Field(default=None, max_length=1024)
    model_config = {"extra": "forbid"}


class PushKeysBody(BaseModel):
    p256dh: str = Field(min_length=1, max_length=200)
    auth: str = Field(min_length=1, max_length=100)
    model_config = {"extra": "ignore"}


class PushSubscriptionBody(BaseModel):
    """What ``PushSubscription.toJSON()`` gives, plus a name for the device. Unknown keys (``expirationTime``) are ignored."""

    endpoint: str = Field(min_length=1, max_length=1024)
    keys: PushKeysBody
    device: str = Field(default="", max_length=80)
    model_config = {"extra": "ignore"}


class PushRenewBody(PushSubscriptionBody):
    """A subscription the browser replaced by itself; the old one's secret proves who is asking."""

    old_endpoint: str = Field(min_length=1, max_length=1024)
    old_auth: str = Field(min_length=1, max_length=100)


class NotificationPreferencesBody(BaseModel):
    """The whole ``[notifications]`` section, and the revision of the configuration it was read from."""

    preferences: dict[str, Any]
    base_revision: str
    model_config = {"extra": "forbid"}


class HeartbeatBody(BaseModel):
    text: str | None = Field(default=None, max_length=20_000)
    enabled: bool | None = None
    interval_minutes: int | None = Field(default=None, ge=5)
    active_hours: str | None = Field(default=None, pattern=r"^\d{2}:\d{2}-\d{2}:\d{2}$")
    preset: str | None = None
    effort: TaskEffort | None = None
    max_runs_per_day: int | None = Field(default=None, ge=1)


class RenameBody(BaseModel):
    title: str | None = None
    archived: bool | None = None


class RevertBody(BaseModel):
    seq: int


class InboundBody(BaseModel):
    text: str = Field(min_length=1, max_length=20_000)
    sender: str = Field(default="local", max_length=100)
    session: str | None = None
    """Session id or exact title; empty = the standing '[inbound]' session."""
    prompt: str = ""


class PeerBody(BaseModel):
    name: str
    session_id: str


class CommandBody(BaseModel):
    line: str = Field(min_length=2, max_length=4000)


class BriefBody(BaseModel):
    brief: str = Field(default="", max_length=12_000)


class SessionCapBody(BaseModel):
    usd_cap: float | None = None
    """None removes the session's own cap; the global limits still apply."""


class YagniBody(BaseModel):
    on: bool


class AgentLanguageBody(BaseModel):
    agent: str | None
    """The language the agent works in for this session: a code, ``""`` for none, ``null`` to follow the settings."""


class BypassBody(BaseModel):
    on: bool


class ForkBody(BaseModel):
    seq: int
    title: str | None = None


class CompactBody(BaseModel):
    instructions: str = ""


class SettingsBody(BaseModel):
    base_revision: str | None = None
    model: dict[str, Any] | None = None
    prompt: dict[str, Any] | None = None
    vision: dict[str, Any] | None = None
    tools: dict[str, Any] | None = None
    mcp: dict[str, Any] | None = None
    self_change: dict[str, Any] | None = None
    limits: dict[str, Any] | None = None
    """max_iterations, tool_timeout_seconds and usd_per_run; the daily cap is the supervisor's."""
    subagents: dict[str, Any] | None = None
    """How many subagents one session may run at once; SubAgent reads it on every start."""
    balance: dict[str, Any] | None = None
    scheduler: dict[str, Any] | None = None
    telegram: dict[str, Any] | None = None
    asr: dict[str, Any] | None = None
    assist: dict[str, Any] | None = None
    """The helpers around the operator's messages: the next-message guess and its allowance."""
    goal: dict[str, Any] | None = None
    """A chat's goal: the judge's model and effort, the caps on one goal, the judge's daily allowance."""
    notifications: dict[str, Any] | None = None
    """Where each kind of notification goes, quiet hours, the rate limits. The app saves it through
    ``/api/notifications/preferences``; it is here as well so the agent's SettingsChange can reach it,
    behind the operator's Apply like every section not in ``auto_apply``."""
    webhooks: dict[str, Any] | None = None
    ops: dict[str, Any] | None = None
    disk: dict[str, Any] | None = None
    """The disk guard's limits: the per-workspace soft limit, the free-disk floor, the throwaway sweep."""
    action_rules: dict[str, Any] | None = None
    """The levels per action category, which of them are reviewed and the review's model."""
    compaction: dict[str, Any] | None = None
    memory: dict[str, Any] | None = None
    """Settings → Memory and Memory upkeep: the sensitive subjects Remember may keep, the classifier's model, the tidying."""
    orchestrator: dict[str, Any] | None = None
    """The project orchestrator's defaults: its model preset, its wake-up batching and its limits."""
    dispatcher: dict[str, Any] | None = None
    """The main orchestrator: its model preset, its wake-up batching, when a dispatch counts as stalled."""
    terminals: dict[str, Any] | None = None
    """``running_cap`` from Settings; the terminals service reads the configuration on every admission."""
    browser: dict[str, Any] | None = None
    """Settings → Environments, Browser and Browser safety: the cap, the idle close, recording, watch mode, the local network the
    browser may be let into, the injection monitor. The browser service hands the daemon its part at
    once (``limits.set``, ``net.configure``)."""
    navigation: dict[str, Any] | None = None
    """The sidebar's pinned rows and its More launcher. Each field sent replaces that field whole, so
    an icon override or a hidden item can be taken away; a field left out is kept."""
    pages: dict[str, Any] | None = None
    """The caps of custom pages: bytes and files per page, versions kept, the largest stored value."""
    agent_settings: dict[str, Any] | None = None
    """Which sections the agent's SettingsChange applies without asking, and how long a change waits."""
    answer_language: str | None = None
    """The language every answer is written in; ``auto`` answers in the operator's own."""
    answer_style: str | None = None
    """``rich`` (the blocks the app draws, by default) or ``plain`` Markdown."""
    translation: dict[str, Any] | None = None
    """The operator's language, the translator's model and the language a session's agent works in by default."""
    atlas: dict[str, Any] | None = None
    """The personal wiki's mode: on or off, its models, its limits and the nightly pass. Without this field
    Settings → Atlas sent its changes into a body that dropped them, and nothing it showed was ever saved."""


class SettingsValidationBody(BaseModel):
    base_revision: str
    candidate: SettingsBody


class ConversationSearchBody(BaseModel):
    mode: Literal["off", "local"] = "local"
    paused: bool = False


class SttSelectBody(BaseModel):
    """Choosing a local speech model. Every field is optional; what is sent is what changes."""

    model: str | None = None
    """A catalog id, or "" to stop using a local model."""
    language: str | None = None
    threads: int | None = Field(default=None, ge=1, le=16)


class TtsSelectBody(BaseModel):
    """Choosing a local voice. Every field is optional; what is sent is what changes."""

    voice: str | None = None
    """A catalog id, or "" to stop speaking here and go back to the endpoint and the browser."""
    speaker: str | None = None
    """A named speaker inside a multi-speaker voice; ignored by the single-voice ones."""
    speed: float | None = Field(default=None, ge=MIN_SPEED, le=MAX_SPEED)
    threads: int | None = Field(default=None, ge=1, le=16)


class SearchCheckBody(BaseModel):
    """The Mini App's "check" button for the WebSearch backends."""

    backend: str = ""
    """One backend to try on its own; empty = the configured backend and its fallbacks."""
    query: str = "searxng json api"


class ProviderPatch(BaseModel):
    """Partial edit of one configured provider endpoint (see ``apply_provider_patch``)."""

    kind: str | None = None
    name: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    """Omitted = keep the stored key; "" or null = clear it; any other value = store it."""
    timeout_seconds: float | None = None
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    """Sampling temperature for this endpoint. ``null`` clears a pin and returns to the host default."""
    pricing: dict[str, dict[str, Any]] | None = None
    """Per-model USD per 1M tokens; a subscription-backed endpoint sets zeros so its runs are metered, not unknown."""
    billing: Literal["metered", "subscription"] | None = None
    """``subscription`` for a prepaid plan (OpenCode Go): recorded at $0, never counted against a dollar cap."""


class ModelsLookupBody(BaseModel):
    base_url: str | None = None
    api_key: str | None = None
    provider: str | None = None
    """A configured client id: probe its stored base_url with its stored key (keys stay server-side)."""


class FreeProbeBody(BaseModel):
    provider: str
    model: str


class PresetPriceBody(BaseModel):
    """The operator's own price for one model, USD per million tokens, and how it is paid for."""

    model_config = ConfigDict(extra="forbid")
    input: float = Field(ge=0, le=10_000, allow_inf_nan=False)
    output: float = Field(ge=0, le=10_000, allow_inf_nan=False)
    cache_hit: float | None = Field(default=None, ge=0, le=10_000, allow_inf_nan=False)
    """Absent counts a cached token at the fresh input rate, the upper bound."""
    billing: Literal["metered", "subscription"] = "metered"


class PresetPatch(BaseModel):
    label: str | None = None
    provider: str | None = None
    model: str | None = None
    thinking: bool | None = None
    reasoning_effort: str | None = None
    images: bool | None = None
    favourite: bool | None = None
    free_only: bool | None = None
    context_window: int | None = None
    context_window_source: Literal["auto", "manual"] | None = None
    """``auto`` hands the window back to the resolver (the number stays until it finds better); a window
    sent without this is the operator's own, ``manual``."""
    max_output_tokens: int | None = None
    on_demand_tool_groups: bool | None = None
    """Sent as null, it goes back to what the model is known for; the one field where null is a value."""
    openrouter_providers: list[str] | None = None
    """The OpenRouter providers to limit the model to; an empty list hands the routing back to OpenRouter."""
    account: str | None = None
    """The subscription account the model's calls go out on; "" goes back to the upstream's default account."""


CONTEXT_WINDOW_WAIT_SECONDS = 12.0
"""How long saving a preset waits for its window to be found before answering with what it has."""
PRESET_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
NO_MODEL_LABEL = "no model"
"""Where a model name would go in a list or a chip and there is none yet."""


class SettingRefusal(HTTPException):
    """An HTTP refusal that names its setting, answered as ``{"detail", "setting"}``: ``detail`` stays
    the sentence every screen already shows, ``setting`` is what offers the button to the row."""

    def __init__(self, status_code: int, detail: str, setting: SettingRef) -> None:
        super().__init__(status_code, detail)
        self.setting = setting


def refusal(status_code: int, exc: BaseException | str, setting: SettingRef | None = None) -> HTTPException:
    """The HTTP refusal for an exception or a sentence: one that names its setting when the exception
    (anything it was raised from included) or the caller does, a plain one otherwise."""
    found = setting or (setting_of(exc) if isinstance(exc, BaseException) else None)
    if found is None:
        return HTTPException(status_code, str(exc))
    return SettingRefusal(status_code, str(exc), found)


def model_refusal(exc: LLMError) -> HTTPException:
    """A provider's refusal that reached a route unhandled, as a sentence instead of a bare 500.

    Out of quota, out of balance, rate limited or down: none of it is this server failing, and the
    operator who read "Server unavailable (500)" after a /compact had no way to know that the summary
    model's monthly limit was the whole story."""
    status = 429 if isinstance(exc, LLMRateLimitError) else 503
    return refusal(status, f"the model provider refused: {exc}"[:2000], setting_of(exc))


def resolve_model_patch(current: dict[str, Any], patch: dict[str, Any]) -> None:
    """Merge a ``model`` settings patch, including the independent fallback choices."""
    presets = current.get("presets") or {}
    merged = dict(current.get("model", {}))
    if "preset" in patch:
        preset_id = str(patch.get("preset") or "").strip()
        if preset_id not in presets:
            raise HTTPException(400, f"no such model preset {preset_id!r}")
        merged["preset"] = preset_id
    if "chain" in patch:
        chain = [str(c) for c in (patch.get("chain") or []) if str(c) in presets and str(c) != merged.get("preset")]
        merged["chain"] = chain
    if "auto_fallback" in patch:
        merged["auto_fallback"] = bool(patch["auto_fallback"])
    if "fallback_to_session" in patch:
        merged["fallback_to_session"] = bool(patch["fallback_to_session"])
    current["model"] = merged


def model_entry(raw: dict[str, Any]) -> dict[str, Any]:
    """One model as the Add-a-model list shows it: whatever the endpoint chose to say about it.

    Only ``id`` is ever there — a plain OpenAI-compatible ``/models`` says nothing else, and the
    operator fills the rest in by hand. OpenRouter carries the context window, the modalities,
    whether the model reasons and what a million tokens cost; those prefill the form instead.
    """
    entry: dict[str, Any] = {"id": str(raw.get("id") or "").strip()}
    name = raw.get("name")
    if isinstance(name, str) and name.strip():
        entry["name"] = name.strip()
    top = raw.get("top_provider") if isinstance(raw.get("top_provider"), dict) else {}
    context = window_from_entry(raw)
    if context is not None:
        entry["context_length"] = context
        entry["context_source"] = "provider"
    max_output = top.get("max_completion_tokens")
    if type(max_output) in (int, float) and 0 < max_output <= 2**63 - 1 and math.isfinite(max_output):
        entry["max_output_tokens"] = int(max_output)
    architecture = raw.get("architecture") if isinstance(raw.get("architecture"), dict) else {}
    modalities = architecture.get("input_modalities")
    if isinstance(modalities, list):
        entry["input_modalities"] = [str(m) for m in modalities]
        entry["images"] = "image" in entry["input_modalities"]
    elif known_image_input(entry["id"]):
        # The subscription routes name ids only; a model known to read pictures is prefilled as
        # one, or Add a model saves it with Images off and nothing can show it an image.
        entry["images"] = True
    parameters = raw.get("supported_parameters")
    if isinstance(parameters, list):
        entry["reasoning"] = "reasoning" in parameters or "reasoning_effort" in parameters
    pricing = per_million(raw.get("pricing"))
    if pricing:
        entry["pricing"] = pricing
    return entry


def _said(response: httpx.Response) -> str:
    """The endpoint's own error sentence, in parentheses, or nothing when it did not write one."""
    try:
        body = response.json()
    except ValueError:
        return ""
    error = body.get("error") if isinstance(body, dict) else None
    message = error.get("message") if isinstance(error, dict) else error
    text = str(message or "").strip()
    return f" ({text[:160]})" if text else ""


async def lookup_openai_models(
    base_url: str,
    api_key: str | None = None,
    *,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """List the model ids served at an OpenAI-compatible ``/models`` endpoint.

    Tries ``{base}/models`` first, then ``{base}/v1/models``, so a base_url typed
    without the ``/v1`` prefix (``http://host:9000``) still resolves; the returned
    ``base_url`` is the exact root the list was found at. ``models`` is the bare list of
    ids; ``entries`` is the same list with whatever else the endpoint said about each one
    (see :func:`model_entry`). Tests inject an
    ``httpx.AsyncClient`` with a mock transport; production uses its own short-timeout
    client. Raises :class:`ValueError` when nothing answers with a model list.
    """
    base = (base_url or "").strip().rstrip("/")
    if not base or not re.match(r"^https?://", base, re.IGNORECASE):
        raise ValueError("base_url must be an http(s) URL")
    candidates = [f"{base}/models"]
    if not base.endswith("/v1"):
        candidates.append(f"{base}/v1/models")
    headers = {"accept": "application/json"}
    if api_key:
        headers["authorization"] = f"Bearer {api_key}"
    errors: list[str] = []
    owns_client = client is None
    if client is None:
        # No redirects: the base URL is the operator's and the request carries their key. httpx
        # drops the header across origins, so this is defence in depth — and a models endpoint that
        # answers with a redirect is a misconfiguration worth seeing rather than following.
        client = httpx.AsyncClient(timeout=httpx.Timeout(15.0, connect=5.0), follow_redirects=False)
    try:
        for url in candidates:
            try:
                response = await client.get(url, headers=headers)
            except httpx.HTTPError as exc:
                errors.append(f"{url}: {exc.__class__.__name__}")
                continue
            if response.status_code != 200:
                # The status alone made a missing key read as a vendor whose /models path had moved;
                # whatever the endpoint said about it is the sentence that names the real fix.
                errors.append(f"{url}: HTTP {response.status_code}{_said(response)}")
                continue
            try:
                data = response.json()
            except ValueError:
                errors.append(f"{url}: not JSON")
                continue
            listed = data.get("data") if isinstance(data, dict) else None
            rows = [m for m in listed if isinstance(m, dict) and str(m.get("id") or "").strip()] if isinstance(listed, list) else []
            if not rows:
                errors.append(f"{url}: no model list in the response")
                continue
            entries = [model_entry(m) for m in rows]
            return {"base_url": url[: -len("/models")], "models": [e["id"] for e in entries], "entries": entries}
    finally:
        if owns_client:
            await client.aclose()
    raise ValueError("; ".join(errors[:3]) or "no response")


def with_known_windows(result: dict[str, Any], catalog: dict[str, int]) -> dict[str, Any]:
    """Give every listed model the window the resolver would choose when the listing named none.

    The listing's own number stays first; models.dev, then the bundled table, fill the rest, and
    ``context_source`` says which, so Add a model can show where the prefilled window came from.
    """
    for entry in result.get("entries") or []:
        if entry.get("context_length"):
            entry.setdefault("context_source", "provider")
            continue
        model = str(entry.get("id") or "")
        for source, tokens in (("catalog", catalog_window(catalog, model)), ("table", table_window(model))):
            if tokens:
                entry["context_length"] = tokens
                entry["context_source"] = source
                break
    return result


def extend_model_list(result: dict[str, Any], extra: list[str]) -> dict[str, Any]:
    """Append ids the endpoint did not name, after its own and without repeating one.

    The Codex proxy's ``/models`` is a short fallback plus whatever its usage table has already
    metered, so a model the CLI lists and nobody has called yet never arrives. The harness check
    already stored that list; this is where Add a model hears about it.
    """
    have = set(result.get("models") or [])
    models = list(result.get("models") or [])
    entries = list(result.get("entries") or [])
    for model in extra:
        name = str(model or "").strip()
        if not name or name in have:
            continue
        have.add(name)
        models.append(name)
        entries.append({"id": name, "images": True} if known_image_input(name) else {"id": name})
    result["models"] = models
    result["entries"] = entries
    return result


def apply_provider_patch(providers: dict[str, Any], provider_id: str, patch: dict[str, Any]) -> dict[str, Any]:
    """Merge a partial patch into a config-style ``providers`` dict (in place; returns it).

    ``patch`` is the ``exclude_unset`` dump of :class:`ProviderPatch` — only the keys the
    client actually sent. Unknown or null fields are skipped; ``api_key`` is special-cased
    so an absent key never overwrites a stored one. Unknown ids create a new endpoint
    (defaulting to the generic OpenAI-compatible kind).
    """
    entry = dict(providers.get(provider_id) or {"kind": "openai_compat"})
    for key, value in patch.items():
        if key == "api_key":
            entry[key] = value or ""
        elif key == "temperature":
            # ``null`` is how the Mini App clears a pin; skipping None would make the field sticky.
            entry[key] = value
        elif value is not None and key in ProviderConfig.model_fields:
            entry[key] = value
    providers[provider_id] = entry
    return providers


def mask_provider_keys(settings_view: dict[str, Any]) -> dict[str, Any]:
    """Never echo stored credentials back to the Mini App.

    Provider keys become an ``api_key_set`` flag; MCP header and env values (the same
    values the redactor masks everywhere else) are shown as the mask and, when sent back
    unchanged, keep their stored value (see :func:`restore_masked_mcp`).
    """
    for entry in (settings_view.get("providers") or {}).values():
        entry["api_key_set"] = bool(entry.get("api_key"))
        entry["api_key"] = ""
    for server in ((settings_view.get("mcp") or {}).get("servers") or {}).values():
        for section in ("headers", "env"):
            values = server.get(section)
            if isinstance(values, dict):
                server[section] = {k: (redact.MASK if v else v) for k, v in values.items()}
    asr = settings_view.get("asr") or {}
    if isinstance(asr, dict):
        asr["api_key_set"] = bool(asr.get("api_key"))
        asr["api_key"] = ""
    for hook in (settings_view.get("webhooks") or {}).values():
        if isinstance(hook, dict):
            hook["secret_set"] = bool(hook.get("secret"))
            hook["secret"] = ""
    # The kinds a provider can be added as by hand. A native one is not: it stands for a vendor's own
    # client, there are exactly three, and the first chat put on one writes it.
    settings_view["provider_kinds"] = [kind for kind in PROVIDER_KINDS if kind != "native"]
    return settings_view


def restore_masked_secrets(current: dict[str, Any], dumped: dict[str, Any]) -> None:
    """An empty or masked secret sent back by the Mini App means "keep what is stored"."""
    asr = dumped.get("asr")
    if isinstance(asr, dict) and not asr.get("api_key") and "api_key" in asr:
        asr["api_key"] = (current.get("asr") or {}).get("api_key", "")
    hooks = dumped.get("webhooks")
    if isinstance(hooks, dict):
        for name, hook in hooks.items():
            if isinstance(hook, dict) and not hook.get("secret") and "secret" in hook:
                hook["secret"] = ((current.get("webhooks") or {}).get(name) or {}).get("secret", "")


def restore_masked_mcp(current: dict[str, Any], patch: dict[str, Any]) -> None:
    """A masked MCP header/env value sent back by the Mini App means "keep what is stored"."""
    stored = ((current.get("mcp") or {}).get("servers") or {})
    for name, server in ((patch.get("servers") or {}).items()):
        if not isinstance(server, dict):
            continue
        for section in ("headers", "env"):
            values = server.get(section)
            if not isinstance(values, dict):
                continue
            kept = (stored.get(name) or {}).get(section) or {}
            for key, value in list(values.items()):
                if value == redact.MASK:
                    if key in kept:
                        values[key] = kept[key]
                    else:
                        del values[key]


def _deep_merge(base: Any, patch: dict[str, Any]) -> dict[str, Any]:
    out = dict(base) if isinstance(base, dict) else {}
    for key, value in patch.items():
        out[key] = _deep_merge(out.get(key, {}), value) if isinstance(value, dict) and isinstance(out.get(key), dict) else value
    return out


WEBHOOK_MAX_BYTES = 2 * 1024 * 1024

GZIP_MIN_BYTES = 1024
"""Responses smaller than this go out as they are: compressing them costs more than it saves."""

EVENT_TYPES_MAX = 32
"""Types or prefixes one ``/api/events`` request may name; a real client names a handful."""
EVENT_TYPE_RE = re.compile(r"^[a-z_]+(\.[a-z_]+)*\.?$")

MAX_TRANSCRIPT_PAGE = 2000
"""Turns one request may ask for. Beyond this a client is asking for a session, not a page."""

FILE_SEARCH_SKIP = frozenset({".git", "__pycache__", "node_modules", ".venv", ".mypy_cache", ".ruff_cache", ".pytest_cache"})
"""Folders the explorer never shows and neither search walks into; the tree hides the same names."""

FILE_SEARCH_MAX_ENTRIES = 20_000
"""Paths one name search may look at. A tree larger than this answers from its first part of it, and says so."""

FILE_SEARCH_MAX_RESULTS = 200
"""Hits one search answers with. The box that asks is a filter, not a report."""

FILE_SEARCH_BUDGET_SECONDS = 0.2
"""Wall-clock one name search may spend. It answers a key press, so a slow disk truncates rather than waits."""

FILE_GREP_BUDGET_SECONDS = 1.0
"""Wall-clock one content search may spend: reading files is the slower of the two, and still bounded."""

FILE_GREP_MAX_FILESIZE = "1M"
"""Files larger than this are not read for a snippet — as ripgrep spells a size."""

FILE_GREP_MAX_COLUMNS = 300
"""How much of a matching line comes back. A minified bundle is one line and nobody wants all of it."""

FILE_SEARCH_WORKERS = 4
"""Threads the two searches share. Their own pool, because a filter box typed into over a large tree
would otherwise park one of the process's general-purpose threads per key press."""

FILE_SEARCH_WATCH_TICK_SECONDS = 0.02
"""How often the watchdog over a search subprocess looks at its budget and at the caller's flag."""


_search_threads: ThreadPoolExecutor | None = None


def _search_pool() -> ThreadPoolExecutor:
    """The searches' own small pool, made on first use.

    Nothing else runs on it: a search that overruns can only ever queue behind another search, never
    behind — or in front of — the rest of the process's blocking work.
    """
    global _search_threads
    if _search_threads is None:
        _search_threads = ThreadPoolExecutor(max_workers=FILE_SEARCH_WORKERS, thread_name_prefix="file-search")
    return _search_threads


def _end_search(process: subprocess.Popen[str]) -> None:
    """End a search's ripgrep, and anything it started, at once.

    The pipe the reader waits on is held open by every process that inherited it, so killing only
    the one that was started can leave the read blocked on a child of it. The searches give their
    subprocess a session of its own precisely so that the whole of it can be ended here.
    """
    try:
        end_tree(process.pid, hard=True)
    except (OSError, ValueError):
        pass
    process.kill()


def _kill_after(process: subprocess.Popen[str], budget: float, cancel: threading.Event | None) -> Callable[[], None]:
    """Kill ``process`` once ``budget`` is spent or ``cancel`` is raised; the returned call ends the watch.

    A search that matches nothing writes no line at all, so the reader blocks in the pipe and no
    deadline inside the loop around it is ever reached. The bound has to sit on the process rather
    than on the loop: killing it ends the read by EOF, and the loop's own truncation logic then runs
    exactly as it does when a bound on results or entries is the one that was hit.
    """
    done = threading.Event()

    def watch() -> None:
        end = time.monotonic() + budget
        while not done.wait(FILE_SEARCH_WATCH_TICK_SECONDS):
            if time.monotonic() >= end or (cancel is not None and cancel.is_set()):
                _end_search(process)
                return

    threading.Thread(target=watch, name="file-search-watchdog", daemon=True).start()
    return done.set


async def _run_search(work: Callable[..., Any], *args: Any) -> Any:
    """Run one blocking search on the searches' own pool and stop it when the caller gives up.

    A thread cannot be cancelled, but it can be told: the flag handed to the search ends its walk at
    the next entry and kills its ripgrep within a tick, so a browser that moved on does not leave a
    tree walk running behind it.
    """
    cancel = threading.Event()
    loop = asyncio.get_running_loop()
    try:
        return await loop.run_in_executor(_search_pool(), work, *args, cancel)
    except asyncio.CancelledError:
        cancel.set()
        raise


_TOOL_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Self-development", ("Self", "LearningReport")),
    ("Agents & peers", ("SubAgent", "SpawnAgent", "AskPeer", "PeerList", "SendMessageToThread")),
    ("Scheduling & board", ("Schedule", "Board", "Intent", "StaySilent", "Loop")),
    ("Services", ("Service",)),
    ("MCP", ("Mcp",)),
    ("Memory & history", ("Remember", "Recall", "Forget", "History", "Skill")),
    ("Web", ("Web",)),
    ("Files & shell", ("Exec", "Job", "Read", "Write", "AppendFile", "FinalizeFile", "Edit", "Find", "Search", "SendFile", "AttachMedia", "ImageView", "DocView", "Verify")),
)


def _tool_group(name: str) -> str:
    for group, prefixes in _TOOL_GROUPS:
        if any(name.startswith(p) for p in prefixes):
            return group
    return "Other"


class TerminalCreateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    env: Literal["container", "host"]
    owner_kind: Literal["session", "staff", "project", "free"]
    owner_id: str | None = Field(default=None, max_length=128)
    project_id: str | None = Field(default=None, max_length=128)
    cwd: str | None = Field(default=None, max_length=4096)
    title: str = Field(default="", max_length=200)
    sandbox: bool = False
    cols: int = Field(default=80, ge=20, le=500)
    rows: int = Field(default=24, ge=4, le=300)
    confirm: bool = False
    """The operator's yes to "the machine already runs as many terminals as the cap allows"."""


class TerminalPatchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str | None = Field(default=None, max_length=200)
    owner_kind: Literal["session", "staff", "project", "free"] | None = None
    owner_id: str | None = Field(default=None, max_length=128)


class TerminalSignalBody(BaseModel):
    signal: Literal["INT", "TERM", "HUP", "KILL", "QUIT", "TSTP", "CONT", "WINCH", "USR1", "USR2"]


class TerminalKeyboardBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    owner: Literal["auto", "human"]
    """``auto`` gives the keyboard back, so the messages that wait for a person to stop typing go in
    now; ``human`` holds it. Handing it to the agent is the agent's own business, not a button's."""


class TerminalTicketBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    read_only: bool = False


class TerminalDaemonUpdateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm: bool = False


class TerminalSocket:
    """The framework's WebSocket as the terminal relay's ``FrameSocket``."""

    def __init__(self, websocket: WebSocket) -> None:
        self.websocket = websocket

    async def receive(self) -> bytes | str | None:
        try:
            message = await self.websocket.receive()
        except (WebSocketDisconnect, RuntimeError):
            return None
        if message["type"] == "websocket.disconnect":
            return None
        if message.get("bytes") is not None:
            return bytes(message["bytes"])
        return str(message.get("text") or "")

    async def send(self, frame: bytes) -> None:
        try:
            await self.websocket.send_bytes(frame)
        except (WebSocketDisconnect, RuntimeError, OSError) as exc:
            raise SocketGone(str(exc)) from None

    async def close(self, code: int, reason: str = "") -> None:
        with suppress(WebSocketDisconnect, RuntimeError, OSError):
            await self.websocket.close(code, reason)


class TerminalRestartBody(BaseModel):
    sandbox: bool | None = None
    confirm: bool = False


class PetReactionBody(BaseModel):
    preset: str = Field(min_length=1, max_length=120)
    event: str = Field(min_length=1, max_length=60, pattern=r"^[a-z_ ]+$")
    lang: Literal["en", "ru"] = "ru"


def direct_usage_booking(manager: Any) -> Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]:
    """Booking of a call that bypassed the bot: at the bill its upstream stated, else at the price table."""

    async def book(body: dict[str, Any]) -> dict[str, Any]:
        provider_id = str(body.get("provider_id") or "")
        model = str(body.get("model") or "")
        if not provider_id or not model:
            raise HTTPException(422, "provider_id and model are required")
        tokens = {k: int(body.get(k) or 0) for k in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_creation_input_tokens", "reasoning_tokens")}
        cost: float | None = None
        try:
            endpoint = manager.providers.get(provider_id).endpoint
            pricing = endpoint.pricing_for(model)
            # A prepaid plan's call spends its allowance, not money, however it reached the plan.
            plan = endpoint.plan_for(model)
            cost = 0.0 if plan else pricing.cost(tokens) if pricing is not None else None
            stated = body.get("cost_usd")
            if not plan and isinstance(stated, int | float) and not isinstance(stated, bool) and stated >= 0:
                # What was really charged, as a run's own calls are booked. The table is typed by hand.
                cost = float(stated)
        except KeyError:
            cost = None
        await manager.usage.record(
            UsageRecord(provider_id=provider_id, model=model, purpose="direct", raw=dict(body), normalized={**tokens, "cost_usd": cost}, cost_usd=cost, duration_ms=int(body.get("duration_ms") or 0), run_id=None, session_id=None)
        )
        return {"recorded": True, "cost_usd": cost}

    return book


def build_app(app: Application, api_token: str) -> FastAPI:
    dependency_planner = DependencyPlanner(app)
    prompt_change_planner = PromptChangePlanner(app)
    research = api_research.Research(app)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        await research.start()
        calendar_stop = asyncio.Event()
        calendar_db = getattr(app, "db", None)
        calendar_task = asyncio.create_task(sync_loop(CalendarStore(calendar_db), calendar_stop, getattr(getattr(app, "settings", None), "secrets_dir", None))) if isinstance(calendar_db, Database) else None
        try:
            yield
        finally:
            if calendar_task is not None:
                calendar_stop.set()
                await calendar_task
            await research.close()
            await dependency_planner.close()
            await prompt_change_planner.close()

    api = FastAPI(title="Daedalus", docs_url=None, redoc_url=None, lifespan=lifespan)
    # The branch and the repository of chats working in a folder on the other side of the terminal
    # bridge, served from memory to the session detail's poll and read again in the background.
    host_heads = api.state.host_heads = HostHeads(lambda: app.extensions.get("terminals"))
    # A session page is JSON and compresses about fivefold; over a phone connection that is the
    # difference the operator feels. The event stream is excluded by content type, so a token
    # still leaves the process the moment it arrives.
    api.add_middleware(GZipMiddleware, minimum_size=GZIP_MIN_BYTES)
    # Each socket's own message cap; the server's is the largest of them (server_config).
    api.add_middleware(SocketLimits)
    # A cookie the browser attached on a neighbour's behalf is no credential. The door's own requests
    # pass it untouched: nothing there reads the cookie.
    api.add_middleware(CookieOriginGuard, cookies=(SESSION_COOKIE, REMOTE_COOKIE), settings=app.settings)

    # The desktop launcher gives each start of the supervisor an id, and the bot inherits it. Echoing
    # it on the answers to /app and /app/ — what the launcher's health check asks for — is how the
    # launcher tells this process's answer from one by a stack a crashed launcher left running on the
    # same port. It is a random value per start, not a secret.
    boot_id = app.settings.boot_id

    @api.middleware("http")
    async def shared_dialog_pages_stay_out_of_indexes(request: Request, call_next: Any) -> Any:
        # The address bar ends on /app/c/<slug>, which is the app shell. The shell is a static file,
        # so the noindex has to be added on the way out; the dialog itself is fetched separately.
        response = await call_next(request)
        # Only on the two answers the launcher's health check reads (/app, and /app/ it redirects to).
        # Nothing public carries it — the shared pages under /c/, /s/ and /app/c/ are read by people
        # outside, who have no use for when the stack restarted.
        if boot_id and request.url.path in ("/app", "/app/"):
            response.headers["X-Daedalus-Boot"] = boot_id
        if request.url.path.startswith("/app/c/"):
            response.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive"
            response.headers["Cache-Control"] = "no-store"
        return response

    @api.exception_handler(TerminalError)
    async def terminal_refusal(_: Request, exc: TerminalError) -> JSONResponse:
        # ``detail`` stays the sentence the app already shows for any refusal; ``code`` and the
        # details beside it are what a screen that acts on the refusal reads (the cap's confirmation).
        return JSONResponse({"detail": exc.message, "code": exc.code, **exc.details}, status_code=exc.status)

    @api.exception_handler(SettingRefusal)
    async def setting_refusal(_: Request, exc: SettingRefusal) -> JSONResponse:
        return JSONResponse({"detail": exc.detail, "setting": exc.setting.as_dict()}, status_code=exc.status_code, headers=exc.headers)

    @api.exception_handler(SettingProblem)
    async def setting_problem(_: Request, exc: SettingProblem) -> JSONResponse:
        # A refusal a route did not catch is still a refusal, not a crash: 409 with the way to the row.
        return JSONResponse({"detail": str(exc), "setting": exc.setting.as_dict()}, status_code=409)

    @api.exception_handler(LLMError)
    async def provider_refusal(_: Request, exc: LLMError) -> JSONResponse:
        answer = model_refusal(exc)
        body: dict[str, Any] = {"detail": answer.detail}
        if isinstance(answer, SettingRefusal):
            body["setting"] = answer.setting.as_dict()
        return JSONResponse(body, status_code=answer.status_code)

    manager = app.manager
    assert manager is not None
    settings = app.settings
    # The manager resolved this on the way up; resolving it again here costs nothing and keeps the
    # routes buildable around a stand-in manager (the auth tests build the app without one).
    caps = getattr(manager, "capabilities", None) or capabilities.resolve(settings, app.config)
    # The installer is the application's, so that an install outlives the request that started it.
    # A stand-in application built by a test that cares about something else gets one of its own
    # rather than a missing attribute in the middle of an unrelated route.
    installer = getattr(app, "components", None) or component_install.Installer(settings)
    secret_cache: dict[str, bytes] = {}
    secret_lock = asyncio.Lock()

    async def session_secret() -> bytes:
        """What signs the browser's session cookie.

        The API token, so that rotating it invalidates every cookie, plus a secret minted once for
        this installation, so that the token alone is not enough to forge one. Not the bot token:
        an installation without Telegram has none, and its cookies must still mean something.
        """
        async with secret_lock:  # two first requests at once must not mint two secrets
            if "value" not in secret_cache:
                stored = await app.db.kv_get("session_secret")
                if not stored:
                    stored = secrets.token_urlsafe(32)
                    await app.db.kv_set("session_secret", stored)
                secret_cache["value"] = hashlib.sha256(f"session:{api_token}:{stored}".encode()).digest()
            return secret_cache["value"]

    async def revoke_sessions() -> None:
        """Every browser session ends at once: a new secret signs the cookies from here on, and the
        side panels' tokens stop with them."""
        async with secret_lock:
            await app.db.kv_set("session_secret", secrets.token_urlsafe(32))
            secret_cache.clear()
        grants = app.extensions.get("browser_panel")
        if grants is not None:
            await grants.revoke_all()

    def over_https(request: Request) -> bool:
        """Whether the browser reached us over TLS.

        A cookie marked secure is never sent back over plain http, which is exactly how the app is
        opened on the machine itself; marking it unconditionally locks that case out. TLS is either
        on this connection or on the proxy the public address names; a forwarded-proto header is not
        consulted, because any client can send one.
        """
        return request.url.scheme == "https" or settings.miniapp_public_url.lower().startswith("https://")

    async def sign_in(response: Response, request: Request) -> None:
        if api_remote_access.came_remotely(request):
            # A browser outside holds the remote session's cookie and nothing more: the window's cookie lasts
            # thirty days, outlives the switch and the remote session's end, and is nothing a phone should carry.
            return
        response.set_cookie(
            SESSION_COOKIE,
            session_cookie_value(await session_secret(), settings.owner_user_id),
            max_age=SESSION_TTL,
            httponly=True,
            secure=over_https(request),
            samesite="lax",
            path="/",
        )

    async def owner_socket(websocket: WebSocket) -> bool:
        """Whether a WebSocket carries the owner's cookie, which is the only credential a socket has: the
        remote session's through the remote door, the window's everywhere else."""
        if websocket.scope.get(api_remote_access.SCOPE_KEY):
            remote = app.extensions.get(api_remote_access.EXTENSION_KEY)
            return remote is not None and (await remote.store.session(websocket.cookies.get(REMOTE_COOKIE))) is not None
        value = websocket.cookies.get(SESSION_COOKIE)
        return bool(value) and verify_session_cookie(await session_secret(), value or "") == settings.owner_user_id

    async def auth(request: Request) -> dict[str, Any]:
        # Through the remote door the remote session's cookie is the one credential there is: the door took
        # every other one off the request, and nothing below may stand in for it (``api_remote_access``).
        if api_remote_access.came_remotely(request):
            remote = app.extensions.get(api_remote_access.EXTENSION_KEY)
            who = await remote.who(request) if remote is not None else None
            if who is None:
                raise HTTPException(401, "authentication required")
            return who
        # The side panel's door checked its token and that this route is one the panel may reach, for
        # a conversation in the operator's Chrome; a client cannot set the scope key itself, and a
        # panel token presented anywhere else is never read here (``api_panel``).
        panel = request.scope.get(api_panel.SCOPE_KEY)
        if isinstance(panel, dict):
            return {"user_id": settings.owner_user_id, "via": "panel", **panel}
        # A terminal's credential, likewise checked by its own door, with the route and the session's
        # scope, before this runs; the routes it does not open never get here (``daedalus.remote.door``).
        device = request.scope.get(remote_door.SCOPE_KEY)
        if isinstance(device, dict):
            return {"user_id": settings.owner_user_id, "via": "device", **device}
        # A live link's visitor, checked by its door with the route and the session before this runs; the
        # routes the link does not open never get here (``api_session_share``). The visitor acts as the
        # operator in that one session, which is what the link was made to hand over.
        shared = request.scope.get(api_session_share.SCOPE_KEY)
        if isinstance(shared, dict):
            return {"user_id": settings.owner_user_id, "via": "share", **shared}
        header = request.headers.get("authorization", "")
        if header.startswith("tma "):
            if not settings.telegram_bot_token:
                raise HTTPException(401, "this installation has no Telegram bot")
            try:
                data = validate_init_data(header[4:], settings.telegram_bot_token)
            except ValueError as exc:
                raise HTTPException(401, f"invalid initData: {exc}") from exc
            user = data.get("user") or {}
            if int(user.get("id", 0)) != settings.owner_user_id:
                raise HTTPException(403, "not the owner")
            return {"user_id": settings.owner_user_id, "via": "telegram"}
        token = request.headers.get("x-daedalus-token")
        if not token and request.url.path.endswith("/download"):
            token = request.query_params.get("token")  # browser navigation cannot set headers
        if token and secrets.compare_digest(token, api_token):
            return {"user_id": settings.owner_user_id, "via": "token"}
        # A browser that paired or used Telegram's widget (and gave the two-factor code, when that is on) holds a signed cookie.
        cookie = request.cookies.get(SESSION_COOKIE)
        if cookie and verify_session_cookie(await session_secret(), cookie) == settings.owner_user_id:
            return {"user_id": settings.owner_user_id, "via": "cookie"}
        raise HTTPException(401, "authentication required")

    def visitor_mark(who: dict[str, Any]) -> dict[str, str] | None:
        """The mark a live link's visitor puts on what they send, so the chat says who wrote it."""
        if who.get("via") != "share":
            return None
        return {"share": str(who.get("share") or ""), "name": str(who.get("name") or "")}

    def visit(who: dict[str, Any]) -> AbstractContextManager[None]:
        """Marks what a request starts as a live link's visitor's turn, for that link's policy and spend."""
        return share_turns.visiting(str(who.get("share") or "")) if who.get("via") == "share" else nullcontext()

    def front_of(who: dict[str, Any]) -> str:
        """The front an answer, a grant or a message came through, as the events record it: a
        terminal's credential is the terminal client, every other way in is the app."""
        return "cli" if who.get("via") == "device" else "app"

    # -- auth: the site outside Telegram ---------------------------------------------

    bot_username: dict[str, str] = {}

    async def _bot_username() -> str | None:
        """The bot whose Login Widget vouches for the operator; None when there is none to ask."""
        if bot_username.get("name"):
            return bot_username["name"]
        front = app.front
        if front is None or getattr(front, "bot", None) is None:
            return None
        try:
            me = await front.bot.get_me()
        except Exception:  # noqa: BLE001 — an unreachable bot is one way in missing, not a broken login page
            logger.warning("could not read the bot's username", exc_info=True)
            return None
        bot_username["name"] = str(me.username or "")
        return bot_username["name"] or None

    gate = api_two_factor.register(api, app, auth, session_secret=session_secret, sign_in=sign_in, over_https=over_https)
    api_remote_access.register(api, app, auth, gate=gate, over_https=over_https)

    @api.get("/api/auth/config")
    async def auth_config(request: Request) -> dict[str, Any]:
        """What the login page needs: which ways in this installation actually has, and whether this
        browser is past the first of them and owes the two-factor code."""
        username = await _bot_username()
        return {
            "telegram": {"bot_username": username} if username else None,
            "pairing": await pairing.outstanding(app.db) > 0,
            "second_factor": await gate.pending(request) is not None and await gate.store.enabled(),
            # From outside the one way in is the app password with a code; the login page shows only that.
            "remote": api_remote_access.came_remotely(request),
        }

    @api.post("/api/auth/telegram")
    async def auth_telegram(body: dict[str, Any], request: Request, response: JSONResponse) -> dict[str, Any]:
        """Telegram's Login Widget result: verified with the bot token, accepted only for the owner, answered with a session cookie."""
        if not settings.telegram_bot_token:
            raise HTTPException(503, "this installation has no Telegram bot")
        try:
            fields = validate_login_widget(body, settings.telegram_bot_token)
        except ValueError as exc:
            raise HTTPException(401, f"login refused: {exc}") from exc
        if int(fields.get("id", 0)) != settings.owner_user_id:
            raise HTTPException(403, "not the owner")
        if not await gate.admit(response, request):
            return {"ok": True, "second_factor": True}
        return {"ok": True, "user_id": settings.owner_user_id, "name": fields.get("first_name")}

    @api.get("/api/auth/pair")
    async def auth_pair(code: str, request: Request) -> RedirectResponse:
        """A pairing link: spend the code, hand the browser a session cookie and open the app."""
        redeemed = await pairing.redeem(app.db, code, state_dir=settings.state_dir)
        if redeemed is None:
            # A spent link still lands on the app: a browser that paired with it earlier is signed in
            # already, and one that is not sees the login page say why.
            return RedirectResponse("/app/?pairing=spent", status_code=303)
        response = RedirectResponse("/app/", status_code=303)
        # Either way the app opens: signed in, or on the login page asking for the code.
        await gate.admit(response, request, exempt=redeemed.for_window)
        return response

    @api.post("/api/auth/sessions/revoke")
    async def auth_revoke(request: Request, response: JSONResponse, who: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Sign out everywhere: every cookie issued so far stops working, this browser gets a fresh one."""
        await revoke_sessions()
        if who.get("via") == "cookie":
            await sign_in(response, request)
        return {"ok": True}

    @api.get("/api/auth/me")
    async def auth_me(who: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        return {"user_id": who["user_id"], "via": who.get("via", "token")}

    @api.post("/api/auth/logout")
    async def auth_logout(response: JSONResponse) -> dict[str, Any]:
        response.delete_cookie(SESSION_COOKIE, path="/")
        response.delete_cookie(api_two_factor.PENDING_COOKIE, path="/")
        return {"ok": True}

    # The projects, their folders, brief and journal: their own module, which the features built
    # on projects extend rather than this file.
    from daedalus.extensions.api_orchestrator_domain import (
        install_routes,  # Lazy: route composition follows the authentication dependency.
    )

    install_routes(api, app, auth)
    # Settings → Approvals: the action categories, their levels and the review's decision log.
    api_action_rules.register(api, app, auth)
    api_attempt_diagnostics.register(api, app, auth)
    api_board.register(api, app, auth)
    api_mcp.register(api, app, auth)
    api_capacity.register(api, app, auth)
    api_comparisons.install_routes(api, app, auth)
    api_explorations.register(api, app, auth)
    api_ci.install_routes(api, app, auth)
    api_control.register(api, app, auth)
    api_coordinator_authority.register(api, app, auth)
    api_projects.register(api, app, auth)
    # The sidebar's groups of projects and chats.
    api_groups.register(api, app, auth)
    api_project_start.register(api, app, auth)
    api_project_approvals.register(api, app, auth)
    api_folder_browser.register(api, app, auth)
    # Moving a folder between the container and the host, as a background job.
    api_folder_move.register(api, app, auth)
    api_session_import.register(api, app, auth)
    # A chat's prompt coach: the window the composer opens, and the prompt it saved.
    api_prompt_coach.register(api, app, auth)
    # A chat's side question (/btw): asked from the composer, answered in a window beside the chat.
    api_btw.register(api, app, auth)
    api_research.register(api, app, auth, research)
    api_guest.register(api, app, auth)
    api_agent_talk.register(api, app, auth)
    api_contacts.register(api, app, auth)
    # One conversation over an agent link, either way, as a zip or as a note in its chat.
    api_link_export.register(api, app, auth)
    api_link_flows.register(api, app, auth)
    api_session_goal.register(api, app, auth)
    api_user_style.register(api, app, auth)
    api_goal_budget.register(api, app, auth)
    api_provider_holds.register(api, app, auth)
    # Settings → Subscription accounts: several accounts per subscription, the default, the fallover.
    api_subscription_accounts.register(api, app, auth)
    # Native mode: what each vendor's own client is ready for, the client-or-direct choice, and the
    # door a client's tool relay calls this chat's tools through.
    api_native.register(api, app, auth)
    api_knowledge.register(api, app, auth)
    api_recurring.register(api, app, auth)
    api_resource_profiles.register(api, app, auth)
    api_project_environment.register(api, app, auth)
    # The Memory screen: records by category and topic, merges, the tidying's suggestions, undo.
    api_memory.register(api, app, auth)
    api_runtime.register(api, app, auth)
    api_runtime_handoff.register(api, app, auth)
    api_secrets.register(api, app, auth)
    # The card under an agent's settings change: what it proposes, and the operator's Apply or Reject.
    api_settings_changes.register(api, app, auth)
    api_update_drains.register(api, app, auth)
    api_lifecycle.register(api, app, auth)
    api_staff_reports.register(api, app, auth)
    api_workflows.register(api, app, auth)
    api_workspace_archive.register(api, app, auth)
    # How much disk each workspace takes, and the operator's clean-up of it.
    api_disk.register(api, app, auth)
    # The site icons beside a rich answer's citations and sources, fetched once by the host and kept.
    api_favicon.register(api, app, auth)
    # A card's picture in a rich answer, fetched by the host so the browser never calls an address the model wrote.
    api_card_image.register(api, app, auth)
    api_plugins.register(api, app, auth)
    api_skill_quality.register(api, app, auth)
    api_integrations.register(api, app, auth)
    api_issue_sync.register(api, app, auth)
    # The command-line agents: the Harnesses screen and the hiring form's catalog.
    api_harnesses.register(api, app, auth)
    # One staff member's session as its runtime sees it: the staff view's reads.
    api_staff.register(api, app, auth)
    # A chat's own working-tree changes: its Changes tab's list, diff, revert and commit.
    api_session_changes.register(api, app, auth)
    # The worker worktrees in a project's folders: the list to clean up from, and the safe removal.
    api_worktrees.register(api, app, auth)
    # What the agents of a project said to each other, and their tools' direct route from a launch.
    api_agent_messages.register(api, app, auth)
    # The files orchestration keeps by handle: the cards a chat draws, their bytes, the audit.
    api_files.register(api, app, auth)
    # The operator's custom pages: their list and management, their storage, and the pages at /pages/<slug>/.
    api_pages.register(api, app, auth, sign_in=sign_in, owner_socket=owner_socket, session_cookie=SESSION_COOKIE)
    # The widgets agents put into answers: the values each keeps, and a widget made a custom page.
    api_widgets.register(api, app, auth)
    # The operator's own file manager on a folder or a file of the agent's, natively and on this machine only.
    api_reveal.register(api, app, auth)
    api_public_address.register(api, app, auth, door_config=lambda door: server_config(door, lifespan="off"))
    if isinstance(getattr(app, "db", None), Database):
        # The calendar, its connected accounts and the planner's tasks.
        api_calendar.register(api, app, auth)
        # Meeting notes from a recording, whose action items become a calendar entry.
        api_meetings.register(api, app, auth)
        if getattr(app, "manager", None) is not None:
            # The Notes tab: a chat's notes and its project's, with the files they show.
            api_notes.register(api, app, auth)
            # The Atlas mode: drops, the wiki, the raw bytes, the graph and the hygiene; and its Telegram source.
            api_atlas.register(api, app, auth)
            api_atlas_telegram.register(api, app, auth)
            # What the assistant does by itself between requests: its journal with undo, its runs, "think now".
            api_atlas_life.register(api, app, auth)
            # The Archivist's chat: its one session, made the first time, and a fresh one on request.
            api_atlas_chat.register(api, app, auth)
            # Atlas speaking first: Today's brief, its suggestions and their answers.
            api_atlas_today.register(api, app, auth)
            # A set of pages and sources proposed for removal, carried out only by the operator's press.
            api_atlas_removal.register(api, app, auth)
            # Artifacts: a chat's and its project's typed, versioned files (pages and designs), and
            # the door's answers under /a/.
            api_artifacts.register(api, app, auth)
            # Their comment threads, and a comment sent on to the chat that works on the artifact.
            api_artifact_comments.register(api, app, auth)
            # Their public links, and what a link shows under /share/ to anyone who holds it.
            api_artifact_shares.register(api, app, auth)
    # The agent's browser: its groups, the live view's ticket and socket, control, the audit.
    api_browsers.register(api, app, auth)
    # The operator's own Chrome: its card, a conversation's switch, and a server's pairing and relay.
    api_browser_user.register(api, app, auth)
    api_remote_relay.register(api, app, auth)
    # The operator's own desktop, natively: the Computer control's state, its grant, Stop and Resume.
    api_computer.register(api, app, auth)

    # -- staff: the named members of a project's team ------------------------------------------

    def staff_row(member: Staff, live: Any, sessions: int, health: dict[str, Any] | None = None,
                  conditions: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        queue = getattr(app.extensions.get("staff"), "queue", None)
        # What the member waits to start, each with why: "queued" alone is the question the
        # operator would then have to ask.
        queued = queue.waiting_for(member.id) if queue is not None else []
        return {**member.view(), "live": live.view() if live is not None else None, "status": live.status if live is not None else "off",
                "sessions": sessions, "queued": queued, "health": health, "conditions": conditions or []}

    async def staff_conditions(member: Staff, live: Any) -> list[dict[str, Any]]:
        """The steps of the member's newest attempt, each with why it stands where it does. Read from
        the last session when none is live: a member the host stopped is exactly the one whose card
        must say at which step and why, and that member has no live session left."""
        session = live or next(iter(await manager.staff.sessions(member.id, limit=1)), None)
        if session is None:
            return []
        found = await member_conditions.load(manager.db, staff_session_id=session.id, session_status=session.status,
                                             session_status_at=session.status_at, end_reason=session.end_reason)
        return [c.view() for c in found]

    async def staff_health(member: Staff, session: Any) -> dict[str, Any] | None:
        """Whether the host still hears a working member, for its card; nothing without a live session."""
        team = app.extensions.get("staff")
        if session is None or team is None or not hasattr(team, "health"):
            return None
        return (await team.health(LiveSession(member, session))).view()  # type: ignore[no-any-return]

    def team_or_503() -> Any:
        team = app.extensions.get("staff")
        if team is None:
            raise HTTPException(503, "the staff runtime is not running")
        return team

    async def team_call(call: Awaitable[Any]) -> Any:
        """A team operation with its refusals as the HTTP answers the app shows as they are."""
        try:
            return await call
        except KeyError as exc:
            raise HTTPException(404, f"no such {exc.args[0] if exc.args else 'thing'}") from exc
        except StaffBusy as exc:
            raise HTTPException(409, str(exc)) from exc
        except StaffError as exc:
            raise HTTPException(409 if type(exc).__name__ == "AlreadyAnswered" else 400, str(exc)) from exc

    async def staff_project(project_id: str) -> Project:
        project = await manager.projects.get(project_id)
        if project is None:
            raise HTTPException(404, "no such project")
        return project

    async def staff_member(staff_id: str) -> Staff:
        member = await manager.staff.get(staff_id)
        if member is None:
            raise HTTPException(404, "no such staff member")
        return member

    async def staff_changed(member: Staff, change: str) -> None:
        # The team page of another window, and later the orchestrator, learn of it from the stream.
        await manager.bus.publish("project.changed", {"change": change, "actor": "operator"}, project_id=member.project_id, staff_id=member.id)

    @api.get("/api/projects/{project_id}/staff")
    async def list_staff(project_id: str, archived: bool = False, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """The team, with each member's live session, and what the hiring form offers for Daedalus staff.

        The personas and presets travel with the team because nothing else serves the personas, and a
        form that has to wait on three requests before it can draw a choice is a form drawn twice.
        What the command-line agents offer is the harness catalog's, asked for separately.
        """
        project = await staff_project(project_id)
        members = await manager.staff.list(project_id, archived=archived)
        live = await manager.staff.live_sessions(project_id)
        counts = await manager.staff.session_counts(project_id)
        presets = manager.config.presets
        default = manager.config.default_preset()
        orchestrator = project.settings.orchestrator
        return {
            "project": {
                "id": project.id,
                "name": project.name,
                "ephemeral": project.settings.ephemeral,
                "system": project.settings.system,
                "default_env": project.settings.default_env or manager.projects.local_env,
                "local_env": manager.projects.local_env,
                "concurrency": orchestrator.concurrency,
                "concurrency_cap": orchestrator.concurrency_cap,
                "orchestrator": orchestrator.enabled,
                "folders": [{"id": f.id, "path": str(f.path), "label": f.label, "env": f.env, "is_git": f.is_git, "readonly": f.readonly} for f in project.folders],
            },
            "staff": [staff_row(m, live.get(m.id), counts.get(m.id, 0), await staff_health(m, live.get(m.id)),
                                await staff_conditions(m, live.get(m.id))) for m in members],
            "queue": queue.queue(project_id) if (queue := getattr(app.extensions.get("staff"), "queue", None)) is not None else [],
            "editing": await board.project_view(project) if (board := app.extensions.get("edit_board")) is not None else [],
            "counts": {"staff": sum(1 for m in members if m.active), "working": sum(1 for s in live.values() if s.status in ACTIVE_STATUSES)},
            "choices": {
                "harnesses": list(HARNESSES),
                "personas": manager.staff.personas(),
                "presets": [{"id": pid, "label": preset.display(pid)} for pid, preset in presets.items()],
                "default_preset": default[0] if default else "",
                "coordinator_default_preset": manager.config.orchestrator_preset() or "",
            },
        }

    @api.post("/api/projects/{project_id}/staff", status_code=201)
    async def hire_staff(project_id: str, body: HireBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        project = await staff_project(project_id)
        harness_manager = app.extensions.get("harness")
        if body.harness != "daedalus" and harness_manager is not None and body.harness in CAPABILITIES:
            # A CLI the last check found missing (or of a major Daedalus cannot run) is refused here
            # rather than at the first launch, where the orchestrator would be the one to find out.
            problem = await harness_manager.hire_problem(body.env or project.settings.default_env or manager.projects.local_env, body.harness)
            if problem:
                raise HTTPException(400, problem)
        isolation = body.isolation
        if isolation is None:
            folder = project.folder(body.folder_id) if body.folder_id else (project.folders[0] if project.folders else None)
            isolation = "worktree" if folder is not None and folder.is_git and not folder.readonly else "shared"
        try:
            member = await manager.staff.hire(
                project_id,
                name=body.name, role=body.role, harness=body.harness, agent=body.agent, model=body.model, effort=body.effort,
                permission_mode=body.permission_mode, env=body.env, folder_id=body.folder_id or None, isolation=isolation,
                instructions=body.instructions, one_off=body.one_off, color=body.color, created_by="operator",
            )
        except StaffError as exc:
            raise HTTPException(400, str(exc)) from exc
        await staff_changed(member, "staff.hired")
        row = staff_row(member, None, 0)
        warn_of = getattr(harness_manager, "hire_warning", None) if body.harness != "daedalus" else None
        row["warning"] = str(await warn_of(body.env or project.settings.default_env or manager.projects.local_env, body.harness) or "") if warn_of is not None and body.harness in CAPABILITIES else ""
        return row

    @api.get("/api/staff/{staff_id}")
    async def get_staff(staff_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        member = await staff_member(staff_id)
        live = await manager.staff.live(staff_id)
        return staff_row(member, live, len(await manager.staff.sessions(staff_id, limit=500)), await staff_health(member, live),
                         await staff_conditions(member, live))

    @api.patch("/api/staff/{staff_id}")
    async def patch_staff(staff_id: str, body: StaffPatch, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        await staff_member(staff_id)
        changes = body.model_dump(exclude_unset=True)
        if "folder_id" in changes:
            changes["default_folder_id"] = changes.pop("folder_id")
        try:
            member = await manager.staff.update(staff_id, **changes)
        except StaffError as exc:
            raise HTTPException(400, str(exc)) from exc
        await staff_changed(member, "staff.updated")
        live = await manager.staff.live(staff_id)
        return staff_row(member, live, len(await manager.staff.sessions(staff_id, limit=500)))

    @api.delete("/api/staff/{staff_id}")
    async def dismiss_staff(staff_id: str, release: bool = False, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Dismiss a member. Refused while a session of theirs is live, unless ``release`` asks the
        staff runtime to end it first — which only the runtime can, since only it knows what is running."""
        member = await staff_member(staff_id)
        live = await manager.staff.live(staff_id)
        if live is not None:
            runtime = app.extensions.get("staff")
            if not release:
                raise HTTPException(409, f"{member.name} is working; release the session first")
            if runtime is None or not hasattr(runtime, "release"):
                raise HTTPException(409, f"{member.name} has a live session and nothing here can end it yet")
            await runtime.release(member, keep_worktree=True)
        try:
            member = await manager.staff.archive(staff_id, by="operator")
        except StaffBusy as exc:
            raise HTTPException(409, str(exc)) from exc
        await staff_changed(member, "staff.dismissed")
        return {"ok": True, "staff": member.view()}

    @api.get("/api/staff/{staff_id}/sessions")
    async def staff_sessions(staff_id: str, limit: int = 50, _: dict[str, Any] = Depends(auth)) -> list[dict[str, Any]]:
        await staff_member(staff_id)
        return [s.view() for s in await manager.staff.sessions(staff_id, limit=limit)]

    @api.get("/api/staff/{staff_id}/resume-sessions")
    async def staff_resume_sessions(staff_id: str, task_id: str | None = None, before: str | None = None, limit: int = Query(default=50, ge=1, le=100), _: dict[str, Any] = Depends(auth)) -> list[dict[str, Any]]:
        team = team_or_503()
        member = await staff_member(staff_id)
        return await team_call(team.resume_sessions(member, task_id=task_id, before=before, limit=limit))  # type: ignore[no-any-return]

    @api.get("/api/staff/{staff_id}/messages")
    async def staff_messages(staff_id: str, limit: int = Query(default=20, ge=1, le=200), before: str | None = None, _: dict[str, Any] = Depends(auth)) -> list[dict[str, Any]]:
        """What was sent to a member, newest first, with each message's delivery state and, for a
        command-line member, how it was delivered (``delivery``: paste or pointer, Enters sent, when
        each state was reached). ``before`` is a message id: the page continues below it."""
        await staff_member(staff_id)
        messages = list(await manager.staff.messages(staff_id, limit=500 if before else limit))
        if before:
            ids = [m.id for m in messages]
            messages = messages[ids.index(before) + 1 :] if before in ids else []
        page = messages[:limit]
        deliveries = await HarnessStore(manager.db).deliveries([m.id for m in page])
        rows = []
        for message in page:
            row = message.view()
            delivery = deliveries.get(message.id)
            if delivery is not None:
                row["delivery"] = dataclasses.asdict(delivery)
            rows.append(row)
        return rows

    @api.post("/api/staff/{staff_id}/assign")
    async def assign_staff(staff_id: str, body: AssignBody, authenticated: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Commit a scoped launch command before the runtime attempts any work."""
        team = team_or_503()
        member = await staff_member(staff_id)
        return await team_call(team.assign(member, body.task_id, principal=Principal.operator(authenticated),
                                          client_operation_id=body.client_operation_id,
                                          expected_entity_revision=body.expected_entity_revision,
                                          resume_from=body.resume_from, effort=body.effort))  # type: ignore[no-any-return]

    @api.post("/api/staff/{staff_id}/interrupt")
    async def interrupt_staff(staff_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        team = team_or_503()
        member = await staff_member(staff_id)
        await team_call(team.interrupt(member))
        return {"ok": True}

    @api.post("/api/staff/{staff_id}/pause")
    async def pause_staff(staff_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        team = team_or_503()
        member = await staff_member(staff_id)
        return await team_call(team.pause(member))  # type: ignore[no-any-return]

    @api.post("/api/staff/{staff_id}/release")
    async def release_staff(staff_id: str, body: ReleaseBody | None = None, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        team = team_or_503()
        member = await staff_member(staff_id)
        released = await team_call(team.release(member, keep_worktree=body.keep_worktree if body is not None else True))
        return {"released": bool(released)}

    @api.get("/api/asks")
    async def list_asks(project: str, open: bool = True, routed_to: Literal["orchestrator", "operator"] | None = None, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """The project's requests; ``routed_to=operator`` is "Needs you"."""
        await staff_project(project)
        if open:
            asks = await manager.asks.open_for(project, routed_to)
        else:
            rows = await manager.db.fetchall("SELECT id FROM asks WHERE project_id = ? ORDER BY created_at DESC LIMIT 200", (project,))
            asks = [a for a in [await manager.asks.get(r["id"]) for r in rows] if a is not None]
        return {"asks": [a.view() for a in asks]}

    @api.post("/api/asks/{ask_id}/answer")
    async def answer_ask(ask_id: str, body: AskAnswerBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """The operator's answer. The first answer to reach a request wins; a later one is a 409 naming who was first."""
        team = team_or_503()
        return await team_call(team.answer(ask_id, allow=body.allow, always=body.always, server=body.server, text=body.text, selected=body.selected, by="operator", via=body.window or "app"))  # type: ignore[no-any-return]

    async def team_live(staff_session_id: str, request: Request) -> Any:
        """A command-line member's team server, authenticated by the token minted for its launch —
        not by the operator's credentials, which the member never holds."""
        team = team_or_503()
        try:
            return team, await team.authenticate(staff_session_id, request.headers.get("x-daedalus-team-token", ""))
        except PermissionError as exc:
            raise HTTPException(401, str(exc)) from exc

    @api.post("/api/team/{staff_session_id}/report")
    async def team_report(staff_session_id: str, body: TeamReportBody, request: Request) -> dict[str, Any]:
        team, live = await team_live(staff_session_id, request)
        try:
            told = await team.ingress.report(
                live, body.kind, body.note, body.artifacts, body.remember, evidence=body.evidence,
                acknowledged=body.acknowledged, operator_steps=body.operator_steps,
                call_id="http:" + hashlib.sha256(json.dumps(
                    [staff_session_id, body.client_operation_id], separators=(",", ":"),
                ).encode()).hexdigest(),
            )
        except ControlDenied as exc:
            raise HTTPException(403, str(exc)) from exc
        except ControlConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"ok": True, "text": told}

    @api.post("/api/team/{staff_session_id}/ask")
    async def team_ask(staff_session_id: str, body: TeamAskBody, request: Request) -> dict[str, Any]:
        team, live = await team_live(staff_session_id, request)
        try:
            ask_id = await team.ingress.ask(live, body.question, body.options, body.context)
        except StaffError as exc:
            raise HTTPException(400, str(exc)) from exc
        ask = await manager.asks.get(ask_id)
        return {"ask_id": ask_id, "short_id": ask.short_id if ask else "", "text": "Asked. End your turn: the answer arrives as a message."}

    # -- sessions -------------------------------------------------------------------

    async def conversation_search() -> ConversationSearch:
        service = getattr(app, "search", None)
        if service is None:
            service = ConversationSearch(app.db, settings.state_dir, manager=manager)
            app.search = service
        await service.load()
        return service

    @api.get("/api/conversation-search/settings")
    async def search_settings(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        return await (await conversation_search()).status()

    @api.put("/api/conversation-search/settings")
    async def search_configure(body: ConversationSearchBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        return await (await conversation_search()).configure(body.mode, body.paused)

    @api.post("/api/conversation-search/model")
    async def search_download(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        service = await conversation_search()
        return await service.download()

    @api.post("/api/conversation-search/model/cancel")
    async def search_cancel(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        service = await conversation_search()
        service.downloads.cancel(SEARCH_MODEL.id)
        return await service.status()

    @api.delete("/api/conversation-search/model")
    async def search_delete(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        service = await conversation_search()
        await service.configure("off", True)
        await service.downloads.delete(SEARCH_MODEL.id)
        return await service.status()

    @api.get("/api/sessions/search")
    async def search_sessions(q: str = Query(min_length=1, max_length=500), project: str = Query(default="", max_length=128),
                              limit: int = Query(default=30, ge=1, le=50), _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        service = await conversation_search()
        try:
            found = await service.query(q, project=project, limit=limit)
        except SearchBusy as exc:
            raise HTTPException(429, str(exc)) from exc
        hits = {h["session_id"]: h for h in found.pop("hits")}
        listing = await session_listing(list(hits))
        for row in listing["sessions"]:
            row["match"] = hits[row["id"]]
        listing["sessions"].sort(key=lambda row: -row["match"]["score"])
        listing["projects"] = [p for p in listing["projects"] if any(s["project_id"] == p["id"] for s in listing["sessions"])]
        return {**listing, **found, "indexing": service.settings["mode"] == "local" and bool((await service.status())["pending"])}

    @api.get("/api/sessions/{session_id}/search")
    async def search_session(session_id: str, q: str = Query(min_length=1, max_length=500), limit: int = Query(default=30, ge=1, le=50),
                             _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Search inside one conversation: each matching message by its seq, which the chat opens at
        (``#m<seq>``). A message queued while a turn ran is found at the copy the chat shows, once."""
        if await manager.get_state(session_id) is None:
            raise HTTPException(404, "no such session")
        service = await conversation_search()
        try:
            found = await service.query(q, limit=limit, session=session_id)
        except SearchBusy as exc:
            raise HTTPException(429, str(exc)) from exc
        hits = []
        for hit in found.pop("hits"):
            rows = await manager.sessions.expand_transcript(session_id, int(hit["seq"]), int(hit["seq"]))
            if not rows or rows[0][1].metadata.get("daedalus.queued"):
                continue  # the copy where the model read it is the one the chat shows
            message = rows[0][1]
            hits.append({"seq": hit["seq"], "snippet": hit.get("snippet", ""), "role": message.role.value, "at": message.created_at.isoformat(), "origin": message.metadata.get("daedalus.origin")})
        hits.sort(key=lambda h: -int(h["seq"]))
        return {"hits": hits, **found}

    @api.get("/api/sessions")
    async def list_sessions(
        cursor: str = Query(default="", max_length=512),
        limit: int = Query(default=SESSION_PAGE, ge=1, le=500),
        view: Literal["all", "attention", "working", "archive"] = "all",
        _: dict[str, Any] = Depends(auth),
    ) -> dict[str, Any]:
        return await session_listing(cursor=cursor, limit=limit, view=view)

    async def session_listing(
        ids: list[str] | None = None,
        *,
        cursor: str = "",
        limit: int = SESSION_PAGE,
        view: Literal["all", "attention", "working", "archive"] = "all",
    ) -> dict[str, Any]:
        if ids is not None:
            rows = await manager.list_sessions(limit=200, ids=ids)
            next_cursor = None
        else:
            catalog = await manager.session_catalog()
            visible = [row for row in catalog if (
                row["archived"] if view == "archive" else
                row["needs_attention"] and not row["archived"] if view == "attention" else
                row["status"] in ("running", "waiting", "compacting") and not row["archived"] if view == "working" else
                not row["archived"]
            )]
            visible.sort(key=lambda row: (0 if row["needs_attention"] else 1, -datetime.fromisoformat(row["last_message_at"]).timestamp(), row["id"]))
            start = 0
            if cursor:
                try:
                    marker = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
                    start = next((i + 1 for i, row in enumerate(visible) if row["id"] == marker["id"] and row["last_message_at"] == marker["at"]), 0)
                except (ValueError, KeyError, TypeError, json.JSONDecodeError):
                    raise HTTPException(400, "invalid session cursor") from None
            rows = visible[start : start + limit]
            next_cursor = None
            if start + limit < len(visible) and rows:
                tail = rows[-1]
                next_cursor = base64.urlsafe_b64encode(json.dumps({"id": tail["id"], "at": tail["last_message_at"]}, separators=(",", ":")).encode()).decode().rstrip("=")
        projects = await manager.projects.list()
        pins = await manager.projects.pins()
        pin_places = await manager.projects.pin_positions()
        if ids is None and not cursor and view != "archive":
            # A pinned chat is at the top of the sidebar however old it is, so the first page carries
            # it even when its last message falls beyond the page: otherwise an old pin would vanish
            # from the block until "More" is pressed. Appended after the cursor was taken, so paging
            # still walks the recency order, and the app drops the duplicate a later page brings.
            # Only chats: a pinned project is listed from the projects whatever rows the page holds.
            pinned = {p.id for p in projects if p.id in pins and p.settings.ephemeral}
            taken = {row["id"] for row in rows}
            rows = [*rows, *(row for row in visible if row["project_id"] in pinned and row["id"] not in taken)]
        names = {p.id: p.name for p in projects}
        default = app.config.default_preset()
        default_label = default[1].display(default[0]) if default else NO_MODEL_LABEL
        overrides_by_id = await manager.live.load_models([row["id"] for row in rows])
        terminals = app.extensions.get("terminals")
        running_terminals = await terminals.running_by_session([row["id"] for row in rows]) if terminals is not None else {}  # type: ignore[attr-defined]
        remotes = await api_remote.remote_views(app, [row["id"] for row in rows])
        mirrors = app.extensions.get("mirrors")
        for row in rows:
            # The device and folder of a remote conversation, for the subtitle on its row; the list
            # says only whether a turn waits for the device, the session itself says on what.
            remote = remotes.get(row["id"])
            row["remote"] = {**remote, "waiting": remote["waiting"] is not None} if remote is not None else None
            # The directory the session works in, for the tooltip on its row and the chip that says
            # it has one of its own. The list groups by project now, not by workspace.
            project = next((p for p in projects if p.id == row["project_id"]), None)
            workspace = manager.workspace_of(row["id"], row["metadata"], project)
            row["workspace"] = workspace.name
            row["workspace_path"] = str(workspace)
            """The whole path, for the tooltip on a row: a folder named by its last segment alone says
            nothing about which folder it is, and the list no longer groups by it."""
            row["workspace_own"] = bool(row["metadata"].get("directory"))
            row["env"] = manager.env_of(row["id"], row["metadata"], project)
            """Where its commands run, for the "Host" mark on a row; the app marks only a session
            that runs somewhere other than the installation does."""
            row["project"] = names[row["project_id"]]
            # The program a session was imported from, for the corner mark on its row.
            row["imported_from"] = (row["metadata"].get("imported") or {}).get("harness") if isinstance(row["metadata"].get("imported"), dict) else None
            row["terminals"] = running_terminals.get(row["id"], 0)
            overrides = overrides_by_id.get(row["id"], {})
            if overrides.get("preset") and overrides["preset"] in app.config.presets:
                row["model"] = app.config.presets[overrides["preset"]].display(overrides["preset"])
            elif overrides.get("provider") and overrides.get("model_name"):
                row["model"] = f"{overrides['provider']}/{overrides['model_name']}"
            else:
                row["model"] = default_label
            if mirrors is not None:
                row.update(mirrors.row(row["id"]))
        active = manager.active_sessions()
        counts = await manager.projects.summary(active)
        empty = {"total": 0, "active": 0, "loops": 0, "last_message_at": ""}
        # A project whose orchestrator is on is drawn as one entry that opens its focus mode, and that
        # entry says what is going on inside: how many work for it, how many are at it now, and how
        # many requests wait for the operator. Counted for every project in three queries.
        orchestrated = [p for p in projects if p.settings.orchestrator.enabled]
        teams = await manager.staff.team_counts() if orchestrated else {}
        waiting = await manager.asks.open_counts("operator") if orchestrated else {}
        # ``pinned_at`` orders the sidebar's Pinned block; empty is not pinned.
        # A chat's project with no session in it is one a moved chat left behind, and listed it would
        # be a nameless entry in every picker the listing feeds.
        folders = [{**p.view(), **counts.get(p.id, empty), "orchestrator": orchestration(p, teams, waiting), "pinned_at": pins.get(p.id, ""), "pin_position": pin_places.get(p.id, 0)}
                   for p in projects if not (p.settings.ephemeral and p.id not in counts)]
        folders.sort(key=lambda p: (p["last_message_at"] or p["created_at"], p["id"]), reverse=True)
        # The groups ride with the listing: the sidebar draws a project inside its group from the first
        # paint, where a second request answering later moved rows from "Projects" into groups under the
        # reader's eyes.
        return {"sessions": rows, "projects": folders, "groups": await SidebarGroups(manager.db).list(), "next_cursor": next_cursor}

    def orchestration(project: Project, teams: dict[str, dict[str, int]], waiting: dict[str, int]) -> dict[str, Any] | None:
        orchestrator = project.settings.orchestrator
        if not orchestrator.enabled:
            return None
        team = teams.get(project.id, {})
        return {"enabled": True, "session_id": orchestrator.session_id, "staff": team.get("staff", 0), "working": team.get("working", 0), "needs_you": waiting.get(project.id, 0)}

    @api.post("/api/sessions")
    async def new_session(body: NewSessionBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        remote_home = await remote_binding(body, _)
        metadata: dict[str, Any] = {"tools_off": sorted(set(body.tools_off))} if body.tools_off else {}
        # A session opened here is not a Telegram session. Without this, private-chat mode
        # delivers the agent's replies into the operator's direct messages.
        metadata["telegram_detached"] = True
        if body.private:
            metadata[privacy.PRIVATE_KEY] = True
        title = body.title.strip()
        if body.autotitle:
            # The operator typed the message instead of a name. A clip stands in until the model
            # names the chat; a filename does when the first turn is only an attachment.
            title = clip_title(title or body.prompt or "")
            if not title:
                raise HTTPException(400, "a chat started this way needs a first message")
            metadata["autotitle"] = True
        elif not title:
            raise HTTPException(400, "a session needs a title")
        if body.project_id:
            project = await manager.projects.get(body.project_id)
            if project is None:
                raise HTTPException(404, "no such project")
            folder = project.folder(body.folder_id) if body.folder_id else project.primary
            if folder is None:
                raise HTTPException(404, f"{project.name} has no such folder")
            problem = await manager.folder_unworkable(project, folder)
            if problem:
                raise HTTPException(409, problem)
        elif body.folder_id:
            raise HTTPException(400, "a folder is named within a project")
        if body.kind == "chrome":
            chrome_offered()
        on_host = body.env == "host"
        if on_host:
            # Refused here with the reason rather than as a chat that fails its first command.
            if body.project_id:
                raise HTTPException(400, "a chat on the host names no project; a project's folder decides where its chats run")
            if manager.projects.local_env == "host":
                raise HTTPException(409, "this installation runs on the host already, so every chat works there")
            problem = manager.host_unreachable()
            if problem:
                raise HTTPException(409, f"a chat cannot be started on the host now: {problem}")
        create_args: dict[str, Any] = {"metadata": metadata or None, "project_id": body.project_id or None}
        if on_host:
            create_args["on_host"] = True
        if body.folder_id:
            create_args["folder_id"] = body.folder_id
        if body.own_directory:
            create_args["own_directory"] = True
        try:
            state = await manager.create_session(title, kind=body.kind, **create_args)
        except HostUnreachable as exc:
            # The daemon went away between the check above and the session.
            raise HTTPException(409, str(exc)) from exc
        except ProjectError as exc:
            # A host chat's folder the store would not take: one nested in another project's.
            raise HTTPException(400, str(exc)) from exc
        if body.group_id and not body.project_id and state.project is not None and state.project.settings.ephemeral:
            # Before the first message, so the list read when its run starts already draws it in the group.
            # A group ungrouped on another device a moment ago is not a reason to refuse the chat: it is
            # made outside any group, which is where it would be had the group been gone a minute sooner.
            with suppress(GroupError):
                await SidebarGroups(manager.db).place(state.project.id, body.group_id)
                await manager.bus.publish("groups.changed", {"change": "placed", "group_id": body.group_id, "project_id": state.project.id})
        if body.preset:
            # Before the first run, so the session's opening task already goes to the chosen model.
            try:
                await manager.set_model(state.session.id, preset=body.preset)
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
        if body.kind == "chrome":
            # Moved before the first message, so its turn already works in the operator's Chrome, and
            # by the operator's own switch: the same path, event and consent record either way.
            await chrome_offered().switch_conversation(state.session.id, BROWSER_USER, consent=True)
        if remote_home is not None:
            # Bound before the first message, so its first turn already knows where its hands are.
            devices, device_id = remote_home
            await devices.bind_home(device_id, state.session.id, body.cwd)
            # The relay keeps its own map of whose hands a session has, read once at start, and the
            # session's tools were built when it was made, pointing at this server: binding re-points
            # them at the device before the first turn, which would otherwise run on the server.
            remote_turns = app.extensions.get("remote_turns")
            if remote_turns is not None:
                remote_turns.bind(state.session.id, device_id, body.cwd)
            remote_live = app.extensions.get("remote_control")
            if body.guard is not None and remote_live is not None:
                await remote_live.set_guard(device_id, state.session.id, body.guard)  # type: ignore[attr-defined]
        if body.prompt:
            await manager.submit(state.session.id, body.prompt, via=front_of(_))
        if body.loop is not None:
            loops = app.extensions.get("loops")
            if loops is None:
                raise HTTPException(503, "loops are not installed")
            try:
                await loops.create(state.session.id, instruction=body.loop.instruction, mode=body.loop.mode, interval_seconds=(body.loop.interval_minutes or 0) * 60 or None, max_runs=body.loop.max_runs, start_now=body.loop.start_now)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
        remote = (await api_remote.remote_views(app, [state.session.id])).get(state.session.id)
        return {"id": state.session.id, "title": title, "model": await session_model_label(state), "kind": state.kind, "remote": remote}

    async def remote_binding(body: NewSessionBody, who: dict[str, Any]) -> tuple[Any, str] | None:
        """The device and the devices' store a remote conversation is to be bound to, checked before
        anything is made; None for a conversation of another kind. A terminal's credential starts
        remote conversations only, bound to itself; the operator's names the device."""
        from_device = who.get("via") == "device"
        if body.kind != "remote":
            if from_device:
                raise HTTPException(403, "a terminal starts remote conversations only")
            if body.cwd or body.device_id or body.guard is not None:
                raise HTTPException(400, "cwd, device_id and guard belong to a remote conversation")
            return None
        if body.project_id or body.folder_id or body.env or body.own_directory or body.loop is not None:
            raise HTTPException(400, "a remote conversation works in its device's folder: it names no project, folder, environment or loop")
        if not body.cwd or not api_remote.absolute_folder(body.cwd) or api_remote.whole_disk(body.cwd):
            raise HTTPException(400, "cwd: the absolute folder on the device the conversation works in, not a whole disk")
        devices = app.extensions.get("remote_devices")
        if devices is None:
            raise HTTPException(503, "the terminal client's devices are not installed")
        device_id = str(who.get("device") or "") if from_device else body.device_id
        if from_device and body.device_id and body.device_id != device_id:
            raise HTTPException(403, "a terminal binds the conversations it starts to itself")
        if not device_id:
            raise HTTPException(400, "device_id: the paired terminal the conversation's tools run on")
        device = await devices.get(device_id)  # type: ignore[attr-defined]
        if device is None or not device.live(devices.now()):  # type: ignore[attr-defined]
            raise HTTPException(404, "no such paired terminal")
        return devices, device_id

    def chrome_offered() -> Any:
        """The browser service, when this installation offers the operator's Chrome; 409 otherwise,
        before anything is made."""
        found = app.extensions.get("browser")
        if found is None or not found.user_offered():  # type: ignore[attr-defined]
            raise HTTPException(409, "this installation does not offer your Chrome (Settings → Browser → Your Chrome)")
        return found

    async def visitor_choice(state: Any, who: dict[str, Any] | None) -> dict[str, str] | None:
        """What a live link's visitor's turns run on, when ``who`` is that visitor and the link sets the
        conversation's model; None for everyone else.

        The visitor's pick is kept beside the link and never on the session, so the session's own reading
        names the operator's model. Read that way, the visitor's chip, the picker's ticked row and the panel
        all named the operator's model after the visitor had chosen another, while their turns ran on theirs."""
        if who is None or who.get("via") != "share":
            return None
        share = str(who.get("share") or "")
        rule = share_turns.rule_of(await share_turns.policy_of(manager.db, share), "main")
        return share_turns.choice(rule, share_turns.pick_of(state.metadata, share)) if rule is not None else None

    async def seen_overrides(state: Any, who: dict[str, Any] | None, *, tasks: bool = False) -> dict[str, Any]:
        """The session's live overrides as the asker's next turn runs on them (``tasks``: the task's Settings over them first)."""
        overrides = await manager.live.load(state.session.id)
        if tasks:
            overrides = manager.task_overrides(state, overrides)
        chosen = await visitor_choice(state, who)
        return share_turns.applied(overrides, chosen, app.config.presets) if chosen is not None else overrides

    async def session_model_label(state: Any, who: dict[str, Any] | None = None) -> str:
        overrides = await seen_overrides(state, who)
        if overrides.get("preset") and overrides["preset"] in app.config.presets:
            return app.config.presets[overrides["preset"]].display(overrides["preset"])
        if overrides.get("provider") and overrides.get("model_name"):
            return f"{overrides['provider']}/{overrides['model_name']}"
        default = app.config.default_preset()
        return default[1].display(default[0]) if default else NO_MODEL_LABEL

    async def session_thinking(state: Any, who: dict[str, Any] | None = None) -> dict[str, Any]:
        """The thinking switch and effort this session will use on the next call.

        A live override wins; otherwise the preset the session is on (or the global default).
        The composer draws these so a pick stays on this session and nowhere else. A live link's visitor
        is told what their own next turn uses (:func:`visitor_choice`), the account they picked included.
        """
        # What the next run thinks with, the task's Settings over the session's own choice included: the
        # main orchestrator's chip read the session alone and named an effort its runs did not use.
        overrides = await seen_overrides(state, who, tasks=True)
        chosen = await visitor_choice(state, who)
        if overrides.get("preset") and overrides["preset"] in app.config.presets:
            preset = app.config.presets[overrides["preset"]]
        else:
            found = app.config.default_preset()
            preset = found[1] if found else None
        # The account rides with the effort: both are drawn in the same picker, and both are this
        # session's alone. ``account_upstream`` says whose accounts the picker lists, "" for a model
        # that has no accounts; ``account`` is "" while the session follows the model's own, and
        # ``account_default`` is the account that "the model's own" is today.
        upstream = manager.account_upstream(overrides)
        account = {
            "account": (chosen["account"] if chosen is not None else manager.subscription_accounts.chosen(state.session.id, upstream)) if upstream else "",
            "account_upstream": upstream,
            "account_default": manager.account_default(overrides, upstream) if upstream else "",
        }
        if preset is None:
            return {"thinking": True, "reasoning_effort": "medium", **account}
        thinking = preset.thinking if overrides.get("thinking_enabled") is None else bool(overrides["thinking_enabled"])
        effort = overrides.get("reasoning_effort") or preset.reasoning_effort
        return {"thinking": thinking, "reasoning_effort": effort, **account}

    async def subagent_settings(state: Any) -> dict[str, Any]:
        """What a subagent runs on, for its card: the model, the provider (for its mark), the effort and the window.

        The effort is the one its next call uses, inherited from the leader or set for it alike, and
        ``off`` when thinking is off: a card that said "medium" for a helper thinking not at all would
        be the one wrong thing on it."""
        thinking = await session_thinking(state)
        try:
            _, preset = manager.resolve_model(await manager.live.load(state.session.id))
            window = int(state.context_window or preset.context_window or 0)
        except Exception:  # noqa: BLE001 — a helper with no usable model shows no window, not an error
            window = int(state.context_window or 0)
        card = {
            "model": await session_model_label(state),
            "provider": await session_provider(state),
            "effort": str(thinking["reasoning_effort"] or "") if thinking["thinking"] else "off",
            "window": window,
        }
        pick = share_turns.pick_of(state.metadata, state.share_id) if getattr(state, "share_id", "") else None
        if pick is not None and str(pick.get("preset") or "") in app.config.presets:
            # A helper of a visitor's turn runs on the model the agent picked from the link's set, kept on the
            # helper beside the link; read from the helper's own overrides the card named the session's model.
            chosen = app.config.presets[str(pick["preset"])]
            effort = str(pick.get("effort") or "")
            card.update(model=chosen.display(str(pick["preset"])), provider=chosen.provider, window=int(chosen.context_window or card["window"]))
            if effort:
                card["effort"] = "off" if effort == "none" else effort
        return card

    async def session_provider(state: Any, who: dict[str, Any] | None = None) -> str:
        """The provider id the session's next call goes to (for the usage card beside the chat)."""
        overrides = await seen_overrides(state, who)
        if overrides.get("preset") and overrides["preset"] in app.config.presets:
            return app.config.presets[overrides["preset"]].provider
        if overrides.get("provider"):
            return str(overrides["provider"])
        default = app.config.default_preset()
        return default[1].provider if default else ""

    def _session_head(state: Any) -> git_branch.Head:
        """Whether the session's working folder is in a repository, and the branch it is on. A session
        working in a folder of its own under the workspaces root reads only inside it: the root may
        itself sit in some repository. A host folder seen from the container is read on the host by
        git through the terminal daemon, as the chat's changes are, and served from what that last
        said (``HostHeads``); a remote conversation's machine is out of every daemon's reach."""
        env = manager.env_of(state.session.id, state.metadata, state.project)
        if env != manager.projects.local_env:
            if is_device_env(env):
                return git_branch.UNKNOWN
            try:
                directory = manager.folder_workspace(state.session.id, state.metadata, state.project)
            except RuntimeError:
                return git_branch.UNKNOWN
            return host_heads.peek(state.session.id, env, str(directory))
        folder = manager.work_dir(state)
        root = app.settings.workspaces_dir
        return git_branch.head_of(folder, stop=root if folder.is_relative_to(root) else None)

    def _session_folders(state: Any) -> list[dict[str, Any]]:
        """The folders of its project the session's file pane may open: the ones its walls let it read.

        Empty for a session with a directory of its own, whose pane is that directory and nothing
        else; ``writable`` is the walls' answer, so a folder marked read-only offers no upload.
        """
        services = state.services
        if state.project is not None and manager.is_orchestrator(state):
            # The orchestrator's pane is the project's, read-only: every folder it can be shown,
            # host folders through the bridge, whatever its own walls (an orchestrator of a host
            # project runs from a directory of its own and has none of the folders in them).
            return [
                {"id": f.id, "path": str(f.path), "label": f.label, "env": f.env, "readonly": f.readonly, "writable": False}
                for f in state.project.folders
                if f.local(manager.projects.local_env) or f.env == "host"
            ]
        if state.project is None or services is None or services.walls is None or state.metadata.get("directory"):
            return []
        out = []
        for folder in state.project.folders:
            if not services.contains(folder.path):
                continue
            out.append({
                "id": folder.id,
                "path": str(folder.path),
                "label": folder.label,
                "env": folder.env,
                "readonly": folder.readonly,
                "writable": services.contains(folder.path, write=True),
            })
        return out

    async def _pending_view(state: Any) -> dict[str, Any] | None:
        """The question the session waits on, and, when it is a staff member's question someone
        already answered, who and with what: the member's card stayed open with its options while
        answering it only returned "already answered by the orchestrator"."""
        if state.pending is None or state.pending.kind == EXTERNAL_CALL:
            # A turn waiting for its terminal is no question: the session's ``remote.waiting`` says it.
            return None
        view = dict(state.pending.payload)
        team = app.extensions.get("staff")
        answered = await team.answered_question(state.session.id, state.pending.tool_call_id) if team is not None and hasattr(team, "answered_question") else None
        if answered is not None:
            view["answered"] = answered
        return view

    @api.get("/api/sessions/{session_id}")
    async def get_session(session_id: str, tail: int = 600, before: int = 0, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """One page of a session. ``tail`` is the newest N turns; ``before=<seq>`` the page older than one already shown.

        A page is all that is ever read: a session whose transcript is twenty thousand turns
        costs the same to open as one with fifty.
        """
        state = await manager.get_state(session_id)
        if state is None:
            raise HTTPException(404, "no such session")
        if state.project is None:
            raise HTTPException(500, "session has no project")
        tail = max(1, min(tail, MAX_TRANSCRIPT_PAGE))
        messages = await manager.transcript_page(session_id, tail=tail, before=before)
        oldest, _newest = await manager.sessions.transcript_bounds(session_id)
        first_seq = next((v["seq"] for v in messages if isinstance(v.get("seq"), int)), 0)
        # Compacting first: a compaction between runs happens on a task of its own, and a session
        # reported as running while it summarises is a run the app draws that nobody started.
        # A run that ended on an error is not an idle session: the reply the model managed to write
        # on the way out — a provider that refused every request still gets one — reads like an
        # answer, and without this the failure has no other trace on the screen. The kind is cleared
        # when the next run starts, so this describes the last run and only until there is another.
        status = "compacting" if state.compacting else "running" if state.running else "waiting" if state.pending else "failed" if state.last_error_kind else "idle"
        # The day's share beside the total, from the same rows: an orchestrator lives for weeks, and
        # its total alone does not say what it is costing now. The day is UTC's, as on Usage.
        today = datetime.now(UTC).strftime("%Y-%m-%d")
        usage = await app.db.fetchone(
            "SELECT count(*) c, sum(input_tokens) i, sum(output_tokens) o, sum(cache_read_tokens) ch, sum(cost_usd) usd,"
            " sum(at >= ?) c_today, sum(CASE WHEN at >= ? THEN input_tokens END) i_today, sum(CASE WHEN at >= ? THEN output_tokens END) o_today,"
            " sum(CASE WHEN at >= ? THEN cost_usd END) usd_today FROM usage_events WHERE session_id = ?",
            (today, today, today, today, session_id),
        )
        context = await manager.context_status(state)
        leader = await manager.get_state(str(state.metadata["subagent_of"])) if state.metadata.get("subagent_of") else None
        subagents = await app.extensions["subagents"].views(session_id, describe=subagent_settings) if "subagents" in app.extensions else []
        head = _session_head(state)
        mirrors = app.extensions.get("mirrors")
        return {
            "context": mirrors.context(session_id, context) if mirrors is not None else context,
            "id": session_id,
            "title": state.session.title,
            "status": status,
            # The run is over and its answer is on the screen; what is still being written behind it
            # (the snapshot, the delivery to the other fronts, the learning record) is not the run,
            # and a front that draws it draws it as "saving", not as "running".
            "housekeeping": state.housekeeping is not None and not state.housekeeping.done(),
            "error": state.last_error_message if state.last_error_kind else "",
            "compacting": state.compacting,
            # A summary written ahead of the trigger while the session goes on: shown, never as blocking.
            "compaction_background": state.background_compacting,
            "run_id": state.run_id,
            # When the run in flight began, on the wall clock; null between runs. A run that waited for the
            # operator's answer counts from the resume, as the run-time cap does.
            "run_started_at": since.isoformat() if (since := manager.run_since(session_id)) is not None else None,
            # The branch the working folder is on and whether it is in a repository at all, from the
            # repository's HEAD file and not from git itself: this is read on every poll, and the app offers
            # the Changes tool by ``repository`` instead of asking git for the changes of every chat opened.
            # Branch null outside a repository and on a detached HEAD; both null when not known, which for
            # a host folder is until the host has first answered.
            "branch": head.branch,
            "repository": head.repository,
            # The operator's messages acknowledged and still with the translator: drawn as translating after
            # a reload too, not only by the window that sent them.
            "translating": manager.translating(session_id),
            # Where its files are: for a session working on the host, the folder there and not its
            # directory here, which holds only the inbox. The app places a turn's absolute paths by it
            # and roots the file pane at it, so the host path is the one that finds them.
            "workspace": str(manager.work_dir(state)),
            "workspace_name": manager.work_dir(state).name,
            "workspace_own": bool(state.metadata.get("directory")),
            "env": manager.env_of(session_id, state.metadata, state.project),
            "project": state.project.view(),
            "folder_id": state.metadata.get("folder_id") or (state.project.primary.id if state.project.folders else ""),
            "folders": _session_folders(state),
            # Subagents share their leader's workspace by design; they are listed under Subagents (and the leader under
            # "leader:"), so the workspace list shows only the sessions that were attached to it.
            "workspace_sessions": [u for u in await manager.workspace_users(state.workspace) if u["id"] != session_id and u["id"] not in {c["session_id"] for c in subagents} and u["id"] != state.metadata.get("subagent_of")],
            "pending": await _pending_view(state),
            # The approval requests still waiting on the operator, by key. The app finds a refusal in
            # the transcript and offers it only when its key is here: read from the transcript alone,
            # every refusal in the last turns came back as an open card on each reload, answered or not.
            "open_approvals": list((state.metadata.get("policy_pending") or {}).keys()),
            # Every request waiting on the operator in this conversation and in the helpers under it, each
            # with the session that owns it (where the answer goes), who asked and what: a helper's
            # request is answered from here, where the operator is. A live link's visitor gets the
            # session's own alone: the helpers' routes are not the link's to answer.
            "waiting": [r for r in await escalation.waiting(manager, session_id) if _.get("via") != "share" or r["owner"]["session_id"] == session_id],
            # The terminal a remote conversation's tools run on, its folder there, whether it is
            # connected, its guard and a turn waiting for it; null for every other session.
            "remote": (await api_remote.remote_views(app, [session_id])).get(session_id),
            "model": await session_model_label(state, _),
            "provider": await session_provider(state, _),
            **(await session_thinking(state, _)),
            # The vision model this session looks with, its own or the global one's, for its Details.
            **manager.vision_view(session_id),
            # What is really answering, when that is not what the session was set to. The header
            # reads this on every poll, so a fallback that ends while the screen is open goes away
            # on its own instead of waiting for the session to be reopened.
            **manager.model_status(state),
            "kind": state.kind,
            "yagni": bool(state.metadata.get("yagni")),
            # The language the agent works in here and the operator's own, for the composer's chip.
            "translation": translation.session_view(state.metadata, app.config),
            "bypass": state.bypass,
            # The chat's goal, for the strip over the composer and the Overview; null when it has none.
            "goal": await app.extensions["session_goal"].view(session_id, state) if "session_goal" in app.extensions else None,
            "usd_cap": state.metadata.get("usd_cap"),
            "brief": state.metadata.get("brief") or "",
            "spawned_by": state.metadata.get("spawned_by"),
            "tools_off": sorted(manager.tools_off(state)),
            "loop": state.metadata.get("loop"),
            "services": await app.extensions["services"].list(session_id) if "services" in app.extensions else [],
            "subagent_of": state.metadata.get("subagent_of"),
            "subagent_name": state.metadata.get("subagent_name"),
            # A prompt coach opened by its own address (a notification's link) offers no coach of its own.
            "prompt_coach_of": state.metadata.get("prompt_coach_of"),
            # A side question likewise offers neither a coach nor a side question of its own.
            "btw_of": state.metadata.get("btw_of"),
            # A private chat, for the mark in its header; fixed when the chat was made.
            "private": privacy.is_private(state),
            # Where an imported session came from, for the banner and the "Origin" block of its details.
            "imported": imported_view(state.metadata),
            # What the session is to its project: its orchestrator (current or retired), or the session
            # of a staff member. The app draws the orchestrator's chat and a staff member's header from these.
            "orchestrator_of": state.metadata.get("orchestrator_of") or state.metadata.get("orchestrator_retired_of"),
            "staff": {"id": state.metadata["staff_id"], "session_id": state.metadata.get("staff_session_id")} if state.metadata.get("staff_id") else None,
            "leader_title": leader.session.title if leader is not None else None,
            "subagents": subagents,
            # What the session still waits for once its turn is over: the app says "waiting for N jobs"
            # instead of drawing a session whose render is still out there as finished. Its own jobs
            # and its working helpers are two numbers: summed, the Jobs tab counted helpers it does not list.
            "background_count": manager.running_jobs(session_id),
            "subagents_running": sum(1 for child in subagents if child.get("status") in ("running", "waiting", "compacting")),
            "telegram_linked": bool(app.front is not None and await app.front.binding_for_session(session_id)),
            "share": await app.extensions["dialogs"].for_session(session_id) if "dialogs" in app.extensions else {"mode": "local", "slug": None, "key": None, "url": None, "public_base": ""},
            "verifications": dict(await app.db.fetchone("SELECT count(*) total, sum(passed) passed FROM verifications WHERE session_id = ?", (session_id,)) or {}),
            "messages": messages,
            "first_seq": first_seq,
            "has_older": bool(first_seq and oldest and first_seq > oldest),
            "usage": mirrors.usage(session_id, dict(usage or {})) if mirrors is not None else dict(usage or {}),
            # How fast each run on this page generated, by run id, for the speed under its turn. The
            # runs of the page only, so a poll that reads one message asks about one run.
            "run_speeds": await run_speeds(app.db, session_id, (str(v["run_id"]) for v in messages if v.get("run_id"))),
            # A conversation that runs in a terminal: its model, folder and plan are that terminal's.
            **(mirrors.overlay(session_id) if mirrors is not None else {}),
        }

    @api.get("/api/sessions/{session_id}/subagents")
    async def session_subagents(session_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """The session's subagents for the Subagents panel: the same rows the session detail carries."""
        if await manager.get_state(session_id) is None:
            raise HTTPException(404, "no such session")
        if "subagents" not in app.extensions:
            return {"subagents": []}
        return {"subagents": await app.extensions["subagents"].views(session_id, describe=subagent_settings)}

    @api.delete("/api/sessions/{session_id}/subagents/{child_id}")
    async def delete_session_subagent(session_id: str, child_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """The operator's delete of one helper from its card. Through the subagents extension rather than the
        plain session delete, so the leader is not then told its helper stopped and asked what to do about it."""
        if "subagents" not in app.extensions:
            raise HTTPException(404, "no such subagent")
        try:
            return await app.extensions["subagents"].delete(leader_id=session_id, name=child_id)
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc

    async def link_set(state: Any, who: dict[str, Any] | None, role: str) -> tuple[str, list[str]] | None:
        """The value and the set a live link gives the agent for a helper ``role``, the presets that can run
        now, when ``who`` is that link's visitor and the link sets the role; None for everyone else.

        During a visitor's turn the agent is offered this set and not the session's list, so this is what
        the visitor's page has to show: it showed the session's own list while the agent worked from the link's."""
        if who is None or who.get("via") != "share":
            return None
        rule = share_turns.rule_of(await share_turns.policy_of(manager.db, str(who.get("share") or "")), role)
        if rule is None:
            return None
        available = set(manager.providers.available())
        ready = [pid for pid in share_turns.members(rule) if pid in app.config.presets and app.config.presets[pid].provider in available and app.config.presets[pid].model]
        return str(rule.get("preset") or ""), ready

    async def _subagent_models_view(session_id: str, who: dict[str, Any] | None = None) -> dict[str, Any]:
        state = await manager.get_state(session_id)
        if state is None:
            raise HTTPException(404, "no such session")
        if (linked := await link_set(state, who, "subagents")) is not None:
            # A helper that names no model runs on the link's value, so the value stands where the leader's own model does.
            value, members = linked
            return {
                "mode": "chosen", "presets": members, "inherited": False, "allowed": members,
                "default": {"mode": "chosen", "presets": members}, "session_preset": value, "from_parent": False,
                "options": [{"id": pid, "label": app.config.presets[pid].display(pid)} for pid in members],
            }
        mode, chosen, inherited = subagent_models.choice(state.metadata, app.config.subagents.models)
        overrides = await manager.live.load(session_id)
        allowed = manager.subagent_allowance(state.metadata, overrides)
        available = set(manager.providers.available())
        # A visitor of a link that leaves the helpers as they are is shown what they may run on, not the
        # installation's whole table of presets, which the visitor's page has no use for and the operator
        # did not hand over.
        listed = list(allowed.presets) if who is not None and who.get("via") == "share" else None
        return {
            "mode": mode, "presets": chosen, "inherited": inherited, "allowed": list(allowed.presets),
            "default": app.config.subagents.models.model_dump(mode="json"),
            "session_preset": manager.session_preset_id(overrides),
            # Set from the session that started this one: a helper's helpers cannot reach further than it could.
            "from_parent": bool(state.metadata.get("subagent_of") or state.metadata.get("spawned_by")) and not inherited,
            "options": [{"id": pid, "label": preset.display(pid)} for pid, preset in app.config.presets.items()
                        if preset.provider in available and preset.model and (listed is None or pid in listed)],
        }

    @api.get("/api/sessions/{session_id}/subagent-models")
    async def session_subagent_models(session_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Which presets this session's helpers may run on, and where that choice comes from; for a live
        link's visitor, the set the link gives the agent in their turns."""
        return await _subagent_models_view(session_id, _)

    @api.put("/api/sessions/{session_id}/subagent-models")
    async def set_session_subagent_models(session_id: str, body: SubagentModelsBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        unknown = [p for p in body.presets if p not in app.config.presets]
        if unknown:
            raise HTTPException(422, f"no such model preset: {', '.join(unknown)}")
        try:
            await manager.set_subagent_models(session_id, body.mode, body.presets if body.mode == "chosen" else [])
        except KeyError:
            raise HTTPException(404, "no such session") from None
        return await _subagent_models_view(session_id)

    async def _quick_models_view(session_id: str, who: dict[str, Any] | None = None) -> dict[str, Any]:
        state = await manager.get_state(session_id)
        if state is None:
            raise HTTPException(404, "no such session")
        if (linked := await link_set(state, who, "quick")) is not None:
            members = linked[1]
            return {"presets": members, "inherited": False, "allowed": members, "default": members,
                    "options": [{"id": pid, "label": app.config.presets[pid].display(pid)} for pid in members]}
        presets, inherited = quick_agent.chosen(state.metadata, app.config.subagents.quick_models)
        available = set(manager.providers.available())
        quick = manager.quick_models(state.metadata)
        # A visitor is shown the quick agent's own list, not every preset of the installation (as above).
        listed = list(quick) if who is not None and who.get("via") == "share" else None
        return {
            "presets": presets, "inherited": inherited, "allowed": quick,
            "default": list(app.config.subagents.quick_models),
            "options": [{"id": pid, "label": preset.display(pid)} for pid, preset in app.config.presets.items()
                        if preset.provider in available and preset.model and (listed is None or pid in listed)],
        }

    @api.get("/api/sessions/{session_id}/quick-models")
    async def session_quick_models(session_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Which presets this session's quick agents may run on, the first being their default; for a live
        link's visitor, the set the link gives the agent in their turns."""
        return await _quick_models_view(session_id, _)

    @api.put("/api/sessions/{session_id}/quick-models")
    async def set_session_quick_models(session_id: str, body: QuickModelsBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        unknown = [p for p in body.presets or () if p not in app.config.presets]
        if unknown:
            raise HTTPException(422, f"no such model preset: {', '.join(unknown)}")
        try:
            await manager.set_quick_models(session_id, body.presets)
        except KeyError:
            raise HTTPException(404, "no such session") from None
        return await _quick_models_view(session_id)

    @api.get("/api/sessions/{session_id}/quick-agents")
    async def session_quick_agents(session_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """The session's quick agents with the tool call each answers, for the transcript to draw its steps under."""
        if await manager.get_state(session_id) is None:
            raise HTTPException(404, "no such session")
        if "subagents" not in app.extensions:
            return {"quick_agents": []}
        return {"quick_agents": await app.extensions["subagents"].quick_children(session_id)}

    @api.get("/api/sessions/{session_id}/tasks")
    async def session_tasks(session_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        if await manager.get_state(session_id) is None:
            raise HTTPException(404, "no such session")
        tasks = await manager.task_views(session_id)
        return {"tasks": tasks, "background_count": sum(task["state"] == "running" for task in tasks)}

    @api.get("/api/sessions/{session_id}/tasks/{task_id}/log")
    async def session_task_log(session_id: str, task_id: str, offset: int = -1, limit: int = 256 * 1024, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """A job's log from byte ``offset`` on, or its tail when ``offset`` is negative, with how the job stands.

        The Jobs tab follows a running job with this, asking each time for what came after the bytes it
        holds (``next``); see :func:`daedalus.host.job_log.read_job_log`.
        """
        if await manager.get_state(session_id) is None:
            raise HTTPException(404, "no such session")
        job = manager.jobs.get(session_id, {}).get(task_id)
        if job is None:
            raise HTTPException(404, "no such task")
        try:
            return await read_job_log(job, offset=offset, limit=limit)
        except FileNotFoundError:
            raise HTTPException(404, "the job's log is not there") from None
        except OSError as exc:  # a pipe or a device under the log's name included: NotRegularFile is one
            raise HTTPException(502, f"the job's log could not be read: {exc}") from None

    @api.post("/api/sessions/{session_id}/tasks/{task_id}/stop")
    async def stop_session_task(session_id: str, task_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        if not await manager.stop_task(session_id, task_id):
            raise HTTPException(404, "no such task")
        return {"id": task_id, "stopped": True}

    @api.get("/api/sessions/{session_id}/events")
    async def session_events(session_id: str, after: int = 0, limit: int = 500, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        state = await manager.get_state(session_id)
        if state is None:
            raise HTTPException(404, "no such session")
        replay = await manager.events.session_replay(session_id, after=after, limit=limit)
        events = [
            {**item, "seq": item["event_seq"], "type": item["kind"]}
            for item in replay["events"]
        ]
        return {
            **replay,
            "run_id": state.run_id,
            "events": events,
            "last_seq": events[-1]["event_seq"] if events else after,
        }

    @api.get("/api/sessions/{session_id}/stream")
    async def session_stream(session_id: str, request: Request, _: dict[str, Any] = Depends(auth)) -> StreamingResponse:
        state = await manager.get_state(session_id)
        if state is None:
            raise HTTPException(404, "no such session")

        async def gen():  # type: ignore[no-untyped-def]
            queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=512)
            overflowed = False
            raw_after = request.query_params.get("after") or request.headers.get("last-event-id")
            fresh = raw_after is None
            try:
                after = max(0, int(raw_after or "0"))
            except ValueError:
                after = 0

            async def sink(sid: str, event: Any) -> None:
                nonlocal overflowed
                if sid == session_id:
                    if overflowed:
                        return
                    try:
                        envelope = dict(event.payload.get("_session_envelope") or {})
                        if envelope:
                            queue.put_nowait(envelope)
                    except asyncio.QueueFull:
                        overflowed = True
                        while not queue.empty():
                            queue.get_nowait()
                        queue.put_nowait({"kind": "resync_required", "payload": {"reason": "slow_client"}})

            manager.add_sink(sink)
            try:
                replay = await manager.events.session_replay(session_id, after=after, limit=1000)
                watermark = int(replay["watermark"])
                hello = {
                    "session_id": session_id,
                    "event_seq": watermark,
                    "history_revision": replay["history_revision"],
                    "runtime_epoch": replay["runtime_epoch"],
                }
                yield f"event: hello\ndata: {json.dumps(hello)}\n\n"
                # A new page already loaded the materialized transcript, so it joins at the
                # current boundary. Only reconnects ask for replay; treating a missing cursor as
                # zero would replay the whole lifetime of every session whenever its page opens.
                if fresh:
                    replay = {**replay, "events": [], "resync_required": False}
                    after = watermark
                if replay["resync_required"] or after > watermark:
                    payload = {k: v for k, v in replay.items() if k != "events"}
                    if after > watermark:
                        payload.update({"resync_required": True, "reason": "cursor_ahead"})
                    yield f"event: resync_required\ndata: {json.dumps(payload)}\n\n"
                    return
                last_sent = after
                while True:
                    for envelope in replay["events"]:
                        last_sent = int(envelope["event_seq"])
                        yield f"id: {last_sent}\nevent: {envelope['kind']}\ndata: {json.dumps(envelope, default=str)}\n\n"
                    if last_sent >= watermark:
                        break
                    replay = await manager.events.session_replay(
                        session_id,
                        after=last_sent,
                        through=watermark,
                        limit=1000,
                    )
                    if replay["resync_required"] or not replay["events"]:
                        payload = {k: v for k, v in replay.items() if k != "events"}
                        payload.update({"resync_required": True, "reason": "replay_gap"})
                        yield f"event: resync_required\ndata: {json.dumps(payload)}\n\n"
                        return
                while True:
                    if await request.is_disconnected():
                        return
                    try:
                        envelope = await asyncio.wait_for(queue.get(), timeout=15)
                    except TimeoutError:
                        yield ": keepalive\n\n"
                        continue
                    name = str(envelope.get("kind") or "")
                    sequence = int(envelope.get("event_seq") or 0)
                    ephemeral = "ephemeral" in envelope
                    if not ephemeral and sequence <= last_sent:
                        continue
                    if not ephemeral:
                        last_sent = sequence
                    event_id = f"id: {sequence}\n" if not ephemeral else ""
                    yield f"{event_id}event: {name}\ndata: {json.dumps(envelope, default=str)}\n\n"
                    if name == "resync_required":
                        return
            finally:
                manager._sinks.remove(sink)

        return StreamingResponse(gen(), media_type="text/event-stream")

    @api.get("/api/events")
    async def events_stream(
        request: Request,
        types: str = "",
        client: str = Query("", max_length=64, pattern=r"^[A-Za-z0-9_-]*$"),
        kind: Literal["browser", "pwa", "telegram", "window", "launcher", "cli"] = "browser",
        after: int | None = Query(None, ge=0),
        session: str = Query("", max_length=64, pattern=r"^[A-Za-z0-9_-]*$"),
        _: dict[str, Any] = Depends(auth),
    ) -> StreamingResponse:
        """Everything that happens to sessions, terminals, staff and notifications, as one stream.

        ``after`` (or ``Last-Event-ID`` on a browser's own reconnect) resumes past a cursor; without
        either the stream is live from now. ``kind`` and ``client`` say who is listening, which the
        presence of the operator will be read from. ``session`` narrows it to one session's events:
        a terminal reads only the conversations it may drive, and its door requires it.
        """
        wanted = tuple(t for t in (part.strip() for part in types.split(",")) if t)
        if len(wanted) > EVENT_TYPES_MAX or not all(EVENT_TYPE_RE.fullmatch(t) for t in wanted):
            raise HTTPException(400, f"types: at most {EVENT_TYPES_MAX} dotted lower-case names or prefixes ending in '.'")
        cursor = after
        if cursor is None:
            # A browser's own EventSource reconnect sends this; a malformed one is treated as no cursor
            # (live from now), because the client cannot correct a header it did not write.
            last = request.headers.get("last-event-id", "").strip()
            cursor = int(last) if last.isdigit() else None
        flt = EventFilter(types=wanted or streamed_types(), session_id=session or None)
        presence = manager.presence

        # A live link's visitor is not the operator looking: counted as presence, their open page would
        # hold back the operator's notifications for a conversation the operator is not watching.
        visiting = _.get("via") == "share"

        async def opened() -> None:
            if not visiting:
                await presence.stream_opened(client, kind)

        async def closed() -> None:
            if not visiting:
                await presence.stream_closed(client, kind)

        keep = None
        if visiting:
            # The door narrows the stream to the link's session; what of that session the visitor may see
            # is narrowed here, by type and by the link's terminal setting (``events.visitor_keeps``).
            row = await app.db.fetchone("SELECT policy FROM session_shares WHERE id = ?", (str(_.get("share") or ""),))
            terminals = share_policy.terminals(share_policy.parse(row["policy"] if row is not None else None))
            boxed: set[str] = set()
            if terminals == "container":
                rows = await app.db.fetchall("SELECT id FROM terminals WHERE owner_kind = 'session' AND owner_id = ? AND env = 'container'", (session,))
                boxed = {str(found["id"]) for found in rows}
            keep = visitor_keeps(terminals, boxed)
        frames = event_stream(
            manager.bus, flt, after=cursor, is_disconnected=request.is_disconnected, client=client, kind=kind,
            on_open=opened, on_close=closed, keep=keep,
        )
        headers = {"Cache-Control": "no-store", "X-Accel-Buffering": "no"}
        return StreamingResponse(frames, media_type="text/event-stream", headers=headers)

    @api.post("/api/presence", status_code=204)
    async def report_presence(body: PresenceBody, _: dict[str, Any] = Depends(auth)) -> Response:
        """What one window shows, re-sent every 20 s while it is visible and whenever that changes.

        Nothing is written to the database here except the language and time zone when they change:
        every visible tab calls this three times a minute.
        """
        limits = (("sessions", body.sessions, MAX_SESSIONS), ("terminals", body.terminals, MAX_TERMINALS), ("projects", body.projects, MAX_PROJECTS))
        for name, ids, most in limits:
            if len(ids) > most or any(not item or len(item) > MAX_ID_LENGTH for item in ids):
                raise HTTPException(400, f"{name}: at most {most} ids of at most {MAX_ID_LENGTH} characters")
        sessions = list(body.sessions)
        device = str(_.get("device") or "") if _.get("via") == "device" else ""
        if device:
            # A terminal reports only conversations it may drive: what it names beyond them would
            # mark them as followed by it, and hold back their notifications, without any right to.
            devices = app.extensions.get("remote_devices")
            sessions = [sid for sid in sessions if devices is not None and await devices.in_scope(device, sid)]  # type: ignore[attr-defined]
        await manager.presence.report(
            PresenceReport(
                client=body.client, kind=body.kind, visible=body.visible, focused=body.focused,
                sessions=tuple(sessions), terminals=tuple(body.terminals), projects=tuple(body.projects),
                screen=body.screen, lang=body.lang, tz=body.tz,
            )
        )
        remote_live = app.extensions.get("remote_control")
        if device and remote_live is not None:
            await remote_live.reported(device, body.client, sessions if body.visible else [])  # type: ignore[attr-defined]
        return Response(status_code=204)

    @api.get("/api/sessions/{session_id}/tool-results/{call_id}")
    async def tool_result(session_id: str, call_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """The whole text of one tool result, for the listing's preview to expand.

        ``complete`` is false only when the result was masked and its stored original is gone; the
        text is then the placeholder's own account of it, and the app says so.

        The transcript is written when a run ends, so a result of the run still going is not in it
        yet; asked for one, this answered 404 and the app showed an error under a result it had just
        drawn from the live stream. The run's own history holds it in memory, and the stream's stored
        envelope holds what the app was shown, so those are read next, in that order. When none has
        it and the session is running, ``pending`` says to ask again once the step is saved.
        """
        state = await manager.get_state(session_id)
        if state is None:
            raise HTTPException(404, "no such session")
        block = await result_block(state, session_id, call_id)
        if block is not None:
            text, complete = await full_tool_result(block, manager.blobs, TENANT)
            return {"id": call_id, "content": redact.shared().redact_tool_data(text), "is_error": block.is_error, "length": len(text), "complete": complete}
        streamed = await manager.events.session_tool_result(session_id, call_id)
        if streamed is not None:
            text, is_error = streamed
            return {"id": call_id, "content": redact.shared().redact_tool_data(text), "is_error": is_error, "length": len(text), "complete": True}
        if state.running:
            return {"id": call_id, "content": None, "is_error": False, "length": None, "complete": False, "pending": True}
        raise HTTPException(404, "no such tool result")

    async def result_block(state: Any, session_id: str, call_id: str) -> ToolResultBlock | None:
        """The result block of one call: from the saved transcript, else from the run still going."""
        messages = await manager.sessions.messages_for_call(session_id, call_id)
        if state.engine is not None:
            messages = [*messages, *reversed(state.engine.history)]
        for message in messages:
            for block in message.content_blocks:
                if isinstance(block, ToolResultBlock) and block.tool_call_id == call_id:
                    return block
        return None

    @api.get("/api/sessions/{session_id}/tool-results/{call_id}/images/download")
    async def tool_result_image(session_id: str, call_id: str, path: str, _: dict[str, Any] = Depends(auth)) -> Response:
        """One picture a tool returned with its result, by the call and its place (``image-<n>.<ext>``).

        Shaped as a file download so the app's file viewer and thumbnails read it the way they read
        any other file of the session. The picture is found through the session's own history, never
        by a blob reference the app sends, so one session's screen cannot read another's pictures.
        """
        found = re.fullmatch(r"image-(\d{1,3})(?:\.[A-Za-z0-9]{1,5})?", path)
        if found is None:
            raise HTTPException(404, "no such picture")
        state = await manager.get_state(session_id)
        if state is None:
            raise HTTPException(404, "no such session")
        block = await result_block(state, session_id, call_id)
        index = int(found.group(1)) - 1
        if block is None or not 0 <= index < len(block.images):
            raise HTTPException(404, "no such picture")
        image = block.images[index]
        if image.data is not None:
            data = image.data
        else:
            try:
                data = await manager.blobs.get(TENANT, str(image.blob_ref))
            except Exception:  # noqa: BLE001 — a pruned blob is a picture that is gone, not a server fault
                raise HTTPException(404, "the picture is no longer kept") from None
        # A call's pictures never change, so the browser may keep them as long as it likes.
        return Response(content=data, media_type=sniffed_mime(data, image.mime_type), headers={"Cache-Control": "private, max-age=86400"})

    @api.get("/api/sessions/{session_id}/sent/{call_id}/download")
    async def sent_file(request: Request, session_id: str, call_id: str, _: dict[str, Any] = Depends(auth)) -> Response:
        """The file a SendFile call handed over, by that call: the app attaches it under the answer, wherever the file lives."""
        state = await manager.get_state(session_id)
        if state is None:
            raise HTTPException(404, "no such session")
        for message in await manager.sessions.messages_for_call(session_id, call_id):
            for block in message.content_blocks:
                if isinstance(block, ToolUseBlock) and block.tool_call_id == call_id:
                    if block.name != "SendFile":
                        raise HTTPException(404, "that call did not send a file")
                    try:
                        arguments = json.loads(block.arguments_json or "{}")
                    except ValueError:
                        arguments = {}
                    raw = arguments.get("path") if isinstance(arguments, dict) else None
                    if not isinstance(raw, str) or not raw.strip():
                        raise HTTPException(404, "the call named no file")
                    if arguments.get("zip") is True:
                        # A folder was sent as its archive, which SendFile writes beside it under the
                        # folder's name: the same rule read back, since the call names only the folder.
                        raw = raw.strip().rstrip("/\\") + ".zip"
                    if state.project is not None and manager.is_orchestrator(state):
                        return await _sent_by_orchestrator(state.project, raw.strip(), request.headers.get("range", ""))
                    backend = state.services.exec_backend if state.services is not None else None
                    if machine_of(backend) == "host":
                        # The call ran on the host and named a file there, which this process cannot open.
                        return await _sent_from_host(state, raw.strip(), request.headers.get("range", ""))
                    if foreign_paths(backend):
                        # The call ran on the operator's terminal: the file is read back through it.
                        return await _sent_from_machine(state, raw.strip())
                    candidate = Path(raw).expanduser()
                    target = candidate if candidate.is_absolute() else state.workspace / candidate
                    # The path is read back out of the transcript, so it is checked again rather than
                    # trusted: a project whose folder has moved since the call must not serve the old one.
                    if state.services is not None and not state.services.contains(target):
                        raise HTTPException(403, "that file is outside this project")
                    if not target.is_file():
                        raise HTTPException(404, "the file is gone")
                    return FileResponse(target, media_type=mimetypes.guess_type(target.name)[0] or "application/octet-stream", filename=target.name, headers={"Access-Control-Allow-Origin": "https://web.telegram.org"})
        raise HTTPException(404, "no such call")

    @api.get("/api/sessions/{session_id}/attachments")
    async def session_attachments_list(session_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """What was attached in this chat, oldest message first: the files the operator sent and the ones the
        agent handed over (SendFile, and media placed in an answer), each with the address that serves it.

        Read from the transcript on request, never on a poll: one scan of the session's stored text.
        """
        if await manager.get_state(session_id) is None:
            raise HTTPException(404, "no such session")
        views = await manager.sessions.list_file_views(session_id)
        sent = [str(call["id"]) for view in views for call in view.get("tool_calls") or [] if call.get("name") == "SendFile" and call.get("id")]
        answers = await manager.sessions.tool_result_views(session_id, sent) if sent else []
        return {"attachments": session_attachments.listing(session_id, views, answers)}

    @api.get("/api/sessions/{session_id}/attachments/download")
    async def attachment_file(session_id: str, path: str, _: dict[str, Any] = Depends(auth)) -> Response:
        """A file the operator attached to a message of this session, by its name in the session's inbox.

        Only that: ``path`` is a bare file name, and the file it names must lie directly in the inbox
        once every link is followed. The inbox is in the session's workspace, which the agent writes,
        so a link it left there pointing elsewhere is refused rather than followed. The copy read is
        the one this process made when the message arrived; a session working on the host was handed
        its own copy, which this does not need to reach. A window over a chat keeps its inbox in the
        state volume instead (``SessionManager.inbox_of``).
        """
        state = await manager.get_state(session_id)
        if state is None:
            raise HTTPException(404, "no such session")
        if not attached_files.inbox_name_ok(path):
            raise HTTPException(400, "an attachment is named by its file name alone")
        inbox = manager.inbox_of(state)
        target = inbox / path
        try:
            inside = not target.is_symlink() and target.resolve().parent == inbox.resolve()
        except OSError:
            inside = False
        if not inside:
            raise HTTPException(403, "that is not an attachment of this session")
        if not target.is_file():
            raise HTTPException(404, "the file is gone")
        return FileResponse(
            target,
            media_type=mimetypes.guess_type(target.name)[0] or "application/octet-stream",
            filename=target.name,
            headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=3600"},
        )

    async def _sent_by_orchestrator(project: Any, raw: str, range_header: str) -> Response:
        """A file an orchestrator sent, read back from the project folder it lies in — a staff
        worktree in one included, on the host through the bridge — by the same rule its SendFile
        delivered it under. Its own directory holds nothing it could have sent."""
        try:
            folder, path = locate_deliverable(project, raw)
        except FileRefused as exc:
            raise HTTPException(403, str(exc)) from exc
        rel = posixpath.relpath(path, posixpath.normpath(str(folder.path)))
        if folder.local(manager.projects.local_env):
            return _file_response(Path(folder.path), rel)
        if folder.env == "host":
            return await _host_pane(str(folder.path)).download(rel, range_header)
        raise HTTPException(404, f"{folder.path} is in the {folder.env}, which nothing here reaches")

    async def _sent_from_host(state: Any, raw: str, range_header: str) -> Response:
        """A file a session working on the host sent, read back through the bridge: relative to its
        folder there, or absolute inside it or inside another host folder of its project the session
        may read. Anything else is refused, as a local path outside the project is."""
        services = state.services
        work = posixpath.normpath(str(services.workspace_dir))
        roots = [work]
        if state.project is not None:
            roots += [posixpath.normpath(str(f.path)) for f in state.project.folders if f.env == "host" and services.contains(f.path)]
        if not raw.startswith("/"):
            return await _host_pane(work).download(raw, range_header)
        target = posixpath.normpath(raw)
        for root in sorted(set(roots), key=len, reverse=True):
            if target == root or target.startswith(root.rstrip("/") + "/"):
                return await _host_pane(root).download(posixpath.relpath(target, root), range_header)
        raise HTTPException(403, "that file is outside this project")

    async def _sent_from_machine(state: Any, raw: str) -> Response:
        """A file a remote conversation sent, read back from the operator's machine through its
        terminal, whole and bounded: inside the folder the conversation is bound to, as its tools
        were. A terminal that is away answers 503; the file is still there when it is back."""
        services = state.services

        def slashed(path: str) -> str:
            # A Windows terminal spells its paths with backslashes; compared here in one spelling.
            return posixpath.normpath(path.replace("\\", "/"))

        work = str(services.workspace_dir)
        target = raw if raw.startswith("/") or (len(raw) > 2 and raw[1] == ":") else f"{work}/{raw}"
        if slashed(target) != slashed(work) and not slashed(target).startswith(slashed(work).rstrip("/") + "/"):
            raise HTTPException(403, "that file is outside this conversation's folder")
        try:
            data = await services.fs.read_bytes(Path(target), limit=SENT_FROM_MACHINE_MAX)
        except FileNotFoundError:
            raise HTTPException(404, "the file is gone") from None
        except ValueError as exc:
            raise HTTPException(413, str(exc)) from None
        except OSError as exc:
            raise HTTPException(503, str(exc)) from None
        name = posixpath.basename(slashed(target)) or "file"
        return Response(data, media_type=mimetypes.guess_type(name)[0] or "application/octet-stream", headers={"Content-Disposition": f'attachment; filename="{name}"'})

    @api.post("/api/media/access")
    async def media_access(request: Request, _: dict[str, Any] = Depends(auth)) -> JSONResponse:
        """Give native audio/video elements the same authenticated browser session as API fetches."""
        response = JSONResponse({"ok": True})
        await sign_in(response, request)
        return response

    @api.get("/api/sessions/{session_id}/media/{presentation_id}/download")
    async def media_download(session_id: str, presentation_id: str, path: str, _: dict[str, Any] = Depends(auth)) -> Response:
        """An attached item in the shape every file of the app is fetched in, ``{base}/download?path=…``:
        ``path`` is ``<item id>/<file name>``, so the panel's preview names the kind by the name (a
        document, a spreadsheet) and a download link carries the token as any other does.

        A picture or a clip is answered as an attachment here too, unlike at ``/content``: this is
        the address the save buttons point at, and a webview that ignores the link's ``download``
        attribute navigated to an inline answer and replaced the whole app with the picture. The
        preview reads the bytes with a fetch, which the disposition does not touch."""
        item_id = path.split("/", 1)[0]
        return await _media_file(session_id, presentation_id, item_id, save=True)

    @api.get("/api/sessions/{session_id}/media/{presentation_id}/{item_id}/content")
    async def media_content(
        session_id: str,
        presentation_id: str,
        item_id: str,
        _: dict[str, Any] = Depends(auth),
    ) -> Response:
        return await _media_file(session_id, presentation_id, item_id, save=False)

    async def _media_file(session_id: str, presentation_id: str, item_id: str, *, save: bool) -> Response:
        if await manager.get_state(session_id) is None:
            raise HTTPException(404, "no such session")
        item = await manager.media.item(session_id, presentation_id, item_id)
        if item is None:
            raise HTTPException(404, "no such media")
        remote = str(item.get("source_url") or "")
        if remote:
            # The browser loads the link. This redirect is only for a download that still hits the content route.
            if not remote.startswith(("https://", "http://")):
                raise HTTPException(410, "media link is not usable")
            return RedirectResponse(remote, status_code=302)
        path = manager.blobs.path_of(MEDIA_TENANT, str(item["blob_ref"]))
        if not path.is_file():
            raise HTTPException(410, "media bytes are gone")
        if not intact(item, path):
            raise HTTPException(410, "this file was stored damaged; ask for it to be sent again")
        return FileResponse(
            path,
            media_type=str(item["mime_type"]),
            filename=str(item["filename"]),
            # A picture or a clip is shown by the page's own element. Any other file is handed over
            # as a download: an attached HTML page or SVG opened inline would run on the app's origin.
            content_disposition_type="attachment" if save or item["kind"] == "file" else "inline",
            headers={"Cache-Control": "private, max-age=31536000, immutable", "X-Content-Type-Options": "nosniff"},
        )

    async def companion_turn(session_id: str) -> None:
        """A message into the companion's own session by the ordinary routes is one of its text turns."""
        extension = app.extensions.get("companion")
        if extension is not None:
            await extension.before_session_turn(session_id)

    async def panel_wrote(session_id: str, who: dict[str, Any]) -> None:
        """The operator wrote into a conversation from a side panel: it is held from that Chrome now."""
        await mark_panel_session(manager, session_id)
        found = app.extensions.get("browser")
        if found is not None:
            await hold_in_chrome(found, session_id, str(who.get("device") or ""))

    @api.post("/api/sessions/{session_id}/messages")
    async def send_message(session_id: str, body: SendMessageBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        text, reply = body.text, None
        if _.get("via") == "panel":
            await panel_wrote(session_id, _)
        visitor = visitor_mark(_)
        if body.reply_to is not None:
            # The message names what it answers, in words the model reads and a reference the app
            # draws: a complaint about a member's missing instruction was once taken for one about
            # another member's work, reported in the same minutes.
            found = await manager.sessions.expand_transcript(session_id, body.reply_to.seq, body.reply_to.seq)
            if not found:
                raise HTTPException(404, "that message is not in this conversation")
            excerpt = " ".join(body.reply_to.excerpt.split())[:300] or " ".join(without_turn_context(message_text(found[0][1])).split())[:300]
            reply = {"seq": body.reply_to.seq, "excerpt": excerpt}
            text = f"[In reply to: «{excerpt}»]\n{body.text}"
        viewed = await view_context.block_for(manager, session_id, body.artifact_context)
        try:
            await companion_turn(session_id)
            with visit(_):
                run_id = await manager.submit(
                    session_id,
                    text,
                    view_context=viewed,
                    steer=body.steer,
                    interrupt=body.interrupt and body.steer,
                    follow_up=body.follow_up,
                    expected_running=body.expected_running,
                    client_message_id=body.client_message_id or None,
                    reply_to=reply,
                    # The operator's secrets are the operator's to hand over, never a visitor's.
                    secrets=() if visitor else body.secrets,
                    via=front_of(_),
                    visitor=visitor,
                    # The app draws the message itself, as translating, and should not wait on the translator.
                    background_translation=True,
                )
        except KeyError as exc:
            raise HTTPException(404, "no such session") from exc
        except ReceiptConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc
        # Read before any await: the delivery runs on its own and takes the message off the list when done.
        translating = translating_entry(session_id, body.client_message_id)
        receipt = await manager.live.receipt(session_id, body.client_message_id) if body.client_message_id else None
        return {"run_id": run_id, **({"receipt": receipt} if receipt is not None else {}), **({"translating": translating} if translating else {})}

    def translating_entry(session_id: str, client_message_id: str | None) -> dict[str, Any] | None:
        """The acknowledged message still with the translator, which the send is answered with instead of a receipt."""
        return next((entry for entry in manager.translating(session_id) if client_message_id and entry["id"] == client_message_id), None)

    @api.post("/api/sessions/{session_id}/upload")
    async def upload(
        session_id: str,
        text: str = Form(""),
        client_message_id: str = Form("", max_length=64),
        steer: bool = Form(False),
        interrupt: bool = Form(False),
        follow_up: bool = Form(False),
        expected_running: bool | None = Form(None),
        files: list[UploadFile] = File(default=[]),
        secret_names: str = Form("", alias="secrets", max_length=1200),
        artifact_context: str = Form(""),
        _: dict[str, Any] = Depends(auth),
    ) -> dict[str, Any]:
        """Send a message with attachments (or attachments alone) from the Mini App. ``secrets`` is a comma-separated
        list of the operator's secrets' names the message carries; ``artifact_context`` the view context of an
        open artifact as JSON text, dropped when it is not one."""
        state = await manager.get_state(session_id)
        if state is None:
            raise HTTPException(404, "no such session")
        if _.get("via") == "panel":
            await panel_wrote(session_id, _)
        staging = manager.settings.state_dir / "upload-staging"
        staging.mkdir(parents=True, exist_ok=True)
        attachments: list[Attachment] = []
        try:
            for upload_file in files:
                # Either separator ends a directory: a Windows client may name a pasted file by its
                # whole clipboard path, and on a POSIX host that path is one long name with backslashes.
                name = PureWindowsPath(upload_file.filename or "file").name or "file"
                target = staging / f"{secrets.token_hex(16)}.part"
                digest = hashlib.sha256()
                with target.open("wb") as fh:
                    while chunk := await upload_file.read(1 << 20):
                        digest.update(chunk)
                        fh.write(chunk)
                attachments.append(
                    Attachment(
                        path=target,
                        name=name,
                        content_sha256=digest.hexdigest(),
                        mime_type=upload_file.content_type or mimetypes.guess_type(name)[0] or "application/octet-stream",
                    )
                )
            if not text.strip() and not attachments:
                raise HTTPException(400, "nothing to send")
            body = text.strip() or ("Files attached." if len(attachments) > 1 else "File attached.")
            viewed = await view_context.block_for(manager, session_id, view_context.loads(artifact_context))
            await companion_turn(session_id)
            with visit(_):
                run_id = await manager.submit(
                    session_id,
                    body,
                    attachments,
                    steer=steer,
                    interrupt=interrupt and steer,
                    follow_up=follow_up,
                    expected_running=expected_running,
                    client_message_id=client_message_id or None,
                    secrets=[] if visitor_mark(_) else [name.strip() for name in secret_names.split(",") if name.strip()],
                    visitor=visitor_mark(_),
                    view_context=viewed,
                    # A translated message keeps its files: the delivery renames them away from the staging below.
                    background_translation=True,
                )
            translating = translating_entry(session_id, client_message_id)
        except ReceiptConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc
        finally:
            for attachment in attachments:
                attachment.path.unlink(missing_ok=True)
        receipt = await manager.live.receipt(session_id, client_message_id) if client_message_id else None
        return {
            "run_id": run_id,
            "files": [item.stored_name or item.name or item.path.name for item in attachments],
            **({"receipt": receipt} if receipt is not None else {}),
            **({"translating": translating} if translating else {}),
        }

    @api.get("/api/asr")
    async def asr_status(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Whether the site may offer a microphone: something here can turn a recording into words."""
        asr = app.config.asr
        chain = note_transcribers(app.speech, app.config)
        reason = ""
        if asr_configured(asr):
            try:
                effective_asr(asr, manager)
            except TranscriptionError as exc:
                reason = str(exc)
                chain = [who for who in chain if who.kind != "cloud"]
        elif not chain:
            reason = "no speech-to-text endpoint or local model is chosen"
        return {
            "configured": bool(chain),
            "reason": "" if chain else reason,
            "provider": asr.provider,
            "model": asr.model,
            "max_seconds": asr.max_seconds,
            "autosend": asr.autosend,
            "transcriber": asr.transcriber,
            "fallback": asr.fallback,
            # What will actually be tried, in order, after the settings met what is installed.
            "chain": [{"kind": who.kind, "model": who.model} for who in chain],
            "local": app.speech.state(),
        }

    async def transcribe_into(kept: Path, audio: UploadFile | None, recording: str, *, local_only: bool = False, session_id: str | None = None, tidy_words: bool = True) -> dict[str, Any]:
        """A recording from the site's microphone → its words, marked as a transcript, for a composer.

        A recording that could not be transcribed is kept in ``kept``, not deleted: the error names
        it, and a retry sends that name instead of the audio again. A long voice note used to be lost
        whole to one refusal from the endpoint; now nothing the operator said leaves this host's disk
        until its words have.

        With ``[asr] cleanup`` on, the words are tidied first and the raw ones ride beside them (``raw``,
        ``raw_text``), so the composer can give back what the recogniser heard. Not for a live link's
        visitor: tidying is a model call on the operator's account that the link's spending does not count.
        """
        if not recogniser_available(app.speech, app.config):
            raise refusal(409, "speech-to-text is not set up (Settings → Voice input)", SPEECH_RECOGNITION)
        forget_old_recordings(kept)
        if recording:
            if not KEPT_NAME.fullmatch(recording) or not (kept / recording).is_file():
                raise HTTPException(404, "that recording is no longer kept; send the audio again")
            target = kept / recording
        elif audio is not None:
            suffix = Path(audio.filename or "").suffix or mimetypes.guess_extension((audio.content_type or "").split(";")[0]) or ".webm"
            if not re.fullmatch(r"\.[A-Za-z0-9]{1,5}", suffix):
                suffix = ".webm"
            kept.mkdir(parents=True, exist_ok=True)
            target = kept / f"{secrets.token_hex(6)}{suffix.lower()}"
            size = 0
            try:
                with target.open("wb") as fh:
                    while chunk := await audio.read(1 << 20):
                        size += len(chunk)
                        if size > VOICE_NOTE_MAX:
                            raise HTTPException(413, f"a recording may be up to {VOICE_NOTE_MAX >> 20} MB")
                        fh.write(chunk)
            except BaseException:
                # A half-written upload is not a recording worth keeping: the browser still has it.
                target.unlink(missing_ok=True)
                raise
        else:
            raise HTTPException(422, "send the audio, or the name of a kept recording")
        try:
            transcript = await transcribe_recording(app.speech, app.config, manager, target, local_only=local_only)
        except TranscriptionError as exc:
            logger.warning("voice note %s kept after a failed transcription: %s", target.name, exc)
            raise HTTPException(502, {"message": str(exc), "recording": target.name}) from exc
        target.unlink(missing_ok=True)
        heard: dict[str, Any] = {"transcript": transcript, "text": voice_note_text(transcript), "autosend": app.config.asr.autosend}
        if app.config.asr.cleanup and tidy_words:
            tidied = await tidy.tidy(manager, transcript, session_id=session_id)
            if tidied.model:
                heard.update(transcript=tidied.text, text=voice_note_text(tidied.text), raw=transcript, raw_text=voice_note_text(transcript), tidied_by=tidied.model)
            if tidied.error:
                heard["tidy_error"] = tidied.error
        return heard

    def forget_kept(kept: Path, recording: str) -> dict[str, Any]:
        if not KEPT_NAME.fullmatch(recording):
            raise HTTPException(404, "no such recording")
        path = kept / recording
        existed = path.is_file()
        path.unlink(missing_ok=True)
        return {"deleted": existed}

    async def session_recordings(session_id: str) -> Path:
        state = await manager.get_state(session_id)
        if state is None:
            raise HTTPException(404, "no such session")
        # Beside the session's attachments: a side chat's microphone keeps its recording in the side
        # chat's own inbox, never in the folder of the chat it reads.
        return manager.inbox_of(state) / KEPT_RECORDINGS

    def new_chat_recordings() -> Path:
        # A note spoken on the start page belongs to no session yet: it waits in the host's state,
        # not in a workspace that does not exist until the message is sent.
        return settings.state_dir / KEPT_RECORDINGS

    @api.post("/api/sessions/{session_id}/transcribe")
    async def transcribe_audio(
        session_id: str,
        audio: UploadFile | None = File(None),
        recording: str = Form(""),
        _: dict[str, Any] = Depends(auth),
    ) -> dict[str, Any]:
        """A voice note in a session's composer; see ``transcribe_into``.

        A live link's visitor's note is the link's spending like any call their turn makes. A local model
        costs nothing and is counted as nothing. The endpoint is priced by nobody here, so under a money
        limit it is what an unpriced model is: left out unless the link allows unpriced models, and the
        note refused when nothing else can hear it. Before, it ran outside the link's spend whatever the
        link said."""
        local_only = False
        visitor = _.get("via") == "share"
        if visitor:
            row = await app.db.fetchone("SELECT policy FROM session_shares WHERE id = ?", (str(_.get("share") or ""),))
            policy = share_policy.parse(row["policy"] if row is not None else None)
            local_only = policy.get("budget_usd") is not None and policy.get("allow_unpriced") is False
            if local_only and not any(who.kind != CLOUD for who in note_transcribers(app.speech, app.config)):
                raise HTTPException(403, {"message": "this link counts what it spends and the speech-to-text service has no known price; type the message instead",
                                          "code": "unpriced"})
        return await transcribe_into(await session_recordings(session_id), audio, recording, local_only=local_only, session_id=session_id, tidy_words=not visitor)

    @api.delete("/api/sessions/{session_id}/transcribe/{recording}")
    async def forget_recording(session_id: str, recording: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Let go of a kept recording: the operator attached it as a file, or discarded it."""
        return forget_kept(await session_recordings(session_id), recording)

    @api.post("/api/transcribe")
    async def transcribe_new_chat(
        audio: UploadFile | None = File(None),
        recording: str = Form(""),
        _: dict[str, Any] = Depends(auth),
    ) -> dict[str, Any]:
        """A voice note in the start page's composer, before there is a session to keep it in."""
        return await transcribe_into(new_chat_recordings(), audio, recording)

    @api.delete("/api/transcribe/{recording}")
    async def forget_new_chat_recording(recording: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Let go of a recording kept for the start page's composer."""
        return forget_kept(new_chat_recordings(), recording)

    # -- the companion: its profile, its turns, its call, its tabs ---------------------

    def voice() -> Any:
        """The companion extension, or a plain refusal: it is optional and can be switched off."""
        extension = app.extensions.get("companion")
        if extension is None:
            raise HTTPException(503, "the companion is not installed")
        if not app.config.companion.enabled:
            raise HTTPException(503, "the companion is switched off in the configuration")
        return extension

    async def voice_view() -> dict[str, Any]:
        """What the page needs to decide how to listen and how to speak: the model, the endpoints, the agents.

        Both the page's poll and the model change answer with this, so a change is shown by the same
        reading that a reload would produce rather than by what the app hoped it had just done.
        """
        extension = app.extensions.get("companion")
        if extension is None or not app.config.companion.enabled:
            # The model is still named and still choosable with the page switched off: which model a
            # companion would answer with is a decision the operator can make before switching it on.
            # Validated here as well as on the enabled path: a preset id that names nothing would
            # reach the picker as a value no option carries, and a select given one silently shows
            # its first entry instead — so the page would draw a choice the file does not hold.
            preset = app.config.companion.preset if app.config.companion.preset in app.config.presets else ""
            background = app.config.companion.background_preset if app.config.companion.background_preset in app.config.presets else ""
            return {
                "enabled": False,
                "session_id": "",
                "preset": preset,
                "effort": app.config.companion.effort,
                "background_effort": app.config.companion.background_effort,
                "using": "",
                "model": "",
                "background_preset": background,
                "background_model": "",
                "presets": model_options(app.config),
                "tts": {"configured": False},
                "stt": {"configured": False},
                "agents": [],
                "listening": False,
            }
        state = await extension.voice_state()
        # Which recogniser the page should use is decided here rather than in the extension: the
        # extension knows about endpoints, and a local model is not one.
        spoken = app.tts.state()
        tts = dict(state.get("tts") or {})
        tts["local"] = spoken
        # Which of the three actually speaks, said once here so the page does not have to work it out
        # from three flags. The order is the same one `voice_tts` enforces below.
        if spoken["active"]:
            # Opening the page is the third free moment to build the synthesiser — the operator is
            # looking at the orb and has not said anything yet. What comes back is where that load
            # is, and until it says ready the page speaks the first answer in the browser's own voice
            # rather than holding it back.
            load = app.tts.warm()
            tts.update(
                configured=True, reason="", kind="local", voice=spoken["label"],
                state=load["state"] if load["state"] != "idle" else spoken["state"],
                loaded_in_ms=load["loaded_in_ms"], error=load["error"],
            )
        else:
            # Nothing is built anywhere else: an endpoint and the browser's own synthesiser both
            # speak the moment they are asked, so the page never draws a wait for them.
            tts["kind"] = "endpoint" if tts.get("configured") else "browser"
            tts["state"] = "error" if spoken["voice"] and not spoken["active"] else "ready"
            tts["loaded_in_ms"] = 0
            tts["error"] = spoken["error"] if spoken["voice"] and not spoken["active"] else ""
        tts["last_turn"] = extension.last_turn()
        state["tts"] = tts
        local = app.speech.state()
        stt = dict(state.get("stt") or {})
        stt["local"] = local
        if local["active"]:
            stt["configured"] = True
            stt["reason"] = ""
            stt["model"] = local["label"]
            # Opening the page is the second free moment to load the weights — the operator is looking
            # at the microphone and has not tapped it yet. What comes back is where that load is, and
            # the page keeps the microphone closed until it says ready.
            load = app.speech.warm()
            stt["kind"] = "local"
            stt["state"] = load["state"]
            stt["loaded_in_ms"] = load["loaded_in_ms"]
            stt["error"] = load["error"]
        else:
            # Nothing is loaded anywhere else: an endpoint and the browser's own recogniser are both
            # ready the moment they are asked, so the page never waits on them.
            stt["kind"] = "endpoint" if stt.get("configured") else "browser"
            stt["state"] = "ready"
            stt["loaded_in_ms"] = 0
            stt["error"] = ""
        state["stt"] = stt
        return state

    @api.get("/api/companion")
    async def companion_profile(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Who the companion is and what it is doing. Every client — the page, the desktop's tray and
        quick chat — codes against this shape, so it changes only by adding fields."""
        extension = app.extensions.get("companion")
        if extension is None:
            raise HTTPException(503, "the companion is not installed")
        return {**await extension.profile(), "enabled": app.config.companion.enabled}

    @api.put("/api/companion")
    async def companion_save(body: CompanionProfileBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        try:
            profile = await voice().save_profile(name=body.name, avatar=body.avatar)
        except ValidationError as exc:
            raise HTTPException(400, "; ".join(str(e.get("msg") or "") for e in exc.errors())) from exc
        return {**profile, "enabled": app.config.companion.enabled}

    @api.patch("/api/companion")
    async def companion_patch(body: CompanionPauseBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Pause or resume, for clients that write the profile rather than press a button (the desktop's tray)."""
        return {**await voice().pause(body.paused), "enabled": app.config.companion.enabled}

    @api.post("/api/companion/pause")
    async def companion_pause(body: CompanionPauseBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        return {**await voice().pause(body.paused), "enabled": app.config.companion.enabled}

    def companion_staging() -> Path:
        return settings.state_dir / "upload-staging" / "companion"

    @api.post("/api/companion/attachments")
    async def companion_attach(file: UploadFile = File(...), _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Stage a file for a companion message and return its id, which the message names.

        A two-step send rather than the session upload's one form: a client that is not a browser
        page — the desktop's quick chat with a screenshot — sends a message as JSON, and the id is
        what lets that JSON carry a file. A staged file is used once and deleted; one nobody sent is
        swept with the staging folder's other leftovers.
        """
        voice()
        name = PureWindowsPath(file.filename or "file").name or "file"
        staged = companion_staging()
        staged.mkdir(parents=True, exist_ok=True)
        attachment_id = secrets.token_hex(12)
        target = staged / attachment_id
        size = 0
        with target.open("wb") as fh:
            while chunk := await file.read(1 << 20):
                size += len(chunk)
                if size > VOICE_NOTE_MAX:
                    fh.close()
                    target.unlink(missing_ok=True)
                    raise HTTPException(413, f"an attachment may be up to {VOICE_NOTE_MAX >> 20} MB")
                fh.write(chunk)
        mime = file.content_type or mimetypes.guess_type(name)[0] or "application/octet-stream"
        (staged / f"{attachment_id}.json").write_text(json.dumps({"name": name, "mime_type": mime}), encoding="utf-8")
        return {"id": attachment_id, "name": name, "mime_type": mime, "size": size}

    @api.post("/api/companion/message")
    async def companion_message(body: CompanionMessageBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """A text turn in the companion's conversation, from any client."""
        extension = voice()
        staged = companion_staging()
        attachments: list[Attachment] = []
        for attachment_id in body.attachments:
            if not re.fullmatch(r"[0-9a-f]{24}", attachment_id):
                raise HTTPException(400, f"{attachment_id!r} is not an attachment id")
            path, meta = staged / attachment_id, staged / f"{attachment_id}.json"
            if not path.is_file() or not meta.is_file():
                raise HTTPException(404, f"no staged attachment {attachment_id}; upload it again")
            info = json.loads(meta.read_text(encoding="utf-8"))
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            attachments.append(Attachment(path=path, name=str(info.get("name") or "file"), content_sha256=digest, mime_type=str(info.get("mime_type") or "application/octet-stream")))
        try:
            await extension.message(body.text, attachments, source=body.source)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc
        finally:
            for attachment in attachments:
                attachment.path.unlink(missing_ok=True)
                attachment.path.with_name(attachment.path.name + ".json").unlink(missing_ok=True)
        return {"ok": True, "session_id": await extension.session_id(create=False)}

    @api.post("/api/companion/call")
    async def companion_call(body: CompanionCallBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """A page opened or closed a call: while one is open, agents' reports are answered out loud."""
        return {"call": await voice().call(body.on)}

    @api.get("/api/companion/goals")
    async def companion_goals(closed: bool = False, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        return {"goals": await voice().goal_list(include_closed=closed)}

    @api.post("/api/companion/goals")
    async def companion_goal_add(body: CompanionGoalBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        try:
            return await voice().goal_create(title=body.title, brief=body.brief, cadence=body.cadence)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @api.patch("/api/companion/goals/{goal_id}")
    async def companion_goal_edit(goal_id: str, body: CompanionGoalPatch, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        try:
            return await voice().goal_update(goal_id=goal_id, title=body.title, brief=body.brief, status=body.status, cadence=body.cadence)
        except KeyError as exc:
            raise HTTPException(404, "no such goal") from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @api.delete("/api/companion/goals/{goal_id}")
    async def companion_goal_delete(goal_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        extension = voice()
        deleted = await extension.store.delete_goal(goal_id)
        await extension.emit("goals", {})
        return {"deleted": deleted}

    @api.get("/api/companion/activity")
    async def companion_activity(before: int | None = None, limit: int = Query(default=100, ge=1, le=200), _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        return {"items": await voice().activity(limit=limit, before=before)}

    @api.get("/api/companion/schedules")
    async def companion_schedules(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        return await voice().schedules()

    @api.get("/api/companion/computer")
    async def companion_computer(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        return await voice().computer()

    @api.get("/api/companion/tools")
    async def companion_tools(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        return voice().tools()

    @api.get("/api/companion/voice")
    async def voice_status(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        return await voice_view()

    @api.put("/api/companion/model")
    async def voice_model(body: CompanionModelBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Choose the models the companion answers with, from the app rather than from the file.

        An unknown preset is refused rather than written: an id that names nothing would be read back
        as "the default", and the operator would be looking at a choice the installation had quietly
        declined to make. Empty is the one id that means that on purpose.
        """
        raw = app.config.model_dump(mode="json")
        for field, value in (("preset", body.preset), ("background_preset", body.background_preset)):
            if value is None:
                continue
            chosen = value.strip()
            if chosen and chosen not in app.config.presets:
                raise HTTPException(400, f"no such model preset {chosen!r}")
            raw["companion"][field] = chosen
        for field, effort in (("effort", body.effort), ("background_effort", body.background_effort)):
            if effort is not None:
                raw["companion"][field] = effort
        try:
            new_config = type(app.config).model_validate(raw)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(400, str(exc)) from exc
        await app.save_config(new_config)
        if app.front is not None:
            app.front.config = new_config
        extension = app.extensions.get("companion")
        if extension is not None:
            # The standing conversation is pointed at the new model now, so the next thing said to
            # it is answered by it — no restart, no new conversation.
            await extension.apply_model()  # type: ignore[attr-defined]
        return await voice_view()

    @api.get("/api/companion/stream")
    async def voice_stream(request: Request, _: dict[str, Any] = Depends(auth)) -> StreamingResponse:
        """The companion's half of the conversation: a status chip, the answer as it is written, a sentence at a time to speak."""
        extension = voice()

        async def gen():  # type: ignore[no-untyped-def]
            async with extension.listen() as queue:
                yield "event: hello\ndata: {}\n\n"
                while True:
                    if await request.is_disconnected():
                        return
                    try:
                        name, payload = await asyncio.wait_for(queue.get(), timeout=15)
                    except TimeoutError:
                        yield ": keepalive\n\n"
                        continue
                    yield f"event: {name}\ndata: {json.dumps(payload, default=str)}\n\n"

        return StreamingResponse(gen(), media_type="text/event-stream")

    @api.post("/api/companion/say")
    async def voice_say(body: VoiceSayBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """One utterance the browser already turned into words."""
        if len(body.text) > VOICE_SAY_MAX_CHARS:
            raise HTTPException(413, f"an utterance may be up to {VOICE_SAY_MAX_CHARS} characters")
        try:
            run_id = await voice().say(body.text)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"run_id": run_id}

    @api.post("/api/companion/audio")
    async def voice_audio(audio: UploadFile = File(...), _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """One utterance as a recording, for a browser with no speech recognition of its own."""
        extension = voice()
        if not recogniser_available(app.speech, app.config):
            raise refusal(409, "speech-to-text is not set up (Settings → Voice input)", SPEECH_RECOGNITION)
        suffix = Path(audio.filename or "").suffix or mimetypes.guess_extension((audio.content_type or "").split(";")[0]) or ".webm"
        target = settings.state_dir / "tmp" / f"utterance-{secrets.token_hex(4)}{suffix}"
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            size = 0
            with target.open("wb") as fh:
                while chunk := await audio.read(1 << 20):
                    size += len(chunk)
                    if size > VOICE_AUDIO_MAX:
                        raise HTTPException(413, f"an utterance may be up to {VOICE_AUDIO_MAX >> 20} MB")
                    fh.write(chunk)
            transcript = await transcribe_recording(app.speech, app.config, manager, target)
        except TranscriptionError as exc:
            raise HTTPException(502, str(exc)) from exc
        finally:
            # A client that aborts mid-upload leaves a part file behind unless the write is in here too.
            target.unlink(missing_ok=True)
        try:
            run_id = await extension.say(transcript)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"transcript": transcript, "run_id": run_id}

    @api.post("/api/companion/interrupt")
    async def voice_interrupt(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Barge-in: the operator talked over the answer, so the answer stops.

        Both halves of it. The run stops producing sentences, and anything already being read aloud
        stops at the end of the sentence it is in — otherwise the operator is talked over by a
        synthesiser working through a paragraph that has already been abandoned.
        """
        app.tts.interrupt()
        return {"stopped": await voice().interrupt()}

    @api.post("/api/companion/new")
    async def voice_new(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Start the conversation over; the previous one stays as a session of its own."""
        return {"session_id": await voice().new_session()}

    @api.post("/api/companion/tts")
    async def voice_tts(request: Request, body: VoiceSpeakBody, _: dict[str, Any] = Depends(auth)) -> Response:
        """One answer read aloud: a downloaded voice, then the configured endpoint, then 404.

        The 404 is the page's signal to use the browser's own synthesiser, so it is an answer rather
        than a failure and stays a 404 whatever the reason nothing here speaks.

        A local voice answers as a sequence of per-sentence clips rather than as one file, so the
        page starts playing the first sentence while the rest is still being made. The first one is
        synthesised before the response begins: a voice that cannot speak has to be able to say 503,
        and after the first byte of a body there is no status code left to send.
        """
        extension = voice()
        if len(body.text) > VOICE_TTS_MAX_CHARS:
            raise HTTPException(413, f"a sentence may be up to {VOICE_TTS_MAX_CHARS} characters")
        if not body.text.strip():
            raise HTTPException(400, "nothing to say")
        # A voice that was downloaded here comes first: the operator chose it, it costs nothing per
        # sentence and it works with the network down. A local voice that fails is *not* silently
        # replaced by the endpoint — an endpoint is metered and may not be configured at all, and a
        # failure hidden behind a fallback is a failure nobody fixes.
        if app.tts.available():
            clips = app.tts.clips(body.text.strip())
            # Where the wait goes, measured rather than guessed: how long this request took to have
            # something playable, and how much of that was the voice being built. A warm voice makes
            # the second number zero, which is the whole point of warming it.
            began = time.monotonic()
            cold = app.tts.load_state()["state"] != "ready"
            try:
                first, media_type = await anext(clips)
            except StopAsyncIteration as exc:
                await clips.aclose()
                raise HTTPException(503, "the local voice could not speak this: there was nothing to say") from exc
            except Exception as exc:
                # Anything at all, not only TtsError: a wheel that is the wrong build for this
                # machine raises out of the engine itself, and a 500 with no words in it is the one
                # outcome this endpoint promised never to have.
                await clips.aclose()
                raise HTTPException(503, f"the local voice could not speak this: {exc}") from exc

            clip_ms = int((time.monotonic() - began) * 1000)
            extension.first_audio(body.turn, clip_ms=clip_ms, load_ms=int(app.tts.load_state()["loaded_in_ms"]) if cold else 0)

            async def spoken() -> AsyncIterator[bytes]:
                try:
                    yield speech_frame(first)
                    async for clip, _ in clips:
                        if await request.is_disconnected():
                            return
                        yield speech_frame(clip)
                except TtsError as exc:
                    # Halfway through is too late for a status code; the page has the sentences it
                    # already has, and the reason belongs in the log.
                    logger.warning("the local voice stopped mid-answer: %s", exc)
                finally:
                    await clips.aclose()

            return StreamingResponse(spoken(), media_type=SEQUENCE_TYPE, headers={MEDIA_TYPE_HEADER: media_type})
        if not tts_configured(app.config.companion.tts):
            raise HTTPException(404, "nothing here speaks; the browser says this one itself")
        began = time.monotonic()
        try:
            chunks, media_type = await extension.speech(body.text.strip())
        except RuntimeError as exc:
            raise HTTPException(502, str(exc)) from exc
        except httpx.HTTPError as exc:
            raise HTTPException(502, f"the speech endpoint could not be reached: {type(exc).__name__}") from exc
        # An endpoint has nothing to load, so the whole of its wait is the request itself.
        extension.first_audio(body.turn, clip_ms=int((time.monotonic() - began) * 1000), load_ms=0)
        return StreamingResponse(chunks, media_type=media_type)

    # -- local speech synthesis --------------------------------------------------------------
    #
    # The same shape as the recognition endpoints below, and deliberately so: a catalog, a download
    # that reports itself over SSE, a choice that is one line of configuration, and a delete. The one
    # thing recognition has no use for is `sample` — nobody picks a voice from a table of numbers, so
    # a card can be made to say a sentence in its own language before it is chosen.

    def _tts_view() -> dict[str, Any]:
        """The picker's whole state. Three endpoints answer with it, so it is built in one place."""
        view = speech_models.view(
            app.tts.downloads,
            selected=app.config.companion.tts.local_voice,
            entries=tts_catalog.VOICES,
            to_json=tts_catalog.as_json,
            all_languages=tts_catalog.languages,
        )
        view["engine_installed"] = speech_service.engine_present()
        view["recommended"] = {code: found.id for code in tts_catalog.languages() if (found := tts_catalog.recommended(code))}
        view["state"] = app.tts.state()
        view["load"] = app.tts.load_state()
        return view

    @api.get("/api/tts")
    async def tts_voices(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """The picker: every voice, what is installed, what is downloading, and what it all costs."""
        return _tts_view()

    @api.post("/api/tts/engine/warm")
    async def tts_warm(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Build the chosen voice now, so the first answer does not pay for it.

        Answers at once with where the load is — ``idle``, ``loading``, ``ready`` or ``error`` — and
        the rest arrives on ``/api/tts/progress`` as it happens. Calling it twice is one load.
        """
        return app.tts.warm()

    @api.post("/api/tts/voices/{voice_id}/download")
    async def tts_download(voice_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Fetch a voice. Returns at once; the bar is fed by /api/tts/progress."""
        try:
            progress = app.tts.downloads.start(voice_id)
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc
        return {"id": progress.id, "state": progress.state, "fraction": progress.fraction}

    @api.post("/api/tts/voices/{voice_id}/cancel")
    async def tts_cancel(voice_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Stop a download. What has arrived is kept, so starting again continues from there."""
        try:
            return {"cancelled": app.tts.downloads.cancel(voice_id)}
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc

    @api.delete("/api/tts/voices/{voice_id}")
    async def tts_delete(voice_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Remove an installed voice, and stop using it if it was the one in use."""
        try:
            removed = await app.tts.downloads.delete(voice_id)
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc
        if app.config.companion.tts.local_voice == voice_id:
            await app.save_config(app.config.model_copy(update={"companion": app.config.companion.model_copy(
                update={"tts": app.config.companion.tts.model_copy(update={"local_voice": "", "local_speaker": ""})})}))
        app.tts.forget()
        return {"deleted": removed, **_tts_view()}

    @api.post("/api/tts/select")
    async def tts_select(body: TtsSelectBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Use this voice — or, with an empty id, go back to the endpoint and the browser.

        Choosing one loads it straight away rather than at the first sentence. Loading takes a second
        or two; paying for it here, while the operator is looking at the page they asked on, is much
        better than paying for it in the middle of the first answer they wanted to hear.
        """
        patch: dict[str, Any] = {}
        if body.voice is not None:
            if body.voice and not app.tts.downloads.is_installed(body.voice):
                raise HTTPException(409, f"{body.voice} is not downloaded yet")
            patch["local_voice"] = body.voice
            # A speaker belongs to the voice that has it; carrying one across is a name the new model
            # does not know, which silently becomes speaker zero.
            patch["local_speaker"] = ""
        if body.speaker is not None:
            patch["local_speaker"] = body.speaker.strip()
        if body.speed is not None:
            patch["local_speed"] = body.speed
        if body.threads is not None:
            patch["local_threads"] = body.threads
        if patch:
            companion_config = app.config.companion
            await app.save_config(app.config.model_copy(update={"companion": companion_config.model_copy(
                update={"tts": companion_config.tts.model_copy(update=patch)})}))
        # The answer carries the load this call started rather than a reading taken before it: the
        # page draws "loading the voice" off the same response that chose the voice, and a view built
        # a moment earlier would tell it the voice is idle.
        return {**_tts_view(), "load": app.tts.warm()}

    @api.post("/api/tts/voices/{voice_id}/sample")
    async def tts_sample(voice_id: str, language: str = "", _: dict[str, Any] = Depends(auth)) -> Response:
        """A short phrase in this voice, so it can be heard before it is chosen.

        ``language`` is what the picker is filtered by: a voice that speaks thirty-one languages is
        filed under one of them, and reading its sample in that one answered a question the operator
        filtering for another language had not asked.
        """
        try:
            clip, media_type = await app.tts.sample(voice_id, language)
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc
        except TtsError as exc:
            raise HTTPException(409, str(exc)) from exc
        return Response(clip, media_type=media_type)

    @api.get("/api/tts/progress")
    async def tts_progress(request: Request, _: dict[str, Any] = Depends(auth)) -> StreamingResponse:
        """Download progress as it happens, so the bar moves rather than being polled at."""

        async def gen():  # type: ignore[no-untyped-def]
            # Two things move on this stream and ``kind`` tells them apart, exactly as on the
            # recognition side: a download, which the picker draws as a bar on one card, and the
            # voice being built, which the voice page draws as the reason it is not speaking yet.
            async with app.tts.downloads.watch() as queue, VOICE_CACHE.watch() as loads:
                for current in app.tts.downloads.progress().values():
                    yield f"data: {json.dumps({'kind': 'download', 'id': current.id, 'state': current.state, 'fraction': current.fraction, 'error': current.error})}\n\n"
                yield f"data: {json.dumps({'kind': 'engine', **app.tts.load_state()})}\n\n"
                downloading = asyncio.ensure_future(queue.get())
                loading = asyncio.ensure_future(loads.get())
                try:
                    while True:
                        if await request.is_disconnected():
                            return
                        # Both waits stay alive across the loop and only the one that finished is
                        # started again: cancelling a queue.get() that has already taken an item off
                        # the queue is how an update disappears.
                        done, _pending = await asyncio.wait({downloading, loading}, timeout=15, return_when=asyncio.FIRST_COMPLETED)
                        if not done:
                            yield ": keepalive\n\n"
                            continue
                        if downloading in done:
                            update = downloading.result()
                            downloading = asyncio.ensure_future(queue.get())
                            body = {"kind": "download", "id": update.id, "state": update.state, "fraction": update.fraction, "error": update.error}
                            yield f"data: {json.dumps(body)}\n\n"
                        if loading in done:
                            load = loading.result()
                            loading = asyncio.ensure_future(loads.get())
                            yield f"data: {json.dumps({'kind': 'engine', **load})}\n\n"
                finally:
                    downloading.cancel()
                    loading.cancel()

        return StreamingResponse(gen(), media_type="text/event-stream")

    # -- local speech recognition ------------------------------------------------------------
    #
    # A model is chosen from the catalog, downloaded into the state directory and used in front of
    # everything else. The endpoints below are the whole of that: the list with what is installed,
    # a download that reports itself over SSE, a selection that is one line of configuration, and a
    # stream the voice page talks into so that a browser without its own recognition still sees words
    # appear while the sentence is being said.

    listening: dict[str, dict[str, Any]] = {}
    """Open streams by id. Small, short-lived, and pruned on every call that touches one."""

    def _prune_streams() -> None:
        """Let go of what nobody is feeding. Called on every listen request, not only on a new one.

        Reaping only when a new stream arrives is not a timeout: a page that opens four streams and
        is then closed leaves four decoders resident until somebody else starts listening, which on a
        single-operator installation may be never.
        """
        now = time.monotonic()
        stale = [sid for sid, entry in listening.items() if now - entry["seen"] > LISTEN_IDLE_SECONDS]
        while len(listening) - len(stale) > LISTEN_MAX_STREAMS:
            oldest = min((sid for sid in listening if sid not in stale), key=lambda sid: listening[sid]["seen"])
            stale.append(oldest)
        for sid in stale:
            listening.pop(sid, None)

    def stt_view() -> dict[str, Any]:
        """The whole picker, from one place.

        Every endpoint that changes something about local recognition answers with this, complete —
        the models, the settings, the engine, the decoders and the recommendations. It is written once
        because it was not: ``select`` used to answer with the models alone, the picker replaced its
        whole view with what came back, and the next render read ``decoders.opus`` off an object that
        no longer had it and took the screen down. A partial view is a crash waiting for a render.
        """
        view = speech_models.view(app.speech.downloads, selected=app.config.stt.local_model)
        view["language"] = app.config.stt.local_language
        view["threads"] = app.config.stt.local_threads
        view["engine_installed"] = speech_service.engine_present()
        view["decoders"] = speech_service.decoders()
        view["recommended"] = {code: model.id for code in ("en", "ru") if (model := speech_catalog.recommended(code))}
        view["load"] = app.speech.load_state()
        return view

    @api.get("/api/stt")
    async def stt_models(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """The picker: every model, what is installed, what is downloading, and what it all costs."""
        return stt_view()

    @api.post("/api/stt/engine")
    async def stt_install_engine(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Install the engine that runs a downloaded model, and wait for it.

        The picker calls this by itself before the first download, so this endpoint waits rather than
        answering "started": the download that follows it needs the engine to be there. Everything
        underneath is the components installer — the same one the Components page drives — because two
        installers running ``uv sync`` into one environment is how a site-packages directory ends up
        half written, and because "the speech runtime" ought to mean the same thing on both pages.
        """
        if component_list.engine_installed():
            return {"installed": True, "message": "the speech engine is already installed"}
        status = component_registry().status(component_list.SPEECH)
        try:
            installer.start(status)
        except component_install.Busy as exc:
            if exc.component_id != component_list.SPEECH:
                raise HTTPException(409, f"{exc.component_id} is installing; one at a time") from None
        except component_install.NotInstallable as exc:
            raise HTTPException(501 if settings.native else 409, exc.reason) from None
        try:
            async with asyncio.timeout(STT_ENGINE_WAIT_SECONDS):
                await installer.wait(component_list.SPEECH)
        except TimeoutError:
            # Still going, and the install is not abandoned: it is the same installer the Components
            # page drives, and the frame is on its stream. What is given up on is this request.
            raise HTTPException(504, "the speech engine is still installing; Settings → Components shows where it has got to") from None
        frame = installer.progress_of(component_list.SPEECH) or {}
        if frame.get("state") != "installed":
            raise HTTPException(502, str(frame.get("error") or "the speech engine could not be installed"))
        speech_service.forget_engine()
        logger.warning("the local speech engine was installed on demand")
        return {"installed": True, "message": "the speech engine is installed; the model can be downloaded now"}

    @api.post("/api/stt/engine/warm")
    async def stt_warm(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Load the chosen model into memory now, so the first utterance does not pay for it.

        Answers at once with where the load is — ``idle``, ``loading``, ``ready`` or ``error`` — and
        the rest arrives on ``/api/stt/progress`` as it happens. Calling it twice is one load.
        """
        return app.speech.warm()

    @api.post("/api/stt/models/{model_id}/download")
    async def stt_download(model_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Fetch a model. Returns at once; the bar is fed by /api/stt/progress."""
        try:
            progress = app.speech.downloads.start(model_id)
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc
        return {"id": progress.id, "state": progress.state, "fraction": progress.fraction}

    @api.post("/api/stt/models/{model_id}/cancel")
    async def stt_cancel(model_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Stop a download. What has arrived is kept, so starting again continues from there."""
        try:
            return {"cancelled": app.speech.downloads.cancel(model_id)}
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc

    @api.delete("/api/stt/models/{model_id}")
    async def stt_delete(model_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Remove an installed model, and unselect it if it was the one in use."""
        try:
            removed = await app.speech.downloads.delete(model_id)
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc
        if app.config.stt.local_model == model_id:
            await app.save_config(app.config.model_copy(update={"stt": app.config.stt.model_copy(update={"local_model": ""})}))
        app.speech.forget()
        return {"deleted": removed, **stt_view()}

    @api.post("/api/stt/select")
    async def stt_select(body: SttSelectBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Use this model — or, with an empty id, go back to the endpoint and the browser."""
        patch: dict[str, Any] = {}
        if body.model is not None:
            if body.model and not app.speech.downloads.is_installed(body.model):
                raise HTTPException(409, f"{body.model} is not installed yet")
            patch["local_model"] = body.model
        if body.language is not None:
            patch["local_language"] = body.language.strip() or "auto"
        if body.threads is not None:
            patch["local_threads"] = body.threads
        if patch:
            await app.save_config(app.config.model_copy(update={"stt": app.config.stt.model_copy(update=patch)}))
            # Choosing a model is the moment its weights are about to be wanted and the moment nobody
            # is waiting on them, so the load starts here rather than under the first utterance.
            app.speech.warm()
        return stt_view()

    @api.get("/api/stt/progress")
    async def stt_progress(request: Request, _: dict[str, Any] = Depends(auth)) -> StreamingResponse:
        """Download progress as it happens, so the bar moves rather than being polled at."""

        async def gen():  # type: ignore[no-untyped-def]
            # Two things move on this stream and they are told apart by ``kind``: a download, which
            # the picker draws as a bar on one card, and the engine loading a model into memory,
            # which the voice page draws as the reason its microphone is not open yet. One stream
            # rather than two because a page that wants either usually wants both, and because a
            # second SSE connection costs a second proxied, kept-alive socket for four small frames.
            async with app.speech.downloads.watch() as queue, ENGINE_CACHE.watch() as loads:
                for current in app.speech.downloads.progress().values():
                    yield f"data: {json.dumps({'kind': 'download', 'id': current.id, 'state': current.state, 'fraction': current.fraction, 'error': current.error})}\n\n"
                yield f"data: {json.dumps({'kind': 'engine', **app.speech.load_state()})}\n\n"
                downloading = asyncio.ensure_future(queue.get())
                loading = asyncio.ensure_future(loads.get())
                try:
                    while True:
                        if await request.is_disconnected():
                            return
                        # Both waits stay alive across the loop and only the one that finished is
                        # started again: cancelling a queue.get() that has already taken an item off
                        # the queue is how an update disappears.
                        done, _pending = await asyncio.wait({downloading, loading}, timeout=15, return_when=asyncio.FIRST_COMPLETED)
                        if not done:
                            yield ": keepalive\n\n"
                            continue
                        if downloading in done:
                            update = downloading.result()
                            downloading = asyncio.ensure_future(queue.get())
                            body = {"kind": "download", "id": update.id, "state": update.state, "fraction": update.fraction, "error": update.error}
                            yield f"data: {json.dumps(body)}\n\n"
                        if loading in done:
                            load = loading.result()
                            loading = asyncio.ensure_future(loads.get())
                            yield f"data: {json.dumps({'kind': 'engine', **load})}\n\n"
                finally:
                    downloading.cancel()
                    loading.cancel()

        return StreamingResponse(gen(), media_type="text/event-stream")

    # -- components ---------------------------------------------------------------------

    @api.get("/api/dependencies")
    async def dependencies_view(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        try:
            return await dependency_planner.view()
        except (RuntimeError, OSError) as exc:
            raise HTTPException(503, str(exc)) from None

    @api.get("/api/maintenance")
    async def maintenance_view(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        try:
            status = await dependency_planner.rpc("dependencies_status")
        except (RuntimeError, OSError):
            raise HTTPException(503, "maintenance status unavailable") from None
        job = status.get("job") or {}
        notice = None
        if job.get("state") in ("installing", "restarting") and job.get("stage") in ("restart_pending", "restarting"):
            notice = {"id": job["id"], "stage": job["stage"], "restart_at": job.get("restart_at", 0)}
        return {"notice": notice, "server_time": time.time()}

    @api.post("/api/dependencies/request")
    async def dependencies_request(body: dict[str, Any], _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        try:
            return await dependency_planner.start(str(body.get("request", "")), str(body.get("preset", "")), effort=task_effort.check(str(body.get("effort") or "")))
        except (ValueError, RuntimeError, OSError) as exc:
            raise HTTPException(409, str(exc)) from None

    @api.post("/api/dependencies/{proposal_id}/cancel")
    async def dependencies_cancel(proposal_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        try:
            await dependency_planner.cancel(proposal_id)
            return {"cancelled": True}
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    @api.post("/api/dependencies/{proposal_id}/approve")
    async def dependencies_approve(proposal_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        if installer.running_id():
            raise HTTPException(409, "a component is being installed; wait for it to finish")
        try:
            return await dependency_planner.approve(proposal_id)
        except (ValueError, RuntimeError, OSError) as exc:
            raise HTTPException(409, str(exc)) from None

    @api.get("/api/prompt-change")
    async def prompt_change_view(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        return await prompt_change_planner.view()

    @api.post("/api/prompt-change/request")
    async def prompt_change_request(body: dict[str, Any], _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        try:
            return await prompt_change_planner.start(str(body.get("instruction", "")), str(body.get("preset", "")), effort=task_effort.check(str(body.get("effort") or "")))
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    @api.post("/api/prompt-change/{proposal_id}/cancel")
    async def prompt_change_cancel(proposal_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        try:
            await prompt_change_planner.cancel(proposal_id)
            return {"cancelled": True}
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    @api.post("/api/prompt-change/{proposal_id}/approve")
    async def prompt_change_approve(proposal_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        try:
            return await prompt_change_planner.approve(proposal_id)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    def component_registry() -> component_list.Registry:
        """A registry over the configuration as it is now.

        Built per call rather than held: every answer on this page is a measurement, and the one thing
        an operator does here is change what the measurement would say.
        """
        return component_list.Registry(settings, app.config, installer=installer)

    @api.get("/api/components")
    async def components_view(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Every optional piece: what it unlocks, whether it is here, and what it would take."""
        return await asyncio.to_thread(lambda: component_registry().view())

    @api.post("/api/components/{component_id}/install")
    async def components_install(component_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Install one component. Answers at once; the bar is fed by /api/components/stream.

        Three refusals, and each is a different thing the operator can do about it: 404 is not a
        component, 409 is one already going in, and 501 is a component this installation cannot put in
        place from here — which carries the command or the image tag that can.
        """
        if component_id not in component_list.CATALOGUE:
            raise HTTPException(404, f"no such component: {component_id}")
        if (settings.state_dir / "dependencies" / "maintenance").exists():
            raise HTTPException(409, "dependencies are being installed; wait for the application to restart")
        status = component_registry().status(component_id)
        if status.state == "installed":
            return {"id": component_id, "state": "installed", "step": "", "error": "", "restart_required": False}
        try:
            return installer.start(status)
        except component_install.Busy as exc:
            raise HTTPException(409, f"{exc.component_id} is installing; one at a time") from None
        except component_install.NotInstallable as exc:
            raise HTTPException(501, f"{exc.reason}{chr(10) + chr(10) + exc.fix if exc.fix else ''}") from None

    @api.post("/api/components/{component_id}/cancel")
    async def components_cancel(component_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Stop an install where the step underneath can be stopped — which is not all of them."""
        if component_id not in component_list.CATALOGUE:
            raise HTTPException(404, f"no such component: {component_id}")
        return {"cancelled": installer.cancel(component_id)}

    @api.post("/api/components/{component_id}/remove")
    async def components_remove(component_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Take a component away again, where it is one this process put in place (SearXNG)."""
        if component_id not in component_list.CATALOGUE:
            raise HTTPException(404, f"no such component: {component_id}")
        if not component_registry().status(component_id).removable:
            raise HTTPException(501, f"{component_id} is not something this installation can remove from here")
        try:
            await installer.remove(component_id)
        except component_install.Busy as exc:
            raise HTTPException(409, f"{exc.component_id} is installing; wait for it to finish") from None
        except component_install.NotInstallable as exc:
            raise HTTPException(500, exc.reason) from None
        return await asyncio.to_thread(lambda: component_registry().status(component_id).as_dict())

    async def _refuse_restart_while_busy(force: bool) -> None:
        """A restart is refused while any session is running or still writing its last turn down.

        Both are losses nothing recovers. During a run it is the run. In the moment after one — the
        window the app draws as idle — it is the snapshot of the turn that just ended and the
        handover to the other fronts, which is a finished answer somebody is waiting for. So the
        button says what is in the way, by name, instead of taking it with it.
        """
        if force:
            return
        busy = manager.busy_sessions()
        if not busy:
            return
        names = []
        for session_id in sorted(busy):
            state = await manager.get_state(session_id)
            names.append((state.session.title if state is not None else "") or session_id)
        one = len(busy) == 1
        raise HTTPException(
            409,
            f"{len(busy)} agent{'' if one else 's'} {'is' if one else 'are'} working or still saving the last turn ({', '.join(names)}); "
            f"a restart now loses what {'it is' if one else 'they are'} writing — stop {'it' if one else 'them'} first, or pass force=1",
        )

    @api.post("/api/components/restart")
    async def components_restart(force: bool = False, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Restart the agent, so a component that arrived in the environment is in force.

        The answer comes back before the restart does — this process is what goes away — so it says
        what was asked for rather than what happened.
        """
        await _refuse_restart_while_busy(force)
        try:
            return {"result": await installer.restart()}
        except component_install.NotInstallable as exc:
            raise HTTPException(501, f"{exc.reason}{chr(10) + chr(10) + exc.fix if exc.fix else ''}") from None
        except launcher_bridge.LauncherUnavailable as exc:
            raise HTTPException(503, str(exc)) from None

    @api.get("/api/components/stream")
    async def components_stream(request: Request, _: dict[str, Any] = Depends(auth)) -> StreamingResponse:
        """Install progress as it happens, so a three-hundred-megabyte download looks like one."""

        async def gen():  # type: ignore[no-untyped-def]
            async with installer.watch() as queue:
                for frame in installer.all_progress():
                    yield f"data: {json.dumps(frame)}\n\n"
                waiting = asyncio.ensure_future(queue.get())
                try:
                    while True:
                        if await request.is_disconnected():
                            return
                        done, _pending = await asyncio.wait({waiting}, timeout=15)
                        if not done:
                            yield ": keepalive\n\n"
                            continue
                        frame = waiting.result()
                        waiting = asyncio.ensure_future(queue.get())
                        yield f"data: {json.dumps(frame)}\n\n"
                finally:
                    waiting.cancel()

        return StreamingResponse(gen(), media_type="text/event-stream")

    @api.post("/api/voice/listen/open")
    async def voice_listen_open(rate: int = SAMPLE_RATE, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Open a stream and get back the id every chunk of it must carry.

        The id is minted here rather than invented by the page. It is the only thing separating two
        listening sessions, and a page that picks its own with ``Math.random()`` can collide with
        another and interleave two people's audio into one transcript.

        The rate is the one the browser's own graph settled on, which is not always the one it was
        asked for: Safari and a number of Android webviews hand back the hardware's 44 100 or 48 000
        instead. It is declared once, here, because a stream that changed rate mid-sentence would have
        to be re-opened anyway — and because feeding 48 kHz samples to a model told they are 16 kHz
        makes it hear the sentence at three times its speed and answer with noise.
        """
        if not app.speech.available():
            raise refusal(409, "no local speech model is installed and selected (Settings → Recognition models)", LOCAL_SPEECH_MODEL)
        _prune_streams()
        try:
            clamp_rate(rate)
            session = await app.speech.session()
        except SpeechError as exc:
            raise HTTPException(400 if "capture rate" in str(exc) else 503, str(exc)) from exc
        stream = secrets.token_urlsafe(16)
        listening[stream] = {"session": session, "seen": time.monotonic(), "rate": rate, "seq": 0}
        return {"stream": stream, "rate": rate}

    @api.post("/api/voice/listen")
    async def voice_listen(request: Request, stream: str, seq: int, final: bool = False, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """One chunk of mono PCM from the page, answered with the words heard so far.

        POSTed chunks rather than a socket: the app authenticates with a header that a browser cannot
        put on a WebSocket, and inside Telegram there is no cookie to fall back on either. A fifth of
        a second per request is well within what the loop and the model can keep up with — decoding
        runs tens of times faster than real time — and it makes the transport the same one every other
        call already uses.

        ``seq`` counts from one and must not skip. HTTP promises nothing about the order separate
        POSTs arrive in; the page serialises them, but a retry or a proxy that reorders would otherwise
        corrupt a transcript with nothing anywhere able to notice.

        A ``final`` answer is an utterance: the page hands it to the concierge exactly as it hands one
        the browser recognised itself.
        """
        if not app.speech.available():
            raise refusal(409, "no local speech model is installed and selected (Settings → Recognition models)", LOCAL_SPEECH_MODEL)
        chunk = await request.body()
        if len(chunk) > LISTEN_CHUNK_MAX:
            raise HTTPException(413, f"a chunk may be up to {LISTEN_CHUNK_MAX >> 20} MB of samples")
        _prune_streams()
        entry = listening.get(stream)
        if entry is None:
            raise HTTPException(404, "this listening stream is not open; open one at /api/voice/listen/open")
        if seq != entry["seq"] + 1:
            listening.pop(stream, None)
            raise HTTPException(409, f"chunk {seq} arrived where {entry['seq'] + 1} was expected; the stream is closed")
        entry["seq"] = seq
        entry["seen"] = time.monotonic()
        try:
            partial = await entry["session"].feed(chunk, entry["rate"]) if chunk else None
            if final:
                partial = await entry["session"].finish()
                listening.pop(stream, None)
        except SpeechError as exc:
            listening.pop(stream, None)
            raise HTTPException(502, str(exc)) from exc
        if partial is None:
            return {"text": "", "final": False}
        return {"text": partial.text, "final": partial.final}

    @api.post("/api/voice/listen/close")
    async def voice_listen_close(stream: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """The page stopped listening; let go of the stream without decoding what is left.

        For abandoning a stream, not for ending one: a page that wants the words it has not been given
        yet sends its last chunk with ``final=true``, which decodes the tail and pops the entry itself.
        """
        return {"closed": listening.pop(stream, None) is not None}

    @api.post("/api/sessions/{session_id}/answer")
    async def answer(session_id: str, body: AnswerBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        try:
            # Typed words in a translated session go to the translator after the answer is acknowledged: the
            # card says they are translating, and does not sit on "Sending…" for as long as it takes.
            with visit(_):
                run_id = await manager.answer(session_id, body.answers, via=front_of(_), background_translation=True)
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc
        held = next((entry for entry in manager.translating(session_id) if entry.get("kind") == "answer"), None) if not run_id else None
        return {"run_id": run_id, **({"translating": held} if held else {})}

    @api.delete("/api/sessions/{session_id}")
    async def delete_session(session_id: str, keep_workspace: bool = False, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        if app.front is not None:
            # Before the deletion: the topic to close and the private chat's pointer are both
            # read from rows that go with the session.
            await app.front.forget_session(session_id)
        # Ended here rather than only by the delete hook, so the answer can say how many — the
        # dialog that asked has already told the operator the number.
        terminals = app.extensions.get("terminals")
        ended = await terminals.close_owned("session", session_id, actor="operator") if terminals is not None else 0  # type: ignore[attr-defined]
        # Its live links go with its rows; a visitor's page still open on it is cut here, not left streaming.
        shares = app.extensions.get("session_shares")
        if shares is not None:
            await shares.cut_session(session_id)  # type: ignore[attr-defined]
        return {"deleted": await manager.delete_session(session_id, delete_workspace=not keep_workspace), "terminals_ended": ended}

    @api.delete("/api/sessions/{session_id}/telegram")
    async def detach_session_telegram(session_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        if await manager.get_state(session_id) is None:
            raise HTTPException(404, "no such session")
        if app.front is None:
            raise HTTPException(409, "Telegram is not configured")
        try:
            detached = await app.front.detach_session(session_id)
        except TelegramRefused as exc:
            raise HTTPException(502, f"Telegram did not close the topic: {exc}") from exc
        if not detached:
            raise HTTPException(409, "this session is not linked to an open Telegram topic")
        return {"detached": True}

    @api.patch("/api/sessions/{session_id}")
    async def rename_session(session_id: str, body: RenameBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        try:
            state = await manager.get_state(session_id)
            if state is None:
                raise KeyError(session_id)
            if body.title is not None:
                if app.front is not None:
                    await app.front.rename_session(session_id, body.title)
                else:
                    await manager.rename_session(session_id, body.title)
            if body.archived is not None:
                state.session.metadata["archived"] = body.archived
                await manager.sessions.update_metadata(session_id, state.session.metadata)
        except KeyError as exc:
            raise HTTPException(404, "no such session") from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"id": session_id, "title": state.session.title, "archived": bool(state.session.metadata.get("archived"))}

    @api.post("/api/sessions/{session_id}/project")
    async def move_session(session_id: str, body: MoveSessionBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Put a session in a project, take it out of one, or move it between two.

        Nothing on disk moves. Into a project the session either starts working in the project's
        folder — where it sees the rest of the project's files, and they see what it writes — or
        keeps the directory it already has: the same one, listed under the new project and sharing
        none of it. Out of a project it keeps that directory too. Nothing a session has written is
        ever left behind by a move.
        """
        state = await manager.get_state(session_id)
        if state is None:
            raise HTTPException(404, "no such session")
        if session_id in manager.busy_sessions():
            raise HTTPException(409, f"{state.session.title or session_id} is working; moving it now would change the folder under it mid-turn — stop it first")
        project = await manager.projects.get(body.project_id)
        if project is None:
            raise HTTPException(404, "no such project")
        try:
            # The same test a session started in the project passes (``folder_unworkable``), so a host
            # folder is decided by the host terminal daemon answering and not by a mount here.
            moved = await manager.attach_project(session_id, project, own_directory=body.own_directory)
        except FolderUnworkable as exc:
            raise HTTPException(409, str(exc)) from exc
        # Where its tools now work: for a host folder the path on the host, not the directory here it runs from.
        return {"id": session_id, "project_id": project.id, "project": project.name, "workspace": str(manager.work_dir(moved))}

    @api.get("/api/sessions/{session_id}/checkpoints")
    async def session_checkpoints(session_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """The workspace snapshots this session still has, and whether retention cut the list."""
        if await manager.get_state(session_id) is None:
            raise HTTPException(404, "no such session")
        return await manager.list_checkpoints(session_id)

    @api.post("/api/sessions/{session_id}/revert")
    async def revert_session(session_id: str, body: RevertBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        try:
            return await manager.revert(session_id, body.seq)
        except KeyError:
            raise HTTPException(404, "no such session") from None
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc

    @api.post("/api/sessions/{session_id}/retry")
    async def retry_session(session_id: str, body: RevertBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        try:
            with visit(_):
                return await manager.retry(session_id, body.seq)
        except KeyError:
            raise HTTPException(404, "no such session") from None
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc

    @api.post("/api/sessions/{session_id}/fork")
    async def fork_session(session_id: str, body: ForkBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        try:
            return await manager.fork(session_id, body.seq, title=body.title)
        except KeyError:
            raise HTTPException(404, "no such session") from None
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc

    predictor = Predictor(manager)

    @api.get("/api/sessions/{session_id}/suggestion")
    async def next_message(session_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, str]:
        """The operator's likely next message, for the empty composer to show as ghost text."""
        if _.get("via") == "share":
            # The guess is of the operator's next words, in their style, on the operator's helper model, and
            # it costs a call: for a live link's visitor it would spend outside every limit of the link and
            # show them how the operator writes.
            return {"text": "", "skipped": "visitor"}
        try:
            return await predictor.suggest(session_id)
        except KeyError:
            raise HTTPException(404, "no such session") from None

    @api.post("/api/sessions/{session_id}/yagni")
    async def set_yagni(session_id: str, body: YagniBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        try:
            return {"yagni": await manager.set_yagni(session_id, body.on)}
        except KeyError:
            raise HTTPException(404, "no such session") from None

    @api.post("/api/sessions/{session_id}/language")
    async def set_agent_language(session_id: str, body: AgentLanguageBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """The language the agent works in for one session; the operator's messages and its answers are
        translated while it differs from the operator's own."""
        if body.agent and body.agent not in translation.LANGUAGES:
            raise HTTPException(422, f"unknown language {body.agent!r}; one of {', '.join(translation.LANGUAGES)}")
        try:
            return await manager.set_agent_language(session_id, body.agent)
        except KeyError:
            raise HTTPException(404, "no such session") from None

    @api.post("/api/sessions/{session_id}/messages/{seq}/translate")
    async def translate_message(session_id: str, seq: int, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """One of the agent's texts in the operator's language, on request: the "Translate" under a note or
        an answer the automatic translation left as it was. Answers with the row as the app draws it; a
        translator that failed is a ``failed`` state on it, not an error, so the app shows the reason
        beside the original it keeps."""
        state = await manager.get_state(session_id)
        if state is None:
            raise HTTPException(404, "no such session")
        try:
            # Asked by a live link's visitor, the translation is their work: on the link's model, counted against it.
            with share_turns.charging(str(_.get("share") or "")) if _.get("via") == "share" else nullcontext():
                message = await manager.translations.asked(state, seq)
        except LookupError:
            raise HTTPException(404, "no such message") from None
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        view = message_view(message)
        view["seq"] = seq
        return {"seq": seq, "text": view["text"], "translation": view["translation"]}

    @api.post("/api/sessions/{session_id}/bypass")
    async def set_bypass(session_id: str, body: BypassBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """The operator's "Bypass all checks" for one session: one click, no confirmation, their choice."""
        try:
            return {"bypass": await manager.set_bypass(session_id, body.on, via="app"), "keeps": list(BYPASS_KEEPS)}
        except KeyError:
            raise HTTPException(404, "no such session") from None

    @api.post("/api/sessions/{session_id}/cap")
    async def set_session_cap(session_id: str, body: SessionCapBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        try:
            cap = await manager.set_session_cap(session_id, body.usd_cap)
        except KeyError:
            raise HTTPException(404, "no such session") from None
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        spent, _ = await manager.spend(session_id=session_id)
        return {"usd_cap": cap, "spent_usd": round(spent, 4)}

    @api.get("/api/tools")
    async def list_tools(_: dict[str, Any] = Depends(auth)) -> list[dict[str, str]]:
        """Every host tool with a one-line description and a group, for the tool checkboxes."""
        out = []
        for t in sorted(manager.tools.list_all(), key=lambda t: t.name):
            if t.name.startswith("Mcp_"):
                continue  # MCP tools come and go with their servers; they are switched per server
            desc = " ".join((t.definition.description or "").split())
            out.append({"name": t.name, "description": desc[:160], "group": _tool_group(t.name)})
        return out

    @api.get("/api/tool-groups")
    async def tool_group_catalogue(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """The host's tool groups for the settings page: purpose, tools, cost, mode, a month of use."""
        return await manager.tool_group_catalogue()

    @api.put("/api/tool-groups/{group}")
    async def set_tool_group_load(group: str, body: ToolGroupLoadBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """The installation's mode for a group; every session that did not choose its own follows it
        from its next run."""
        if group not in TOOL_GROUPS:
            raise HTTPException(404, "no such tool group")
        raw = app.config.model_dump(mode="json")
        chosen = raw.setdefault("tools", {}).setdefault("groups", {})
        if body.load is None or body.load == TOOL_GROUPS[group].load:
            # Writing the default down would pin it: a better default shipped later would not reach an
            # installation whose operator merely clicked the one it already had.
            chosen.pop(group, None)
        else:
            chosen[group] = {"load": body.load}
        try:
            await app.save_config(type(app.config).model_validate(raw), expected_revision=body.base_revision)
        except ConfigConflict as exc:
            raise HTTPException(409, {"message": str(exc), "current_revision": exc.current_revision}) from exc
        # The whole settings view comes back with the catalogue: the save moved the configuration's
        # revision, and a Settings screen still holding the old one refused its next save as "changed in
        # another window" when the other window was this one.
        return {**await manager.tool_group_catalogue(), "settings": await _settings_view()}

    @api.get("/api/sessions/{session_id}/tool-groups")
    async def session_tool_groups(session_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        state = await manager.get_state(session_id)
        if state is None:
            raise HTTPException(404, "no such session")
        await manager.refresh_on_demand_groups(state)
        return {"groups": manager.tool_group_states(state)}

    @api.put("/api/sessions/{session_id}/tool-groups/{group}")
    async def set_session_tool_group(session_id: str, group: str, body: ToolGroupLoadBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        if group not in TOOL_GROUPS:
            raise HTTPException(404, "no such tool group")
        try:
            return {"groups": await manager.set_session_tool_group(session_id, group, body.load)}
        except KeyError:
            raise HTTPException(404, "no such session") from None

    @api.post("/api/sessions/{session_id}/tool-groups/{group}/load")
    async def load_session_tool_group(session_id: str, group: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Start the session's next run with the group loaded, as if a search had loaded it."""
        if group not in TOOL_GROUPS:
            raise HTTPException(404, "no such tool group")
        try:
            return {"groups": await manager.load_tool_group_now(session_id, group)}
        except KeyError:
            raise HTTPException(404, "no such session") from None

    # -- terminals: the terminal daemons' terminals, as the service mirrors them --------------

    terminal_gateway = Gateway(
        service=lambda: app.extensions.get("terminals"),  # type: ignore[arg-type, return-value]
        public_url=lambda: settings.miniapp_public_url,
        ticket_ttl=lambda: app.config.terminals.ticket_ttl_seconds,
    )
    api.state.terminal_gateway = terminal_gateway  # the tests reach its ticket book's clock through this

    def terminal_service() -> Terminals:
        service = app.extensions.get("terminals")
        if service is None:
            raise HTTPException(503, "the terminals subsystem is not running")
        return service  # type: ignore[return-value]

    @api.get("/api/terminals")
    async def terminals_list(
        env: Literal["container", "host"] | None = None,
        owner_kind: Literal["session", "staff", "project", "free"] | None = None,
        owner_id: str | None = Query(default=None, max_length=128),
        project_id: str | None = Query(default=None, max_length=128),
        status: Literal["running", "exited", "lost"] | None = None,
        preview: int = Query(default=0, ge=0, le=12),
        _: dict[str, Any] = Depends(auth),
    ) -> dict[str, Any]:
        service = terminal_service()
        owner = TerminalOwner(owner_kind, owner_id) if owner_kind and (owner_id or owner_kind == "free") else None
        views = await service.list(env=env, owner=owner, owner_kind=owner_kind if owner is None else None, project_id=project_id, status=status, preview_rows=preview)
        by_env = await service.running_by_env()
        return {
            "envs": [e.view() for e in service.environments(by_env)],
            "terminals": views,
            "capacity": {"running": sum(by_env.values()), "cap": app.config.terminals.running_cap, "queued": len(service.queue())},
        }

    @api.get("/api/terminals/load")
    async def terminals_load(cap: int | None = Query(default=None, ge=1, le=100_000), _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """What the running terminals cost, and what the machine would carry at ``cap`` of them."""
        return await terminal_service().load(cap=cap)

    @api.get("/api/terminals/envs")
    async def terminals_envs(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Expose the current daemon capabilities without loading every terminal into a form."""
        return {"envs": [env.view() for env in terminal_service().environments()]}

    @api.get("/api/terminals/envs/{env}/memory")
    async def terminals_memory_cap(env: Literal["container", "host"], _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """The host commands' memory cap beside its setting: the machine's memory, what the programs
        use now and the cap in force, as the environment's daemon reads them from the kernel."""
        return await terminal_service().memory_cap(env)

    @api.post("/api/terminals/envs/{env}/update", status_code=202)
    async def terminals_daemon_update(env: str, body: TerminalDaemonUpdateBody | None = None, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Recreate the terminals service from the image, which updates its daemon and ends its
        terminals: 409 ``live_terminals`` with the count until repeated with ``confirm``."""
        return await terminal_service().request_update(env, confirm=body.confirm if body is not None else False)

    @api.get("/api/terminals/envs/{env}/update/{job}")
    async def terminals_daemon_update_result(env: str, job: str, _: dict[str, Any] = Depends(auth)) -> dict[str, str]:
        return terminal_service().update_result(env, job)

    @api.post("/api/terminals", status_code=201)
    async def terminals_create(body: TerminalCreateBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        spec = TerminalSpec(
            env=body.env,
            owner=TerminalOwner(body.owner_kind, body.owner_id or None),
            project_id=body.project_id or None,
            cwd=body.cwd or None,
            title=body.title,
            sandbox=body.sandbox,
            cols=body.cols,
            rows=body.rows,
            created_by="operator",
        )
        return await terminal_service().create(spec, confirm_over_cap=body.confirm)

    # Before the routes of one terminal, which would take "layouts" for a terminal's id.
    api_terminal_side.register(api, app, auth, terminal_service)

    @api.get("/api/terminals/{terminal_id}")
    async def terminals_get(terminal_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        return await terminal_service().get(terminal_id)

    @api.patch("/api/terminals/{terminal_id}")
    async def terminals_patch(terminal_id: str, body: TerminalPatchBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        owner = TerminalOwner(body.owner_kind, body.owner_id or None) if body.owner_kind else None
        return await terminal_service().update(terminal_id, title=body.title, owner=owner)

    @api.post("/api/terminals/{terminal_id}/kill")
    async def terminals_kill(terminal_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        return await terminal_service().kill(terminal_id)

    @api.post("/api/terminals/{terminal_id}/signal")
    async def terminals_signal(terminal_id: str, body: TerminalSignalBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        await terminal_service().signal(terminal_id, body.signal)
        return {"ok": True}

    @api.post("/api/terminals/{terminal_id}/keyboard")
    async def terminals_keyboard(terminal_id: str, body: TerminalKeyboardBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Who holds the terminal's keyboard: the staff view's "Release" after the operator typed."""
        return await terminal_service().keyboard(terminal_id, body.owner)

    @api.post("/api/terminals/{terminal_id}/restart")
    async def terminals_restart(terminal_id: str, body: TerminalRestartBody | None = None, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        body = body or TerminalRestartBody()
        return await terminal_service().restart(terminal_id, sandbox=body.sandbox, confirm_over_cap=body.confirm)

    @api.delete("/api/terminals/{terminal_id}")
    async def terminals_remove(terminal_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        await terminal_service().remove(terminal_id)
        return {"ok": True}

    @api.get("/api/terminals/{terminal_id}/screen")
    async def terminals_screen(terminal_id: str, format: Literal["text", "vt", "runs"] = "text", scrollback: int = Query(default=0, ge=0, le=10_000), _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        return await terminal_service().read_screen(terminal_id, format=format, scrollback=scrollback)

    @api.get("/api/terminals/{terminal_id}/commands")
    async def terminals_commands(terminal_id: str, last: int = Query(default=20, ge=1, le=500), output: bool = False, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """The commands the terminal's shell reported, for "copy last output" and the marks."""
        return {"commands": await terminal_service().commands(terminal_id, last=last, with_output=output)}

    @api.get("/api/terminals/{terminal_id}/audit")
    async def terminals_audit(terminal_id: str, limit: int = Query(default=200, ge=1, le=1000), _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        # The audit outlives the row on purpose, so a removed terminal's history is still answered.
        entries = await terminal_service().audit_log(terminal_id, limit=limit)
        if not entries and await app.db.fetchone("SELECT 1 FROM terminals WHERE id = ?", (terminal_id,)) is None:
            raise HTTPException(404, "no such terminal")
        return {"entries": entries}

    @api.post("/api/terminals/{terminal_id}/ticket")
    async def terminals_ticket(terminal_id: str, request: Request, body: TerminalTicketBody | None = None, who: dict[str, Any] = Depends(auth)) -> Any:
        """A single-use ticket for the terminal's WebSocket, which cannot carry the auth headers."""
        read_only = body.read_only if body is not None else False
        caller = ticket_who(str(who.get("via") or "token"), request.headers.get("user-agent", ""), request.client.host if request.client else "")
        try:
            return await terminal_gateway.issue(terminal_id, read_only=read_only, who=caller)
        except EnvUnavailable as exc:
            # 409, not the 503 of the other routes: the app reads this answer as "the environment is
            # down, keep trying" rather than as the whole host failing.
            return JSONResponse({"detail": exc.message, "code": exc.code, **exc.details}, status_code=409)

    @api.websocket("/ws/terminals/{terminal_id}")
    async def terminals_socket(websocket: WebSocket, terminal_id: str) -> None:
        await websocket.accept()
        await terminal_gateway.serve(
            TerminalSocket(websocket),
            terminal_id,
            ticket=websocket.query_params.get("ticket", ""),
            origin=websocket.headers.get("origin"),
            host=websocket.headers.get("host"),
            address=websocket.client.host if websocket.client else "",
        )

    @api.get("/api/services")
    async def all_services(_: dict[str, Any] = Depends(auth)) -> list[dict[str, Any]]:
        """Every hosted service with the session it belongs to."""
        services = app.extensions.get("services")
        return await services.list_all() if services is not None else []

    @api.get("/api/sessions/{session_id}/services")
    async def session_services(session_id: str, _: dict[str, Any] = Depends(auth)) -> list[dict[str, Any]]:
        services = app.extensions.get("services")
        return await services.list(session_id) if services is not None else []

    @api.post("/api/sessions/{session_id}/services/{name}/stop")
    async def session_service_stop(session_id: str, name: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        services = app.extensions.get("services")
        if services is None:
            raise HTTPException(503, "services are not installed")
        try:
            return await services.stop(session_id, name, note="stopped by the operator")
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(503, str(exc)) from exc  # a host service while the host's daemon is down

    @api.delete("/api/sessions/{session_id}/services/{name}")
    async def session_service_remove(session_id: str, name: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Forget a service: a running one is stopped first; its log file stays in the workspace."""
        services = app.extensions.get("services")
        if services is None:
            raise HTTPException(503, "services are not installed")
        try:
            removed = await services.remove(session_id, name)
        except RuntimeError as exc:
            raise HTTPException(503, str(exc)) from exc  # a host service while the host's daemon is down
        if not removed:
            raise HTTPException(404, f"no service {name!r} in this session")
        return {"removed": name}

    @api.get("/api/sessions/{session_id}/services/{name}/logs")
    async def session_service_logs(session_id: str, name: str, lines: int = 120, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        services = app.extensions.get("services")
        if services is None:
            raise HTTPException(503, "services are not installed")
        try:
            return {"text": await services.logs(session_id, name, lines)}
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc

    @api.post("/api/sessions/{session_id}/services/{name}/share")
    async def session_service_share(session_id: str, name: str, body: ShareBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """local: LAN only · public: anyone through the site · key: whoever opens the link that carries the key."""
        services = app.extensions.get("services")
        if services is None:
            raise HTTPException(503, "services are not installed")
        try:
            return await services.share(session_id, name, body.mode, rotate_key=body.rotate_key)  # type: ignore[attr-defined]
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @api.post("/api/sessions/{session_id}/share")
    async def session_dialog_share(session_id: str, body: ShareBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """local: only in the app · public: anyone with the link · key: whoever opens the link that carries the key."""
        dialogs = app.extensions.get("dialogs")
        if dialogs is None:
            raise HTTPException(503, "sharing is not installed")
        try:
            return await dialogs.share(session_id, body.mode, rotate_key=body.rotate_key)  # type: ignore[attr-defined]
        except KeyError as exc:
            raise HTTPException(404, "no such session") from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    # -- a shared dialog: /c/<slug> is the page, and the messages are read with no login ---------
    # The same address the services use. No auth dependency: public mode is open to anyone, key mode
    # to whoever presents the key (once in the query, then in a cookie scoped to the slug).

    noindex = {"X-Robots-Tag": "noindex, nofollow, noarchive", "Cache-Control": "no-store"}

    def _share_refusal(request: Request, status: int) -> HTMLResponse:
        russian = (request.headers.get("accept-language") or "").lower().startswith("ru")
        if status == 403:
            text = "Для этой ссылки нужен ключ." if russian else "This link needs its key."
        else:
            text = "Этот диалог не открыт." if russian else "This conversation is not shared."
        title = "Общий диалог" if russian else "Shared conversation"
        lang = "ru" if russian else "en"
        body = (
            f"<!DOCTYPE html><html lang=\"{lang}\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
            f"<meta name=\"robots\" content=\"noindex\"><title>{title}</title></head>"
            "<body style=\"margin:0;min-height:100vh;display:grid;place-items:center;background:#0b0b0d;color:#ececee;"
            f"font:15px/1.5 sans-serif;padding:24px;text-align:center\"><p>{text}</p></body></html>"
        )
        return HTMLResponse(body, status_code=status, headers=noindex)

    async def _shared_dialog(slug: str, request: Request) -> tuple[dict[str, Any], str | None]:
        """The share row, and a key from the query that still has to be moved into a cookie."""
        dialogs = app.extensions.get("dialogs")
        row = await dialogs.by_slug(slug) if dialogs is not None else None  # type: ignore[attr-defined]
        if row is None or (row.get("share_mode") or "local") not in ("public", "key"):
            raise HTTPException(404, "nothing is shared here")
        query_key = request.query_params.get("key")
        if row["share_mode"] == "key" and query_key is not None:
            if not dialogs.allows(row, query_key):  # type: ignore[attr-defined]
                raise HTTPException(403, "wrong key")
            return row, query_key
        presented = request.cookies.get(SHARE_COOKIE_PREFIX + slug) or request.headers.get("x-share-key")
        if not dialogs.allows(row, presented):  # type: ignore[attr-defined]
            raise HTTPException(403, "this dialog needs its key: open the link that carries ?key=…")
        return row, None

    @api.get("/c/{slug}/robots.txt")
    async def dialog_robots(slug: str) -> PlainTextResponse:
        """Crawlers that reach a shared dialog anyway are told to leave."""
        return PlainTextResponse("User-agent: *\nDisallow: /\n", headers={"X-Robots-Tag": "noindex, nofollow"})

    @api.get("/c/{slug}/transcript")
    async def dialog_transcript(slug: str, request: Request) -> JSONResponse:
        dialogs = app.extensions.get("dialogs")
        row, _key = await _shared_dialog(slug, request)
        if dialogs is None:
            raise HTTPException(404, "nothing is shared here")
        try:
            page = await dialogs.page(row["id"], slug)  # type: ignore[attr-defined]
        except KeyError as exc:
            raise HTTPException(404, "nothing is shared here") from exc
        except RuntimeError as exc:
            raise HTTPException(503, "sharing is not available") from exc
        return JSONResponse(page, headers=noindex)

    @api.get("/c/{slug}/media/{presentation_id}/{item_id}")
    async def dialog_media(slug: str, presentation_id: str, item_id: str, request: Request) -> Response:
        dialogs = app.extensions.get("dialogs")
        row, _key = await _shared_dialog(slug, request)
        found = await dialogs.media(row["id"], presentation_id, item_id) if dialogs is not None else None  # type: ignore[attr-defined]
        if found is None:
            raise HTTPException(404, "no such media")
        mime, location = found
        if location.startswith(("https://", "http://")):
            return RedirectResponse(location, status_code=302, headers=noindex)
        # An attached document is a download here as in the app: only a picture, a clip or a sound
        # is shown in place, and an SVG, which can carry script, is not one of them.
        shown = mime.split("/", 1)[0] in ("image", "video", "audio") and mime != "image/svg+xml"
        return FileResponse(location, media_type=mime, content_disposition_type="inline" if shown else "attachment", headers={**noindex, **artifact_headers(mime)})

    @api.get("/c/{slug}")
    async def dialog_page(slug: str, request: Request) -> Response:
        try:
            _row, key = await _shared_dialog(slug, request)
        except HTTPException as exc:
            return _share_refusal(request, exc.status_code if exc.status_code in (403, 404) else 404)
        response = RedirectResponse("/app/c/" + quote(slug, safe=""), status_code=303, headers=noindex)
        if key:
            # The key leaves the address after the first open, so a link copied from the page does not carry it.
            response.set_cookie(
                SHARE_COOKIE_PREFIX + slug,
                key,
                httponly=True,
                samesite="lax",
                path=f"/c/{slug}",
                max_age=30 * 86400,
                secure=request.url.scheme == "https",
            )
        return response

    # -- shared services: /s/<slug>/… is proxied to the service's port ---------------------
    # A shared service runs pages an agent wrote, so it never runs as itself on the app's origin: it is
    # served by the door, a listener of its own (``api_services_door``), and a request that arrives here
    # is sent there. Only when no door can be reached (an https app with no name for one yet) is the
    # page served here, in a sandbox that takes its origin away.
    # No auth dependency: public mode is open to anyone, key mode to whoever presents the key.

    @api.get("/s/{slug}/robots.txt")
    async def shared_robots(slug: str) -> Any:
        """Crawlers that reach a shared service anyway are told to leave (the proxied pages say the same in a header)."""
        return PlainTextResponse("User-agent: *\nDisallow: /\n", headers={"X-Robots-Tag": "noindex, nofollow"})

    @api.get("/s/{slug}")
    async def shared_root(slug: str, request: Request) -> RedirectResponse:
        return RedirectResponse(f"/s/{slug}/" + (f"?{request.url.query}" if request.url.query else ""))

    @api.api_route("/s/{slug}/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"])
    async def shared_proxy(slug: str, path: str, request: Request) -> Any:
        at_door = bool(request.scope.get(api_services_door.SCOPE_KEY))
        door = public_address.services_base(settings)
        if not at_door and door:
            # 307 keeps the method and the body. The raw path, because the decoded one is not an address.
            raw = request.scope.get("raw_path", request.url.path.encode()).decode("latin-1")
            return RedirectResponse(door + raw + (f"?{request.url.query}" if request.url.query else ""), status_code=307)
        # In the sandbox a page's own requests carry no cookie at all, so a key cannot live in one:
        # it travels in the prefix, which every relative address the page uses inherits.
        slug, _, carried = slug.partition("~")
        prefix = f"/s/{slug}~{carried}" if carried else f"/s/{slug}"
        services = app.extensions.get("services")
        row = await services.by_slug(slug) if services is not None else None  # type: ignore[attr-defined]
        code = request.query_params.get("phone")
        if row is not None and at_door and code:
            # A phone's QR. Spent here, moved into a cookie, and off the address, as a key is.
            issued = await pairing.redeem_phone(app.db, code, slug, lan=bool(request.scope.get(api_services_door.LAN_KEY)))
            if issued is None:
                raise HTTPException(403, "this code was used already or has run out: show the QR again")
            rest = [(k, v) for k, v in request.query_params.multi_items() if k != "phone"]
            moved: Any = RedirectResponse(f"/s/{slug}/{path}" + (f"?{urlencode(rest)}" if rest else ""), status_code=303)
            moved.set_cookie(PHONE_COOKIE_PREFIX + slug, issued, httponly=True, samesite="lax", path=f"/s/{slug}", max_age=pairing.PHONE_PASS_HOURS * 3600, secure=_cookie_is_secure(request.scope, request.headers, door))
            return moved
        held = request.cookies.get(PHONE_COOKIE_PREFIX + slug)
        phone = bool(at_door and row is not None and held and await pairing.phone_admitted(app.db, slug, held, lan=bool(request.scope.get(api_services_door.LAN_KEY))))
        if row is None or ((row.get("share_mode") or "local") not in SHARE_MODES[1:] and not phone):
            raise HTTPException(404, "nothing is shared here")
        cookie_name = SHARE_COOKIE_PREFIX + slug
        presented = request.query_params.get("key")
        if row["share_mode"] == "key" and presented is not None:
            if not services.share_allows(row, presented):  # type: ignore[attr-defined]
                raise HTTPException(403, "wrong key")
            rest = [(k, v) for k, v in request.query_params.multi_items() if k != "key"]
            query = f"?{urlencode(rest)}" if rest else ""
            if not at_door:
                return RedirectResponse(f"/s/{slug}~{quote(presented, safe='')}/{path}{query}", status_code=303)
            # The key moves from the address into a cookie, so the link people copy afterwards does not carry it.
            response: Any = RedirectResponse(f"/s/{slug}/{path}{query}", status_code=303)
            response.set_cookie(cookie_name, presented, httponly=True, samesite="lax", path=f"/s/{slug}", max_age=30 * 86400, secure=_cookie_is_secure(request.scope, request.headers, door))
            return response
        if not phone and not services.share_allows(row, carried or request.cookies.get(cookie_name) or request.headers.get("x-share-key")):  # type: ignore[attr-defined]
            raise HTTPException(403, "this service needs its key: open the link that carries ?key=…")
        # Loopback for a process of this machine, the host's bridge address for one on the host.
        address = await dial_address(services, row)
        if address is None:
            raise HTTPException(503, "the service is not running")
        # Nothing under /s/ is for search engines: the address is the only secret of a public share.
        answer = {"X-Robots-Tag": "noindex, nofollow, noarchive"}
        if not at_door and request.headers.get("origin") == "null":
            # A sandboxed page is a stranger to its own address: a module script, a font and a plain
            # fetch of its own backend are all cross-origin requests now, and a modern bundle is a
            # blank page without this. They carry no credentials, so this opens nothing.
            answer |= {"Access-Control-Allow-Origin": "null", "Access-Control-Expose-Headers": "*", "Vary": "Origin"}
            if request.method == "OPTIONS" and "access-control-request-method" in request.headers:
                allowed = {"Access-Control-Allow-Methods": "*", "Access-Control-Allow-Headers": request.headers.get("access-control-request-headers", "*")}
                return Response(status_code=204, headers={**answer, **allowed})
        upstream = f"http://{address}:{row['port']}/{path}" + (f"?{request.url.query}" if request.url.query else "")
        response = await forward_http(request, upstream, prefix, strip_cookies=(SESSION_COOKIE, api_two_factor.PENDING_COOKIE, PHONE_COOKIE_PREFIX + slug), sandbox=not at_door, extra_headers=answer, hint=unreachable_hint(app.settings, address, int(row["port"])))
        # A page must not outlive the share in a browser cache: switching a service back to LAN-only takes
        # effect on the next reload, not when the cached copy expires.
        if response.headers.get("content-type", "").startswith("text/html"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @api.websocket("/s/{slug}/{path:path}")
    async def shared_socket(websocket: WebSocket, slug: str, path: str) -> None:
        """A shared service's WebSocket, on the rules its pages are on.

        It is opened at the door, as its page was. On the app's address only a sandboxed page may have
        one, for the service that has no door, and that page's origin is the word ``null``. A browser
        always names an origin here, and a page of another site is sent away before the key in a visitor's
        cookie can be used on its behalf.
        """
        at_door = bool(websocket.scope.get(api_services_door.SCOPE_KEY))
        origin = websocket.headers.get("origin")
        if at_door:
            allowed = origin is None or urlsplit(origin).netloc.lower() == websocket.headers.get("host", "").lower()
        else:
            allowed = origin == "null" and not public_address.services_base(settings)
        slug, _, carried = slug.partition("~")
        services = app.extensions.get("services")
        row = await services.by_slug(slug) if allowed and services is not None else None  # type: ignore[attr-defined]
        held = websocket.cookies.get(PHONE_COOKIE_PREFIX + slug)
        phone = bool(at_door and row is not None and held and await pairing.phone_admitted(app.db, slug, held, lan=bool(websocket.scope.get(api_services_door.LAN_KEY))))
        if row is None or ((row.get("share_mode") or "local") not in SHARE_MODES[1:] and not phone):
            await websocket.close(code=1008)
            return
        presented = carried or websocket.query_params.get("key") or websocket.cookies.get(SHARE_COOKIE_PREFIX + slug) or websocket.headers.get("x-share-key")
        address = await dial_address(services, row) if phone or services.share_allows(row, presented) else None  # type: ignore[attr-defined]
        if address is None:
            await websocket.close(code=1008)
            return
        rest = [(k, v) for k, v in websocket.query_params.multi_items() if k != "key"]
        upstream = f"ws://{address}:{row['port']}/{path}" + (f"?{urlencode(rest)}" if rest else "")
        await forward_websocket(websocket, upstream, f"/s/{slug}~{carried}" if carried else f"/s/{slug}", strip_cookies=(SESSION_COOKIE, api_two_factor.PENDING_COOKIE, PHONE_COOKIE_PREFIX + slug))

    @api.post("/api/sessions/{session_id}/loop")
    async def set_session_loop(session_id: str, body: LoopBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Attach (or replace) the session's loop."""
        loops = app.extensions.get("loops")
        if loops is None:
            raise HTTPException(503, "loops are not installed")
        try:
            return await loops.create(session_id, instruction=body.instruction, mode=body.mode, interval_seconds=(body.interval_minutes or 0) * 60 or None, max_runs=body.max_runs, start_now=body.start_now)
        except KeyError as exc:
            raise HTTPException(404, "no such session") from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @api.post("/api/sessions/{session_id}/loop/action")
    async def session_loop_action(session_id: str, body: LoopActionBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """pause | resume | stop | remove | run (an iteration now)."""
        loops = app.extensions.get("loops")
        if loops is None:
            raise HTTPException(503, "loops are not installed")
        try:
            if body.action == "pause":
                return await loops.pause(session_id, body.reason or "paused by the operator")
            if body.action == "resume":
                return await loops.resume(session_id)
            if body.action == "stop":
                return await loops.stop(session_id, body.reason or "stopped by the operator")
            if body.action == "remove":
                return {"removed": await loops.remove(session_id)}
            if body.action == "run":
                await loops.schedule_next(session_id, 0, "run now")
                return {"fired": await loops._fire_if_due(session_id)}
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        raise HTTPException(422, "action is pause, resume, stop, remove or run")

    @api.post("/api/sessions/{session_id}/tools")
    async def set_session_tools(session_id: str, body: ToolsOffBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        try:
            return {"tools_off": await manager.set_tools_off(session_id, body.tools_off)}
        except KeyError as exc:
            raise HTTPException(404, "no such session") from exc

    @api.post("/api/sessions/{session_id}/brief")
    async def set_brief(session_id: str, body: BriefBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        try:
            return {"brief": await manager.set_brief(session_id, body.brief)}
        except KeyError:
            raise HTTPException(404, "no such session") from None

    @api.get("/api/commands")
    async def list_commands(_: dict[str, Any] = Depends(auth)) -> list[dict[str, Any]]:
        """Only what this installation can run: a palette entry that answers with a refusal is a lie."""
        return [{"name": c.name, "args": c.args, "description": c.description, "scope": c.scope, "confirm": c.confirm} for c in slash.available(app)]

    @api.get("/api/models")
    async def list_models(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """What a model picker outside the app reads (the terminal client's ``/model``): the presets,
        each provider's kind and name, the default and the efforts. No address and no key, as for the
        side panel: a terminal's credential reaches this and nothing of the settings."""
        raw = app.config.model_dump(mode="json")
        providers = raw.get("providers") or {}
        presets = [
            {
                "id": pid,
                "label": preset.display(pid),
                "provider": preset.provider,
                "model": preset.model,
                "thinking": preset.thinking,
                "reasoning_effort": preset.reasoning_effort,
                "images": preset.images,
                "favourite": preset.favourite,
                "context_window": preset.context_window,
                "max_output_tokens": preset.max_output_tokens,
                "provider_kind": str((providers.get(preset.provider) or {}).get("kind") or ""),
                "billing": str((providers.get(preset.provider) or {}).get("billing") or ""),
                "effort_levels": _effort_plan(preset.provider, preset.model),
            }
            for pid, preset in app.config.presets.items()
        ]
        presets.sort(key=lambda entry: (str(entry["label"]).lower(), entry["id"]))
        default = app.config.default_preset()
        return {
            "default": default[0] if default else "",
            "presets": presets,
            "providers": [{"id": pid, "kind": str(conf.get("kind") or ""), "name": str(conf.get("name") or ""), "billing": str(conf.get("billing") or "")} for pid, conf in providers.items()],
            "efforts": list(get_args(ReasoningEffort)),
        }

    @api.get("/api/skills")
    async def list_skills(_: dict[str, Any] = Depends(auth)) -> list[dict[str, Any]]:
        """The enabled skills, for the composer to offer by name and description."""
        entries = await manager.skills.list("default")
        return [{"id": e.id, "name": e.name, "description": e.description} for e in entries if e.enabled]

    @api.post("/api/sessions/{session_id}/command")
    async def run_slash_command(session_id: str, body: CommandBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Run a slash command for this session and return the text the chat would have shown."""
        try:
            text = await slash.run_command(app, session_id, body.line)
        except KeyError as exc:
            if setting_of(exc) is not None:  # a provider without a key, not an unknown command
                raise refusal(409, exc) from exc
            raise HTTPException(404, f"unknown command or session: {exc}") from exc
        except ValueError as exc:
            raise refusal(400, exc) from exc
        except RuntimeError as exc:
            # A compaction no model could make arrives here naming the summary model's row.
            raise refusal(409, exc) from exc
        except TelegramBusy as exc:
            raise HTTPException(429, str(exc)) from exc
        except LLMError as exc:
            raise model_refusal(exc) from exc
        return {"text": redact.redact(text)}

    @api.get("/api/limits/spend")
    async def limits_spend(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Observed spend since the counter reset, with unreleased quotes from every date."""
        limits = app.config.limits
        return await InferenceBudget(app.db).spend_view(
            since=limits.total_since or None, total_cap=limits.usd_total,
            provider_caps=limits.usd_total_per_provider,
        )

    @api.post("/api/limits/reset-total")
    async def limits_reset_total(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Start the total counters afresh from now; past usage stays recorded, it just no longer counts."""
        raw = app.config.model_dump(mode="json")
        raw.setdefault("limits", {})["total_since"] = datetime.now(UTC).isoformat()
        await app.save_config(type(app.config).model_validate(raw))
        return {"total_since": app.config.limits.total_since}

    # -- board ---------------------------------------------------------------------------------

    def _board():  # type: ignore[no-untyped-def]
        board = app.extensions.get("board")
        if board is None:
            raise HTTPException(503, "the board is not installed")
        return board

    @api.get("/api/board")
    async def board_list(include_done: int = 0, project: str | None = None, session: str | None = None, _: dict[str, Any] = Depends(auth)) -> list[dict[str, Any]]:
        """Every task, or with ``project`` one project's board: the shell's project lens over the Board screen.

        ``session`` narrows it to the tasks that chat or its subagents created (``origin_session_id``),
        for the chat's own board in its panel; a subagent's id answers with its leader's. Tasks merely
        assigned to a staff member's chat are not that chat's. An unknown session lists nothing. It
        combines with ``project`` and ``include_done``.

        A project's task carries its project's and its assignee's names: the screen's card is the only
        place it is read there, and a card that names neither the work's project nor who did it read as
        an empty title. ``needs_you`` says why a card waits on the operator, for the screen's filter.

        ``due_at`` is the card's due instant (UTC) or ``null``, and ``overdue`` whether it has passed with
        the work open. ``assignee`` is ``{kind: "staff", id, name, color}``, ``{kind: "operator"}`` for a card
        the operator keeps for themselves (its ``needs_you`` is ``assigned``), or ``null``."""
        tasks = await _board().list(None, include_done=bool(include_done), project_id=project or None, session_id=session or None)
        await _board().mark_needs_you(tasks)
        await _board().mark_chat_finishes(tasks)
        projects = {r["id"]: r["name"] for r in await manager.db.fetchall("SELECT id, name FROM projects")}
        staff = {r["id"]: {"kind": "staff", "id": r["id"], "name": r["name"], "color": r["color"]} for r in await manager.db.fetchall("SELECT id, name, color FROM staff")}
        for task in tasks:
            task["project_name"] = projects.get(task.get("project_id") or "")
            task["assignee"] = {"kind": "operator"} if task.get("assignee_operator") else staff.get(task.get("assignee_staff_id") or "")
        return tasks

    @api.get("/api/projects/{project_id}/board")
    async def project_board(project_id: str, include_done: int = 0, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """A project's board: its tasks with their assignees, what waits on the operator, and the counts."""
        project = await manager.projects.get(project_id)
        if project is None:
            raise HTTPException(404, "no such project")
        board = await _board().project_board(project_id, include_done=bool(include_done))
        return {"project": {"id": project.id, "name": project.name, "ephemeral": project.settings.ephemeral, "system": project.settings.system}, **board}

    def _review():  # type: ignore[no-untyped-def]
        review = getattr(app.extensions.get("staff"), "review", None)
        if review is None:
            raise HTTPException(503, "review and merge need the staff runtime")
        return review

    @api.get("/api/board/{task_id}/review")
    async def board_review(task_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """What merging a task's staff branch would bring and what stands in its way; read-only."""
        try:
            return await _review().review(task_id)  # type: ignore[no-any-return]
        except KeyError:
            raise HTTPException(404, "no such task") from None
        except ReviewRefused as exc:
            raise HTTPException(409, str(exc)) from exc

    @api.get("/api/board/{task_id}/review/since-previous")
    async def board_review_since_previous(task_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """The branch's change since the previous result's head: what the latest attempt did; read-only."""
        try:
            return await _review().since_previous(task_id)  # type: ignore[no-any-return]
        except KeyError:
            raise HTTPException(404, "no such task") from None
        except ReviewRefused as exc:
            raise HTTPException(409, str(exc)) from exc

    @api.get("/api/peers")
    async def peers_list(_: dict[str, Any] = Depends(auth)) -> dict[str, str]:
        peers = app.extensions.get("peers")
        return await peers.registry() if peers is not None else {}  # type: ignore[attr-defined]

    @api.post("/api/peers")
    async def peers_register(body: PeerBody, _: dict[str, Any] = Depends(auth)) -> dict[str, str]:
        peers = app.extensions.get("peers")
        if peers is None:
            raise HTTPException(503, "peers are not installed")
        if await manager.get_state(body.session_id) is None:
            raise HTTPException(404, "no such session")
        try:
            await peers.register(body.name, body.session_id)  # type: ignore[attr-defined]
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return await peers.registry()  # type: ignore[attr-defined]

    @api.delete("/api/peers/{name}")
    async def peers_forget(name: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        peers = app.extensions.get("peers")
        if peers is None:
            raise HTTPException(503, "peers are not installed")
        return {"forgotten": await peers.forget(name.lower())}  # type: ignore[attr-defined]

    # -- inbound events ------------------------------------------------------------------

    @api.post("/api/inbound")
    async def inbound_post(body: InboundBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        inbound = app.extensions.get("inbound")
        if inbound is None:
            raise HTTPException(503, "inbound events are not installed")
        try:
            return await inbound.deliver(source=body.sender, text=body.text, session_ref=body.session, default_title="[inbound]", prompt=body.prompt)  # type: ignore[attr-defined]
        except TelegramBusy as exc:
            raise HTTPException(429, str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc

    ci_failures = CiFailures(app)

    @api.post("/webhooks/{provider}")
    async def webhook(provider: str, request: Request) -> dict[str, Any]:
        # Every pre-verification refusal looks the same from outside: an anonymous caller learns nothing about what is configured.
        inbound = app.extensions.get("inbound")
        conf = app.config.webhooks.get(provider)
        if inbound is None or conf is None or not conf.enabled or not conf.secret:
            logger.warning("webhook %s refused: %s", provider, "not installed" if inbound is None else "unknown or disabled" if conf is None or not conf.enabled else "no secret configured")
            raise HTTPException(401, "refused")
        declared = request.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > WEBHOOK_MAX_BYTES:
            raise HTTPException(413, "payload too large")
        raw = await request.body()
        if len(raw) > WEBHOOK_MAX_BYTES:
            raise HTTPException(413, "payload too large")
        if not verify_signature(conf.scheme, conf.secret, raw, {k.lower(): v for k, v in request.headers.items()}):
            raise HTTPException(401, "refused")
        stamped = request.headers.get("x-github-delivery") or request.headers.get("x-delivery-id")
        # Without a delivery id, identical bodies within the same minute are one event; later repeats are new ones.
        delivery_id = stamped or hashlib.sha256(raw).hexdigest() + ":" + datetime.now(UTC).strftime("%Y%m%d%H%M")
        try:
            payload = json.loads(raw.decode("utf-8")) if raw else {}
        except ValueError:
            payload = {"raw": raw.decode("utf-8", "replace")[:PAYLOAD_MAX_CHARS]}
        event = request.headers.get("x-github-event") or request.headers.get("x-event") or ""
        if not event and isinstance(payload, dict) and isinstance(payload.get("event") or payload.get("type"), str):
            event = str(payload.get("event") or payload.get("type"))[:100]
        if provider == "github" and event in ("check_run", "check_suite", "workflow_run", "status") and conf.scheme != "github":
            raise HTTPException(401, "refused")
        issue_sync = app.extensions.get("issue_sync")

        async def observe_issue(conn: Any) -> None:
            if provider == "github" and issue_sync is not None:
                await issue_sync.record_webhook_in(conn, event, payload)

        summary = flatten_payload(payload)
        text = (f"event: {event}\n" if event else "") + summary
        try:
            receipt = await record_signed_delivery(
                app.db, manager.bus, inbound, provider=provider, event=event, delivery_id=delivery_id,
                payload=payload, payload_digest=hashlib.sha256(raw).hexdigest(), summary=summary,
                observe=observe_issue,
            )
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 — persistence must succeed before acknowledging a signed event.
            logger.warning("could not persist signed webhook %s", provider, exc_info=True)
            raise HTTPException(503, "the signed delivery could not be persisted; retry it") from exc
        if not receipt["fresh"]:
            return {"status": "duplicate", "delivery_id": delivery_id}
        if receipt.get("observation"):
            ci_failures.spawn(receipt["observation"], link=ci_link(event, payload))
        if conf.deliver == "events":
            return {"status": "accepted", "delivery_id": delivery_id, "delivered": "events"}
        try:
            result = await inbound.deliver(source=f"webhook:{provider}", text=text, session_ref=conf.session or None, default_title=f"[webhook {provider}]", prompt=conf.prompt)  # type: ignore[attr-defined]
        except Exception as exc:  # noqa: BLE001 — the sender must get a status, and the failure goes to the inbox
            logger.warning("webhook %s could not run", provider, exc_info=True)
            # The accepted event may already have woken a standing rule. Forgetting its identity
            # would repeat that action when the sender retries after a failed direct launch.
            if app.notifications is not None:
                await app.notifications.post(Draft("system", f"Webhook {provider} could not start a run", f"{type(exc).__name__}: {exc}", kind="webhook_failed", tone="warning", source=f"webhook:{provider}"))
            raise HTTPException(503, "accepted but could not start a run; see the inbox") from exc
        return {"status": "accepted", "delivery_id": delivery_id, **result}

    @api.get("/api/sessions/{session_id}/verifications")
    async def session_verifications(session_id: str, _: dict[str, Any] = Depends(auth)) -> list[dict[str, Any]]:
        rows = await app.db.fetchall("SELECT id, run_id, criterion, command, exit_code, passed, output_digest, output_head, duration_ms, at, sandboxed, dependencies, tree, tests_run, tests_skipped, file_digests FROM verifications WHERE session_id = ? ORDER BY id DESC LIMIT 100", (session_id,))
        r = redact.shared()
        return [{**dict(row), "criterion": r.redact(row["criterion"]), "command": r.redact(row["command"]), "output_head": r.redact(row["output_head"] or "")} for row in rows]

    @api.post("/api/sessions/{session_id}/compact")
    async def compact_session(session_id: str, body: CompactBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        try:
            # A compaction a live link's visitor asks for is their work: on the link's service model, counted
            # against the link, and refused once it is spent. Outside a turn, nothing else would say so.
            with share_turns.charging(str(_.get("share") or "")) if _.get("via") == "share" else nullcontext():
                summary = await manager.compact(session_id, body.instructions)
        except KeyError as exc:
            if setting_of(exc) is not None:
                raise refusal(409, exc) from exc
            raise HTTPException(404, "no such session") from exc
        except RuntimeError as exc:
            raise refusal(409, exc) from exc
        return {"summary": summary}

    @api.post("/api/sessions/{session_id}/clear")
    async def clear_session(session_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Start over with an empty working history; the workspace, the brief and the settings stay."""
        try:
            return await manager.clear_history(session_id)
        except KeyError as exc:
            raise HTTPException(404, "no such session") from exc
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc

    @api.get("/api/sessions/{session_id}/export/download")
    async def session_export(session_id: str, _: dict[str, Any] = Depends(auth)) -> Response:
        """The whole session as one Markdown file: every turn, tool call and result, with the spend at the end."""
        state = await manager.get_state(session_id)
        if state is None:
            raise HTTPException(404, "no such session")
        lines = [f"# {state.session.title}", "", f"Session {session_id}, exported {datetime.now(UTC).strftime('%Y-%m-%d %H:%M UTC')}.", ""]
        for m in await manager.transcript(session_id):
            view = message_view(m)
            if view.get("internal"):
                continue
            who = {"user": "Operator", "assistant": "Agent", "tool": "Tool", "system": "System"}.get(m.role.value, m.role.value)
            if view.get("text"):
                lines += [f"## {who}", "", redact.redact(view["text"]), ""]
            for call in view.get("tool_calls", []):
                lines += [f"### → {call['name']}", "", "```json", json.dumps(call["arguments"], ensure_ascii=False, indent=1)[:4000], "```", ""]
            for result in view.get("tool_results", []):
                lines += [f"### ← result{' (error)' if result.get('is_error') else ''}", "", "```", result["content"][:4000], "```", ""]
        usage = await app.db.fetchone("SELECT count(*) c, sum(input_tokens) i, sum(output_tokens) o, sum(cache_read_tokens) ch, sum(cost_usd) usd FROM usage_events WHERE session_id = ?", (session_id,))
        if usage and usage["c"]:
            lines += ["## Spend", "", f"{usage['c']} model calls · {int(usage['i'] or 0):,} in ({int(usage['ch'] or 0):,} cached) · {int(usage['o'] or 0):,} out · ${float(usage['usd'] or 0):.4f}", ""]
        body = "\n".join(lines)
        return Response(content=body, media_type="text/markdown; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="session-{session_id}.md"'})

    @api.post("/api/sessions/{session_id}/policy/grant")
    async def policy_grant(session_id: str, body: dict[str, Any], _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Let one refused call through: ``{"key": "<approval key from the refusal>"}``."""
        try:
            grants = await manager.grant(session_id, str(body.get("key") or ""), via=front_of(_))
        except KeyError as exc:
            raise HTTPException(404, "no such session") from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"grants": grants}

    @api.get("/api/sessions/{session_id}/policy/similar/{key}")
    async def policy_similar(session_id: str, key: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """What "Allow similar" would let through for an open request, or ``null`` when nothing narrower than the call does."""
        if await manager.get_state(session_id) is None:
            raise HTTPException(404, "no such session")
        try:
            # ``server``: the MCP server "Allow all from <server>" would allow, with the spans offered.
            server = manager.server_of(session_id, key)
            return {"similar": manager.similar_of(session_id, key),
                    "server": {"name": server, "hours": list(SERVER_GRANT_HOURS), "default_hours": SERVER_GRANT_DEFAULT_HOURS} if server else None,
                    # Whether "Allow similar in this project" is offered, and the reason when it is not.
                    "project": manager.project_scope_of(session_id, key)}
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @api.post("/api/sessions/{session_id}/policy/grant-server")
    async def policy_grant_server(session_id: str, body: dict[str, Any], _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Allow every tool of an MCP server in this session: ``{"key": "<approval key>", "hours": 1 | 2 | 6 | 12 | 0}``
        for the server an open request came from, or ``{"server": "<name>", "hours": …}`` (0: for the whole session)."""
        try:
            hours = float(body["hours"]) if body.get("hours") is not None else None
            return await manager.grant_server(session_id, str(body.get("key") or ""), server=str(body.get("server") or ""),
                                              hours=hours, via=front_of(_))
        except KeyError as exc:
            raise HTTPException(404, "no such session") from exc
        except (TypeError, ValueError) as exc:
            raise HTTPException(400, str(exc)) from exc

    @api.get("/api/sessions/{session_id}/policy/standing")
    async def policy_standing(session_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """The session's standing grants ("Allow similar", "Allow all from <server>") with the time each has left,
        and beside them, as ``project``, the rules its project holds for every chat (taken back from the project)."""
        state = await manager.get_state(session_id)
        if state is None:
            raise HTTPException(404, "no such session")
        return {"standing": manager.standing(state), "project": manager.project_approvals(state)}

    @api.delete("/api/sessions/{session_id}/policy/standing/{grant_id}")
    async def policy_revoke_standing(session_id: str, grant_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Take one standing grant back; what it allowed is asked about again."""
        try:
            return {"standing": await manager.revoke_standing(session_id, grant_id, via=front_of(_))}
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc

    @api.post("/api/sessions/{session_id}/policy/grant-similar")
    async def policy_grant_similar(session_id: str, body: dict[str, Any], _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Allow calls like a refused one until the session ends: ``{"key": "<approval key>"}``."""
        try:
            return await manager.grant_similar(session_id, str(body.get("key") or ""), via=front_of(_))
        except KeyError as exc:
            raise HTTPException(404, "no such session") from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @api.post("/api/sessions/{session_id}/policy/refuse")
    async def policy_refuse(session_id: str, body: dict[str, Any], _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Leave one refused call refused: ``{"key": "<approval key>"}``. The request stops being open."""
        try:
            return await manager.refuse(session_id, str(body.get("key") or ""), via=front_of(_))
        except KeyError as exc:
            raise HTTPException(404, "no such session") from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @api.get("/api/sessions/{session_id}/egress")
    async def session_egress(session_id: str, limit: int = 200, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        return {"items": await manager.egress(session_id, limit=limit)}

    @api.get("/api/sessions/{session_id}/tools/timing")
    async def session_tool_timing(session_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        return {"items": await manager.tool_timing(session_id)}

    @api.get("/api/policy")
    async def policy_rules(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        policy = manager.policy()
        return {"rules": policy.describe(), "egress_allow": policy.egress_allow}

    @api.post("/api/sessions/{session_id}/stop")
    async def stop(session_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        return {"stopped": await manager.stop(session_id)}

    @api.post("/api/sessions/{session_id}/model")
    async def set_model(session_id: str, body: dict[str, Any], _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """``{"clear": true}`` returns the session to the global default; otherwise any of
        ``provider`` (a configured client id), ``model``, ``thinking``, ``reasoning_effort``, and
        ``account``: the subscription account of the session's model, "" for the model's own."""
        state = await manager.get_state(session_id)
        if state is None:
            raise HTTPException(404, "no such session")
        if _.get("via") == "share" and (refused := await api_session_share.pick_refused(app, _, body)):
            return JSONResponse({"detail": refused, "code": "not_allowed"}, status_code=403)  # type: ignore[return-value]
        account = body.get("account")
        if account is not None and not isinstance(account, str):
            raise HTTPException(400, "account must be a string")
        if _.get("via") == "share":
            share = str(_.get("share") or "")
            rule = share_turns.rule_of(await share_turns.policy_of(manager.db, share), "main")
            if rule is not None:
                # A link that sets the conversation's model keeps its visitor's pick beside the link: written
                # on the session, it would also be what the operator's next turn runs on.
                effort = "none" if body.get("thinking") is False else body.get("reasoning_effort")
                try:
                    pick = await manager.set_link_pick(session_id, share, rule, preset=body.get("preset") or None, effort=effort,
                                                       account=account, clear=bool(body.get("clear")))
                except ValueError as exc:
                    return JSONResponse({"detail": str(exc), "code": "not_allowed"}, status_code=403)  # type: ignore[return-value]
                return {"ok": True, "share_pick": pick}
        if body.get("context_window"):
            # Per-session window (in memory): smaller than the model's for cheap runs or tests.
            state.context_window = max(8_000, int(body["context_window"]))
        orchestrators = app.extensions.get("orchestrator")
        if orchestrators is not None and (body.get("preset") or body.get("clear")):
            # The chip on an orchestrator's chat chooses the project's orchestrator model: the next
            # orchestrator of the project, after a replacement, runs the same one.
            try:
                await orchestrators.preflight_model_chosen(session_id, body.get("preset") or None, clear=bool(body.get("clear")))
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
        try:
            await manager.set_model(
                session_id,
                model_name=body.get("model"),
                provider=body.get("provider"),
                preset=body.get("preset") or None,
                thinking=body.get("thinking"),
                reasoning_effort=body.get("reasoning_effort"),
                account=account,
                clear=bool(body.get("clear")),
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if orchestrators is not None and (body.get("preset") or body.get("clear")):
            try:
                await orchestrators.model_chosen(session_id, body.get("preset") or None, clear=bool(body.get("clear")))
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
        dispatcher = app.extensions.get("dispatcher")
        if dispatcher is not None and (body.get("preset") or body.get("clear")):
            # The chip on the main chat chooses the main orchestrator's model in Settings.
            await dispatcher.model_chosen(session_id, body.get("preset") or None, clear=bool(body.get("clear")))
        if body.get("thinking") is False or body.get("reasoning_effort"):
            # The effort on the orchestrators' chats is their Settings' too; written only on the session,
            # the effort hook those runs are built from would overrule it at the next turn.
            effort = "none" if body.get("thinking") is False else str(body["reasoning_effort"])
            if orchestrators is not None:
                await orchestrators.effort_chosen(session_id, effort)
            if dispatcher is not None:
                await dispatcher.effort_chosen(session_id, effort)
        return {"ok": True, "model": await session_model_label(state), **(await session_thinking(state))}

    @api.post("/api/sessions/{session_id}/vision")
    async def set_session_vision(session_id: str, body: dict[str, Any], _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """``{"preset": id}`` makes an image-capable preset the vision model of this session alone;
        ``""`` returns it to the global one. ``{"effort": …}`` is how hard it thinks, ``""`` the global
        effort; either may come alone. Its own endpoint rather than a field of ``/model``: that
        one's ``clear`` and preset choice reach the orchestrators' models, and a vision model is none of
        their business. Answers with what Details draws."""
        if await manager.get_state(session_id) is None:
            raise HTTPException(404, "no such session")
        preset = body.get("preset")
        effort = body.get("effort")
        if preset is None and effort is None:
            raise HTTPException(400, "preset or effort is required")
        if preset is not None and not isinstance(preset, str):
            raise HTTPException(400, "preset must be a string")
        if effort is not None and not isinstance(effort, str):
            raise HTTPException(400, "effort must be a string")
        try:
            if effort is not None:
                task_effort.check(effort)
            if preset is not None:
                await manager.set_vision(session_id, preset)
            if effort is not None:
                await manager.set_vision_effort(session_id, effort)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"ok": True, **manager.vision_view(session_id)}

    # -- MCP per session --------------------------------------------------------------

    @api.get("/api/sessions/{session_id}/mcp")
    async def session_mcp(session_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        state = await manager.get_state(session_id)
        if state is None:
            raise HTTPException(404, "no such session")
        return {"enabled": manager.mcp_enabled(state), "servers": manager.mcp.status()}

    @api.put("/api/sessions/{session_id}/mcp")
    async def set_session_mcp(session_id: str, body: dict[str, Any], _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        try:
            enabled = await manager.set_mcp(session_id, str(body["server"]), bool(body.get("enabled", True)))
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(502, str(exc)) from exc
        return {"enabled": enabled, "servers": manager.mcp.status()}

    # -- workspace files ------------------------------------------------------------

    def _safe_path(root: Path, rel: str) -> Path:
        target = (root / rel).resolve()
        if root.resolve() not in target.parents and target != root.resolve():
            raise HTTPException(400, "path escapes the workspace")
        # A session's log scratch sits in the sealed state directory on purpose, and the pane is rooted
        # at it only by ``_pane_target`` for that session's own logs; the containment above keeps the
        # answer inside that one directory, so the rest of the state volume stays sealed.
        own_logs = (manager.settings.state_dir / SCRATCH_DIR_NAME).resolve() in root.resolve().parents
        if not own_logs and sealed_root(str(target), [str(p) for p in manager.protected_paths()]) is not None:
            # The containment above is what normally keeps this pane inside the operator's own work.
            # This is the same answer the tools get, asked again here: a root that ever comes to sit
            # over part of the installation must not open it through a browser either.
            raise HTTPException(403, "that path is part of the installation, not of its work")
        return target

    def _read_path(root: Path, path: str) -> dict[str, Any]:
        """A directory listing or a file's text at ``path`` under ``root`` (the sessions' and the workspaces' file panes share it)."""
        target = _safe_path(root, path)
        if target.is_file():
            if target.stat().st_size > 512_000:
                return {"path": path, "kind": "file", "truncated": True, "content": target.read_text(errors="replace")[:512_000]}
            try:
                return {"path": path, "kind": "file", "content": target.read_text(encoding="utf-8")}
            except UnicodeDecodeError:
                return {"path": path, "kind": "binary", "size": target.stat().st_size}
        if not target.is_dir():
            raise HTTPException(404, "no such path")
        entries = []
        for child in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
            if child.name in {".git", "__pycache__", "node_modules", ".venv"}:
                continue
            if _contained(root, str(child.relative_to(root.resolve()))) is None:
                continue
            try:
                stat = child.stat()
            except OSError:
                continue
            entries.append({"name": child.name, "dir": child.is_dir(), "size": stat.st_size, "mtime": stat.st_mtime})
        return {"path": path, "kind": "dir", "entries": entries}

    def _contained(root: Path, rel: str) -> Path | None:
        """``_safe_path`` as a filter: the real path when it is inside the pane, ``None`` when it is not.

        A search reaches paths nobody typed — whatever the walk or ripgrep turned up — so every one
        of them is put through the browser's own check rather than trusted for having come from
        under the root. A link out of the tree and a name that lands in the installation are both
        simply absent from the answer.
        """
        try:
            return _safe_path(root, rel)
        except HTTPException:
            return None

    def _walk_files(root: Path) -> Iterator[str]:
        """Every file under ``root`` as a root-relative path, skipping what the browser never shows."""
        for folder, dirs, names in os.walk(root, followlinks=False):
            dirs[:] = sorted(d for d in dirs if d not in FILE_SEARCH_SKIP and not d.startswith("."))
            base = Path(folder).relative_to(root)
            for name in sorted(names):
                yield name if str(base) == "." else f"{base}/{name}"

    def _rg_lines(args: list[str], root: Path, budget: float, cancel: threading.Event | None = None) -> Iterator[str]:
        """Run ripgrep in ``root`` and hand back its output a line at a time, for at most ``budget`` seconds.

        The budget is enforced on the process, not between the lines it writes: a query with no
        matches writes nothing, and a reader waiting on that pipe consults no deadline of its own.
        The watchdog kills ripgrep when the budget is spent or when ``cancel`` is raised, the read
        ends by EOF, and the caller sees a short answer instead of a walk of the whole tree.

        The caller also stops at its own bounds, so the process must not be left to finish a walk
        nobody is reading: closing the generator kills it and drains the pipe, which is why every
        caller wraps this in ``closing``.
        """
        process = subprocess.Popen(
            args, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, errors="replace", start_new_session=True
        )
        stop_watch = _kill_after(process, budget, cancel)
        try:
            assert process.stdout is not None
            for line in process.stdout:
                stripped = line.rstrip("\n")
                if stripped:
                    yield stripped
        finally:
            stop_watch()
            _end_search(process)
            if process.stdout is not None:
                process.stdout.close()
            process.wait()

    def _rg_file_list(root: Path, budget: float, cancel: threading.Event | None) -> Iterator[str] | None:
        """Ripgrep's own file list, which already honours .gitignore — ``None`` where ripgrep is not installed."""
        if shutil.which("rg") is None:
            return None
        args = ["rg", "--files", "--no-messages"]
        for name in sorted(FILE_SEARCH_SKIP):
            args += ["--glob", f"!{name}"]
        return _rg_lines(args, root, budget, cancel)

    def _search_names(root: Path, query: str, limit: int, cancel: threading.Event | None = None) -> tuple[list[dict[str, Any]], bool, str]:
        """Files and folders under ``root`` whose name matches ``query``: (results, truncated, engine).

        Bounded three ways at once — entries visited, results collected, and wall-clock — because
        this answers a key press in the explorer's filter box and a workspace with a node_modules in
        it is not a size the caller knows in advance. Whichever bound is reached first ends the
        search and sets ``truncated``; a partial answer arrives in the same shape as a whole one.

        Folders are found through the files under them, which is what both walkers produce: a folder
        with nothing in it is not something a file search is looking for.
        """
        deadline = time.monotonic() + FILE_SEARCH_BUDGET_SECONDS
        pattern = query.lower()
        is_glob = any(ch in query for ch in "*?[")

        def matches(name: str, rel: str) -> bool:
            if is_glob:
                return fnmatch.fnmatch(name.lower(), pattern) or fnmatch.fnmatch(rel.lower(), pattern)
            return pattern in name.lower()

        results: list[dict[str, Any]] = []
        offered: set[str] = set()

        def take(rel: str, kind: str) -> None:
            if rel in offered:
                return
            offered.add(rel)
            target = _contained(root, rel)
            if target is None:
                return
            try:
                stat = target.stat()
            except OSError:
                return
            results.append({"path": rel, "kind": kind, "size": stat.st_size, "mtime": stat.st_mtime})

        lister = _rg_file_list(root, FILE_SEARCH_BUDGET_SECONDS, cancel)
        truncated = False
        visited = 0
        with closing(lister if lister is not None else _walk_files(root)) as walker:
            for rel in walker:
                visited += 1
                if visited > FILE_SEARCH_MAX_ENTRIES or time.monotonic() > deadline or (cancel is not None and cancel.is_set()):
                    truncated = True
                    break
                parts = rel.split("/")
                for depth in range(1, len(parts)):
                    branch = "/".join(parts[:depth])
                    if matches(parts[depth - 1], branch):
                        take(branch, "dir")
                if matches(parts[-1], rel):
                    take(rel, "file")
                if len(results) >= limit:
                    truncated = True
                    break
        if time.monotonic() > deadline or (cancel is not None and cancel.is_set()):
            # The watchdog can end the read before one line has arrived, so the loop above may never
            # have looked at the clock. A search that ran out of time answers with what it has and
            # says so, whether the budget went between two hits or inside one silent walk.
            truncated = True
        return results[:limit], truncated, "rg" if lister is not None else "walk"

    def _search_content(root: Path, query: str, limit: int, cancel: threading.Event | None = None) -> tuple[list[dict[str, Any]], bool]:
        """Lines under ``root`` containing ``query``, as (hits, truncated).

        The query is matched literally, not as a pattern: the box it comes from is a search field,
        and a half-typed bracket there should find nothing rather than fail or run away. Binary
        files, files over the size cap and anything the browser hides are ripgrep's own defaults
        plus the same exclusions the tree uses.
        """
        deadline = time.monotonic() + FILE_GREP_BUDGET_SECONDS
        args = [
            "rg", "--line-number", "--no-heading", "--color", "never", "--no-messages",
            "--fixed-strings", "--smart-case", "--max-filesize", FILE_GREP_MAX_FILESIZE,
            "--max-columns", str(FILE_GREP_MAX_COLUMNS), "--max-columns-preview", "--null",
        ]
        for name in sorted(FILE_SEARCH_SKIP):
            args += ["--glob", f"!{name}"]
        args += ["--", query]
        hits: list[dict[str, Any]] = []
        truncated = False
        with closing(_rg_lines(args, root, FILE_GREP_BUDGET_SECONDS, cancel)) as lines:
            for line in lines:
                if time.monotonic() > deadline or (cancel is not None and cancel.is_set()):
                    truncated = True
                    break
                # ``--null`` ends the path with a NUL rather than a colon, so a file whose own name
                # carries one is still read exactly; the line number is what follows, up to the
                # first colon after it.
                rel, sep, rest = line.partition("\0")
                number, _, text = rest.partition(":")
                if not sep or not rel or not number.isdigit() or _contained(root, rel) is None:
                    continue
                hits.append({"path": rel, "line": int(number), "text": text[:FILE_GREP_MAX_COLUMNS]})
                if len(hits) >= limit:
                    truncated = True
                    break
        if time.monotonic() > deadline or (cancel is not None and cancel.is_set()):
            # The watchdog can end the read before one line has arrived, so the loop above may never
            # have looked at the clock. A search that ran out of time answers with what it has and
            # says so, whether the budget went between two hits or inside one silent walk.
            truncated = True
        return hits, truncated

    def _file_response(root: Path, path: str) -> FileResponse:
        target = _safe_path(root, path)
        if not target.is_file():
            raise HTTPException(404, "no such file")
        return FileResponse(
            target,
            media_type=mimetypes.guess_type(target.name)[0] or "application/octet-stream",
            filename=target.name,
            headers={"Access-Control-Allow-Origin": "https://web.telegram.org"},
        )

    async def _store_uploads(root: Path, files: list[UploadFile], sub: str = "") -> list[str]:
        """Write uploads under ``root/sub`` without clobbering what is there; returns the names used."""
        folder = _safe_path(root, sub) if sub else root
        folder.mkdir(parents=True, exist_ok=True)
        names: list[str] = []
        for upload_file in files:
            name = Path(upload_file.filename or "file").name
            target = folder / name
            counter = 1
            while target.exists():
                target = folder / f"{Path(name).stem}-{counter}{Path(name).suffix}"
                counter += 1
            with target.open("wb") as fh:
                while chunk := await upload_file.read(1 << 20):
                    fh.write(chunk)
            names.append(target.name)
        return names

    async def _files_root(session_id: str, folder_id: str, *, write: bool = False) -> Path | HostPane:
        return (await _pane(session_id, folder_id, write=write))[0]

    async def _pane(session_id: str, folder_id: str, *, write: bool = False) -> tuple[Path | HostPane, bool]:
        """The pane's root and whether it is sealed: whether git's metadata and credential files are
        kept out of it (:func:`daedalus.host.deliverables.secret_part`). Only the orchestrator's pane
        is: it shows the operator the project and its staff's worktrees rather than one agent's own
        work, and what it shows the operator may pass on."""
        state = await manager.get_state(session_id)
        if state is None:
            raise HTTPException(404, "no such session")
        if state.project is not None and manager.is_orchestrator(state):
            return _orchestrator_root(state.project, folder_id, write=write), True
        return await _session_root(state, folder_id, write=write), False

    def _orchestrator_root(project: Any, folder_id: str, *, write: bool) -> Path | HostPane:
        """A folder of the orchestrator's project, or a staff worktree in one, read-only.

        Its own address (no folder id) is the primary folder, not the session's directory: an
        orchestrator of a host project runs from an empty directory of its own, and the pane showed
        that emptiness while the project's files sat on the host. A worktree is named by its pane id
        (``wt~<folder>~<name>``) and resolved to ``<folder>/.agents/worktrees/<name>`` here, so the
        app never hands the host a path to open.
        """
        if write:
            raise HTTPException(403, "the orchestrator's file pane is read-only: it shows the project and its staff's work, and writes nothing")
        worktree = parse_worktree_pane(folder_id) if folder_id.startswith(WORKTREE_PANE) else None
        if worktree is not None:
            folder = project.folder(worktree[0])
        elif folder_id.startswith(WORKTREE_PANE):
            raise HTTPException(404, "no such worktree in this project")
        else:
            folder = project.folder(folder_id) if folder_id else project.primary
        if folder is None:
            raise HTTPException(404, "no such folder in this project")
        root = worktree_root(folder, worktree[1]) if worktree is not None else str(folder.path)
        if folder.local(manager.projects.local_env):
            return Path(root)
        if folder.env == "host":
            return _host_pane(root)
        raise HTTPException(404, f"{folder.path} is in the {folder.env}, which nothing here reaches")

    def _sealed_path(path: str) -> None:
        if (part := secret_part(path)) is not None:
            raise HTTPException(403, f"{part} holds the repository's metadata or credentials and is not shown here")

    async def _session_root(state: Any, folder_id: str, *, write: bool = False) -> Path | HostPane:
        """The directory a session's file pane is rooted at: its workspace, or another folder of its project.

        Another folder opens only when the session's walls let it read that folder — a session with
        a directory of its own reads nothing but that directory — and an upload only when they let it
        write there, so the pane cannot put a file where the agent itself could not.

        A folder on the host, seen from the container, is no folder of this process: a session whose
        commands run there (a chat started on the host, a session in a host project folder) keeps its
        files in that folder while its directory here holds only the inbox, and the pane used to show
        that inbox and nothing the agent made. Such a root is a :class:`HostPane`, which reads it
        through the host terminal bridge in the same shapes.
        """
        services = state.services
        on_host = False
        if not folder_id:
            backend = services.exec_backend if services is not None else None
            if foreign_paths(backend) and machine_of(backend) != "host":
                raise HTTPException(409, "this conversation's files are on the operator's machine, where its terminal works; the pane does not reach them yet")
            if services is not None and machine_of(backend) == "host":
                root = services.workspace_dir
                on_host = True
            else:
                root = state.workspace
        else:
            folder = state.project.folder(folder_id) if state.project is not None else None
            if folder is None:
                raise HTTPException(404, "no such folder in this session's project")
            if services is None or not services.contains(folder.path):
                raise HTTPException(403, f"{folder.path} is not a folder this session can read")
            root = folder.path
            on_host = folder.env == "host" and manager.projects.local_env != "host"
        if write and services is not None and not services.contains(root, write=True):
            raise HTTPException(403, f"{root} is read-only for this session")
        if write and on_host and services is not None and services.remote_readonly:
            # A host session has no walls of this process; its read-only promise is kept here instead.
            raise HTTPException(403, f"{root} is read-only for this session")
        if on_host:
            return _host_pane(str(root))
        return root

    def _host_pane(root: str) -> HostPane:
        bridge = manager.host_bridge
        if bridge is None:
            raise HTTPException(503, f"this folder is on the host, and {BRIDGE_DOWN}")
        return HostPane(bridge, root)

    def _pane_target(session_id: str, folder_id: str, root: Path | HostPane, path: str) -> tuple[Path | HostPane, str]:
        """The root and path the pane reads ``path`` from: the session's log scratch for its own logs.

        The app names a job's log ``.jobs/<id>.log`` under the session's folder, as it always was;
        when the folder is read-only the host kept that log in the state volume instead, and this is
        the one place the pane learns so. Every other path, and every path of a writable folder, is
        read where it was asked for.
        """
        services = manager.locator_services(session_id)
        if folder_id or services is None or services.log_file(path) is None or services.log_root is None:
            return root, path
        return services.log_root, path

    # Every route of the pane answers under two addresses: the session's own folder, and
    # ``/folders/{folder_id}`` for another folder of its project. The folder is part of the path rather
    # than a query parameter because the app builds each file's address as ``{base}/download?path=…``
    # in many places — the preview, the page preview's links, the panel's history, a download — and a
    # base that already names the folder reaches every one of them unchanged.

    @api.post("/api/sessions/{session_id}/files/upload")
    @api.post("/api/sessions/{session_id}/folders/{folder_id}/files/upload")
    async def session_files_upload(session_id: str, folder_id: str = "", path: str = Form(""), files: list[UploadFile] = File(default=[]), _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Put files into the session's workspace, or another folder of its project, without a message to the agent."""
        root = await _files_root(session_id, folder_id, write=True)
        if not files:
            raise HTTPException(400, "no files")
        if isinstance(root, HostPane):
            return {"files": await root.store_uploads(files, path)}
        return {"files": await _store_uploads(root, files, path)}

    @api.get("/api/sessions/{session_id}/files")
    @api.get("/api/sessions/{session_id}/folders/{folder_id}/files")
    async def list_files(session_id: str, folder_id: str = "", path: str = "", _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        pane, sealed = await _pane(session_id, folder_id)
        if sealed:
            _sealed_path(path)
            listing = await pane.read_path(path) if isinstance(pane, HostPane) else _read_path(pane, path)
            if listing.get("kind") == "dir":
                listing["entries"] = [e for e in listing.get("entries") or [] if secret_part(str(e.get("name") or "")) is None]
            return listing
        root, where = _pane_target(session_id, folder_id, pane, path)
        if isinstance(root, HostPane):
            return await root.read_path(where)
        return _read_path(root, where)

    @api.get("/api/sessions/{session_id}/files/search")
    @api.get("/api/sessions/{session_id}/folders/{folder_id}/files/search")
    async def search_files(session_id: str, folder_id: str = "", q: str = "", limit: int = FILE_SEARCH_MAX_RESULTS, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Find a file by name anywhere in the session's tree — the explorer's filter box, unbounded by what it has loaded.

        ``q`` is a case-insensitive substring of the name, or a glob when it carries one of ``*?[``;
        a glob is matched against the name and against the path, so ``*.py`` and ``src/**/*.py``
        both work. Every answer goes through the browser's containment, so a symlink out of the
        tree and a path inside the installation are absent rather than refused.
        """
        root, sealed = await _pane(session_id, folder_id)
        query = q.strip()
        if not query:
            return {"query": "", "results": [], "truncated": False, "engine": "none"}
        wanted = max(1, min(int(limit), FILE_SEARCH_MAX_RESULTS))
        if isinstance(root, HostPane):
            results, truncated, engine = await root.search_names(query, wanted)
        else:
            results, truncated, engine = await _run_search(_search_names, root, query, wanted)
        if sealed:
            results = [r for r in results if secret_part(str(r.get("path") or "")) is None]
        return {"query": query, "results": results, "truncated": truncated, "engine": engine}

    @api.get("/api/sessions/{session_id}/files/grep")
    @api.get("/api/sessions/{session_id}/folders/{folder_id}/files/grep")
    async def grep_files(session_id: str, folder_id: str = "", q: str = "", limit: int = FILE_SEARCH_MAX_RESULTS, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Find a line by its text anywhere in the session's tree, with the line it is on.

        Content search is ripgrep's job and is not reimplemented in Python: an install without it
        gets 501 and a sentence saying so, which the panel shows in place of the results instead of
        offering a search that would walk the whole tree in the event loop.
        """
        root, sealed = await _pane(session_id, folder_id)
        if not isinstance(root, HostPane) and shutil.which("rg") is None:
            raise HTTPException(501, "content search needs ripgrep (rg), which is not installed here; search by name instead")
        query = q.strip()
        if not query:
            return {"query": "", "hits": [], "truncated": False}
        wanted = max(1, min(int(limit), FILE_SEARCH_MAX_RESULTS))
        if isinstance(root, HostPane):
            # The host's own ripgrep, or its grep: what this container has installed says nothing about it.
            hits, truncated = await root.search_content(query, wanted)
        else:
            hits, truncated = await _run_search(_search_content, root, query, wanted)
        if sealed:
            hits = [h for h in hits if secret_part(str(h.get("path") or "")) is None]
        return {"query": query, "hits": hits, "truncated": truncated}

    @api.get("/api/sessions/{session_id}/download")
    @api.get("/api/sessions/{session_id}/folders/{folder_id}/download")
    async def download(request: Request, session_id: str, path: str, folder_id: str = "", _: dict[str, Any] = Depends(auth)) -> Response:
        pane, sealed = await _pane(session_id, folder_id)
        if sealed:
            _sealed_path(path)
            root, where = pane, path
        else:
            root, where = _pane_target(session_id, folder_id, pane, path)
        if isinstance(root, HostPane):
            return await root.download(where, request.headers.get("range", ""))
        return _file_response(root, where)

    # The pane's changes. Each one passes the write gate of an upload, and every path in it the read
    # containment, for the source and the destination alike; the work is ``api_pane_ops`` here and the
    # methods of ``HostPane`` for a folder on the host, so these handlers only pick which.

    async def _changing(session_id: str, folder_id: str) -> tuple[Path | HostPane, api_pane_ops.Trash, api_pane_ops.Owner]:
        root = await _files_root(session_id, folder_id, write=True)
        named = root.root if isinstance(root, HostPane) else str(root)
        return root, api_pane_ops.Trash(manager.settings.state_dir / "trash"), api_pane_ops.Owner(session_id, folder_id, named)

    def _body_flag(body: dict[str, Any], key: str) -> bool:
        value = body.get(key, False)
        if not isinstance(value, bool):
            raise HTTPException(400, f"{key} must be true or false")
        return value

    @api.post("/api/sessions/{session_id}/files/rename")
    @api.post("/api/sessions/{session_id}/folders/{folder_id}/files/rename")
    async def files_rename(session_id: str, body: dict[str, Any], folder_id: str = "", _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """``{"from", "to", "replace": false}``: rename or move inside the pane → ``{"path"}``, and
        ``"replaced": {"id", "path"}`` when a taken destination went to the trash first."""
        root, trash, owner = await _changing(session_id, folder_id)
        replace = _body_flag(body, "replace")
        if isinstance(root, HostPane):
            return await root.rename(body.get("from"), body.get("to"), replace=replace, trash=trash, owner=owner)
        return await asyncio.to_thread(api_pane_ops.rename, root, body.get("from"), body.get("to"), replace=replace, trash=trash, owner=owner, locate=_safe_path)

    @api.post("/api/sessions/{session_id}/files/copy")
    @api.post("/api/sessions/{session_id}/folders/{folder_id}/files/copy")
    async def files_copy(session_id: str, body: dict[str, Any], folder_id: str = "", _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """``{"from", "to", "replace": false}``: copy inside the pane, a folder whole → ``{"path"}``, as rename answers."""
        root, trash, owner = await _changing(session_id, folder_id)
        replace = _body_flag(body, "replace")
        if isinstance(root, HostPane):
            return await root.copy(body.get("from"), body.get("to"), replace=replace, trash=trash, owner=owner)
        return await asyncio.to_thread(api_pane_ops.copy, root, body.get("from"), body.get("to"), replace=replace, trash=trash, owner=owner, locate=_safe_path)

    @api.post("/api/sessions/{session_id}/files/mkdir")
    @api.post("/api/sessions/{session_id}/folders/{folder_id}/files/mkdir")
    async def files_mkdir(session_id: str, body: dict[str, Any], folder_id: str = "", _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """``{"path"}``: a new folder, with the folders above it → ``{"path"}``."""
        root, _trash, _owner = await _changing(session_id, folder_id)
        if isinstance(root, HostPane):
            return await root.mkdir(body.get("path"))
        return await asyncio.to_thread(api_pane_ops.mkdir, root, body.get("path"), locate=_safe_path)

    @api.post("/api/sessions/{session_id}/files/create")
    @api.post("/api/sessions/{session_id}/folders/{folder_id}/files/create")
    async def files_create(session_id: str, body: dict[str, Any], folder_id: str = "", _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """``{"path"}``: a new empty file → ``{"path"}``."""
        root, _trash, _owner = await _changing(session_id, folder_id)
        if isinstance(root, HostPane):
            return await root.create(body.get("path"))
        return await asyncio.to_thread(api_pane_ops.create, root, body.get("path"), locate=_safe_path)

    @api.post("/api/sessions/{session_id}/files/delete")
    @api.post("/api/sessions/{session_id}/folders/{folder_id}/files/delete")
    async def files_delete(session_id: str, body: dict[str, Any], folder_id: str = "", _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """``{"paths": [...], "permanent": false}`` → ``{"trashed": [{"id", "path"}]}``, or with
        ``permanent`` ``{"deleted": [paths]}``. All paths are checked before any is touched."""
        root, trash, owner = await _changing(session_id, folder_id)
        permanent = _body_flag(body, "permanent")
        if isinstance(root, HostPane):
            return await root.delete(body.get("paths"), permanent=permanent, trash=trash, owner=owner)
        return await asyncio.to_thread(api_pane_ops.delete, root, body.get("paths"), permanent=permanent, trash=trash, owner=owner, locate=_safe_path)

    @api.post("/api/sessions/{session_id}/files/restore")
    @api.post("/api/sessions/{session_id}/folders/{folder_id}/files/restore")
    async def files_restore(session_id: str, body: dict[str, Any], folder_id: str = "", _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """``{"ids": [...]}`` → ``{"restored": [paths]}``: trashed entries of this same pane, back where they were."""
        root, trash, owner = await _changing(session_id, folder_id)
        if isinstance(root, HostPane):
            return await root.restore(body.get("ids"), trash=trash, owner=owner)
        return await asyncio.to_thread(api_pane_ops.restore, root, body.get("ids"), trash=trash, owner=owner, locate=_safe_path)

    # -- the queue: what was sent to a working agent and has not reached it yet -------------

    @api.get("/api/sessions/{session_id}/steer")
    async def list_steer(session_id: str, _: dict[str, Any] = Depends(auth)) -> list[dict[str, Any]]:
        """Messages this session has taken in and not yet handed to the model, steers first."""
        state = await manager.get_state(session_id)
        if state is None:
            raise HTTPException(404, "no such session")
        return await manager.queued_input(session_id)

    @api.post("/api/sessions/{session_id}/steer/{msg_id}")
    async def steer_queued(session_id: str, msg_id: str, interrupt: bool = False, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Hand a message waiting for the end of the turn to the run now, before its next model call.
        With ``interrupt`` the tool calls under way are broken off too, so it is read at once."""
        state = await manager.get_state(session_id)
        if state is None:
            raise HTTPException(404, "no such session")
        if interrupt:
            stopped = await manager.steer_past_queue(session_id, msg_id)
            if stopped is None:
                raise HTTPException(409, "that message has already reached the agent")
            return {"steered": True, "interrupted": stopped}
        if not await manager.steer_queued(session_id, msg_id):
            raise HTTPException(409, "that message has already reached the agent")
        return {"steered": True}

    @api.delete("/api/sessions/{session_id}/steer/{msg_id}")
    async def drop_steer(session_id: str, msg_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Take a waiting message back. 409 once the run has read it — by then it is in the history,
        not in a queue — and for an id nothing waits under, which for a message sent without a receipt
        is all a delivered one leaves behind. A message another device withdrew first answers as
        withdrawn: that is the truth about it, whoever pressed first."""
        state = await manager.get_state(session_id)
        if state is None:
            raise HTTPException(404, "no such session")
        # Read before the withdrawal, whose last act removes it: the words go back to the field when
        # the operator took the message back to change it.
        message = await manager.waiting_message(session_id, msg_id)
        outcome = await manager.drop_queued_input(session_id, msg_id)
        if outcome == "delivered":
            raise HTTPException(409, "that message has already reached the agent")
        if outcome != "withdrawn":
            raise HTTPException(409, "that message is no longer waiting")
        return {"deleted": True, **({"message": message} if message is not None else {})}

    # -- usage / balance / status ---------------------------------------------------

    @api.post("/api/usage/direct")
    async def record_direct_usage(body: dict[str, Any], _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """A model call that bypassed the bot (curl against the key proxy) is booked like any other, at the provider's prices."""
        return await direct_usage_booking(manager)(body)

    def _account_label(provider_id: str, account: str) -> str:
        """The name the operator gave the account that answered a call, "" when it has none or there is none."""
        router = manager.providers.accounts
        if not account or router is None or provider_id not in manager.providers.available():
            return ""
        return router.label(manager.providers.get(provider_id).endpoint, account)

    @api.get("/api/usage")
    async def usage(days: int = 7, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        since = (datetime.now(UTC) - timedelta(days=days)).strftime("%Y-%m-%d")
        rows = await app.db.fetchall(
            "SELECT substr(at, 1, 10) day, provider_id, model, count(*) calls, sum(input_tokens) input_tokens,"
            " sum(output_tokens) output_tokens, sum(cache_read_tokens) cache_read_tokens,"
            " sum(reasoning_tokens) reasoning_tokens, sum(cost_usd) cost_usd, sum(cost_usd IS NULL) unmetered"
            " FROM usage_events WHERE at >= ? GROUP BY day, provider_id, model ORDER BY day DESC",
            (since,),
        )
        recent = await app.db.fetchall(
            "SELECT u.at, u.provider_id, u.model, u.purpose, u.session_id, u.run_id, u.input_tokens, u.output_tokens,"
            " u.cache_read_tokens, u.reasoning_tokens, u.cost_usd, u.duration_ms, u.first_byte_ms, u.first_token_ms,"
            f" {RATE_SQL} AS output_tokens_per_second, u.raw, u.account, s.title session_title"
            " FROM usage_events u LEFT JOIN sessions s ON s.id = u.session_id ORDER BY u.seq DESC LIMIT 200"
        )
        by_session = await app.db.fetchall(
            "SELECT u.session_id, s.title, count(*) calls, sum(u.input_tokens) input_tokens, sum(u.output_tokens) output_tokens,"
            " sum(u.cost_usd) cost_usd, sum(u.cost_usd IS NULL) unmetered FROM usage_events u LEFT JOIN sessions s ON s.id = u.session_id"
            " WHERE u.at >= ? GROUP BY u.session_id ORDER BY cost_usd DESC NULLS LAST, calls DESC LIMIT 20",
            (since,),
        )
        return {
            "daily": [dict(r) for r in rows],
            "recent": [{**dict(r), "raw": json.loads(r["raw"]), "account_label": _account_label(r["provider_id"], r["account"])} for r in recent],
            "sessions": [dict(r) for r in by_session],
            "subscriptions": await subscription_usage(),
            # Read after the subscriptions, so the reading just taken is in its own forecast.
            "forecasts": [f.view() for f in await quota_forecast(app.db)],
        }

    @api.get("/api/usage/speed")
    async def usage_speed(hours: int = 24, provider_id: str | None = None, model: str | None = None,
                          _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """How fast each provider and model answered over the last ``hours``: the median and p90 time to
        the first token, the median time to the first byte, the median output rate over the generation.

        Taken over streamed calls that produced a token, counting the attempt that answered; a call
        answered whole or cancelled has no speed. ``provider_id`` and ``model`` narrow it to one model,
        which is how a status line asks about the model a session runs on."""
        rows = await provider_speed(app.db, hours=hours, provider_id=provider_id or None, model=model or None)
        return {"hours": max(1, min(hours, MAX_WINDOW_HOURS)), "models": [row.view() for row in rows]}

    @api.get("/api/usage/provider/{provider_id}")
    async def usage_provider(provider_id: str, account: str = "", session_id: str = "", _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """One provider's day so far, its subscription windows when it is a login, its balance when it is metered."""
        today = datetime.now(UTC).strftime("%Y-%m-%d")
        row = await app.db.fetchone(
            "SELECT count(*) calls, sum(input_tokens) input_tokens, sum(output_tokens) output_tokens, sum(cache_read_tokens) cache_read_tokens,"
            " sum(cost_usd) cost_usd, sum(cost_usd IS NULL) unmetered FROM usage_events WHERE provider_id = ? AND at >= ?",
            (provider_id, today),
        )
        monitor = app.extensions.get("balance")
        balances = await monitor.current() if monitor is not None else {}  # type: ignore[attr-defined]
        subscriptions = await subscription_usage()
        conf = app.config.providers.get(provider_id)
        upstream = (keyproxy_upstream(conf.base_url) if conf is not None else "") or provider_id
        sub = subscriptions.get(upstream) or subscriptions.get(provider_id)
        target_account = account.strip()
        acct_store = getattr(manager, "subscription_accounts", None)
        if not target_account and acct_store is not None:
            if session_id:
                target_account = acct_store.chosen(session_id, upstream)
            if not target_account:
                target_account = acct_store.choice(upstream).default_account
        if target_account and target_account != "default" and isinstance(sub, dict):
            acct_sub = (sub.get("accounts") or {}).get(target_account)
            if isinstance(acct_sub, dict):
                sub = acct_sub
        return {"provider": provider_id, "today": dict(row) if row else {}, "subscription": sub, "balance": balances.get(provider_id)}

    async def subscription_usage() -> dict[str, Any]:
        """Quota windows of the Codex, Grok and Claude subscriptions and the OpenCode Go, Z.AI, MiniMax and
        Kimi plans, read from the key proxy that holds their logins and keys; each read is kept as a reading
        for the windows' forecast."""
        return await fetch_subscriptions(app)  # type: ignore[arg-type]

    @api.get("/api/balance")
    async def balance(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        monitor = app.extensions.get("balance")
        current = await monitor.current() if monitor is not None else {}  # type: ignore[attr-defined]
        return {"balances": current, "thresholds": app.config.balance.thresholds_usd}

    @api.get("/api/status")
    async def status(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        selfdev = app.extensions.get("selfdev")
        supervisor = await selfdev.supervisor_status() if selfdev is not None else None  # type: ignore[attr-defined]
        heartbeat = app.extensions.get("heartbeat")
        return {
            "model": app.config.model.model_dump(),
            "providers": list(manager.providers.available()),
            "supervisor": supervisor,
            "core_version": core_version(),
            "budget_exceeded": manager.budget_exceeded(),
            "sessions": await manager.list_sessions(limit=50),
            "notifications": await app.notifications.summary() if app.notifications is not None else {"unseen": 0, "needs_you": 0},
            "heartbeat": heartbeat.status() if heartbeat is not None else None,  # type: ignore[attr-defined]
        }

    @api.get("/api/system/launcher")
    async def launcher_status(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """The desktop launcher beside this process: its version and the newer release it found."""
        return await launcher_updates.describe(app)

    @api.post("/api/system/launcher/check")
    async def launcher_check(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Look for a newer release now rather than at the launcher's next half-hourly check."""
        try:
            return await launcher_updates.check_now(app)
        except launcher_bridge.LauncherBusy as exc:
            raise HTTPException(409, str(exc)) from None
        except launcher_bridge.LauncherUnavailable as exc:
            raise HTTPException(503, str(exc)) from None

    @api.post("/api/system/launcher/download")
    async def launcher_download(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Download and check the offered release while the app stays in use."""
        try:
            return await launcher_updates.download_now(app)
        except launcher_bridge.LauncherBusy as exc:
            raise HTTPException(409, str(exc)) from None
        except launcher_bridge.LauncherUnavailable as exc:
            raise HTTPException(503, str(exc)) from None

    @api.post("/api/system/launcher/install")
    async def launcher_install(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Install the offered release from the desktop window. The launcher refuses with its reason
        (no window, Docker mode, a package-managed copy, nothing newer), and that reason is the answer."""
        try:
            await launcher_updates.install_now(app)
        except launcher_bridge.LauncherBusy as exc:
            raise HTTPException(409, str(exc)) from None
        except launcher_bridge.LauncherUnavailable as exc:
            raise HTTPException(503, str(exc)) from None
        return {"started": True}

    @api.post("/api/system/launcher/channel")
    async def launcher_channel(body: dict[str, Any], _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Switch the native installation between Stable (releases only) and Beta (the code follows main)."""
        try:
            return await launcher_updates.set_channel(app, str(body.get("channel") or ""))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        except launcher_bridge.LauncherBusy as exc:
            raise HTTPException(409, str(exc)) from None
        except launcher_bridge.LauncherUnavailable as exc:
            raise HTTPException(503, str(exc)) from None

    @api.post("/api/system/launcher/update-code")
    async def launcher_update_code(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Move the agent's code to main's newest commit with the launcher's protected update. This
        process is stopped by it; the outcome is in the launcher's description once the app is back."""
        try:
            await launcher_updates.update_code(app)
        except launcher_bridge.LauncherBusy as exc:
            raise HTTPException(409, str(exc)) from None
        except launcher_bridge.LauncherUnavailable as exc:
            raise HTTPException(503, str(exc)) from None
        return {"started": True}

    def selfdev_on() -> None:
        """The proposals API answers only where changes are proposed at all.

        With the mode off the answer is 404, not an empty list: an empty list reads like "no changes
        yet" and the app would keep a navigation entry for a screen that can never fill.
        """
        if caps.selfdev.mode == "off":
            raise HTTPException(404, "self-development is off in this installation")

    @api.get("/api/capabilities")
    async def capability_report(request: Request, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """What this installation can do and why — the app hides what is not there instead of offering it.

        The mode was resolved once at startup; whether a change is waiting for a restart was not, and it is
        read here on every poll. It rides on this answer rather than on a route of its own because the app
        already asks this question and a banner that needs a second poll is a banner that arrives late.
        """
        selfdev = app.extensions.get("selfdev")
        pending = selfdev.pending_change() if selfdev is not None else None  # type: ignore[attr-defined]
        last = selfdev.last_change() if selfdev is not None else None  # type: ignore[attr-defined]
        answer = replace(caps, restart_required=pending, last_change=last).as_dict()
        # The components ride here for the same reason the pending change does: the shell already asks
        # this question, and a tab that should be badged because a configured feature is missing its
        # runtime must not wait for a second poll to find out.
        # Off the loop: nine probes, two walks of the models tree, four `which` calls and, the first
        # time, a subprocess. Milliseconds, but this is the path every page polls.
        answer["components"] = await asyncio.to_thread(lambda: component_registry().summary())
        # Whether a browser answers now, beside whether one was configured at startup: the Browser tab
        # says "the browser service is not running" rather than hiding what the agent could use.
        browsers = app.extensions.get("browser")
        answer["browser"]["available"] = any(env["available"] for env in browsers.environments()) if browsers is not None else False  # type: ignore[attr-defined]
        # Per request rather than per installation: the same native host is the operator's own
        # machine to the desktop window and a remote server to a phone on the network, and only the
        # first has a file manager in front of it.
        answer["reveal"] = {"available": api_reveal.available(settings.native, request), "platform": platform_family()}
        return answer

    @api.post("/api/self/restart")
    async def self_restart(force: bool = False, _: dict[str, Any] = Depends(auth), __: None = Depends(selfdev_on)) -> dict[str, Any]:
        """Apply the change the agent committed: the supervisor checks it and restarts onto it.

        The answer comes back before the restart does — this very process is what goes away — so it says
        what was started, and the app learns how it ended from the capabilities it polls afterwards.
        """
        selfdev = app.extensions.get("selfdev")
        if selfdev is None:
            raise HTTPException(404, "self-development is off in this installation")
        await _refuse_restart_while_busy(force)
        return {"result": await selfdev.restart_to_apply("the operator asked the app to apply the change")}  # type: ignore[attr-defined]

    # -- doctor -------------------------------------------------------------------------

    def _doctor_context(fix: bool) -> DoctorContext:
        return DoctorContext(settings=settings, config=app.config, db=app.db, manager=manager, front=app.front, extensions=dict(app.extensions), extension_failures=dict(app.extension_failures), guard=app.guard, fix=fix)

    @api.get("/api/doctor")
    async def doctor(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        checks = await run_checks(_doctor_context(False))
        return {"checks": [c.as_dict() for c in checks], "summary": summarize(checks)}

    @api.post("/api/doctor/fix")
    async def doctor_fix(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        checks = await run_checks(_doctor_context(True))
        return {"checks": [c.as_dict() for c in checks], "summary": summarize(checks)}

    # -- notifications ------------------------------------------------------------------

    def notifications_service() -> NotificationService:
        if app.notifications is None:
            raise HTTPException(503, "notifications are not installed")
        return app.notifications

    @api.get("/api/notifications")
    async def notifications_list(
        view: Literal["all", "unseen", "problems", "needs_you", "done"] = "all",
        project: str | None = Query(default=None, max_length=64),
        before: int | None = Query(default=None, ge=1),
        limit: int = Query(default=100, ge=1, le=500),
        _: dict[str, Any] = Depends(auth),
    ) -> dict[str, Any]:
        return dict(await notifications_service().list(view, project_id=project, before=before, limit=limit))

    @api.get("/api/notifications/summary")
    async def notifications_summary(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        return dict(await notifications_service().summary())

    @api.post("/api/notifications/seen")
    async def notifications_seen(body: NotificationsSeenBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        service = notifications_service()
        if sum((body.ids is not None, body.all, body.session_id is not None)) != 1:
            raise HTTPException(422, "name exactly one of ids, all or session_id")
        marked = await service.mark_seen(body.ids, everything=body.all, session_id=body.session_id)
        return {"marked": marked, "summary": await service.summary()}

    @api.post("/api/notifications/unseen")
    async def notifications_unseen(body: NotificationsUnseenBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        service = notifications_service()
        marked = await service.mark_unseen(body.ids)
        return {"marked": marked, "summary": await service.summary()}

    @api.delete("/api/notifications/{entry_id}")
    async def notifications_delete(entry_id: int, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        service = notifications_service()
        if not await service.delete(entry_id):
            raise HTTPException(404, "no such notification")
        return {"deleted": entry_id, "summary": await service.summary()}

    def installed_push() -> PushService | None:
        push = app.extensions.get("push")
        return push if isinstance(push, PushService) else None

    def push_service() -> PushService:
        push = installed_push()
        if push is None:
            raise HTTPException(503, "push is not installed")
        return push

    @api.post("/api/notifications/{entry_id}/act")
    async def notifications_act(entry_id: int, body: NotificationActBody, request: Request) -> Any:
        service = notifications_service()
        # Signed in, any action the entry offers. Otherwise only a pushed message's token, and with
        # it only the actions marked quick: what a lock screen may do, and a host-level permission
        # is never among them.
        quick_only = False
        try:
            await auth(request)
        except HTTPException as exc:
            push = installed_push()
            if exc.status_code != 401 or not body.token or push is None or not await push.verify_token(entry_id, body.token):
                raise
            quick_only = True
        push = installed_push()
        if body.via == "push" and push is not None:
            push.note_actor(entry_id, body.endpoint)
        try:
            resolution, view = await service.act(entry_id, body.action, body.value, via=body.via, quick_only=quick_only)
        except LookupError as exc:
            raise HTTPException(404, "no such notification") from exc
        except ActionRefused as exc:
            raise HTTPException(400, str(exc)) from exc
        except ActionConflict as exc:
            # The first answer wins; the second is shown what it was, with the entry as it now stands.
            return JSONResponse({"resolution": exc.resolution, "notification": await service.get(entry_id)}, status_code=409)
        return {"resolution": resolution, "notification": view}

    def _notification_preferences() -> dict[str, Any]:
        return {
            "preferences": app.config.notifications.model_dump(mode="json"),
            "revision": config_revision(app.config),
            "categories": list(NOTIFICATION_CATEGORIES),
            "zone": manager.presence.locale()[1],
        }

    @api.get("/api/notifications/preferences")
    async def notification_preferences(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        return _notification_preferences()

    @api.put("/api/notifications/preferences")
    async def put_notification_preferences(body: NotificationPreferencesBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        try:
            preferences = NotificationsConfig.model_validate(body.preferences)
        except ValidationError as exc:
            raise HTTPException(400, {"problems": [{"path": ".".join(str(p) for p in e["loc"]), "message": e["msg"]} for e in exc.errors()]}) from exc
        new_config = app.config.model_copy(update={"notifications": preferences})
        try:
            await app.save_config(new_config, expected_revision=body.base_revision)
        except ConfigConflict as exc:
            raise HTTPException(409, {"message": str(exc), "current_revision": exc.current_revision}) from exc
        return _notification_preferences()

    @api.post("/api/notifications/test")
    async def notifications_test(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        return {"delivered": await notifications_service().test()}

    # -- web push -----------------------------------------------------------------------

    @api.get("/api/push/config")
    async def push_config(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Whether this address can take push subscriptions, and the key a browser subscribes with."""
        return await push_service().config()

    @api.get("/api/push/subscriptions")
    async def push_subscriptions(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        return {"subscriptions": await push_service().devices()}

    @api.post("/api/push/subscriptions")
    async def push_subscribe(body: PushSubscriptionBody, request: Request, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        push = push_service()
        if push.reason():
            raise HTTPException(409, push.reason())
        try:
            view = await push.subscribe(body.endpoint, body.keys.p256dh, body.keys.auth, device=body.device, user_agent=request.headers.get("user-agent", ""))
        except PushRefused as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"subscription": view}

    @api.post("/api/push/subscriptions/renew")
    async def push_renew(body: PushRenewBody) -> dict[str, Any]:
        """Unauthenticated on purpose: the service worker renewing a subscription has no sign-in, and
        the old subscription's secret is the proof. It can only replace a device, never add one."""
        push = push_service()
        try:
            view = await push.renew(body.old_endpoint, body.old_auth, body.endpoint, body.keys.p256dh, body.keys.auth)
        except PermissionError as exc:
            raise HTTPException(403, "no such subscription") from exc
        except PushRefused as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"subscription": {"id": view["id"]}}

    @api.delete("/api/push/subscriptions/{subscription_id}")
    async def push_unsubscribe(subscription_id: int, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        if not await push_service().remove(subscription_id):
            raise HTTPException(404, "no such subscription")
        return {"deleted": subscription_id}

    # -- heartbeat ------------------------------------------------------------------------

    @api.get("/api/heartbeat")
    async def heartbeat_get(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        heartbeat = app.extensions.get("heartbeat")
        if heartbeat is None:
            raise HTTPException(503, "heartbeat is not installed")
        return {**heartbeat.status(), "template": HEARTBEAT_TEMPLATE}  # type: ignore[attr-defined]

    @api.put("/api/heartbeat")
    async def heartbeat_put(body: HeartbeatBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        heartbeat = app.extensions.get("heartbeat")
        if heartbeat is None:
            raise HTTPException(503, "heartbeat is not installed")
        if body.text is not None:
            heartbeat.write(body.text)  # type: ignore[attr-defined]
        patch = {k: v for k, v in body.model_dump().items() if k != "text" and v is not None}
        if patch:
            if patch.get("preset") and patch["preset"] not in app.config.presets:
                raise HTTPException(400, f"no such model preset {patch['preset']!r}")
            try:
                heartbeat_config = HeartbeatConfig.model_validate({**app.config.heartbeat.model_dump(), **patch})
            except ValueError as exc:
                raise HTTPException(400, "; ".join(str(e.get("msg")) for e in getattr(exc, "errors", lambda: [])()) or "invalid heartbeat settings") from exc
            new_config = app.config.model_copy(update={"heartbeat": heartbeat_config})
            await app.save_config(new_config)
            if app.front is not None:
                app.front.config = new_config
        return heartbeat.status()  # type: ignore[attr-defined]

    @api.post("/api/heartbeat/run")
    async def heartbeat_run(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        heartbeat = app.extensions.get("heartbeat")
        if heartbeat is None:
            raise HTTPException(503, "heartbeat is not installed")
        try:
            return {"session_id": await heartbeat.fire(manual=True)}  # type: ignore[attr-defined]
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc

    # -- proposals ------------------------------------------------------------------

    @api.get("/api/proposals")
    async def proposals(_: dict[str, Any] = Depends(auth), __: None = Depends(selfdev_on)) -> list[dict[str, Any]]:
        rows = await app.db.fetchall("SELECT * FROM change_proposals ORDER BY created_at DESC LIMIT 100")
        return [dict(r) for r in rows]

    @api.get("/api/proposals/{proposal_id}/diff")
    async def proposal_diff(proposal_id: str, _: dict[str, Any] = Depends(auth), __: None = Depends(selfdev_on)) -> dict[str, Any]:
        row = await app.db.fetchone("SELECT * FROM change_proposals WHERE id = ?", (proposal_id,))
        if row is None:
            raise HTTPException(404, "no such proposal")
        selfdev = app.extensions.get("selfdev")
        if selfdev is None:
            raise HTTPException(503, "self-development is not installed")
        spec = selfdev.repo(row["repo"])  # type: ignore[attr-defined]
        try:
            diff = await selfdev.gh("pr", "diff", str(row["pr_number"]), cwd=spec.checkout)  # type: ignore[attr-defined]
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(502, f"could not fetch the diff: {exc}") from exc
        return {"id": proposal_id, "diff": diff[:400_000]}

    @api.post("/api/proposals/{proposal_id}/decide")
    async def decide(proposal_id: str, body: DecisionBody, _: dict[str, Any] = Depends(auth), __: None = Depends(selfdev_on)) -> dict[str, Any]:
        selfdev = app.extensions.get("selfdev")
        if selfdev is None:
            raise HTTPException(503, "self-development is not installed")
        if body.decision not in ("approve", "reject"):
            raise HTTPException(400, "decision must be approve or reject")
        return {"result": await selfdev.decide(proposal_id, body.decision, reason=body.reason)}  # type: ignore[attr-defined]

    # -- schedules ------------------------------------------------------------------

    @api.get("/api/schedules")
    async def schedules(_: dict[str, Any] = Depends(auth)) -> list[dict[str, Any]]:
        scheduler = app.extensions.get("scheduler")
        return await scheduler.list() if scheduler is not None else []  # type: ignore[attr-defined]

    # -- settings -------------------------------------------------------------------

    async def _settings_view() -> dict[str, Any]:
        """The settings as the app edits them, with each endpoint's key state beside them.

        The key state is :func:`_provider_view`'s, the same answer Add a model gets from
        ``/api/onboarding``. Settings used to read "ready" from whether an adapter could be built and
        "key stored" from the configuration's own field, neither of which says whether the key proxy
        can sign a call, and so it showed an endpoint as ready with its key stored while Add a model,
        asking the proxy, showed the same endpoint with no key.
        """
        await adopt_stored_proxy_keys()
        keys = await keyproxy_keys()
        usable = set(manager.providers.available())
        data = app.config.model_dump(mode="json")
        data["revision"] = config_revision(app.config)
        data["providers_available"] = list(manager.providers.available())
        data["prompt"]["default_rules"] = DEFAULT_RULES.strip()
        data["prompt"]["stale_default"] = stale_copy(app.config.prompt.rules)
        data["search_backends"] = websearch.catalogue()
        # What an empty orchestrator preset means, so the setting can show it preselected.
        data["orchestrator"]["strongest"] = app.config.strongest_preset() or ""
        # And what an empty main orchestrator preset means: a mid-tier one.
        data["dispatcher"]["middle"] = app.config.middle_preset() or ""
        # What an empty translator preset means: the helpers' cheap one.
        data["translation"]["suggested"] = translation.translator_preset(app.config, manager.providers)
        # And what an empty fallback translator means for it: another route serving the same model, if any.
        data["translation"]["fallback_suggested"] = translation.automatic_fallback(
            app.config, data["translation"]["suggested"], ready=manager.providers.available(), health=manager.model_health,
            providers=manager.providers) if data["translation"]["suggested"] else ""
        # Every background role and the model it runs on now, with why, so a model chosen for the operator is never silent.
        data["background_roles"] = background_roles.describe(app.config, manager.providers, ready=manager.providers.available(), health=manager.model_health)
        # Which models are broken or slow, so Settings → Models and providers and every model picker can mark them.
        data["model_health"] = await manager.model_health.view(app.config)
        # What each level is sent as on each preset's model, so every place a level is chosen can name the
        # level a model that lacks it really gets.
        data["effort_levels"] = {pid: _effort_plan(preset.provider, preset.model) for pid, preset in app.config.presets.items()}
        # What a preset left to its model does with the on-demand tool groups, so the switch can say it.
        data["on_demand_defaults"] = {pid: on_demand_tool_groups_for(None, preset.model) for pid, preset in app.config.presets.items()}
        # What each preset costs and where that comes from, so its settings can say which source wins.
        data["prices"] = {pid: manager.providers.price_view(preset.provider, preset.model, routed=bool(preset.openrouter_providers)) for pid, preset in app.config.presets.items()}
        # What every source knows about each preset's window, so the settings can say why it is what it is.
        windows = getattr(app, "extensions", {}).get("context_windows")
        if windows is not None:
            data["context_window_sources"] = {pid: windows.view(preset)["sources"] for pid, preset in app.config.presets.items()}
        data["keyproxy_base"] = _keyproxy_origin()
        data["provider_keys"] = {pid: _key_state(_provider_view(pid, pc, usable, keys)) for pid, pc in app.config.providers.items()}
        masked = mask_provider_keys(data)
        for pid, entry in (masked.get("providers") or {}).items():
            state = masked["provider_keys"].get(pid)
            if state and state["via_proxy"]:
                # The proxy's key is the only one that signs a call through it.
                entry["api_key_set"] = state["key_held"] is True and state["key_kind"] == "api_key"
        return masked

    def _effort_plan(provider: str, model: str) -> dict[str, str]:
        endpoint = app.config.providers.get(provider)
        return effort_levels.plan(endpoint.kind if endpoint is not None else "", model)

    @api.get("/api/effort-levels")
    async def effort_levels_for(provider: str = "", model: str = "", _: dict[str, Any] = Depends(auth)) -> dict[str, str]:
        """What each level is sent as for a model not saved yet (Add a model); empty for a model nothing knows."""
        return _effort_plan(provider, model)

    def _key_state(view: dict[str, Any]) -> dict[str, Any]:
        return {name: view[name] for name in ("via_proxy", "key_held", "key_kind", "ready")}

    def _keyproxy_origin() -> str:
        """The one address this bot sends its own API token to, or "" when there is nothing to ask.

        It is the address the launcher gave this process, never one read back out of a provider
        entry: the provider list is written through this API, so deriving it from there turned
        "can add a model" into "can be handed the admin token" — the caller chose the host.
        """
        base = keyproxy_base()
        return base if any(is_keyproxy_url(p.base_url) for p in app.config.providers.values()) else ""

    upstreams_cache: dict[str, Any] = {"at": 0.0, "value": None, "client": None, "state": "none"}

    def keyproxy_client() -> httpx.AsyncClient:
        """One client for the health probe, kept for the life of the app rather than built per call."""
        client = upstreams_cache["client"]
        if client is None or client.is_closed:
            client = httpx.AsyncClient(timeout=5.0)
            upstreams_cache["client"] = client
        return client

    async def keyproxy_keys() -> dict[str, dict[str, Any]] | None:
        """Per upstream, whether the key proxy really holds a credential and of what kind; None when it cannot be asked.

        The proxy is the only process that knows: the bot's own configuration says which address an
        endpoint is reached at, never whether anything behind it can authenticate. Asking the
        configuration instead is how an installation with one key came to report six ready
        endpoints, five of which answered 404 to the first request made of them.

        ``/keys`` answers the bot alone, on the bot's own API token — which the proxy reads out of
        the same database — so nothing else on the loopback interface can enumerate the credentials.
        Cached for a few seconds and asked through one client: this is on the path of the first
        screen, and a key proxy that hangs made every app load wait out the timeout again.
        """
        origin = _keyproxy_origin()
        if not origin:
            upstreams_cache["state"] = "none"
            return None
        if upstreams_cache["at"] and time.monotonic() - float(upstreams_cache["at"]) < KEYPROXY_CACHE_SECONDS:
            return upstreams_cache["value"]  # type: ignore[return-value]
        try:
            response = await keyproxy_client().get(origin + "/keys", headers={"x-daedalus-token": api_token})
            listed = response.json().get("upstreams") if response.status_code == 200 else None
        except (httpx.HTTPError, ValueError):
            upstreams_cache["state"] = "unreachable"
            return None
        # A 403 is a proxy that answered and did not recognise this bot's token — a second
        # installation sharing another's proxy reads its token from the other database. Reported
        # as "not reachable" it sent the operator looking for a network fault that was not there.
        upstreams_cache["state"] = "ok" if response.status_code == 200 else "refused" if response.status_code == 403 else "unreachable"
        value = None
        if isinstance(listed, dict):
            value = {str(name): {"configured": bool(row.get("configured")), "kind": str(row.get("kind") or "api_key")} for name, row in listed.items() if isinstance(row, dict)}
        upstreams_cache.update(at=time.monotonic(), value=value)
        return value

    async def keyproxy_store_key(upstream: str, key: str) -> None:
        """Give the key proxy one upstream's key, or with "" make it forget it; raise what to tell the operator.

        Sent to the address the launcher gave this process and nowhere else, like ``/keys``. The
        key travels in the body and is never logged; what comes back says only whether a key is held.
        """
        base = keyproxy_base()
        headers = {"x-daedalus-token": api_token}
        url = f"{base}/keys/{upstream}"
        try:
            if key:
                response = await keyproxy_client().put(url, headers=headers, json={"key": key})
            else:
                response = await keyproxy_client().delete(url, headers=headers)
        except httpx.HTTPError as exc:
            raise HTTPException(502, "the key proxy is not reachable, so the key was not saved") from exc
        # Whatever the outcome, the next read asks again rather than answering from before the change.
        upstreams_cache["at"] = 0.0
        if response.status_code == 200:
            return
        try:
            reason = str(response.json().get("error") or "")
        except ValueError:
            reason = ""
        if response.status_code == 403:
            raise HTTPException(502, "the key proxy refused this installation's token, so the key was not saved")
        if response.status_code == 409:
            raise HTTPException(409, reason or "this key proxy reads its keys from keyproxy.env only")
        if response.status_code in (400, 404):
            raise HTTPException(400, reason or f"the key proxy has no key for {upstream!r}")
        raise HTTPException(502, reason or f"the key proxy answered {response.status_code}")

    adopt_lock = asyncio.Lock()

    async def adopt_stored_proxy_keys() -> None:
        """Move a key kept in the configuration for an endpoint behind the key proxy into the proxy.

        Settings used to store such a key in the configuration, where it signed nothing: the proxy
        drops a caller's credentials and uses its own. Moved once, when the proxy can take it; until
        then it stays where it is, and an endpoint keeps reading as having no key.
        """
        pending = {pid: pc for pid, pc in app.config.providers.items() if pc.api_key and keyproxy_upstream(pc.base_url)}
        if not pending:
            return
        async with adopt_lock:
            moved: list[str] = []
            for pid, pc in pending.items():
                if app.config.providers.get(pid) is not pc:
                    continue
                try:
                    await keyproxy_store_key(keyproxy_upstream(pc.base_url), pc.api_key)
                except HTTPException as exc:
                    logger.warning("the key stored for %s stays in the configuration: %s", pid, exc.detail)
                    continue
                moved.append(pid)
            if not moved:
                return
            raw = app.config.model_dump(mode="json")
            for pid in moved:
                raw["providers"][pid]["api_key"] = ""
            await _apply_config(type(app.config).model_validate(raw))

    @api.get("/api/keyproxy")
    async def get_keyproxy_settings(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Everything the key proxy lets the operator set: keys only as held or not, addresses and headers in full.

        ``reachable`` false is a proxy that could not be asked, which the screen says instead of
        showing an empty list that reads as "nothing to configure". ``keys_hidden`` false is an
        installation where a command the agent runs could read the keys this card saves, which the card
        says where they are typed (:func:`secrets_hidden_from_commands`).
        """
        origin = _keyproxy_origin()
        if not origin:
            return {"reachable": False, "state": "none"}
        hidden = await secrets_hidden_from_commands(app)
        try:
            response = await keyproxy_client().get(origin + "/settings", headers={"x-daedalus-token": api_token})
            data = response.json() if response.status_code == 200 else None
        except (httpx.HTTPError, ValueError):
            return {"reachable": False, "state": "unreachable"}
        if not isinstance(data, dict):
            return {"reachable": False, "state": "refused" if response.status_code == 403 else "unreachable"}
        return {"reachable": True, "state": "ok", **data, "keys_hidden": hidden}

    @api.put("/api/keyproxy/{name}")
    async def put_keyproxy_setting(name: str, body: KeyproxySettingBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Write one value of the key proxy's file; the proxy reads it again on its next call, so nothing restarts."""
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", name):
            # The name goes into the proxy's path; a dot or a slash could reach another of its routes.
            raise HTTPException(400, "a key proxy setting is a variable name")
        origin = _keyproxy_origin()
        if not origin:
            raise HTTPException(409, "this installation has no key proxy to configure")
        try:
            response = await keyproxy_client().put(f"{origin}/settings/{name}", headers={"x-daedalus-token": api_token}, json={"value": body.value})
        except httpx.HTTPError as exc:
            raise HTTPException(502, "the key proxy is not reachable, so nothing was saved") from exc
        # What the proxy holds changed: the next settings read asks again rather than answering from before.
        upstreams_cache["at"] = 0.0
        try:
            data = response.json()
        except ValueError:
            data = {}
        if response.status_code == 200 and isinstance(data, dict):
            return {"reachable": True, "state": "ok", **data, "keys_hidden": await secrets_hidden_from_commands(app)}
        reason = str(data.get("error") or "") if isinstance(data, dict) else ""
        if response.status_code == 403:
            raise HTTPException(502, "the key proxy refused this installation's token, so nothing was saved")
        if response.status_code in (400, 404, 409):
            raise HTTPException(response.status_code, reason or f"the key proxy refused {name}")
        raise HTTPException(502, reason or f"the key proxy answered {response.status_code}")

    @api.get("/api/keyproxy/clients")
    async def get_keyproxy_clients(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """The CLIs the key proxy imitates: the version each presents, the newest release, and what an update keeps."""
        return await keyproxy_clients.describe(app)

    @api.post("/api/keyproxy/clients/check")
    async def check_keyproxy_clients(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Have the key proxy ask the registries now rather than at its next six-hourly check."""
        try:
            return await keyproxy_clients.check_now(app)
        except keyproxy_clients.ProxyUnavailable as exc:
            raise HTTPException(exc.status, str(exc)) from None

    @api.post("/api/keyproxy/clients/{name}/update")
    async def update_keyproxy_client(name: str, body: KeyproxyClientUpdateBody | None = None, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Move one imitated client to the newest release; the proxy uses it from its next request."""
        if not re.fullmatch(r"[a-z][a-z0-9_]*", name):
            raise HTTPException(400, "a client is named in lower-case letters")
        try:
            return await keyproxy_clients.update(app, name, body.version if body is not None else "")
        except keyproxy_clients.ProxyUnavailable as exc:
            raise HTTPException(exc.status, str(exc)) from None

    @api.post("/api/keyproxy/clients/{name}/revert")
    async def revert_keyproxy_client(name: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Put back the profile from before the client's last update."""
        if not re.fullmatch(r"[a-z][a-z0-9_]*", name):
            raise HTTPException(400, "a client is named in lower-case letters")
        try:
            return await keyproxy_clients.revert(app, name)
        except keyproxy_clients.ProxyUnavailable as exc:
            raise HTTPException(exc.status, str(exc)) from None

    async def keyproxy_upstreams() -> list[str] | None:
        """The upstream names the proxy holds a credential for; None when it cannot be asked."""
        keys = await keyproxy_keys()
        return None if keys is None else sorted(name for name, row in keys.items() if row["configured"])

    def _provider_view(pid: str, pc: ProviderConfig, usable: set[str], keys: dict[str, dict[str, Any]] | None) -> dict[str, Any]:
        """One endpoint as the app shows it: its address, and whether a credential for it really exists.

        ``key_held`` is ``None`` only when nothing could answer the question — an endpoint reached
        through the key proxy while the proxy is unreachable. Everything else is a fact: the proxy
        said so, or the endpoint is reached directly and the configuration is the whole truth about
        it. ``key_kind`` says what a missing credential would be, which decides what the app tells
        the operator to do about it.

        An endpoint that may be the key proxy at an address this process was never given is the
        third case: it is not asked — the token goes to one address only — and it is not guessed
        about either, so it reads as unknown rather than as ready.
        """
        via_proxy = is_keyproxy_url(pc.base_url)
        if via_proxy:
            row = (keys or {}).get(keyproxy_upstream(pc.base_url))
            key_held = None if keys is None else bool(row and row["configured"])
            key_kind = str(row["kind"]) if row else "api_key"
        elif keyproxy_unresolved(pc.base_url):
            key_held = None
            key_kind = "api_key"
        else:
            # Reached directly: the registry builds an adapter only for an endpoint that can
            # authenticate, so being in `usable` is the answer, and an endpoint that needs no key
            # (a self-hosted one) is ready without holding anything.
            key_held = pid in usable
            key_kind = "api_key" if (pc.api_key or pc.kind in ("deepseek", "openrouter", "opencode")) else "endpoint"
        return {
            "id": pid,
            "kind": pc.kind,
            "name": pc.name,
            "base_url": pc.base_url,
            "billing": pc.billing,
            "via_proxy": via_proxy,
            "key_held": key_held,
            "key_kind": key_kind,
            "ready": pid in usable and key_held is not False,
        }

    @api.get("/api/onboarding")
    async def onboarding(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """What this installation still needs before it can run anything.

        A fresh install has provider endpoints but no model — a provider is an address, not a
        choice of model — so the app opens Add a model instead of a chat that cannot answer.
        """
        await adopt_stored_proxy_keys()
        usable = set(manager.providers.available())
        keys = await keyproxy_keys()
        providers = [_provider_view(pid, pc, usable, keys) for pid, pc in app.config.providers.items()]
        needs = [n for n, missing in (("provider_key", not any(p["ready"] for p in providers)), ("model", not app.config.has_model)) if missing]
        default = app.config.default_preset()
        return {
            "has_model": app.config.has_model,
            # A conversation that runs in a terminal brings its own model: an installation that has one of
            # those has something to show without any of its own.
            "mirrored": (mirrors := app.extensions.get("mirrors")) is not None and mirrors.any(),
            "presets": len(app.config.presets),
            "default_preset": default[0] if default else "",
            "providers": providers,
            # Where a provider the app adds on its own (OpenCode Go or Zen) is reached: the key proxy's
            # route when this installation has one, "" when providers are reached at the vendor directly.
            "keyproxy_base": _keyproxy_origin(),
            "needs": needs,
            "message": "" if app.config.has_model else NO_MODEL_MESSAGE,
        }

    @api.get("/api/settings")
    async def get_settings(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        view = await _settings_view()
        keyed = await keyproxy_upstreams()
        for entry in view["search_backends"]:
            entry["available"] = True if not entry["needs_key"] else (None if keyed is None else entry["id"] in keyed)
            if entry["needs_key"] and keyed is None:
                # Why it is unknown, so the screen can say "refused" rather than "not reachable".
                entry["proxy"] = upstreams_cache["state"]
        return view

    @api.post("/api/models/check")
    async def check_models(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """One tiny request to every preset, sent only when the operator presses Check models: each probe
        is spent from someone's plan, so nothing here runs on a timer. Answers with each result and the
        marks as Settings draws them."""
        health = manager.model_health

        async def call(preset_id: str) -> str:
            return await manager.small_model(model_health.CHECK_PROMPT, preset_id, purpose=model_health.CHECK_PURPOSE, max_tokens=16, exact=True)

        result = await health.check(app.config, call)
        return {**result, "health": await health.view(app.config)}

    @api.get("/api/navigation")
    async def get_navigation(_: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """The sidebar's layout alone. The shell reads it on every load, and the whole settings
        view asks the key proxy about every provider on the way, which a menu has no need to wait for."""
        return app.config.navigation.model_dump(mode="json")

    pet_calls: dict[str, Any] = {"day": "", "count": 0, "last": 0.0}

    @api.post("/api/pet/react")
    async def pet_reaction(body: PetReactionBody, _: dict[str, Any] = Depends(auth)) -> dict[str, str]:
        """A rare, tiny model call; the browser sends an event label, never conversation text."""
        today = datetime.now(UTC).date().isoformat()
        if pet_calls["day"] != today:
            pet_calls.update(day=today, count=0, last=0.0)
        if pet_calls["count"] >= 24 or time.monotonic() - pet_calls["last"] < 30:
            raise HTTPException(429, "companion reaction limit reached")
        preset = app.config.presets.get(body.preset)
        if preset is None:
            raise HTTPException(404, "unknown model preset")
        try:
            provider = manager.providers.get(preset.provider)
        except KeyError as exc:
            raise HTTPException(503, "model provider is unavailable") from exc
        pet_calls["count"] += 1
        pet_calls["last"] = time.monotonic()
        prompt = (
            "You are Daedalus, a tiny warm companion inside an app. The line must be a string "
            f"containing one cozy, useful sentence in {'Russian' if body.lang == 'ru' else 'English'}, never a number. "
            "Avoid claims about actions you did not see or the time of day. "
            "Return only JSON: {line, emotion, action, prop}. Keep line under 100 characters. "
            f"emotion: {', '.join(sorted(PET_EMOTIONS))}. action: {', '.join(sorted(PET_ACTIONS))}. "
            f"prop: empty string or {', '.join(sorted(PET_PROPS))}. "
            f"Event label: {body.event}."
        )
        request = LLMRequest(
            model=preset.model,
            messages=[Message(role=MessageRole.user, content_blocks=[TextBlock(text=prompt)])],
            max_tokens=110,
            temperature=0.5,
            extra={"enable_thinking": False},
            observability=LLMObservabilityContext(tenant_id="operator", session_id="pet", call_purpose="pet_reaction", call_category="session"),
        )
        try:
            with manager.providers.hold([provider]):
                response = await asyncio.wait_for(provider.complete_text(request), timeout=15)
            raw = "".join(block.text for block in response.message.content_blocks if isinstance(block, TextBlock))
            return normalize_reaction(raw)
        except (TimeoutError, ValueError) as exc:
            raise HTTPException(502, "companion reaction failed") from exc

    def _settings_candidate(body: SettingsBody) -> dict[str, Any]:
        current = app.config.model_dump(mode="json")
        dumped = body.model_dump(exclude_none=True)
        dumped.pop("base_revision", None)
        model_patch = dumped.pop("model", None)
        if isinstance(model_patch, dict):
            resolve_model_patch(current, model_patch)
        if isinstance(dumped.get("mcp"), dict):
            restore_masked_mcp(current, dumped["mcp"])
        restore_masked_secrets(current, dumped)
        if isinstance(dumped.get("webhooks"), dict):
            current["webhooks"] = dumped.pop("webhooks")
        if isinstance(dumped.get("navigation"), dict):
            # One level only: merged deeper, an icon override sent away came back from the old copy.
            current["navigation"] = {**current.get("navigation", {}), **dumped.pop("navigation")}
        for section, value in dumped.items():
            if isinstance(value, dict):
                current[section] = _deep_merge(current.get(section, {}), value)
            else:
                current[section] = value
        return current

    @api.post("/api/settings/validate")
    async def validate_settings(body: SettingsValidationBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        report, _candidate = validate_candidate(app.config, _settings_candidate(body.candidate), base_revision=body.base_revision)
        return report.model_dump(mode="json")

    @api.post("/api/settings/search-check")
    async def search_check(body: SearchCheckBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Run one query through a search backend and report what came back; the Mini App's "check" button."""
        if body.backend and body.backend not in websearch.BACKENDS:
            raise HTTPException(400, f"unknown backend {body.backend!r}")
        query = websearch.SearchQuery(text=body.query.strip() or "searxng json api", limit=5)
        outcome = await websearch.search(query, app.config.tools.web, chain=[body.backend] if body.backend else None)
        return {
            "backend": outcome.backend,
            "count": len(outcome.hits),
            "attempts": [{"backend": a.backend, "hits": a.hits, "error": a.error, "ms": a.ms} for a in outcome.attempts],
            "hits": [{"title": h.title, "url": h.url, "source": h.source, "published": h.published} for h in outcome.hits],
        }

    @api.put("/api/settings")
    async def put_settings(body: SettingsBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        if body.base_revision is None:
            raise HTTPException(409, "settings revision is required; reload and try again")
        report, new_config = validate_candidate(app.config, _settings_candidate(body), base_revision=body.base_revision)
        if report.stale:
            raise HTTPException(409, {"message": "settings changed in another window", "current_revision": report.base_revision})
        if not report.valid or new_config is None:
            problems = [problem.model_dump(mode="json") for problem in report.problems]
            if report.problems and all(problem.path in UNKNOWN_REFERENCE_PATHS for problem in report.problems):
                # A well-formed id that names nothing: 422 with the message as the detail, so the app shows it as it is.
                raise HTTPException(422, "; ".join(problem.message for problem in report.problems))
            raise HTTPException(400, {"problems": problems})
        switching_to_topics = app.front is not None and app.front.private_mode() and new_config.telegram.session_mode() == "topics"
        try:
            await app.save_config(new_config, expected_revision=body.base_revision)
        except ConfigConflict as exc:
            raise HTTPException(409, {"message": str(exc), "current_revision": exc.current_revision}) from exc
        await manager.providers.close_retired()
        if app.front is not None:
            app.front.config = new_config
            if switching_to_topics:
                # Sessions opened in the private chat have no topic; without one they would all
                # speak in General at once, with nothing saying which is which.
                await app.front.adopt_sessions_into_topics()
        return await _settings_view()

    # -- provider endpoints ----------------------------------------------------------------

    async def _apply_config(new_config: RuntimeConfig) -> None:
        await app.save_config(new_config)
        await manager.providers.close_retired()
        if app.front is not None:
            app.front.config = new_config

    async def _save_provider_config(new_config: RuntimeConfig) -> dict[str, Any]:
        await _apply_config(new_config)
        return await _settings_view()

    def _reference_check(config: RuntimeConfig, provider_id: str) -> str | None:
        users = [pid for pid, preset in config.presets.items() if preset.provider == provider_id]
        if users:
            return f"model preset(s) {', '.join(users)} use it"
        return None

    @api.put("/api/providers/{provider_id}")
    async def put_provider(provider_id: str, body: ProviderPatch, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        patch = body.model_dump(exclude_unset=True)
        if not patch:
            return await _settings_view()
        raw = app.config.model_dump(mode="json")
        apply_provider_patch(raw.setdefault("providers", {}), provider_id, patch)
        try:
            new_config = type(app.config).model_validate(raw)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(400, str(exc)) from exc
        target = new_config.providers[provider_id]
        if not target.base_url:
            raise HTTPException(400, "base_url is required for a provider endpoint")
        upstream = keyproxy_upstream(target.base_url)
        if upstream and (target.api_key or "api_key" in patch):
            # An endpoint behind the key proxy is signed by the proxy alone, so its key goes there
            # and the configuration keeps none; kept here, it was reported as stored and used by nothing.
            await keyproxy_store_key(upstream, target.api_key)
            raw["providers"][provider_id]["api_key"] = ""
            new_config = type(app.config).model_validate(raw)
        return await _save_provider_config(new_config)

    @api.delete("/api/providers/{provider_id}")
    async def delete_provider(provider_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        if provider_id not in app.config.providers:
            raise HTTPException(404, "no such provider")
        reason = _reference_check(app.config, provider_id)
        if reason:
            raise HTTPException(400, f"cannot delete {provider_id!r}: {reason}. Point the model settings elsewhere first.")
        raw = app.config.model_dump(mode="json")
        del raw["providers"][provider_id]
        new_config = type(app.config).model_validate(raw)
        return await _save_provider_config(new_config)

    @api.get("/api/providers/free-catalog")
    async def get_free_catalog(refresh: bool = False, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Offer public free listings with their real provider IDs and verification state."""
        return await free_catalog.get(force=refresh)

    @api.post("/api/providers/free-catalog/probe")
    async def probe_free_model(body: FreeProbeBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        catalog = await free_catalog.get()
        source = next((p for p in catalog["providers"] if p["id"] == body.provider), None)
        if source is None or not source["fresh"]:
            raise HTTPException(503, "free model listing is unavailable or stale")
        model = next((m for m in source["models"] if m["id"] == body.model), None) if source else None
        if model is None or model["mechanism"] != "zero_price":
            raise HTTPException(400, "model has no verified zero-price listing")
        configured = app.config.providers.get(body.provider)
        if body.provider != "kilo" and (configured is None or not configured.base_url):
            raise HTTPException(400, "connect the provider before testing its model")
        base_url = configured.base_url if configured else source["base_url"]
        if not approved_endpoint(body.provider, base_url, source["base_url"]):
            raise HTTPException(400, "provider endpoint differs from the verified free catalog")
        api_key = configured.api_key if configured else ""
        if body.provider == "openrouter" and configured and not api_key:
            api_key = settings.openrouter_api_key
        passed = await probe_agent_cycle(base_url, body.model, api_key, route=app.config.openrouter_route(body.provider, body.model))
        if passed:
            free_catalog.mark_probed(body.provider, body.model)
        return {"agent_ready": passed}

    @api.post("/api/providers/{provider_id}/test")
    async def test_provider(provider_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Whether a configured endpoint answers: ``{"ok", "latency_ms", "status", "detail", "models"?}``.

        Reads the endpoint's model list through the adapter real requests use, within a few seconds. A
        failure of any kind, an endpoint that is down or refuses the key included, is the answer with
        ``ok`` false and a sentence, not an error; only an id that names nothing is a 404."""
        if provider_id not in app.config.providers:
            raise HTTPException(404, "no such provider")
        try:
            provider = manager.providers.get(provider_id)
        except KeyError:
            return {"ok": False, "latency_ms": None, "status": None, "detail": "the endpoint has no address, or is a hosted vendor with no key set; fill them in first"}
        problem = ""
        if is_keyproxy_url(provider.endpoint.base_url):
            # The proxy knows whether anything behind it can sign the request; asking it first gives the
            # sentence that names what is missing, where the request would only come back as a 401.
            keys = await keyproxy_keys()
            row = (keys or {}).get(keyproxy_upstream(provider.endpoint.base_url))
            if keys is not None and not (row and row["configured"]):
                problem = no_credential(str(row["kind"]) if row else "api_key", provider_id)
        return await connection_probe.probe(provider, redact=manager.redactor.redact, problem=problem)

    @api.post("/api/providers/lookup-models")
    async def lookup_provider_models(body: ModelsLookupBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """List the models served at an OpenAI-compatible endpoint (``{base}/models``).

        Probes from the bot (a Mini App in a browser or Telegram cannot reach LAN
        addresses), with an optional bearer key. ``base_url`` in the reply is the exact
        root the list was found at (``/v1`` appended when the caller omitted it), ``models``
        the ids, and ``entries`` the ids with the context window, modalities, reasoning
        support and prices the endpoint reported — what Add a model fills the form from.
        """
        base_url, api_key = body.base_url, body.api_key
        if body.provider:
            provider_config = app.config.providers.get(body.provider)
            if provider_config is None:
                raise HTTPException(404, f"no such provider {body.provider!r}")
            base_url = provider_config.base_url or (settings.vllm_base_url if provider_config.kind == "vllm" else "")
            api_key = provider_config.api_key or {
                "deepseek": settings.deepseek_api_key,
                "openrouter": settings.openrouter_api_key,
                "vllm": settings.vllm_api_key,
            }.get(provider_config.kind, "") or None
        if not base_url:
            raise HTTPException(400, "base_url is required (or a provider with one configured)")
        if body.provider and is_keyproxy_url(base_url):
            # Asking an endpoint for its models before asking whether anything can authenticate to
            # it produces three HTTP errors and a wall of URLs, and none of them says "no key".
            keys = await keyproxy_keys()
            row = (keys or {}).get(keyproxy_upstream(base_url))
            if keys is not None and not (row and row["configured"]):
                raise HTTPException(400, no_credential(str(row["kind"]) if row else "api_key", body.provider))
        if body.provider and provider_config.kind == "llamacpp":
            discovered = await discover_llamacpp(base_url, api_key)
            if not discovered.reachable or not discovered.model_id:
                raise HTTPException(502, discovered.reason or "llama.cpp did not identify a model")
            entry: dict[str, Any] = {"id": discovered.model_id}
            if discovered.context_window is not None:
                entry["context_length"] = discovered.context_window
                entry["context_source"] = "provider"
            if discovered.images is not None:
                entry["images"] = discovered.images
                entry["input_modalities"] = ["text", "image"] if discovered.images else ["text"]
            return {
                "base_url": discovered.base_url,
                "models": [discovered.model_id],
                "entries": [entry],
                "discovery": discovered.as_dict(),
            }
        try:
            found = await lookup_openai_models(base_url, api_key)
        except ValueError as exc:
            message = str(exc)
            status = 400 if message.startswith("base_url") else 502
            raise HTTPException(status, message) from exc
        if is_keyproxy_url(base_url) and keyproxy_upstream(base_url) == "codex":
            manager = app.extensions.get("harness")
            store = getattr(manager, "store", None)
            if store is not None:
                rows = await store.catalog_rows()
                extend_model_list(found, [model for row in rows if row.harness == "codex" for model in row.models])
        return with_known_windows(found, dict(getattr(getattr(app.manager, "providers", None), "catalog_windows", None) or {}))

    # -- model presets -------------------------------------------------------------------

    @api.get("/api/providers/{provider_id}/model-providers")
    async def model_providers(provider_id: str, model: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """The providers OpenRouter offers ``model`` through. ``rows`` empty and ``unavailable`` true when the
        listing cannot be had, an answer and not an error: the add-a-model flow then goes on without the step."""
        nothing = {"model": model, "images": False, "rows": [], "unavailable": True}
        endpoint = _openrouter_endpoint(provider_id)
        if endpoint is None:
            return nothing
        listing = await openrouter_routes.fetch_listing(endpoint.base_url, endpoint.api_key, model, zero_retention=True)
        return {**listing, "unavailable": False} if listing else nothing

    def _openrouter_endpoint(provider_id: str) -> Any | None:
        """The live endpoint of an OpenRouter client, or ``None`` for any other, or one with no way in."""
        config = app.config.providers.get(provider_id)
        if config is None or config.kind != "openrouter" or manager is None:
            return None
        try:
            return manager.providers.get(provider_id).endpoint
        except KeyError:
            return None

    async def _catalogue_price(provider_id: str, model: str) -> dict[str, float] | None:
        """What the model listing says a model costs: its price under OpenRouter's own routing."""
        endpoint = _openrouter_endpoint(provider_id)
        if endpoint is None:
            return None
        try:
            found = await lookup_openai_models(endpoint.base_url, endpoint.api_key)
        except ValueError:
            return None
        return next((entry.get("pricing") for entry in found["entries"] if entry["id"] == model), None)

    async def _openrouter_facts(provider_id: str, model: str, chosen: list[str] | None) -> tuple[dict[str, Any] | None, dict[str, float] | None]:
        """What a change of a model's providers has to be priced from: the listing, or to go back, the catalogue.

        Read before the configuration is, and not inside the save: this waits on the network, and a save
        built on a copy taken before the wait would undo whatever the operator saved during it.
        """
        if chosen:
            endpoint = _openrouter_endpoint(provider_id)
            return (await openrouter_routes.fetch_listing(endpoint.base_url, endpoint.api_key, model) if endpoint else None), None
        if chosen is not None and app.config.openrouter_route(provider_id, model):
            return None, await _catalogue_price(provider_id, model)
        return None, None

    def _choose_openrouter_providers(raw: dict[str, Any], entry: dict[str, Any], chosen: list[str], listing: dict[str, Any] | None, catalogue: dict[str, float] | None) -> None:
        """Write a model's providers and the price they make, into ``raw`` and for every preset of the pair.

        The price is the listing's and not the app's: the request to save is the one moment it can be
        checked against what OpenRouter says today. ``chosen`` empty hands routing back and the price with it.
        """
        provider_id, model = str(entry["provider"]), str(entry["model"])
        chosen = list(dict.fromkeys(slug.strip() for slug in chosen if slug.strip()))
        if raw["providers"][provider_id].get("kind") != "openrouter":
            if chosen:
                raise HTTPException(400, f"{provider_id!r} is not an OpenRouter client, and only OpenRouter routes between providers")
            return
        pricing = raw["providers"][provider_id].setdefault("pricing", {})
        if chosen:
            if not listing or not listing["rows"]:
                raise HTTPException(502, "OpenRouter's list of providers for this model could not be read, so nothing was changed")
            missing = openrouter_routes.gone(listing["rows"], chosen)
            if missing:
                raise HTTPException(400, f"not among this model's providers: {', '.join(missing)}")
            pricing[model] = openrouter_routes.priced_entry(pricing.get(model), openrouter_routes.bill_for(listing["rows"], chosen))
            lowest = openrouter_routes.lowest_output(listing["rows"], chosen)
            if lowest is not None:
                entry["max_output_tokens"] = max(1_024, min(int(entry["max_output_tokens"]), lowest))
        elif catalogue:
            pricing[model] = openrouter_routes.priced_entry(pricing.get(model), dict(catalogue))
        for preset in raw["presets"].values():
            if (preset.get("provider"), preset.get("model")) == (provider_id, model):
                preset["openrouter_providers"] = list(chosen)
                preset["openrouter_providers_gone"] = []

    @api.put("/api/presets/{preset_id}")
    async def put_preset(preset_id: str, body: PresetPatch, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Create or edit a named model: client, model id, label, thinking, effort, images, window, output cap."""
        if not PRESET_ID_RE.fullmatch(preset_id):
            raise HTTPException(400, "preset id: letters, digits, . _ - (max 64)")
        known = app.config.presets.get(preset_id)
        listing, catalogue = await _openrouter_facts(
            (body.provider or (known.provider if known else "")).strip(), (body.model or (known.model if known else "")).strip(), body.openrouter_providers)
        raw = app.config.model_dump(mode="json")
        existing = raw.setdefault("presets", {}).get(preset_id)
        entry = dict(existing or ModelPresetConfig().model_dump(mode="json"))
        sent = body.model_dump(exclude_unset=True)
        if existing is None and sent.get("images") is None and known_image_input(str(sent.get("model") or "")):
            # A new model whose caller did not say: the family decides, not a default of "no".
            entry["images"] = True
        source = sent.pop("context_window_source", None)
        chosen = sent.pop("openrouter_providers", None)
        account = sent.pop("account", None)
        before = list(entry.get("openrouter_providers") or [])
        was = (entry.get("provider"), entry.get("model"))
        for key, value in sent.items():
            if value is not None or key == "on_demand_tool_groups":
                entry[key] = value.strip() if isinstance(value, str) else value
        if source == "auto":
            entry["context_window_source"] = "default"
        elif source == "manual" or sent.get("context_window") is not None:
            entry["context_window_source"] = "manual"
        # An automatic window is found again whenever it may have changed: a new preset, a different
        # model or endpoint, or the operator handing it back.
        find_window = entry.get("context_window_source") != "manual" and (existing is None or source == "auto" or was != (entry["provider"], entry["model"]))
        if entry["provider"] not in raw.get("providers", {}):
            raise HTTPException(400, f"provider {entry['provider']!r} is not a configured client")
        if not entry["model"]:
            raise HTTPException(400, "a preset needs a model id")
        pair = (entry["provider"], entry["model"])
        if chosen is None and pair != was:
            # A slug belongs to one model on one endpoint: anywhere else it names nothing, or another price.
            # What this pair already runs on holds for the newcomer too, since a call cannot tell them apart.
            sibling = next((p for p in raw["presets"].values() if (p.get("provider"), p.get("model")) == pair and p.get("openrouter_providers")), {})
            entry["openrouter_providers"] = list(sibling.get("openrouter_providers") or [])
            entry["openrouter_providers_gone"] = list(sibling.get("openrouter_providers_gone") or [])
        if account is None and pair != was:
            # The account is the pair's, like the route: a call cannot tell two presets of one model apart.
            entry["account"] = next((str(p.get("account")) for p in raw["presets"].values() if (p.get("provider"), p.get("model")) == pair and p.get("account")), "")
        raw["presets"][preset_id] = entry
        if account is not None:
            for preset in raw["presets"].values():
                if (preset.get("provider"), preset.get("model")) == pair:
                    preset["account"] = account.strip()
        if chosen is not None:
            _choose_openrouter_providers(raw, entry, chosen, listing, catalogue)
            find_window = find_window or (entry["openrouter_providers"] != before and entry.get("context_window_source") != "manual")
        model = raw.setdefault("model", {})
        if str(model.get("preset") or "") not in raw["presets"]:
            # The first model added is the one that runs: an install is not finished until one is.
            model["preset"] = preset_id
        vision = raw.setdefault("vision", {})
        if entry.get("images") and str(vision.get("preset") or "") not in raw["presets"]:
            vision["preset"] = preset_id
        try:
            new_config = type(app.config).model_validate(raw)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(400, str(exc)) from exc
        view = await _save_provider_config(new_config)
        if chosen is not None:
            await guest_door.routes_changed(app)
        windows = getattr(app, "extensions", {}).get("context_windows")
        if find_window and windows is not None:
            try:
                # Bounded: the save is done; a provider slow to answer is left to the background sweep.
                await asyncio.wait_for(windows.resolve_preset(preset_id, refresh=True), CONTEXT_WINDOW_WAIT_SECONDS)
            except (TimeoutError, KeyError):
                pass
            view = await _settings_view()
        return view

    async def _save_price(preset_id: str, entry: dict[str, Any] | None) -> dict[str, Any]:
        """Write or remove the operator's price for the preset's model; it holds for the next call, no restart.

        The price lives with the endpoint, keyed by the model, because that is what a call is priced by: two
        presets of one model on one endpoint are one price. Removed, the model is priced as it was before it
        was typed (the providers chosen on OpenRouter take a sweep to write theirs back).
        """
        preset = app.config.presets.get(preset_id)
        if preset is None:
            raise HTTPException(404, "no such model preset")
        raw = app.config.model_dump(mode="json")
        provider = raw.get("providers", {}).get(preset.provider)
        if provider is None:
            raise HTTPException(400, f"provider {preset.provider!r} is not a configured client")
        pricing = provider.setdefault("pricing", {})
        if entry is None:
            if not (pricing.get(preset.model) or {}).get("manual"):
                return await _settings_view()
            del pricing[preset.model]
        else:
            pricing[preset.model] = entry
        try:
            new_config = type(app.config).model_validate(raw)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(400, str(exc)) from exc
        view = await _save_provider_config(new_config)
        # The door prices the links of a routed model from this table on every turn.
        await guest_door.routes_changed(app)
        return view

    @api.put("/api/presets/{preset_id}/price")
    async def put_preset_price(preset_id: str, body: PresetPriceBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        entry: dict[str, Any] = {"manual": True, "billing": body.billing, "input": body.input, "output": body.output}
        if body.cache_hit is not None:
            entry["cache_hit"] = body.cache_hit
        return await _save_price(preset_id, entry)

    @api.delete("/api/presets/{preset_id}/price")
    async def reset_preset_price(preset_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        return await _save_price(preset_id, None)

    @api.post("/api/presets/{preset_id}/context-window")
    async def refresh_context_window(preset_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """Ask the sources again for one preset's window; writes it when the preset's window is automatic.

        Answers ``{"window", "source", "sources"}``, ``sources`` being what each one said
        (``provider``, ``catalog``, ``table``, ``error``; null where it knows nothing).
        """
        windows = getattr(app, "extensions", {}).get("context_windows")
        if windows is None:
            raise HTTPException(503, "context-window resolution is not running")
        try:
            return await windows.resolve_preset(preset_id, refresh=True)
        except KeyError as exc:
            raise HTTPException(404, "no such preset") from exc

    @api.delete("/api/presets/{preset_id}")
    async def delete_preset(preset_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        if preset_id not in app.config.presets:
            raise HTTPException(404, "no such preset")
        last = len(app.config.presets) == 1
        if app.config.model.preset == preset_id and not last:
            raise HTTPException(400, "this preset is the global default; pick another default first")
        if app.config.vision.preset == preset_id and not last:
            raise HTTPException(400, "this preset is the ImageView model; pick another in Settings → Models for tasks first")
        raw = app.config.model_dump(mode="json")
        del raw["presets"][preset_id]
        raw["model"]["chain"] = [c for c in raw["model"].get("chain", []) if c != preset_id]
        # Removing the last model is allowed: an installation with none is a state the app knows —
        # it asks for one — and refusing would leave a wrong entry no one can take out.
        for section in ("model", "vision", "companion", "orchestrator", "dispatcher"):
            if raw[section].get("preset") == preset_id:
                raw[section]["preset"] = ""
        if raw["companion"].get("background_preset") == preset_id:
            raw["companion"]["background_preset"] = ""
        return await _save_provider_config(type(app.config).model_validate(raw))

    # The side panel's door goes last: it looks up the operator's handlers it forwards to.
    api_panel.register(api, app, new_body=NewSessionBody)
    # Inside the doors below, which check who is asking before it decides where the request goes.
    api_mirror.register(api, app, auth)
    api_remote.register(api, app, auth)
    # A live link's door: outermost, so a visitor's request is checked before any guard of the operator's.
    api_session_share.register(api, app, auth)

    # -- static mini app ------------------------------------------------------------

    dist = settings.bot_repo_dir / "miniapp" / "dist"
    if dist.is_dir():
        api.mount("/app", SpaFiles(directory=str(dist), html=True), name="miniapp")

        @api.get("/")
        async def root() -> RedirectResponse:
            return RedirectResponse("/app/")
    else:

        @api.get("/")
        async def root_missing() -> JSONResponse:
            return JSONResponse({"detail": "Mini App is not built; run `npm run build` in miniapp/"}, status_code=503)

    return api


class _AppServer(uvicorn.Server):
    """uvicorn, with the stop signal it takes for itself handed on to the application as well.

    While it serves, uvicorn replaces the SIGINT, SIGTERM and (on Windows) SIGBREAK handlers with its
    own and gives the signal back only once it has finished serving. On Linux the application heard
    the signal anyway, through the event loop's wakeup descriptor. On Windows its handler is a plain
    ``signal.signal`` one, which uvicorn's replaced: the launcher's CTRL_BREAK reached uvicorn alone,
    uvicorn waited for the open event streams to end — the app keeps one open for as long as it is
    looked at — and the bot was killed 25 seconds later, which its next start counted as a crash.
    """

    def __init__(self, config: uvicorn.Config, on_exit: Callable[[], None]) -> None:
        super().__init__(config)
        self._on_exit = on_exit

    def handle_exit(self, sig: int, frame: Any) -> None:
        super().handle_exit(sig, frame)
        self._on_exit()


def _cookie_is_secure(scope: Any, headers: Any, door: str) -> bool:
    """Whether a cookie set at the door may ask for https: true of a tunnel, and of a door with an https
    name, except on the home network's door, which is plain http whatever else the installation has."""
    if scope.get(api_services_door.LAN_KEY):
        return False
    return came_through(headers) or door.lower().startswith("https://")


def server_config(api: Any, *, trusted_proxies: str = "", **options: Any) -> uvicorn.Config:
    """The API server's settings, which a test that serves the API takes too.

    uvicorn's own 20 s WebSocket pings stay on: they are what notices a phone that dropped off the
    network while a terminal was open. The size cap is the largest message any socket takes; each
    socket is held to its own by ``SocketLimits``.

    The proxy settings are spelled out because uvicorn's defaults are a decision nobody here made: it
    believes ``X-Forwarded-For`` from loopback, so a tunnel's local client would let any visitor name
    their own address to the failed-attempt limits, while a proxy reached through Docker's gateway was
    not believed at all. ``forwarded_allow_ips`` is passed even when off, or uvicorn reads it from
    the environment.
    """
    trusted = trusted_proxies.strip()
    return uvicorn.Config(api, log_level="warning", access_log=False, ws_max_size=SERVER_MAX_BYTES, proxy_headers=bool(trusted), forwarded_allow_ips=trusted, **options)


async def install(app: Application) -> list[asyncio.Task[None]]:
    token = await app.db.kv_get("api_token")
    if not token:
        token = secrets.token_urlsafe(24)
        await app.db.kv_set("api_token", token)
    api = build_app(app, token)
    # Natively every peer is loopback, a tunnel's visitors among them, so no peer may name anyone.
    trusted = "" if app.settings.native else app.settings.api_trusted_proxies
    config = server_config(api, trusted_proxies=trusted, host=app.settings.api_host, port=app.settings.api_port)
    loop = asyncio.get_running_loop()
    server = _AppServer(config, lambda: loop.call_soon_threadsafe(app.stopping.set))
    app.extensions["api_token"] = token
    app.extensions["api_server"] = server
    base = app.settings.miniapp_public_url or f"http://127.0.0.1:{app.settings.api_port}"
    # An installation with no other way in gets one at start: a link in a file only the operator can
    # read (never in the log, which is copied around and which the agent's own tools can read).
    # A bot is a way in already; a fresh link is one `daedalus-server auth pair` away.
    if not app.settings.telegram_bot_token:
        await pairing.announce(app.db, app.settings.state_dir, base)
        logger.warning("pairing link written to %s (opens once; `daedalus-server auth pair` makes another)", app.settings.state_dir / pairing.URL_FILE)
    else:
        # A link a previous start left behind is at best expired and at worst a way in nobody asked for.
        (app.settings.state_dir / pairing.URL_FILE).unlink(missing_ok=True)
    if app.front is not None:

        async def cmd_app(message, command) -> None:  # type: ignore[no-untyped-def]
            await message.answer(f"Mini App: {base}/app/\nAPI token (for scripts): {token}")

        app.front.command_hooks["app"] = cmd_app

        async def cmd_doctor(message, command) -> None:  # type: ignore[no-untyped-def]
            fix = (command.args or "").strip().lower() == "fix"
            ctx = DoctorContext(settings=app.settings, config=app.config, db=app.db, manager=app.manager, front=app.front, extensions=dict(app.extensions), extension_failures=dict(app.extension_failures), guard=app.guard, fix=fix)
            checks = await run_checks(ctx)
            outbox = TelegramOutbox(app.front.bot, message.chat.id, message.message_thread_id if message.is_topic_message else None)  # type: ignore[union-attr]
            for chunk in split_message(redact.redact(render_text(checks))):
                await outbox.send_text(chunk, markdown=False)

        app.front.command_hooks["doctor"] = cmd_doctor
    tasks = [asyncio.create_task(server.serve(), name="api-server")]
    # lifespan off: the API server runs the app's start and stop, and they run once.
    door = api_services_door.open_door(app.settings, server_config(api_services_door.ServicesDoor(api), trusted_proxies=trusted, lifespan="off"))
    if door is not None:
        tasks.append(door[1])
    remote = app.extensions.get(api_remote_access.EXTENSION_KEY)
    if remote is not None:
        # No proxy is believed here either: the app front writes the visitor's address, and the door reads it itself.
        opened = api_remote_access.open_remote_door(app.settings, server_config(api_remote_access.RemoteDoor(api, lambda: remote.store), lifespan="off"))
        if opened is not None:
            tasks.append(opened[1])
        if app.settings.native:
            remote.lan = api_remote_access.LanDoor(app.settings, lambda door, **tls: server_config(door, lifespan="off", **tls), api, lambda: remote.store)
            try:
                await remote.lan.sync()
            except Exception:  # noqa: BLE001 — the app starts without the home network's door, and the settings say why
                logger.exception("the remote door on the home network did not open")
    return tasks


__all__ = ["build_app", "install", "message_view", "validate_init_data"]
