// Where a link pressed inside an artboard goes. An artboard is one file of the design shown in a
// frame of its own, so `<a href="Payment.html">` cannot be followed by the frame (it would load the
// other artboard into this one, out of the canvas's order and history); the page hands the `href`
// over as written and the app resolves it here, against the artboard it was pressed in.

/** Where a link leads: another artboard (with the place in it, if one was named), a page outside
 *  the artifact (opened in a new tab), or nowhere the app follows. */
export type LinkTarget = { kind: "board"; path: string; hash: string } | { kind: "external"; url: string } | { kind: "none" };

/** A base no real address has, so that what resolves against it is known to be inside the artifact. */
const INSIDE = "https://artifact.invalid/";

/**
 * Resolve `href` as written in the artboard at `from` (a path inside the artifact, such as
 * `screens/Cart.html`). A relative or root-relative address lands on another file of the artifact,
 * which is followed only when it is one of `boards`; `http(s)` and `mailto` leave for a new tab;
 * anything else (a script address, a file that is not an artboard) is not followed.
 */
export function resolveLink(from: string, href: string, boards: readonly string[]): LinkTarget {
  const written = href.trim();
  if (!written) return { kind: "none" };
  let url: URL;
  try {
    url = new URL(written, INSIDE + from.split("/").map(encodeURIComponent).join("/"));
  } catch {
    return { kind: "none" };
  }
  if (url.origin !== new URL(INSIDE).origin) {
    return url.protocol === "https:" || url.protocol === "http:" || url.protocol === "mailto:" ? { kind: "external", url: url.href } : { kind: "none" };
  }
  let path: string;
  try {
    path = decodeURIComponent(url.pathname.replace(/^\/+/, ""));
  } catch {
    return { kind: "none" };
  }
  if (!boards.includes(path)) return { kind: "none" };
  return { kind: "board", path, hash: url.hash.replace(/^#/, "") };
}

/** The artboards visited in Play, with the way back: following a link pushes the one left, Back
 *  pops it. Moving by the arrows is not a link and leaves the trail alone. */
export function pushTrail(trail: readonly string[], left: string, max = 50): string[] {
  return [...trail, left].slice(-max);
}
