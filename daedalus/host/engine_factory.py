"""Build a ``QueryEngine`` for one session run."""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

from protocore.contracts.llm import IProviderChain
from protocore.contracts.runtime_constants import LoopConstants
from protocore.contracts.tool_registry import IToolRegistry, ToolVisibilityPolicy, policy_admits
from protocore.runtime.query_engine import QueryEngine, QueryEngineConfig
from protocore.runtime.runtime_constants import default_runtime_constants
from protocore.runtime.tool_deferral import discovery_tool_names, ensure_tool_deferral
from protocore.runtime.tool_permission import (
    PermissionStage,
    ToolPermissionDecision,
    ToolPermissionOutcome,
)

from daedalus.atlas import prompts as atlas_prompts
from daedalus.config import RuntimeConfig, core_compaction_trigger
from daedalus.host import prompts
from daedalus.host.answer_style import answer_style_section
from daedalus.host.environment_facts import environment_facts
from daedalus.host.hooks import DaedalusHookManager
from daedalus.providers.openai_compat import OpenAICompatibleProvider
from daedalus.stores.blobs import FileBlobStore
from daedalus.stores.sqlite import SqliteEventStream
from daedalus.tools.files import FILE_TOOL_ROLES
from daedalus.tools.shell import chromium_gpu

TENANT = "daedalus"


@dataclass(slots=True)
class EngineDeps:
    tool_registry: IToolRegistry
    event_stream: SqliteEventStream
    blob_store: FileBlobStore
    skill_store: Any
    hook_manager: DaedalusHookManager
    bot_repo: Path
    core_repo: Path
    governance_path: Path
    github_org: str = ""
    ssh_config: Path | None = None
    """The ssh config whose described hosts the prompt lists; ``None`` lists nothing."""
    policy_gate: Callable[[str, str], Any] | None = None
    """``(session_id, run_id) -> IToolSafetyPolicy``: the host's tool policy bound to the session; ``None`` = no policy."""
    selfdev_mode: str = "off"
    """``off``/``local``/``server``, from the installation's capabilities: it decides which self-development
    section the prompt carries and how the environment describes the operator's repositories. The safe default
    is the one that promises nothing."""
    request_manifest_sink: Any | None = None
    """Host-owned durable request evidence; absent keeps the core instrumentation inert."""
    tool_rules_key: bytes = field(default=b"", repr=False)
    """What the session's rules mark is derived from; empty leaves the core's key, new in every process."""


class PolicyAdapter:
    """The host policy as the core's safety policy: every tool, every class; deny with the reason."""

    def __init__(self, decide: Callable[[str, dict[str, Any]], Any], *, ask_hint: Callable[[], str | None] | None = None,
                 review_due: Callable[[str, str, dict[str, Any], Any], None] | None = None) -> None:
        self.decide = decide
        self.ask_hint = ask_hint
        """What to say instead of "ask the operator" when the session asks someone else (a staff
        member's orchestrator); ``None`` from it keeps the ordinary text."""
        self.review_due = review_due
        """``(run_id, tool, arguments, ruling)``: told of an allowed call the operator's rules want
        reviewed before it runs. The review is a model call and this stage cannot wait for one, so it
        is left for the pre-tool hook, which can, keyed by the run this stage saw the call in."""

    def applies_to(self, side_effect_class: str) -> bool:
        return True

    def evaluate(self, tool: Any, arguments: dict[str, Any], ctx: Any) -> ToolPermissionDecision:
        decision = self.decide(tool.name, dict(arguments or {}))
        if decision.action == "allow":
            if decision.review is not None and self.review_due is not None:
                self.review_due(str(getattr(ctx, "run_id", "") or ""), tool.name, dict(arguments or {}), decision.review)
            return ToolPermissionDecision(outcome=ToolPermissionOutcome.allow)
        hint = self.ask_hint() if self.ask_hint is not None and decision.action == "ask" else None
        return ToolPermissionDecision(outcome=ToolPermissionOutcome.deny, reason=refusal_text(decision, hint), stage=PermissionStage.safety_policy)


def refusal_text(decision: Any, hint: str | None = None) -> str:
    """What the agent is told of a call the policy or the operator's rules did not let through.

    ``hint`` replaces "ask the operator" for a session that asks someone else. One function for the
    policy's refusals and the review's questions, so the app's approval dock and the chat's buttons,
    which find the key in this text, find it in both.
    """
    if decision.told:
        return str(decision.told)
    if hint and decision.action == "ask":
        return f"needs approval: {decision.reason} (rule {decision.rule}). Approval key: {decision.key}. {hint}"
    if decision.action == "ask":
        return f"needs the operator's approval: {decision.reason} (rule {decision.rule}). Approval key: {decision.key}. {prompts.OPERATOR_APPROVAL_HINT}"
    return f"refused by policy: {decision.reason} (rule {decision.rule}). This is not a question for the operator; do the task another way."


STALE_TRIM_CHARS_PER_TOKEN = 4
"""How ``tools.results.trim_window_share`` turns a window in tokens into the core's threshold in characters."""


def stale_trim_batch_chars(config: RuntimeConfig, context_window: int) -> int:
    """The trimmable excess a run must pile up before it trims: the configured batch, or the window's share.

    A trim rewrites a result far back in the conversation, and the provider then writes everything
    after it into its cache again, so a run should trim seldom and in large steps. A fixed batch
    that suits a 128k window is a drip on a million-token one: there the share decides, and the
    trims that remain are the few that cut a large slice of a view that has really grown.
    """
    results = config.tools.results
    by_window = int(results.trim_window_share * max(0, int(context_window)) * STALE_TRIM_CHARS_PER_TOKEN)
    return max(results.trim_batch_chars, by_window)


ATLAS_RESULTS = {"tool_result_fresh_count": 4, "tool_result_stale_max_chars": 700, "tool_result_stale_trim_batch_chars": 8_000,
                 "tool_result_stale_trim_min_share": 0.0}
"""How the Atlas assistant's old tool results are cut. Its results are lists and pages it has answered from
by the next turn, and they were most of what every call carried (50 to 110 thousand tokens a call in the
real conversation). The cuts come in batches of a few results just past the newest four, near the end of the
request, so a prefix cache loses only that tail; the whole-view share rule the other roles keep is for
conversations whose results are files read again and again."""


def _for_role(role: str, rc: Any) -> Any:
    return rc.model_copy(update=ATLAS_RESULTS) if role == "atlas" else rc


UNCAPPED_TURNS = 1_000_000
"""What the core is given when nothing caps a run's model calls: it insists on a positive cap, and
this one is never reached by work, only by a loop no other guard caught."""


def runtime_constants(config: RuntimeConfig, *, context_window: int, max_output_tokens: int, thinking: bool, max_iterations: int = 0, max_advertised_tools: int = 0) -> Any:
    """``max_iterations`` is a role's own bound on model calls (an orchestrator's turn), 0 for the
    operator's ``limits.max_iterations``, itself 0 for none; ``max_advertised_tools`` is the
    provider's cap on the number of tools in one request, 0 for none."""
    context_window = max(8_000, int(context_window))
    output_cap = max(1024, min(max_output_tokens, context_window))
    turns = max_iterations or config.limits.max_iterations or UNCAPPED_TURNS
    return default_runtime_constants(
        model_context_window=context_window,
        llm_output_max_tokens_ratio=min(1.0, max(0.01, output_cap / context_window)),
        max_turns_per_run=turns,
        # Long runs are the point: no cumulative output-token budget per run; turns, spend and the operator bound it.
        run_max_output_tokens_budget=0,
        tool_timeout_seconds=int(config.limits.tool_timeout_seconds),
        steer_follow_up_enabled=True,
        # The core's session work pool is not used here: Exec runs background jobs itself and the job
        # watcher (daedalus/extensions/jobs.py) wakes the session when one ends. Left on, the core
        # looked for a pool nobody binds and reported every run as "background_tasks_detached:
        # no_pool_bound", which read as the reason jobs never woke the agent and was not.
        background_tasks_enabled=False,
        steer_default_mode="all",
        follow_up_default_mode="all",
        memory_enabled=True,
        # No per-message clip (the core's default of 0 is spelled out because 200 used to be here): it
        # re-ranks the surface on every message, which moves the cached prefix, and a Russian message
        # against English descriptions finds too little. What does not fit is held back by group and
        # loaded through ToolSearch instead.
        tool_retrieval_top_k=0,
        # A provider that refuses a request above a number of tools refuses the first one, so the
        # core holds groups back until the surface is under it, MCP servers first.
        max_advertised_tools=max(0, int(max_advertised_tools)),
        # The skill catalogue (name + when-to-use line per skill) must fit whole: past the budget the core
        # drops the descriptions, and a bare name is not a reason to load a skill.
        skill_index_budget_ratio=0.04,
        # A summariser writes a few lines whatever it is given: a small tool exchange comes back
        # no smaller, so units under this size are joined with their neighbours rather than sent alone.
        compaction_summary_min_unit_tokens=800,
        # One deadline for every summariser call the session makes, in-run and between runs.
        compaction_summary_timeout_seconds=config.compaction.call_timeout_seconds,
        # The host compacts the whole history between runs; the core's tiers only catch a run that grows past that.
        compaction_trigger_ratio=core_compaction_trigger(config.compaction, context_window, output_cap),
        # Long tasks are the point: no per-run tool-call cap; spend and iterations bound the run.
        leader_tool_call_soft_cap=0,
        compaction_protect_first_user_turn=True,
        # A reasoning model that returns neither text nor a tool call gets a nudge to
        # continue instead of ending the run; a repeating text tail is cut and nudged,
        # and the same tool call with the same arguments is refused after a few repeats.
        resilience_post_tool_empty_nudge_enabled=True,
        loop_guard_enabled=True,
        # The core's defaults (3 identical calls, 1 nudge) were tuned for short runs; a 200-iteration
        # run legitimately re-runs the same test command or re-reads the same file many times.
        loop_guard_identical_tool_limit=30,
        loop_guard_nudge_max=3,
        # Three failures of one tool in a run that takes hundreds of turns is not a broken tool.
        max_consecutive_tool_errors=8,
        # A result is worth its size while the agent is still reading it. Past
        # the fresh window a long one is cut to its head in the request — the
        # stored history keeps it whole — so a run of large reads stops
        # spending the window on pages nobody is looking at any more.
        tool_result_stale_trim_enabled=True,
        # Nested AGENTS.md files are the host's to show, at the head of the file tool result that first
        # reaches their folder (daedalus.host.nested_rules). The core's discovery adds them to the
        # system prompt instead, which moves the cached prefix of every request on each new folder.
        rules_discovery_enabled=False,
        tool_result_fresh_count=config.tools.results.fresh_count,
        tool_result_stale_max_chars=config.tools.results.stale_max_chars,
        tool_result_stale_trim_batch_chars=stale_trim_batch_chars(config, context_window),
        tool_result_stale_trim_min_share=config.tools.results.trim_min_share,
        **truncation_hints(output_cap),
        # The pictures tools hand the model (ImageView, a document's pages, the computer's screenshots)
        # leave the request by the core's retention policy, oldest first and in batches, which keeps the
        # cached prefix still between batches; the operator sets how many stay.
        tool_result_image_keep=config.vision.keep_images,
    )


def truncation_hints(output_cap: int) -> dict[str, Any]:
    """The core's words for a write the reply cap cut before any of its body arrived, with the cap in them.

    The core's chunk size (1,500 tokens) is sized for a small local model at a 4k cap; asked of a model
    with 32k it turned one cut file into twenty calls. The part asked for is a quarter of the cap, at most
    the 20,000 characters the file tools name, and the cap itself is stated, so the model knows how big
    "too big" was rather than only that it was.
    """
    fields = LoopConstants.model_fields
    budget = max(int(fields["write_chunk_token_budget"].default), min(6_000, output_cap // 4))
    return {
        "write_chunk_token_budget": budget,
        "truncation_chunk_recovery_message_en": f"One reply is capped at {output_cap} output tokens. " + str(fields["truncation_chunk_recovery_message_en"].default),
        "truncation_chunk_recovery_message_ru": f"Один ответ ограничен {output_cap} токенами вывода. " + str(fields["truncation_chunk_recovery_message_ru"].default),
    }


Role = Literal["agent", "companion", "coach", "btw", "orchestrator", "dispatcher", "atlas"]


def _agent_sections(deps: EngineDeps, config: RuntimeConfig, *, workspace: Path, model: str, extra_notes: str, in_project: bool, advertised: Collection[str], admitted: Collection[str]) -> tuple[str, ...]:
    return (
        prompts.PERSONA,
        prompts.rules_section(config.prompt.rules),
        answer_style_section(config.answer_style, tools=admitted),
        prompts.language_section(config.answer_language),
        prompts.governance_section(deps.governance_path),
        *prompts.tool_sections(advertised, admitted=admitted),
        prompts.environment_section(
            workspace=workspace,
            bot_repo=deps.bot_repo,
            core_repo=deps.core_repo,
            model=model,
            extra_notes=extra_notes,
            sandboxed=config.tools.exec.sandbox != "off",
            github_org=deps.github_org,
            ssh_hosts=prompts.ssh_hosts(deps.ssh_config) if deps.ssh_config else (),
            selfdev_mode=deps.selfdev_mode,
            in_project=in_project,
            gpu=chromium_gpu(),
            installed=environment_facts(),
        ),
    )


def admitted_tools(engine: QueryEngine) -> frozenset[str]:
    """Every registered tool the run's policy lets it call, whether advertised or held back."""
    policy = engine.effective_tool_policy
    return frozenset(tool.name for tool in engine.tools.list_all() if policy_admits(policy, tool.name))


def advertised_tools(engine: QueryEngine) -> frozenset[str]:
    """The tools the run's first request puts in ``tools``, as the core will decide them.

    The session's admitted tools, less the groups the core holds back, plus what an earlier run of the
    session loaded back onto the surface; ToolSearch only while something is held back. The decision is
    the core's own (:func:`ensure_tool_deferral`), made here once and cached on the engine for the run,
    so the prompt is written for the surface the model is actually shown.
    """
    decision = ensure_tool_deferral(engine)
    registry = engine.tools
    admitted = set(admitted_tools(engine))
    advertised = (admitted - decision.deferred_names) | (admitted & set(engine.context_manager.discovered_tool_names()))
    if not decision.deferred_groups:
        advertised -= discovery_tool_names(registry.list_all(), engine.config.tool_roles)
    return frozenset(advertised)


def build_engine(
    *,
    deps: EngineDeps,
    config: RuntimeConfig,
    run_id: str,
    session_id: str,
    workspace: Path,
    rungs: list[tuple[OpenAICompatibleProvider, str]],
    provider_chain: IProviderChain | None,
    model_name: str | None = None,
    thinking: bool = True,
    reasoning_effort: str = "medium",
    context_window: int = 128_000,
    max_output_tokens: int = 32_000,
    extra_notes: str = "",
    tool_visibility_policy: ToolVisibilityPolicy | None = None,
    max_iterations: int = 0,
    role: Role = "agent",
    in_project: bool = False,
    max_advertised_tools: int = 0,
    discovered_tools: Collection[str | Mapping[str, str]] = (),
    loaded_tool_groups: Collection[str] = (),
    tool_group_loads: Mapping[str, str] | None = None,
    tool_rules_session: str | None = None,
    trimmed_tool_result_ids: Collection[str] = (),
) -> QueryEngine:
    """``role`` picks the system prompt: an agent that works in a folder, the companion that talks,
    owns goals and hands work over, a prompt coach that only improves a prompt, a side question that only
    answers one about a chat, a project's orchestrator
    that only runs a team, or the main
    orchestrator that only hands work to projects and follows it, or the Archivist that keeps the Atlas wiki.

    ``max_advertised_tools`` is the lowest cap on tools among the run's providers (0 for none);
    ``discovered_tools`` are the tools an earlier run of the session loaded, oldest first, which this run
    starts with loaded — a name, or ``{"name", "group"}`` for a tool loaded with its whole group, so the
    loaded tail comes back in the order it was loaded; ``loaded_tool_groups`` are groups it starts with loaded
    whole, each one entry under the core's cap on loaded tools; ``trimmed_tool_result_ids`` are the results
    the session's last run cut to their head in its requests; ``tool_group_loads`` is each host group's load mode for
    this run, the settings and the session's own choice over the defaults the groups were declared with."""
    primary_provider, primary_model = rungs[0]
    model = model_name or primary_model
    if role == "companion":
        sections: tuple[str, ...] = prompts.companion_sections(name=config.companion.name, answer_language=config.answer_language, agents=extra_notes, style=config.answer_style)
    elif role == "coach":
        sections = prompts.coach_sections(answer_language=config.answer_language, workspace=str(workspace))
    elif role == "btw":
        sections = prompts.btw_sections(answer_language=config.answer_language, workspace=str(workspace), style=config.answer_style)
    elif role == "orchestrator":
        sections = prompts.orchestrator_sections(answer_language=config.answer_language, governance=prompts.governance_section(deps.governance_path), style=config.answer_style)
    elif role == "dispatcher":
        sections = prompts.dispatcher_sections(answer_language=config.answer_language, governance=prompts.governance_section(deps.governance_path), style=config.answer_style)
    elif role == "atlas":
        # No governance section: it speaks of folders, commands and repositories the assistant has none of.
        sections = atlas_prompts.assistant_sections(language=prompts.language_section(config.answer_language), style=config.answer_style)
    else:
        sections = ()  # written below, once the surface the run advertises is known
    engine_config = QueryEngineConfig(
        run_id=run_id,
        tenant_id=TENANT,
        session_id=session_id,
        account_id=TENANT,
        root_run_id=run_id,
        model_name=model,
        system_prompt_sections=tuple(s for s in sections if s),
        tool_visibility_policy=tool_visibility_policy or ToolVisibilityPolicy(),
        rc=_for_role(role, runtime_constants(
            config, context_window=context_window, max_output_tokens=max_output_tokens, thinking=thinking, max_iterations=max_iterations, max_advertised_tools=max_advertised_tools,
        )),
        thinking_enabled=thinking,
        reasoning_effort=reasoning_effort,
        request_manifest_sink=deps.request_manifest_sink,
        discovered_tools=tuple(discovered_tools),
        loaded_tool_groups=tuple(loaded_tool_groups),
        tool_group_loads=dict(tool_group_loads or {}),
        trimmed_tool_result_ids=tuple(trimmed_tool_result_ids),
        # Every session runs under one tenant, so the mark is scoped to the session; a fork names its
        # source's session, since only the source's mark keeps the prefix the same bytes as the source's.
        tool_rules_mark_key=deps.tool_rules_key.hex(),
        tool_rules_session_id=tool_rules_session or session_id,
        tool_roles=FILE_TOOL_ROLES,
    )
    engine = QueryEngine(
        config=engine_config,
        llm_provider=primary_provider,
        tool_registry=deps.tool_registry,
        event_stream=deps.event_stream,
        hook_manager=deps.hook_manager,
        skill_store=deps.skill_store,
        blob_store=deps.blob_store,
        provider_chain=provider_chain,
        # The container is the boundary: no shell deny patterns, no path isolation. The engine builds the
        # dispatcher around these itself; one built here lost the run's tool-error count, the tool roles
        # and the resilience classifier.
        tool_safety_policies=[deps.policy_gate(session_id, run_id)] if deps.policy_gate is not None else [],
    )
    if role == "agent":
        # A subagent or a staff member told how to notify the operator, or a session told about a board
        # it cannot see, would try, be refused or find nothing, and spend a turn learning why. The
        # sections that carry rules follow what the policy admits and the ones that only teach follow
        # the surface; ``prompts.tool_sections`` says which is which.
        sections = _agent_sections(
            deps, config, workspace=workspace, model=model, extra_notes=extra_notes, in_project=in_project, advertised=advertised_tools(engine), admitted=admitted_tools(engine),
        )
        engine.config = replace(engine.config, system_prompt_sections=tuple(s for s in sections if s))
    deps.event_stream.bind_run(run_id, session_id)
    return engine


__all__ = ["TENANT", "EngineDeps", "PolicyAdapter", "Role", "admitted_tools", "advertised_tools", "build_engine", "refusal_text", "runtime_constants", "stale_trim_batch_chars"]
