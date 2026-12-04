// A row that scrolls sideways — a sheet's tabs, a filter strip, a phone's special keys — says so by
// fading the edge that has more behind it. Without it the last item was simply cut by the screen's
// edge ("Wake" for Wake-ups, "Finishe", a key reduced to a sliver) and read as a rendering fault
// rather than as more to swipe to. A plain mouse wheel moves such a row too (useWheelSideways). A sheet's body does the same downwards: a touch screen draws no
// scrollbar, and a hire sheet whose last fields sat below the fold looked complete without them.
// The styles live in styles.css under [data-fade] and [data-more].

import { useEffect, type RefObject } from "react";

/** Which edges of `el` have content scrolled past them: "", "start", "end" or "both". */
export function fadeFor(scrollLeft: number, clientWidth: number, scrollWidth: number): string {
  // A pixel of slack: fractional widths leave scrollWidth a hair above clientWidth on a row that fits.
  const start = scrollLeft > 1;
  const end = scrollLeft + clientWidth < scrollWidth - 1;
  return start && end ? "both" : start ? "start" : end ? "end" : "";
}

/** Whether a column scrolled to `scrollTop` has more below what it shows. */
export function moreBelow(scrollTop: number, clientHeight: number, scrollHeight: number): boolean {
  return scrollTop + clientHeight < scrollHeight - 1;
}

/** Keep `data-fade` on the element current as it scrolls, resizes or gains items. `watch` is
 *  anything that changes what the row holds (a selected tab to bring into view, a count). */
export function useEdgeFade(ref: RefObject<HTMLElement | null>, watch?: unknown): void {
  useWatchScroll(ref, watch, (el) => {
    const fade = fadeFor(el.scrollLeft, el.clientWidth, el.scrollWidth);
    if ((el.dataset.fade ?? "") !== fade) el.dataset.fade = fade;
  });
}

/** Where a plain mouse wheel moves a sideways row, or null to leave the event to the browser. A
 *  browser scrolls a row that overflows only sideways with Shift held, so a wheel that turns only
 *  vertically did nothing over the panel's strip of tabs; its turn is read as a step along the row.
 *  A gesture that is already sideways (a trackpad's swipe, Shift with the wheel) is the browser's,
 *  and so is one over a row that fits or is already at the end it moves towards: there is nothing
 *  to take the event for. Line and page steps (Firefox) are turned into pixels first. */
export function sidewaysStep(e: { deltaX: number; deltaY: number; deltaMode: number; ctrlKey?: boolean }, scrollLeft: number, clientWidth: number, scrollWidth: number): number | null {
  if (e.ctrlKey || Math.abs(e.deltaX) >= Math.abs(e.deltaY)) return null;
  const room = scrollWidth - clientWidth;
  if (room <= 1) return null;
  const step = e.deltaY * (e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? clientWidth : 1);
  const next = Math.min(room, Math.max(0, scrollLeft + step));
  return Math.abs(next - scrollLeft) < 0.5 ? null : next;
}

/** Let a plain wheel scroll the sideways row `ref` (see sidewaysStep). The listener is the
 *  element's own and not React's `onWheel`: React registers wheel listeners as passive, and a
 *  passive listener cannot keep the page from also scrolling under the row. */
export function useWheelSideways(ref: RefObject<HTMLElement | null>): void {
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const onWheel = (e: WheelEvent) => {
      const next = sidewaysStep(e, el.scrollLeft, el.clientWidth, el.scrollWidth);
      if (next === null) return;
      e.preventDefault();
      el.scrollLeft = next;
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, [ref]);
}

/** Keep `data-more="below"` on a vertically scrolling element while content waits under its fold. */
export function useMoreBelow(ref: RefObject<HTMLElement | null>, watch?: unknown): void {
  useWatchScroll(ref, watch, (el) => {
    const more = moreBelow(el.scrollTop, el.clientHeight, el.scrollHeight) ? "below" : "";
    if ((el.dataset.more ?? "") !== more) el.dataset.more = more;
  });
}

function useWatchScroll(ref: RefObject<HTMLElement | null>, watch: unknown, measure: (el: HTMLElement) => void): void {
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const update = () => measure(el);
    update();
    el.addEventListener("scroll", update, { passive: true });
    const resized = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(update);
    resized?.observe(el);
    const changed = typeof MutationObserver === "undefined" ? null : new MutationObserver(update);
    changed?.observe(el, { childList: true, subtree: true, characterData: true });
    return () => {
      el.removeEventListener("scroll", update);
      resized?.disconnect();
      changed?.disconnect();
    };
  }, [ref, watch]);
}
