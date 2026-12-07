import { describe, expect, it } from "vitest";
import {
  EDGE_BAND, MAX_PANES, MIN_SHARE, STORAGE_KEY, SplitLayout, beside, clampColumnEdge, columnEdges, drop, follow, loadSplit, normalise,
  paneIds, previewOf, rects, saveSplit, single, toggleZoom, withColumnEdge, withRowSplit, without, zoneAt,
} from "./splitgrid";

const close = (a: number, b: number) => Math.abs(a - b) < 1e-9;

function shape(layout: SplitLayout): string[][] {
  return layout.columns.map((column) => column.panes);
}

/** A grid built the way the operator builds one: chats dropped on the right edge of the last pane. */
function columnsOf(...ids: string[]): SplitLayout {
  let layout = single(ids[0]);
  for (const id of ids.slice(1)) layout = drop(layout, id, { target: paneIds(layout).at(-1)!, side: "right" });
  return layout;
}

function full(): SplitLayout {
  let layout = columnsOf("a", "b", "c");
  layout = drop(layout, "d", { target: "a", side: "bottom" });
  layout = drop(layout, "e", { target: "b", side: "bottom" });
  return drop(layout, "f", { target: "c", side: "bottom" });
}

describe("the zones a drag offers", () => {
  const one = single("a");
  it("splits a lone pane on the side the pointer is near, and replaces in the middle", () => {
    expect(zoneAt(one, 0.05, 0.5, "x")).toEqual({ target: "a", side: "left" });
    expect(zoneAt(one, 0.95, 0.5, "x")).toEqual({ target: "a", side: "right" });
    expect(zoneAt(one, 0.5, 0.05, "x")).toEqual({ target: "a", side: "top" });
    expect(zoneAt(one, 0.5, 0.95, "x")).toEqual({ target: "a", side: "bottom" });
    expect(zoneAt(one, 0.5, 0.5, "x")).toEqual({ target: "a", side: "center" });
  });

  it("measures the band against the pane, not the grid", () => {
    const two = columnsOf("a", "b");
    // 0.45 of the grid is near the right edge of the left half.
    expect(zoneAt(two, 0.45, 0.5, "x")).toEqual({ target: "a", side: "right" });
    expect(zoneAt(two, 0.5 * (1 - EDGE_BAND) - 0.01, 0.5, "x")).toEqual({ target: "a", side: "center" });
  });

  it("picks the nearer edge in a corner", () => {
    expect(zoneAt(one, 0.02, 0.1, "x")).toEqual({ target: "a", side: "left" });
    expect(zoneAt(one, 0.1, 0.02, "x")).toEqual({ target: "a", side: "top" });
  });

  it("offers nothing over the dragged chat's own pane", () => {
    expect(zoneAt(columnsOf("a", "b"), 0.25, 0.5, "a")).toBeNull();
  });

  it("does not offer a fourth column: the side falls to a split in the column, then to a replacement", () => {
    const three = columnsOf("a", "b", "c");
    expect(zoneAt(three, 0.02, 0.5, "x")).toEqual({ target: "a", side: "center" });
    expect(zoneAt(three, 0.02, 0.2, "x")).toEqual({ target: "a", side: "top" });
  });

  it("does not offer a third pane in a column", () => {
    const stacked = drop(single("a"), "b", { target: "a", side: "bottom" });
    expect(zoneAt(stacked, 0.5, 0.45, "x")).toEqual({ target: "a", side: "center" });
    // Still room for a column beside.
    expect(zoneAt(stacked, 0.98, 0.45, "x")).toEqual({ target: "a", side: "right" });
  });

  it("counts the room after the dragged chat has left its old place", () => {
    const three = columnsOf("a", "b", "c");
    // Moving c leaves two columns, so a column beside a is on offer again.
    expect(zoneAt(three, 0.02, 0.5, "c")).toEqual({ target: "a", side: "left" });
  });

  it("offers only replacements in a full grid", () => {
    const grid = full();
    expect(paneIds(grid)).toHaveLength(MAX_PANES);
    for (const [x, y] of [[0.01, 0.25], [0.32, 0.25], [0.15, 0.49], [0.15, 0.01]]) {
      expect(zoneAt(grid, x, y, "z")?.side).toBe("center");
    }
  });
});

describe("a drop", () => {
  it("gives halves, then thirds, each new column an even share", () => {
    const two = columnsOf("a", "b");
    expect(shape(two)).toEqual([["a"], ["b"]]);
    expect(two.columns.map((c) => c.width)).toEqual([0.5, 0.5]);
    const three = drop(two, "c", { target: "a", side: "left" });
    expect(shape(three)).toEqual([["c"], ["a"], ["b"]]);
    three.columns.forEach((c) => expect(close(c.width, 1 / 3)).toBe(true));
  });

  it("keeps the operator's proportions for the columns that were there", () => {
    const dragged = withColumnEdge(columnsOf("a", "b"), 1, 0.7);
    const three = drop(dragged, "c", { target: "b", side: "right" });
    const [a, b, c] = three.columns.map((column) => column.width);
    expect(close(c, 1 / 3)).toBe(true);
    expect(close(a / b, 0.7 / 0.3)).toBe(true);
  });

  it("stacks a pane above or below, half and half", () => {
    const top = drop(single("a"), "b", { target: "a", side: "top" });
    expect(shape(top)).toEqual([["b", "a"]]);
    expect(top.columns[0].split).toBe(0.5);
    expect(shape(drop(single("a"), "b", { target: "a", side: "bottom" }))).toEqual([["a", "b"]]);
  });

  it("replaces the chat of the pane it lands in the middle of", () => {
    const next = drop(columnsOf("a", "b"), "c", { target: "b", side: "center" });
    expect(shape(next)).toEqual([["a"], ["c"]]);
    expect(next.focus).toBe("c");
  });

  it("moves a chat that is already in the grid instead of showing it twice", () => {
    const next = drop(columnsOf("a", "b", "c"), "c", { target: "a", side: "bottom" });
    expect(shape(next)).toEqual([["a", "c"], ["b"]]);
    expect(paneIds(next).filter((id) => id === "c")).toHaveLength(1);
    expect(close(next.columns[0].width + next.columns[1].width, 1)).toBe(true);
  });

  it("trades places when a pane is dropped on another's middle", () => {
    const next = drop(columnsOf("a", "b", "c"), "a", { target: "c", side: "center" });
    expect(shape(next)).toEqual([["c"], ["b"], ["a"]]);
  });

  it("falls back to a replacement where a split has no room", () => {
    const three = columnsOf("a", "b", "c");
    expect(shape(drop(three, "d", { target: "b", side: "right" }))).toEqual([["a"], ["d"], ["c"]]);
  });

  it("gives the dropped chat the focus and lifts a zoom", () => {
    const zoomed = toggleZoom(columnsOf("a", "b"), "a");
    expect(zoomed.zoom).toBe("a");
    const next = drop(zoomed, "c", { target: "b", side: "bottom" });
    expect(next.focus).toBe("c");
    expect(next.zoom).toBeNull();
  });

  it("previews exactly the place the drop gives", () => {
    const two = columnsOf("a", "b");
    expect(previewOf(two, "c", { target: "b", side: "bottom" })).toEqual({ x: 0.5, y: 0.5, w: 0.5, h: 0.5 });
    expect(previewOf(two, "c", { target: "a", side: "center" })).toEqual({ x: 0, y: 0, w: 0.5, h: 1 });
    const third = previewOf(two, "c", { target: "b", side: "right" })!;
    expect(close(third.x, 2 / 3) && close(third.w, 1 / 3) && third.h === 1).toBe(true);
  });
});

describe("closing a pane", () => {
  it("gives a column's room to the others and the focus to the pane that grows into it", () => {
    const three = { ...columnsOf("a", "b", "c"), focus: "b" };
    const next = without(three, "b")!;
    expect(shape(next)).toEqual([["a"], ["c"]]);
    next.columns.forEach((c) => expect(c.width).toBeCloseTo(0.5));
    expect(next.focus).toBe("a");
    expect(without({ ...three, focus: "a" }, "a")!.focus).toBe("b");
  });

  it("leaves the other pane of a column the whole column", () => {
    const stacked = drop(columnsOf("a", "b"), "c", { target: "a", side: "bottom" });
    const next = without(stacked, "c")!;
    expect(shape(next)).toEqual([["a"], ["b"]]);
    expect(next.focus).toBe("a");
  });

  it("is nothing once the last pane is closed", () => {
    expect(without(single("a"), "a")).toBeNull();
  });
});

describe("the address and the grid", () => {
  it("focuses the pane that shows the chat the address names", () => {
    const two = columnsOf("a", "b");
    expect(follow(two, "a").focus).toBe("a");
    expect(shape(follow(two, "a"))).toEqual([["a"], ["b"]]);
  });

  it("opens a chat that is in no pane in the focused one", () => {
    const two = { ...columnsOf("a", "b"), focus: "a" };
    const next = follow(two, "z");
    expect(shape(next)).toEqual([["z"], ["b"]]);
    expect(next.focus).toBe("z");
  });

  it("is a single pane with nothing stored", () => {
    expect(follow(null, "a")).toEqual(single("a"));
  });

  it("moves a zoom to the chat the address names", () => {
    const zoomed = toggleZoom(columnsOf("a", "b"), "a");
    expect(follow(zoomed, "b").zoom).toBe("b");
    expect(toggleZoom(zoomed, "a").zoom).toBeNull();
  });
});

describe("open beside", () => {
  it("adds a column right of the focused pane while there is room, then stacks", () => {
    let layout = { ...columnsOf("a", "b"), focus: "a" };
    layout = beside(layout, "c")!;
    expect(shape(layout)).toEqual([["a"], ["c"], ["b"]]);
    layout = beside(layout, "d")!;
    expect(shape(layout)).toEqual([["a"], ["c", "d"], ["b"]]);
    expect(layout.focus).toBe("d");
  });

  it("only focuses a chat that is already there, and refuses a full grid", () => {
    expect(beside(columnsOf("a", "b"), "a")!.focus).toBe("a");
    expect(beside(full(), "z")).toBeNull();
  });
});

describe("the gutters", () => {
  it("hold a column edge at the minimum share from its neighbours", () => {
    const three = columnsOf("a", "b", "c");
    const edges = columnEdges(three);
    expect(clampColumnEdge(three, 1, 0)).toBeCloseTo(MIN_SHARE);
    expect(clampColumnEdge(three, 1, 0.99)).toBeCloseTo(edges[2] - MIN_SHARE);
    const moved = withColumnEdge(three, 2, 0.9);
    expect(moved.columns[0].width).toBeCloseTo(1 / 3);
    expect(moved.columns[2].width).toBeCloseTo(MIN_SHARE);
    expect(moved.columns.reduce((sum, c) => sum + c.width, 0)).toBeCloseTo(1);
  });

  it("hold a row split inside the bounds, and only in a column of two", () => {
    const stacked = drop(single("a"), "b", { target: "a", side: "bottom" });
    expect(withRowSplit(stacked, 0, 0.01).columns[0].split).toBe(MIN_SHARE);
    expect(withRowSplit(single("a"), 0, 0.3)).toEqual(single("a"));
  });

  it("place panes from the shares", () => {
    const stacked = withRowSplit(drop(columnsOf("a", "b"), "c", { target: "b", side: "top" }), 1, 0.25);
    expect(rects(stacked).get("c")).toEqual({ x: 0.5, y: 0, w: 0.5, h: 0.25 });
    expect(rects(stacked).get("b")).toEqual({ x: 0.5, y: 0.25, w: 0.5, h: 0.75 });
  });
});

describe("what the window keeps", () => {
  it("repairs what storage holds rather than failing the page", () => {
    expect(normalise(null)).toBeNull();
    expect(normalise({ columns: [] })).toBeNull();
    const repaired = normalise({
      columns: [{ panes: ["a", "a", "b", "c"], width: 3 }, { panes: [42] }, { panes: ["d"], width: -1, split: 9 }, { panes: ["e"] }],
      focus: "nobody",
      zoom: "d",
    })!;
    expect(shape(repaired)).toEqual([["a", "b"], ["d"]]);
    expect(repaired.columns.reduce((sum, c) => sum + c.width, 0)).toBeCloseTo(1);
    expect(repaired.columns.every((c) => c.width >= MIN_SHARE)).toBe(true);
    expect(repaired.columns[1].split).toBe(1 - MIN_SHARE);
    expect(repaired.focus).toBe("a");
    expect(repaired.zoom).toBe("d");
  });

  it("survives a reload, and forgets a grid of one", () => {
    const store = new Map<string, string>();
    const storage = { getItem: (k: string) => store.get(k) ?? null, setItem: (k: string, v: string) => void store.set(k, v), removeItem: (k: string) => void store.delete(k) };
    const grid = drop(columnsOf("a", "b"), "c", { target: "a", side: "bottom" });
    saveSplit(grid, storage);
    expect(loadSplit(storage)).toEqual(grid);
    saveSplit(single("a"), storage);
    expect(store.has(STORAGE_KEY)).toBe(false);
    store.set(STORAGE_KEY, "{not json");
    expect(loadSplit(storage)).toBeNull();
  });
});
