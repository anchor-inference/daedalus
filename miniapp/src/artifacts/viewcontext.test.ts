// @vitest-environment jsdom
import { afterEach, describe, expect, it } from "vitest";
import { CONTEXT_LIMITS, ViewTracker, attachTracker, buildContext, contextFault, dropContext, takeContext, validPath, type ContextParts } from "./viewcontext";

const parts: ContextParts = {
  artifactId: "dz4q8n",
  version: 2,
  mode: "canvas",
  page: "p1",
  visible: ["Cart.html", "Shipping.html"],
  selected: ["Cart.html#12:0/1/0/0", "Cart.html#14:0/1/0/2"],
  selection: [{ id: "Cart.html#12:0/1/0/0", kind: "element", label: "Your cart" }],
  dirty: false,
  edits: 3,
  errors: [],
};

describe("the view context", () => {
  it("is built in the host's shape and holds by the host's check", () => {
    const context = buildContext(parts)!;
    expect(context).toEqual({
      artifact_id: "dz4q8n", version: 2, mode: "canvas", page: "p1", visible: ["Cart.html", "Shipping.html"],
      selected: ["Cart.html#12:0/1/0/0", "Cart.html#14:0/1/0/2"], selection: [{ id: "Cart.html#12:0/1/0/0", kind: "element", label: "Your cart" }],
      dirty: false, edits: 3, errored: [],
    });
    expect(contextFault(context)).toBe("");
  });

  it("cuts every list to its cap and every field to its grammar", () => {
    const many = Array.from({ length: 40 }, (_, i) => `B${i}.html`);
    const context = buildContext({
      ...parts,
      page: "Line\none\u0007",
      visible: [...many, "../escape.html", "_blob/x.png", ".hidden.html"],
      selected: [...many.map((path, i) => `${path}#${i}:0`), "Cart.html#99999:0", "Cart.html#1:0/1/2/3/4/5/6/7/8/9", "a/b.html#1:0"],
      selection: [...Array.from({ length: 9 }, (_, i) => ({ id: `id${i}`, kind: "element", label: "x".repeat(500) })), { id: "h", kind: "h1", label: "a heading" }],
      words: `two\nlines\u0001${"w".repeat(3000)}`,
      errors: [...many.map((path) => ({ path, message: "boom\u0000" })), { path: "../x.html", message: "no" }],
    })!;
    expect(context.visible).toHaveLength(CONTEXT_LIMITS.visible);
    expect(context.visible).not.toContain("../escape.html");
    expect(context.selected).toHaveLength(CONTEXT_LIMITS.selected);
    expect(context.selection).toHaveLength(CONTEXT_LIMITS.selection);
    expect(context.selection.every((item) => item.label.length <= CONTEXT_LIMITS.label)).toBe(true);
    expect(context.page).toBe("Line one");
    expect(context.words!.length).toBe(CONTEXT_LIMITS.words);
    expect(context.words!.startsWith("two\nlines")).toBe(true);
    expect(context.errored).toHaveLength(CONTEXT_LIMITS.errored);
    expect(context.first_error).toBe("boom");
    expect(contextFault(context)).toBe("");
  });

  it("is dropped whole for an id the host never issues", () => {
    expect(buildContext({ ...parts, artifactId: "Not An Id" })).toBeNull();
  });

  it("is refused by the check for what the host refuses", () => {
    const good = buildContext(parts)!;
    expect(contextFault({ ...good, extra: 1 })).toMatch(/unknown/);
    expect(contextFault({ ...good, mode: "grid" })).toBe("mode");
    expect(contextFault({ ...good, selected: ["Cart.html#1:0/1/2/3/4/5/6/7/8/9"] })).toBe("selected");
    expect(contextFault({ ...good, selection: [{ id: "a", kind: "Element", label: "x" }] })).toBe("selection");
    expect(contextFault({ ...good, selection: [{ id: "a", kind: "element", label: "x", more: 1 }] })).toBe("selection");
    expect(contextFault({ ...good, edits: -1 })).toBe("edits");
    expect(contextFault({ ...good, dirty: "no" })).toBe("dirty");
    expect(contextFault({ ...good, page: "a\nb" })).toBe("page");
    expect(contextFault({ ...good, words: "a\u0000b" })).toBe("words");
    expect(contextFault({ ...good, visible: Array.from({ length: 21 }, (_, i) => `B${i}.html`) })).toBe("visible");
  });

  it("takes paths by the host's rule", () => {
    expect(validPath("screens/Cart.html")).toBe(true);
    expect(validPath("a//b.html")).toBe(false);
    expect(validPath(".env")).toBe(false);
    expect(validPath("x".repeat(201))).toBe(false);
  });
});

describe("a chat's context", () => {
  let detach: (() => void) | null = null;
  afterEach(() => detach?.());

  it("is read when the message goes, and left off one message when dropped", () => {
    let selected = ["Cart.html#12:0/1/0/0"];
    const tracker = new ViewTracker((read) => ({ title: read.label ?? "", count: read.selected?.length ?? 0 }));
    tracker.setReader(() => ({ ...parts, selected, label: "Cart" }));
    detach = attachTracker("s1", tracker);
    expect(tracker.summary()).toEqual({ title: "Cart", count: 1 });
    selected = ["Cart.html#12:0/1/0/0", "Cart.html#14:0/1/0/2"];
    expect(takeContext("s1")!.selected).toHaveLength(2);
    dropContext("s1");
    expect(takeContext("s1")).toBeNull();
    expect(takeContext("s1")).not.toBeNull();
    expect(takeContext("other")).toBeNull();
  });

  it("tells its listeners only when the summary changes", () => {
    let count = 0;
    let label = "Cart";
    const tracker = new ViewTracker((read) => ({ title: read.label ?? "", count: 0 }));
    tracker.setReader(() => ({ ...parts, label }));
    const stop = tracker.subscribe(() => { count += 1; });
    tracker.touch();
    tracker.touch();
    expect(count).toBe(0);
    label = "Shipping";
    tracker.touch();
    expect(count).toBe(1);
    stop();
  });
});
