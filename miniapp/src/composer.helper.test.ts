import { describe, expect, it } from "vitest";
import { CHROME_ASK_TOOL, helperApproval, pendingApproval } from "./composer";

describe("a quick agent's request to work in the operator's Chrome", () => {
  const wait = { kind: "chrome", what: "work in your Chrome «Office»: file the form" };

  it("is not found in the leader's own history, which is why it needs a card of its own", () => {
    expect(pendingApproval([], new Set(), { open: ["k1"] })).toBeNull();
  });

  it("becomes the leader's card under the open key, named after that Chrome", () => {
    const card = helperApproval(["k0", "k1"], wait, "helper", new Set());
    expect(card).toMatchObject({ key: "k1", tool: CHROME_ASK_TOOL, chrome: { name: "Office" } });
  });

  it("is offered once, and never for a wait that is answered elsewhere or with no open key", () => {
    const card = helperApproval(["k1"], wait, "helper", new Set())!;
    expect(helperApproval(["k1"], wait, "helper", new Set([card.callId]))).toBeNull();
    expect(helperApproval([], wait, "helper", new Set())).toBeNull();
    expect(helperApproval(["k1"], { kind: "handoff", what: "sign in" }, "helper", new Set())).toBeNull();
    expect(helperApproval(["k1"], null, "helper", new Set())).toBeNull();
  });
});
