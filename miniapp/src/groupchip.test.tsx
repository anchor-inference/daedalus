// @vitest-environment jsdom
// The start screen's group chip says exactly where the new chat lands: the group "New chat in group" or the
// focus named for a chat of its own, which the operator may change or clear, and for a chat in a project
// the project's own group, said and not offered.
import { act } from "react";
import { createRoot, Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { SidebarGroup } from "./api";
import { setGroupFocus } from "./groups";
import { GroupChip, useStartGroup } from "./groupui";
import { setLang } from "./i18n";

const groups: SidebarGroup[] = [
  { id: "gw", name: "Work", color: "orange", pinned_at: "", position: 0, created_at: "2026-10-01T00:00:00Z", items: ["site"] },
  { id: "gh", name: "Home", color: "cyan", pinned_at: "", position: 1, created_at: "2026-10-01T00:00:00Z", items: [] },
];
vi.mock("./store", () => ({ useQuery: () => ({ data: { sessions: [], projects: [], groups } }), invalidate: () => undefined }));
vi.mock("./project/NewProject", () => ({ openNewProject: vi.fn() }));

let host: HTMLDivElement;
let root: Root;
let sent = "";

function Chip({ project }: { project: string }) {
  const start = useStartGroup(project);
  // What the start screen sends with the new chat, by the same rule (Start.tsx).
  sent = !project && start.group ? start.group.id : "";
  return <GroupChip start={start} />;
}

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  localStorage.clear();
  setGroupFocus("");
  setLang("en");
  window.history.replaceState(null, "", "/app/agents");
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});
afterEach(async () => { await act(async () => root.unmount()); host.remove(); });

const chip = () => host.querySelector<HTMLElement>(".composer-group")!;

describe("the start screen's group chip", () => {
  it("names the group a chat of its own joins, and lets the operator change or clear it", async () => {
    window.history.replaceState(null, "", "/app/agents?group=gw");
    await act(async () => root.render(<Chip project="" />));
    expect(chip().querySelector(".truncate")?.textContent).toBe("Work");
    expect(sent).toBe("gw");
    await act(async () => chip().click());
    const rows = () => Array.from(document.querySelectorAll<HTMLButtonElement>(".group-pick .project-pick-row"));
    expect(rows().map((r) => r.textContent)).toEqual(["No group", "WWork", "HHome"]);
    await act(async () => rows()[2].click());
    expect(chip().querySelector(".truncate")?.textContent).toBe("Home");
    expect(sent).toBe("gh");
    await act(async () => chip().click());
    await act(async () => rows()[0].click());
    expect(chip().querySelector(".truncate")?.textContent).toBe("No group");
    expect(sent).toBe("");
  });

  it("follows the group shown alone in the column", async () => {
    setGroupFocus("gh");
    await act(async () => root.render(<Chip project="" />));
    expect(chip().querySelector(".truncate")?.textContent).toBe("Home");
    expect(sent).toBe("gh");
  });

  it("says, and does not offer, the group of the project the chat starts in", async () => {
    window.history.replaceState(null, "", "/app/agents?group=gh");
    await act(async () => root.render(<Chip project="site" />));
    expect(chip().querySelector(".truncate")?.textContent).toBe("Work");
    expect(chip().tagName).toBe("SPAN");
    expect(chip().getAttribute("aria-label")).toBe("Lands in Work with its project");
    // Sent nothing: the chat is the project's and the project is in Work already.
    expect(sent).toBe("");
    await act(async () => root.render(<Chip project="loose-project" />));
    expect(host.querySelector(".composer-group")).toBeNull();
  });
});
