// @vitest-environment jsdom
import { afterEach, describe, expect, it } from "vitest";
import { renderMarkdown, setWikilinkResolver } from "./md";
import { figure, parseBlock } from "./richblocks";

function dom(html: string): HTMLElement {
  const root = document.createElement("div");
  root.innerHTML = html;
  return root;
}

afterEach(() => setWikilinkResolver(null));

describe("figures", () => {
  it("reads the figure first or last, and marks the one that matters", () => {
    const block = parseBlock("stats", "", ["23 — pages", "sources: 31", "==4 — people=="]);
    expect(block.kind).toBe("stats");
    if (block.kind !== "stats") return;
    expect(block.items).toEqual([
      { value: "23", label: "pages", mark: false },
      { value: "31", label: "sources", mark: false },
      { value: "4", label: "people", mark: true },
    ]);
  });

  it("draws a tile per figure with its words under it", () => {
    const root = dom(renderMarkdown("In the archive:\n\n:::stats\n23 — pages\n31 — sources\n:::\n\nThat is all."));
    expect([...root.querySelectorAll(".rstat-value")].map((n) => n.textContent)).toEqual(["23", "31"]);
    expect([...root.querySelectorAll(".rstat-label")].map((n) => n.textContent)).toEqual(["pages", "sources"]);
    expect(root.querySelectorAll("p").length).toBe(2);
  });
});

describe("timeline", () => {
  it("splits a date, a title and its words, and keeps a line without a date as a moment", () => {
    const block = parseBlock("timeline", "The move", ["2026-03 — Moved — to Lisbon, signed the lease", "- 2026-05 — ==New job==", "later, maybe a dog"]);
    if (block.kind !== "timeline") throw new Error(block.kind);
    expect(block.title).toBe("The move");
    expect(block.items).toEqual([
      { when: "2026-03", title: "Moved", text: "to Lisbon, signed the lease", mark: false },
      { when: "2026-05", title: "New job", text: "", mark: true },
      { when: "", title: "later, maybe a dog", text: "", mark: false },
    ]);
  });

  it("is an ordered list with the marked moment flagged", () => {
    const root = dom(renderMarkdown(":::timeline\n2026-03 — Moved\n2026-05 — ==New job== — the second week\n:::"));
    expect(root.querySelectorAll("ol.rtimeline-list > li").length).toBe(2);
    expect(root.querySelector(".rmoment.is-mark .rmoment-title")?.textContent).toBe("New job");
  });
});

describe("chart", () => {
  it("reads numbers as written and leaves out a line without one", () => {
    expect(figure("1 600")).toBe(1600);
    expect(figure("1,600")).toBe(1600);
    expect(figure("4,5 h")).toBe(4.5);
    expect(figure("80%")).toBe(80);
    expect(figure("none")).toBeNull();
    const block = parseBlock("chart", "Notes per month", ["Sep — 12", "Oct — 31", "unit: notes", "nothing here", "Nov: 18"]);
    if (block.kind !== "chart") throw new Error(block.kind);
    expect(block.unit).toBe("notes");
    expect(block.items.map((b) => [b.label, b.value])).toEqual([["Sep", 12], ["Oct", 31], ["Nov", 18]]);
  });

  it("draws each bar from zero to its share of the largest", () => {
    const root = dom(renderMarkdown(":::chart\nSep — 10\nOct — ==40==\nNov — 20\n:::"));
    const widths = [...root.querySelectorAll<HTMLElement>(".rbar-fill")].map((n) => n.style.width);
    expect(widths).toEqual(["25%", "100%", "50%"]);
    expect(root.querySelector(".rbar.is-mark .rbar-label")?.textContent).toBe("Oct");
  });

  it("escapes what the model wrote", () => {
    const html = renderMarkdown(":::chart <img src=x onerror=alert(1)>\n<b>a</b> — 3\n:::");
    expect(html).not.toContain("<img");
    expect(html).not.toContain("<b>a");
  });

  it("draws a block still streaming from the lines that have arrived", () => {
    const root = dom(renderMarkdown(":::stats\n23 — pages\n31 — sou"));
    expect(root.querySelectorAll(".rstat").length).toBe(2);
  });
});

describe("a card about a page of the app", () => {
  const resolve = (text: string) => text.replace(/\[\[([^\]]+)\]\]/g, (_, slug: string) => `[${slug === "anna" ? "Anna K." : slug}](/app/atlas/memory/pages/${slug})`);

  it("opens the page in place, from url: or from a title that is the link", () => {
    setWikilinkResolver(resolve);
    const root = dom(renderMarkdown(":::entity\ntitle: [[anna]]\nmeta: friend · Lisbon\n:::\n\n:::card\ntitle: Trip notes\nurl: /app/atlas/memory/pages/trip\n:::"));
    const titles = [...root.querySelectorAll<HTMLAnchorElement>("a.rcard-title")];
    expect(titles.map((a) => [a.textContent, a.getAttribute("href"), a.hasAttribute("data-app-link"), a.target])).toEqual([
      ["Anna K.", "/app/atlas/memory/pages/anna", true, ""],
      ["Trip notes", "/app/atlas/memory/pages/trip", true, ""],
    ]);
    expect(root.querySelectorAll("a a").length).toBe(0);
    expect(root.querySelector(".rcard-page .fav-lg")?.textContent).toBe("A");
  });

  it("does not take an address outside the app", () => {
    const root = dom(renderMarkdown(":::card\ntitle: X\nurl: /api/secrets\n:::"));
    expect(root.querySelector("a.rcard-title")).toBeNull();
  });
});

describe("a block its writer did not close", () => {
  const prose = "**The gate** is what turns these figures over: without it five lines come out in the wrong language, and the weak spots that remain are very short exclamations.";

  it("ends at a line of colons that is not three of them", () => {
    const root = dom(renderMarkdown(`:::stats\n12 / 15 — lines\n0.205 — CER\n::\n\n${prose}\n\nSecond paragraph.`));
    expect(root.querySelectorAll(".rstat").length).toBe(2);
    expect(root.querySelector(".rstats")?.textContent).not.toContain("gate");
    expect(root.textContent).toContain("Second paragraph.");
    expect(root.textContent).not.toContain("::");
  });

  it("ends before the prose that follows it, which is drawn as prose", () => {
    const root = dom(renderMarkdown(`:::stats\n12 / 15 — lines\n0.205 — CER\n\n${prose}\n\n## Code\n\ntext`));
    expect(root.querySelectorAll(".rstat").length).toBe(2);
    expect(root.querySelector(".rstats")?.textContent).not.toContain("gate");
    expect(root.querySelector("strong, b")?.textContent).toBe("The gate");
    expect(root.querySelector(".rstats")?.textContent).not.toContain("Code");
    expect(root.textContent).toContain("Code");
  });

  it("keeps a chart's and a timeline's rows and lets the next block open", () => {
    const root = dom(renderMarkdown(":::chart\nSep — 10\nOct — 40\n\n:::timeline\n2026-03 — Moved\n2026-05 — New job\n\nAfter that nothing changed for a year."));
    expect(root.querySelectorAll(".rchart").length).toBe(1);
    expect(root.querySelectorAll(".rmoment").length).toBe(2);
    expect(root.textContent).toContain("After that nothing changed");
  });
});
