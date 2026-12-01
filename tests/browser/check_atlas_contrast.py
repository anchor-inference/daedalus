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

And what a person found by looking at every screen and state, each now read by the machine:

- text that runs past the screen's edge, or is cut by a box that clips it with no ellipsis;
- a link whose words are a page's slug (``tokyo-trip-2027``) where its title belongs;
- an i18n key (``atlas.tg.saved``) or one of the assistant's tool names (``WikiSearch``) in the text;
- on a phone, a control a finger cannot press surely: under 40 px tall with its hit area (the app's
  touch height for controls) or under 32 px across;
- an element drawn over another's text (the point at the centre of each line answers someone else),
  sticky bars and open dialogs aside.

Every state ``atlas_shots.py`` photographs is read (the sign-in steps, imports running, paused and failed,
a try's result, sensitive, archived and unsettled pages, the open legend, the capture box, empty, loading
and failed screens): dark in every state at both widths, light in each screen's first, and the desktop's
Quick Drop page. ``ONLY`` keeps the states whose name holds one of its comma-separated words.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

import atlas_shots
from api_stub import DEFAULT_APP, expect_app
from check_quick_drop import BRIDGE as QUICK_BRIDGE
from check_quick_drop import Api as QuickApi
from playwright.sync_api import Page, sync_playwright
from screenshots import UNHANDLED, stub

ROOT = Path(__file__).resolve().parents[2]

BASE = os.environ.get("APP_URL", DEFAULT_APP)
CHROMIUM = os.environ.get("CHROMIUM", "/usr/local/bin/chromium")

AUDIT = r"""
(TOOL_NAMES) => {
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
  const clipped = (el) => {
    for (let e = el; e && e !== document.body; e = e.parentElement) {
      if (getComputedStyle(e).overflowX !== "visible") return e;
    }
    return null;
  };
  const scrollsSideways = (el) => { for (let e = el; e && e !== document.body; e = e.parentElement) { const st = getComputedStyle(e); if ((st.overflowX === "auto" || st.overflowX === "scroll") && e.scrollWidth > e.clientWidth + 1) return true; } return false; };
  const lifted = (e) => { for (let a = e; a && a !== document.body; a = a.parentElement) { const p = getComputedStyle(a).position; if (p === "sticky" || p === "fixed") return true; } return false; };
  const tools = new Set(TOOL_NAMES);
  const walker2 = document.createTreeWalker(scope.body, NodeFilter.SHOW_TEXT);
  for (let n = walker2.nextNode(); n; n = walker2.nextNode()) {
    const text = n.textContent.trim();
    const el = n.parentElement;
    if (!text || !el || !visible(el) || el.closest("svg, canvas, script, style, [aria-hidden=true], textarea, pre, code, .atlas-editor")) continue;
    // A closed disclosure's body still answers with boxes, though nothing of it is drawn.
    if (el.closest("details:not([open])") && !el.closest("summary")) continue;
    if (/\b(atlas|common|settings|fmt|quickdrop|reveal)\.[a-z][A-Za-z]*\.[A-Za-z.]+\b/.test(text)) faults.push(`an i18n key in the text: "${text.slice(0, 50)}" (${where(el)})`);
    const tool = text.split(/[^A-Za-z]+/).find((w) => tools.has(w));
    if (tool) faults.push(`a tool's name in the text: "${tool}" (${where(el)})`);
    if (scrollsSideways(el)) continue;
    const range = document.createRange(); range.selectNodeContents(n);
    for (const r of range.getClientRects()) {
      if (r.width < 1 || r.height < 1 || r.bottom < 0 || r.top > innerHeight) continue;
      const box = clipped(el);
      if (!box && (r.right > innerWidth + 1 || r.left < -1)) { faults.push(`text past the screen's edge: "${text.slice(0, 40)}" (${where(el)})`); break; }
      if (box) {
        const b = box.getBoundingClientRect();
        let ellipsis = false;
        for (let e = el; e && e !== box.parentElement; e = e.parentElement) if (getComputedStyle(e).textOverflow === "ellipsis") ellipsis = true;
        if (!ellipsis && b.width > 0 && b.right > 0 && b.left < innerWidth && (r.right > b.right + 2 || r.left < b.left - 2)) { faults.push(`text cut by its box with no ellipsis: "${text.slice(0, 40)}" (${where(el)})`); break; }
      }
      // What is drawn at the centre of the line: the text's own element, or one inside or around it.
      // An ellipsised line's range runs on past the dots; only what is drawn of it counts.
      // A line scrolled under its list's edge is clipped by the list, not covered by what stands beyond it.
      // Every box that clips counts, not only the nearest: a row's ellipsised title inside a scrolling list was
      // measured against the title's own box, and the rows scrolled out of the list read as covered.
      const shown = { left: 0, right: innerWidth, top: 0, bottom: innerHeight };
      for (let e = el; e && e !== document.body; e = e.parentElement) {
        const st = getComputedStyle(e);
        if (st.overflowX === "visible" && st.overflowY === "visible") continue;
        const c = e.getBoundingClientRect();
        shown.left = Math.max(shown.left, c.left); shown.right = Math.min(shown.right, c.right);
        shown.top = Math.max(shown.top, c.top); shown.bottom = Math.min(shown.bottom, c.bottom);
      }
      const left = Math.max(r.left, shown.left), right = Math.min(r.right, shown.right);
      if (right - left < 1 || (r.top + r.bottom) / 2 < shown.top || (r.top + r.bottom) / 2 > shown.bottom) continue;
      const x = Math.min(Math.max((left + right) / 2, 0), innerWidth - 1), y = Math.min(Math.max((r.top + r.bottom) / 2, 0), innerHeight - 1);
      const top = document.elementFromPoint(x, y);
      if (top && top !== el && !el.contains(top) && !top.contains(el) && !lifted(top) && !lifted(el)
          && !top.closest("[role=dialog], [role=menu], [role=listbox], [role=tooltip], .drawer, .sheet, .popover, .toast-viewport, .notice-toasts")) {
        faults.push(`drawn over the text "${text.slice(0, 30)}": ${where(top)} (${where(el)})`);
        break;
      }
    }
  }
  for (const a of document.querySelectorAll("a")) {
    const text = a.textContent.trim();
    if (visible(a) && /^[a-z0-9]+(?:-[a-z0-9]+)+$/.test(text) && text.length > 6) faults.push(`a link that reads as a slug: "${text}" (${where(a)})`);
  }
  if (matchMedia("(pointer: coarse)").matches) {
    for (const c of document.querySelectorAll("a[href], button, input:not([type=hidden]), select, textarea, summary, [role=button], [role=tab], [role=switch], [role=checkbox]")) {
      if (!visible(c) || c.disabled || c.closest("[aria-hidden=true], .atlas-md, .md, .answer, .prose, .markdown, p")) continue;
      const r = c.getBoundingClientRect();
      let h = r.height, w = r.width;
      const after = getComputedStyle(c, "::after");
      if (after.content !== "none" && after.position === "absolute") {
        const out = (v) => (v.endsWith("px") ? -Math.min(0, parseFloat(v)) : 0);
        h += out(after.top) + out(after.bottom); w += out(after.left) + out(after.right);
      }
      // A field inside the label drawn as its box is pressed anywhere on that box.
      const holder = c.matches("input") && c.closest("label");
      if (holder) { const b = holder.getBoundingClientRect(); h = Math.max(h, b.height); w = Math.max(w, b.width); }
      if (h < 39.5 || w < 31.5) faults.push(`a control too small for a finger (${Math.round(w)} x ${Math.round(h)}): "${(c.textContent || c.getAttribute("aria-label") || c.getAttribute("placeholder") || "").trim().slice(0, 30)}" (${where(c)})`);
    }
  }
  return faults;
}
"""

PRIMARY = {
    "/atlas": ".atlas-today .composer-field",
    "/atlas/sources/incoming": ".atlas-composer",
    "/atlas/memory/pages": ".atlas-tree-filter, .atlas-wiki input[type=search], .page-header input, .atlas-wiki-empty .atlas-hero",
    "/atlas/memory/kinds": ".atlas-kind-card",
    "/atlas/memory/graph": ".atlas-graph canvas, .atlas-graph svg, .atlas-graph-canvas",
    "/atlas/memory/journal": ".atlas-run, .atlas-journal [data-state='empty']",
    "/atlas/people": ".atlas-people-search, .atlas-hero[data-state]",
    "/atlas/timeline": ".atlas-month, .atlas-hero[data-state]",
    "/atlas/sources/telegram": ".atlas-sources .btn, .atlas-sources button",
    "/atlas/sources/vault": ".atlas-sources .btn, .atlas-sources button",
    "/atlas/sources/all": ".atlas-srclist-search",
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

TOOL_NAMES = re.findall(r"\b([A-Z][A-Za-z]+): \"(?:find|read|write|link|act)\"", (ROOT / "miniapp/src/atlas/tools.ts").read_text(encoding="utf-8"))
"""The assistant's tool names, read from the app's own table of them, so a tool added there is looked for here."""

ONLY = [w for w in os.environ.get("ONLY", "").split(",") if w]


def audit(page: Page, label: str, faults: list[str]) -> None:
    page.wait_for_timeout(900)
    found = page.evaluate(AUDIT, TOOL_NAMES)
    faults += [f"{label}: {f}" for f in dict.fromkeys(found)]


def main() -> int:
    expect_app(BASE)
    assert len(TOOL_NAMES) > 20, TOOL_NAMES
    faults: list[str] = []
    states = atlas_shots.stub_states()
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM, headless=True, args=["--no-sandbox"])
        for width, height in ((1920, 1080), (390, 844)):
            for scheme in ("dark", "light"):
                phone = width < 500
                seen: set[str] = set()
                for state in states:
                    first = state.screen not in seen
                    seen.add(state.screen)
                    # Light is read once per screen; dark in every state.
                    if (scheme == "light" and not first) or (ONLY and not any(word in state.name for word in ONLY)):
                        continue
                    context = browser.new_context(viewport={"width": width, "height": height}, color_scheme=scheme, is_mobile=phone, has_touch=phone)
                    page = context.new_page()
                    page.route("**/api/**", atlas_shots.answering(state, stub))
                    if state.before:
                        state.before()
                    label = f"{width} {scheme} {state.name}"
                    try:
                        page.goto(f"{BASE}{state.path}{'&' if '?' in state.path else '?'}token=t&lang=ru")
                        if state.wait:
                            page.wait_for_selector(state.wait, timeout=15000)
                        page.wait_for_timeout(600)
                        if state.act:
                            state.act(page)
                        audit(page, label, faults)
                        path = state.path.split("?", 1)[0]
                        if phone and path in PRIMARY and not (state.hold or state.fail or state.act):
                            faults += [f"{label}: {f}" for f in page.evaluate(PHONE, PRIMARY[path])]
                    except Exception as exc:  # noqa: BLE001 — a state that will not draw is a fault of its own
                        faults.append(f"{label}: the state did not draw: {str(exc).splitlines()[0]}")
                    finally:
                        if state.after:
                            state.after()
                        context.close()
            # The desktop's Quick Drop page, in the small frameless window it is drawn in.
            if width > 500 and (not ONLY or "quickdrop" in ONLY):
                for scheme in ("dark", "light"):
                    context = browser.new_context(viewport={"width": 680, "height": 420}, color_scheme=scheme)
                    context.add_init_script(QUICK_BRIDGE.replace("__PNG__", "") + "\nwindow.__mode = 'drop';")
                    page = context.new_page()
                    page.route("**/api/**", QuickApi())
                    page.goto(f"{BASE}/quick?lang=ru&scheme={scheme}")
                    page.wait_for_selector(".quick-drop-field")
                    audit(page, f"680 {scheme} quick drop", faults)
                    context.close()
        browser.close()
    for fault in faults:
        print("FAULT", fault)
    if faults:
        print(f"check_atlas_contrast: {len(faults)} fault(s)")
        return 1
    print(f"Atlas screens: {len(states)} states read at 1920 and 390, dark and light, and the Quick Drop page: text readable and inside its box, "
          "icons on their labels' lines, no slug, key or tool name, controls a finger can press, nothing drawn over text")
    return UNHANDLED.report()


if __name__ == "__main__":
    sys.exit(main())
