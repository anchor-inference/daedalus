// @vitest-environment jsdom
import { describe, expect, it } from "vitest";
import { ADDRESS_RE, elementAddress, mentionsAgent, numbered, parseAddress, placePin, wantsAgent, type Thread } from "./threads";

const board = { w: 1280, h: 800 };

describe("an element's address", () => {
  it("is written in the host's grammar, a folder's slash encoded", () => {
    expect(elementAddress("Cart.html", { tid: 12, path: "0/1/2" })).toBe("Cart.html#12:0/1/2");
    expect(elementAddress("archive/OldCart.html", { tid: 3, path: "0" })).toBe("archive%2FOldCart.html#3:0");
    expect(parseAddress("archive%2FOldCart.html#3:0")).toEqual({ file: "archive/OldCart.html", tid: 3, path: "0" });
  });

  it("is refused where the grammar cannot name the element", () => {
    expect(elementAddress("Cart.html", { tid: 10000, path: "0" })).toBeNull();
    expect(elementAddress("Cart.html", { tid: 1, path: "0/100" })).toBeNull();
    expect(elementAddress("Cart.html", { tid: 1, path: "0/1/2/3/4/5/6/7/8/9" })).toBeNull();
    expect(elementAddress("style.css", { tid: 1, path: "0" })).toBeNull();
    expect(elementAddress("Ünïcode.html", { tid: 1, path: "0" })).toMatch(ADDRESS_RE);
    expect(parseAddress("Cart.html#1:0/1/2/3/4/5/6/7/8/9")).toBeNull();
  });
});

describe("the agent", () => {
  it("is named by @agent or @агент as a word of its own", () => {
    expect(mentionsAgent("make it red @agent")).toBe(true);
    expect(mentionsAgent("@Агент, сделай крупнее")).toBe(true);
    expect(mentionsAgent("@AGENT")).toBe(true);
    expect(mentionsAgent("mail me@agent.dev")).toBe(false);
    expect(mentionsAgent("@agents meeting")).toBe(false);
    expect(mentionsAgent("@агентство")).toBe(false);
    expect(mentionsAgent("@@agent")).toBe(false);
  });

  it("gets the message when asked or named", () => {
    expect(wantsAgent("plain", true)).toBe(true);
    expect(wantsAgent("plain", false)).toBe(false);
    expect(wantsAgent("over to you @agent", false)).toBe(true);
  });
});

describe("a pin", () => {
  const anchor = { file: "Cart.html", address: "Cart.html#5:0/1", x: 0.5, y: 0.25, version: 3 };

  it("sits on its element at the spot it was pinned to", () => {
    expect(placePin({ anchor, liveVersion: 3, inSource: true, rect: { x: 100, y: 200, w: 40, h: 80 }, remembered: null, board })).toEqual({ x: 120, y: 220, space: "board", free: false, changed: false });
  });

  it("follows its element into a later version while the address still holds", () => {
    expect(placePin({ anchor, liveVersion: 5, inSource: true, rect: { x: 0, y: 0, w: 10, h: 10 }, remembered: { x: 900, y: 900 }, board })).toMatchObject({ x: 5, y: 2.5, free: false, changed: false });
  });

  it("stays where its element last was, marked, once the live source no longer has it", () => {
    expect(placePin({ anchor, liveVersion: 5, inSource: false, rect: { x: 0, y: 0, w: 10, h: 10 }, remembered: { x: 300, y: 40 }, board })).toEqual({ x: 300, y: 40, space: "board", free: true, changed: true });
  });

  it("is marked when the page of a later version finds nothing at the address", () => {
    expect(placePin({ anchor, liveVersion: 5, inSource: null, rect: null, remembered: null, board })).toEqual({ x: 640, y: 200, space: "board", free: true, changed: true });
  });

  it("waits unmarked when the page's own script rebuilt an element of the live version", () => {
    expect(placePin({ anchor, liveVersion: 3, inSource: true, rect: null, remembered: { x: 1, y: 2 }, board })).toEqual({ x: 1, y: 2, space: "board", free: true, changed: false });
  });

  it("waits where it was while the page is not running", () => {
    expect(placePin({ anchor, liveVersion: 3, inSource: null, rect: undefined, remembered: { x: 7, y: 8 }, board })).toEqual({ x: 7, y: 8, space: "board", free: false, changed: false });
  });

  it("is a point of the canvas without an address, and nothing without a point", () => {
    expect(placePin({ anchor: { x: -120, y: 40, version: 1 }, liveVersion: 4, inSource: null, rect: undefined, remembered: null, board: null })).toEqual({ x: -120, y: 40, space: "canvas", free: false, changed: false });
    expect(placePin({ anchor: { version: 1 }, liveVersion: 4, inSource: null, rect: undefined, remembered: null, board: null })).toBeNull();
  });
});

describe("the numbers", () => {
  it("follow the order the threads were opened in", () => {
    const thread = (id: string, at: string) => ({ id, created_at: at } as Thread);
    const numbers = numbered([thread("b", "2026-12-10T10:00:00Z"), thread("a", "2026-12-10T09:00:00Z")]);
    expect([numbers.get("a"), numbers.get("b")]).toEqual([1, 2]);
  });
});
