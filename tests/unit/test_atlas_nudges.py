"""The rule that decides whether a nudge deserves the operator's attention, as one table, and what it learns."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from daedalus.atlas import nudges
from daedalus.atlas.nudges import Candidate, NudgeState, Policy, learn, snooze, worth

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
DATE = Candidate("date", "date:flat-viewing:2026-12-01:7", "h1", pages=("flat-viewing",))
THREAD = Candidate("thread", "thread:visa", "h2", pages=("visa",), touched_at=NOW - timedelta(days=15))
OLD_THREAD = Candidate("thread", "thread:old", "h3", pages=("old",), touched_at=NOW - timedelta(days=110))
PERSON = Candidate("person", "person:mum", "h4", pages=("mum",), weighty=True)
UNKNOWN = Candidate("remind", "remind:x", "h5")

CASES = [
    # (name, candidate, state, policy, now, outcome, reason starts with, outside)
    ("a fresh date is shown", DATE, NudgeState(), Policy(), NOW, "show", "shown", True),
    ("a reminder is never scored here", UNKNOWN, NudgeState(), Policy(), NOW, "drop", "not a scored kind", False),
    ("a muted subject", DATE, NudgeState(mutes=frozenset({DATE.subject_key})), Policy(), NOW, "drop", "muted: date:", False),
    ("a muted page", DATE, NudgeState(mutes=frozenset({"flat-viewing"})), Policy(), NOW, "drop", "muted: flat-viewing", False),
    ("a muted kind", THREAD, NudgeState(mutes=frozenset({"kind:thread"})), Policy(), NOW, "drop", "muted: kind:thread", False),
    ("shown ten days ago, unchanged", DATE, NudgeState(shown={DATE.subject_key: (NOW - timedelta(days=10), "h1")}), Policy(), NOW, "drop", "repeat", False),
    ("shown ten days ago, since changed", DATE, NudgeState(shown={DATE.subject_key: (NOW - timedelta(days=10), "old")}), Policy(), NOW, "show", "shown", True),
    ("shown past the repeat window", DATE, NudgeState(shown={DATE.subject_key: (NOW - timedelta(days=31), "h1")}), Policy(), NOW, "show", "shown", True),
    ("a shorter repeat window", DATE, NudgeState(shown={DATE.subject_key: (NOW - timedelta(days=8), "h1")}), Policy(repeat_days=7), NOW, "show", "shown", True),
    ("the day's budget spent", DATE, NudgeState(shown_today=3), Policy(), NOW, "queue", "today's 3", False),
    ("a larger budget", DATE, NudgeState(shown_today=3), Policy(per_day=4), NOW, "show", "shown", True),
    ("a thread two weeks old", THREAD, NudgeState(), Policy(), NOW, "show", "shown", True),
    ("a thread long forgotten scores too low", OLD_THREAD, NudgeState(), Policy(), NOW, "drop", "score", False),
    ("a kind dismissed too often", THREAD, NudgeState(weights={"thread": 0.25}), Policy(), NOW, "review", "kept for the weekly review", False),
    ("a lowered weight under the bar", THREAD, NudgeState(weights={"thread": 0.4}), Policy(), NOW, "drop", "score", False),
    ("inside quiet hours: in the app only", DATE, NudgeState(quiet_hours="11:00-13:00", timezone="UTC"), Policy(), NOW, "show", "quiet hours", False),
    ("quiet hours read in his zone", DATE, NudgeState(quiet_hours="11:00-13:00", timezone="Asia/Yekaterinburg"), Policy(), NOW, "show", "shown", True),
    ("quiet hours wrapping midnight", PERSON, NudgeState(quiet_hours="23:00-07:00", timezone="UTC"), Policy(), NOW.replace(hour=2), "show", "quiet hours", False),
    ("the mute wins over the budget", DATE, NudgeState(mutes=frozenset({"flat-viewing"}), shown_today=9), Policy(), NOW, "drop", "muted", False),
]


@pytest.mark.parametrize(("name", "candidate", "state", "policy", "now", "outcome", "reason", "outside"), CASES, ids=[c[0] for c in CASES])
def test_worth(name: str, candidate: Candidate, state: NudgeState, policy: Policy, now: datetime, outcome: str, reason: str, outside: bool) -> None:
    verdict = worth(candidate, state, policy, now)
    assert (verdict.outcome, verdict.outside) == (outcome, outside), verdict
    assert verdict.reason.startswith(reason), verdict.reason


def test_a_person_or_decision_page_weighs_more_and_links_count() -> None:
    plain = Candidate("thread", "thread:a", touched_at=NOW - timedelta(days=40))
    linked = Candidate("thread", "thread:b", degree=6, touched_at=NOW - timedelta(days=40))
    weighty = Candidate("thread", "thread:c", weighty=True, touched_at=NOW - timedelta(days=40))
    assert worth(plain, NudgeState(), Policy(), NOW).outcome == "drop"
    assert worth(linked, NudgeState(), Policy(), NOW).outcome == "show"
    assert worth(weighty, NudgeState(), Policy(), NOW).outcome == "show"


def test_what_the_answers_teach() -> None:
    weights = learn({}, "thread", "do")
    assert weights["thread"] == pytest.approx(1.1)
    for _ in range(10):
        weights = learn(weights, "thread", "do")
    assert weights["thread"] == 1.5, "Do it raises the weight up to 1.5 and no further"
    assert learn({}, "date", "never")["date"] == pytest.approx(0.6)
    assert learn({}, "date", "later")["date"] == 1.0, "putting a thing off is not saying it was unwelcome"
    assert learn({}, "date", "later", expired=True)["date"] == pytest.approx(0.8)
    weights = {}
    for _ in range(10):
        weights = learn(weights, "synthesis", "never")
    assert weights["synthesis"] == 0.2, "the weight never falls under 0.2"
    assert worth(Candidate("synthesis", "s", touched_at=NOW), NudgeState(weights=weights), Policy(), NOW).outcome == "review"


def test_later_puts_off_one_day_then_three_then_lets_go() -> None:
    assert snooze(1, NOW) == NOW + timedelta(days=1)
    assert snooze(2, NOW) == NOW + timedelta(days=3)
    assert snooze(3, NOW) is None


def test_every_scored_kind_has_a_base_and_a_reason_in_the_module_text() -> None:
    assert set(nudges.BASE) == set(nudges.KINDS)
    for kind in nudges.KINDS:
        assert f"``{kind}``" in (nudges.__doc__ or ""), f"{kind} has no stated reason to exist"
