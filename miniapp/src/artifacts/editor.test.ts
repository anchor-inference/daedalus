import { describe, expect, it } from "vitest";
import { ConflictError, EditorHub, type Notice, type Published, type Transport } from "./editor";
import { addressOf, parseSource, type Address } from "./source";
import type { VersionFile } from "./model";

const SOURCE = '<!doctype html><html><head><script src="./support.js"></script></head><body><main style="display: flex;"><h1 style="color: #111;">Cart</h1><p>Three items</p><button style="background: #222;">Pay</button></main></body></html>';

/** A host with one artboard: versions of its text, the per-file refusal, and what was asked of it. */
class Host implements Transport {
  texts: string[] = ["", SOURCE];
  published: { base: number; text: string }[] = [];
  gate: Promise<void> | null = null;
  failNext = false;

  get version(): number { return this.texts.length - 1; }
  get live(): string { return this.texts[this.version]; }

  files(): VersionFile[] {
    return [{ path: "Cart.html", sha256: `sha-${this.version}`, size: this.live.length, content_type: "text/html" }];
  }

  /** The agent writes the artboard. */
  agent(change: (text: string) => string): void {
    this.texts.push(change(this.live));
  }

  read = async (_path: string, version: number): Promise<string> => this.texts[version];

  publish = async (base: number, sent: Record<string, string | null>): Promise<Published> => {
    // The page editor only ever writes a page's text; a removal is the canvas's.
    const files = sent as Record<string, string>;
    if (this.gate) await this.gate;
    if (this.failNext) {
      this.failNext = false;
      throw new Error("offline");
    }
    this.published.push({ base, text: files["Cart.html"] });
    if (this.texts[base] !== this.live) throw new ConflictError(this.version, ["Cart.html"]);
    this.texts.push(files["Cart.html"]);
    return { version: this.version, files: this.files() };
  };
}

function setup() {
  const host = new Host();
  const posts: Record<string, unknown>[] = [];
  const notices: Notice[] = [];
  let publishedCalls = 0;
  const hub = new EditorHub({
    transport: host,
    post: (_path, message) => { posts.push(message); },
    srcOf: (path, files) => `door/${path}?h=${files.find((file) => file.path === path)?.sha256}`,
    published: () => { publishedCalls += 1; },
    notify: (notice) => { notices.push(notice); },
    delay: 5,
  });
  hub.sync(host.files(), host.version);
  const follow = () => hub.sync(host.files(), host.version);
  return { host, hub, posts, notices, follow, calls: () => publishedCalls };
}

async function opened() {
  const kit = setup();
  const editor = kit.hub.open("Cart.html");
  await settle();
  return { ...kit, editor };
}

function settle(): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, 0));
}

function at(source: string, tag: string): Address {
  return addressOf(parseSource(source).elements.find((element) => element.tag === tag)!);
}

describe("undo and redo", () => {
  it("walk the artboard's source back and forward, one edit a step", async () => {
    const { hub, editor, host } = await opened();
    hub.setMode("select");
    hub.frameSelected("Cart.html", [at(SOURCE, "h1")], null);
    expect(hub.edit((targets) => ({ kind: "style", targets, props: { color: "#c00" } }))).toBe(true);
    const red = editor.doc!.source;
    expect(red).toContain('<h1 style="color: #c00;">');
    expect(hub.edit((targets) => ({ kind: "style", targets, props: { "font-size": "40px" } }))).toBe(true);
    const big = editor.doc!.source;
    expect(editor.canUndo).toBe(true);
    expect(editor.canRedo).toBe(false);

    expect(hub.undo()).toBe(true);
    expect(editor.doc!.source).toBe(red);
    expect(hub.undo()).toBe(true);
    expect(editor.doc!.source).toBe(SOURCE);
    expect(hub.undo()).toBe(false);
    expect(hub.redo()).toBe(true);
    expect(hub.redo()).toBe(true);
    expect(editor.doc!.source).toBe(big);
    expect(hub.redo()).toBe(false);

    // A new edit after an undo ends what could be redone.
    hub.undo();
    hub.edit((targets) => ({ kind: "style", targets, props: { opacity: "0.5" } }));
    expect(editor.canRedo).toBe(false);
    await editor.flush();
    expect(host.live).toBe(editor.doc!.source);
    expect(editor.state).toBe("saved");
  });

  it("tell the page each style that changed, and load it again for anything else", async () => {
    const { hub, posts } = await opened();
    hub.srcFor("Cart.html", "door/Cart.html?h=sha-1");
    hub.frameSelected("Cart.html", [at(SOURCE, "h1")], null);
    hub.edit((targets) => ({ kind: "style", targets, props: { color: "#c00" } }));
    posts.length = 0;
    hub.undo();
    expect(posts).toEqual([{ type: "preview-style", tid: 1, path: "0/0", css: "color: #111;" }]);

    hub.edit((targets) => ({ kind: "remove", targets }));
    expect(hub.selection?.items).toEqual([{ tid: 0, path: "0", tag: "main" }]);
    posts.length = 0;
    // Undoing a removal is not a style: the frame is not told anything until it has loaded again.
    hub.undo();
    expect(posts).toEqual([]);
    expect(hub.srcFor("Cart.html", "door/Cart.html?h=sha-1")).toBe("door/Cart.html?h=sha-1");
  });

  it("keeps a frame where it is across its own saves, and loads it again after a reload", async () => {
    const { hub, editor, host, follow, calls } = await opened();
    const first = hub.srcFor("Cart.html", "door/Cart.html?h=sha-1");
    hub.frameSelected("Cart.html", [at(SOURCE, "h1")], null);
    hub.edit((targets) => ({ kind: "style", targets, props: { color: "#c00" } }));
    await editor.flush();
    expect(calls()).toBe(1);
    // The canvas draws once more with the old files before the new version reaches it: the answer to
    // the save came first. That render must not unpin the frame, or the next one reloads it.
    expect(hub.srcFor("Cart.html", "door/Cart.html?h=sha-1")).toBe(first);
    follow();
    // The canvas computes a new address for the new bytes; the page already shows them.
    expect(hub.srcFor("Cart.html", `door/Cart.html?h=sha-${host.version}`)).toBe(first);

    hub.edit((targets) => ({ kind: "remove", targets }));
    hub.undo();
    await editor.flush();
    follow();
    const reloaded = hub.srcFor("Cart.html", `door/Cart.html?h=sha-${host.version}`);
    // The removal and its undo cancelled out, so nothing was published: the page still has to load
    // again, as it shows the element removed.
    expect(calls()).toBe(1);
    expect(reloaded).not.toBe(first);
    expect(reloaded.startsWith(`door/Cart.html?h=sha-${host.version}&r=`)).toBe(true);
    expect(hub.stale("Cart.html")).toBe(true);
    hub.frameReady("Cart.html");
    expect(hub.stale("Cart.html")).toBe(false);
    // And the agent's next version moves it on.
    host.agent((text) => text.replace("Three", "Four"));
    follow();
    await settle();
    expect(hub.srcFor("Cart.html", `door/Cart.html?h=sha-${host.version}`)).toContain(`sha-${host.version}`);
    expect(editor.doc!.source).toContain("Four items");
    expect(editor.canUndo).toBe(false);
  });
});

describe("a page that has to load again", () => {
  it("waits for the save that carries everything, when more was undone during one", async () => {
    const { hub, editor, host, follow } = await opened();
    const first = hub.srcFor("Cart.html", "door/Cart.html?h=sha-1");
    hub.frameSelected("Cart.html", [at(SOURCE, "p")], null);
    hub.edit((targets) => ({ kind: "duplicate", targets }));
    hub.edit((targets) => ({ kind: "wrap", targets, css: "display: flex;" }));
    await editor.flush();
    let open: () => void = () => undefined;
    host.gate = new Promise((resolve) => { open = resolve; });
    // The first undo's save is on its way when the second undo is made.
    hub.undo();
    const saving = editor.flush();
    hub.undo();
    host.gate = null;
    open();
    await saving;
    // That save carried the text of one undo ago: the page is not sent to it.
    expect(hub.srcFor("Cart.html", "door/Cart.html?h=sha-1")).toBe(first);
    expect(hub.stale("Cart.html")).toBe(true);
    await editor.flush();
    expect(host.live).toBe(SOURCE);
    follow();
    expect(hub.srcFor("Cart.html", `door/Cart.html?h=sha-${host.version}`)).toBe(`door/Cart.html?h=sha-${host.version}&r=2`);
  });
});

describe("saving", () => {
  it("publishes the text a moment after the last change, against the version it was read at", async () => {
    const { hub, editor, host } = await opened();
    hub.frameSelected("Cart.html", [at(SOURCE, "button")], null);
    hub.edit((targets) => ({ kind: "style", targets, props: { background: "#0a0" } }));
    hub.edit((targets) => ({ kind: "style", targets, props: { background: "#0b0" } }));
    expect(hub.saveState()).toBe("saving");
    expect(host.published).toEqual([]);
    await new Promise((resolve) => setTimeout(resolve, 30));
    expect(host.published).toEqual([{ base: 1, text: editor.doc!.source }]);
    expect(editor.base).toBe(2);
    expect(hub.saveState()).toBe("saved");
  });

  it("sends what was changed during a save with the next one", async () => {
    const { hub, editor, host } = await opened();
    hub.frameSelected("Cart.html", [at(SOURCE, "button")], null);
    let open: () => void = () => undefined;
    host.gate = new Promise((resolve) => { open = resolve; });
    hub.edit((targets) => ({ kind: "style", targets, props: { background: "#0a0" } }));
    const saving = editor.flush();
    hub.edit((targets) => ({ kind: "style", targets, props: { color: "#fff" } }));
    host.gate = null;
    open();
    await saving;
    await editor.flush();
    expect(host.published.map((item) => item.base)).toEqual([1, 2]);
    expect(host.live).toContain("background: #0a0; color: #fff;");
    expect(editor.state).toBe("saved");
  });

  it("says so when a save does not reach the host, and saves on the next try", async () => {
    const { hub, editor, host, notices } = await opened();
    hub.frameSelected("Cart.html", [at(SOURCE, "button")], null);
    host.failNext = true;
    hub.edit((targets) => ({ kind: "style", targets, props: { background: "#0a0" } }));
    await editor.flush();
    expect(notices).toEqual(["failed"]);
    expect(hub.saveState()).toBe("error");
    await editor.flush();
    expect(host.live).toContain("background: #0a0;");
    expect(hub.saveState()).toBe("saved");
  });
});

describe("a save the host refuses", () => {
  it("is made again on the agent's text when its element is still there", async () => {
    const { hub, editor, host, notices, follow } = await opened();
    hub.frameSelected("Cart.html", [at(SOURCE, "button")], null);
    hub.edit((targets) => ({ kind: "style", targets, props: { background: "#0a0" } }));
    hub.apply("Cart.html", { kind: "text", target: at(SOURCE, "h1"), text: "Your cart" });
    // The agent rewrites the paragraph before the save leaves.
    host.agent((text) => text.replace("<p>Three items</p>", '<p style="margin: 0;">Four items</p>'));
    await editor.flush();
    expect(host.published.map((item) => item.base)).toEqual([1, 2]);
    expect(host.live).toBe(SOURCE.replace("<p>Three items</p>", '<p style="margin: 0;">Four items</p>').replace("background: #222;", "background: #0a0;").replace(">Cart<", ">Your cart<"));
    expect(editor.base).toBe(3);
    expect(notices).toEqual(["merged"]);
    expect(editor.state).toBe("saved");
    // The page showed the operator's changes over the old text, so it loads again.
    follow();
    expect(hub.srcFor("Cart.html", `door/Cart.html?h=sha-${host.version}`)).toContain("&r=");
    expect(hub.selection?.items).toEqual([{ tid: 3, path: "0/2", tag: "button" }]);
  });

  it("undoes the edits it made again, one a step, back to the agent's text and no further", async () => {
    const { hub, editor, host, follow } = await opened();
    hub.frameSelected("Cart.html", [at(SOURCE, "button")], null);
    // One edit the host has, then two it has not when the agent writes.
    hub.edit((targets) => ({ kind: "style", targets, props: { color: "#fff" } }));
    await editor.flush();
    const mine = host.live;
    hub.edit((targets) => ({ kind: "style", targets, props: { background: "#0a0" } }));
    hub.apply("Cart.html", { kind: "text", target: at(SOURCE, "h1"), text: "Your cart" });
    host.agent((text) => text.replace("Three items", "Four items"));
    const agents = host.live;
    await editor.flush();
    follow();
    const merged = agents.replace("background: #222;", "background: #0a0;").replace(">Cart<", ">Your cart<");
    expect(host.live).toBe(merged);
    expect(editor.canUndo).toBe(true);
    // Back through the two that were made again.
    hub.undo();
    expect(editor.doc!.source).toBe(agents.replace("background: #222;", "background: #0a0;"));
    hub.undo();
    expect(editor.doc!.source).toBe(agents);
    // The edit saved before the agent wrote is part of the agent's text now: there is no going
    // back past it, as the text before it has none of the agent's change.
    expect(editor.canUndo).toBe(false);
    expect(hub.undo()).toBe(false);
    await editor.flush();
    expect(host.live).toBe(agents);
    expect(agents).toContain("Four items");
    expect(agents).toBe(mine.replace("Three items", "Four items"));
    // And forward again, onto the agent's text.
    hub.redo();
    hub.redo();
    expect(editor.canRedo).toBe(false);
    await editor.flush();
    expect(host.live).toBe(merged);
    expect(editor.state).toBe("saved");
  });

  it("does not bring back an edit that was undone before the save was refused", async () => {
    const { hub, editor, host, notices } = await opened();
    hub.frameSelected("Cart.html", [at(SOURCE, "button")], null);
    hub.edit((targets) => ({ kind: "style", targets, props: { background: "#0a0" } }));
    hub.edit((targets) => ({ kind: "style", targets, props: { color: "#fff" } }));
    hub.undo();
    host.agent((text) => text.replace("Three items", "Four items"));
    const agents = host.live;
    await editor.flush();
    // The undone colour was never the host's and is not made on the agent's text; nothing was left out.
    expect(notices).toEqual(["merged"]);
    expect(host.live).toBe(agents.replace("background: #222;", "background: #0a0;"));
    expect(host.live).not.toContain("#fff");
    // Redone before a refusal, it is an edit like any other and is made again.
    hub.edit((targets) => ({ kind: "style", targets, props: { color: "#fff" } }));
    hub.undo();
    hub.redo();
    host.agent((text) => text.replace("Four items", "Five items"));
    await editor.flush();
    expect(host.live).toContain("Five items");
    expect(host.live).toContain("color: #fff;");
    expect(notices).toEqual(["merged", "merged"]);
  });

  it("undoes by the whole text an edit that was on its way to the host", async () => {
    const { hub, editor, host } = await opened();
    hub.frameSelected("Cart.html", [at(SOURCE, "button")], null);
    let open!: () => void;
    host.gate = new Promise((resolve) => { open = resolve; });
    hub.edit((targets) => ({ kind: "style", targets, props: { background: "#0a0" } }));
    const first = editor.flush();
    await settle();
    // The save is at the host's door; the edit it carries is undone meanwhile.
    hub.undo();
    host.gate = null;
    open();
    await first;
    await editor.flush();
    expect(host.published.map((item) => item.text)).toEqual([SOURCE.replace("#222", "#0a0"), SOURCE]);
    expect(host.live).toBe(SOURCE);
    expect(editor.state).toBe("saved");
  });

  it("leaves out a change whose element is gone, and overwrites nothing", async () => {
    const { hub, editor, host, notices, posts } = await opened();
    hub.frameSelected("Cart.html", [at(SOURCE, "button")], null);
    hub.edit((targets) => ({ kind: "style", targets, props: { background: "#0a0" } }));
    host.agent((text) => text.replace('<button style="background: #222;">Pay</button>', ""));
    const agents = host.live;
    await editor.flush();
    expect(notices).toEqual(["dropped", "foreign"]);
    expect(host.live).toBe(agents);
    expect(editor.doc!.source).toBe(agents);
    expect(editor.state).toBe("saved");
    expect(hub.saveState()).toBe("conflict");
    expect(hub.selection).toBeNull();
    expect(posts[posts.length - 1]).toEqual({ type: "select-set", items: [] });
  });

  it("does not make an address mean another element: the tag has to agree as well", async () => {
    const { hub, editor, host, notices } = await opened();
    hub.frameSelected("Cart.html", [at(SOURCE, "p")], null);
    hub.edit((targets) => ({ kind: "style", targets, props: { color: "#c00" } }));
    // The agent puts a picture where the paragraph was; the paragraph is now one further on.
    host.agent((text) => text.replace("<p>", '<img src="a.png"><p>'));
    await editor.flush();
    expect(notices[0]).toBe("dropped");
    expect(editor.doc!.source).toBe(host.live);
    expect(host.live).not.toContain("#c00");
  });

  it("does not write a whole text over the agent's", async () => {
    const { hub, editor, host, notices } = await opened();
    hub.apply("Cart.html", { kind: "replace", source: SOURCE.replace("Pay", "Pay now") });
    host.agent((text) => text.replace("Three", "Four"));
    const agents = host.live;
    await editor.flush();
    expect(notices).toEqual(["dropped"]);
    expect(host.live).toBe(agents);
    expect(editor.doc!.source).toBe(agents);
  });
});

describe("what is chosen", () => {
  it("is refused when the source has no such element where the page has it", async () => {
    const { hub, notices } = await opened();
    hub.frameSelected("Cart.html", [{ tid: 7, path: "0/5", tag: "div" }], null);
    expect(hub.selection).toBeNull();
    expect(notices).toEqual(["foreign"]);
  });

  it("follows an edit: the copy after a duplicate, the wrapper after a wrap", async () => {
    const { hub, posts } = await opened();
    hub.frameSelected("Cart.html", [at(SOURCE, "p")], null);
    hub.edit((targets) => ({ kind: "duplicate", targets }));
    expect(hub.selection?.items).toEqual([{ tid: 3, path: "0/2", tag: "p" }]);
    expect(posts.slice(-2)).toEqual([
      { type: "dom", op: "duplicate", items: [{ tid: 2, path: "0/1" }] },
      { type: "select-set", items: [{ tid: 3, path: "0/2", tag: "p" }] },
    ]);
    hub.edit((targets) => ({ kind: "wrap", targets, css: "display: flex; gap: 8px;" }));
    expect(hub.selection?.items).toEqual([{ tid: 3, path: "0/2", tag: "div" }]);
    expect(hub.chosen().map((element) => element.tag)).toEqual(["div"]);
  });

  it("is let go when the canvas returns to viewing", async () => {
    const { hub } = await opened();
    hub.setMode("select");
    hub.frameSelected("Cart.html", [at(SOURCE, "p")], null);
    hub.setMode("view");
    expect(hub.selection).toBeNull();
  });
});
