// The canvas's own state under edit: canvas.json as the host has it, the operator's operations the
// host has not confirmed yet, the document they add up to, Undo's steps, and the save that carries
// the index to the host a moment after the last change.
//
// A save names the version the index was read at. The host refuses it when the agent wrote the index
// meanwhile; the editor then reads the agent's index and makes the operator's unsaved operations
// again on it, item by item (ops.ts): the agent's new card and the operator's drag both stay, and an
// operation whose element the agent removed is left out and said so. The document on screen is
// always the host's with the unconfirmed operations on top, so there is nothing else to reconcile.
//
// No React and no fetch in here: the canvas hands in how to read and publish, and the tests hand in
// fakes.

import { ConflictError, type Notice, type Published, type SaveState, type Transport } from "../editor";
import { INDEX_FILE, readCanvas, viewOf, writeCanvas, type DesignIndex, type RawDoc } from "./doc";
import { applyOps, filesOf, invertOps, type CanvasOp } from "./ops";

type Env = {
  transport: Transport;
  delay?: number;
  /** Something changed: the canvas draws again. */
  changed: () => void;
  /** A save landed: the view should take the new version in. */
  published: (answer: Published) => void;
  notice: (notice: Notice) => void;
  /** An edit of the operator's was made (undo and redo among them). */
  edited?: () => void;
};

type Step = { redo: CanvasOp[]; undo: CanvasOp[] };

const HISTORY_MAX = 200;

/** An artboard coming back needs its file, which the index does not hold: the operations worked out
 *  from the index alone take the page's text from the step that had it. */
function withPages(ops: CanvasOp[], known: readonly CanvasOp[]): CanvasOp[] {
  return ops.map((op) => {
    if (op.kind !== "add-board" || op.html) return op;
    const source = known.find((item) => item.kind === "add-board" && item.path === op.path && item.html);
    return source && source.kind === "add-board" ? { ...op, html: source.html } : op;
  });
}
const EMPTY: RawDoc = { v: 2, boards: {}, elements: {}, order: [] };

export class CanvasEditor {
  /** The index as the host has it, at `base`. */
  private server: RawDoc = EMPTY;
  private serverText = "";
  base = 0;
  /** The operations a save now on its way carries, and those made since. */
  private flying: CanvasOp[] | null = null;
  private waiting: CanvasOp[] = [];
  private past: Step[] = [];
  private future: Step[] = [];
  private timer: ReturnType<typeof setTimeout> | null = null;
  private running: Promise<void> | null = null;
  doc: RawDoc = EMPTY;
  view: DesignIndex = viewOf(EMPTY);
  state: SaveState = "saved";
  conflicted = false;
  revision = 0;

  constructor(private env: Env) {}

  setEnv(env: Env): void {
    this.env = env;
  }

  get canUndo(): boolean { return this.past.length > 0; }
  get canRedo(): boolean { return this.future.length > 0; }
  get busy(): boolean { return this.flying !== null || this.waiting.length > 0; }

  private rebuild(): number {
    const applied = applyOps(this.server, [...(this.flying ?? []), ...this.waiting]);
    this.doc = applied.doc;
    this.view = viewOf(this.doc);
    this.revision += 1;
    return applied.dropped;
  }

  /**
   * The index as the view has it now, from the host. The same text as the editor's own last save is
   * only a newer version number; another's text replaces the host's copy under whatever is unsaved,
   * which is then drawn on top of it (and meets the refusal and the merge when it is saved).
   */
  sync(text: string, version: number): void {
    if (version < this.base) return;
    if (text === this.serverText) {
      this.base = version;
      return;
    }
    // A save on its way was made against the older text: the host will refuse it and the merge reads
    // the live index then. Taking the new text now would count the flying operations twice. The
    // version is not taken either: it has to stay the one the host's copy here was read at. With
    // the newer number over the older text, a save that never reached the host would be sent again
    // naming the newer version, be accepted, and overwrite what the agent wrote in it.
    if (this.flying) return;
    this.base = version;
    const parsed = readCanvas(text);
    if (!parsed) return;
    this.server = parsed;
    this.serverText = text;
    this.rebuild();
    this.env.changed();
  }

  /** One edit: a batch of operations made at once, undone at once. False when none had anything to
   *  act on. `undo` replaces the operations worked out to take it back, for an edit that knows more
   *  than the index does (an artboard removed, whose file's text only the caller has). */
  apply(ops: readonly CanvasOp[], options: { undo?: CanvasOp[]; history?: boolean } = {}): boolean {
    const back = options.undo ?? invertOps(this.doc, ops);
    const applied = applyOps(this.doc, ops);
    if (!applied.done.length) return false;
    if (options.history !== false) {
      this.past.push({ redo: applied.done, undo: back });
      if (this.past.length > HISTORY_MAX) this.past.shift();
      this.future = [];
    }
    this.commit(applied.done);
    return true;
  }

  undo(): boolean {
    const step = this.past.pop();
    if (!step) return false;
    const redo = withPages(invertOps(this.doc, step.undo), step.redo);
    const applied = applyOps(this.doc, step.undo);
    this.future.push({ redo: redo.length ? redo : step.redo, undo: step.undo });
    if (applied.done.length) this.commit(applied.done);
    else this.env.changed();
    return applied.done.length > 0;
  }

  redo(): boolean {
    const step = this.future.pop();
    if (!step) return false;
    const undo = withPages(invertOps(this.doc, step.redo), step.undo);
    const applied = applyOps(this.doc, step.redo);
    this.past.push({ redo: step.redo, undo: undo.length ? undo : step.undo });
    if (applied.done.length) this.commit(applied.done);
    else this.env.changed();
    return applied.done.length > 0;
  }

  private commit(done: CanvasOp[]): void {
    this.waiting.push(...done);
    this.rebuild();
    this.state = "dirty";
    this.env.edited?.();
    this.schedule(this.env.delay ?? 600);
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
    if (this.running) return this.running.then(() => (this.waiting.length ? this.flush() : undefined));
    if (!this.waiting.length) return Promise.resolve();
    this.running = this.save().finally(() => { this.running = null; });
    return this.running;
  }

  private async save(): Promise<void> {
    for (let attempt = 0; attempt < 4; attempt += 1) {
      if (!this.flying) {
        if (!this.waiting.length) {
          this.state = "saved";
          this.env.changed();
          return;
        }
        this.flying = this.waiting;
        this.waiting = [];
      }
      const sent = this.flying;
      const made = applyOps(this.server, sent);
      const next = made.doc;
      const text = writeCanvas(next);
      this.state = "saving";
      this.env.changed();
      try {
        // The files of what was made, not of what was asked: a new artboard whose file name the
        // agent's artboard took since the edit is left out of the index, and its page written all
        // the same would replace the agent's.
        const answer = await this.env.transport.publish(this.base, { ...filesOf(made.done), [INDEX_FILE]: text });
        this.flying = null;
        this.server = next;
        this.serverText = text;
        this.base = answer.version;
        if (attempt === 0) this.conflicted = false;
        this.rebuild();
        this.env.published(answer);
        // What was done while the save was on its way goes with the next one.
        if (this.waiting.length) {
          this.state = "dirty";
          this.schedule(this.env.delay ?? 600);
        } else this.state = "saved";
        this.env.changed();
        return;
      } catch (error) {
        if (!(error instanceof ConflictError)) {
          this.fail();
          return;
        }
        if (!(await this.merge(error.liveVersion))) return;
      }
    }
    this.fail();
  }

  /** A save that did not reach the host keeps its operations: the next try sends them again. */
  private fail(): void {
    if (this.flying) {
      this.waiting = [...this.flying, ...this.waiting];
      this.flying = null;
    }
    this.state = "error";
    this.env.notice("failed");
    this.env.changed();
  }

  /** The agent's index read, and the unconfirmed operations made again on it. False when reading it
   *  failed. */
  private async merge(liveVersion: number): Promise<boolean> {
    let live: RawDoc | null = null;
    let text = "";
    try {
      text = await this.env.transport.read(INDEX_FILE, liveVersion);
      live = readCanvas(text);
    } catch {
      live = null;
    }
    if (!live) {
      this.fail();
      return false;
    }
    this.server = live;
    this.serverText = text;
    this.base = liveVersion;
    // Only what can still be made is kept, so a later save does not try the lost ones again.
    const flying = applyOps(live, this.flying ?? []);
    this.flying = flying.done.length ? flying.done : null;
    const waiting = applyOps(flying.doc, this.waiting);
    this.waiting = waiting.done;
    this.rebuild();
    this.conflicted = true;
    this.state = this.busy ? "dirty" : "saved";
    this.env.notice(flying.dropped + waiting.dropped ? "dropped" : "merged");
    this.env.changed();
    return true;
  }
}
