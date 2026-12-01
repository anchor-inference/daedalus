// @vitest-environment jsdom
// A helper's report on its card is the helper's answer, written in the answer shapes. It was a plain paragraph,
// so a report that summed its work up in figures showed ":::stats" and the lines under it as text.
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it } from "vitest";
import type { SubagentView } from "./api";
import { setLang } from "./i18n";
import { SubagentCard } from "./subagents";

let host: HTMLDivElement;
let root: Root;

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  setLang("en");
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
});

it("draws a helper's report as an answer is drawn", () => {
  const now = Date.now();
  const child = {
    session_id: "h1", name: "Trains", title: "Compare trains", brief: "Compare trains", status: "idle", running: false, parked: null,
    reports_held: 0, model: "m", provider: "p", effort: "medium", where: "container", created_at: new Date(now - 60000).toISOString(),
    last_activity_at: new Date(now - 30000).toISOString(), finished_at: new Date(now - 30000).toISOString(), run_started_at: null, activity: null,
    report: { at: new Date(now - 30000).toISOString(), cause: "completed", summary: "Two trains compared.\n\n:::stats\n2 h 15 — Nozomi\n==2 h 40 — Hikari==\n:::\n\nSee **Nozomi**.", delivered: true, delivered_at: new Date(now - 30000).toISOString() },
  } as unknown as SubagentView;
  act(() => root.render(<SubagentCard child={child} now={now} onOpen={() => undefined} onOpenFull={() => undefined} onStop={() => undefined} />));
  const report = host.querySelector("[data-subagent-report]");
  expect(report?.querySelectorAll(".rstat")).toHaveLength(2);
  expect(report?.querySelector("b")?.textContent).toBe("Nozomi");
  expect(report?.textContent).not.toContain(":::");
});
