import React from "react";
import { createRoot } from "react-dom/client";
import { ContextMenuHost } from "./ui/context-menu";
import { App } from "./App";
import { QuickWindow } from "./quick/QuickWindow";
import { SidePanel } from "./sidepanel/SidePanel";
import { VisitApp } from "./visitapp";
import { installShareTransport, shareToken } from "./visit";
import { installFileDrop } from "./filedrop";
import { installFocusOrigin } from "./focusorigin";
// The app's two faces, bundled into hashed assets: the service worker keeps them after the first
// open, and no font host is ever asked. Each sheet declares one variable face per script with its
// unicode range, so a browser fetches only the files for the letters it draws (Latin, Cyrillic).
import "@fontsource-variable/inter";
import "@fontsource-variable/jetbrains-mono";
import "./ui/styles.css";
import "./ui/desktop.css";

// A live link's page (/v/<token>/ on the services door) puts every request under its token before
// anything asks for one, and is not an installable app: it is one conversation, for as long as the link lasts.
const visiting = shareToken();
if (visiting) installShareTransport(visiting);

// Installable as an app: the service worker keeps the shell and the hashed assets; nothing of the API is cached.
if (!visiting && "serviceWorker" in navigator && window.location.protocol === "https:") {
  window.addEventListener("load", () => {
    navigator.serviceWorker.register("/app/sw.js", { scope: "/app/" }).catch(() => undefined);
  });
}

// A file let go of anywhere but a drop target does nothing, on every screen: the browser would otherwise
// open it in place of the app.
installFileDrop();

// The focus ring is a control's; a region shows it only when the reader tabbed to it (focusorigin.ts).
installFocusOrigin();

const root = createRoot(document.getElementById("root")!);
// The desktop's Quick window (Quick Chat and Quick Drop) loads /app/quick: the box alone, without the app around it. The
// Daedalus extension's side panel frames /app/panel: the conversations of that Chrome alone.
const route = window.location.pathname.replace(/\/+$/, "");
const render = () =>
  root.render(
    <React.StrictMode>
      {visiting ? <><VisitApp /><ContextMenuHost /></> : route === "/app/quick" ? <QuickWindow /> : route === "/app/panel" ? <><SidePanel /><ContextMenuHost /></> : <><App /><ContextMenuHost /></>}
    </React.StrictMode>,
  );

// Inside Telegram the first thing the app asks is who the reader is, and that answer is in the
// initData Telegram's own script provides. Outside it, __tgReady is already settled and the app
// renders in the same tick.
const ready = (window as unknown as { __tgReady?: Promise<void> }).__tgReady;
if (ready) void ready.then(render);
else render();
