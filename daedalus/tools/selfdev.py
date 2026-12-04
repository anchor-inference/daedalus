"""Self-development tools: worktree, apply or propose a change, rebuild, roll back.

Which of these exist in a session is decided by the installation, not by the tool file: an install with a
remote and a token gets SelfPropose and the rebuild pair, one with only a checkout gets SelfApply. The model
is never shown a name it cannot call, so the two never have to be told apart in a prompt.
"""

from __future__ import annotations

from protocore.contracts.tools import ToolContext
from protocore.contracts.types import ToolResult
from protocore.tools.decorator import tool

from daedalus.tools import search_hint, tool_group
from daedalus.tools._common import error, ok, services_for


@tool_group("self_development")
@search_hint(
    "worktree own code self development repository branch edit your own source "
    "свой код ворктри ветку создать самоулучшение исходники бота поправить себя доработать"
)
@tool(
    name="SelfWorkspace",
    description=(
        "Create a git worktree for editing your own code, the agent host's repository. "
        "Returns the directory to work in, on a fresh branch agent/<branch> based on "
        "origin/main. Edit, test and commit there; never edit the running checkout directly."
    ),
)
async def self_workspace(context: ToolContext, branch: str) -> ToolResult:
    services = services_for(context)
    hook = services.extra.get("manager").service_hooks.get("self_workspace") if services.extra.get("manager") else None
    if hook is None:
        return error(context, "self-development is not available in this session")
    try:
        # The hook opens the worktree to this session's sandboxed commands as well; it knows the path, the tool
        # only sees the message.
        return ok(context, await hook(branch=branch, session_id=context.session_id))
    except Exception as exc:  # noqa: BLE001
        return error(context, f"could not create the worktree: {exc}")


@tool_group("self_development")
@search_hint(
    "pull request open pr propose change merge review own repository "
    "пулреквест пул реквест пиар предложить предложи изменение ревью мерж открыть открой"
)
@tool(
    name="SelfPropose",
    description=(
        "Open a pull request from a worktree branch of your repository. Commit your work first and run the tests with Verify so the receipts are on "
        "the card. The owner reviews the change in chat; on approval it is merged and, if "
        "configured, the agent rebuilds itself. branch defaults to the most recently used "
        "worktree. The summary describes the change and what you checked — no "
        "session ids, no operator details, nothing about the machine it runs on. execution_path names "
        "the code that runs the change ('pkg.module' or 'pkg.module:symbol' — a tool, a hook, an "
        "extension's install, a startup step); a host-module change without one is refused, as is one "
        "with no passing Verify receipt that exercises the changed code, or a large change whose summary "
        "does not say what it replaces."
    ),
)
async def self_propose(
    context: ToolContext, title: str, summary: str, branch: str | None = None, execution_path: str | None = None
) -> ToolResult:
    services = services_for(context)
    if services.self_propose is None:
        return error(context, "self-development is not available in this session")
    try:
        result = await services.self_propose(
            title=title, summary=summary, session_id=context.session_id, branch=branch, execution_path=execution_path
        )
    except RuntimeError as exc:
        hint = " The token cannot push: the operator must grant the GitHub token write access to this repository (Contents: read and write)." if "denied" in str(exc) or "403" in str(exc) else ""
        return error(context, f"{exc}{hint}")
    return ok(context, result)


@tool_group("self_development")
@search_hint(
    "apply branch locally commit onto checkout install own change "
    "применить примени ветку локально накатить накати свои изменения влить влей"
)
@tool(
    name="SelfApply",
    description=(
        "Apply a worktree branch of your repository to the checkout this "
        "installation runs from. There is no remote and no pull request here: the commits go onto the "
        "checkout's own branch and the app tells the operator to restart to run them. Commit your work "
        "first and run the tests with Verify, because the same receipt rule applies as to a proposal: a "
        "host-module change with no passing Verify receipt that exercises the changed code is refused, as "
        "is one with no execution_path ('pkg.module' or 'pkg.module:symbol' — the tool, hook, extension or "
        "startup step that runs the changed code) or a large change whose summary does not say what it "
        "replaces. branch defaults to the most recently used worktree. The summary is one "
        "sentence the operator reads on the restart banner. The restart checks the commit before it "
        "applies it and keeps the running version if the checks fail."
    ),
)
async def self_apply(context: ToolContext, summary: str, branch: str | None = None, execution_path: str | None = None) -> ToolResult:
    services = services_for(context)
    if services.self_apply is None:
        return error(context, "applying a change locally is not available in this session")
    try:
        result = await services.self_apply(summary=summary, session_id=context.session_id, branch=branch, execution_path=execution_path)
    except RuntimeError as exc:
        return error(context, str(exc))
    return ok(context, result)


@tool_group("self_development")
@search_hint(
    "rebuild restart pull merged main redeploy supervisor "
    "пересобрать пересобери перезапуститься перезапустись после мержа обновиться обновись ребилд"
)
@tool(
    name="SelfRebuild",
    description=(
        "Ask the supervisor to pull the merged main branch, rebuild if the Dockerfile "
        "changed, run preflight checks and restart the agent. Active sessions are "
        "snapshotted and resumed afterwards. Call it after a merge."
    ),
)
async def self_rebuild(context: ToolContext, reason: str) -> ToolResult:
    services = services_for(context)
    if services.self_rebuild is None:
        return error(context, "rebuild is not available in this session")
    return ok(context, await services.self_rebuild(reason=reason, session_id=context.session_id))


@tool_group("self_development")
@search_hint(
    "rollback revert previous good revision undo update "
    "откатить откати откат вернуть верни прошлую версию предыдущую сломалось после обновления"
)
@tool(
    name="SelfRollback",
    description="Roll the agent back to a previous known-good revision (0 = the last one).",
)
async def self_rollback(context: ToolContext, steps_back: int = 0, reason: str = "") -> ToolResult:
    services = services_for(context)
    if services.self_rollback is None:
        return error(context, "rollback is not available in this session")
    return ok(
        context,
        await services.self_rollback(steps_back=steps_back, reason=reason, session_id=context.session_id),
    )


TOOLS = [self_workspace, self_propose, self_apply, self_rebuild, self_rollback]

__all__ = ["TOOLS"]
