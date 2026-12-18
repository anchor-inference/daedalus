// @vitest-environment jsdom
// A conversation that runs in a terminal: the marks of where it runs and what came from there, the place
// of the composer while the terminal is away, its tasks, its own models, and a refusal that may say why.

import { act, type ReactElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, type MessageView, type MirrorView, type RemoteBinding } from "./api";
import { ApprovalCard } from "./approvalcard";
import { requestApproval } from "./composer";
import { setLang } from "./i18n";
import { MirrorAway, MirrorHead, MirrorModelSelect, MirrorTasks, mirrorOf, resumeCommand } from "./mirror";
import { tabsFor } from "./panel";
import { remoteRowWords } from "./remote";
import { buildTurns } from "./turns";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const BOUND: RemoteBinding = { device_id: "d1", device_name: "laptop", cwd: "/home/you/work/site", connected: true, mirror: "online" };
const VIEW: MirrorView = { state: "online", resume: "s-7f3a", model: "one", model_label: "Model One", effort: "high", todos: [] };
const PATCH = "--- a/menu.py\n+++ b/menu.py\n@@ -1,2 +1,2 @@\n x\n-old\n+new\n";

let host: HTMLDivElement;
let root: Root;
const draw = (node: ReactElement) => act(async () => root.render(node));

beforeEach(() => {
  setLang("en");
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});

afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
  document.body.innerHTML = "";
  vi.restoreAllMocks();
});

const message = (over: Partial<MessageView>): MessageView => ({ role: "user", text: "", thinking: "", tool_calls: [], tool_results: [], created_at: "2026-12-18T10:00:00Z", ...over });

describe("where the conversation runs", () => {
  it("is a terminal only where the host says so", () => {
    expect(mirrorOf({ mirror: VIEW })).toBe(VIEW);
    expect(mirrorOf({})).toBeNull();
    expect(mirrorOf(null)).toBeNull();
  });

  it("is said in the header and, once the terminal is away, in the list", async () => {
    await draw(<MirrorHead b={BOUND} mirror={VIEW} />);
    expect(host.textContent).toContain("laptop");
    expect(host.textContent).toContain("Live in the terminal");
    expect(remoteRowWords({ kind: "remote", remote: BOUND })).toBe("laptop");
    expect(remoteRowWords({ kind: "remote", remote: { ...BOUND, connected: false, mirror: "offline" } })).toBe("laptop · Terminal offline");
  });

  it("gives the running turn its room in the header, and takes it back when the terminal drops", async () => {
    await draw(<MirrorHead b={BOUND} mirror={VIEW} working />);
    expect(host.textContent).toBe("laptop");
    expect(host.querySelector("[role=status]")?.getAttribute("aria-label")).toBe("Live in the terminal");
    await draw(<MirrorHead b={BOUND} mirror={{ ...VIEW, state: "reconnecting" }} working />);
    expect(host.textContent).not.toBe("laptop");
  });

  it("leaves the panel what the host has: no files, jobs or settings of a folder that is elsewhere", () => {
    expect(tabsFor("session", { mirror: true, approvals: true, browser: true })).toEqual(["overview", "approvals", "context", "notes", "attachments"]);
  });
});

describe("the terminal away", () => {
  it("names the command that brings the session back, safe to paste", async () => {
    expect(resumeCommand(VIEW)).toBe("dae --resume s-7f3a --remote-control");
    expect(resumeCommand({ resume: "a b'c" })).toBe("dae --resume 'a b'\\''c' --remote-control");
    await draw(<MirrorAway b={BOUND} mirror={{ ...VIEW, state: "offline" }} toast={() => undefined} />);
    expect(host.textContent).toContain("dae --resume s-7f3a --remote-control");
    expect(host.querySelector("textarea")).toBeNull();
  });

  it("asks nothing of the operator while the connection is only dropped", async () => {
    await draw(<MirrorAway b={BOUND} mirror={{ ...VIEW, state: "reconnecting" }} toast={() => undefined} />);
    expect(host.textContent).not.toContain("--resume");
    expect(host.textContent).toContain("comes back by itself");
  });
});

describe("the transcript", () => {
  it("keeps a notice with the turn it was shown in and hands a step its change", () => {
    const turns = buildTurns([
      message({ seq: 1, text: "Fix it", via: "terminal", run_id: "r1" }),
      message({ seq: 2, role: "assistant", run_id: "r1", tool_calls: [{ id: "c1", name: "Edit", arguments: { path: "menu.py" } }] }),
      message({ seq: 3, role: "tool", run_id: "r1", tool_results: [{ id: "c1", content: "ok", is_error: false, diff: PATCH }] }),
      message({ seq: 4, role: "system", notice: { level: "warning", text: "The quota is nearly used" } }),
      message({ seq: 5, role: "assistant", run_id: "r1", text: "Done." }),
    ]);
    expect(turns).toHaveLength(1);
    expect(turns[0].notices).toEqual([{ level: "warning", text: "The quota is nearly used" }]);
    expect(turns[0].answer).toBe("Done.");
    expect(turns[0].activity.find((item) => item.kind === "tool")).toMatchObject({ diff: PATCH });
  });
});

describe("the tasks", () => {
  const todos = [{ text: "Parse", status: "done" as const }, { text: "Render", status: "active" as const }, { text: "Ship", status: "pending" as const }];
  it("says the one in hand and opens to all of them", async () => {
    await draw(<MirrorTasks todos={todos} />);
    expect(host.textContent).toContain("Render");
    expect(host.textContent).toContain("1/3");
    expect(host.textContent).not.toContain("Ship");
    await act(async () => host.querySelector("button")!.click());
    expect([...host.querySelectorAll("li")].map((row) => row.dataset.taskStatus)).toEqual(["done", "active", "pending"]);
  });

  it("leaves once everything is done", async () => {
    await draw(<MirrorTasks todos={todos.map((todo) => ({ ...todo, status: "done" as const }))} />);
    expect(host.innerHTML).toBe("");
  });
});

describe("the models", () => {
  it("are the terminal's own, and a model without the level in use takes its default", async () => {
    vi.spyOn(api, "get").mockResolvedValue({ models: [{ id: "one", label: "Model One", efforts: ["low", "high"], default: "low" }, { id: "two", label: "Model Two", efforts: ["medium"], default: "medium" }] });
    const chosen = vi.fn();
    await draw(<MirrorModelSelect sessionId="s1" mirror={VIEW} open onOpenChange={() => undefined} onChoose={chosen} />);
    expect(api.get).toHaveBeenCalledWith("/api/sessions/s1/mirror/models");
    await act(async () => document.querySelector<HTMLButtonElement>("[data-model=two]")!.click());
    expect(chosen).toHaveBeenLastCalledWith("two", "medium");
    await act(async () => document.querySelector<HTMLButtonElement>("[data-effort=low]")!.click());
    expect(chosen).toHaveBeenLastCalledWith("one", "low");
  });
});

describe("a call that waits in the terminal", () => {
  const request = { id: "policy:s1:abcdefabcdef", type: "policy", key: "abcdefabcdef", owner: { session_id: "s1" }, asker: { session_id: "s1", kind: "self" }, tool: "Edit", text: "menu.py", at: "2026-12-18T10:00:00Z", diff: PATCH };

  it("shows the change, and a refusal with words is another answer than one without", async () => {
    const approval = requestApproval(request as never, "s1");
    const deny = vi.fn();
    await draw(<ApprovalCard sessionId="s1" approval={approval} phone={false} explains onDeny={deny} toast={() => undefined} />);
    expect(host.querySelector(".approval-diff")!.textContent).toContain("new");
    const button = () => host.querySelector<HTMLButtonElement>("[data-action=deny]")!;
    await act(async () => button().click());
    expect(deny).toHaveBeenLastCalledWith(approval);
    const field = host.querySelector<HTMLInputElement>(".approval-feedback")!;
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(field, " use the template ");
      field.dispatchEvent(new Event("input", { bubbles: true }));
    });
    expect(button().textContent).toContain("Refuse and tell");
    await act(async () => button().click());
    expect(deny).toHaveBeenLastCalledWith(approval, "use the template");
  });

  it("offers no such words for a request of the host's own, which does not keep the difference", async () => {
    await draw(<ApprovalCard sessionId="s1" approval={requestApproval(request as never, "s1")} phone={false} onDeny={() => undefined} toast={() => undefined} />);
    expect(host.querySelector(".approval-feedback")).toBeNull();
  });
});
