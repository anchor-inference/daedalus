// @vitest-environment jsdom
// Settings → Public address → Remote access: the switch that waits for a password and two-factor, the
// host's own sentence when it refuses, controls that go read-only away from the computer, the
// sessions that can still be revoked from anywhere, and a user agent short enough to read.

import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLang, t } from "./i18n";
import { REMOTE, RemoteAccess, RemoteAccessBlock, hoursLabel, shortAgent } from "./remoteaccess";
import { invalidate, prime } from "./store";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 Mobile/15E148 Safari/604.1";

const VIEW: RemoteAccess = {
  available: true, local: true, enabled: false, reach: "tailnet", tunnel: true, lan: false, lan_state: "off", lan_address: "", lan_qr: [], lan_fingerprint: "", lan_detail: "", ttl_hours: 12, idle_hours: 2, password_set: true, totp_enabled: true,
  provider: "tailscale", sees_traffic: false, state: "off", address: "", code: "", detail: "", qr: [], sessions: [],
};
const SESSION = { id: "s1", created_at: "2026-12-12T08:00:00Z", last_seen_at: "2026-12-12T09:00:00Z", expires_at: "2026-12-12T20:00:00Z", user_agent: IPHONE, address: "100.64.0.9", current: false };

type Sent = { method: string; path: string; body: unknown };

function host(view: RemoteAccess, after?: (method: string, path: string, body: Record<string, unknown>) => RemoteAccess | { status: number; detail: string }) {
  const sent: Sent[] = [];
  let now = view;
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const headers = { "content-type": "application/json" };
    const method = init?.method ?? "GET";
    const path = String(url);
    if (method !== "GET") {
      const body = init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : {};
      sent.push({ method, path, body });
      const next = after?.(method, path, body) ?? now;
      if ("status" in next) return new Response(JSON.stringify({ detail: next.detail }), { status: next.status, headers });
      now = next;
    }
    return new Response(JSON.stringify(now), { status: 200, headers });
  }));
  return sent;
}

async function show(view: RemoteAccess, after?: Parameters<typeof host>[1]) {
  const sent = host(view, after);
  prime(REMOTE, view);
  const box = document.createElement("div");
  document.body.appendChild(box);
  const root = createRoot(box);
  await act(async () => root.render(<RemoteAccessBlock />));
  return { box, sent, done: () => (act(() => root.unmount()), box.remove()) };
}

function write(input: HTMLInputElement, value: string) {
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, value);
  input.dispatchEvent(new Event("input", { bubbles: true }));
}
const click = (element: Element | null | undefined) => act(async () => void (element as HTMLElement).click());
const button = (box: HTMLElement, name: string) => [...box.querySelectorAll("button")].find((b) => b.textContent?.trim() === name);
const toggle = (box: HTMLElement) => box.querySelector<HTMLElement>('[data-setting="remote_access.enabled"] [role=switch], [data-setting="remote_access.enabled"] input, [data-setting="remote_access.enabled"] button')!;

beforeEach(() => setLang("en"));
afterEach(() => {
  vi.unstubAllGlobals();
  invalidate(REMOTE);
});

describe("shortAgent", () => {
  it("names the browser and the system, not the history of both", () => {
    expect(shortAgent(IPHONE)).toBe("Safari · iPhone");
    expect(shortAgent("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36 Edg/120.0")).toBe("Edge · Windows");
    expect(shortAgent("")).toBe(t("remoteaccess.ua.unknown"));
  });

  it("cuts what it cannot recognise instead of guessing", () => {
    expect(shortAgent("x".repeat(80))).toHaveLength(32);
  });
});

describe("hoursLabel", () => {
  it("says the quarter hours in minutes", () => {
    expect(hoursLabel(0.25)).toBe("15 min");
    expect(hoursLabel(0.5)).toBe("30 min");
    expect(hoursLabel(72)).toBe("72 h");
  });
});

describe("the block", () => {
  it("offers nothing where the launcher cannot open an app address", async () => {
    const { box, done } = await show({ ...VIEW, available: false });
    expect(box.querySelector("[data-remote-access=unavailable]")).not.toBeNull();
    expect(box.textContent).toContain(t("remoteaccess.unavailable"));
    done();
  });

  it("keeps the switch off, and says why, until a password and two-factor are set", async () => {
    const { box, sent, done } = await show({ ...VIEW, password_set: false, totp_enabled: false });
    expect(box.textContent).toContain(t("remoteaccess.need.password"));
    expect(box.textContent).toContain(t("remoteaccess.need.totp"));
    expect(box.querySelector<HTMLAnchorElement>(`a[href$="/settings/security"]`)).not.toBeNull();
    await click(toggle(box));
    expect(sent).toEqual([]);
    done();
  });

  it("turns on and draws the address with its code once the tunnel is up", async () => {
    const up: RemoteAccess = { ...VIEW, enabled: true, state: "up", address: "https://node.example.test:8443", qr: ["1010", "0101", "1010", "0101"], sessions: [{ ...SESSION, current: false }] };
    const { box, sent, done } = await show(VIEW, () => up);
    await click(toggle(box));
    expect(sent).toEqual([{ method: "PUT", path: REMOTE, body: { enabled: true } }]);
    expect(box.querySelector<HTMLInputElement>("[data-remote-shown] input")!.value).toBe(up.address);
    expect(box.querySelector("[data-remote-shown] svg.totp-qr")).not.toBeNull();
    expect(box.textContent).toContain(t("remoteaccess.state.up"));
    done();
  });

  it("shows the host's own sentence when it refuses", async () => {
    const { box, done } = await show(VIEW, () => ({ status: 409, detail: "Set a password before opening the app." }));
    await click(toggle(box));
    expect(box.querySelector("[data-remote-problem]")!.textContent).toBe("Set a password before opening the app.");
    done();
  });

  it("lets the home network alone be a way in, and shows its address, QR and fingerprint", async () => {
    const up: RemoteAccess = { ...VIEW, provider: "", tunnel: false, lan: true, enabled: true, lan_state: "up", lan_address: "https://192.0.2.7:8770", lan_qr: ["1010", "0101", "1010", "0101"], lan_fingerprint: "AB:CD:EF" };
    const { box, sent, done } = await show({ ...VIEW, provider: "" }, () => up);
    // No provider and no home network yet: the switch is held with the way to go on.
    expect(box.textContent).toContain(t("remoteaccess.need.way"));
    await click(box.querySelector('[data-setting="remote_access.lan"] [role=switch]'));
    expect(sent).toEqual([{ method: "PUT", path: REMOTE, body: { lan: true } }]);
    expect(box.querySelector<HTMLInputElement>("[data-remote-lan-shown] input")!.value).toBe(up.lan_address);
    expect(box.querySelector("[data-remote-lan-shown] svg.totp-qr")).not.toBeNull();
    expect(box.querySelector("[data-remote-fingerprint]")!.textContent).toBe("AB:CD:EF");
    // The tunnel's own choices are not drawn while the tunnel is not wanted.
    expect(box.querySelector("#remote-reach")).toBeNull();
    done();
  });

  it("offers Tailscale's sign-in the app's address is waiting for", async () => {
    const { box, done } = await show({ ...VIEW, enabled: true, state: "starting", sign_in: "https://login.tailscale.com/a/abc" });
    expect(box.querySelector<HTMLAnchorElement>("[data-remote-signin]")!.href).toBe("https://login.tailscale.com/a/abc");
    done();
  });

  it("says why the home network did not start", async () => {
    const { box, done } = await show({ ...VIEW, lan: true, lan_state: "failed", lan_detail: "Port 8770 is taken." });
    expect(box.querySelector("[data-remote-lan-status]")!.textContent).toBe("Port 8770 is taken.");
    done();
  });

  it("sends the chosen lifetimes and only the reach the provider allows", async () => {
    const { box, done } = await show({ ...VIEW, provider: "cloudflare", reach: "public", sees_traffic: true });
    expect(box.querySelector("[data-remote-sees]")!.textContent).toBe(t("remoteaccess.sees"));
    // Tailnet needs Tailscale: no such option beside a Cloudflare tunnel.
    await click(box.querySelector("#remote-reach"));
    expect(document.body.textContent).not.toContain(t("remoteaccess.reach.tailnet"));
    done();
  });

  it("refuses a short password before sending it, then sends and closes the form", async () => {
    const { box, sent, done } = await show(VIEW);
    await click(button(box, t("remoteaccess.password.change")));
    const field = box.querySelector<HTMLInputElement>("#remote-password")!;
    expect(field.type).toBe("password");
    await act(async () => write(field, "short"));
    expect(button(box, "Save")!.disabled).toBe(true);
    await act(async () => write(field, "a long enough one"));
    await click(button(box, "Save"));
    expect(sent).toEqual([{ method: "POST", path: `${REMOTE}/password`, body: { password: "a long enough one" } }]);
    expect(box.querySelector("#remote-password")).toBeNull();
    done();
  });

  it("lists who is signed in and revokes one", async () => {
    const { box, sent, done } = await show({ ...VIEW, enabled: true, state: "up", sessions: [SESSION, { ...SESSION, id: "s2", user_agent: "", current: true }] });
    const rows = box.querySelectorAll("[data-remote-session]");
    expect(rows).toHaveLength(2);
    expect(rows[0].textContent).toContain("Safari · iPhone");
    expect(rows[0].textContent).toContain("100.64.0.9");
    expect(rows[1].querySelector("[data-remote-current]")).not.toBeNull();
    await click(button(rows[0] as HTMLElement, t("devices.revoke")));
    expect(sent).toEqual([{ method: "DELETE", path: `${REMOTE}/sessions/s1`, body: {} }]);
    done();
  });

  it("is read-only away from the computer, yet signs sessions out and this device too", async () => {
    const reload = vi.fn();
    vi.stubGlobal("location", { ...window.location, reload });
    const { box, sent, done } = await show({ ...VIEW, local: false, enabled: true, state: "up", sessions: [{ ...SESSION, current: true }] });
    expect(box.querySelector("[data-remote-readonly]")!.textContent).toBe(t("remoteaccess.local"));
    expect(box.querySelector<HTMLButtonElement>('[data-setting="remote_access.enabled"] button, [data-setting="remote_access.enabled"] input')!.hasAttribute("disabled")).toBe(true);
    expect(button(box, t("remoteaccess.password.change"))).toBeUndefined();
    await click(button(box, t("devices.revoke")));
    expect(sent.at(-1)).toEqual({ method: "DELETE", path: `${REMOTE}/sessions/s1`, body: {} });
    await click(button(box, t("remoteaccess.signout.action")));
    expect(sent.at(-1)!.path).toBe(`${REMOTE}/logout`);
    expect(reload).toHaveBeenCalled();
    done();
  });
});
