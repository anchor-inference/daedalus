"""Every Atlas screen, read as the operator reads it: text that can be read, icons on their label's line,
nothing left in the browser's own default look.

Walked at 1920 and 390, dark and light, in their filled and empty states: the seven screens, a page of the
wiki, the quick capture box and Settings → Atlas. Three faults are looked for, each one the operator met
by eye after every other check had passed:

- text over a background of too little contrast: each visible text node's colour against the first
  opaque background behind it (both read by a canvas, so ``color-mix`` and ``oklch`` count as what they
  draw), under 4.5:1 for body text and 3:1 for large text (24 px, or 18.66 px bold);
- an icon beside its label off the label's centre line by more than 2 px (row leads, buttons, chips,
  section heads);
- an element drawn with the browser's defaults: a button with the default grey face or outset border,
  a list with bullets and the default 40 px indent.

And on a phone (390 x 844), as the operator holds it: each screen's primary control (the composer, the
drop field, the search) inside the viewport without scrolling, and the page itself never scrolling — the
lists scroll inside it. The Archivist's composer once ended below the fold of a page that grew with its
conversation.
"""

from __future__ import annotations

import os
import sys

from api_stub import ATLAS, DEFAULT_APP, expect_app
from playwright.sync_api import Page, sync_playwright
from screenshots import UNHANDLED, stub

BASE = os.environ.get("APP_URL", DEFAULT_APP)
CHROMIUM = os.environ.get("CHROMIUM", "/usr/local/bin/chromium")

AUDIT = r"""
() => {
  const canvas = document.createElement("canvas"); canvas.width = canvas.height = 1;
  const pen = canvas.getContext("2d", { willReadFrequently: true });
  const rgba = (css) => { pen.clearRect(0, 0, 1, 1); pen.fillStyle = "#000"; pen.fillStyle = css; pen.fillRect(0, 0, 1, 1); const d = pen.getImageData(0, 0, 1, 1).data; return [d[0], d[1], d[2], d[3] / 255]; };
  const lum = ([r, g, b]) => { const f = (c) => { c /= 255; return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4; }; return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b); };
  const over = (top, under) => { const a = top[3]; return [top[0] * a + under[0] * (1 - a), top[1] * a + under[1] * (1 - a), top[2] * a + under[2] * (1 - a), 1]; };
  const backdrop = (el) => {
    const layers = [];
    for (let e = el; e; e = e.parentElement) {
      const c = rgba(getComputedStyle(e).backgroundColor);
      if (c[3] > 0) layers.push(c);
      if (c[3] >= 1) break;
    }
    let colour = rgba(getComputedStyle(document.body).backgroundColor);
    if (colour[3] < 1) colour = [255, 255, 255, 1];
    for (const layer of layers.reverse()) colour = over(layer, colour);
    return colour;
  };
  const visible = (el) => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el); return r.width > 0 && r.height > 0 && s.visibility !== "hidden" && +s.opacity > 0.05 && r.bottom > 0 && r.top < innerHeight && r.right > 0 && r.left < innerWidth; };
  const scope = document;
  const faults = [];
  const where = (el) => { const parts = []; for (let e = el; e && parts.length < 3; e = e.parentElement) parts.unshift(e.tagName.toLowerCase() + (e.className && typeof e.className === "string" ? "." + e.className.trim().split(/\s+/).slice(0, 2).join(".") : "")); return parts.join(" > "); };
  const walker = document.createTreeWalker(scope.body, NodeFilter.SHOW_TEXT);
  const seen = new Set();
  for (let n = walker.nextNode(); n; n = walker.nextNode()) {
    const text = n.textContent.trim();
    const el = n.parentElement;
    if (!text || !el || seen.has(el) || !visible(el) || el.closest("svg, canvas, [aria-hidden=true], .atlas-graph-canvas, input, textarea, [disabled], .btn[disabled], kbd")) continue;
    seen.add(el);
    const s = getComputedStyle(el);
    const fg = rgba(s.color);
    const bg = backdrop(el);
    const fgOn = over([fg[0], fg[1], fg[2], fg[3] * +s.opacity], bg);
    const a = lum(fgOn), b = lum(bg);
    const ratio = (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
    const size = parseFloat(s.fontSize), bold = +s.fontWeight >= 700;
    const need = size >= 24 || (bold && size >= 18.66) ? 3 : 4.5;
    if (ratio < need) faults.push(`contrast ${ratio.toFixed(2)} < ${need}: "${text.slice(0, 40)}" (${where(el)})`);
  }
  for (const icon of document.querySelectorAll("svg.ic")) {
    const host = icon.parentElement;
    if (!host || !visible(icon) || icon.closest("[aria-hidden=true]") !== icon && icon.closest("[aria-hidden=true]")) continue;
    const label = [...host.childNodes].find((c) => (c.nodeType === 3 && c.textContent.trim()) || (c.nodeType === 1 && c !== icon && c.tagName !== "svg" && c.textContent.trim() && getComputedStyle(c).display.startsWith("inline")));
    if (!label) continue;
    const range = document.createRange(); range.selectNodeContents(label);
    const rects = [...range.getClientRects()].filter((r) => r.height > 0);
    if (!rects.length || rects.length > 1) continue;
    const i = icon.getBoundingClientRect(), t = rects[0];
    const off = Math.abs((i.top + i.bottom) / 2 - (t.top + t.bottom) / 2);
    if (off > 2) faults.push(`icon ${off.toFixed(1)} px off its label "${label.textContent.trim().slice(0, 30)}" (${where(icon)})`);
  }
  for (const button of document.querySelectorAll("button")) {
    if (!visible(button)) continue;
    const s = getComputedStyle(button);
    if (s.borderStyle.includes("outset") || s.backgroundColor === "rgb(239, 239, 239)" || s.backgroundColor === "rgb(240, 240, 240)") faults.push(`a button in the browser's default look: "${button.textContent.trim().slice(0, 30)}" (${where(button)})`);
  }
  for (const list of document.querySelectorAll("ul, ol")) {
    if (!visible(list)) continue;
    const s = getComputedStyle(list);
    if (s.listStyleType !== "none" && s.paddingLeft === "40px" && !list.closest(".atlas-md, .md, .answer, .prose, .markdown")) faults.push(`a list in the browser's default look (${where(list)})`);
  }
  return faults;
}
"""

PRIMARY = {
    "/atlas": ".atlas-today .composer-field",
    "/atlas/sources/incoming": ".atlas-composer",
    "/atlas/memory/pages": ".atlas-tree-filter, .atlas-wiki input[type=search], .page-header input",
    "/atlas/memory/kinds": ".atlas-kind-card",
    "/atlas/memory/graph": ".atlas-graph canvas, .atlas-graph svg, .atlas-graph-canvas",
    "/atlas/memory/journal": ".atlas-run, .atlas-journal [data-state='empty']",
    "/atlas/people": ".atlas-people-search, .atlas-hero[data-state]",
    "/atlas/timeline": ".atlas-month, .atlas-hero[data-state]",
    "/atlas/sources/telegram": ".atlas-sources .btn, .atlas-sources button",
    "/atlas/sources/vault": ".atlas-sources .btn, .atlas-sources button",
}
"""Each screen's primary control: what a phone must show without the page being scrolled."""

PHONE = r"""
(selector) => {
  const el = [...document.querySelectorAll(selector)].find((e) => e.getBoundingClientRect().height > 0);
  const faults = [];
  if (!el) faults.push(`no ${selector} on the screen`);
  else {
    const r = el.getBoundingClientRect();
    if (r.top < 0 || r.bottom > innerHeight + 1 || r.left < -1 || r.right > innerWidth + 1) faults.push(`${selector} is outside the viewport (${Math.round(r.top)}..${Math.round(r.bottom)} of ${innerHeight})`);
  }
  const page = document.scrollingElement;
  if (page.scrollHeight > innerHeight + 1) faults.push(`the page itself scrolls (${page.scrollHeight} > ${innerHeight})`);
  if (page.scrollWidth > innerWidth + 1) faults.push(`the page is wider than the screen (${page.scrollWidth})`);
  return faults;
}
"""

SCREENS = ["/atlas", "/atlas/memory/pages", "/atlas/memory/pages/tokyo-trip-2027", "/atlas/memory/kinds", "/atlas/memory/graph", "/atlas/memory/journal", "/atlas/people",
           "/atlas/people/alex-k", "/atlas/timeline", "/atlas/sources/incoming", "/atlas/sources/telegram", "/atlas/sources/vault", "/atlas/settings", "/settings/atlas"]


def audit(page: Page, label: str, faults: list[str]) -> None:
    page.wait_for_timeout(900)
    found = page.evaluate(AUDIT)
    faults += [f"{label}: {f}" for f in dict.fromkeys(found)]


def main() -> int:
    expect_app(BASE)
    faults: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM, headless=True, args=["--no-sandbox"])
        for width, height in ((1920, 1080), (390, 844)):
            for scheme in ("dark", "light"):
                context = browser.new_context(viewport={"width": width, "height": height}, color_scheme=scheme, is_mobile=width < 500, has_touch=width < 500)
                page = context.new_page()
                page.route("**/api/**", stub)
                for path in SCREENS:
                    page.goto(f"{BASE}{path}?token=t&lang=ru")
                    audit(page, f"{width} {scheme} {path}", faults)
                    if width < 500 and path in PRIMARY:
                        faults += [f"{width} {scheme} {path}: {f}" for f in page.evaluate(PHONE, PRIMARY[path])]
                ATLAS.empty = True
                try:
                    page.goto(f"{BASE}/atlas/sources/incoming?token=t&lang=ru")
                    page.wait_for_selector(".atlas-hero")
                    audit(page, f"{width} {scheme} incoming (empty)", faults)
                    if width < 500:
                        faults += [f"{width} {scheme} incoming (empty): {f}" for f in page.evaluate(PHONE, ".atlas-hero .atlas-composer")]
                finally:
                    ATLAS.empty = False
                # An empty vault: every place is a first screen, read as well as a full one.
                ATLAS.blank = True
                try:
                    for path in ("/atlas", "/atlas/people", "/atlas/timeline", "/atlas/memory/journal"):
                        page.goto(f"{BASE}{path}?token=t&lang=ru")
                        page.wait_for_selector(".atlas-hero[data-state], .atlas-journal [data-state='empty']")
                        audit(page, f"{width} {scheme} {path} (empty vault)", faults)
                        if width < 500 and path in PRIMARY:
                            faults += [f"{width} {scheme} {path} (empty vault): {f}" for f in page.evaluate(PHONE, PRIMARY[path])]
                finally:
                    ATLAS.blank = False
                page.goto(f"{BASE}/atlas?token=t&lang=ru")
                page.wait_for_selector(".atlas-today .composer-field")
                page.keyboard.press("Control+Shift+Space")
                if page.locator(".atlas-capture, [role=dialog]").count():
                    audit(page, f"{width} {scheme} quick capture", faults)
                context.close()
        browser.close()
    for fault in faults:
        print("FAULT", fault)
    if faults:
        print(f"check_atlas_contrast: {len(faults)} fault(s)")
        return 1
    print("Atlas screens: every text readable, icons on their labels' lines, nothing in the browser's default look, at 1920 and 390, dark and light")
    return UNHANDLED.report()


if __name__ == "__main__":
    sys.exit(main())
