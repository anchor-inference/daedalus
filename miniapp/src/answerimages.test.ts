// The pictures and formulas of an answer. Both were "not drawn": a picture came out as a "!" and a link, a
// formula as its dollar signs and TeX. These hold what the renderer now makes of them, and the rules that
// keep a model's address from being fetched by the browser and a price from becoming a formula.
import { describe, expect, it } from "vitest";
import { renderMarkdown } from "./md";

describe("a picture in an answer", () => {
  it("is a button the viewer opens, with no address the browser would fetch", () => {
    const html = renderMarkdown("![The bridge at dusk](https://example.org/a.jpg?secret=1)");
    expect(html).toContain('class="ans-img"');
    expect(html).toContain('data-img="web"');
    expect(html).toContain('data-target="https://example.org/a.jpg?secret=1"');
    // No src: the host fetches it (without the query string) and hands back a blob.
    expect(html).not.toMatch(/<img[^>]*\ssrc=/);
    expect(html).toContain("The bridge at dusk");
  });
  it("draws a file Atlas keeps through its own route, and a file of the conversation as a cited file", () => {
    const raw = renderMarkdown("![receipt](raw:0123456789abcdef01234567)");
    expect(raw).toContain('data-img="raw"');
    expect(raw).toContain('data-target="0123456789abcdef01234567"');
    const file = renderMarkdown("Here it is:\n\n![plot](out/plot.png)");
    expect(file).toContain('data-img="file"');
    expect(file).toContain('data-evidence="file" data-path="out/plot.png"');
  });
  it("is not a picture when the address is another scheme", () => {
    for (const address of ["javascript:alert(1)", "data:image/png;base64,AAAA", "//evil.example/x.png", "file:///etc/passwd"]) {
      const html = renderMarkdown(`![x](${address})`);
      expect(html).not.toContain("ans-img");
      expect(html).not.toContain('href="javascript');
    }
  });
  it("leaves a note's own pictures to the note", async () => {
    const { renderNote } = await import("./md");
    const html = renderNote("![x](https://example.org/a.png)", { file: () => null });
    expect(html).toContain("note-remote");
    expect(html).not.toContain("ans-img");
  });
});

describe("a formula in an answer", () => {
  it("marks $…$ and \\(…\\) inside a sentence for the math chunk, TeX kept as text until then", () => {
    const html = renderMarkdown("Energy is $E = mc^2$ and also \\(a_1 * b_2\\).");
    expect(html).toContain('<span class="math" data-tex="E = mc^2"');
    expect(html).toContain('data-tex="a_1 * b_2"');
    // The underscores and stars of TeX are not emphasis.
    expect(html).not.toContain("<i>");
  });
  it("never reads a price as a formula", () => {
    for (const text of ["It costs $5 and $10.", "Between $5-$10 a month.", "echo $HOME/$USER", "$5, or $10"]) {
      expect(renderMarkdown(text)).not.toContain('class="math');
    }
  });
  it("draws $$…$$ and \\[…\\] of their own as a display formula, once closed", () => {
    const block = renderMarkdown("Before\n\n$$\n\\int_0^1 x\\,dx = \\tfrac12\n$$\n\nAfter");
    expect(block).toContain('<div class="math math-display" data-tex="\\int_0^1 x\\,dx = \\tfrac12"');
    expect(block).toContain("<p>Before</p>");
    expect(block).toContain("<p>After</p>");
    expect(renderMarkdown("$$x^2$$")).toContain("math-display");
    expect(renderMarkdown("\\[\na+b\n\\]")).toContain('data-tex="a+b"');
    // Still arriving: the lines stay text rather than an error on every token.
    expect(renderMarkdown("$$\n\\frac{1}{2")).not.toContain("math-display");
  });
  it("leaves dollars in code alone", () => {
    const html = renderMarkdown("`$x$`\n\n```\n$$a$$\n```");
    expect(html).not.toContain('class="math');
  });
});
