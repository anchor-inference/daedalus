// The runtime every artifact page and artboard loads first: `<script src="./support.js"></script>`.
// The services door answers that name in every folder with this file, so an artifact never ships
// its own copy and every artifact speaks the same bridge.
//
// It runs inside the page's sandbox (an opaque origin, no cookies) and talks to the app around it
// by postMessage, in envelopes of `{dae: 1, type, ...}`. It says only what the page itself shows:
// that it is ready (its title, size and declared tweaks), and what it threw. It takes from the app
// only tweak values, the viewing mode and a request to get ready for a capture, and only from the
// frame's own parent window.
//
// Messages are posted to any origin: the page cannot know the app's origin from inside an opaque
// one, and nothing sent here is a secret. The app trusts a message only when its source is the
// frame it made.
(() => {
  if (window.__daeSupport) return;
  window.__daeSupport = true;
  const parent = window.parent !== window ? window.parent : null;
  const send = (message) => {
    if (!parent) return;
    try { parent.postMessage({ dae: 1, ...message }, "*"); } catch (_) {}
  };
  const text = (value) => {
    try {
      if (typeof value === "string") return value;
      if (value instanceof Error) return `${value.name}: ${value.message}`;
      return JSON.stringify(value);
    } catch (_) {
      return String(value);
    }
  };

  // Errors: what the page threw, what it logged as an error, and a resource that failed to load.
  // Capped, because a page in a render loop can throw on every frame.
  let errors = 0;
  const error = (message, source, line) => {
    if (errors++ >= 50) return;
    send({ type: "error", message: String(message || "error").slice(0, 2000), source: String(source || "").slice(0, 500), line: Number(line) || 0 });
  };
  addEventListener("error", (event) => {
    const target = event.target;
    if (target && target !== window && target.tagName) {
      error(`could not load <${target.tagName.toLowerCase()}> ${target.src || target.href || ""}`, target.src || target.href || "", 0);
      return;
    }
    error(event.message || text(event.error), event.filename, event.lineno);
  }, true);
  addEventListener("unhandledrejection", (event) => error(`unhandled rejection: ${text(event.reason)}`, "", 0));
  const original = console.error.bind(console);
  console.error = (...args) => {
    error(args.map(text).join(" "), "console", 0);
    original(...args);
  };

  // Tweaks: the page declares its levers as CSS custom properties in
  // `<script type="application/json" id="tweaks">`; the defaults are applied at once and the app's
  // live values override them. An enum or boolean is also set as a data attribute on <html>, so a
  // page can select on it (`:root[data-density="compact"]`), which a custom property alone cannot.
  let declared = null;
  const live = {};
  const readDeclared = () => {
    const block = document.getElementById("tweaks");
    if (!block) return null;
    try {
      const parsed = JSON.parse(block.textContent || "null");
      return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : null;
    } catch (_) {
      error("the tweaks block is not JSON", "tweaks", 0);
      return null;
    }
  };
  const valueOf = (spec, value) => {
    if (spec && spec.editor === "range" && typeof value === "number") return `${value}${spec.unit || ""}`;
    if (typeof value === "boolean") return value ? "1" : "0";
    return String(value);
  };
  const apply = () => {
    const root = document.documentElement;
    const names = new Set([...Object.keys(declared || {}), ...Object.keys(live)]);
    for (const name of names) {
      if (!/^--[A-Za-z0-9_-]+$/.test(name)) continue;
      const spec = (declared || {})[name] || {};
      const value = name in live ? live[name] : spec.default;
      if (value === undefined || value === null) continue;
      root.style.setProperty(name, valueOf(spec, value));
      if (spec.editor === "enum" || spec.editor === "boolean" || typeof value === "boolean") {
        root.setAttribute(`data-${name.slice(2)}`, String(value));
      }
    }
  };

  // The viewing mode the app is in. This first runtime only records it; selection and comments
  // build on it.
  let mode = "view";

  // Capture: the page is about to become a picture, a PDF or an SVG. Whatever the editor draws over
  // it (anything marked `data-dae-chrome`, and the caret and scroll bars, which are the browser's)
  // goes, and the capture waits until the page has the look it will keep: loaded, its fonts in,
  // its pictures decoded, anything the page itself holds back with `window.daeReady` (a promise,
  // for a chart drawn after a fetch) settled, finite animations at their end state. Without the
  // waits an export catches the fallback font or a chart's first frame, which the app never shows
  // for longer than a blink. Asked for by `?dae-capture` on the address, by `{type: "capture"}`
  // from the parent (answered `{type: "captured", ...}`), or by the renderer calling
  // `window.__daeCapture()`.
  const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const within = (promise, ms) => Promise.race([Promise.resolve(promise).catch(() => null), pause(ms)]);
  const frame = () => new Promise((resolve) => requestAnimationFrame(() => resolve()));
  const enterCapture = () => {
    mode = "capture";
    const root = document.documentElement;
    root.setAttribute("data-dae-mode", "capture");
    if (document.getElementById("dae-capture-style")) return;
    const style = document.createElement("style");
    style.id = "dae-capture-style";
    style.textContent = "[data-dae-chrome]{display:none!important}"
      + "html[data-dae-mode=capture],html[data-dae-mode=capture] *{caret-color:transparent!important;scrollbar-width:none!important}"
      + "html[data-dae-mode=capture] ::-webkit-scrollbar{display:none!important}";
    (document.head || root).appendChild(style);
  };
  const capture = async () => {
    enterCapture();
    const started = Date.now();
    if (document.readyState !== "complete") await within(new Promise((resolve) => addEventListener("load", resolve, { once: true })), 15000);
    if (document.fonts) await within(document.fonts.ready, 8000);
    const images = Array.from(document.images);
    await within(Promise.all(images.map((image) => (image.decode ? image.decode() : null))), 8000);
    if (window.daeReady && typeof window.daeReady.then === "function") await within(window.daeReady, 10000);
    if (document.getAnimations) {
      for (const animation of document.getAnimations()) {
        try {
          const timing = animation.effect && animation.effect.getComputedTiming();
          if (timing && Number.isFinite(timing.endTime)) animation.finish();
        } catch (_) {}
      }
    }
    if (document.fonts) await within(document.fonts.ready, 2000);
    await frame();
    await frame();
    const root = document.documentElement;
    const body = document.body;
    return {
      ready: true,
      title: document.title.slice(0, 200),
      w: root.clientWidth,
      h: root.clientHeight,
      scroll_w: Math.max(root.scrollWidth, body ? body.scrollWidth : 0),
      scroll_h: Math.max(root.scrollHeight, body ? body.scrollHeight : 0),
      fonts: document.fonts ? document.fonts.status : "",
      broken_images: images.filter((image) => image.complete && image.naturalWidth === 0).map((image) => image.currentSrc || image.src).slice(0, 20),
      errors,
      ms: Date.now() - started,
    };
  };
  window.__daeCapture = capture;
  try {
    if (new URLSearchParams(location.search).has("dae-capture")) enterCapture();
  } catch (_) {}

  addEventListener("message", (event) => {
    if (!parent || event.source !== parent) return;
    const data = event.data;
    if (!data || data.dae !== 1 || typeof data.type !== "string") return;
    if (data.type === "tweaks" && data.values && typeof data.values === "object") {
      for (const [name, value] of Object.entries(data.values)) live[name] = value;
      apply();
    } else if (data.type === "mode" && ["view", "select", "comment", "play"].includes(data.mode)) {
      mode = data.mode;
      document.documentElement.setAttribute("data-dae-mode", mode);
    } else if (data.type === "capture") {
      capture().then((report) => send({ type: "captured", ...report }), (failure) => send({ type: "captured", ready: false, message: text(failure) }));
    }
  });

  const size = () => {
    const root = document.documentElement;
    return { w: Math.max(root.scrollWidth, root.clientWidth), h: Math.max(root.scrollHeight, root.clientHeight) };
  };
  document.addEventListener("DOMContentLoaded", () => {
    declared = readDeclared();
    apply();
  });
  addEventListener("load", () => {
    if (declared === null) declared = readDeclared();
    apply();
    send({ type: "ready", title: document.title.slice(0, 200), size: size(), tweaks: declared });
  });
})();
