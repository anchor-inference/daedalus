"""``ResearchControl``: the leader steers the deep research running in its own chat.

The operator's natural way to stop a research is to tell the leader. Without this tool the leader
could only pass "wrap up" on to the researchers, which ended their questions and left the research
itself running: nothing reached the engine. The work is in :mod:`daedalus.extensions.api_research`.
"""

from __future__ import annotations

from protocore.contracts.tools import ToolContext
from protocore.contracts.types import ToolResult
from protocore.tools.decorator import tool

from daedalus.tools import search_hint, tool_group
from daedalus.tools._common import error, ok, services_for


@tool_group("research")
@search_hint(
    "deep research wrap up finish stop researching enough pause resume continue research run "
    "исследование закругляйся заверши хватит заканчивай останови исследование пауза продолжи исследование"
)
@tool(
    name="ResearchControl",
    description=(
        "Steer the deep research running in THIS chat; there is no way to name another. action='finish' wraps it up when the "
        "operator says 'wrap up', 'enough', 'finish' or 'закругляйся': the questions in progress complete, nothing new starts, "
        "then the findings are verified and written up and the result arrives here. 'pause' parks it, 'resume' continues a "
        "paused one. A message to the researchers (SubAgentSend) does not stop the research itself."
    ),
)
async def research_control(context: ToolContext, action: str) -> ToolResult:
    manager = services_for(context).extra.get("manager")
    hook = manager.service_hooks.get("research") if manager is not None else None
    if hook is None:
        return error(context, "deep research is not available here")
    try:
        return ok(context, await hook(context.session_id, action))
    except ValueError as exc:
        return error(context, str(exc))


TOOLS = [research_control]

__all__ = ["TOOLS"]
