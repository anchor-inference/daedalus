"""A chat's goal: ``/goal <objective>``, and the work goes on toward it until a judge finds it reached.

The operator sets a goal for one ordinary chat (``/goal`` in the composer or in the chat's Telegram
topic, or the app's goal strip). The objective goes in as their message and starts a turn; every turn
after it carries the goal in its turn context. When a turn ends, the judge of
:mod:`daedalus.host.goal_judge` reads the goal beside the end of the conversation, and its verdict is:

- ``continue``: the next step goes into the session as a turn marked as the goal's, and the run starts;
- ``done`` or ``impossible``: the goal ends with the judge's words, as a line in the conversation and a
  notification;
- ``ask``: a question in the session's side list, answered in the panel, a notification or Telegram.
  The answer goes in as the operator's words and the goal goes on from the turn it starts.

The judge is a model apart from the agent, as in Claude Code's and opencode's goals: the agent saying
it is finished is the claim the judge exists to check. Codex lets the agent declare its own goal done
with a tool; that would put a tool in every chat's prompt prefix and leave the verdict with the one
reader that most wants to stop.

The caps are safety stops, checked only when the judge would start another turn, so a goal reached on
its last allowed turn is still reported done: the turns the host starts by itself, the time since the
goal was set or resumed, what the session spent in that time, and a run of turns that called no tool
(an agent only talking is not getting nearer). A stopped goal is resumed with its caps afresh.

What still stops it and waits for the operator: a question of the agent's (the run parks and is not
finished), a call the policy held for approval (the turn ends with the request open; the operator's
Allow resumes the run, and that run's end is judged), a side question still open, a message queued for
the next turn. Stop pauses it, as do a failed run, a turn that ended without an answer, a turn that
read a stranger's reply (going on by itself would be an approval nobody gave), and a judge that could
not answer. Before the judge, the fixed check of :mod:`daedalus.host.turn_risk` reads the turn's tool
calls: a turn that did something risky is not judged at all, and the operator gets a choice — go on,
or go on and allow that kind of action for the rest of this goal.

Exactly once. A decision row is written before the judge is asked (one per run), and the key a
continuation or an answered choice is admitted under is written into it before the turn is submitted;
the turn goes in under that key as its input receipt, so a double tap, two fronts answering at once or
a retry finds the receipt instead of sending a second turn. After a restart, a decision caught in the
middle is closed, never replayed, and its goal is paused: the judge's verdict was never seen, and an
admission whose receipt did not get as far as a run is unknown — sending it again could be twice.

The cache. The judge is a request of its own and the continuation a user turn appended through
:meth:`SessionManager.submit` like the operator's, so the session's prefix is untouched; the goal rides
in the turn context at the end of each new message.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from contextlib import suppress
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from protocore.contracts.types import Message, MessageRole, TextBlock

from daedalus.extensions.notifications import Action, ActionConflict, ActionOutcome, ActionRefused, ActionRequest, Draft
from daedalus.host import goal_judge as judge
from daedalus.host import predict, turn_risk, user_style
from daedalus.host.notify_text import render
from daedalus.host.session_runner import NOT_OPERATOR_FACING

if TYPE_CHECKING:
    from aiogram.filters import CommandObject
    from aiogram.types import CallbackQuery
    from aiogram.types import Message as TelegramMessage

    from daedalus.app import Application
    from daedalus.host.session_runner import SessionManager, SessionState
    from daedalus.stores.staff import Ask

logger = logging.getLogger(__name__)

SERVICE = "session_goal"
"""The extension's key in ``app.extensions``."""

ORIGIN = "goal"
"""The origin of a turn the goal started: the transcript, the app and the judge's own reading name it."""

MARK_KEY = "daedalus.goal"
"""Transcript metadata on a message of the goal's: its ``kind`` (set, continue, resume, choice, answer)
and the goal it served; the operator's message that set the goal carries it too."""

EVENT_KEY = "daedalus.goal_event"
"""Transcript metadata on the host's line that a goal changed state, which the app draws in the conversation."""

JUDGED_ORIGINS = frozenset({"operator", ORIGIN, "side_questions", "core", "events"})
"""Runs whose end is judged: the operator's message, the goal's own turn, the operator's answers from
the side panel, the host resuming work after an outage, and the run an Allow or a finished job wakes
(origin ``events``). A schedule, a loop, a reminder or a page's report answers nobody waiting, and the
goal does not ride on it."""

STATUSES = ("active", "paused", "done", "impossible", "capped")
CLEAR_WORDS = frozenset({"clear", "off", "stop", "cancel"})
"""``/goal clear`` and the words the other tools accept for it, so a habit from one works here."""

JUDGE_TIMEOUT_SECONDS = 45
SETTLE_WAIT_SECONDS = 60
"""How long the judge waits for the finished run's housekeeping (its snapshot, the queue it drains)
before it looks: a message queued during the run starts the next one there, and the judge must see it."""
CALLBACK = "gl"
"""The Telegram callback prefix: ``gl:<decision id>:<option index>``."""
REF = "goal"
"""The notification request prefix: ``goal:<session id>:<decision id>``."""


class Refused(ValueError):
    """A goal request that cannot be taken: a session with a role of its own, an empty or overlong
    objective, a decision that is gone or already answered."""


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _allowances(option: dict[str, Any]) -> list[str]:
    """The kinds of risky action an option of a risk stop allows for the rest of the goal; none for any other option."""
    return [str(kind) for kind in option.get("allow") or [] if str(kind) in turn_risk.KINDS]


def _minutes_since(at: str) -> float:
    try:
        return (datetime.now(UTC) - datetime.fromisoformat(at)).total_seconds() / 60
    except ValueError:
        return 0.0


class SessionGoals:
    def __init__(self, app: Application) -> None:
        self.app = app
        manager = app.manager
        assert manager is not None
        self.manager: SessionManager = manager
        self._tasks: set[asyncio.Task[Any]] = set()
        self._admitting: dict[str, asyncio.Lock] = {}

    @property
    def config(self) -> Any:
        return self.app.config.goal

    def _lang(self) -> str:
        notifications = self.app.notifications
        return notifications.language() if notifications is not None else ""

    # -- who it is for --------------------------------------------------------------------------

    def ordinary(self, state: SessionState) -> bool:
        """Whether this is an ordinary chat: what the operator talks to, and nothing that works for
        someone else (staff, a subagent), leads others (an orchestrator, the main one), or lives in a
        window over another chat (a coach, a side question)."""
        manager = self.manager
        if manager.is_orchestrator(state) or manager.is_dispatcher(state) or manager.is_companion(state) or manager.is_atlas(state):
            return False
        if manager.is_staff(state) or manager.lives_in_window(state):
            return False
        return not any(state.metadata.get(key) for key in NOT_OPERATOR_FACING)

    # -- the row --------------------------------------------------------------------------------

    async def get(self, session_id: str) -> dict[str, Any] | None:
        row = await self.manager.db.fetchone("SELECT * FROM session_goals WHERE session_id = ?", (session_id,))
        return dict(row) if row is not None else None

    async def _changed(self, sql: str, params: tuple[Any, ...]) -> int:
        """Run one update and say how many rows it changed: the guarded updates below are the claims
        that make two pauses, two resumes or a pause racing an end act once."""
        async with self.manager.db.transaction() as conn:
            cursor = await conn.execute(sql, params)
            changed = cursor.rowcount
            await cursor.close()
        return int(changed)

    async def spent(self, goal: dict[str, Any]) -> float:
        """What the session's calls cost since the goal was set or resumed, its judge's included."""
        row = await self.manager.db.fetchone(
            "SELECT coalesce(sum(cost_usd), 0) AS spent FROM usage_events WHERE session_id = ? AND at >= ?", (goal["session_id"], goal["started_at"]),
        )
        return float(row["spent"]) if row is not None else 0.0

    async def view(self, session_id: str, state: SessionState | None = None) -> dict[str, Any] | None:
        """The goal as the app draws it, or ``None`` when the session has none. ``waiting`` is set while
        an active goal is held by something only the operator can answer, ``working`` while a turn runs."""
        goal = await self.get(session_id)
        if goal is None:
            return None
        state = state or await self.manager.get_state(session_id)
        waiting = working = False
        if goal["status"] == "active" and state is not None:
            working = bool(state.running)
            waiting = await self._waits_for_operator(state)
        return {
            "id": goal["id"],
            "objective": goal["objective"],
            "status": goal["status"],
            "note": goal["note"],
            "turns": int(goal["turns"]),
            "max_turns": self.config.max_turns,
            "max_minutes": self.config.max_minutes,
            "usd_cap": self.config.usd_per_goal,
            "spent_usd": round(await self.spent(goal), 4),
            "started_at": goal["started_at"],
            "created_at": goal["created_at"],
            "ended_at": goal["ended_at"],
            "waiting": waiting,
            "working": working,
        }

    async def _waits_for_operator(self, state: SessionState) -> bool:
        if state.pending is not None or state.metadata.get("policy_pending"):
            return True
        return bool(await self.manager.asks.of_session(state.session.id))

    async def _publish(self, session_id: str, status: str, via: str) -> None:
        with suppress(Exception):
            await self.manager.bus.publish("session.goal", {"status": status, "via": via}, session_id=session_id)

    async def _event(self, session_id: str, event: str, goal: dict[str, Any], note: str = "") -> None:
        """The line in the conversation that says what became of the goal. A system row of the
        transcript, which the model never reads: the agent hears of its goal in the turn context."""
        text = render(f"goal.event.{event}", self._lang(), objective=goal["objective"][:200], note=note)
        payload = {"event": event, "goal": goal["id"], "objective": goal["objective"], "note": note, "turns": int(goal.get("turns") or 0)}
        with suppress(Exception):
            await self.manager.sessions.append_transcript(session_id, [Message(role=MessageRole.system, content_blocks=[TextBlock(text=text)], metadata={EVENT_KEY: payload})])

    # -- what the operator does -----------------------------------------------------------------

    async def set(self, session_id: str, objective: str, *, via: str) -> dict[str, Any]:
        """Set the session's goal, replacing any other, and send the objective as the operator's message:
        it starts a turn now, or waits for the end of the one under way."""
        state = await self.manager.get_state(session_id)
        if state is None:
            raise KeyError(session_id)
        if not self.ordinary(state):
            raise Refused("a goal is for ordinary chats; this session has a role of its own")
        objective = objective.strip()
        if not objective:
            raise Refused("the goal is empty: /goal <what should be true when the work is done>")
        if len(objective) > judge.OBJECTIVE_MAX:
            raise Refused(f"the goal is {len(objective)} characters; at most {judge.OBJECTIVE_MAX}")
        await self._withdraw_open(session_id, "a new goal was set")
        goal_id = uuid.uuid4().hex[:16]
        now = _now()
        await self.manager.db.execute(
            "INSERT INTO session_goals(session_id, id, objective, status, note, turns, quiet_turns, since_seq, started_at, created_at, updated_at, ended_at) "
            "VALUES (?, ?, ?, 'active', '', 0, 0, ?, ?, ?, ?, NULL) ON CONFLICT(session_id) DO UPDATE SET id = excluded.id, objective = excluded.objective, "
            "status = 'active', note = '', turns = 0, quiet_turns = 0, since_seq = excluded.since_seq, started_at = excluded.started_at, "
            "created_at = excluded.created_at, updated_at = excluded.updated_at, ended_at = NULL",
            (session_id, goal_id, objective, await self._last_seq(session_id), now, now, now),
        )
        await self._publish(session_id, "active", via)
        # The operator's own words, so their origin is theirs: the judge and the style profile read
        # them as what the operator said, and the mark only labels the bubble.
        await self.manager.submit(session_id, objective, follow_up=True, as_answer=False, via=via, goal={"kind": "set", "goal": goal_id})
        return await self.view(session_id) or {}

    async def clear(self, session_id: str, *, via: str) -> bool:
        """Take the goal away; the turn under way, if any, finishes as an ordinary one. False when there was none."""
        goal = await self.get(session_id)
        if goal is None:
            return False
        await self.manager.db.execute("DELETE FROM session_goals WHERE session_id = ? AND id = ?", (session_id, goal["id"]))
        await self._withdraw_open(session_id, "the goal was cleared")
        await self._event(session_id, "cleared", goal)
        await self._publish(session_id, "cleared", via)
        return True

    async def pause(self, session_id: str, reason: str = "", *, via: str) -> bool:
        """Hold an active goal: nothing more is started for it until it is resumed. ``reason`` is the
        host's; none means the operator paused it. False when it was not active."""
        reason = reason or render("goal.why.operator", self._lang())
        goal = await self.get(session_id)
        if goal is None:
            return False
        if not await self._changed(
            "UPDATE session_goals SET status = 'paused', note = ?, updated_at = ? WHERE session_id = ? AND id = ? AND status = 'active'",
            (reason[:500], _now(), session_id, goal["id"]),
        ):
            return False
        await self._withdraw_open(session_id, "the goal was paused")
        await self._event(session_id, "paused", goal, reason)
        await self._publish(session_id, "paused", via)
        return True

    async def resume(self, session_id: str, *, via: str) -> bool:
        """Make a paused, stopped or ended goal active again with its caps afresh, and start a turn
        toward it when nothing else is going. False when there is no goal or it is active already.

        The update is the claim: of two resumes at once, one finds the goal no longer held and sends nothing."""
        goal = await self.get(session_id)
        if goal is None:
            return False
        now = _now()
        if not await self._changed(
            "UPDATE session_goals SET status = 'active', note = '', turns = 0, quiet_turns = 0, started_at = ?, updated_at = ?, ended_at = NULL "
            "WHERE session_id = ? AND id = ? AND status != 'active'",
            (now, now, session_id, goal["id"]),
        ):
            return False
        await self._event(session_id, "resumed", goal)
        await self._publish(session_id, "active", via)
        state = await self.manager.get_state(session_id)
        if state is not None and not await self._blocked(state):
            await self.manager.submit(
                session_id, render("goal.resume_step", self._lang()), follow_up=True, as_answer=False, origin=ORIGIN, via=via,
                client_message_id=f"{REF}:{goal['id']}:resume:{now}", goal={"kind": "resume", "goal": goal["id"]},
            )
        return True

    async def command(self, session_id: str, args: str, *, via: str) -> str:
        """``/goal`` as every front runs it: no argument shows the goal, ``pause``, ``resume`` and
        ``clear`` act on it, and anything else is a new goal."""
        word = args.strip()
        lower = word.lower()
        if not word:
            return await self.describe(session_id)
        if lower in CLEAR_WORDS:
            return "Goal cleared." if await self.clear(session_id, via=via) else "This chat has no goal."
        if lower == "pause":
            return "Goal paused: /goal resume goes on." if await self.pause(session_id, via=via) else "No active goal to pause."
        if lower == "resume":
            return "Goal resumed." if await self.resume(session_id, via=via) else "No paused or finished goal to resume."
        view = await self.set(session_id, word, via=via)
        return f"🎯 Goal set. The work goes on until it is reached, at most {view.get('max_turns')} turns by itself. /goal shows it, /goal clear ends it."

    async def describe(self, session_id: str) -> str:
        view = await self.view(session_id)
        if view is None:
            return "No goal. /goal <objective> sets one: the agent keeps working until a judge finds it reached."
        status = "waiting for you" if view["waiting"] else view["status"]
        lines = [
            f"🎯 Goal ({status}): {view['objective']}",
            f"Turns {view['turns']} of {view['max_turns']} · {round(_minutes_since(view['started_at']))} of {view['max_minutes']} min"
            + (f" · ${view['spent_usd']:.2f} of ${view['usd_cap']:.2f}" if view["usd_cap"] else ""),
        ]
        if view["note"]:
            lines.append(view["note"])
        lines.append("/goal pause · /goal resume · /goal clear")
        return "\n".join(lines)

    # -- when a run ends ------------------------------------------------------------------------

    async def on_run_finished(self, session_id: str, run_id: str, status: str) -> None:
        """Judge a run that answered, off the settling path: the judge is a model call of seconds, and the
        rest of the run's housekeeping (and the app's "saving" mark) must not wait for it."""
        goal = await self.get(session_id)
        if goal is None or goal["status"] != "active":
            return
        state = await self.manager.get_state(session_id)
        if state is None:
            return
        if status == "cancelled":
            await self.pause(session_id, render("goal.why.stopped", self._lang()), via="run")
            return
        if status == "failed":
            await self.pause(session_id, render("goal.why.failed", self._lang(), error=f": {error[:200]}" if (error := state.last_error_message or state.last_error_kind) else ""), via="run")
            return
        if status != "completed" or state.run_origin not in JUDGED_ORIGINS:
            return
        if self.manager.touched(session_id) is not None:
            # A stranger's reply was read in this run. A judge that sends the next step by itself would be
            # an approval nobody gave, and it would be judging words written for it to read.
            await self.pause(session_id, render("goal.why.touched", self._lang()), via="run")
            return
        if state.last_outcome is not None or state.run_cause is not None:
            await self.pause(session_id, render("goal.why.no_answer", self._lang()), via="run")
            return
        task = asyncio.create_task(self.judge(session_id, run_id), name=f"goal:{session_id}")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def on_run_started(self, session_id: str, run_id: str) -> None:
        """The operator wrote: whatever the goal still asks in this session is about a moment that has
        passed, so it is taken back rather than answered into the new turn."""
        state = await self.manager.get_state(session_id)
        if state is not None and state.run_origin == "operator":
            await self._withdraw_open(session_id, "the operator wrote a newer message")

    async def turn_line(self, state: SessionState) -> str:
        """The goal in the turn context of every turn while it is active, so the agent knows what it works
        toward whoever wrote the message — the operator, the judge's step, an answer."""
        goal = await self.get(state.session.id)
        if goal is None or goal["status"] != "active":
            return ""
        return (
            f"- The operator set a goal for this chat with /goal: {json.dumps(goal['objective'], ensure_ascii=False)}. "
            f"After each turn a judge reads the conversation and, while the goal is not reached, the host starts the next "
            f"turn by itself with the judge's step (turn {int(goal['turns'])} of at most {self.config.max_turns}). Work toward it; "
            "show what proves it reached (tests run, output checked) rather than saying so, and say plainly when it cannot be reached and why."
        )

    async def _blocked(self, state: SessionState) -> str:
        """Why the goal may not go on in this session now, or ``""``."""
        if state.running or state.pending is not None or state.compacting is not None:
            return "busy"
        queued = await self.manager.live.load(state.session.id)
        if queued.get("follow_up") or queued.get("steer"):
            return "queued"
        if state.metadata.get("policy_pending"):
            # A call waits for the operator's Allow; going on past it would decide for them. Their answer
            # resumes the run, and that run's end is judged.
            return "approval"
        if await self.manager.asks.of_session(state.session.id):
            # A side question or a question of the goal's still waits: the operator owes an answer, and
            # going on past it would decide for them what they were asked.
            return "question"
        return ""

    async def _last_seq(self, session_id: str) -> int:
        row = await self.manager.db.fetchone("SELECT coalesce(max(seq), 0) AS last FROM transcript WHERE session_id = ?", (session_id,))
        return int(row["last"]) if row is not None else 0

    async def allowed(self, session_id: str, since: int) -> set[str]:
        """The kinds of risky action the operator allowed for this goal: every continuation they sent
        since it was set names the kinds its button allowed."""
        rows = await self.manager.db.fetchall(
            "SELECT json_extract(message, '$.metadata.\"daedalus.goal\".allow') AS allow FROM transcript WHERE session_id = ? AND seq > ? "
            "AND json_extract(message, '$.role') = 'user' AND json_extract(message, '$.metadata.\"daedalus.goal\".allow') IS NOT NULL",
            (session_id, since),
        )
        kinds: set[str] = set()
        for row in rows:
            with suppress(ValueError, TypeError):
                kinds.update(str(kind) for kind in json.loads(row["allow"]))
        return kinds

    async def risk(self, state: SessionState, run_id: str, goal: dict[str, Any]) -> tuple[list[turn_risk.Finding], turn_risk.Digest, int]:
        """What the fixed check finds in this run's tool calls, past what this goal already allowed, and how many calls the run made."""
        session_id = state.session.id
        since = int(goal["since_seq"])
        calls = turn_risk.turn_calls(await turn_risk.run_messages(self.manager.db, session_id, run_id, since=since))
        settings = self.app.config.goal_risk
        if not settings.enabled:
            return [], turn_risk.Digest([], 0, 0), len(calls)
        try:
            started: datetime | None = datetime.fromisoformat(str(goal["created_at"]))
        except ValueError:
            started = None
        scope = turn_risk.Scope(work_dir=str(self.manager.work_dir(state)), started=started, config=settings)
        findings = await turn_risk.check(calls, scope, allowed=await self.allowed(session_id, since))
        return findings, turn_risk.digest(calls, scope), len(calls)

    async def _open_decision(self, session_id: str, goal_id: str, run_id: str) -> tuple[str, int] | None:
        """Write the run's one decision row; ``None`` when the run was decided already (a callback delivered twice)."""
        anchor = await self._last_seq(session_id)
        decision_id = uuid.uuid4().hex[:16]
        now = _now()
        async with self.manager.db.transaction() as conn:
            cursor = await conn.execute(
                "INSERT INTO goal_decisions(id, session_id, goal_id, run_id, anchor_seq, state, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, 'judging', ?, ?) ON CONFLICT(session_id, run_id) DO NOTHING",
                (decision_id, session_id, goal_id, run_id, anchor, now, now),
            )
            created = cursor.rowcount > 0
            await cursor.close()
        return (decision_id, anchor) if created else None

    async def _stop_for_risk(self, state: SessionState, goal: dict[str, Any], run_id: str, findings: list[turn_risk.Finding], digest: turn_risk.Digest) -> str:
        """Ask the operator before the work goes on after a risky run: go on, or go on and allow its kinds."""
        opened = await self._open_decision(state.session.id, goal["id"], run_id)
        if opened is None:
            return "skipped:judged"
        decision_id, _anchor = opened
        lang = self._lang()
        kinds = list(dict.fromkeys(f.kind for f in findings))
        text = turn_risk.stop_text(findings, digest, lang)
        step = render("risk.go_on", lang)
        verdict = judge.Verdict("choice", reason=text, options=(
            judge.Option(render("goal.continue", lang), step), judge.Option(render("risk.allow", lang), step),
        ))
        detail = verdict.detail()
        detail["options"][1]["allow"] = kinds
        detail["risk"] = {"findings": [f.as_dict() for f in findings], "digest": digest.as_dict()}
        await self._ask(state, decision_id, verdict, title=render("risk.title", lang, title=state.session.title), detail=detail)
        return "risk"

    async def judge(self, session_id: str, run_id: str) -> str:
        """Ask the judge about a finished run and act on its verdict; returns what happened, for the log
        and the tests: the verdict acted on, ``risk`` when the fixed check stopped the work before any
        judge was asked, ``paused:<why>``, ``capped:<which>``, or ``skipped:<reason>``."""
        manager = self.manager
        state = await manager.get_state(session_id)
        if state is None:
            return "skipped:gone"
        housekeeping = state.housekeeping
        if housekeeping is not None and housekeeping is not asyncio.current_task():
            with suppress(Exception):
                await asyncio.wait_for(asyncio.shield(housekeeping), SETTLE_WAIT_SECONDS)
        goal = await self.get(session_id)
        if goal is None or goal["status"] != "active":
            return "skipped:inactive"
        blocked = await self._blocked(state)
        if blocked:
            return f"skipped:{blocked}"
        lang = self._lang()
        # Before the model: a risky turn stops the work whether or not a judge could be asked, and the
        # stop must not depend on what a model makes of the turn.
        try:
            findings, digest, calls = await self.risk(state, run_id, goal)
        except Exception:  # noqa: BLE001 — an unchecked turn is not continued
            logger.exception("the risk check of %s's run %s failed", session_id, run_id)
            await self.pause(session_id, render("goal.why.unchecked", lang), via="judge")
            return "paused:unchecked"
        if findings:
            return await self._stop_for_risk(state, goal, run_id, findings, digest)
        preset = predict.helper_preset(manager, self.config.preset)
        try:
            provider, _model = manager.providers.rungs_for(manager.config, preset or None)[0] if preset else (None, None)
        except Exception:  # noqa: BLE001 — no model to judge with pauses the goal with that reason
            provider = None
        if provider is None:
            await self.pause(session_id, render("goal.why.no_model", lang), via="judge")
            return "paused:no_model"
        free = manager.provider_costs_nothing(provider.endpoint.id, _model)
        if not free and (manager.budget_exceeded() or await predict.spent_today(manager.db, judge.PURPOSE) >= self.config.usd_per_day):
            await self.pause(session_id, render("goal.why.allowance", lang), via="judge")
            return "paused:allowance"
        opened = await self._open_decision(session_id, goal["id"], run_id)
        if opened is None:
            return "skipped:judged"  # this run was judged already (a callback delivered twice)
        decision_id, anchor = opened
        lines = await predict.conversation_lines(manager, session_id, tail=judge.TAIL_MESSAGES)
        # A private chat is handed nothing learned from the other chats, the judge's view of it included.
        style = "" if manager.is_private(session_id) else user_style.context_block((await user_style.load(manager.db)).summary)
        try:
            answer = await asyncio.wait_for(
                manager.small_model(
                    judge.request(goal["objective"], lines, style=style, turns=int(goal["turns"]), allowed=self.config.max_turns), preset,
                    purpose=judge.PURPOSE, session_id=session_id, max_tokens=judge.MAX_TOKENS, temperature=0.0, instructions=judge.INSTRUCTIONS,
                    effort=self.config.effort,
                ),
                timeout=JUDGE_TIMEOUT_SECONDS,
            )
        except Exception as exc:  # noqa: BLE001 — no verdict pauses the goal, which is always safe
            logger.info("the goal's judge could not judge session %s: %s", session_id, exc)
            await self._settle(decision_id, "skipped", reason="the judge failed")
            await self.pause(session_id, render("goal.why.judge_failed", lang), via="judge")
            return "paused:judge_failed"
        verdict = judge.parse(answer)
        if verdict is None:
            logger.info("the goal's judge gave no verdict for session %s: %.200s", session_id, answer)
            await self._settle(decision_id, "skipped", reason="the judge's answer was not a verdict")
            await self.pause(session_id, render("goal.why.judge_failed", lang), via="judge")
            return "paused:unreadable"
        # The judge took seconds. What it judged must still be the session and the goal as they are now.
        state = await manager.get_state(session_id)
        now_goal = await self.get(session_id)
        blocked = "gone" if state is None else await self._blocked(state)
        if not blocked and (now_goal is None or now_goal["id"] != goal["id"] or now_goal["status"] != "active"):
            blocked = "inactive"
        if not blocked and await self._last_seq(session_id) != anchor:
            blocked = "newer"
        if blocked:
            await self._settle(decision_id, "skipped", verdict=verdict.kind, reason=f"changed while judging: {blocked}", detail=verdict.detail())
            return f"skipped:{blocked}"
        assert state is not None and now_goal is not None
        if verdict.kind == "continue":
            return await self._continue(state, now_goal, decision_id, verdict, quiet=calls == 0 and state.run_origin == ORIGIN)
        if verdict.kind in ("done", "impossible"):
            await self._settle(decision_id, "settled", verdict=verdict.kind, detail=verdict.detail())
            await self._end(state, now_goal, verdict.kind, verdict.summary if verdict.kind == "done" else verdict.reason)
            return verdict.kind
        await self._ask(state, decision_id, verdict)
        return verdict.kind

    async def _cap(self, state: SessionState, goal: dict[str, Any], quiet: bool) -> str:
        """Which cap stops the goal before another turn, or ``""``."""
        settings = self.config
        if int(goal["turns"]) >= settings.max_turns:
            return "turns"
        if _minutes_since(str(goal["started_at"])) >= settings.max_minutes:
            return "time"
        if quiet and int(goal["quiet_turns"]) + 1 >= settings.stall_turns:
            return "stalled"
        provider, model = await self._session_model(state.session.id)
        if not self.manager.provider_costs_nothing(provider, model):
            if self.manager.budget_exceeded():
                return "budget"
            if settings.usd_per_goal and await self.spent(goal) >= settings.usd_per_goal:
                return "spend"
        return ""

    async def _continue(self, state: SessionState, goal: dict[str, Any], decision_id: str, verdict: judge.Verdict, *, quiet: bool) -> str:
        session_id = state.session.id
        cap = await self._cap(state, goal, quiet)
        if cap:
            await self._settle(decision_id, "settled", verdict="continue", reason=f"capped: {cap}", detail=verdict.detail())
            lang = self._lang()
            note = render(f"goal.cap.{cap}", lang, turns=int(goal["turns"]), max_turns=self.config.max_turns, minutes=self.config.max_minutes,
                          usd=f"{self.config.usd_per_goal:.2f}", stall=self.config.stall_turns)
            if verdict.next_step:
                note = f"{note} {render('goal.cap.next', lang, step=verdict.next_step[:300])}"
            await self._end(state, goal, "capped", note)
            return f"capped:{cap}"
        await self.manager.db.execute(
            "UPDATE session_goals SET turns = turns + 1, quiet_turns = ?, note = ?, updated_at = ? WHERE session_id = ? AND id = ? AND status = 'active'",
            (int(goal["quiet_turns"]) + 1 if quiet else 0, verdict.progress, _now(), session_id, goal["id"]),
        )
        await self._settle(decision_id, "admitting", verdict="continue", detail=verdict.detail())
        outcome = await self._admit(decision_id, session_id, verdict.next_step, kind="continue", via=ORIGIN, goal_id=goal["id"], turn=int(goal["turns"]) + 1)
        await self._publish(session_id, "active", ORIGIN)
        return "continue" if not outcome else f"skipped:{outcome}"

    async def _end(self, state: SessionState, goal: dict[str, Any], status: str, note: str) -> None:
        """The goal is over — reached, out of reach or stopped at a cap: its row says so, the conversation
        has the line, and the operator gets a notification."""
        session_id = state.session.id
        now = _now()
        if not await self._changed(
            "UPDATE session_goals SET status = ?, note = ?, updated_at = ?, ended_at = ? WHERE session_id = ? AND id = ? AND status = 'active'",
            (status, note[:600], now, now, session_id, goal["id"]),
        ):
            return  # paused, cleared or replaced while the judge thought: that word stands
        await self._event(session_id, status, goal, note)
        await self._publish(session_id, status, "judge")
        notifications = self.app.notifications
        if notifications is None:
            return
        # Under the finished run's own key: its "Finished" line, if there is one, becomes this one
        # rather than a second entry about the same moment.
        await notifications.post(Draft(
            "run_finished", render(f"goal.note.{status}", self._lang(), title=state.session.title), note, kind="goal",
            tone="ok" if status == "done" else "warning", session_id=session_id,
            project_id=state.project.id if state.project is not None else None,
            link=f"/app/agents/{session_id}", dedupe_key=f"run:{session_id}", source=REF,
        ))

    async def _session_model(self, session_id: str) -> tuple[str | None, str | None]:
        """The provider and model the session's next run would use, as ``submit`` reads them."""
        try:
            rungs, _ = self.manager.resolve_model(await self.manager.live.load(session_id))
            return (rungs[0][0].endpoint.id, rungs[0][1]) if rungs else (None, None)
        except Exception:  # noqa: BLE001 — unknown counts as paid
            return None, None

    async def _settle(self, decision_id: str, state: str, *, verdict: str = "", reason: str = "", detail: dict[str, Any] | None = None,
                      ask_id: str | None = None) -> None:
        sets = ["state = ?", "updated_at = ?"]
        params: list[Any] = [state, _now()]
        if verdict:
            sets.append("verdict = ?")
            params.append(verdict)
        if reason:
            sets.append("reason = ?")
            params.append(reason[:500])
        if detail is not None:
            sets.append("detail_json = ?")
            params.append(json.dumps(detail, ensure_ascii=False))
        if ask_id is not None:
            sets.append("ask_id = ?")
            params.append(ask_id)
        await self.manager.db.execute(f"UPDATE goal_decisions SET {', '.join(sets)} WHERE id = ?", (*params, decision_id))  # noqa: S608 — fixed column names

    async def decision(self, decision_id: str) -> dict[str, Any] | None:
        row = await self.manager.db.fetchone("SELECT * FROM goal_decisions WHERE id = ?", (decision_id,))
        if row is None:
            return None
        found = dict(row)
        try:
            found["detail"] = json.loads(found.pop("detail_json") or "{}")
        except ValueError:
            found["detail"] = {}
        return found

    # -- asking the operator --------------------------------------------------------------------

    async def _ask(self, state: SessionState, decision_id: str, verdict: judge.Verdict, *, title: str = "",
                   detail: dict[str, Any] | None = None) -> None:
        """A question in the session's list; for a choice, with its labels as options, a notification
        with a button each, and the same buttons in the session's Telegram topic. ``detail`` is what the
        decision row keeps when it is more than the verdict (the risk stop's allowances)."""
        manager = self.manager
        session_id = state.session.id
        labels = [option.label for option in verdict.options]
        text = verdict.question if verdict.kind == "ask" else verdict.reason
        ask = await manager.asks.open(
            None, origin="session", kind="question", text=text, routed_to="operator",
            detail={"options": labels, "goal": decision_id}, session_id=session_id,
        )
        await self._settle(decision_id, "asking", verdict=verdict.kind, detail=detail if detail is not None else verdict.detail(), ask_id=ask.id)
        with suppress(Exception):
            await manager.bus.publish("ask.side", {"change": "opened", "ask_ids": [ask.id]}, session_id=session_id)
        await self._publish(session_id, "active", "judge")
        lang = self._lang()
        title = title or render("goal.ask", lang, title=state.session.title)
        telegram = await self._telegram_buttons(state, decision_id, f"{title}\n\n{text}", labels)
        notifications = self.app.notifications
        if notifications is None:
            return
        actions = tuple(Action(f"opt:{index}", label, "primary" if index == 0 else "default", quick=True) for index, label in enumerate(labels))
        await notifications.post(Draft(
            "question", title, text, kind="goal", session_id=session_id,
            project_id=state.project.id if state.project is not None else None, link=f"/app/agents/{session_id}",
            actions=(*actions, Action("open", render("open", lang), "ghost")),
            request_ref=f"{REF}:{session_id}:{decision_id}" if labels else None, dedupe_key=f"{REF}:{session_id}:{decision_id}",
            source=REF, handled=frozenset({"telegram"}) if telegram else frozenset(),
        ))

    async def _telegram_buttons(self, state: SessionState, decision_id: str, text: str, labels: list[str]) -> bool:
        """The question in the session's topic, with a button per option; whether it was sent there."""
        front = getattr(self.app, "front", None)
        if front is None or state.metadata.get("telegram_detached"):
            return False
        try:
            outbox = await front.outbox_for_session(state.session.id)
            if outbox is None:
                return False
            rows = [[(label, f"{CALLBACK}:{decision_id}:{index}")] for index, label in enumerate(labels)]
            message_id = await front.post(outbox, text, rows or None)
        except Exception:  # noqa: BLE001 — the question waits in the app either way
            logger.warning("the goal could not put its question for %s in Telegram", state.session.id, exc_info=True)
            return False
        found = await self.decision(decision_id)
        if found is not None:
            detail = {**found["detail"], "telegram": {"chat_id": outbox.chat_id, "message_id": message_id}}
            await self.manager.db.execute("UPDATE goal_decisions SET detail_json = ? WHERE id = ?", (json.dumps(detail, ensure_ascii=False), decision_id))
        return True

    # -- admitting a turn, exactly once ---------------------------------------------------------

    async def _admit(self, decision_id: str, session_id: str, text: str, *, kind: str, via: str, goal_id: str, label: str = "", question: str = "",
                     origin: str = ORIGIN, allow: list[str] | None = None, turn: int = 0) -> str:
        """Send one turn for a decision; ``""`` when it went in (now or by an earlier call), or why not.

        The key is claimed in the decision row first, by the one caller whose update finds it empty;
        every later caller sees it taken and sends nothing. The turn then goes in under the same key
        as its input receipt, which is what makes a retry of this very call — a lost acknowledgement,
        a restart between the claim and the run — find the turn already placed."""
        key = f"{REF}:{decision_id}"
        async with self._admitting.setdefault(decision_id, asyncio.Lock()):
            async with self.manager.db.transaction() as conn:
                cursor = await conn.execute(
                    "UPDATE goal_decisions SET admission_key = ?, state = 'admitting', updated_at = ? WHERE id = ? AND admission_key IS NULL",
                    (key, _now(), decision_id),
                )
                claimed = cursor.rowcount > 0
                await cursor.close()
            if not claimed:
                return "taken"
            mark: dict[str, Any] = {"kind": kind, "goal": goal_id, "decision": decision_id}
            if turn:
                mark["turn"] = turn
            if label:
                mark["label"] = label
            if question:
                mark["question"] = question
            if allow:
                mark["allow"] = list(allow)
            try:
                await self.manager.submit(
                    session_id, text, as_answer=False, follow_up=True, origin=origin, client_message_id=key, via=via, goal=mark,
                    operator_words=[text] if origin == "operator" else None,
                )
            except Exception as exc:  # noqa: BLE001 — the turn did not go in; the decision says why
                logger.warning("the goal could not send its turn into %s", session_id, exc_info=True)
                await self._settle(decision_id, "closed", reason=f"not sent: {exc}")
                return "failed"
            await self._settle(decision_id, "admitted")
        self._admitting.pop(decision_id, None)
        return ""

    async def choose(self, decision_id: str, index: int, *, via: str) -> str:
        """A tap on an option of a choice, from Telegram or a notification: close the question as the
        operator's answer (the first answer wins, from wherever it came) and send that option's step."""
        found = await self.decision(decision_id)
        if found is None or found["verdict"] != "choice" or not found["ask_id"]:
            raise Refused("this choice is gone")
        options = found["detail"].get("options") or []
        if not 0 <= index < len(options):
            raise Refused("that option is not one of this choice's")
        label = str(options[index].get("label") or "")
        if not await self.manager.asks.resolve(str(found["ask_id"]), "operator", {"selected": [label], "via": via}):
            raise ActionConflict(render("taken", self._lang()))
        await self._announce(found, "answered")
        outcome = await self._admit(decision_id, str(found["session_id"]), str(options[index].get("next_step") or ""), kind="choice", via=via,
                                    goal_id=str(found["goal_id"]), label=label, allow=_allowances(options[index]))
        await self._close_elsewhere(found, render("goal.chosen", self._lang(), label=label), via=via)
        if outcome == "failed":
            raise Refused("the turn could not be sent; see the session")
        return label

    async def answered(self, ask: Ask, *, via: str) -> str:
        """A question of the goal's answered in the side panel (the row already closed by that answer):
        a chosen option sends its step; words of the operator's own go in as their message, with the
        question quoted so the agent knows what they answer. Returns the error text, ``""`` when sent."""
        decision_id = str(ask.detail.get("goal") or "")
        found = await self.decision(decision_id)
        if found is None or str(found["session_id"]) != str(ask.session_id):
            return "this question of the goal's is gone"
        resolution = ask.resolution
        selected = [str(s) for s in resolution.get("selected") or []]
        options = found["detail"].get("options") or []
        chosen = next((o for o in options if selected and o.get("label") == selected[0]), None)
        session_id = str(found["session_id"])
        goal_id = str(found["goal_id"])
        if chosen is not None:
            note = str(resolution.get("note") or "").strip()
            step = str(chosen.get("next_step") or "") + (f"\n\n{note}" if note else "")
            outcome = await self._admit(decision_id, session_id, step, kind="choice", via=via, goal_id=goal_id, label=str(chosen.get("label") or ""),
                                        allow=_allowances(chosen))
            words = render("goal.chosen", self._lang(), label=str(chosen.get("label") or ""))
        else:
            words = str(resolution.get("text") or "").strip()
            question = ask.text.split("\n\n", 1)[0].strip()
            outcome = await self._admit(decision_id, session_id, words, kind="answer", via=via, goal_id=goal_id, question=question, origin="operator")
        await self._close_elsewhere(found, words, via=via)
        return "" if outcome in ("", "taken") else "the answer could not be sent; see the session"

    async def _close_elsewhere(self, found: dict[str, Any], words: str, *, via: str) -> None:
        """An answered decision stops asking everywhere it asked: the notification's buttons and the
        Telegram message's."""
        notifications = self.app.notifications
        if notifications is not None:
            with suppress(Exception):
                await notifications.resolve(f"{REF}:{found['session_id']}:{found['id']}", words, via=via)
        sent = found["detail"].get("telegram") or {}
        front = getattr(self.app, "front", None)
        if front is not None and sent.get("message_id"):
            with suppress(Exception):
                await front.edit_post(int(sent["chat_id"]), int(sent["message_id"]), f"{found['detail'].get('reason') or found['detail'].get('question') or ''}\n\n→ {words}".strip())

    async def _announce(self, found: dict[str, Any], change: str) -> None:
        with suppress(Exception):
            await self.manager.bus.publish("ask.side", {"change": change, "ask_ids": [found["ask_id"]]}, session_id=str(found["session_id"]))

    async def _withdraw_open(self, session_id: str, why: str) -> None:
        rows = await self.manager.db.fetchall("SELECT id FROM goal_decisions WHERE session_id = ? AND state = 'asking'", (session_id,))
        for row in rows:
            found = await self.decision(str(row["id"]))
            if found is None or not found["ask_id"]:
                continue
            if await self.manager.asks.resolve(str(found["ask_id"]), "system", {"closed": why, "via": "withdrawn", "by": "goal"}):
                await self._announce(found, "withdrawn")
                await self._close_elsewhere(found, why, via="goal")
            await self._settle(str(found["id"]), "closed", reason=why)

    # -- the fronts' buttons and commands -------------------------------------------------------

    async def resolve_action(self, request: ActionRequest) -> ActionOutcome:
        """A notification's option button: ``opt:<index>`` on ``goal:<session>:<decision>``."""
        if not request.action.startswith("opt:") or not request.action[4:].isdigit():
            raise ActionRefused(f"this notification offers no {request.action!r}")
        found = await self.decision(request.target)
        if found is None or str(found["session_id"]) != request.scope:
            raise ActionRefused("this choice is gone")
        try:
            label = await self.choose(request.target, int(request.action[4:]), via=request.via)
        except Refused as exc:
            raise ActionRefused(str(exc)) from None
        return ActionOutcome(render("goal.chosen", self._lang(), label=label))

    async def on_telegram(self, query: CallbackQuery, data: list[str]) -> None:
        if len(data) != 3 or not data[2].isdigit():
            await query.answer("stale button")
            return
        try:
            label = await self.choose(data[1], int(data[2]), via="telegram")
        except ActionConflict as exc:
            await query.answer(str(exc.resolution)[:200])
            return
        except Refused as exc:
            await query.answer(str(exc)[:200])
            return
        await query.answer(render("goal.chosen", self._lang(), label=label)[:200])

    async def on_telegram_command(self, message: TelegramMessage, command: CommandObject) -> None:
        """``/goal`` typed in a session's topic or the private chat: the same command the app runs."""
        front = getattr(self.app, "front", None)
        if front is None:
            return
        state = await front._session_for_message(message)  # noqa: SLF001 — the front's own way from a chat message to its session
        if state is None:
            await message.answer("Use /goal inside a session topic (or the private chat).")
            return
        try:
            text = await self.command(state.session.id, command.args or "", via="telegram")
        except Refused as exc:
            text = str(exc)
        await message.answer(text[:4000])

    # -- a restart ------------------------------------------------------------------------------

    async def recover(self) -> None:
        """Close what a restart caught in the middle, never replaying it: a judge whose verdict nobody
        saw, and an admission that did not get as far as a run (its receipt says how far it got). The
        goal of a decision closed so is paused, since nothing else would start its next turn."""
        db = self.manager.db
        now = _now()
        caught = [str(row["session_id"]) for row in await db.fetchall("SELECT session_id FROM goal_decisions WHERE state = 'judging'")]
        await db.execute(
            "UPDATE goal_decisions SET state = 'abandoned', reason = 'the host restarted while judging', updated_at = ? WHERE state = 'judging'", (now,),
        )
        for row in await db.fetchall("SELECT id, session_id, admission_key FROM goal_decisions WHERE state = 'admitting'"):
            receipt = await self.manager.live.receipt(str(row["session_id"]), str(row["admission_key"] or "")) if row["admission_key"] else None
            if receipt is not None and receipt["status"] == "consumed":
                await self._settle(str(row["id"]), "admitted")
            else:
                await self._settle(str(row["id"]), "abandoned", reason="the host restarted before the turn was placed; not sent again")
                caught.append(str(row["session_id"]))
        for session_id in dict.fromkeys(caught):
            await db.execute(
                "UPDATE session_goals SET status = 'paused', note = ?, updated_at = ? WHERE session_id = ? AND status = 'active'",
                (render("goal.why.restart", self._lang()), now, session_id),
            )

    async def close(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        for task in list(self._tasks):
            with suppress(BaseException):
                await task


async def install(app: Application) -> list[asyncio.Task[None]]:
    if app.manager is None:
        return []
    service = SessionGoals(app)
    app.extensions[SERVICE] = service
    await service.recover()
    app.manager.on_finished(service.on_run_finished)
    app.manager.run_started_hooks.append(service.on_run_started)
    app.manager.turn_line_hooks.append(service.turn_line)
    if app.notifications is not None:
        app.notifications.register_resolver(REF, service.resolve_action)
    front = getattr(app, "front", None)
    if front is not None:
        front.callback_hooks[CALLBACK] = service.on_telegram
        front.command_hooks["goal"] = service.on_telegram_command
    return []


__all__ = ["CALLBACK", "EVENT_KEY", "JUDGED_ORIGINS", "MARK_KEY", "ORIGIN", "REF", "SERVICE", "Refused", "SessionGoals", "install"]
