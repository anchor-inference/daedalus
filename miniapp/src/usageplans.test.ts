// @vitest-environment jsdom
// Which subscriptions the Usage screen gives a card: a plan bought with a key shows once it has one.
import { describe, expect, it } from "vitest";
import { shownPlan } from "./screens/Usage";

describe("shownPlan", () => {
  it("leaves out a keyed plan that has no key under any account", () => {
    expect(shownPlan("minimax_plan", { logged_in: false })).toBe(false);
    expect(shownPlan("kimi_coding", { logged_in: false, accounts: {} })).toBe(false);
  });

  it("shows a keyed plan once any account has a key, and a login that is missing", () => {
    expect(shownPlan("kimi_coding", { logged_in: true })).toBe(true);
    expect(shownPlan("minimax_plan", { logged_in: false, accounts: { work: { logged_in: true } } })).toBe(true);
    expect(shownPlan("codex", { logged_in: false })).toBe(true);
  });
});
