"""A chat's goal in a real browser.

The goal is set by typing ``/goal <objective>`` in the composer, which goes to the host as the command it
is. Over the composer a strip says where the goal stands — at work, waiting for the operator, paused,
reached — with its progress; it opens on the whole objective, the judge's last word and the caps, and its
buttons pause, resume and clear it, each drawing the host's answer at once. The panel's Overview shows the
same goal as a block of its own. In the conversation the objective and the judge's steps carry a label,
and the goal's change of state is a line of its own. Settings → Chat shows the goal's settings with the
judge's spend and verdicts today. The access menu no longer offers any switch for working by itself.

    APP_URL=http://127.0.0.1:<port>/app python3 tests/browser/check_goal.py

Exit 0 when every step holds; ``SHOTS=<dir>`` also keeps the pictures it looked at.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import screenshots as shots  # noqa: E402
from api_stub import GOALS, field_text, stub_goal  # noqa: E402

BASE = shots.BASE
CHROMIUM = os.environ.get("CHROMIUM", "/usr/local/bin/chromium")
SHOTS = Path(os.environ["SHOTS"]) if os.environ.get("SHOTS") else None
SID = shots.S1
OBJECTIVE = "Every example in docs/parser renders, and the parser's tests pass"
COMMANDS = [{"name": "goal", "args": "<objective> | pause | resume | clear", "description": "work on until a judge finds the goal reached (no argument: show it)", "scope": "session", "confirm": False}]
SENT: list[str] = []


def message(seq: int, role: str, text: str, **over: object) -> dict:
    return {"role": role, "summary": False, "internal": False, "origin": "operator" if role == "user" else "", "seq": seq, "compaction": None, "headline": "",
            "text": text, "thinking": "", "tool_calls": [], "tool_results": [], "created_at": shots.ago(minutes=60 - seq % 60), "model": "", "provider": "", "fallback": None, **over}


MESSAGES = [
    message(1, "user", OBJECTIVE, goal={"kind": "set"}),
    message(2, "assistant", "The parser renders 11 of the 14 examples; three tables come out empty."),
    message(3, "user", "Fix the three empty tables, then run the parser's tests.", origin="goal", goal={"kind": "continue", "turn": 1}),
    message(4, "assistant", "Fixed the table header case. All 14 examples render; 52 tests pass."),
    message(5, "system", "Goal reached.", goal_event={"event": "done", "objective": OBJECTIVE, "note": "All 14 examples render and the 52 parser tests pass.", "turns": 1}),
]


def route(r) -> None:  # type: ignore[no-untyped-def]
    path = urlsplit(r.request.url).path
    path = path[path.index("/api/"):]
    method = r.request.method
    if path == f"/api/sessions/{SID}" and method == "GET":
        return shots.respond(r, {**shots.detail(SID), "messages": MESSAGES, "goal": GOALS.get(SID)})
    if path == "/api/commands":
        return shots.respond(r, COMMANDS)
    if path == f"/api/sessions/{SID}/command" and method == "POST":
        line = str(json.loads(r.request.post_data or "{}").get("line") or "")
        SENT.append(line)
        objective = line.removeprefix("/goal").strip()
        GOALS[SID] = stub_goal(objective, working=True)
        return shots.respond(r, {"text": "🎯 Goal set. The work goes on until it is reached, at most 20 turns by itself."})
    return shots.stub(r)


def strip(page):  # type: ignore[no-untyped-def]
    return page.locator(".composer .chatgoal")


def main() -> None:
    GOALS[SID] = stub_goal(OBJECTIVE, turns=3, note="The tables render; the tests have not been run yet.", working=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM)
        page = browser.new_page(viewport={"width": 1920, "height": 1080}, color_scheme="dark")
        page.route("**/api/**", route)
        page.goto(f"{BASE}/agents/{SID}?token=t&lang=en&scheme=dark&panel=overview")

        # The labels on the goal's messages, and the line that says it was reached.
        labels = page.locator(".msg.user .msg-goal")
        expect(labels).to_have_count(2)
        expect(labels.nth(0)).to_have_text("Goal")
        expect(labels.nth(0)).to_have_attribute("title", "You set this as the chat's goal with /goal")
        expect(labels.nth(1)).to_have_text("Goal · step 1")
        event = page.locator(".goal-event[data-goal-event='done']")
        expect(event).to_contain_text("Goal reached")
        expect(event).to_contain_text("after 1 turn by itself")
        expect(event).to_contain_text("52 parser tests pass")

        # The strip: where it stands and how far; opened, the objective whole, the judge's word, the caps.
        bar = strip(page)
        expect(bar).to_have_attribute("data-goal-status", "working")
        expect(bar.locator(".chatgoal-state")).to_have_text("Working")
        expect(bar.locator(".chatgoal-progress")).to_have_text("turn 3 of 20 · 14 of 180 min")
        bar.locator(".chatgoal-line").click()
        expect(bar.locator(".chatgoal-objective")).to_have_text(OBJECTIVE)
        expect(bar.locator(".chatgoal-note")).to_have_text("The tables render; the tests have not been run yet.")
        expect(bar.locator(".chatgoal-caps")).to_contain_text("at most 20 turns, 180 min and $5.00")
        if SHOTS is not None:
            page.screenshot(path=str(SHOTS / "goal-strip-open-en.png"))

        # The same goal in the Overview.
        block = page.locator(":is(.panel, .panel-sheet) .ov-goal")
        expect(block).to_be_visible()
        expect(block.locator(".ov-goal-objective")).to_have_text(OBJECTIVE)
        expect(block.locator(".ov-goal-progress")).to_contain_text("turn 3 of 20")

        # Pause, resume, clear: each draws the host's answer in both places at once.
        bar.locator("[data-goal-act='pause']").click()
        expect(bar).to_have_attribute("data-goal-status", "paused")
        expect(block).to_have_attribute("data-goal-status", "paused")
        expect(bar.locator("[data-goal-act='resume']")).to_have_text("Resume")
        bar.locator("[data-goal-act='resume']").click()
        expect(bar).to_have_attribute("data-goal-status", "active")
        bar.locator("[data-goal-act='clear']").click()
        expect(strip(page)).to_have_count(0)
        expect(page.locator(".ov-goal")).to_have_count(0)

        # The access menu holds the access and YAGNI and nothing that works by itself.
        page.locator(".composer .composer-access").click()
        expect(page.locator(".access-menu [data-toggle]")).to_have_count(2)
        page.keyboard.press("Escape")

        # /goal typed in the composer is the command it is, and the goal it sets is drawn.
        page.locator(".composer .composer-field").click()
        page.keyboard.type("/goal Ship the release notes for 1.0")
        page.keyboard.press("Enter")
        expect(strip(page).locator(".chatgoal-text")).to_have_text("Ship the release notes for 1.0")
        assert SENT == ["/goal Ship the release notes for 1.0"], SENT
        assert field_text(page.locator(".composer .composer-field")) == "", "the command left the field"
        # The strip is the answer: no reply is opened over the chat for a goal that was set.
        expect(page.locator(".command-result-sheet")).to_have_count(0)
        if SHOTS is not None:
            page.screenshot(path=str(SHOTS / "goal-set-en.png"))

        # Settings → Chat: the goal's settings and today's numbers; Russian names them in Russian.
        settings = browser.new_page(viewport={"width": 1440, "height": 900}, color_scheme="dark")
        settings.route("**/api/**", shots.stub)
        settings.goto(f"{BASE}/settings/chat?token=t&lang=en&scheme=dark")
        card = settings.locator("[data-section='goal']")
        expect(card.locator("[data-setting='goal.max_turns'] input")).to_have_value("20")
        expect(card.locator("[data-setting='goal.max_minutes'] input")).to_have_value("180")
        expect(card.locator("[data-goal-today]")).to_contain_text("went on 4, reached 2, out of reach 1, asked 1")
        expect(settings.locator("[data-section='autopilot']")).to_have_count(0)
        settings.goto(f"{BASE}/settings/chat?token=t&lang=ru&scheme=dark")
        expect(settings.locator("[data-section='goal']")).to_have_attribute("aria-label", "Цели")
        expect(settings.locator("[data-section='goal'] [data-setting='goal.max_turns']")).to_contain_text("Ходов без вас")

        # A phone: the strip fits the width, its buttons are a touch's size, and nothing scrolls sideways.
        phone = browser.new_context(viewport={"width": 390, "height": 844}, color_scheme="light", is_mobile=True, has_touch=True)
        small = phone.new_page()
        small.route("**/api/**", route)
        GOALS[SID] = stub_goal(OBJECTIVE, turns=2, waiting=True, note="Waiting for your answer: which database?")
        small.goto(f"{BASE}/agents/{SID}?token=t&lang=ru&scheme=light")
        bar = strip(small)
        expect(bar).to_have_attribute("data-goal-status", "waiting")
        expect(bar.locator(".chatgoal-state")).to_have_text("Ждёт вас")
        size = bar.locator("[data-goal-act='pause']").bounding_box()
        assert size is not None and size["height"] >= 43, size
        overflow = small.evaluate("() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
        assert overflow <= 0, f"the phone scrolls sideways by {overflow}px"
        if SHOTS is not None:
            small.screenshot(path=str(SHOTS / "goal-phone-ru.png"))
            # The other halves of the matrix, for the eye only: the desktop in light and Russian with the goal
            # stopped at its cap and the strip open, and the phone in dark and English with it paused.
            GOALS[SID] = stub_goal(OBJECTIVE, status="capped", turns=20, ended_at=shots.ago(minutes=2),
                                   note="It took 20 turns by itself, its limit. Its next step would have been: run the slow tests too.")
            wide = browser.new_page(viewport={"width": 1920, "height": 1080}, color_scheme="light")
            wide.route("**/api/**", route)
            wide.goto(f"{BASE}/agents/{SID}?token=t&lang=ru&scheme=light&panel=overview")
            strip(wide).locator(".chatgoal-line").click()
            expect(strip(wide)).to_have_attribute("data-goal-status", "capped")
            wide.screenshot(path=str(SHOTS / "goal-capped-light-ru.png"))
            GOALS[SID] = stub_goal(OBJECTIVE, status="paused", turns=4, note="the run was stopped")
            night = browser.new_context(viewport={"width": 390, "height": 844}, color_scheme="dark", is_mobile=True, has_touch=True).new_page()
            night.route("**/api/**", route)
            night.goto(f"{BASE}/agents/{SID}?token=t&lang=en&scheme=dark")
            expect(strip(night)).to_have_attribute("data-goal-status", "paused")
            strip(night).locator(".chatgoal-line").click()
            night.screenshot(path=str(SHOTS / "goal-paused-phone-en.png"))
        browser.close()
    print("goal: the command, the strip, the Overview block, the labels, the line and the settings hold")


if __name__ == "__main__":
    main()
