// The page behind a shared link (/share/<token>/): one artifact, looked at by whoever holds the
// link. A page fills the window; a design is its canvas to pan, zoom, page through, focus and play,
// with nothing to edit, comment on or ask. It knows no account and calls nothing of the app's API:
// what to draw comes from `meta` beside it, and the artifact's files from `a/` beside it, which the
// host serves walled off from the app.

import { StrictMode, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import "@fontsource-variable/inter";
import "@fontsource-variable/jetbrains-mono";
import "./ui/styles.css";
import "./ui/desktop.css";
import "./artifacts/artifacts.css";
import "./artifacts/share.css";
import { FRAME_SANDBOX } from "./artifacts/bridge";
import { DesignCanvas } from "./artifacts/DesignCanvas";
import type { VersionFile } from "./artifacts/model";
import { Icon } from "./icons";
import { t } from "./i18n";
import { TooltipProvider } from "./ui/primitives";
import { useMedia } from "./ui/index";

type Meta = { title: string; type: string; version: number; files: { path: string; size?: number; content_type?: string; sha256?: string }[]; canvas: unknown; base?: string };
type Shown = { state: "loading" } | { state: "gone" } | { state: "failed" } | { state: "ready"; meta: Meta };

/** The folder the link's page is served from, with its closing slash: `/share/<token>/`. */
function home(): string {
  const path = window.location.pathname;
  return path.endsWith("/") ? path : `${path}/`;
}

function Shared() {
  const [shown, setShown] = useState<Shown>({ state: "loading" });
  const phone = useMedia("(max-width: 1023px)");
  useEffect(() => {
    let active = true;
    fetch(`${home()}meta`, { credentials: "omit", cache: "no-store" })
      .then(async (response) => {
        if (!active) return;
        if (response.status === 404) { setShown({ state: "gone" }); return; }
        if (!response.ok) { setShown({ state: "failed" }); return; }
        const meta = (await response.json()) as Meta;
        if (!active) return;
        document.title = meta.title || document.title;
        setShown({ state: "ready", meta });
      })
      .catch(() => { if (active) setShown({ state: "failed" }); });
    return () => { active = false; };
  }, []);

  if (shown.state !== "ready") {
    return (
      <div className="sh-note" role={shown.state === "loading" ? "status" : "alert"} data-share={shown.state}>
        {shown.state === "loading" ? t("common.loading") : <><Icon name={shown.state === "gone" ? "unlink" : "alert"} size={20} /><span>{t(shown.state === "gone" ? "artifacts.share.gone" : "artifacts.share.failed")}</span></>}
      </div>
    );
  }
  const { meta } = shown;
  const base = `${window.location.origin}${meta.base && meta.base.startsWith("/") ? meta.base : `${home()}a/`}`;
  const files: VersionFile[] = (meta.files ?? []).map((file) => ({ path: file.path, sha256: file.sha256 ?? "", size: file.size ?? 0, content_type: file.content_type ?? "" }));
  if (meta.type === "design" && meta.canvas) {
    const source = typeof meta.canvas === "string" ? meta.canvas : JSON.stringify(meta.canvas);
    return (
      <div className="sh-view af-viewer" data-share="design">
        <div className="af-body"><DesignCanvas source={source} base={base} files={files} label={meta.title} compact={phone} /></div>
      </div>
    );
  }
  const index = files.find((file) => file.path === "index.html")?.path ?? files.find((file) => /\.html?$/i.test(file.path))?.path;
  if (!index) return <div className="sh-note" role="alert" data-share="failed"><Icon name="alert" size={20} /><span>{t("artifacts.share.failed")}</span></div>;
  return <iframe className="sh-page" data-share="page" title={meta.title} sandbox={FRAME_SANDBOX} referrerPolicy="no-referrer" src={`${base}${index.split("/").map(encodeURIComponent).join("/")}`} />;
}

// The link is opened by people who never chose the app's theme: it follows their system's.
const light = window.matchMedia("(prefers-color-scheme: light)");
const scheme = () => { document.documentElement.dataset.scheme = light.matches ? "light" : "dark"; };
scheme();
light.addEventListener("change", scheme);

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <TooltipProvider><Shared /></TooltipProvider>
  </StrictMode>,
);
