// The page of the desktop's Quick window (/app/quick). The window is one frameless box that two
// global shortcuts open: Quick Chat's, which asks the agent, and Quick Drop's, which throws something
// into Atlas. The shortcut says which; this page shows that one and keeps the other as it was, so a
// half-typed question is still there after a drop was made over it.
//
// Both are mounted for good once they have been shown, not swapped: a swap would drop the draft of
// whichever was put away. The one that is not shown is `hidden`, which also takes it out of focus
// and out of the window's height.

import { useEffect, useState } from "react";
import { flushSync } from "react-dom";
import { applyAppearance } from "../appearance";
import type { QuickMode } from "./bridge";
import { modeOf } from "./drop";
import { QuickChat } from "./QuickChat";
import { QuickDrop } from "./QuickDrop";

export function QuickWindow() {
  const bridge = typeof window === "undefined" ? undefined : window.daedalus?.quick;
  // Without the desktop around it (a browser tab on /app/quick) there is only the conversation box.
  const [mode, setMode] = useState<QuickMode | null>(bridge ? null : "chat");
  const [dropShown, setDropShown] = useState(false);

  // The window is painted as the operator set the app up: until this was here it was always dark,
  // whatever their scheme, because only the main app's shell applied the appearance. A change made in
  // the main window reaches this one as a storage event, the system's switch as the media query.
  useEffect(() => {
    const apply = () => applyAppearance();
    apply();
    const mq = window.matchMedia?.("(prefers-color-scheme: dark)");
    mq?.addEventListener("change", apply);
    window.addEventListener("storage", apply);
    return () => {
      mq?.removeEventListener("change", apply);
      window.removeEventListener("storage", apply);
    };
  }, []);

  // The mode is asked once when the page loads, because the press that opened the window sent its
  // event before this page was listening; after that every press says it in the event.
  useEffect(() => {
    if (!bridge) return undefined;
    let alive = true;
    void (bridge.mode?.() ?? Promise.resolve("chat")).then((asked) => alive && setMode((now) => now ?? modeOf(asked))).catch(() => alive && setMode((now) => now ?? "chat"));
    const off = bridge.onShown((detail) => {
      // Drawn at once, before the frame that follows the event: the shell shows the window and only
      // then says which mode, so without it that frame showed the mode it was last hidden in.
      flushSync(() => setMode(modeOf(detail.mode)));
      unveil();
    });
    // Hidden, the page veils itself; shown again, its first frame is the empty, transparent window
    // rather than the other mode's box, and the event above draws the right one and lifts the veil.
    // A show with no event behind it (the window put back after an appshot) lifts it a moment later.
    let timer = 0;
    const root = document.documentElement;
    const unveil = () => {
      window.clearTimeout(timer);
      root.classList.remove("quick-veiled");
    };
    const seen = () => {
      if (document.visibilityState === "hidden") root.classList.add("quick-veiled");
      else timer = window.setTimeout(unveil, 120);
    };
    document.addEventListener("visibilitychange", seen);
    return () => {
      alive = false;
      off();
      document.removeEventListener("visibilitychange", seen);
      window.clearTimeout(timer);
      unveil();
    };
  }, [bridge]);
  useEffect(() => {
    if (mode === "drop") setDropShown(true);
  }, [mode]);

  if (mode === null) return null;
  return (
    <>
      <QuickChat active={mode === "chat"} />
      {(dropShown || mode === "drop") && <QuickDrop active={mode === "drop"} />}
    </>
  );
}
