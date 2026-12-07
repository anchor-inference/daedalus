// @vitest-environment jsdom
// A chat's goal as the app draws it: the state word read from the host's status and what holds it, the
// progress in a few words, the labels on the goal's own messages, the conversation's line for a change
// of state, and the strip's buttons, each of which sends the operator's word and draws the host's answer.

import { act } from "react";
import { createRoot, Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { MessageView, SessionGoal } from "./api";
import { api } from "./api";
import { ChatGoalStrip, goalMarkLabel, goalMarkTitle, goalProgress, goalShown, goalTone } from "./chatgoal";
import { setLang } from "./i18n";
import { buildTurns, systemNote } from "./turns";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const START = Date.parse("2026-12-08T10:00:00Z");

function goal(over: Partial<SessionGoal> = {}): SessionGoal {
  return {
    id: "g1", objective: "Every parser test passes", status: "active", note: "", turns: 3, max_turns: 20, max_minutes: 180, usd_cap: 5, spent_usd: 0,
    started_at: new Date(START).toISOString(), created_at: new Date(START).toISOString(), ended_at: null, waiting: false, working: false, ...over,
  };
}

describe("the words", () => {
  beforeEach(() => setLang("en"));

  it("reads an active goal closer: waiting for the operator before working, working before at work", () => {
    expect(goalShown(goal({ waiting: true, working: true }))).toBe("waiting");
    expect(goalShown(goal({ working: true }))).toBe("working");
    expect(goalShown(goal())).toBe("active");
    expect(goalShown(goal({ status: "capped", waiting: true }))).toBe("capped");
    expect(["working", "waiting", "done", "capped", "paused"].map((s) => goalTone(s as never))).toEqual(["live", "attn", "ok", "warn", "idle"]);
  });

  it("says the turns and the minutes, and the spend only where a cap applies and something was spent", () => {
    const now = START + 14 * 60_000 + 30_000;
    expect(goalProgress(goal(), now)).toBe("turn 3 of 20 · 14 of 180 min");
    expect(goalProgress(goal({ spent_usd: 0.42 }), now)).toBe("turn 3 of 20 · 14 of 180 min · $0.42 of $5.00");
    expect(goalProgress(goal({ spent_usd: 0.42, usd_cap: 0 }), now)).toBe("turn 3 of 20 · 14 of 180 min");
    // An ended goal stops its clock where it ended.
    expect(goalProgress(goal({ ended_at: new Date(START + 5 * 60_000).toISOString() }), now)).toBe("turn 3 of 20 · 5 of 180 min");
    setLang("ru");
    expect(goalProgress(goal(), now)).toBe("ход 3 из 20 · 14 из 180 мин");
  });

  it("labels the goal's messages and says what each was", () => {
    expect(goalMarkLabel({ kind: "set" })).toBe("Goal");
    expect(goalMarkLabel({ kind: "continue", turn: 2 })).toBe("Goal · step 2");
    expect(goalMarkTitle({ kind: "choice", label: "Continue" })).toBe("You chose: Continue");
    expect(goalMarkTitle({ kind: "answer", question: "Which database?" })).toBe("The goal asked: Which database?");
    expect(goalMarkTitle({ kind: "set" })).toBe("You set this as the chat's goal with /goal");
  });
});

describe("the conversation", () => {
  let clock = START;
  const msg = (seq: number, over: Partial<MessageView> = {}): MessageView => {
    clock += 1000;
    return { role: "assistant", seq, text: "", thinking: "", tool_calls: [], tool_results: [], created_at: new Date(clock).toISOString(), ...over };
  };

  it("draws the goal's step as a message, not a note, and its change of state under the turn it follows", () => {
    const step = msg(3, { role: "user", text: "now run the tests", origin: "goal", goal: { kind: "continue", turn: 1 } });
    expect(systemNote(step)).toBeNull();
    const turns = buildTurns([
      msg(1, { role: "user", text: "Every parser test passes", goal: { kind: "set" } }),
      msg(2, { text: "Wrote the parser." }),
      step,
      msg(4, { text: "All 40 pass." }),
      msg(5, { role: "system", text: "Goal reached.", goal_event: { event: "done", objective: "Every parser test passes", note: "the tests pass", turns: 1 } }),
    ]);
    expect(turns.map((turn) => turn.user?.text)).toEqual(["Every parser test passes", "now run the tests"]);
    expect(turns[1].answer).toBe("All 40 pass.");
    expect(turns[1].goalEvents?.map((event) => event.event)).toEqual(["done"]);
  });

  it("keeps the rest of a run in its turn when the goal was paused while it worked", () => {
    const turns = buildTurns([
      { ...msg(1, { role: "user", text: "go on", origin: "goal", goal: { kind: "continue", turn: 2 } }), run_id: "r" },
      { ...msg(2, { tool_calls: [{ id: "c1", name: "Exec", arguments: {} }] }), run_id: "r" },
      msg(3, { role: "system", text: "Goal paused", goal_event: { event: "paused", objective: "x", note: "paused by you", turns: 2 } }),
      { ...msg(4, { text: "Stopped where I was." }), run_id: "r" },
    ]);
    expect(turns).toHaveLength(1);
    expect(turns[0].answer).toBe("Stopped where I was.");
    expect(turns[0].goalEvents?.map((event) => event.event)).toEqual(["paused"]);
  });
});

describe("the strip", { timeout: 30_000 }, () => {
  let host: HTMLDivElement;
  let root: Root;
  beforeEach(() => {
    setLang("en");
    host = document.createElement("div");
    document.body.appendChild(host);
    root = createRoot(host);
  });
  afterEach(() => {
    act(() => root.unmount());
    host.remove();
    vi.restoreAllMocks();
  });

  it("is not drawn without a goal, says what holds it, and opens on the whole objective with the caps", async () => {
    await act(async () => root.render(<ChatGoalStrip sessionId="s1" goal={null} onChanged={() => {}} toast={() => {}} />));
    expect(host.querySelector(".chatgoal")).toBeNull();
    await act(async () => root.render(<ChatGoalStrip sessionId="s1" goal={goal({ waiting: true, note: "tests not run yet" })} onChanged={() => {}} toast={() => {}} />));
    const strip = host.querySelector<HTMLElement>(".chatgoal")!;
    expect(strip.dataset.goalStatus).toBe("waiting");
    expect(strip.dataset.tone).toBe("attn");
    expect(strip.querySelector(".chatgoal-state")?.textContent).toBe("Waiting for you");
    expect(strip.querySelector(".chatgoal-more")).toBeNull();
    await act(async () => strip.querySelector<HTMLButtonElement>(".chatgoal-line")!.click());
    expect(strip.querySelector(".chatgoal-note")?.textContent).toBe("tests not run yet");
    expect(strip.querySelector(".chatgoal-caps")?.textContent).toContain("at most 20 turns, 180 min and $5.00");
  });

  it("pauses an active goal, resumes a held one, clears either, and draws what the host answers", async () => {
    const changed = vi.fn();
    const post = vi.spyOn(api, "post").mockResolvedValue({ goal: goal({ status: "paused" }) });
    const del = vi.spyOn(api, "delete").mockResolvedValue({ goal: null });
    await act(async () => root.render(<ChatGoalStrip sessionId="s1" goal={goal()} onChanged={changed} toast={() => {}} />));
    expect(host.querySelector("[data-goal-act='resume']")).toBeNull();
    await act(async () => host.querySelector<HTMLButtonElement>("[data-goal-act='pause']")!.click());
    expect(post).toHaveBeenCalledWith("/api/sessions/s1/goal/pause", {});
    expect(changed).toHaveBeenLastCalledWith(goal({ status: "paused" }));
    await act(async () => root.render(<ChatGoalStrip sessionId="s1" goal={goal({ status: "capped", note: "It took 20 turns by itself, its limit." })} onChanged={changed} toast={() => {}} />));
    expect(host.querySelector("[data-goal-act='pause']")).toBeNull();
    await act(async () => host.querySelector<HTMLButtonElement>("[data-goal-act='resume']")!.click());
    expect(post).toHaveBeenLastCalledWith("/api/sessions/s1/goal/resume", {});
    await act(async () => host.querySelector<HTMLButtonElement>("[data-goal-act='clear']")!.click());
    expect(del).toHaveBeenCalledWith("/api/sessions/s1/goal");
    expect(changed).toHaveBeenLastCalledWith(null);
  });
});
