// The runtime every artifact page and artboard loads first: `<script src="./support.js"></script>`.
// The services door answers that name in every folder with this file, so an artifact never ships
// its own copy and every artifact speaks the same bridge.
//
// It runs inside the page's sandbox (an opaque origin, no cookies) and talks to the app around it
// by postMessage, in envelopes of `{dae: 1, type, ...}`. It says only what the page itself shows:
// that it is ready (its title, size and declared tweaks), and what it threw. It takes from the app
// only tweak values and the viewing mode, and only from the frame's own parent window.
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
