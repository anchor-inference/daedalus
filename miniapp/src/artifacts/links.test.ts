import { describe, expect, it } from "vitest";
import { pushTrail, resolveLink } from "./links";

const boards = ["Cart.html", "Shipping.html", "screens/Pay Now.html", "archive/OldCart.html"];

describe("a link pressed in an artboard", () => {
  it("leads to another artboard, relative to the one it was pressed in", () => {
    expect(resolveLink("Cart.html", "Shipping.html", boards)).toEqual({ kind: "board", path: "Shipping.html", hash: "" });
    expect(resolveLink("Cart.html", "./Shipping.html#form", boards)).toEqual({ kind: "board", path: "Shipping.html", hash: "form" });
    expect(resolveLink("archive/OldCart.html", "../Cart.html", boards)).toEqual({ kind: "board", path: "Cart.html", hash: "" });
    expect(resolveLink("archive/OldCart.html", "/Cart.html?x=1", boards)).toEqual({ kind: "board", path: "Cart.html", hash: "" });
    expect(resolveLink("Cart.html", "screens/Pay%20Now.html", boards)).toEqual({ kind: "board", path: "screens/Pay Now.html", hash: "" });
  });

  it("leaves for a new tab when it is outside the artifact", () => {
    expect(resolveLink("Cart.html", "https://example.org/terms", boards)).toEqual({ kind: "external", url: "https://example.org/terms" });
    expect(resolveLink("Cart.html", "mailto:help@example.org", boards)).toEqual({ kind: "external", url: "mailto:help@example.org" });
  });

  it("goes nowhere when it names no artboard or is a script", () => {
    expect(resolveLink("Cart.html", "style.css", boards)).toEqual({ kind: "none" });
    expect(resolveLink("Cart.html", "Missing.html", boards)).toEqual({ kind: "none" });
    expect(resolveLink("Cart.html", "javascript:alert(1)", boards)).toEqual({ kind: "none" });
    expect(resolveLink("Cart.html", "  ", boards)).toEqual({ kind: "none" });
  });
});

describe("the way back", () => {
  it("keeps the artboards left, the last first, up to its length", () => {
    expect(pushTrail(["a"], "b")).toEqual(["a", "b"]);
    expect(pushTrail(["a", "b", "c"], "d", 3)).toEqual(["b", "c", "d"]);
  });
});
