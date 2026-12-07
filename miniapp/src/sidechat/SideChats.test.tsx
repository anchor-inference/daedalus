// @vitest-environment jsdom
// The side chats' frame: a chat opens docked in the slot the panel gives it, moves to the panel's whole
// height, out into a window and back without being drawn again (a streaming answer and a half-typed
// message survive the move), shows two tabs when both are open, and closes on Escape only as a window.
// The side question is a conversation at once: it opens without a question, asks one /btw carried in the
// open conversation, and replaces it only on "New question".

import { act, useEffect } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const calls: { post: [string, unknown][]; del: string[] } = { post: [], del: [] };
let opened = 0;

vi.mock("../api", async (original) => {
  const real = await original<typeof import("../api")>();
  return {
    ...real,
    api: {
      ...real.api,
      get: vi.fn(async () => ({ coach: null })),
      post: vi.fn(async (path: string, body: { fresh?: boolean }) => {
        calls.post.push([path, body]);
        if (path.endsWith("/btw")) return { btw: { session_id: body.fresh || !opened ? `btw-${++opened}` : `btw-${opened}`, parent_id: "chat-1", created: true } };
        return { coach: { session_id: "coach-1", parent_id: "chat-1", finished: false, result: null } };
      }),
      delete: vi.fn(async (path: string) => { calls.del.push(path); return { deleted: 1 }; }),
    },
  };
});

import { setLang } from "../i18n";
import { type BtwOpen, type CoachOpen, SideChats, type SideChatKind } from "./SideChats";
import type { SideChatMode } from "./layout";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

/** How many times each side chat's conversation was mounted: once, whatever the frame does. */
const mounts = new Map<string, number>();

function FakeChat({ id, draft }: { id: string; draft?: { text: string; n: number } }) {
  useEffect(() => { mounts.set(id, (mounts.get(id) ?? 0) + 1); }, [id]);
  return <div className="fake-chat" data-id={id}><div className="composer-field" tabIndex={0} contentEditable suppressContentEditableWarning>{draft?.text ?? ""}</div></div>;
}

describe("the side chats' frame", () => {
  let host: HTMLDivElement;
  let slot: HTMLDivElement;
  let root: Root;
  let state: { coach: CoachOpen | null; btw: BtwOpen | null; active: SideChatKind; mode: SideChatMode; phone: boolean };
  const onClose = vi.fn((kind: SideChatKind) => { state = { ...state, [kind]: null }; draw(); });

  function draw() {
    act(() => root.render(
      <SideChats parentId="chat-1" phone={state.phone} coach={state.coach} btw={state.btw} active={state.active} slot={slot} toast={() => undefined} onInsert={() => undefined}
        onActive={(active) => { state = { ...state, active }; draw(); }} onClose={onClose}
        mode={state.mode} onMode={(mode) => { state = { ...state, mode }; draw(); }}
        chat={(id, options) => <FakeChat key={id} id={id} draft={options.draft} />} />,
    ));
  }
  async function settle() {
    await act(async () => { for (let i = 0; i < 5; i++) await new Promise((resolve) => setTimeout(resolve, 0)); });
  }

  beforeEach(() => {
    setLang("en");
    localStorage.clear();
    calls.post = [];
    calls.del = [];
    opened = 0;
    mounts.clear();
    onClose.mockClear();
    host = document.createElement("div");
    slot = document.createElement("div");
    slot.className = "panel-lower";
    document.body.append(host, slot);
    root = createRoot(host);
    state = { coach: null, btw: null, active: "btw", mode: "docked", phone: false };
  });
  afterEach(() => {
    act(() => root.unmount());
    document.body.innerHTML = "";
  });

  it("opens the side question as a conversation in the panel's lower part, without asking anything", async () => {
    state = { ...state, btw: { question: "", ask: 1 } };
    draw();
    await settle();
    expect(calls.post).toEqual([["/api/sessions/chat-1/btw", { question: "", fresh: false }]]);
    const frame = slot.querySelector(".side-chat-docked")!;
    expect(frame).not.toBeNull();
    expect(frame.querySelector(".side-chat-title")!.textContent).toBe("Quick question");
    expect(frame.querySelector(".fake-chat")!.getAttribute("data-id")).toBe("btw-1");
    expect(frame.querySelector("[data-side=height]")!.getAttribute("aria-label")).toBe("Full height of the panel");
    expect(frame.querySelector("[data-side=place]")!.getAttribute("aria-label")).toBe("Detach into a window");
  });

  it("moves between the lower half, the full height and a window without drawing the chat again", async () => {
    state = { ...state, btw: { question: "", ask: 1 } };
    draw();
    await settle();
    const chat = slot.querySelector(".fake-chat")!;
    const field = chat.querySelector<HTMLElement>(".composer-field")!;
    field.focus();
    act(() => slot.querySelector<HTMLButtonElement>("[data-side=height]")!.click());
    expect(state.mode).toBe("full");
    expect(slot.querySelector(".side-chat-docked.full .fake-chat")).toBe(chat);
    act(() => slot.querySelector<HTMLButtonElement>("[data-side=place]")!.click());
    expect(state.mode).toBe("floating");
    const window_ = document.querySelector<HTMLElement>(".side-window")!;
    expect(window_.getAttribute("role")).toBe("dialog");
    expect(window_.querySelector(".fake-chat")).toBe(chat);
    expect(slot.querySelector(".side-chat-docked")).toBeNull();
    expect(document.activeElement).toBe(field);
    expect(window_.querySelectorAll(".side-resize")).toHaveLength(8);
    expect(window_.querySelector("[data-side=height]")).toBeNull();
    act(() => window_.querySelector<HTMLButtonElement>("[data-side=place]")!.click());
    expect(state.mode).toBe("docked");
    expect(document.querySelector(".side-window")).toBeNull();
    expect(slot.querySelector(".fake-chat")).toBe(chat);
    expect(mounts.get("btw-1")).toBe(1);
    expect(calls.del).toEqual([]);
  });

  it("closes the window with Escape, and the docked chat never with it", async () => {
    state = { ...state, btw: { question: "", ask: 1 } };
    draw();
    await settle();
    act(() => { document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true })); });
    expect(onClose).not.toHaveBeenCalled();
    act(() => slot.querySelector<HTMLButtonElement>("[data-side=place]")!.click());
    act(() => { document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true })); });
    expect(onClose).toHaveBeenCalledWith("btw");
    await settle();
    expect(calls.del).toEqual(["/api/sessions/chat-1/btw"]);
  });

  it("asks a /btw question in the open conversation and starts over only on New question", async () => {
    state = { ...state, btw: { question: "", ask: 1 } };
    draw();
    await settle();
    state = { ...state, btw: { question: "and the prices?", ask: 2 } };
    draw();
    await settle();
    expect(calls.post.at(-1)).toEqual(["/api/sessions/chat-1/btw", { question: "and the prices?", fresh: false }]);
    expect(slot.querySelector(".fake-chat")!.getAttribute("data-id")).toBe("btw-1");
    // A passage chosen in an answer waits in the composer for the question, in the same conversation.
    state = { ...state, btw: { question: "", ask: 3, prefill: "> the oven\n\n" } };
    draw();
    await settle();
    expect(calls.post).toHaveLength(2);
    expect(slot.querySelector(".composer-field")!.textContent).toBe("> the oven\n\n");
    await act(async () => { slot.querySelector<HTMLButtonElement>(".coach-menu button, button.coach-menu")!.click(); });
    const fresh = [...document.querySelectorAll<HTMLElement>("[role=menuitem]")].find((row) => row.textContent?.includes("New question"));
    expect(fresh).toBeTruthy();
    await act(async () => { fresh!.click(); });
    await settle();
    expect(calls.post.at(-1)).toEqual(["/api/sessions/chat-1/btw", { question: "", fresh: true }]);
    expect(slot.querySelector(".fake-chat")!.getAttribute("data-id")).toBe("btw-2");
  });

  it("shows a tab for each when both are open, and keeps the hidden one drawn", async () => {
    state = { ...state, coach: { draft: "fix the menu", raise: 1 }, btw: { question: "", ask: 1 }, active: "coach" };
    draw();
    await settle();
    const tabs = [...slot.querySelectorAll<HTMLButtonElement>("[role=tab]")];
    expect(tabs.map((tab) => tab.textContent)).toEqual(["Prompt coach", "Quick question"]);
    expect(tabs[0].getAttribute("aria-selected")).toBe("true");
    expect(slot.querySelector<HTMLElement>("[data-side-chat=btw]")!.hidden).toBe(true);
    act(() => tabs[1].click());
    expect(state.active).toBe("btw");
    expect(slot.querySelector<HTMLElement>("[data-side-chat=btw]")!.hidden).toBe(false);
    expect(slot.querySelector<HTMLElement>("[data-side-chat=coach]")!.hidden).toBe(true);
    expect(mounts.get("coach-1")).toBe(1);
  });

  it("waits unseen while the panel is closed, and comes back whole when it opens", async () => {
    state = { ...state, btw: { question: "", ask: 1 } };
    draw();
    await settle();
    const chat = slot.querySelector(".fake-chat");
    const panel = slot;
    slot = null as unknown as HTMLDivElement;
    draw();
    expect(document.querySelector(".fake-chat")).toBeNull();
    slot = panel;
    draw();
    expect(slot.querySelector(".fake-chat")).toBe(chat);
    expect(calls.del).toEqual([]);
  });

  it("is a bottom sheet on a phone, which grows to the full height and never floats", async () => {
    state = { ...state, phone: true, btw: { question: "", ask: 1 } };
    draw();
    await settle();
    const sheet = document.querySelector<HTMLElement>(".sheet.side-chat-sheet")!;
    expect(sheet).not.toBeNull();
    expect(sheet.classList.contains("tall")).toBe(false);
    expect(sheet.querySelector(".fake-chat")).not.toBeNull();
    expect(sheet.querySelector("[data-side=place]")).toBeNull();
    act(() => sheet.querySelector<HTMLButtonElement>("[data-side=height]")!.click());
    expect(document.querySelector(".sheet.side-chat-sheet")!.classList.contains("tall")).toBe(true);
    expect(slot.childElementCount).toBe(0);
  });
});
