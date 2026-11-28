// Quick Drop's decisions, apart from its page so they are tested on their own (quick.test.ts): what
// the clipboard button does with what the shell read, what a failed send says, and which mode the
// window is told to show.

import { ApiError } from "../api";
import { t } from "../i18n";
import { errorText } from "../ui";
import type { AppshotResult, ClipboardResult, QuickMode } from "./bridge";

/** A picture or file waiting to be dropped, with the address its thumbnail is drawn from. */
export type Attached = { file: File; url: string };

/** The mode a shortcut asked for. Anything but "drop" is the conversation box: a shell older than
 *  Quick Drop never says, and a value this page does not know is not a reason to show nothing. */
export function modeOf(value: unknown): QuickMode {
  return value === "drop" ? "drop" : "chat";
}

/** What the clipboard button changes in the box. The text goes into the field at the caret, with a
 *  space between it and the words it lands against so that two pastes do not run together; the
 *  picture, or the sentence about why there is none, is handed back for the page to attach or say. */
export type ClipboardLanding = {
  text: string;
  caret: number;
  picture: Extract<AppshotResult, { ok: true }> | null;
  error: string;
};

export function landClipboard(answer: ClipboardResult | null, text: string, caret: number): ClipboardLanding {
  const unchanged = { text, caret, picture: null, error: "" };
  if (!answer) return unchanged;
  if (!answer.ok) return { ...unchanged, error: clipboardError(answer.error, answer.detail) };
  let next = unchanged;
  const pasted = answer.text.replace(/\r\n?/g, "\n").replace(/\s+$/, "");
  if (pasted) {
    const at = Math.max(0, Math.min(caret, text.length));
    const before = text.slice(0, at);
    const after = text.slice(at);
    const lead = before && !/\s$/.test(before) ? " " : "";
    const tail = after && !/^\s/.test(after) ? " " : "";
    next = { ...next, text: before + lead + pasted + tail + after, caret: (before + lead + pasted).length };
  }
  const shot = answer.picture;
  if (shot && shot.ok) return { ...next, picture: shot };
  if (shot && !shot.ok) return { ...next, error: clipboardError(shot.error, shot.detail) };
  return next;
}

export function clipboardError(error: string, detail = ""): string {
  if (error === "empty" || error === "large") return t(`quickdrop.clipboard.error.${error}`);
  return detail ? t("quickdrop.clipboard.error.failed.detail", { detail }) : t("quickdrop.clipboard.error.failed");
}

/** Whether the host refused the sign-in rather than the drop: the page then says to sign in in the
 *  main window and offers to open it, as Quick Chat does. */
export function isSignedOut(e: unknown): boolean {
  return e instanceof ApiError && (e.status === 401 || e.status === 403);
}

/** The line a failed drop leaves under the box. A host that did not answer at all is the case the
 *  operator meets most (the agent is starting, the machine slept), and the stock "failed to fetch"
 *  says nothing of it. Either way the draft is still in the box, and the line says so. */
export function dropFailure(e: unknown): string {
  if (isSignedOut(e)) return t("quick.signedout");
  const reason = e instanceof ApiError ? errorText(e) : e instanceof TypeError ? t("quickdrop.unreachable") : errorText(e);
  const sentence = /[.!?…]$/.test(reason) ? reason : `${reason}.`;
  return `${sentence} ${t("quickdrop.kept")}`;
}

/** How long the confirmation stays before the window goes: long enough to read two words, short
 *  enough that the operator is back in what they were doing before they have thought about it. */
export const CONFIRM_MS = 900;
