// @vitest-environment jsdom
// A message waiting above the field can be sent past the queue: Interrupt breaks off the tool call
// under way and hands the message to the agent at once, for a follow-up and for a steer alike.

import { act } from "react";
import { createRoot, Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Composer } from "./composerbox";
import type { QueuedMessage } from "./composer";
import { setLang, t } from "./i18n";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

describe("a queued message sent past the queue", () => {
  let host: HTMLDivElement;
  let root: Root;
  beforeEach(() => {
    setLang("en");
    localStorage.clear();
    host = document.createElement("div");
    document.body.appendChild(host);
    root = createRoot(host);
    (globalThis as { ResizeObserver?: unknown }).ResizeObserver ??= class { observe() {} disconnect() {} };
  });
  afterEach(() => {
    act(() => root.unmount());
    host.remove();
    document.body.innerHTML = "";
  });

  const queued: QueuedMessage[] = [
    { id: "f-1", kind: "follow_up", text: "after this, the docs", files: [], queued_at: null },
    { id: "s-1", kind: "steer", text: "wrong folder", files: [], queued_at: null },
  ];

  function draw(status: "running" | "idle") {
    const onSteer = vi.fn();
    act(() => root.render(
      <Composer sessionId="chat-1" status={status} onSend={async () => "sent" as const} onStop={() => undefined} commands={[]}
        onCommand={async () => undefined} model="m" fallback={null} onChooseModel={() => undefined}
        queued={queued} phone={false} toast={() => undefined} onSteer={onSteer} />,
    ));
    return onSteer;
  }

  it("is offered on every card while the agent works, and says what it does", () => {
    const onSteer = draw("running");
    const buttons = [...host.querySelectorAll<HTMLButtonElement>(".steer-interrupt")];
    expect(buttons).toHaveLength(2);
    expect(buttons[0].textContent).toBe(t("composer.steer.interrupt"));
    expect(buttons[0].title).toContain("tool call");
    act(() => buttons[1].click());
    expect(onSteer).toHaveBeenCalledWith(expect.objectContaining({ id: "s-1" }), true);
    // The plain Steer stays for a follow-up and asks for no interruption.
    act(() => host.querySelector<HTMLButtonElement>(".steer-now")!.click());
    expect(onSteer).toHaveBeenLastCalledWith(expect.objectContaining({ id: "f-1" }));
    expect(onSteer.mock.calls.at(-1)).toHaveLength(1);
  });

  it("is not offered when nothing runs", () => {
    draw("idle");
    expect(host.querySelector(".steer-interrupt")).toBeNull();
  });
});
