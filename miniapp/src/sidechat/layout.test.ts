// Where a side chat stands: its share of the right panel when docked, and its floating window's place
// and size — first, after a drag or a resize, on a smaller screen, and as remembered.
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  COMPOSER_CLEARANCE, EDGE, MIN_PART, MIN_WINDOW, SPLIT_DEFAULT, SPLIT_KEY, WINDOW_KEY,
  clampPosition, clampRect, clampSplit, defaultRect, moveRect, readRect, readSplit, resizeRect, splitAt, windowSize, writeRect, writeSplit,
} from "./layout";

const screen = { width: 1440, height: 900 };

afterEach(() => vi.unstubAllGlobals());

function storage() {
  const kept = new Map<string, string>();
  vi.stubGlobal("window", { localStorage: { getItem: (key: string) => kept.get(key) ?? null, setItem: (key: string, value: string) => void kept.set(key, value) } });
  return kept;
}

describe("the docked chat's share of the panel", () => {
  it("is the lower half to begin with", () => {
    storage();
    expect(readSplit()).toBe(SPLIT_DEFAULT);
    expect(SPLIT_DEFAULT).toBe(0.5);
  });

  it("follows the divider, measured from the panel's bottom edge", () => {
    const panel = { top: 0, height: 900 };
    expect(splitAt(450, panel)).toBeCloseTo(0.5);
    expect(splitAt(300, panel)).toBeCloseTo(600 / 900);
    expect(splitAt(700, { top: 100, height: 800 })).toBeCloseTo(0.25);
  });

  it("leaves both the panel's page and the chat their least", () => {
    expect(clampSplit(0.98, 900)).toBeCloseTo(1 - MIN_PART / 900);
    expect(clampSplit(0.01, 900)).toBeCloseTo(MIN_PART / 900);
    expect(splitAt(-500, { top: 0, height: 900 })).toBeCloseTo(1 - MIN_PART / 900);
    // A panel too short for two parts at their least is shared half and half; junk is the default.
    expect(clampSplit(0.9, 2 * MIN_PART - 1)).toBe(SPLIT_DEFAULT);
    expect(clampSplit(Number.NaN, 900)).toBe(SPLIT_DEFAULT);
  });

  it("is remembered, and junk or blocked storage is the half", () => {
    const kept = storage();
    writeSplit(0.3333333);
    expect(kept.get(SPLIT_KEY)).toBe("0.333");
    expect(readSplit()).toBeCloseTo(0.333);
    kept.set(SPLIT_KEY, "1.5");
    expect(readSplit()).toBe(SPLIT_DEFAULT);
    kept.set(SPLIT_KEY, "half");
    expect(readSplit()).toBe(SPLIT_DEFAULT);
    vi.stubGlobal("window", { get localStorage(): Storage { throw new Error("blocked"); } });
    expect(readSplit()).toBe(SPLIT_DEFAULT);
    expect(() => writeSplit(0.4)).not.toThrow();
  });
});

describe("the detached window", () => {
  it("is sized for a few turns and starts on the right, above the composer", () => {
    expect(windowSize(screen)).toEqual({ width: 460, height: 620 });
    const first = defaultRect(screen);
    expect(first.x + first.width).toBeLessThanOrEqual(screen.width - EDGE);
    expect(first.x).toBeGreaterThan(screen.width / 2);
    expect(first.y + first.height).toBe(screen.height - COMPOSER_CLEARANCE);
  });

  it("moves with its title bar and stays inside the screen", () => {
    const start = defaultRect(screen);
    expect(moveRect(start, -100, -40, screen)).toMatchObject({ x: start.x - 100, y: start.y - 40, width: start.width, height: start.height });
    expect(moveRect(start, -5000, -5000, screen)).toMatchObject({ x: EDGE, y: EDGE });
    expect(moveRect(start, 5000, 5000, screen)).toMatchObject({ x: screen.width - start.width - EDGE, y: screen.height - start.height - EDGE });
    expect(clampPosition({ x: 200, y: 200 }, { width: 460, height: 620 }, { width: 300, height: 300 })).toEqual({ x: EDGE, y: EDGE });
  });

  it("grows and shrinks from the edge that is dragged, the opposite edge staying put", () => {
    const start = { x: 600, y: 200, width: 460, height: 500 };
    expect(resizeRect(start, "e", 100, 0, screen)).toEqual({ x: 600, y: 200, width: 560, height: 500 });
    expect(resizeRect(start, "w", -100, 0, screen)).toEqual({ x: 500, y: 200, width: 560, height: 500 });
    expect(resizeRect(start, "s", 0, 80, screen)).toEqual({ x: 600, y: 200, width: 460, height: 580 });
    expect(resizeRect(start, "n", 0, -80, screen)).toEqual({ x: 600, y: 120, width: 460, height: 580 });
    const corner = resizeRect(start, "nw", 50, 50, screen);
    expect(corner).toEqual({ x: 650, y: 250, width: 410, height: 450 });
    expect(corner.x + corner.width).toBe(start.x + start.width);
    expect(corner.y + corner.height).toBe(start.y + start.height);
  });

  it("stops at the smallest usable window and at the screen's margin", () => {
    const start = { x: 600, y: 200, width: 460, height: 500 };
    expect(resizeRect(start, "se", -1000, -1000, screen)).toMatchObject({ width: MIN_WINDOW.width, height: MIN_WINDOW.height, x: 600, y: 200 });
    expect(resizeRect(start, "nw", 1000, 1000, screen)).toEqual({ x: 600 + 460 - MIN_WINDOW.width, y: 200 + 500 - MIN_WINDOW.height, width: MIN_WINDOW.width, height: MIN_WINDOW.height });
    expect(resizeRect(start, "se", 5000, 5000, screen)).toEqual({ x: 600, y: 200, width: screen.width - EDGE - 600, height: screen.height - EDGE - 200 });
    expect(resizeRect(start, "nw", -5000, -5000, screen)).toEqual({ x: EDGE, y: EDGE, width: 600 + 460 - EDGE, height: 200 + 500 - EDGE });
  });

  it("fits a smaller screen than the one it was left on", () => {
    const big = { x: 1800, y: 900, width: 1900, height: 1200 };
    const fitted = clampRect(big, screen);
    expect(fitted.width).toBe(screen.width - 2 * EDGE);
    expect(fitted.height).toBe(screen.height - 2 * EDGE);
    expect(fitted.x + fitted.width).toBeLessThanOrEqual(screen.width - EDGE);
    expect(fitted.y).toBe(EDGE);
    // Too small to use is grown back where the screen has room.
    expect(clampRect({ x: 100, y: 100, width: 50, height: 40 }, screen)).toMatchObject({ width: MIN_WINDOW.width, height: MIN_WINDOW.height });
    // A phone-sized screen keeps the whole window on it, smaller than the least.
    const tiny = clampRect({ x: 0, y: 0, width: 460, height: 620 }, { width: 300, height: 400 });
    expect(tiny).toEqual({ x: EDGE, y: EDGE, width: 300 - 2 * EDGE, height: 400 - 2 * EDGE });
  });

  it("is remembered, and junk or blocked storage is no window", () => {
    const kept = storage();
    writeRect({ x: 120, y: 80, width: 500, height: 400 });
    expect(readRect()).toEqual({ x: 120, y: 80, width: 500, height: 400 });
    kept.set(WINDOW_KEY, "{\"x\":\"left\",\"y\":1,\"width\":2,\"height\":3}");
    expect(readRect()).toBeNull();
    kept.set(WINDOW_KEY, "{\"x\":1,\"y\":1,\"width\":0,\"height\":3}");
    expect(readRect()).toBeNull();
    kept.set(WINDOW_KEY, "not json");
    expect(readRect()).toBeNull();
    vi.stubGlobal("window", { get localStorage(): Storage { throw new Error("blocked"); } });
    expect(readRect()).toBeNull();
    expect(() => writeRect({ x: 1, y: 2, width: 3, height: 4 })).not.toThrow();
  });
});
