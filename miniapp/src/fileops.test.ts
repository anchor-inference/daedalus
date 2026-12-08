// @vitest-environment jsdom
import { describe, expect, it } from "vitest";
import { freeName, intoItself, mentionText, nameProblem, outermost, sameName, stemLength } from "./fileops";
import { dropTree, moveTree, rangeOf } from "./explorer";
import { looksLikeText, canPreview } from "./preview";

describe("names", () => {
  it("selects the name without its extension, a folder's whole name", () => {
    expect(stemLength("report.final.pdf", false)).toBe("report.final".length);
    expect(stemLength(".env", false)).toBe(4);
    expect(stemLength("src.old", true)).toBe(7);
  });
  it("refuses empty, reserved, a slash, and a taken name", () => {
    expect(nameProblem("  ", [])).toBeTruthy();
    expect(nameProblem("..", [])).toBeTruthy();
    expect(nameProblem("a/b", [])).toBeTruthy();
    expect(nameProblem("Makefile", ["Makefile", "LICENSE"])).toBeTruthy();
    expect(nameProblem("new.txt", ["Makefile"])).toBeNull();
  });
  it("takes Windows' own rules only where the files are on Windows", () => {
    expect(nameProblem("a:b", [], { platform: "windows" })).toBeTruthy();
    expect(nameProblem("a:b", [], { platform: "linux" })).toBeNull();
    expect(nameProblem("name.", [], { platform: "windows" })).toBeTruthy();
  });
  it("lets a rename change only the case, and tells case apart only on Linux", () => {
    expect(nameProblem("readme.md", ["README.md"], { self: "README.md" })).toBeNull();
    expect(nameProblem("readme.md", ["README.md"], { platform: "linux" })).toBeNull();
    expect(nameProblem("readme.md", ["README.md"], { platform: "windows" })).toBeTruthy();
    expect(sameName("A", "a", "linux")).toBe(false);
    expect(sameName("A", "a", "macos")).toBe(true);
  });
  it("finds a free name the way a file manager keeps both", () => {
    expect(freeName("a.txt", ["b.txt"])).toBe("a.txt");
    expect(freeName("a.txt", ["a.txt", "a (2).txt"])).toBe("a (3).txt");
    expect(freeName("a.txt", ["a.txt"], "copy")).toMatch(/^a \S+\.txt$/);
  });
});

describe("selections", () => {
  it("drops what is inside a selected folder", () => {
    expect(outermost(["src", "src/a.ts", "srcx/b.ts", "docs/c.md"])).toEqual(["src", "srcx/b.ts", "docs/c.md"]);
  });
  it("knows a folder cannot go into itself", () => {
    expect(intoItself("src", "src/lib")).toBe(true);
    expect(intoItself("src", "src")).toBe(true);
    expect(intoItself("src", "srcx")).toBe(false);
  });
  it("names files for the composer, quoting a path with a space", () => {
    expect(mentionText(["src/a.ts", "my notes.md"])).toBe('@src/a.ts @"my notes.md"');
  });
  it("takes a Shift-click's range in the order on screen", () => {
    const rows = [{ path: "a" }, { path: "b" }, { path: "c" }, { path: "d" }];
    expect(rangeOf(rows, "c", "a")).toEqual(["a", "b", "c"]);
    expect(rangeOf(rows, "x", "b")).toEqual(["b"]);
  });
});

describe("the tree after a change", () => {
  const folder = { entries: [], open: true, loading: false, error: null };
  it("moves a folder's listing and everything open under it", () => {
    const tree = { "": folder, src: folder, "src/lib": folder, srcx: folder };
    expect(Object.keys(moveTree(tree, "src", "app/src")).sort()).toEqual(["", "app/src", "app/src/lib", "srcx"]);
  });
  it("forgets a deleted folder and what was under it", () => {
    expect(Object.keys(dropTree({ "": folder, src: folder, "src/lib": folder, srcx: folder }, "src")).sort()).toEqual(["", "srcx"]);
  });
});

describe("text by its bytes", () => {
  it("reads UTF-8 without a NUL as text, a cut character included", () => {
    expect(looksLikeText(new TextEncoder().encode("syntax = \"proto3\";\nпривет"))).toBe(true);
    const cut = new TextEncoder().encode("ё").slice(0, 1);
    expect(looksLikeText(cut)).toBe(true);
    expect(looksLikeText(new Uint8Array([0x53, 0x00, 0x51]))).toBe(false);
    expect(looksLikeText(new Uint8Array([0xff, 0xfe, 0x41]))).toBe(false);
  });
  it("opens an unknown name in the viewer, and an archive straight to the download", () => {
    expect(canPreview("api.proto")).toBe(true);
    expect(canPreview("build.zip")).toBe(false);
  });
});
