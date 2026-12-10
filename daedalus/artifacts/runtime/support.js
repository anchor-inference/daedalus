// The runtime every artifact page and artboard loads first: `<script src="./support.js"></script>`.
// The services door answers that name in every folder with this file, so an artifact never ships
// its own copy and every artifact speaks the same bridge.
//
// It runs inside the page's sandbox (an opaque origin, no cookies) and talks to the app around it
// by postMessage, in envelopes of `{dae: 1, type, ...}`. It says only what the page itself shows:
// that it is ready (its title, size and declared tweaks), what it threw, while the app is in a
// mode that points at elements, which element the pointer chose, where the elements the app pins
// comments to are, the words the operator highlights, and which link was followed when the app
// moves between artboards itself. It takes from the app tweak values, the viewing mode, a request
// to get ready for a capture, the elements to report the place of, and the editor's changes to the
// elements it chose, and only from the frame's own parent window.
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

  // The viewing mode the app is in. `view` and `play` leave the page entirely to itself. In `select`
  // (and `comment`, which points at elements the same way) the pointer chooses elements instead of
  // pressing them; everything below that listens for a pointer or a key asks `pointing()` first, so
  // a page being viewed or played keeps every key and click it has.
  let mode = "view";
  const pointing = () => mode === "select" || mode === "comment";

  // Element addresses. The app reads the page's source with an HTML parser and numbers the elements
  // under <body> depth first, elements only: `tid` is that number and `path` the child indices from
  // <body> down. The same numbers are counted here on the live document, so both sides name the
  // same element as long as the page's own script has not rebuilt it; the app checks that the two
  // agree with the tag it finds there and treats a mismatch as a stale copy. What this runtime draws
  // over the page lives outside <body>, so it is never counted.
  const everyElement = () => (document.body ? Array.from(document.body.querySelectorAll("*")) : []);
  const pathOf = (element) => {
    const parts = [];
    let node = element;
    while (node && node !== document.body) {
      const above = node.parentElement;
      if (!above) return null;
      parts.unshift(Array.prototype.indexOf.call(above.children, node));
      node = above;
    }
    return node === document.body ? parts.join("/") : null;
  };
  const addressOf = (element, all) => {
    const path = pathOf(element);
    if (path === null) return null;
    const tid = (all || everyElement()).indexOf(element);
    return tid < 0 ? null : { tid, path };
  };
  const resolve = (tid, path, all) => {
    const element = (all || everyElement())[tid];
    return element && pathOf(element) === path ? element : null;
  };
  window.__daeAddress = { of: (element) => addressOf(element), resolve: (tid, path) => resolve(tid, path) };

  // What the properties panel shows of an element: the resolved value of each property it edits.
  const COMPUTED = [
    "display", "position", "width", "height", "minWidth", "maxWidth", "minHeight", "maxHeight", "left", "top", "right", "bottom",
    "flexDirection", "flexWrap", "flexGrow", "alignSelf", "rowGap", "columnGap", "alignItems", "justifyContent",
    "gridTemplateColumns", "gridTemplateRows", "paddingTop", "paddingRight", "paddingBottom", "paddingLeft",
    "marginTop", "marginRight", "marginBottom", "marginLeft", "backgroundColor", "backgroundImage", "opacity",
    "borderTopLeftRadius", "borderTopRightRadius", "borderBottomRightRadius", "borderBottomLeftRadius",
    "borderTopWidth", "borderTopStyle", "borderTopColor", "fontFamily", "fontWeight", "fontSize", "lineHeight",
    "letterSpacing", "color", "textAlign", "boxShadow", "filter", "overflow",
  ];
  const boxOf = (element) => {
    const rect = element.getBoundingClientRect();
    return { x: rect.left, y: rect.top, w: rect.width, h: rect.height };
  };
  const describe = (element, all) => {
    const address = addressOf(element, all);
    if (!address) return null;
    const style = getComputedStyle(element);
    const computed = {};
    for (const name of COMPUTED) computed[name] = style[name];
    const above = element.parentElement;
    const aboveStyle = above ? getComputedStyle(above) : null;
    return {
      ...address,
      tagName: element.localName,
      rect: boxOf(element),
      computed,
      parent: aboveStyle ? { display: aboveStyle.display, flexDirection: aboveStyle.flexDirection, alignItems: aboveStyle.alignItems } : null,
      text: (element.textContent || "").trim().slice(0, 200),
      editable: canEdit(element),
    };
  };

  // The chosen elements (the one chosen last is the one the panel shows), the one under the
  // pointer, and the one whose words are being typed.
  let chosen = [];
  let hovered = null;
  let editing = null;
  let accent = "#6d5efc";
  let zoom = 1;

  // The outlines are drawn here, inside the page, because only the page knows where its elements
  // are; they sit in one layer beside <body>, marked as the editor's so a capture leaves them out.
  let layer = null;
  let hoverBox = null;
  let tag = null;
  const TAG_H = 17;
  const chosenBoxes = [];
  const outline = () => {
    const box = document.createElement("div");
    box.style.cssText = "position:fixed;box-sizing:border-box;pointer-events:none;display:none";
    layer.appendChild(box);
    return box;
  };
  const ensureLayer = () => {
    if (layer && layer.isConnected) return;
    layer = document.createElement("div");
    layer.setAttribute("data-dae-chrome", "");
    layer.style.cssText = "position:fixed;inset:0;pointer-events:none;z-index:2147483647;overflow:hidden";
    document.documentElement.appendChild(layer);
    hoverBox = outline();
    tag = document.createElement("div");
    tag.style.cssText = `position:fixed;pointer-events:none;display:none;white-space:nowrap;color:#fff;font:500 11px system-ui,sans-serif;height:${TAG_H}px;line-height:${TAG_H}px;padding:0 5px;border-radius:3px;transform-origin:0 100%`;
    layer.appendChild(tag);
    chosenBoxes.length = 0;
  };
  const place = (box, element, width, soft) => {
    const rect = element.getBoundingClientRect();
    box.style.display = "block";
    box.style.left = `${rect.left}px`;
    box.style.top = `${rect.top}px`;
    box.style.width = `${rect.width}px`;
    box.style.height = `${rect.height}px`;
    box.style.outline = `${width}px solid ${accent}`;
    box.style.outlineOffset = `${-width}px`;
    box.style.opacity = soft ? "0.55" : "1";
    return rect;
  };
  const draw = () => {
    if (!layer && !pointing()) return;
    ensureLayer();
    chosen = chosen.filter((element) => element.isConnected);
    if (hovered && !hovered.isConnected) hovered = null;
    // The canvas shows the page under a scale; the lines are drawn that much thicker so they stay
    // about two pixels on the screen at any zoom.
    const unit = 1 / Math.max(0.05, zoom);
    const showHover = pointing() && hovered && !editing && !chosen.includes(hovered);
    if (showHover) place(hoverBox, hovered, Math.max(1, unit), true);
    else hoverBox.style.display = "none";
    while (chosenBoxes.length < chosen.length) chosenBoxes.push(outline());
    chosenBoxes.forEach((box, index) => {
      if (pointing() && chosen[index]) place(box, chosen[index], Math.max(1, 2 * unit), false);
      else box.style.display = "none";
    });
    const named = showHover ? hovered : pointing() && !editing ? chosen[chosen.length - 1] : null;
    if (named) {
      const rect = named.getBoundingClientRect();
      tag.textContent = `${named.localName} ${Math.round(rect.width)}×${Math.round(rect.height)}`;
      tag.style.display = "block";
      tag.style.background = accent;
      tag.style.transform = `scale(${unit})`;
      tag.style.left = `${Math.max(0, rect.left)}px`;
      // Above the element, or just inside its top when there is no room above.
      const above = rect.top - TAG_H * unit >= 0;
      tag.style.top = `${above ? rect.top - TAG_H : rect.top - TAG_H + TAG_H * unit}px`;
      tag.style.opacity = showHover ? "0.75" : "1";
    } else tag.style.display = "none";
  };

  let reporting = false;
  // `pointer` marks a choice the operator made here, in the page, apart from one the app asked for
  // or an echo after a change: the app takes the keyboard to its canvas only for the first.
  const report = (pointer, at) => {
    chosen = chosen.filter((element) => element.isConnected);
    const primary = chosen[chosen.length - 1];
    const point = at ? { point: { x: at.clientX, y: at.clientY, sx: scrollX, sy: scrollY } } : {};
    if (!primary) {
      send({ type: "select", tid: null, path: null, selection: [], pointer: !!pointer, ...point });
      return;
    }
    const all = everyElement();
    const described = describe(primary, all);
    if (!described) return;
    const selection = chosen.map((element) => {
      const address = addressOf(element, all);
      return address ? { ...address, tagName: element.localName, rect: boxOf(element) } : null;
    }).filter(Boolean);
    send({ type: "select", ...described, selection, pointer: !!pointer, ...point });
  };
  // After a change to a chosen element the app is told its new values, once per frame however many
  // changes arrived (a value being dragged sends one every pointer move).
  const reportSoon = () => {
    if (reporting) return;
    reporting = true;
    requestAnimationFrame(() => {
      reporting = false;
      draw();
      if (chosen.length) report();
    });
  };

  // Which element a press means: the deepest one under the pointer, with a drawing taken whole (a
  // press on one stroke of an icon means the icon).
  const pick = (target) => {
    let element = target instanceof Element ? target : null;
    if (!element || !document.body || element === document.body || !document.body.contains(element)) return null;
    while (element.ownerSVGElement) element = element.ownerSVGElement;
    return element;
  };

  // Words are edited where they stand: only in an element that holds nothing but text, since that
  // is what the app can write back as one span of the source.
  const NO_TEXT = ["script", "style", "textarea", "select", "option", "input", "img", "svg", "br", "hr", "iframe", "video", "audio", "canvas"];
  const canEdit = (element) => element.children.length === 0 && !NO_TEXT.includes(element.localName) && !(element instanceof SVGElement);
  const finishEdit = (keep) => {
    const current = editing;
    if (!current) return;
    editing = null;
    const { element, before, attribute } = current;
    element.removeEventListener("blur", current.onBlur);
    const text = (element.textContent || "").replace(/\n+$/, "");
    if (attribute === null) element.removeAttribute("contenteditable");
    else element.setAttribute("contenteditable", attribute);
    document.documentElement.removeAttribute("data-dae-editing");
    if (!keep || text === before) element.textContent = before;
    else {
      // The browser may have left a <br> of its own in the element; the source gets text only.
      element.textContent = text;
      const address = addressOf(element);
      if (address) send({ type: "text", ...address, text });
    }
    try { getSelection().removeAllRanges(); } catch (_) {}
    draw();
    report();
  };
  const startEdit = (element) => {
    if (editing || !canEdit(element)) return;
    const onBlur = () => finishEdit(true);
    editing = { element, before: element.textContent || "", attribute: element.getAttribute("contenteditable"), onBlur };
    element.setAttribute("contenteditable", "plaintext-only");
    if (element.contentEditable !== "plaintext-only") element.setAttribute("contenteditable", "true");
    document.documentElement.setAttribute("data-dae-editing", "");
    element.addEventListener("blur", onBlur);
    element.focus();
    try {
      const range = document.createRange();
      range.selectNodeContents(element);
      const selection = getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
    } catch (_) {}
    chosen = [element];
    draw();
  };

  const insideEdit = (target) => !!editing && target instanceof Node && editing.element.contains(target);
  const quiet = (event) => {
    event.preventDefault();
    event.stopPropagation();
  };
  // `at` is where the press landed, in the page's window: a comment is pinned at that spot of the
  // element (or of the page, when the press was on nothing but the page itself).
  const choose = (target, add, at) => {
    const element = pick(target);
    if (!element) chosen = [];
    else if (add) chosen = chosen.includes(element) ? chosen.filter((item) => item !== element) : [...chosen, element];
    else chosen = [element];
    draw();
    report(true, at);
  };
  // A finger's press is told apart from a drag here, because the browser makes no click of a touch
  // whose pointerdown was refused its default: where it went down, and what the last tap chose.
  let touch = null;
  let lastTap = { at: 0, element: null };
  let tapped = 0;
  const onPress = (event) => {
    if (!pointing()) return;
    if (insideEdit(event.target)) return;
    // The page's own handlers do not hear a press that chooses; without the default there is no
    // focus, no text selection and no drag either.
    quiet(event);
    if (editing) finishEdit(true);
    if (event.type === "pointerdown" && event.pointerType !== "mouse") touch = { id: event.pointerId, x: event.clientX, y: event.clientY };
  };
  addEventListener("pointerdown", onPress, true);
  addEventListener("mousedown", onPress, true);
  addEventListener("pointerup", (event) => {
    if (!pointing() || insideEdit(event.target)) return;
    event.stopPropagation();
    const down = touch;
    touch = null;
    if (!down || down.id !== event.pointerId || Math.hypot(event.clientX - down.x, event.clientY - down.y) > 8) return;
    const element = pick(event.target);
    const now = Date.now();
    tapped = now;
    // A second tap on the same element soon after the first is a finger's double click.
    if (mode === "select" && element && lastTap.element === element && now - lastTap.at < 400) {
      lastTap = { at: 0, element: null };
      startEdit(element);
      return;
    }
    lastTap = { at: now, element };
    choose(event.target, false, event);
  }, true);
  addEventListener("pointercancel", () => { touch = null; }, true);
  addEventListener("mouseup", (event) => { if (pointing() && !insideEdit(event.target)) event.stopPropagation(); }, true);
  addEventListener("click", (event) => {
    if (!pointing() || insideEdit(event.target)) return;
    quiet(event);
    // A browser that does make a click of that touch has had it answered already.
    if (Date.now() - tapped < 500) return;
    choose(event.target, mode === "select" && event.shiftKey, event);
  }, true);
  addEventListener("dblclick", (event) => {
    if (mode !== "select" || insideEdit(event.target)) return;
    quiet(event);
    const element = pick(event.target);
    if (element) startEdit(element);
  }, true);
  for (const name of ["auxclick", "submit", "dragstart"]) {
    addEventListener(name, (event) => { if (pointing() && !insideEdit(event.target)) quiet(event); }, true);
  }
  addEventListener("pointermove", (event) => {
    if (!pointing() || editing) return;
    const element = pick(event.target);
    if (element === hovered) return;
    hovered = element;
    draw();
  }, true);
  // The pointer left the page (for the canvas, the panel): nothing in it is under the pointer now.
  const unhover = (event) => {
    if (event.relatedTarget || !hovered) return;
    hovered = null;
    draw();
  };
  addEventListener("pointerout", unhover, true);
  addEventListener("mouseout", unhover, true);
  // The keys an editor needs reach the app, which has no other way to hear them while the frame has
  // the focus. Only while pointing: a page being viewed or played keeps every key.
  // Letters by their place on the keyboard, so they are the same keys in any layout.
  const EDITOR_KEYS = ["Delete", "Backspace"];
  const EDITOR_CODES = ["KeyV", "KeyH", "KeyC"];
  const EDITOR_CHORDS = ["KeyZ", "KeyY", "KeyD", "KeyG", "KeyS"];
  addEventListener("keydown", (event) => {
    if (!pointing()) return;
    if (editing) {
      event.stopPropagation();
      if (event.key === "Enter" && !event.shiftKey) {
        event.preventDefault();
        finishEdit(true);
      } else if (event.key === "Escape") {
        event.preventDefault();
        finishEdit(false);
      }
      return;
    }
    if (event.key === "Escape") {
      quiet(event);
      const primary = chosen[chosen.length - 1];
      const above = primary ? primary.parentElement : null;
      chosen = above && above !== document.body && document.body.contains(above) ? [above] : [];
      draw();
      report(true);
      return;
    }
    const chord = event.ctrlKey || event.metaKey;
    const ours = chord ? EDITOR_CHORDS.includes(event.code) : !event.altKey && (EDITOR_KEYS.includes(event.key) || EDITOR_CODES.includes(event.code));
    if (!ours) return;
    quiet(event);
    send({ type: "key", key: event.key, code: event.code, ctrl: chord, shift: event.shiftKey, alt: event.altKey });
  }, true);
  // The wheel over a page being pointed at is the canvas's: it pans and zooms the canvas, as it
  // does everywhere else on it.
  addEventListener("wheel", (event) => {
    if (!pointing()) return;
    event.preventDefault();
    send({ type: "wheel", dx: event.deltaX, dy: event.deltaY, unit: event.deltaMode, ctrl: event.ctrlKey || event.metaKey, x: event.clientX, y: event.clientY });
  }, { capture: true, passive: false });
  // Where the chosen elements are now, after the page scrolled or changed size, so whatever the app
  // draws for them can follow.
  let moving = false;
  const moved = () => {
    if (!layer || moving) return;
    moving = true;
    requestAnimationFrame(() => {
      moving = false;
      draw();
      if (!pointing() || !chosen.length) return;
      const all = everyElement();
      send({ type: "rect", items: chosen.map((element) => ({ ...addressOf(element, all), rect: boxOf(element) })).filter((item) => item.path !== undefined) });
    });
  };
  addEventListener("scroll", moved, { capture: true, passive: true });
  addEventListener("resize", moved);
  addEventListener("blur", () => finishEdit(true));

  // The elements the app pins comment threads to, and where each is now: reported when asked, and
  // again whenever the page scrolls, changes size or is changed by the editor, so a pin follows its
  // element. An address that names nothing here is reported with no box: the app then draws that
  // thread as a pin of its own, where the element last was.
  let pinned = [];
  let pinning = false;
  const reportPins = () => {
    if (!pinned.length || pinning) return;
    pinning = true;
    requestAnimationFrame(() => {
      pinning = false;
      const all = everyElement();
      send({
        type: "pins",
        scroll: { x: scrollX, y: scrollY },
        items: pinned.map((item) => {
          const element = resolve(item.tid, item.path, all);
          return { tid: item.tid, path: item.path, rect: element ? boxOf(element) : null };
        }),
      });
    });
  };
  addEventListener("scroll", reportPins, { capture: true, passive: true });
  addEventListener("resize", reportPins);
  if (typeof ResizeObserver === "function") {
    const watcher = new ResizeObserver(() => reportPins());
    const watch = () => { watcher.observe(document.documentElement); if (document.body) watcher.observe(document.body); };
    if (document.body) watch();
    else document.addEventListener("DOMContentLoaded", watch);
  }

  // The words the operator highlights in the page, so a message written beside it can say "this".
  // Said once the selection rests, and only when it changed.
  let words = "";
  let wordsTimer = 0;
  document.addEventListener("selectionchange", () => {
    if (editing) return;
    clearTimeout(wordsTimer);
    wordsTimer = setTimeout(() => {
      let now = "";
      try { now = String(getSelection() || "").trim().slice(0, 2000); } catch (_) {}
      if (now === words) return;
      words = now;
      send({ type: "words", text: now });
    }, 250);
  });

  // Links between artboards. While the app shows artboards (it says so with `links` in the mode
  // message), a press on `<a href>` in view or play is the app's to follow: another artboard is
  // another frame, so the page must not load it into this one. A link to a place in the page
  // (`#id`) scrolls the page itself, never the app around it. The page's own handler may refuse the
  // press first (`preventDefault`); that is the page's choice and is kept. A page artifact (no
  // `links`) keeps the browser's own behaviour, which moves between its files in place.
  let links = false;
  addEventListener("click", (event) => {
    if (!links || pointing() || mode === "capture" || event.defaultPrevented || event.button !== 0) return;
    const anchor = event.target instanceof Element ? event.target.closest("a[href]") : null;
    if (!anchor || anchor.hasAttribute("download")) return;
    const href = anchor.getAttribute("href") || "";
    if (href.startsWith("#")) {
      event.preventDefault();
      const id = decodeURIComponent(href.slice(1));
      const target = id ? document.getElementById(id) || document.getElementsByName(id)[0] : null;
      const top = target ? target.getBoundingClientRect().top + scrollY : 0;
      if (!id || target) window.scrollTo({ top, behavior: "smooth" });
      return;
    }
    if (/^(javascript|data|blob):/i.test(href.trim())) return;
    event.preventDefault();
    send({ type: "navigate", href: href.slice(0, 2000) });
  });

  const enterMode = (next) => {
    mode = next;
    const root = document.documentElement;
    root.setAttribute("data-dae-mode", mode);
    if (pointing() && !document.getElementById("dae-mode-style")) {
      const style = document.createElement("style");
      style.id = "dae-mode-style";
      style.textContent = "html[data-dae-mode=select] *,html[data-dae-mode=comment] *{cursor:default!important;-webkit-user-select:none!important;user-select:none!important}"
        + "html[data-dae-editing] [contenteditable]{cursor:text!important;-webkit-user-select:text!important;user-select:text!important;outline:none!important}";
      (document.head || root).appendChild(style);
    }
    if (!pointing()) {
      finishEdit(true);
      chosen = [];
      hovered = null;
    }
    draw();
  };

  // The editor's changes, made to the live document so the page shows them at once. The app makes
  // the same change to the source; every element is found by its address before anything moves, so
  // the numbers mean what they meant when the app wrote them.
  const setStyle = (element, data) => {
    if (typeof data.css === "string") {
      if (data.css) element.setAttribute("style", data.css);
      else element.removeAttribute("style");
      return;
    }
    for (const [name, value] of Object.entries(data.style || {})) {
      if (value === null || value === "") element.style.removeProperty(name);
      else {
        const text = String(value);
        const important = /\s*!\s*important\s*$/i.test(text);
        element.style.setProperty(name, text.replace(/\s*!\s*important\s*$/i, ""), important ? "important" : "");
      }
    }
  };
  const changeDocument = (data) => {
    const all = everyElement();
    const found = (item) => resolve(item.tid, item.path, all);
    if (data.op === "attr" || data.op === "text" || data.op === "move") {
      const element = found(data);
      if (!element) return;
      if (data.op === "attr") {
        if (data.value === null || data.value === undefined) element.removeAttribute(data.name);
        else element.setAttribute(data.name, String(data.value));
      } else if (data.op === "text") {
        if (element.textContent !== data.text) element.textContent = String(data.text);
      } else {
        const above = element.parentElement;
        if (!above) return;
        above.removeChild(element);
        above.insertBefore(element, above.children[data.index] || null);
      }
      return;
    }
    const elements = (data.items || []).map(found).filter(Boolean);
    if (data.op === "remove") for (const element of elements) element.remove();
    else if (data.op === "duplicate") for (const element of elements) element.after(element.cloneNode(true));
    else if (data.op === "wrap" && elements.length) {
      const wrapper = document.createElement("div");
      wrapper.setAttribute("style", String(data.css || ""));
      elements[0].before(wrapper);
      for (const element of elements) wrapper.appendChild(element);
    }
  };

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
      if (typeof data.accent === "string" && /^#[0-9a-fA-F]{3,8}$/.test(data.accent)) accent = data.accent;
      if (Number.isFinite(data.zoom) && data.zoom > 0) zoom = data.zoom;
      links = data.links === true;
      if (mode === "capture") return;
      enterMode(data.mode);
    } else if (data.type === "preview-style") {
      const element = resolve(data.tid, data.path);
      if (!element) return;
      setStyle(element, data);
      reportSoon();
      reportPins();
    } else if (data.type === "dom") {
      changeDocument(data);
      reportSoon();
      reportPins();
    } else if (data.type === "pins" && Array.isArray(data.items)) {
      pinned = data.items.filter((item) => item && Number.isInteger(item.tid) && typeof item.path === "string").slice(0, 500);
      reportPins();
    } else if (data.type === "select-set" && Array.isArray(data.items)) {
      const all = everyElement();
      chosen = data.items.map((item) => resolve(item.tid, item.path, all)).filter(Boolean);
      if (data.reveal && chosen.length && chosen[chosen.length - 1].scrollIntoView) chosen[chosen.length - 1].scrollIntoView({ block: "nearest", inline: "nearest" });
      draw();
      report();
    } else if (data.type === "hover") {
      hovered = data.tid === null || data.tid === undefined ? null : resolve(data.tid, data.path);
      draw();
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
