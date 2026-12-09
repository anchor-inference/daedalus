// @vitest-environment jsdom
// The update channel in Settings → About: Stable by default, Beta on a press — which carries the
// launcher's first look at main — the offer of main's newer commit with what it brings, and the
// update the launcher runs, watched through the minutes the server is away and ended by loading the
// new app. A Docker stack has no channel and is told why instead.

import { act } from "react";
import { createRoot, Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLang } from "./i18n";

const calls = vi.hoisted(() => ({
  state: {} as Record<string, unknown>,
  /** What the next read answers; a function so a test can make the server go away. */
  read: null as null | (() => unknown),
  posted: [] as [string, unknown][],
  answers: {} as Record<string, unknown>,
}));
vi.mock("./api", () => ({
  ApiError: class ApiError extends Error {},
  api: {
    get: async (path: string) => {
      if (path !== "/api/system/launcher") throw new Error(`unexpected read ${path}`);
      if (calls.read) return calls.read();
      return calls.state;
    },
    post: async (path: string, body?: unknown) => {
      calls.posted.push([path, body]);
      if (path in calls.answers) return calls.answers[path];
      return calls.state;
    },
  },
}));

import { DesktopAppCard } from "./updatedialog";
import { codeStage, codeVersion, onCodeUpdated, refreshLauncher, type LauncherCode, type LauncherState } from "./updates";

const MAIN = "3f2a1bc9d0e8f7a6b5c4d3e2f1a0b9c8d7e6f5a4";
const RELEASE = "2222222222222222222222222222222222222222";
const idle = { state: "idle" as const, error: "", at: "" };
const code = (over: Partial<LauncherCode> = {}): LauncherCode => ({
  channel: "stable", current: { commit: RELEASE, short: "2222222", at: "2026-12-05T20:00:00Z" }, offer: null, checked_at: "", error: "", update: idle, ...over,
});
const offer = {
  commit: MAIN, short: "3f2a1bc", at: "2026-12-09T08:00:00Z", subject: "Let the operator choose the update channel", url: "https://example.invalid/compare",
  commits: [{ commit: MAIN, subject: "Let the operator choose the update channel" }, { commit: "4".repeat(40), subject: "Keep the app with its host" }], more: false,
};
const launcher = (over: Partial<LauncherState> = {}): LauncherState => ({
  connected: true, native: true, version: "1.0.0", upgrade: null, installable: true, checked_at: "", error: "",
  download: { state: "idle", done: 0, total: 0, error: "", ready: false }, code: code(), ...over,
});

let host: HTMLDivElement;
let root: Root;
const toasts: string[] = [];

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  setLang("en");
  calls.posted = [];
  calls.answers = {};
  calls.read = null;
  toasts.length = 0;
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});
afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
});

async function show(state: LauncherState) {
  calls.state = state as unknown as Record<string, unknown>;
  await act(async () => root.render(<DesktopAppCard toast={(text) => toasts.push(text)} />));
  await act(async () => { await refreshLauncher(); });
}
const radio = (id: string) => document.querySelector<HTMLButtonElement>(`[role="radio"][data-value="${id}"]`);
const text = (selector: string) => document.querySelector(selector)?.textContent ?? "";

describe("what the card shows of the channel", () => {
  it("reads the stage from the launcher's answer alone", () => {
    expect(codeStage(null)).toBe("none");
    expect(codeStage(launcher({ code: null }))).toBe("none");
    expect(codeStage(launcher({ native: false }))).toBe("docker");
    expect(codeStage(launcher())).toBe("stable");
    expect(codeStage(launcher({ code: code({ channel: "beta" }) }))).toBe("latest");
    expect(codeStage(launcher({ code: code({ channel: "beta", offer }) }))).toBe("offer");
    expect(codeStage(launcher({ code: code({ channel: "beta", error: "HTTP 403" }) }))).toBe("error");
    // An update in flight wins over everything: the app is about to go away and must say so.
    expect(codeStage(launcher({ code: code({ channel: "beta", offer, update: { state: "running", error: "", at: "" } }) }))).toBe("updating");
    expect(codeVersion(MAIN)).toBe("main @ 3f2a1bc");
  });

  it("explains a Docker stack instead of offering a switch that cannot work", async () => {
    await show(launcher({ native: false }));
    expect(radio("beta")).toBeNull();
    expect(document.querySelector('[data-update-channel="docker"]')?.textContent).toContain("Docker");
  });

  it("offers nothing to a launcher older than the channel", async () => {
    await show(launcher({ code: undefined }));
    expect(radio("beta")).toBeNull();
    expect(document.querySelector("[data-update-channel]")).toBeNull();
  });
});

describe("the switch and the update", () => {
  it("is Stable by default, and Beta's first look at main comes back with the switch", async () => {
    await show(launcher());
    expect(radio("stable")?.getAttribute("aria-checked")).toBe("true");
    expect(text("[data-update-channel]")).toContain("Only signed releases");
    expect(document.querySelector("[data-code-status]")).toBeNull();

    calls.answers["/api/system/launcher/channel"] = launcher({ code: code({ channel: "beta", offer, checked_at: "2026-12-09T09:00:00Z" }) });
    await act(async () => radio("beta")!.click());
    // The first reader also asks the launcher to check once; only the switch's own write matters here.
    expect(calls.posted.filter(([path]) => path.endsWith("/channel"))).toEqual([["/api/system/launcher/channel", { channel: "beta" }]]);
    expect(radio("beta")?.getAttribute("aria-checked")).toBe("true");
    // What Beta means, and what it does not change, beside the switch.
    expect(text("[data-update-channel]")).toContain("The desktop app and its launcher still update only with a release");
    expect(text("[data-code-status]")).toContain("main @ 3f2a1bc is available");
    expect(text("[data-code-subject]")).toBe("Let the operator choose the update channel");
  });

  it("lists what the update brings and watches it through the server's absence to the new app", async () => {
    await show(launcher({ code: code({ channel: "beta", offer }) }));
    await act(async () => document.querySelector<HTMLButtonElement>("[data-code-open]")!.click());
    const listed = Array.from(document.querySelectorAll("[data-code-commits] li")).map((li) => li.textContent);
    expect(listed).toEqual(["3f2a1bc Let the operator choose the update channel", "4444444 Keep the app with its host"]);

    let reloaded = 0;
    onCodeUpdated(() => { reloaded += 1; });
    calls.answers["/api/system/launcher/update-code"] = { started: true };
    // The launcher stops the server for the move: every read fails until it is back.
    calls.read = () => { throw new Error("connection refused"); };
    await act(async () => document.querySelector<HTMLButtonElement>('[data-code-action="update"]')!.click());
    expect(calls.posted.at(-1)?.[0]).toBe("/api/system/launcher/update-code");
    expect(text("[data-code-status]")).toContain("Updating");
    expect(reloaded).toBe(0);

    // Back on the new code: the page is the old app, and loads the new one.
    calls.read = null;
    calls.state = launcher({ code: code({ channel: "beta", current: { commit: MAIN, short: "3f2a1bc", at: offer.at }, update: { state: "done", error: "", at: "x" } }) }) as unknown as Record<string, unknown>;
    await act(async () => { await refreshLauncher(); });
    expect(reloaded).toBe(1);
  });

  it("says why the last update was put back", async () => {
    await show(launcher({ code: code({ channel: "beta", offer, update: { state: "failed", error: "the update failed and was rolled back: npm run build failed", at: "x" } }) }));
    expect(text("[data-code-failed]")).toContain("npm run build failed");
    expect(text("[data-code-failed]")).toContain("put back as it was");
  });
});
