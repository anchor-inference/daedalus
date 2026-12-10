// @vitest-environment jsdom
import { describe, expect, it } from "vitest";
import { ApiError } from "../api";
import { CHOICES, choicesFor, exportBody, failureOf, filenameOf, notesOf, scopesFor } from "./exporting";

const choice = (id: string) => CHOICES.find((item) => item.id === id)!;

describe("an export", () => {
  it("asks for the artboard in hand, the canvas's page, or every artboard", () => {
    expect(exportBody(choice("png1"), "board", { board: "Cart.html", page: "p1" })).toEqual({ format: "png", scale: 1, paths: ["Cart.html"] });
    expect(exportBody(choice("png2"), "canvas", { board: null, page: "p1" })).toEqual({ format: "png", scale: 2, whole_canvas: true, page: "p1" });
    expect(exportBody(choice("pdf-a4"), "all", { board: "Cart.html", page: "p1" })).toEqual({ format: "pdf", paper: "a4" });
    expect(exportBody(choice("zip"), "board", { board: "Cart.html", page: null })).toEqual({ format: "zip" });
    expect(exportBody(choice("html"), null, { board: null, page: null })).toEqual({ format: "html" });
  });

  it("offers what the host makes of each kind", () => {
    expect(choicesFor("whiteboard", null).map((item) => item.format)).toEqual(["zip"]);
    expect(new Set(choicesFor("design", "canvas").map((item) => item.format))).toEqual(new Set(["png"]));
    expect(choicesFor("page", null)).toHaveLength(CHOICES.length);
    expect(scopesFor("design", null)).toEqual(["canvas", "all"]);
    expect(scopesFor("design", "Cart.html")).toEqual(["board", "canvas", "all"]);
    expect(scopesFor("page", "index.html")).toEqual([]);
  });

  it("is saved under the host's name and read with its notes", () => {
    expect(filenameOf(`attachment; filename="otchet-v1.png"; filename*=UTF-8''%D0%9E%D1%82%D1%87%D1%91%D1%82-v1.png`, "x")).toBe("Отчёт-v1.png");
    expect(filenameOf('attachment; filename="checkout-flow-v2.zip"', "x")).toBe("checkout-flow-v2.zip");
    expect(filenameOf(null, "fallback.png")).toBe("fallback.png");
    expect(notesOf('["Cart.html was drawn at scale 1"]')).toEqual(["Cart.html was drawn at scale 1"]);
    expect(notesOf("not json")).toEqual([]);
  });

  it("names why it was refused", () => {
    expect(failureOf(new ApiError(503, "x", { error: "no_browser", detail: "run the browser tag" }))).toEqual({ kind: "no_browser", detail: "run the browser tag" });
    expect(failureOf(new ApiError(502, "x", { error: "render", detail: "timed out" })).kind).toBe("render");
    expect(failureOf(new ApiError(400, "x", { error: "export", detail: "no boards" })).kind).toBe("export");
    expect(failureOf(new Error("offline"))).toEqual({ kind: "other", detail: "offline" });
  });
});
