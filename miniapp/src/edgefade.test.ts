import { describe, expect, it } from "vitest";
import { fadeFor, moreBelow, sidewaysStep } from "./edgefade";

describe("a sideways row's fade", () => {
  it("is none for a row that fits, allowing a pixel of rounding", () => {
    expect(fadeFor(0, 390, 390)).toBe("");
    expect(fadeFor(0, 390, 390.6)).toBe("");
  });

  it("marks the edge with more behind it", () => {
    expect(fadeFor(0, 390, 700)).toBe("end");
    expect(fadeFor(310, 390, 700)).toBe("start");
    expect(fadeFor(120, 390, 700)).toBe("both");
  });
});

describe("a column's fold", () => {
  it("has more below until it is scrolled to the end", () => {
    expect(moreBelow(0, 618, 802)).toBe(true);
    expect(moreBelow(184, 618, 802)).toBe(false);
    expect(moreBelow(0, 618, 618)).toBe(false);
  });
});

describe("a plain wheel over a sideways row", () => {
  const wheel = (deltaY: number, deltaX = 0, deltaMode = 0) => ({ deltaX, deltaY, deltaMode });

  // The panel's strip of tabs scrolled only with Shift held: a wheel that turns vertically moved nothing.
  it("moves a row that overflows along it, without Shift", () => {
    expect(sidewaysStep(wheel(100), 0, 300, 700)).toBe(100);
    expect(sidewaysStep(wheel(-100), 250, 300, 700)).toBe(150);
  });

  it("stops at either end and then leaves the wheel to the page", () => {
    expect(sidewaysStep(wheel(500), 300, 300, 700)).toBe(400);
    expect(sidewaysStep(wheel(100), 400, 300, 700)).toBeNull();
    expect(sidewaysStep(wheel(-100), 0, 300, 700)).toBeNull();
  });

  it("leaves a row that fits, a sideways swipe and a zoom alone", () => {
    expect(sidewaysStep(wheel(100), 0, 300, 300.6)).toBeNull();
    expect(sidewaysStep(wheel(10, 40), 0, 300, 700)).toBeNull();
    expect(sidewaysStep({ ...wheel(100), ctrlKey: true }, 0, 300, 700)).toBeNull();
  });

  it("reads a wheel that counts in lines as pixels", () => {
    expect(sidewaysStep(wheel(3, 0, 1), 0, 300, 700)).toBe(48);
  });
});
