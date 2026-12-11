// @vitest-environment jsdom
// Native mode in the app: which provider and preset ids are native and of which vendor; the native
// presets joining the picker beside the key proxy's direct route of the same vendor, each row marked
// with its route; the settings block per vendor (installed, signed in with the command to sign in,
// the route switch that asks before the direct route, agy's block with no switch); the header mark;
// and the once-per-chat notice before a goal or schedule runs a native chat unattended.

import { act } from "react";
import { createRoot, Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, type Mock, vi } from "vitest";
import { api } from "./api";
import { setLang } from "./i18n";
import { ModelSelect, withNative } from "./modelselect";
import { type NativeStatus, nativeLabel, nativePresets, nativeVendorOf, resetNativeStatus, routeMark, unattendedNotice } from "./native";
import { NativeMark, NativeModeCard } from "./nativemode";
import { confirmDialog } from "./ui/primitives";
import { EMPTY_LIVE, buildTurns, liveAfter } from "./turns";
import type { MessageView } from "./api";

const answers = vi.hoisted((): Record<string, unknown> => ({}));
vi.mock("./api", async (original) => {
  const real = await original<typeof import("./api")>();
  return { ...real, api: { ...real.api, get: vi.fn((path: string) => path in answers ? Promise.resolve(answers[path]) : new Promise(() => {})), put: vi.fn(() => Promise.resolve({})) } };
});
vi.mock("./ui/primitives", async (original) => ({ ...(await original<typeof import("./ui/primitives")>()), confirmDialog: vi.fn(() => Promise.resolve(false)) }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

/** The mocked question, typed as the yes-or-no form this module asks: the overloads defeat `vi.mocked`. */
const asked = confirmDialog as unknown as Mock<(options: { title: string; body?: unknown; danger?: boolean }) => Promise<boolean>>;

const STATUS: NativeStatus = {
  vendors: {
    claude: { installed: true, version: "2.1.3", logged_in: true, login_hint: "claude /login", models: [{ id: "opus", label: "Opus", efforts: ["low", "high"] }], mode: "native", direct_allowed: true },
    codex: { installed: true, version: "0.167.0", logged_in: false, login_hint: "codex login", models: [{ id: "gpt-5", label: "GPT-5", efforts: [] }], mode: "direct", direct_allowed: true },
    agy: { installed: true, version: "1.5.25", logged_in: false, login_hint: "agy acp --login", models: [{ id: "gemini-3-pro", label: "Gemini 3 Pro", efforts: [] }], mode: "native", direct_allowed: false },
  },
};

describe("the ids", () => {
  it("knows a native provider or preset by its vendor and nothing else", () => {
    expect(nativeVendorOf("native-claude")).toBe("claude");
    expect(nativeVendorOf("native-codex.gpt-5")).toBe("codex");
    expect(nativeVendorOf("", undefined, "native-agy/gemini-3-pro")).toBe("agy");
    expect(nativeVendorOf("claude", "codex", "native-claudette")).toBeNull();
  });

  it("makes a preset of each model a client reports, and none of a client that is not installed", () => {
    const presets = nativePresets(STATUS);
    expect(Object.keys(presets)).toEqual(["native-claude.opus", "native-codex.gpt-5", "native-agy.gemini-3-pro"]);
    expect(presets["native-claude.opus"]).toMatchObject({ provider: "native-claude", model: "opus", label: "Opus", thinking: true });
    expect(nativePresets({ vendors: { ...STATUS.vendors, codex: { ...STATUS.vendors.codex!, installed: false } } })["native-codex.gpt-5"]).toBeUndefined();
  });

  it("puts each native provider just before the key proxy route of its vendor, and keeps the host's own preset", () => {
    const conf = { kind: "anthropic", base_url: "", timeout_seconds: 0 };
    const host = { provider: "native-claude", model: "opus", label: "Host's Opus", thinking: true, reasoning_effort: "", images: true, context_window: 1, max_output_tokens: 1 };
    const merged = withNative({ "native-claude.opus": host }, { deepseek: conf, claude: conf, codex: conf }, STATUS);
    expect(Object.keys(merged.providers)).toEqual(["deepseek", "native-claude", "claude", "native-codex", "codex", "native-agy"]);
    expect(merged.presets["native-claude.opus"].label).toBe("Host's Opus");
  });

  it("names a native chat's model by its label, and leaves every other model as the host sent it", () => {
    expect(nativeLabel("native-claude.opus", STATUS)).toBe("Opus");
    expect(nativeLabel("native-claude.gone", STATUS)).toBe("native-claude.gone");
    expect(nativeLabel("Claude Opus 5", STATUS)).toBe("Claude Opus 5");
    expect(nativeLabel("native-claude.opus", null)).toBe("native-claude.opus");
  });

  it("marks native rows native and the direct route of a native vendor direct, saying it is off while native", () => {
    setLang("en");
    expect(routeMark("native-agy", STATUS)).toMatchObject({ route: "native", word: "native" });
    expect(routeMark("claude", STATUS)).toMatchObject({ route: "direct", word: "direct" });
    expect(routeMark("claude", STATUS)!.title).toContain("runs natively");
    expect(routeMark("codex", STATUS)!.title).toContain("against the vendor's terms");
    expect(routeMark("deepseek", STATUS)).toBeNull();
  });
});

describe("on the page", () => {
  let host: HTMLDivElement;
  let root: Root;
  beforeEach(() => {
    setLang("en");
    resetNativeStatus();
    asked.mockClear();
    vi.mocked(api.put).mockClear();
    localStorage.clear();
    host = document.createElement("div");
    document.body.appendChild(host);
    root = createRoot(host);
    (globalThis as { ResizeObserver?: unknown }).ResizeObserver ??= class { observe() {} disconnect() {} };
    answers["/api/native/status"] = STATUS;
  });
  afterEach(() => {
    act(() => root.unmount());
    host.remove();
    for (const path of Object.keys(answers)) delete answers[path];
  });

  async function draw(node: React.ReactNode) {
    await act(async () => root.render(node));
    await act(async () => {});
  }

  it("lists the native presets in the picker, each native provider before its direct twin, with route marks", async () => {
    const conf = (kind: string) => ({ kind, base_url: "", timeout_seconds: 0, billing: "subscription" as const });
    answers["/api/settings"] = {
      model: { preset: "" }, providers: { claude: conf("anthropic"), codex: conf("openai") },
      presets: {
        sonnet: { provider: "claude", model: "sonnet", label: "Sonnet", thinking: true, reasoning_effort: "", images: true, context_window: 1, max_output_tokens: 1 },
        gpt: { provider: "codex", model: "gpt-5", label: "GPT-5", thinking: true, reasoning_effort: "", images: true, context_window: 1, max_output_tokens: 1 },
      },
    };
    await draw(<ModelSelect model="" fallback={null} open onOpenChange={() => {}} onChoose={() => {}} />);
    const tabs = [...document.querySelectorAll<HTMLElement>(".model-prov[data-provider]")].map((el) => el.dataset.provider);
    expect(tabs).toEqual(["native-claude", "claude", "native-codex", "codex", "native-agy"]);
    // agy is not signed in: its row in the providers column says so instead of a count.
    expect(document.querySelector("[data-provider='native-agy'] .model-prov-state")!.textContent).toBe("needs sign-in");
    await act(async () => document.querySelector<HTMLElement>("[data-provider='native-claude']")!.click());
    const native = document.querySelector<HTMLElement>("[data-preset='native-claude.opus'] .model-row-route")!;
    expect(native.dataset.route).toBe("native");
    await act(async () => document.querySelector<HTMLElement>("[data-provider='claude']")!.click());
    const direct = document.querySelector<HTMLElement>("[data-preset='sonnet'] .model-row-route")!;
    expect(direct.dataset.route).toBe("direct");
    expect(direct.querySelector("svg")).not.toBeNull();
  });

  it("shows each vendor's client, login and route, with agy native only", async () => {
    await draw(<NativeModeCard toast={() => {}} />);
    const groups = [...document.querySelectorAll<HTMLElement>("[data-native-vendor]")];
    expect(groups.map((el) => el.dataset.nativeVendor)).toEqual(["claude", "codex", "agy"]);
    const codex = document.querySelector("[data-native-vendor='codex']")!;
    expect(codex.textContent).toContain("Installed · 0.167.0");
    expect(codex.querySelector("[data-native-login='codex']")!.textContent).toContain("codex login");
    expect(codex.querySelector("[role='radio'][aria-checked='true']")!.getAttribute("data-value")).toBe("direct");
    const agy = document.querySelector("[data-native-vendor='agy']")!;
    expect(agy.querySelector("[role='radiogroup']")).toBeNull();
    expect(agy.textContent).toContain("Antigravity runs natively only");
    expect(agy.querySelector("[data-native-login='agy']")!.textContent).toContain("agy acp --login");
  });

  it("asks before the direct route and sends it only with the risk acknowledged", async () => {
    await draw(<NativeModeCard toast={() => {}} />);
    const direct = () => document.querySelector<HTMLElement>("[data-native-vendor='claude'] [role='radio'][data-value='direct']")!;
    await act(async () => direct().click());
    expect(confirmDialog).toHaveBeenCalledTimes(1);
    expect(asked.mock.calls[0][0]).toMatchObject({ danger: true });
    expect(String(asked.mock.calls[0][0].body)).toContain("can suspend or ban the account");
    expect(api.put).not.toHaveBeenCalled();
    asked.mockResolvedValueOnce(true);
    await act(async () => direct().click());
    expect(api.put).toHaveBeenCalledWith("/api/native/mode", { vendor: "claude", mode: "direct", acknowledge_risk: true });
  });

  it("goes back to native without asking", async () => {
    await draw(<NativeModeCard toast={() => {}} />);
    await act(async () => document.querySelector<HTMLElement>("[data-native-vendor='codex'] [role='radio'][data-value='native']")!.click());
    expect(confirmDialog).not.toHaveBeenCalled();
    expect(api.put).toHaveBeenCalledWith("/api/native/mode", { vendor: "codex", mode: "native", acknowledge_risk: false });
  });

  it("draws nothing where the host reports no native clients", async () => {
    answers["/api/native/status"] = undefined as unknown as NativeStatus;
    delete answers["/api/native/status"];
    vi.mocked(api.get).mockImplementationOnce(() => Promise.reject(new Error("404")));
    await draw(<NativeModeCard toast={() => {}} />);
    expect(document.querySelector("[data-setting='accounts.native']")).toBeNull();
  });

  it("marks a native chat's header with its vendor, in both languages", async () => {
    await draw(<NativeMark vendor="codex" />);
    expect(document.querySelector("[data-native='codex']")!.textContent).toBe("native · Codex");
    setLang("ru");
    await draw(<NativeMark vendor="agy" />);
    expect(document.querySelector("[data-native='agy']")!.textContent).toBe("нативно · Antigravity");
  });
});

describe("the unattended notice", () => {
  beforeEach(() => {
    localStorage.clear();
    asked.mockReset();
  });

  it("asks once per chat, and asks again where it was declined", async () => {
    asked.mockResolvedValueOnce(false);
    expect(await unattendedNotice("s1", "claude", "goal")).toBe(false);
    asked.mockResolvedValueOnce(true);
    expect(await unattendedNotice("s1", "claude", "goal")).toBe(true);
    expect(await unattendedNotice("s1", "claude", "schedule")).toBe(true);
    expect(confirmDialog).toHaveBeenCalledTimes(2);
    asked.mockResolvedValueOnce(true);
    expect(await unattendedNotice("s2", "agy", "schedule")).toBe(true);
    expect(confirmDialog).toHaveBeenCalledTimes(3);
  });
});

describe("a step the client ran itself", () => {
  it("keeps origin cli from the stream and from the saved history", () => {
    const state = liveAfter(liveAfter(EMPTY_LIVE, "message_start", { run_id: "r" }), "tool_use_start", { run_id: "r", tool_call_id: "c1", tool_name: "`ls`", origin: "cli" });
    expect(state.tools[0].cli).toBe(true);
    const ours = liveAfter(state, "tool_use_start", { run_id: "r", tool_call_id: "c2", tool_name: "Notify", origin: "daedalus" });
    expect(ours.tools[1].cli).toBeUndefined();
    const at = new Date(0).toISOString();
    const messages = [
      { role: "user", seq: 1, text: "go", thinking: "", tool_calls: [], tool_results: [], created_at: at },
      { role: "assistant", seq: 2, text: "", thinking: "", created_at: at, tool_results: [],
        tool_calls: [{ id: "c1", name: "`ls`", arguments: {}, origin: "cli" }, { id: "c2", name: "Notify", arguments: {} }] },
    ] as unknown as MessageView[];
    const tools = buildTurns(messages).flatMap((turn) => turn.activity).filter((item) => item.kind === "tool");
    expect(tools.map((item) => item.kind === "tool" && !!item.cli)).toEqual([true, false]);
  });
});
