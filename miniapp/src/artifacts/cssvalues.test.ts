import { describe, expect, it } from "vitest";
import { blurOf, formatColor, formatShadow, fromHsv, gridCount, gridTemplate, gridUniform, paletteOf, parseColor, parseShadow, readQuantity, shownValue, toHsv, typedValue, withBlur } from "./cssvalues";

describe("a number field's value", () => {
  it("takes the field's unit for a bare number and keeps one that was typed", () => {
    expect(typedValue("24", "px")).toBe("24px");
    expect(typedValue(" 50% ", "px")).toBe("50%");
    expect(typedValue("1.5", "")).toBe("1.5");
    expect(typedValue("2REM", "px")).toBe("2rem");
    expect(typedValue("-0.015em", "px")).toBe("-0.015em");
    expect(typedValue("auto", "px")).toBe("auto");
    expect(typedValue("var(--gap)", "px")).toBe("var(--gap)");
    expect(typedValue("  ", "px")).toBeNull();
  });

  it("is shown without the field's own unit, and with any other", () => {
    expect(shownValue("390px", "px")).toBe("390");
    expect(shownValue("50%", "px")).toBe("50%");
    expect(shownValue("28px", "")).toBe("28px");
    expect(shownValue("12.34567px", "px")).toBe("12.346");
    expect(shownValue("calc(100% - 8px)", "px")).toBe("calc(100% - 8px)");
    expect(readQuantity("normal")).toBeNull();
  });
});

describe("a colour", () => {
  it("is read from hex and rgb, and written as hex or rgba", () => {
    expect(parseColor("#1F6feb")).toEqual({ r: 31, g: 111, b: 235, a: 1 });
    expect(parseColor("#fff")).toEqual({ r: 255, g: 255, b: 255, a: 1 });
    expect(parseColor("rgba(0, 0, 0, 0.18)")).toEqual({ r: 0, g: 0, b: 0, a: 0.18 });
    expect(parseColor("rgb(28 28 30 / 50%)")).toEqual({ r: 28, g: 28, b: 30, a: 0.5 });
    expect(parseColor("transparent")?.a).toBe(0);
    expect(parseColor("var(--accent)")).toBeNull();
    expect(parseColor("rebeccapurple")).toBeNull();
    expect(formatColor({ r: 31, g: 111, b: 235, a: 1 })).toBe("#1f6feb");
    expect(formatColor({ r: 0, g: 0, b: 0, a: 0.5 })).toBe("rgba(0, 0, 0, 0.5)");
  });

  it("goes to hue, saturation and value and back", () => {
    for (const hex of ["#1f6feb", "#e8251a", "#000000", "#ffffff", "#7a7a7a", "#00ff88"]) {
      expect(formatColor(fromHsv(toHsv(parseColor(hex)!)))).toBe(hex);
    }
  });

  it("lists the colours a source uses, the most used first", () => {
    expect(paletteOf('<p style="color:#111">a</p><p style="color: #111111; background: #FFF">b</p><i style="color:#e8251a"></i>')).toEqual(["#111111", "#ffffff", "#e8251a"]);
  });
});

describe("a grid", () => {
  it("is counted from the shape the panel writes, and from a list of tracks", () => {
    expect(gridCount(gridTemplate(3))).toBe(3);
    expect(gridCount("repeat(2, minmax(0, 1fr))")).toBe(2);
    expect(gridCount("1fr 360px")).toBe(2);
    expect(gridCount("584px 584px 360px")).toBe(3);
    expect(gridCount("repeat(2, 1fr) minmax(0, 2fr)")).toBe(3);
    expect(gridCount("none")).toBe(0);
    expect(gridTemplate(0)).toBe("repeat(1, minmax(0, 1fr))");
  });

  it("round trips every count through the shape, however the shape is spaced", () => {
    for (let count = 1; count <= 24; count += 1) {
      expect(gridCount(gridTemplate(count))).toBe(count);
      expect(gridUniform(gridTemplate(count))).toBe(true);
    }
    expect(gridCount("repeat(3,minmax(0,1fr))")).toBe(3);
    expect(gridCount("repeat( 4 , minmax( 0px , 1fr ) )")).toBe(4);
    expect(gridUniform("repeat(3,minmax(0,1fr))")).toBe(true);
    expect(gridUniform("repeat(2, 1fr)")).toBe(true);
  });

  it("tells a count of equal tracks from a template of the author's own", () => {
    for (const own of ["1fr 360px", "repeat(auto-fit, minmax(220px, 1fr))", "repeat(2, 1fr) 360px", "repeat(3, minmax(120px, 1fr))", "none", "", "var(--cols)"]) expect(gridUniform(own)).toBe(false);
    // A page reports a template resolved into lengths: counted, and never mistaken for the shape.
    expect(gridCount("584px 584px")).toBe(2);
    expect(gridUniform("584px 584px")).toBe(false);
  });
});

describe("a shadow and a blur", () => {
  it("is read either way round and written one way", () => {
    expect(parseShadow("rgba(0, 0, 0, 0.18) 0px 1px 3px 0px")).toEqual({ x: 0, y: 1, blur: 3, spread: 0, color: "rgba(0, 0, 0, 0.18)", inset: false });
    expect(parseShadow("0 16px 48px -4px #0003, 0 2px 6px #000")).toEqual({ x: 0, y: 16, blur: 48, spread: -4, color: "#0003", inset: false });
    expect(parseShadow("none")).toBeNull();
    expect(formatShadow({ x: 0, y: 4, blur: 12, spread: 0, color: "rgba(0, 0, 0, 0.2)", inset: false })).toBe("0 4px 12px rgba(0, 0, 0, 0.2)");
    expect(formatShadow({ x: 1, y: 0, blur: 0, spread: 2, color: "#000", inset: true })).toBe("inset 1px 0 0 2px #000");
  });

  it("keeps the rest of a filter when its blur changes", () => {
    expect(blurOf("blur(4px) saturate(1.2)")).toBe(4);
    expect(blurOf("none")).toBe(0);
    expect(withBlur("none", 6)).toBe("blur(6px)");
    expect(withBlur("saturate(1.2) blur(4px)", 8)).toBe("saturate(1.2) blur(8px)");
    expect(withBlur("blur(4px)", 0)).toBeNull();
  });
});
