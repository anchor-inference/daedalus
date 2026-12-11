// The editor's state for a design, apart from any drawing of it: for each artboard being edited, its
// source as it stands with the operator's changes, what the host has, the snapshots Undo walks, and
// the save that carries the text to the host a moment after the last change. Around the artboards,
// which mode the canvas is in, which elements are chosen, and what each artboard's frame has to be
// told so that the page it shows matches the source without loading again.
//
// A save names the version the text was read at. The host refuses it when the agent wrote the same
// artboard meanwhile; the editor then reads the agent's text, makes the operator's unsaved changes
// again on it wherever their elements are still there, and saves that. A change whose element is
// gone is left out and the operator is told, calmly: nothing of the agent's is ever overwritten.
//
// No React and no fetch in here: the canvas hands in how to read, publish and post to a frame, and
// the tests hand in fakes.

import { addressOf, applyOp, parseSource, resolve, type Address, type Applied, type ElementNode, type FrameStep, type Op, type Refusal, type SourceDoc } from "./source";
import type { VersionFile } from "./model";

export type SaveState = "loading" | "saved" | "dirty" | "saving" | "error";

/** The host refused a save: the file changed since the version the save named. */
export class ConflictError extends Error {
  constructor(public liveVersion: number, public files: string[]) {
    super("conflict");
  }
}

export type Published = { version: number; files: VersionFile[] };

export type Transport = {
  read: (path: string, version: number) => Promise<string>;
  /** `null` for a path takes that file out of the artifact. */
  publish: (base: number, files: Record<string, string | null>) => Promise<Published>;
};

/** What the operator is told. `merged`: the agent changed the artboard and the operator's changes
 *  were made again on its text. `dropped`: some of them no longer had their element. `failed`: a save
 *  did not reach the host. `foreign`: the element chosen is not in the source (the page's script made
 *  it). `load`: the artboard's source could not be read. The rest are an edit's refusals. */
export type Notice = "merged" | "dropped" | "failed" | "foreign" | "load" | Refusal;

type BoardEnv = {
  transport: Transport;
  delay: number;
  changed: () => void;
  frame: (steps: FrameStep[] | "reload") => void;
  /** A save landed. `settled`: it carried the text as it stands now, nothing was typed meanwhile. */
  published: (answer: Published, settled: boolean) => void;
  notice: (notice: Notice) => void;
};

const HISTORY_MAX = 100;

type Step = { source: string; op: Op };

/** One artboard's source under edit. */
export class BoardEditor {
  doc: SourceDoc | null = null;
  state: SaveState = "loading";
  /** The version the host's text was read at, or written as. */
  base = 0;
  /** The text the host has, and its digest as the host names it (null until the host said). */
  saved = "";
  sha: string | null = null;
  /** Whether the last save met the agent's change: shown until the next one lands cleanly. */
  conflicted = false;
  /** Undo's steps: the text before an edit, and the edit that was made on it. Redo's: the text an
   *  edit led to, and that edit. The edit is kept beside the text so that undoing one the host never
   *  had takes it out of `unsaved` rather than adding a whole text to it, and redoing puts it back:
   *  after a refusal only an edit can be made again on the agent's text, a whole text cannot. */
  private past: Step[] = [];
  private future: Step[] = [];
  /** The edits made since `saved`, in order: what is made again on the agent's text after a refusal. */
  private unsaved: Op[] = [];
  /** The edits a save now on its way carries: they are the host's the moment it answers. */
  private flying: readonly Op[] = [];
  private timer: ReturnType<typeof setTimeout> | null = null;
  private running: Promise<void> | null = null;
  private loading = 0;

  constructor(readonly path: string, private env: BoardEnv) {}

  get canUndo(): boolean { return this.past.length > 0; }
  get canRedo(): boolean { return this.future.length > 0; }
  get busy(): boolean { return this.state === "dirty" || this.state === "saving" || this.state === "error"; }

  /** Read the artboard as the host has it at `version`. Whatever was being edited is let go. */
  async load(version: number, sha: string | null): Promise<void> {
    const ticket = ++this.loading;
    this.cancel();
    this.state = "loading";
    this.env.changed();
    try {
      const text = await this.env.transport.read(this.path, version);
      if (ticket !== this.loading) return;
      this.doc = parseSource(text);
      this.saved = text;
      this.sha = sha;
      this.base = version;
      this.past = [];
      this.future = [];
      this.unsaved = [];
      this.conflicted = false;
      this.state = "saved";
    } catch {
      if (ticket !== this.loading) return;
      this.state = this.doc ? "saved" : "error";
      this.env.notice("load");
    }
    this.env.changed();
  }

  apply(op: Op): Applied {
    if (!this.doc) return { ok: false, reason: "stale" };
    const result = applyOp(this.doc, op);
    if (!result.ok || !result.changed) return result;
    this.past.push({ source: this.doc.source, op });
    if (this.past.length > HISTORY_MAX) this.past.shift();
    this.future = [];
    this.unsaved.push(op);
    this.commit(result);
    return result;
  }

  undo(): Applied | null {
    if (!this.doc || !this.past.length) return null;
    const step = this.past.pop()!;
    const back: Op = { kind: "replace", source: step.source };
    const result = applyOp(this.doc, back);
    if (!result.ok) return result;
    this.future.push({ source: this.doc.source, op: step.op });
    // An edit the host never had is simply not made. One it has, or is being sent, is undone by
    // writing the text before it.
    const last = this.unsaved.length - 1;
    if (last >= 0 && this.unsaved[last] === step.op && !this.flying.includes(step.op)) this.unsaved.pop();
    else this.unsaved.push(back);
    if (result.changed) this.commit(result);
    return result;
  }

  redo(): Applied | null {
    if (!this.doc || !this.future.length) return null;
    const step = this.future.pop()!;
    const result = applyOp(this.doc, { kind: "replace", source: step.source });
    if (!result.ok) return result;
    this.past.push({ source: this.doc.source, op: step.op });
    // The text is the one the edit was first made on, so the edit itself says the same as the
    // whole text does, and can be made again elsewhere.
    this.unsaved.push(step.op);
    if (result.changed) this.commit(result);
    return result;
  }

  private commit(result: Extract<Applied, { ok: true }>): void {
    this.doc = result.doc;
    this.state = "dirty";
    this.env.frame(result.frame);
    // A page that has to load again waits for the save, so the save goes at once.
    this.schedule(result.frame === "reload" ? 0 : this.env.delay);
    this.env.changed();
  }

  private cancel(): void {
    if (this.timer !== null) clearTimeout(this.timer);
    this.timer = null;
  }

  private schedule(delay: number): void {
    this.cancel();
    this.timer = setTimeout(() => { this.timer = null; void this.flush(); }, delay);
  }

  /** Save now what is unsaved; resolves when the host has it, or has refused it for good. */
  flush(): Promise<void> {
    this.cancel();
    if (this.running) return this.running.then(() => (this.doc && this.doc.source !== this.saved ? this.flush() : undefined));
    this.running = this.save().finally(() => { this.running = null; });
    return this.running;
  }

  private async save(): Promise<void> {
    for (let attempt = 0; attempt < 4; attempt += 1) {
      if (!this.doc) return;
      const text = this.doc.source;
      if (text === this.saved) {
        this.unsaved = [];
        this.state = "saved";
        this.env.changed();
        return;
      }
      const sent = [...this.unsaved];
      this.flying = sent;
      this.state = "saving";
      this.env.changed();
      try {
        const answer = await this.env.transport.publish(this.base, { [this.path]: text });
        this.flying = [];
        this.base = answer.version;
        this.saved = text;
        this.sha = answer.files.find((file) => file.path === this.path)?.sha256 ?? this.sha;
        this.unsaved = this.unsaved.filter((op) => !sent.includes(op));
        if (attempt === 0) this.conflicted = false;
        this.env.published(answer, this.doc.source === text);
        // What was typed while the save was on its way goes with the next one.
        if (this.doc.source !== this.saved) {
          this.state = "dirty";
          this.schedule(this.env.delay);
        } else this.state = "saved";
        this.env.changed();
        return;
      } catch (error) {
        this.flying = [];
        if (!(error instanceof ConflictError)) {
          this.state = "error";
          this.env.notice("failed");
          this.env.changed();
          return;
        }
        if (!(await this.merge(error.liveVersion))) return;
      }
    }
    this.state = "error";
    this.env.notice("failed");
    this.env.changed();
  }

  /** The agent's text read, and the unsaved edits made again on it. False when reading it failed. */
  private async merge(liveVersion: number): Promise<boolean> {
    let live: string;
    try {
      live = await this.env.transport.read(this.path, liveVersion);
    } catch {
      this.state = "error";
      this.env.notice("failed");
      this.env.changed();
      return false;
    }
    let doc = parseSource(live);
    const kept: Op[] = [];
    const past: Step[] = [];
    let dropped = 0;
    for (const op of this.unsaved) {
      // A whole text (the Code tab's, an Undo's) was written against the old one: it has no element
      // to find again, and writing it would undo the agent's change.
      const result: Applied = op.kind === "replace" ? { ok: false, reason: "stale" } : applyOp(doc, op);
      if (!result.ok) dropped += 1;
      else if (result.changed) {
        past.push({ source: doc.source, op });
        doc = result.doc;
        kept.push(op);
      }
    }
    this.doc = doc;
    this.saved = live;
    this.sha = null;
    this.base = liveVersion;
    this.unsaved = kept;
    // Undo walks the edits that were made again, back to the agent's text and no further: the
    // texts it held before were written against the old one, and going back to one of them would
    // take the agent's change out with the operator's.
    this.past = past;
    this.future = [];
    this.conflicted = true;
    this.state = kept.length ? "dirty" : "saved";
    // The page shows the operator's changes over the old text; only loading it again shows what is so.
    this.env.frame("reload");
    this.env.notice(dropped ? "dropped" : "merged");
    this.env.changed();
    return true;
  }
}

// -- the hub ---------------------------------------------------------------------------------------

/** `comment`: a press pins a comment where it lands instead of choosing what to edit. */
export type CanvasMode = "view" | "select" | "comment";

/** An element as its page describes it: where it is and the resolved value of what the panel edits. */
export type LiveElement = {
  tid: number;
  path: string;
  tag: string;
  rect: { x: number; y: number; w: number; h: number };
  computed: Record<string, string>;
  parent: { display: string; flexDirection: string; alignItems: string } | null;
  text: string;
  editable: boolean;
};

export type Selection = {
  board: string;
  /** Every chosen element; the last is the one the panel shows. */
  items: Address[];
  /** The page's own description of that one, null until it arrives. */
  live: LiveElement | null;
};

type BoardState = {
  editor: BoardEditor;
  /** The address the frame is at; the address the canvas would compute for the content it shows
   *  (while the canvas computes that one, the frame stays where it is); and the address the canvas
   *  computed last, so a render that brings nothing new from the host moves nothing. */
  shown: string | null;
  pinFor: string | null;
  seen: string | null;
  /** The frame has to go to the host's text at the next render, whatever address that is. */
  force: boolean;
  bump: number;
  /** `wanted`: the page does not match the source and has to load again, once what is unsaved is
   *  saved. `going`: it has been sent to load. Until it says it is ready, what it says is not read. */
  reload: "none" | "wanted" | "going";
};

export type HubEnv = {
  transport: Transport;
  /** Post one bridge message to the artboard's live frame; nothing happens when it has none. */
  post: (path: string, message: Record<string, unknown>) => void;
  /** The frame address the canvas computes for an artboard out of a version's files. */
  srcOf: (path: string, files: readonly VersionFile[]) => string;
  /** One of the editor's saves landed: the view should take the new version in. */
  published: () => void;
  notify: (notice: Notice) => void;
  /** An edit of the operator's changed a source (undo and redo among them). */
  edited?: () => void;
  delay?: number;
};

export class EditorHub {
  mode: CanvasMode = "view";
  /** The artboard the panel is about. */
  active: string | null = null;
  selection: Selection | null = null;
  private boards = new Map<string, BoardState>();
  private listeners = new Set<() => void>();
  private files: readonly VersionFile[] = [];
  private version = 0;
  revision = 0;

  constructor(private env: HubEnv) {}

  /** The canvas hands in its latest closures on every render; the hub keeps none of the old ones. */
  setEnv(env: HubEnv): void {
    this.env = env;
  }

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  snapshot = (): number => this.revision;

  private changed = (): void => {
    this.revision += 1;
    for (const listener of this.listeners) listener();
  };

  editor(path: string | null): BoardEditor | null {
    return path ? this.boards.get(path)?.editor ?? null : null;
  }

  /** The artboard's source, read the first time it is asked for. */
  open(path: string): BoardEditor {
    const found = this.boards.get(path);
    if (found) return found.editor;
    const state: BoardState = { editor: null as unknown as BoardEditor, shown: null, pinFor: null, seen: null, force: false, bump: 0, reload: "none" };
    state.editor = new BoardEditor(path, {
      transport: { read: (file, version) => this.env.transport.read(file, version), publish: (base, files) => this.env.transport.publish(base, files) },
      delay: this.env.delay ?? 600,
      changed: () => {
        if (state.editor.state === "saved" && state.editor.doc) this.revalidate(path);
        // Nothing left to save (the edits cancelled out, or none could be made again): there is no
        // save to wait for, and the frame loads the host's text now.
        if (state.reload === "wanted" && !state.editor.busy) {
          state.reload = "going";
          state.force = true;
        }
        this.changed();
      },
      frame: (steps) => this.toFrame(path, steps),
      published: (answer, settled) => this.onPublished(path, answer, settled),
      notice: (notice) => this.env.notify(notice),
    });
    this.boards.set(path, state);
    void state.editor.load(this.version, this.shaOf(path));
    return state.editor;
  }

  /** Whether the artboard's page is behind its source and waiting to load again. */
  stale(path: string): boolean {
    return (this.boards.get(path)?.reload ?? "none") !== "none";
  }

  private shaOf(path: string): string | null {
    return this.files.find((file) => file.path === path)?.sha256 ?? null;
  }

  /** The live version as the view has it now. An artboard the agent rewrote is read again when the
   *  operator has nothing unsaved in it; when they have, their next save meets the refusal and merges. */
  sync(files: readonly VersionFile[], version: number): void {
    this.files = files;
    this.version = version;
    for (const [path, state] of this.boards) {
      const sha = this.shaOf(path);
      if (sha === null) {
        this.boards.delete(path);
        if (this.active === path) this.active = null;
        if (this.selection?.board === path) this.selection = null;
        this.changed();
      } else if (state.editor.sha !== null && sha !== state.editor.sha && !state.editor.busy && state.editor.state !== "loading") {
        void state.editor.load(version, sha);
      } else if (state.editor.sha === null && state.editor.state === "saved") state.editor.sha = sha;
    }
  }

  /** The address the artboard's frame should be at, given the one the canvas computes. */
  srcFor(path: string, computed: string): string {
    const state = this.boards.get(path);
    if (!state) return computed;
    const fresh = computed !== state.seen;
    state.seen = computed;
    // The frame stays where it is while the operator has unsaved edits in it, while the canvas
    // computes the address of the very content it shows (the editor's own save), and while the
    // canvas has nothing new from the host. Only another writer's version moves it on.
    if (state.shown !== null && !state.force && (state.editor.busy || state.pinFor === computed || !fresh)) return state.shown;
    state.force = false;
    state.pinFor = computed;
    state.shown = state.bump ? `${computed}${computed.includes("?") ? "&" : "?"}r=${state.bump}` : computed;
    return state.shown;
  }

  private toFrame(path: string, steps: FrameStep[] | "reload"): void {
    const state = this.boards.get(path);
    if (!state) return;
    if (steps === "reload") {
      state.reload = "wanted";
      state.bump += 1;
      return;
    }
    if (state.reload !== "none") return;
    for (const step of steps) this.env.post(path, step);
  }

  private onPublished(path: string, answer: Published, settled: boolean): void {
    const state = this.boards.get(path);
    if (state) {
      const next = this.env.srcOf(path, answer.files);
      state.pinFor = next;
      // A page that has to load again loads the text as it stands: while more was changed during
      // this save, it waits for the save that carries that too. Loaded now, it would show the text
      // of one undo ago and stay there, as the next save would find no reload left to make.
      if (state.reload === "wanted" && settled) {
        state.reload = "going";
        state.shown = `${next}${next.includes("?") ? "&" : "?"}r=${state.bump}`;
      }
    }
    this.env.published();
  }

  setMode(mode: CanvasMode): void {
    if (mode === this.mode) return;
    this.mode = mode;
    if (mode !== "select") this.selection = null;
    this.changed();
  }

  activate(path: string | null): void {
    if (path === this.active) return;
    this.active = path;
    if (path) this.open(path);
    if (this.selection && this.selection.board !== path) {
      this.env.post(this.selection.board, { type: "select-set", items: [] });
      this.selection = null;
    }
    this.changed();
  }

  /** A frame loaded: it shows the host's text, and is told what is chosen in it. */
  frameReady(path: string): void {
    const state = this.boards.get(path);
    if (state && state.reload === "going") state.reload = "none";
    if (this.selection?.board === path) this.env.post(path, { type: "select-set", items: this.selection.items });
  }

  /** The page says which elements the pointer chose (none at all: `items` empty). */
  frameSelected(path: string, items: Address[], live: LiveElement | null): void {
    const state = this.boards.get(path);
    if (state && state.reload !== "none") return;
    if (this.selection && this.selection.board !== path) this.env.post(this.selection.board, { type: "select-set", items: [] });
    this.active = path;
    const editor = this.open(path);
    this.selection = items.length ? { board: path, items, live } : null;
    if (editor.doc) this.revalidate(path);
    this.changed();
  }

  /** A chosen element the source does not have where the page has it is one the page's own script
   *  made or moved: nothing the editor writes would reach it. */
  private revalidate(path: string): void {
    const doc = this.boards.get(path)?.editor.doc;
    if (!doc || this.selection?.board !== path) return;
    const kept = this.selection.items.filter((item) => resolve(doc, item));
    if (kept.length === this.selection.items.length) return;
    this.env.notify("foreign");
    this.selection = kept.length ? { ...this.selection, items: kept, live: null } : null;
    this.env.post(path, { type: "select-set", items: kept });
  }

  /** The source's elements for what is chosen, the panel's one last. */
  chosen(): ElementNode[] {
    const doc = this.editor(this.selection?.board ?? null)?.doc;
    if (!doc || !this.selection) return [];
    return this.selection.items.flatMap((item) => { const found = resolve(doc, item); return found ? [found] : []; });
  }

  /** Choose elements from the app's side (the layers list). */
  select(path: string, items: Address[], reveal = false): void {
    if (this.selection && this.selection.board !== path) this.env.post(this.selection.board, { type: "select-set", items: [] });
    this.active = path;
    this.open(path);
    this.selection = items.length ? { board: path, items, live: this.selection?.board === path && sameItems(this.selection.items, items) ? this.selection.live : null } : null;
    this.env.post(path, { type: "select-set", items, reveal });
    this.changed();
  }

  hover(path: string, item: Address | null): void {
    this.env.post(path, item ? { type: "hover", tid: item.tid, path: item.path } : { type: "hover", tid: null });
  }

  /** A value being dragged: shown on the page, written nowhere yet. */
  preview(props: Record<string, string | null>): void {
    if (!this.selection || this.stale(this.selection.board)) return;
    for (const item of this.selection.items) this.env.post(this.selection.board, { type: "preview-style", tid: item.tid, path: item.path, style: props });
  }

  /** One edit to an artboard's source. The page is told, the save is set going, and what is chosen
   *  follows the edit (the copy after a duplicate, the parent after a removal). */
  apply(path: string, op: Op): boolean {
    const editor = this.editor(path);
    if (!editor) return false;
    const result = editor.apply(op);
    return this.after(path, result);
  }

  /** Say why an edit was not made, for one the panel itself had to refuse before it was an
   *  operation (a wrap in a link that HTML would read as another tree). */
  refuse(reason: Refusal): void {
    this.env.notify(reason);
  }

  /** The same, for an edit of what is chosen. */
  edit(make: (targets: Address[]) => Op | null): boolean {
    if (!this.selection) return false;
    const op = make(this.selection.items);
    return op ? this.apply(this.selection.board, op) : false;
  }

  private after(path: string, result: Applied | null): boolean {
    if (!result) return false;
    if (!result.ok) {
      this.env.notify(result.reason);
      return false;
    }
    const doc = this.editor(path)?.doc;
    if (doc && this.selection?.board === path) {
      const items = result.selection ?? this.selection.items.filter((item) => resolve(doc, item));
      if (result.selection || items.length !== this.selection.items.length) {
        this.selection = items.length ? { board: path, items, live: null } : null;
        if (!this.stale(path)) this.env.post(path, { type: "select-set", items });
      }
    } else if (doc && result.selection?.length && this.active === path) {
      this.selection = { board: path, items: result.selection, live: null };
      if (!this.stale(path)) this.env.post(path, { type: "select-set", items: result.selection });
    }
    if (result.changed) this.env.edited?.();
    this.changed();
    return result.changed;
  }

  /** Whether anything is waiting to be saved, or failed to be. */
  dirty(): boolean {
    for (const { editor } of this.boards.values()) if (editor.state === "dirty" || editor.state === "saving" || editor.state === "error") return true;
    return false;
  }

  undo(): boolean {
    const editor = this.editor(this.active);
    return editor ? this.after(editor.path, editor.undo()) : false;
  }

  redo(): boolean {
    const editor = this.editor(this.active);
    return editor ? this.after(editor.path, editor.redo()) : false;
  }

  /** Save everything unsaved now (the Code tab's Ctrl+S, leaving the view). */
  flush(): Promise<void> {
    return Promise.all([...this.boards.values()].map((state) => (state.editor.busy ? state.editor.flush() : undefined))).then(() => undefined);
  }

  /** What the indicator says: the worst of the artboards under edit. */
  saveState(): "saved" | "saving" | "conflict" | "error" {
    let state: "saved" | "saving" | "conflict" | "error" = "saved";
    for (const { editor } of this.boards.values()) {
      if (editor.state === "error") return "error";
      if (editor.state === "dirty" || editor.state === "saving") state = "saving";
      else if (editor.conflicted && state === "saved") state = "conflict";
    }
    return state;
  }
}

function sameItems(a: readonly Address[], b: readonly Address[]): boolean {
  return a.length === b.length && a.every((item, index) => item.tid === b[index].tid && item.path === b[index].path);
}

export { addressOf };
