// @vitest-environment jsdom
// The picker's way to make a project: a last row always in view, and a search that finds nothing
// offering to make one by that name.
import { act } from "react";
import { createRoot, Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Project } from "./api";
import { setLang } from "./i18n";
import { ProjectPickList } from "./projectpick";

const project = (id: string, name: string) => ({ id, name, folders: [{ id: "f", path: `/work/${id}`, position: 0, env: "container", reachable: true }], settings: {} }) as unknown as Project;

let host: HTMLDivElement;
let root: Root;
beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  setLang("en");
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
});
afterEach(() => { act(() => root.unmount()); host.remove(); });

function type(text: string) {
  const input = host.querySelector<HTMLInputElement>(".project-pick-search input")!;
  const set = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
  act(() => { set.call(input, text); input.dispatchEvent(new Event("input", { bubbles: true })); });
  return input;
}

describe("making a project from the picker", () => {
  it("ends the list with New project, outside the scrolling list so it is always in view", () => {
    const create = vi.fn();
    act(() => root.render(<ProjectPickList projects={[project("a", "Bakery"), project("b", "Support")]} target="" onPick={() => undefined} onCreate={create} />));
    const row = host.querySelector<HTMLButtonElement>(".project-pick > [data-action='new-project']")!;
    expect(row.textContent).toContain("New project…");
    expect(row.closest(".project-pick-list")).toBeNull();
    act(() => row.click());
    expect(create).toHaveBeenCalledWith("");
  });

  it("offers to make the project a search did not find, by click and by Enter", () => {
    const create = vi.fn();
    const pick = vi.fn();
    act(() => root.render(<ProjectPickList projects={[project("a", "Bakery")]} target="" onPick={pick} onCreate={create} />));
    const input = type("Courier rates");
    const row = host.querySelector<HTMLButtonElement>("[data-action='new-project']")!;
    expect(row.textContent).toContain("Create project «Courier rates»");
    act(() => input.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true })));
    expect(create).toHaveBeenCalledWith("Courier rates");
    expect(pick).not.toHaveBeenCalled();
    // A search that does find one keeps Enter for picking it, and the row for a plain new project.
    type("bak");
    expect(host.querySelector("[data-action='new-project']")!.textContent).toContain("New project…");
    act(() => host.querySelector<HTMLInputElement>(".project-pick-search input")!.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true })));
    expect(pick).toHaveBeenCalledWith("a");
  });
});
