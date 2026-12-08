"""The goal's judge: what one small call decides when a turn of a chat with a goal ends.

The operator set the goal with ``/goal``; the agent works toward it, and after each turn this judge
reads the goal beside the end of the conversation and says whether it is reached (``done``), cannot be
reached (``impossible``), needs something only the operator has (``ask``), or is not reached yet and
the next step is clear (``continue``, with the step written as guidance for the next turn).

The judge is a separate model, not the agent grading itself: an agent that says it is finished is the
one reader least able to see that it is not, so the agent's own claim counts for nothing here unless
the conversation shows it. It reads the operator's style profile so a next step is written the way
they write.

This module is the judge's words and the reading of its answer, nothing else: no state, no delivery.
:mod:`daedalus.extensions.session_goal` decides when it is asked and what happens with the verdict.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Literal

PURPOSE = "goal"
"""The label the judge's cost is booked under in Usage, and what its daily allowance sums."""

TAIL_MESSAGES = 8
"""The conversation the judge reads: a little more than the next-message guess, since it decides."""

MAX_TOKENS = 600
STEP_MAX = 2000
SUMMARY_MAX = 600
QUESTION_MAX = 600
REASON_MAX = 300
LABEL_MAX = 60
OBJECTIVE_MAX = 4000
"""The longest goal the operator may set: long enough for a paragraph of acceptance criteria, short
enough to ride in every turn's context and every judge's request without crowding them."""

Kind = Literal["continue", "done", "impossible", "ask", "choice"]

INSTRUCTIONS = """\
An operator set a goal for an AI agent with /goal. After each turn of the agent's work you decide whether \
the goal is reached; while it is not, the host starts the next turn by itself with your next step.

Answer with one JSON object and nothing else, one of:
{"verdict": "continue", "next_step": "...", "progress": "..."}
  The goal is not reached, and the next step toward it is clear, within the goal, and needs no decision \
of the operator's. next_step: the next message to the agent, in the operator's language, at most a few \
sentences, naming what is still missing. progress: one short sentence, what is done and what is left.
{"verdict": "done", "summary": "..."}
  The goal is reached as the operator stated it. summary: one or two sentences for the operator, in their language.
{"verdict": "impossible", "reason": "..."}
  The goal cannot be reached from here: it needs access, money or a fact nobody in the conversation has, \
it contradicts itself, or the agent has failed the same way again and again. reason: one sentence, in \
the operator's language.
{"verdict": "ask", "question": "..."}
  Going on needs a decision or information only the operator has. question: one short question, in their language.

Rules:
- The agent saying the goal is met is not evidence. Say done only when the conversation shows it: the \
tests that were to pass passed, the file exists, the output was checked. Where nothing shows it, continue \
with a step that checks it.
- Never continue into anything destructive, irreversible, costly or outward-facing (deleting, sending, \
publishing, deploying, paying, merging) that the goal does not plainly ask for: ask instead.
- When the agent's last message asks the operator something they must answer, ask that question.
- Lines marked "Goal step" were written by you on earlier turns, not by the operator.
"""


@dataclass(frozen=True)
class Option:
    label: str
    next_step: str


@dataclass(frozen=True)
class Verdict:
    kind: Kind
    next_step: str = ""
    progress: str = ""
    summary: str = ""
    question: str = ""
    reason: str = ""
    options: tuple[Option, ...] = field(default_factory=tuple)
    """Only a choice has options. The judge is never asked for one, since a goal already says which way
    the work goes; a choice is a question with a button per answer, and the turns its buttons started
    keep their label in the transcript."""

    def detail(self) -> dict[str, Any]:
        """The verdict as the decision row keeps it, next steps included: this never goes to the app."""
        return {
            "next_step": self.next_step,
            "progress": self.progress,
            "summary": self.summary,
            "question": self.question,
            "reason": self.reason,
            "options": [{"label": o.label, "next_step": o.next_step} for o in self.options],
        }


def request(objective: str, lines: list[str], *, style: str, turns: int, allowed: int) -> str:
    """What the judge reads after its instructions: the operator's style, the goal, how many turns the
    host has started toward it, and the end of the conversation. The goal comes before the conversation
    so the judge reads every line against it."""
    parts = [style] if style else []
    parts.append(f"The goal:\n{objective}")
    parts.append(f"Turns the host has started toward it: {turns} of at most {allowed}.")
    parts.append("\n\n".join(lines))
    return "\n\n".join(parts)


def _clean(value: Any, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit].strip() if not isinstance(value, (dict, list)) else ""


def _step(value: Any) -> str:
    # A next step may have lines of its own (a short list of what is missing); only the edges are trimmed.
    text = str(value or "").strip() if isinstance(value, str) else ""
    return text[:STEP_MAX].rstrip()


def parse(answer: str) -> Verdict | None:
    """The judge's answer as a verdict, or ``None`` when it is not one: no JSON object, an unknown
    verdict, or one missing what it needs. Nothing unreadable is guessed at — no verdict pauses the
    goal with that reason, which is always safe."""
    text = answer.strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    if fenced:
        text = fenced.group(1)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start : end + 1])
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    kind = str(data.get("verdict") or "").strip().lower()
    if kind == "continue":
        step = _step(data.get("next_step"))
        return Verdict("continue", next_step=step, progress=_clean(data.get("progress"), REASON_MAX)) if step else None
    if kind == "done":
        return Verdict("done", summary=_clean(data.get("summary"), SUMMARY_MAX))
    if kind == "impossible":
        reason = _clean(data.get("reason"), REASON_MAX)
        return Verdict("impossible", reason=reason) if reason else None
    if kind == "ask":
        question = _clean(data.get("question"), QUESTION_MAX)
        return Verdict("ask", question=question) if question else None
    return None


__all__ = ["INSTRUCTIONS", "OBJECTIVE_MAX", "PURPOSE", "TAIL_MESSAGES", "Option", "Verdict", "parse", "request"]
