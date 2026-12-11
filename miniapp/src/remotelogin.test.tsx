// @vitest-environment jsdom
// The remote door's sign-in: a password and a code and nothing else, the host's sentence when it says
// no, and the wait when it throttles.

import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLang, t } from "./i18n";
import { RemoteLoginForm, waitText } from "./remotelogin";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

function write(input: HTMLInputElement, value: string) {
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, value);
  input.dispatchEvent(new Event("input", { bubbles: true }));
}

async function draw(answer: Response) {
  const fetcher = vi.fn(async () => answer);
  vi.stubGlobal("fetch", fetcher);
  const done = vi.fn();
  const box = document.createElement("div");
  document.body.appendChild(box);
  const root = createRoot(box);
  await act(async () => root.render(<RemoteLoginForm onDone={done} />));
  const submit = async (password: string, code: string) => {
    await act(async () => write(box.querySelector<HTMLInputElement>("#remote-login-password")!, password));
    await act(async () => write(box.querySelector<HTMLInputElement>("#remote-login-code")!, code));
    const send = box.querySelector("button[type=submit]") as HTMLButtonElement;
    await act(async () => send.click());
  };
  return { box, fetcher, done, submit, cleanup: () => (act(() => root.unmount()), box.remove()) };
}

const json = (body: unknown, status: number, headers: Record<string, string> = {}) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json", ...headers } });

beforeEach(() => setLang("en"));
afterEach(() => vi.unstubAllGlobals());

describe("the remote sign-in", () => {
  it("asks for a masked password and a code, and sends both", async () => {
    const { box, fetcher, done, submit, cleanup } = await draw(json({ ok: true }, 200));
    expect(box.querySelector<HTMLInputElement>("#remote-login-password")!.type).toBe("password");
    expect(box.querySelector<HTMLButtonElement>("button[type=submit]")!.disabled).toBe(true);
    await submit("correct horse battery", " 123456 ");
    const [url, init] = fetcher.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/remote-access/login");
    expect(JSON.parse(String(init.body))).toEqual({ password: "correct horse battery", code: "123456" });
    expect(done).toHaveBeenCalled();
    cleanup();
  });

  it("says a wrong password or code in the page's language and empties what was typed", async () => {
    const { box, done, submit, cleanup } = await draw(json({ detail: "the password or the code is not right" }, 400));
    await submit("wrong password!", "000000");
    expect(box.querySelector("[role=alert]")!.textContent).toBe(t("login.remote.wrong"));
    expect(box.querySelector<HTMLInputElement>("#remote-login-password")!.value).toBe("");
    expect(done).not.toHaveBeenCalled();
    cleanup();
  });

  it("says how long to wait when throttled, once", async () => {
    const { box, submit, cleanup } = await draw(json({ detail: "Too many tries." }, 429, { "Retry-After": "600" }));
    await submit("wrong password!", "000000");
    expect(box.querySelector("[role=alert]")!.textContent).toBe(t("login.remote.wait", { t: waitText(600) }));
    expect(waitText(600)).toBe("10 minutes");
    cleanup();
  });
});

describe("waitText", () => {
  it("never says zero minutes", () => {
    expect(waitText(5)).toBe("1 minute");
  });
});
