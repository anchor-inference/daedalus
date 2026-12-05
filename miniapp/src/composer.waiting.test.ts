import { describe, expect, it } from "vitest";
import type { WaitingRequest } from "./api";
import { CHROME_ASK_TOOL, cardRequest, pendingApproval, requestApproval, waitingApproval } from "./composer";

const LEADER = "lead00000001";
const self = { session_id: LEADER, name: "Quarterly report", kind: "self" };
const publisher = { session_id: "sub000000001", name: "publisher", kind: "subagent" };
const quick = { session_id: "quick0000001", name: "pay the bill", kind: "quick" };

function request(over: Partial<WaitingRequest>): WaitingRequest {
  return { id: "policy:sub000000001:aaaaaaaaaaaa", type: "policy", key: "aaaaaaaaaaaa", owner: publisher, asker: publisher, tool: "Exec", text: "echo hi", at: "2026-12-05T10:00:00Z", ...over };
}

describe("a helper's request under the leader's conversation", () => {
  it("is not in the leader's own history, which is why the host lists it", () => {
    expect(pendingApproval([], new Set(), { open: [] })).toBeNull();
  });

  it("becomes the leader's card, answered at the helper and naming it", () => {
    const card = waitingApproval(null, [request({})], LEADER, new Set())!;
    expect(card).toMatchObject({ key: "aaaaaaaaaaaa", tool: "Exec", detail: "echo hi", owner: publisher.session_id, asker: publisher });
  });

  it("draws a quick agent's Chrome ask on the leader's own card, with the helper as who asked", () => {
    const ask = request({ id: `policy:${LEADER}:bbbbbbbbbbbb`, key: "bbbbbbbbbbbb", type: "chrome", tool: CHROME_ASK_TOOL, owner: self, asker: quick, chrome: { name: "Office", reason: "file the form" } });
    const card = requestApproval(ask, LEADER);
    expect(card.owner).toBeUndefined();
    expect(card).toMatchObject({ chrome: { name: "Office", reason: "file the form" }, asker: quick });
  });

  it("shows the newest of several with how many there are, and the conversation's own refusal first", () => {
    const two = [request({}), request({ id: "policy:sub000000001:cccccccccccc", key: "cccccccccccc", text: "echo second" })];
    expect(waitingApproval(null, two, LEADER, new Set())).toMatchObject({ key: "cccccccccccc", count: 2 });
    const own = { key: "dddddddddddd", callId: "call_9", tool: "Exec", detail: "ls" };
    expect(waitingApproval(own, two, LEADER, new Set())).toMatchObject({ key: "dddddddddddd", count: 2 });
  });

  it("is offered once on a screen that answered it, and never for a hand-over the list answers", () => {
    const one = request({});
    const card = waitingApproval(null, [one], LEADER, new Set())!;
    expect(waitingApproval(null, [one], LEADER, new Set([card.callId]))).toBeNull();
    expect(cardRequest({ type: "browser", key: "" })).toBe(false);
    expect(cardRequest({ type: "handoff", key: "aaaaaaaaaaaa" })).toBe(false);
    expect(waitingApproval(null, [request({ type: "browser", key: "", id: "browser:g1" })], LEADER, new Set())).toBeNull();
  });
});
