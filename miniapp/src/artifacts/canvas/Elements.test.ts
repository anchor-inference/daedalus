import { describe, expect, it } from "vitest";
import { renderMarkdown } from "../../md";
import { blobLinks } from "./Elements";

describe("a link to a file kept with the artifact", () => {
  const at = (asset: string) => `http://127.0.0.1:9000/a/token/_blob/${encodeURIComponent(asset)}`;

  it("is pointed at where the file is served", () => {
    const html = renderMarkdown(blobLinks("[report.pdf](_blob/as7mock)", at));
    expect(html).toContain('href="http://127.0.0.1:9000/a/token/_blob/as7mock"');
    expect(html).toContain("report.pdf");
    expect(html).not.toContain('href="_blob/');
  });

  it("leaves every other link as the markdown made it", () => {
    const plain = "[site](https://example.org/_blob/x) and [page](Cart.html)";
    expect(blobLinks(plain, at)).toBe(plain);
  });
});
