"""Host tools.

Every module in this package that defines ``TOOLS`` (a list of ``Tool`` classes or
instances) is picked up by :func:`discover_tools`. Adding a tool is adding a file, and every tool
carries a ``search_hint`` (see :func:`search_hint`).
"""

from __future__ import annotations

import asyncio
import importlib
import inspect
import pkgutil
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any, Literal

from protocore.contracts.tools import Tool, ToolContext
from protocore.contracts.types import ToolResult

from daedalus.host import call_scope
from daedalus.security import redact

_ARG_ERROR = re.compile(r"unexpected keyword argument '(?P<extra>\w+)'|missing \d+ required (?:positional|keyword-only) arguments?: (?P<missing>.+)$")


def _explained(exc: TypeError, tool: Tool) -> str | None:
    """A model-readable message for a call with a wrong argument name, or None for any other TypeError."""
    match = _ARG_ERROR.search(str(exc))
    if match is None:
        return None
    params = tool.definition.parameters
    names = sorted((params.properties or {}).keys()) if hasattr(params, "properties") else []
    accepted = ", ".join(names) if names else "see the tool description"
    if match.group("extra"):
        return f"unknown argument {match.group('extra')!r} for {tool.name}; accepted: {accepted}"
    return f"{tool.name} is missing {match.group('missing')}; accepted arguments: {accepted}"


INTERRUPTED = (
    "Interrupted: the operator sent a message while this call ran, and it was stopped before it finished "
    "(a command it started was ended). Read their message, which follows, before anything else; repeat the "
    "call only if it still makes sense after it."
)
"""The result of a call the operator broke off with a message sent past the queue."""


def _guarded(tool: Tool) -> Tool:
    """A call with a misspelled or missing argument answers with the accepted names, not a Python traceback.

    The result also leaves with the operator's secrets put back as their placeholders. The redacting hook
    after it masks only the text the model is shown; the core keeps the value the tool returned beside that
    text, writes it into the stored history and hands it to compaction, so a password a command printed
    would sit on disk in the clear. Masked here, there is no unmasked copy to keep.
    """
    original = tool.invoke

    async def invoke(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
        # The call this invocation serves, for a backend that runs its commands on another machine
        # (``daedalus.host.call_scope``): opened here because every tool passes through here.
        call_id = str(context.metadata.get("tool_call_id") or "")
        scope = call_scope.CURRENT.set(call_scope.CallScope(context.session_id, call_id, tool.name))
        # The work runs in a task of its own so that a message the operator sends past the queue can
        # break it off (``call_scope.interrupt``) while the run goes on. The task is made after the
        # scope is set, so it carries the scope; a Stop that cancels this invocation cancels it too.
        work = asyncio.ensure_future(original(context, arguments))
        running = call_scope.track(context.session_id, call_id, work)
        try:
            return _concealed(await work)
        except asyncio.CancelledError:
            current = asyncio.current_task()
            if not running.interrupted or (current is not None and current.cancelling()):
                raise
            return ToolResult(tool_call_id=call_id, content=INTERRUPTED, is_error=True)
        except TypeError as exc:
            # Only the call boundary is caught: an error raised deeper inside the tool has a real traceback.
            frames = inspect.trace()
            explained = _explained(exc, tool) if len(frames) <= 2 else None
            if explained is None:
                raise
            return ToolResult(tool_call_id=str(context.metadata.get("tool_call_id") or ""), content=explained, is_error=True)
        finally:
            call_scope.untrack(context.session_id, running)
            call_scope.CURRENT.reset(scope)

    tool.invoke = invoke  # type: ignore[method-assign]
    return tool


def _concealed(result: ToolResult) -> ToolResult:
    redactor = redact.shared()
    content = redactor.conceal_named(result.content)
    projection = redactor.conceal_named(result.model_projection) if result.model_projection is not None else None
    if content == result.content and projection == result.model_projection:
        return result
    return result.model_copy(update={"content": content, "model_projection": projection})


def search_hint(text: str) -> Callable[[type[Tool]], type[Tool]]:
    """Give a ``@tool``-decorated class the words the tool retriever indexes besides its description.

    The core reads ``search_hint`` off the registered object and never sends it to the model, so it can
    carry what a description written for the model should not: Russian words in their dictionary and
    imperative forms, and the slang the operator actually types. Without one, a Russian message shares
    no word with an English description and the tool is not found. Written as a decorator above
    ``@tool`` because that decorator builds the class and offers no place of its own for the attribute.
    """

    def attach(cls: type[Tool]) -> type[Tool]:
        cls.search_hint = text  # type: ignore[attr-defined]
        return cls

    return attach


GroupLoad = Literal["eager", "auto", "lazy"]
"""How a group reaches a run: ``eager`` is always on the surface (only a provider's cap on the number
of tools can push it off), ``auto`` stays on while the definitions fit and is held back first when
they do not, ``lazy`` is held back whenever ToolSearch is there to load it, however much room is left."""

GROUP_LOADS: tuple[GroupLoad, ...] = ("eager", "auto", "lazy")


@dataclass(frozen=True, slots=True)
class ToolGroupSpec:
    description: str
    """The line the core's catalogue shows while the group is held back: what the group is FOR, in the
    words the operator asks for it with, the tool a model would otherwise replace with a workaround, and
    that workaround named as the thing not to do. A description that only said what the tools do was
    not matched to "pause the loop" or "open a PR against yourself", and the model did the job with git,
    cron or another server's browser instead."""
    load: GroupLoad
    """The default the operator's ``[tools.groups.<name>] load`` and a session's own choice override."""


TOOL_GROUPS: dict[str, ToolGroupSpec] = {
    "agents": ToolGroupSpec(
        "Hand work to other agents: a helper in this workspace for a bounded piece of the task (SubAgent), an "
        "independent agent with its own chat and workspace (SpawnAgent), a named peer (AskPeer), or message a chat in this project or group (SendMessageToThread)",
        "auto",
    ),
    "agent_talk": ToolGroupSpec(
        "Talk to somebody else's agent through an agent link someone gave the operator (an address ending in /a/ and a "
        "long code): open it, send, read the reply, end (AgentTalk). Not curl or WebFetch, which would put the "
        "conversation's token in your hands",
        "lazy",
    ),
    "artifacts": ToolGroupSpec(
        "Artifacts the operator opens in the app, whenever they ask for a page, a mockup, a design, a prototype, screens, a "
        "board, a diagram, a flowchart, stickies or 'макет', 'холст', 'доска', 'схема': an HTML page with its files, or a design "
        "canvas of HTML artboards and elements the app draws (text, stickies, shapes, sections, arrows, pictures, embedded "
        "artifacts), a diagram laid out for you; create one with its format guide, list, read, write files as versions, edit "
        "text in place, change the canvas element by element, upload a picture or a font, check how it renders, export it as "
        "png, pdf, svg, html or zip, share it by a public link, read and answer the operator's comment threads (ArtifactCreate, "
        "ArtifactList, ArtifactRead, ArtifactWrite, ArtifactEdit, CanvasEdit, ArtifactUpload, ArtifactCheck, ArtifactExport, "
        "ArtifactShare, ArtifactComments, ArtifactCommentReply). Not an HTML file left in the workspace, not the task Board, "
        "not a mermaid diagram in the answer",
        "lazy",
    ),
    "board": ToolGroupSpec(
        "The session's task board, the plan of record for work with more than a few steps: tasks with acceptance "
        "criteria and checklists that survive compaction and restarts",
        "auto",
    ),
    "browser": ToolGroupSpec(
        "A real browser you drive, for sites that need JavaScript or a login: open pages, click and type, look at "
        "how a page looks (BrowserLook), a screenshot saved for the operator (BrowserScreenshot), downloads (BrowserDownload), cookies from a file the operator attached "
        "(BrowserCookies), a sign-in the operator types into a private form (BrowserLogin), a task the operator "
        "recorded, replayed step by step (BrowserReplay), hand-over to the "
        "operator for a CAPTCHA or a payment, and a developer's view of a site "
        "you build or debug: its console errors (BrowserLogs), its requests and API responses (BrowserNetwork), why "
        "an element is hidden (BrowserInspect), your own JavaScript run in the page (BrowserEval) or on every load of "
        "a site as a userscript (BrowserScripts), and a Chrome extension you develop installed and reloaded "
        "(BrowserExtensions). Not a Puppeteer or Playwright MCP server, not a headless browser in "
        "the shell; WebFetch for plain pages",
        "lazy",
    ),
    "computer": ToolGroupSpec(
        "The operator's own desktop apps while they let you: a native program, a dialog, the file manager, an app "
        "only they have installed, seen in screenshots and driven by mouse and keyboard (Computer) or read as its "
        "accessibility tree and driven element by element (ComputerUI), its apps and windows listed and brought to "
        "the front (ComputerApps). Only after the operator grants this conversation "
        "control in the app. Not for web pages: the Browser tools are safer and better there. Not a replacement "
        "for Exec, and never a way around a refusal",
        "lazy",
    ),
    "docs": ToolGroupSpec(
        "Search and read the documentation of this installed Daedalus version, for questions about how you "
        "yourself work or are configured",
        "lazy",
    ),
    "learning": ToolGroupSpec(
        "Look back on your own work: a report of recent runs, failures and spend (LearningReport) and a skill "
        "distilled from this session saved as a draft (SkillDraft)",
        "lazy",
    ),
    "loop": ToolGroupSpec(
        "THIS session's loop, whenever the operator says 'the loop' or 'цикл': its status, the next wake-up, pause, "
        "resume, stop (LoopStatus, LoopNext, LoopPause, LoopResume, LoopStop)",
        "lazy",
    ),
    "mcp": ToolGroupSpec(
        "MCP servers for this session: list them, switch one on to reach its tools, switch one off",
        "auto",
    ),
    "mcp_oauth": ToolGroupSpec(
        "Sign in to an MCP server that needs OAuth: start the sign-in, finish it with the code, check or drop the link",
        "lazy",
    ),
    "research": ToolGroupSpec(
        "The deep research running in this chat, whenever the operator says 'wrap up', 'enough' or 'закругляйся' during one: "
        "finish it with what was found, pause or resume it (ResearchControl). Not a message to the researchers",
        "lazy",
    ),
    "scheduling": ToolGroupSpec(
        "Anything that must happen later, on a timer, or when something arrives ('remind me', 'every Monday', "
        "'when a webhook comes in'): one-shot and recurring schedules (ScheduleCreate), standing intents that fire "
        "on an inbound webhook or message (IntentCreate). Not cron, sleep or a service",
        "lazy",
    ),
    "calendar": ToolGroupSpec(
        "The operator's calendar and personal planner: events and recurring series across local, Google, Outlook, "
        "CalDAV and subscribed calendars (CalendarEvents, CalendarCreate), structured entries with types, checklists, "
        "tables and plans of many events (CalendarTypeUpsert, CalendarBulkCreate, CalendarBlockPatch, CalendarGroupCreate), "
        "free time (CalendarFindTime), and their own to-do tasks with due dates and time blocks (PlannerTasks, "
        "PlannerTaskCreate). Not the agent's Board",
        "lazy",
    ),
    "notes": ToolGroupSpec(
        "The operator's notes in this chat's Notes tab and its project's, whenever they say 'my notes', 'write it down' or "
        "'add to the notes': list, read, write, append to and delete Markdown notes (NotesList, NoteRead, NoteWrite, "
        "NoteDelete) and add a workspace picture or file to them (NoteAttach). Not a file in the workspace, not Remember",
        "lazy",
    ),
    "settings": ToolGroupSpec(
        "Daedalus's own settings whenever the operator asks to change one ('answer in English', 'compact the history "
        "later', 'raise the iteration limit'): read them (SettingsGet) and change them (SettingsChange). Never edit "
        "config.toml or any other settings file yourself",
        "lazy",
    ),
    "pages": ToolGroupSpec(
        "The operator's own screens inside the Daedalus app, whenever they want something to open there rather than "
        "in a separate browser or app: a dashboard, a tool, a form, a 3D or CAD viewer, a client for some service, a "
        "web app they run, another site. Build anything (any framework, CDN, the whole /api), import a build, look at "
        "it on a phone and a desktop (PageCheck), publish, show it (PageShow); a page's own agent talks to it (PageBind, "
        "PageEmit, PageStorage). Not an HTML file sent in the chat, not a change to the app's own code",
        "lazy",
    ),
    "team_agents": ToolGroupSpec(
        "The other agents of your project, for a staff member or the orchestrator: who is working (ListAgents), what one "
        "last said or shows (ReadAgent), a message to one with its answer if you wait (SendToAgent). Not Report or "
        "AskOrchestrator, which reach the orchestrator",
        "lazy",
    ),
    "widgets": ToolGroupSpec(
        "An interactive element inside the answer when interaction genuinely helps: a calculator, a comparison with "
        "sliders, a small chart, a checklist (Widget). Not for text, tables or code, and not a screen of its own (pages)",
        "auto",
    ),
    "self_development": ToolGroupSpec(
        "Any change to yourself, your code, prompts or skills (the host repository): a worktree "
        "(SelfWorkspace), then a pull request (SelfPropose) or an applied change, a rebuild, a rollback. Never git "
        "clone or push, or gh pr, for your own repository yourself",
        "lazy",
    ),
    "services": ToolGroupSpec(
        "Processes that outlive the turn, such as a dev server or a demo site, on a port the operator can open "
        "(ServiceStart), with their logs",
        "auto",
    ),
}
"""The families of host tools the core may hold back as a unit, the line its catalogue shows for each,
and how each reaches a run unless the operator says otherwise.

The defaults follow what sessions actually call. A group most sessions never touch — the browser, the
agent's own code, schedules, loops, the documentation, OAuth sign-ins — is ``lazy``: its definitions
cost thousands of tokens on every request of every session for the one session in fifty that uses it,
and its catalogue line and ToolSearch bring it back in one call. A group a working session reaches for
now and then — other agents, the board, services, MCP — is ``auto``: on the surface while it fits. The
file, shell, web, memory and question tools are in no group and never leave."""


def own_clock(seconds: float) -> Callable[[type[Tool]], type[Tool]]:
    """Give a ``@tool``-decorated class a dispatch budget of its own in place of ``limits.tool_timeout_seconds``.

    The core cancels a call at the flat budget (900 s) unless the tool declares that it keeps its own
    clock: ``should_defer`` plus ``default_timeout_ms``, read off the registered object like
    ``search_hint``. A call that waits by design for longer — QuickAgent holding its leader while the
    helper works, a quick agent waiting for the operator in the browser — was cancelled at the flat
    budget, and a cancelled QuickAgent deletes its helper with the work under way. ``seconds`` is the
    ceiling past the tool's own limits, never the limit itself."""

    def attach(cls: type[Tool]) -> type[Tool]:
        cls.should_defer = True  # type: ignore[attr-defined]
        cls.default_timeout_ms = int(seconds * 1000)  # type: ignore[attr-defined]
        return cls

    return attach


def tool_group(name: str) -> Callable[[type[Tool]], type[Tool]]:
    """Put a ``@tool``-decorated class into one of :data:`TOOL_GROUPS`.

    The core reads ``tool_group`` off the registered object, like ``search_hint``; membership never
    reaches the wire. An unknown name fails at import rather than leaving a tool in a group whose
    catalogue line nobody wrote.
    """
    if name not in TOOL_GROUPS:
        raise KeyError(f"unknown tool group {name!r}; declared: {', '.join(sorted(TOOL_GROUPS))}")

    def attach(cls: type[Tool]) -> type[Tool]:
        cls.tool_group = name  # type: ignore[attr-defined]
        return cls

    return attach


def discover_tools() -> list[Tool]:
    """Import every submodule and collect its ``TOOLS``."""
    package = importlib.import_module(__name__)
    found: list[Tool] = []
    for module_info in sorted(pkgutil.iter_modules(package.__path__), key=lambda m: m.name):
        if module_info.name.startswith("_"):
            continue
        module = importlib.import_module(f"{__name__}.{module_info.name}")
        for entry in getattr(module, "TOOLS", ()):
            found.append(_guarded(entry() if isinstance(entry, type) else entry))
    return found


def tool_names(tools: Iterable[Tool]) -> list[str]:
    return sorted(t.name for t in tools)


__all__ = ["GROUP_LOADS", "TOOL_GROUPS", "GroupLoad", "ToolGroupSpec", "discover_tools", "own_clock", "search_hint", "tool_group", "tool_names"]
