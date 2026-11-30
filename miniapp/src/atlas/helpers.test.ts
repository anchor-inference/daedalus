// @vitest-environment jsdom
import { describe, expect, it } from "vitest";
import type { SubagentView } from "../api";
import { shownHelpers } from "./Helpers";

const helper = (id: string, status: string, running = false): SubagentView => ({
  session_id: id, name: id, title: id, brief: "", status, running, model: "", provider: "", effort: "", kept: true, idle_start: false,
  created_at: "", last_activity_at: "", run_started_at: null, finished_at: null, activity: null, parked: null, reports_held: 0,
  usage: { calls: 0, input: 0, output: 0, cache_read: 0, usd: 0, unpriced: 0 }, context: { tokens: 0, window: 0 }, report: null, where: "container",
} as unknown as SubagentView);

describe("the assistant's helpers under its conversation", () => {
  it("shows every one at work and only the newest few that finished", () => {
    const list = [helper("a", "idle"), helper("b", "running", true), helper("c", "idle"), helper("d", "idle"), helper("e", "idle")];
    const shown = shownHelpers(list).map((h) => h.session_id);
    expect(shown[0]).toBe("b");
    expect(shown).toHaveLength(4);
    expect(shown).not.toContain("e");
  });
});
