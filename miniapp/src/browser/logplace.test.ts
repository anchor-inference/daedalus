// The Browser tool's action log stands under the picture at every width. A container query once turned
// the tool's main area into a row at 900 px and put the opened log in a column beside the picture; the
// log starts open in the panel, so a wide or expanded panel took that width from the page being watched
// from the first look. The layout is measured in a real browser by check_right_panel.py and
// check_browser_panel_fit.py; this keeps the rule that did it from coming back unnoticed.

import { expect, it } from "vitest";

const STYLES = import.meta.glob(["./*.css", "../ui/parts/browser.css"], { query: "?raw", import: "default", eager: true }) as Record<string, string>;

/** Every rule whose selector's last element is `part` (the log itself, not its rows), with its
 *  declarations, whatever at-rule it sits in. */
function rulesFor(part: string): string[] {
  const names = (selector: string) => new RegExp(`\\${part}(?![\\w-])[^\\s>+~]*$`).test(selector.trim());
  const out: string[] = [];
  for (const css of Object.values(STYLES)) {
    for (const match of css.replace(/\/\*[\s\S]*?\*\//g, "").matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
      if (match[1].split(",").some(names)) out.push(`${match[1].trim()} { ${match[2].trim()} }`);
    }
  }
  return out;
}

it("never lays the tool's main area out as a row", () => {
  expect(rulesFor(".bp-main").filter((rule) => /flex-direction:\s*row/.test(rule))).toEqual([]);
});

it("never gives the log a column's width or a border on its side", () => {
  expect(rulesFor(".bp-log").filter((rule) => /(^|[\s;{])width:|border-left:/.test(rule.split("{")[1]))).toEqual([]);
});
