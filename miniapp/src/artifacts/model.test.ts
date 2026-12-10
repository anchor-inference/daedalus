import { describe, expect, it } from "vitest";
import { artifactIds, besideChat, bounds, fitScale, fitView, frameSrc, liveBoards, parseDesign, turnArtifacts, visibleRect, zoomAround, ZOOM_MAX, ZOOM_MIN, type Artboard } from "./model";
import { readBridge, tweakValues } from "./bridge";
import type { Activity } from "../turns";

const INDEX = JSON.stringify({
  v: 1,
  title: "Shop",
  pages: [{ id: "p1", name: "Flows" }, { id: "p2", name: "Mobile" }],
  boards: {
    "Main.html": { x: 0, y: 0, w: 1280, h: 800, title: "Landing", page: "p1", expand: "fill", is_interactive: true, radius: 8 },
    "Cart.html": { x: 1360, y: 0, w: 99999, h: 10, page: "p1" },
    "Phone.html": { x: 0, y: 0, w: 390, h: 844, page: "p2" },
    "Lost.html": { x: "left", y: 0, w: 390, h: 844, page: "nowhere" },
    "Broken.html": "not an object",
  },
  order: ["Cart.html", "Ghost.html", "Main.html"],
  notes: { t1: { x: 0, y: -300, text: "Flows", kind: "title", maxW: 1840 }, n1: { x: 1400, y: 0, w: 240, text: "Why", fill: "magenta" } },
  extra: { kept: true },
});

describe("the design index", () => {
  it("is read leniently: sizes clamped, unknown pages and fills defaulted, bad entries dropped", () => {
    const design = parseDesign(INDEX)!;
    expect(design.title).toBe("Shop");
    expect(design.pages.map((page) => page.id)).toEqual(["p1", "p2"]);
    // `order` first (a name with no artboard dropped), then the rest in the index's order.
    expect(design.boards.map((board) => board.path)).toEqual(["Cart.html", "Main.html", "Phone.html", "Lost.html"]);
    const cart = design.boards[0];
    expect([cart.w, cart.h]).toEqual([8000, 40]);
    expect(cart.title).toBe("");
    const main = design.boards[1];
    expect(main).toMatchObject({ title: "Landing", fill: true, interactive: true, radius: 8, page: "p1" });
    const lost = design.boards[3];
    expect(lost.x).toBe(0);
    expect(lost.page).toBe("p1");
    expect(design.notes).toEqual([
      expect.objectContaining({ id: "t1", kind: "title", maxW: 1840, page: "p1" }),
      expect.objectContaining({ id: "n1", kind: "sticky", w: 240, fill: "yellow" }),
    ]);
  });

  it("is null when the text is not JSON, and a design with no pages puts everything on none", () => {
    expect(parseDesign("{nope")).toBeNull();
    const design = parseDesign(JSON.stringify({ boards: { "A.html": { x: 0, y: 0, w: 100, h: 100, page: "p1" } } }))!;
    expect(design.pages).toEqual([]);
    expect(design.boards[0].page).toBeNull();
    expect(design.launch).toEqual({ view: "canvas", file: null });
  });

  it("opens focused on the launch file only when the design has it", () => {
    expect(parseDesign(JSON.stringify({ launch: { view: "focused", file: "A.html" }, boards: { "A.html": {} } }))!.launch).toEqual({ view: "focused", file: "A.html" });
    expect(parseDesign(JSON.stringify({ launch: { view: "focused", file: "B.html" }, boards: { "A.html": {} } }))!.launch).toEqual({ view: "focused", file: null });
  });
});

function board(path: string, x: number, y: number, w = 400, h = 300): Artboard {
  return { path, x, y, w, h, title: "", page: null, fill: false, interactive: false, radius: 0 };
}

describe("the canvas's geometry", () => {
  it("fits the content inside the window with room for the strips, never closer than 1:1", () => {
    const box = bounds([board("a", 0, 0, 1280, 800), board("b", 1360, 0, 1280, 800)])!;
    expect(box).toEqual({ x: 0, y: 0, w: 2640, h: 800 });
    const view = fitView(box, 1000, 700, 40);
    expect(view.zoom).toBeCloseTo(920 / 2640, 5);
    // The content's middle lands in the middle of what is left under the strip's room.
    expect(view.x + (box.x + box.w / 2) * view.zoom).toBeCloseTo(500, 5);
    const small = fitView({ x: 0, y: 0, w: 100, h: 100 }, 1000, 700, 40);
    expect(small.zoom).toBe(1);
  });

  it("keeps the point under the cursor in place while zooming, within the limits", () => {
    const view = { x: 10, y: 20, zoom: 1 };
    const next = zoomAround(view, 2, 110, 120);
    // The canvas point (100, 100) was under (110, 120) and still is.
    expect(next.x + 100 * next.zoom).toBeCloseTo(110);
    expect(next.y + 100 * next.zoom).toBeCloseTo(120);
    expect(zoomAround(view, 1000, 0, 0).zoom).toBe(ZOOM_MAX);
    expect(zoomAround(view, 0.00001, 0, 0).zoom).toBe(ZOOM_MIN);
  });

  it("runs only the artboards near the window, nearest first, at most the cap", () => {
    const boards = [board("near", 0, 0), board("edge", 1400, 0), board("far", 5000, 5000)];
    const view = { x: 0, y: 0, zoom: 1 };
    expect(visibleRect(view, 1000, 600, 0.5)).toEqual({ x: -500, y: -300, w: 2000, h: 1200 });
    expect([...liveBoards(boards, view, 1000, 600)].sort()).toEqual(["edge", "near"]);
    expect([...liveBoards(boards, view, 1000, 600, 1)]).toEqual(["near"]);
    expect(liveBoards(boards, view, 0, 0).size).toBe(0);
  });

  it("shows a focused frame whole, scaled down and never up", () => {
    expect(fitScale(1280, 800, 640, 800)).toBe(0.5);
    expect(fitScale(390, 844, 1440, 900)).toBe(1);
  });
});

describe("a frame's address", () => {
  const files = [
    { path: "Main.html", sha256: "aaaaaaaaaaaaaaaa", size: 1, content_type: "text/html" },
    { path: "Cart.html", sha256: "bbbbbbbbbbbbbbbb", size: 1, content_type: "text/html" },
    { path: "canvas.json", sha256: "cccccccccccccccc", size: 1, content_type: "application/json" },
    { path: "styles/site.css", sha256: "dddddddddddddddd", size: 1, content_type: "text/css" },
  ];

  it("changes with the artboard's own bytes and its shared files, not with another artboard or the index", () => {
    const base = "http://127.0.0.1:9/a/tok/";
    const first = frameSrc(base, "Main.html", files);
    expect(first.startsWith(`${base}Main.html?h=aaaaaaaaaaaa.`)).toBe(true);
    const otherBoard = files.map((file) => (file.path === "Cart.html" ? { ...file, sha256: "eeee" } : file.path === "canvas.json" ? { ...file, sha256: "ffff" } : file));
    expect(frameSrc(base, "Main.html", otherBoard)).toBe(first);
    const style = files.map((file) => (file.path === "styles/site.css" ? { ...file, sha256: "9999" } : file));
    expect(frameSrc(base, "Main.html", style)).not.toBe(first);
    expect(frameSrc(base, "dir/My page.html", [])).toBe(`${base}dir/My%20page.html`);
  });
});

describe("links in the conversation", () => {
  it("finds each artifact a text links to, once", () => {
    expect(artifactIds("made /app/artifacts/ab12cd and /app/artifacts/ab12cd, see /app/artifacts/xy_9-z.")).toEqual(["ab12cd", "xy_9-z"]);
  });

  it("draws a card for what a turn made or changed, not for what it only looked up", () => {
    const tool = (name: string, result: string, extra: Partial<{ running: boolean; error: boolean }> = {}): Activity => ({ kind: "tool", id: name + result, name, args: {}, result, running: false, ...extra });
    const items: Activity[] = [
      tool("ArtifactCreate", '{"id":"a1","link":"/app/artifacts/a1"}'),
      tool("ArtifactList", "/app/artifacts/a2 /app/artifacts/a3"),
      tool("ArtifactWrite", "version 2 of /app/artifacts/b1"),
      tool("ArtifactWrite", "/app/artifacts/a1 version 3"),
      tool("ArtifactEdit", "/app/artifacts/c1", { error: true }),
      tool("ArtifactEdit", "/app/artifacts/d1", { running: true }),
      tool("Write", "/app/artifacts/zz"),
    ];
    expect(turnArtifacts(items)).toEqual(["b1", "a1"]);
  });

  it("opens beside the chat on a chat's address, and nowhere else", () => {
    expect(besideChat("a1", { pathname: "/app/agents/s1", search: "?panel=canvas&canvas=c1&with=s2" })).toBe("/app/agents/s1?panel=artifacts&with=s2&artifact=a1");
    expect(besideChat("a1", { pathname: "/app/orchestration", search: "" })).toBeNull();
  });
});

describe("the bridge", () => {
  it("reads only the app's envelope", () => {
    expect(readBridge({ type: "ready" })).toBeNull();
    expect(readBridge("text")).toBeNull();
    expect(readBridge({ dae: 1, type: "navigate" })).toBeNull();
    expect(readBridge({ dae: 1, type: "ready", title: "Landing", size: { w: 1280, h: 800 }, tweaks: { "--accent": { editor: "color", default: "#e8251a" }, bad: 3 } })).toEqual({
      type: "ready", title: "Landing", size: { w: 1280, h: 800 }, tweaks: { "--accent": { editor: "color", default: "#e8251a" } },
    });
    expect(readBridge({ dae: 1, type: "error", message: "boom", source: "Main.html", line: 12 })).toEqual({ type: "error", message: "boom", source: "Main.html", line: 12 });
    expect(readBridge({ dae: 1, type: "error", message: "boom" })).toEqual({ type: "error", message: "boom", source: "", line: null });
  });

  it("reads what a page says while elements are chosen in it", () => {
    const element = { tid: 3, path: "0/1/0", tagName: "h1", rect: { x: 8, y: 16, w: 320, h: 48 }, computed: { fontSize: "20px", bad: 3 }, parent: { display: "flex", flexDirection: "column", alignItems: "center" }, text: "Cart", editable: true };
    expect(readBridge({ dae: 1, type: "select", ...element, selection: [{ tid: 1, path: "0/1", tagName: "header" }, { tid: 3, path: "0/1/0", tagName: "h1" }, { tid: -1, path: "x" }] })).toEqual({
      type: "select",
      pointer: false,
      point: null,
      items: [{ tid: 1, path: "0/1", tag: "header" }, { tid: 3, path: "0/1/0", tag: "h1" }],
      live: { tid: 3, path: "0/1/0", tag: "h1", rect: { x: 8, y: 16, w: 320, h: 48 }, computed: { fontSize: "20px" }, parent: { display: "flex", flexDirection: "column", alignItems: "center" }, text: "Cart", editable: true },
    });
    // Nothing chosen is said as a selection of nothing.
    expect(readBridge({ dae: 1, type: "select", tid: null, path: null, selection: [], pointer: true })).toEqual({ type: "select", items: [], live: null, pointer: true, point: null });
    // A press says where it landed, for a comment pinned to that spot of the element.
    expect(readBridge({ dae: 1, type: "select", tid: 3, path: "0/1/0", tagName: "h1", selection: [{ tid: 3, path: "0/1/0", tagName: "h1" }], pointer: true, point: { x: 40, y: 12, sx: 0, sy: "far" } })).toMatchObject({ pointer: true, point: { x: 40, y: 12, sx: 0, sy: 0 } });
    expect(readBridge({ dae: 1, type: "text", tid: 3, path: "0/1/0", text: "Your cart" })).toEqual({ type: "text", tid: 3, path: "0/1/0", text: "Your cart" });
    expect(readBridge({ dae: 1, type: "text", tid: 3, path: "../x", text: "Your cart" })).toBeNull();
    expect(readBridge({ dae: 1, type: "key", key: "z", code: "KeyZ", ctrl: true, shift: false })).toEqual({ type: "key", key: "z", code: "KeyZ", ctrl: true, shift: false, alt: false });
    expect(readBridge({ dae: 1, type: "wheel", dx: 0, dy: -120, unit: 0, ctrl: true, x: 40, y: "nine" })).toEqual({ type: "wheel", dx: 0, dy: -120, unit: 0, ctrl: true, x: 40, y: 0 });
  });

  it("starts a frame's tweaks at their defaults, under the values set since", () => {
    expect(tweakValues({ "--accent": { editor: "color", default: "#e8251a" }, "--density": { editor: "enum", default: "cozy" } }, { "--density": "compact" })).toEqual({ "--accent": "#e8251a", "--density": "compact" });
    // A number and a boolean stay what they are: the page gives a range its unit only for a number.
    expect(tweakValues({ "--radius": { editor: "range", default: 12, unit: "px" }, "--promo": { editor: "boolean", default: true } }, undefined)).toEqual({ "--radius": 12, "--promo": true });
    expect(tweakValues(null, undefined)).toEqual({});
  });
});
