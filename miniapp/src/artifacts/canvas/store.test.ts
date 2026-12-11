import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ConflictError, type Notice, type Published, type Transport } from "../editor";
import { INDEX_FILE, readCanvas, writeCanvas, type Raw, type RawDoc } from "./doc";
import { applyOp, type CanvasOp } from "./ops";
import { CanvasEditor } from "./store";

const CART = "<!doctype html><title>Cart</title><p>Three items</p>";
const BLANK = "<!doctype html><title>Frame</title>";

const START: RawDoc = {
  v: 2,
  title: "Shop",
  boards: { "Cart.html": { x: 0, y: 0, w: 400, h: 300, title: "Cart" } },
  elements: { s: { type: "sticky", x: 10, y: 20, text: "hi" }, t: { type: "text", x: 0, y: 400, text: "words" } },
  order: ["Cart.html", "s", "t"],
};

const MOVE_S: CanvasOp = { kind: "update", id: "s", patch: { x: 300 } };
const MOVE_T: CanvasOp = { kind: "update", id: "t", patch: { y: 900 } };
const FRESH: Raw = { type: "sticky", x: 900, y: 0, text: "from the agent" };
const AGENT_CARD: CanvasOp = { kind: "add", id: "fresh", element: FRESH };

/** A host with one design: the files of each of its versions, the refusal of a save that names a
 *  version no longer live, and what was asked of it. */
class Host implements Transport {
  versions: Record<string, string>[] = [{}, { [INDEX_FILE]: writeCanvas(START), "Cart.html": CART }];
  sent: { base: number; files: Record<string, string | null> }[] = [];
  gate: Promise<void> | null = null;
  failNext = false;
  failRead = false;
  /** Something that happens on the host just before each save arrives. */
  before: (() => void) | null = null;

  get version(): number { return this.versions.length - 1; }
  get files(): Record<string, string> { return this.versions[this.version]; }
  get index(): string { return this.files[INDEX_FILE]; }
  get doc(): RawDoc { return readCanvas(this.index)!; }

  /** The agent writes the index. */
  agent(...ops: CanvasOp[]): void {
    let doc = this.doc;
    for (const op of ops) doc = applyOp(doc, op)!;
    this.versions.push({ ...this.files, [INDEX_FILE]: writeCanvas(doc) });
  }

  /** The agent makes an artboard: its page and its entry in the index, in one version. */
  agentBoard(path: string, html: string): void {
    const doc = applyOp(this.doc, { kind: "add-board", path, board: { x: 0, y: 900, w: 300, h: 200 }, html })!;
    this.versions.push({ ...this.files, [path]: html, [INDEX_FILE]: writeCanvas(doc) });
  }

  read = async (path: string, version: number): Promise<string> => {
    if (this.failRead) throw new Error("offline");
    return this.versions[version][path];
  };

  publish = async (base: number, asked: Record<string, string | null>): Promise<Published> => {
    if (this.gate) await this.gate;
    if (this.failNext) {
      this.failNext = false;
      throw new Error("offline");
    }
    this.before?.();
    this.sent.push({ base, files: asked });
    if (base !== this.version) throw new ConflictError(this.version, [INDEX_FILE]);
    const next = { ...this.files };
    for (const [path, text] of Object.entries(asked)) {
      if (text === null) delete next[path];
      else next[path] = text;
    }
    this.versions.push(next);
    return { version: this.version, files: [] };
  };
}

function setup(delay: number | null = 5) {
  const host = new Host();
  const notices: Notice[] = [];
  const published: Published[] = [];
  const counts = { changed: 0, edited: 0 };
  const editor = new CanvasEditor({
    transport: host,
    delay: delay ?? undefined,
    changed: () => { counts.changed += 1; },
    published: (answer) => { published.push(answer); },
    notice: (notice) => { notices.push(notice); },
    edited: () => { counts.edited += 1; },
  });
  editor.sync(host.index, host.version);
  return { host, editor, notices, published, counts };
}

function element(doc: RawDoc, id: string): Raw | undefined {
  return (doc.elements as Record<string, Raw>)[id];
}

/** A save held on its way until the test lets it through. */
function held(host: Host): () => void {
  let release = () => {};
  host.gate = new Promise((resolve) => { release = resolve; });
  return () => {
    host.gate = null;
    release();
  };
}

// The save waits on a timer; with the clock in the test's hands no case waits for real, and a save
// a case leaves scheduled does not fire into the next one.
beforeEach(() => { vi.useFakeTimers(); });
afterEach(() => { vi.useRealTimers(); });

describe("saving", () => {
  it("starts from the host's index, with nothing to save", () => {
    const { editor, host } = setup();
    expect(editor.doc).toEqual(START);
    expect(editor.view.order).toEqual(["Cart.html", "s", "t"]);
    expect([editor.base, editor.state, editor.busy]).toEqual([host.version, "saved", false]);
  });

  it("publishes the index a moment after the last edit, naming the version it was read at", async () => {
    const { editor, host, published } = setup();
    expect(editor.apply([MOVE_S])).toBe(true);
    expect(editor.state).toBe("dirty");
    await vi.advanceTimersByTimeAsync(4);
    // A second edit inside the wait starts the wait again: one save carries both.
    editor.apply([MOVE_T]);
    await vi.advanceTimersByTimeAsync(4);
    expect(host.sent).toHaveLength(0);
    await vi.advanceTimersByTimeAsync(1);
    await editor.flush();
    expect(host.sent).toHaveLength(1);
    expect(host.sent[0].base).toBe(1);
    expect(Object.keys(host.sent[0].files)).toEqual([INDEX_FILE]);
    expect(readCanvas(host.sent[0].files[INDEX_FILE]!)).toEqual(editor.doc);
    expect(element(host.doc, "s")!.x).toBe(300);
    expect(element(host.doc, "t")!.y).toBe(900);
    expect([editor.base, editor.state, editor.busy]).toEqual([2, "saved", false]);
    expect(published.map((answer) => answer.version)).toEqual([2]);
  });

  it("waits 600 ms when it is given no delay of its own", async () => {
    const { editor, host } = setup(null);
    editor.apply([MOVE_S]);
    await vi.advanceTimersByTimeAsync(599);
    expect(host.sent).toHaveLength(0);
    await vi.advanceTimersByTimeAsync(1);
    expect(host.sent).toHaveLength(1);
  });

  it("does not count an edit with nothing to act on, and saves nothing for it", () => {
    const { editor } = setup();
    expect(editor.apply([{ kind: "remove", id: "gone" }])).toBe(false);
    expect([editor.state, editor.canUndo, editor.busy]).toEqual(["saved", false, false]);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("sends what was done while a save was on its way with the next one", async () => {
    const { editor, host } = setup();
    const release = held(host);
    editor.apply([MOVE_S]);
    const saving = editor.flush();
    editor.apply([MOVE_T]);
    // On screen: the host's index with both the edit on its way and the one made since.
    expect(element(editor.doc, "s")!.x).toBe(300);
    expect(element(editor.doc, "t")!.y).toBe(900);
    release();
    await saving;
    expect(host.sent).toHaveLength(1);
    expect(element(host.doc, "t")!.y).toBe(400);
    expect(editor.state).toBe("dirty");
    await editor.flush();
    expect(host.sent.map((save) => save.base)).toEqual([1, 2]);
    expect(element(host.doc, "t")!.y).toBe(900);
    expect(editor.state).toBe("saved");
  });

  it("keeps the edits of a save that did not reach the host, and sends them at the next try", async () => {
    const { editor, host, notices } = setup();
    host.failNext = true;
    editor.apply([MOVE_S]);
    await editor.flush();
    expect([editor.state, editor.busy]).toEqual(["error", true]);
    expect(notices).toEqual(["failed"]);
    expect(element(editor.doc, "s")!.x).toBe(300);
    await editor.flush();
    expect(element(host.doc, "s")!.x).toBe(300);
    expect(editor.state).toBe("saved");
  });
});

describe("a save the host refuses", () => {
  it("reads the live index and makes the operator's edit again on it: both changes survive", async () => {
    const { editor, host, notices } = setup();
    host.agent(AGENT_CARD);
    editor.apply([MOVE_S]);
    await editor.flush();
    expect(host.sent.map((save) => save.base)).toEqual([1, 2]);
    expect(notices).toEqual(["merged"]);
    expect(element(host.doc, "fresh")).toEqual(FRESH);
    expect(element(host.doc, "s")!.x).toBe(300);
    expect(editor.doc).toEqual(host.doc);
    expect([editor.base, editor.state, editor.conflicted]).toEqual([3, "saved", true]);
  });

  it("merges inside one element: the agent's new words and the operator's drag of the same sticky", async () => {
    const { editor, host } = setup();
    host.agent({ kind: "update", id: "s", patch: { text: "rewritten" } });
    editor.apply([MOVE_S]);
    await editor.flush();
    expect(element(host.doc, "s")).toEqual({ type: "sticky", x: 300, y: 20, text: "rewritten" });
  });

  it("drops an edit of an element the other side removed, says so, and saves the rest", async () => {
    const { editor, host, notices } = setup();
    host.agent({ kind: "remove", id: "s" });
    editor.apply([MOVE_S]);
    editor.apply([MOVE_T]);
    await editor.flush();
    expect(notices).toEqual(["dropped"]);
    expect(element(host.doc, "s")).toBeUndefined();
    expect(element(host.doc, "t")!.y).toBe(900);
    expect(editor.doc).toEqual(host.doc);
    expect(editor.state).toBe("saved");
  });

  it("has nothing left to save when every edit was of what the other side removed", async () => {
    const { editor, host, notices } = setup();
    host.agent({ kind: "remove", id: "s" });
    editor.apply([MOVE_S]);
    await editor.flush();
    expect(host.sent).toHaveLength(1);
    expect(notices).toEqual(["dropped"]);
    expect(editor.doc).toEqual(host.doc);
    expect([editor.base, editor.state, editor.busy]).toEqual([2, "saved", false]);
  });

  it("forgets the conflict once a later save goes through at the first try", async () => {
    const { editor, host } = setup();
    host.agent(AGENT_CARD);
    editor.apply([MOVE_S]);
    await editor.flush();
    expect(editor.conflicted).toBe(true);
    editor.apply([MOVE_T]);
    await editor.flush();
    expect(editor.conflicted).toBe(false);
  });

  it("fails without losing the edit when the live index cannot be read", async () => {
    const { editor, host, notices } = setup();
    host.agent(AGENT_CARD);
    host.failRead = true;
    editor.apply([MOVE_S]);
    await editor.flush();
    expect(editor.state).toBe("error");
    expect(notices).toEqual(["failed"]);
    host.failRead = false;
    await editor.flush();
    expect(notices).toEqual(["failed", "merged"]);
    expect(element(host.doc, "s")!.x).toBe(300);
    expect(element(host.doc, "fresh")).toBeDefined();
  });

  it("gives up after four refusals in a row, and still has the edit for the next try", async () => {
    const { editor, host, notices } = setup();
    let n = 0;
    host.before = () => { host.agent({ kind: "add", id: `card${n += 1}`, element: { type: "sticky" } }); };
    editor.apply([MOVE_S]);
    await editor.flush();
    expect(host.sent).toHaveLength(4);
    expect(notices[notices.length - 1]).toBe("failed");
    expect([editor.state, editor.busy]).toEqual(["error", true]);
    host.before = null;
    await editor.flush();
    expect(element(host.doc, "s")!.x).toBe(300);
    expect(element(host.doc, "card4")).toBeDefined();
    expect(editor.state).toBe("saved");
  });
});

describe("sync", () => {
  it("takes a newer index under the edits still waiting, which are then saved on top of it", async () => {
    const { editor, host, notices } = setup();
    editor.apply([MOVE_S]);
    host.agent(AGENT_CARD);
    editor.sync(host.index, host.version);
    expect(element(editor.doc, "s")!.x).toBe(300);
    expect(element(editor.doc, "fresh")).toBeDefined();
    expect(editor.view.order).toEqual(["Cart.html", "s", "t", "fresh"]);
    expect(editor.busy).toBe(true);
    await editor.flush();
    // The save named the version just read, so the host had nothing to refuse.
    expect(host.sent.map((save) => save.base)).toEqual([2]);
    expect(notices).toEqual([]);
    expect(element(host.doc, "s")!.x).toBe(300);
    expect(element(host.doc, "fresh")).toBeDefined();
  });

  it("takes its own save coming back as a newer version number and nothing else", async () => {
    const { editor, host, counts } = setup();
    editor.apply([MOVE_S]);
    await editor.flush();
    const drawn = counts.changed;
    const revision = editor.revision;
    editor.sync(host.index, 7);
    expect(editor.base).toBe(7);
    expect([counts.changed, editor.revision]).toEqual([drawn, revision]);
  });

  it("ignores a version older than the one it has, and a text that is not an index", () => {
    const { editor } = setup();
    editor.sync(writeCanvas({ v: 2, title: "Older" }), 0);
    editor.sync("not an index", 2);
    expect(editor.doc).toEqual(START);
  });

  it("does not write the page of a new artboard whose file name the agent's artboard took meanwhile", async () => {
    const { editor, host } = setup();
    editor.apply([{ kind: "add-board", path: "Frame-1.html", board: { x: 500, y: 0, w: 300, h: 200 }, html: BLANK }]);
    host.agentBoard("Frame-1.html", CART);
    editor.sync(host.index, host.version);
    await editor.flush();
    expect(host.files["Frame-1.html"]).toBe(CART);
    for (const save of host.sent) expect("Frame-1.html" in save.files).toBe(false);
  });

  it("does not take a newer version's number while a save is on its way: were that save lost, the next would overwrite the newer index", async () => {
    const { editor, host, notices } = setup();
    const release = held(host);
    editor.apply([MOVE_S]);
    const saving = editor.flush();
    host.agent(AGENT_CARD);
    editor.sync(host.index, host.version);
    host.failNext = true;
    release();
    await saving;
    expect(editor.state).toBe("error");
    await editor.flush();
    expect(notices).toEqual(["failed", "merged"]);
    expect(element(host.doc, "fresh")).toBeDefined();
    expect(element(host.doc, "s")!.x).toBe(300);
  });
});

describe("undo and redo", () => {
  it("walk element edits back and forward, one edit a step", async () => {
    const { editor, host, counts } = setup();
    editor.apply([{ kind: "add", id: "n", element: { type: "sticky", x: 1, y: 1 } }]);
    editor.apply([{ kind: "update", id: "n", patch: { x: 50 } }]);
    expect([editor.canUndo, editor.canRedo]).toEqual([true, false]);

    expect(editor.undo()).toBe(true);
    expect(element(editor.doc, "n")!.x).toBe(1);
    expect(editor.undo()).toBe(true);
    expect(element(editor.doc, "n")).toBeUndefined();
    expect(editor.doc).toEqual(START);
    expect([editor.canUndo, editor.canRedo]).toEqual([false, true]);
    expect(editor.undo()).toBe(false);

    expect(editor.redo()).toBe(true);
    expect(element(editor.doc, "n")).toEqual({ type: "sticky", x: 1, y: 1 });
    expect(editor.redo()).toBe(true);
    expect(element(editor.doc, "n")!.x).toBe(50);
    expect(editor.redo()).toBe(false);
    expect(editor.view.order).toEqual(["Cart.html", "s", "t", "n"]);
    // Undo and redo are edits of the operator's like any other, and are saved like any other.
    expect(counts.edited).toBe(6);
    await editor.flush();
    expect(host.doc).toEqual(editor.doc);
  });

  it("take a batch back at once, a removed element to its place in the order", () => {
    const { editor } = setup();
    editor.apply([MOVE_T, { kind: "remove", id: "s" }]);
    expect(editor.view.order).toEqual(["Cart.html", "t"]);
    editor.undo();
    expect(editor.doc).toEqual(START);
    expect(editor.view.order).toEqual(["Cart.html", "s", "t"]);
  });

  it("lose what was undone once a new edit is made", () => {
    const { editor } = setup();
    editor.apply([MOVE_S]);
    editor.undo();
    editor.apply([MOVE_T]);
    expect(editor.canRedo).toBe(false);
    expect(element(editor.doc, "s")!.x).toBe(10);
  });

  it("leave out of the history an edit that asks to be", () => {
    const { editor } = setup();
    expect(editor.apply([MOVE_S], { history: false })).toBe(true);
    expect(editor.canUndo).toBe(false);
    expect(editor.busy).toBe(true);
  });

  it("publish the page again when a removed artboard is brought back", async () => {
    const { editor, host } = setup();
    const board = (START.boards as Record<string, Raw>)["Cart.html"];
    // The index does not hold the page's text: whoever removes the artboard hands it in.
    editor.apply([{ kind: "remove-board", path: "Cart.html" }], { undo: [{ kind: "add-board", path: "Cart.html", board, html: CART, index: 0 }] });
    await editor.flush();
    expect(host.sent[0].files["Cart.html"]).toBeNull();
    expect("Cart.html" in host.files).toBe(false);

    expect(editor.undo()).toBe(true);
    await editor.flush();
    expect(host.sent[1].files["Cart.html"]).toBe(CART);
    expect(host.files["Cart.html"]).toBe(CART);
    expect(host.doc).toEqual(START);

    expect(editor.redo()).toBe(true);
    await editor.flush();
    expect("Cart.html" in host.files).toBe(false);
    // Taken back a second time, the page still comes with it.
    expect(editor.undo()).toBe(true);
    await editor.flush();
    expect(host.files["Cart.html"]).toBe(CART);
    expect(editor.view.order).toEqual(["Cart.html", "s", "t"]);
  });

  it("keep the page of an artboard removed and brought back before any save", async () => {
    const { editor, host } = setup();
    const board = (START.boards as Record<string, Raw>)["Cart.html"];
    editor.apply([{ kind: "remove-board", path: "Cart.html" }], { undo: [{ kind: "add-board", path: "Cart.html", board, html: CART, index: 0 }] });
    editor.undo();
    await editor.flush();
    expect(host.files["Cart.html"]).toBe(CART);
    expect(host.doc).toEqual(START);
  });

  it("write a new artboard's page with the index, remove it on undo, and write it again on redo", async () => {
    const { editor, host } = setup();
    editor.apply([{ kind: "add-board", path: "Frame-1.html", board: { x: 500, y: 0, w: 300, h: 200 }, html: BLANK }]);
    await editor.flush();
    expect(Object.keys(host.sent[0].files).sort()).toEqual(["Frame-1.html", INDEX_FILE]);
    expect(host.files["Frame-1.html"]).toBe(BLANK);

    editor.undo();
    await editor.flush();
    expect("Frame-1.html" in host.files).toBe(false);
    expect(host.doc).toEqual(START);

    editor.redo();
    await editor.flush();
    expect(host.files["Frame-1.html"]).toBe(BLANK);
    expect(editor.view.boards.map((item) => item.path)).toEqual(["Cart.html", "Frame-1.html"]);
  });
});
