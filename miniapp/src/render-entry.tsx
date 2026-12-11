// The canvas renderer: a page of the app's build that draws one page of a canvas it is handed, still
// and at its own size, and says when it is ready. The host loads it in its headless browser for an
// export of a whole canvas (daedalus/artifacts/render.py), with what to draw set as
// `window.__DAE_RENDER__` before this code runs, and photographs it once `window.__daeComposed`
// is set. It asks the host for nothing but the artboards' own files.

import { createRoot } from "react-dom/client";
import "@fontsource-variable/inter";
import "@fontsource-variable/jetbrains-mono";
import "./ui/styles.css";
import { readCanvas, type RawDoc } from "./artifacts/canvas/doc";
import { StaticCanvas, type Composed } from "./artifacts/canvas/Static";

type Payload = { canvas?: unknown; base?: string; files?: unknown; page?: string; only?: unknown; theme?: string };

const scope = window as unknown as { __DAE_RENDER__?: Payload; __daeComposed?: Composed };
const payload = scope.__DAE_RENDER__ ?? {};
const doc: RawDoc = typeof payload.canvas === "string" ? readCanvas(payload.canvas) ?? {} : payload.canvas && typeof payload.canvas === "object" ? (payload.canvas as RawDoc) : {};
const base = typeof payload.base === "string" ? (payload.base.endsWith("/") ? payload.base : `${payload.base}/`) : "";
const files = Array.isArray(payload.files) ? payload.files.map((file) => (typeof file === "string" ? file : String((file as { path?: unknown })?.path ?? ""))).filter(Boolean) : [];
const only = Array.isArray(payload.only) ? payload.only.filter((id): id is string => typeof id === "string") : null;

// The theme the operator saw it in; the document itself has no margin for the picture to catch.
document.documentElement.dataset.scheme = payload.theme === "light" ? "light" : "dark";
document.documentElement.style.overflow = "hidden";
document.body.style.margin = "0";

createRoot(document.getElementById("root")!).render(
  <StaticCanvas doc={doc} page={typeof payload.page === "string" ? payload.page : ""} only={only} base={base} files={files} onComposed={(report) => { scope.__daeComposed = report; }} />,
);
