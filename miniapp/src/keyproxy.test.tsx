// @vitest-environment jsdom
// The key proxy's card is where the keys are typed, so it is where the screen has to say that a command the
// agent runs could read them: on macOS, on Windows and with the sandbox off, nothing hides keyproxy.env.

import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLang, t } from "./i18n";
import { ClientVersions, KeyproxyCard, type KeyproxySettings } from "./keyproxy";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const VIEW: KeyproxySettings = { reachable: true, state: "ok", writable: true, upstreams: [] };

async function show(view: KeyproxySettings): Promise<{ box: HTMLDivElement; done: () => void }> {
  const answer = (url: string) => (url.includes("/clients") ? { reachable: false, state: "none", clients: [] } : view);
  vi.stubGlobal("fetch", vi.fn(async (url: string) => new Response(JSON.stringify(answer(String(url))), { status: 200, headers: { "content-type": "application/json" } })));
  const box = document.createElement("div");
  document.body.appendChild(box);
  const root = createRoot(box);
  act(() => root.render(<KeyproxyCard toast={() => undefined} />));
  await act(async () => undefined);
  await act(async () => undefined);
  return { box, done: () => (act(() => root.unmount()), box.remove()) };
}

describe("the key proxy's card", () => {
  beforeEach(() => setLang("en"));
  afterEach(() => vi.unstubAllGlobals());

  it("says the keys are readable where nothing hides them", async () => {
    const { box, done } = await show({ ...VIEW, keys_hidden: false });
    expect(box.querySelector("[data-keys-readable]")?.textContent).toBe(t("keyproxy.keys.readable"));
    done();
  });

  it("says nothing where the sandbox hides them, or where the host did not say", async () => {
    for (const view of [{ ...VIEW, keys_hidden: true }, VIEW]) {
      const { box, done } = await show(view);
      expect(box.querySelector(".keyproxy-card")).not.toBeNull();
      expect(box.querySelector("[data-keys-readable]")).toBeNull();
      done();
    }
  });
});

describe("a client one release behind", () => {
  beforeEach(() => setLang("en"));
  afterEach(() => vi.unstubAllGlobals());

  const row = { name: "codex", label: "Codex CLI", logged_in: true, version: "0.169.0", source: "probe", pinned_by: null, latest: "0.175.0", checked_at: null, check_error: null, stale: true, kept_on_update: [], previous_version: null, pending: false, reverted: null };

  async function clientsCard(client: Record<string, unknown>) {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ reachable: true, state: "ok", writable: true, clients: [client] }), { status: 200, headers: { "content-type": "application/json" } })));
    const box = document.createElement("div");
    document.body.appendChild(box);
    const root = createRoot(box);
    act(() => root.render(<ClientVersions toast={() => undefined} />));
    await act(async () => undefined);
    await act(async () => undefined);
    return { box, done: () => (act(() => root.unmount()), box.remove()) };
  }

  it("offers Update only for a release the key proxy can present, and otherwise says how to get there", async () => {
    let { box, done } = await clientsCard({ ...row, updatable: false, upgrade: "npm install -g @openai/codex@latest" });
    expect(box.querySelector("[data-action='update']")).toBeNull();
    expect(box.querySelector("[data-measure='codex']")?.textContent).toContain("npm install -g @openai/codex@latest");
    done();
    ({ box, done } = await clientsCard({ ...row, updatable: true }));
    expect(box.querySelector("[data-action='update']")).not.toBeNull();
    expect(box.querySelector("[data-measure]")).toBeNull();
    done();
    // An older key proxy does not say: the button stays, as it always was.
    ({ box, done } = await clientsCard(row));
    expect(box.querySelector("[data-action='update']")).not.toBeNull();
    done();
  });
});
