// What the Files tab and a folder's view do to the files themselves: rename, move, copy, create,
// delete to the trash and back, paste, upload. Both draw their own rows and keep their own
// selection; everything that changes the disk goes through here, so the two cannot disagree about
// what happened, and one undo covers both.
//
// The host answers every write under the pane's address (`{base}/files/rename`, …), confined to the
// pane's folder and refused where the agent itself could not write. This module never decides what
// is allowed; it asks, and says the host's reason when it is refused.

import { api, ApiError } from "./api";
import { confirmDialog, toast } from "./ui/dialogs";
import { errorText } from "./ui";
import { plural, t } from "./i18n";
import { join, parentOf } from "./explorer";

/** What a drag out of the Files tab carries: the pane, the paths, and how the composer names them. */
export const DRAG_TYPE = "application/x-daedalus-files";
export type DragFiles = { base: string; paths: string[]; mention: string };

// A drop target cannot read what a drag carries until the drop (the browser hides it during
// dragover), and the pane must know while the pointer moves whether the folder under it may take the
// files; so the pane that started the drag says what it carries here as well.
let carried: DragFiles | null = null;
export const dragging = (): DragFiles | null => carried;
export function setDragging(next: DragFiles | null): void {
  carried = next;
}

export type RevealPlatform = "windows" | "macos" | "linux";

/** The last part of a path. */
export const baseName = (path: string): string => path.slice(path.lastIndexOf("/") + 1);

function splitExt(name: string): [string, string] {
  const dot = name.lastIndexOf(".");
  return dot > 0 ? [name.slice(0, dot), name.slice(dot)] : [name, ""];
}

/** The length of a name before its extension: what a rename selects, so typing replaces the name and
 *  keeps the type. A folder's whole name is selected. */
export function stemLength(name: string, dir: boolean): number {
  return dir ? name.length : splitExt(name)[0].length;
}

/** Whether two names are the same file where the files live: Windows and macOS do not tell case apart. */
export function sameName(a: string, b: string, platform?: RevealPlatform): boolean {
  return platform === "linux" ? a === b : a.toLowerCase() === b.toLowerCase();
}

/**
 * Why `name` cannot be used in a folder that holds `siblings`, as words to show under the field, or
 * null when it can. `self` is the name being changed, which does not clash with itself (a rename
 * that changes only the case is allowed). Windows' reserved characters and its rule against a name
 * ending in a dot or a space are checked only where the files are on Windows; elsewhere the host has
 * the last word anyway.
 */
export function nameProblem(name: string, siblings: readonly string[], opts: { self?: string; platform?: RevealPlatform } = {}): string | null {
  const value = name.trim();
  if (!value) return t("files.name.empty");
  if (value === "." || value === "..") return t("files.name.reserved");
  const bad = (opts.platform === "windows" ? /[\\/:*?"<>|\0]/ : /[/\0]/).exec(value);
  if (bad) return t("files.name.char", { char: bad[0] === "\0" ? "\\0" : bad[0] });
  if (opts.platform === "windows" && /[. ]$/.test(value)) return t("files.name.trailing");
  const clash = siblings.find((other) => other !== opts.self && sameName(other, value, opts.platform));
  if (clash !== undefined && !(opts.self !== undefined && sameName(opts.self, value, opts.platform))) return t("files.name.taken", { name: value });
  return null;
}

/** A name not yet in `taken`: "report (2).pdf" the way a file manager keeps both, or "report copy.pdf"
 *  for a duplicate made in the same folder. */
export function freeName(name: string, taken: readonly string[], style: "number" | "copy" = "number", platform?: RevealPlatform): string {
  const [stem, ext] = splitExt(name);
  const used = (candidate: string) => taken.some((other) => sameName(other, candidate, platform));
  if (style === "copy") {
    const word = t("files.copyword");
    let candidate = `${stem} ${word}${ext}`;
    for (let n = 2; used(candidate); n++) candidate = `${stem} ${word} ${n}${ext}`;
    return candidate;
  }
  if (!used(name)) return name;
  let n = 2;
  let candidate = `${stem} (${n})${ext}`;
  while (used(candidate)) candidate = `${stem} (${++n})${ext}`;
  return candidate;
}

/** The paths of a selection without those inside another selected folder: moving a folder moves what
 *  is in it, and moving its contents again would fail half-way. */
export function outermost(paths: readonly string[]): string[] {
  return paths.filter((p) => !paths.some((other) => other !== p && p.startsWith(`${other}/`)));
}

/** Whether moving `path` into `dir` would put a folder inside itself. */
export function intoItself(path: string, dir: string): boolean {
  return dir === path || dir.startsWith(`${path}/`);
}

/** How the composer names files: `@path`, quoted when the path has a space in it, separated by spaces. */
export function mentionText(paths: readonly string[]): string {
  return paths.map((p) => (/\s/.test(p) ? `@"${p}"` : `@${p}`)).join(" ");
}

// ── the clipboard ────────────────────────────────────────────────────────────────────────────

export type Clip = { mode: "cut" | "copy"; base: string; paths: string[] };
let clip: Clip | null = null;
const clipWatchers = new Set<() => void>();

export function clipboard(): Clip | null {
  return clip;
}

export function setClipboard(next: Clip | null): void {
  clip = next;
  for (const watcher of clipWatchers) watcher();
}

export function watchClipboard(fn: () => void): () => void {
  clipWatchers.add(fn);
  return () => clipWatchers.delete(fn);
}

// ── what changed, for whoever draws it ──────────────────────────────────────────────────────

/** A change to a pane's files: the folders whose listing changed, what moved where, what went away. */
export type PaneChange = { base: string; dirs: string[]; moved: [string, string][]; removed: string[] };
const changeWatchers = new Set<(change: PaneChange) => void>();

export function watchChanges(fn: (change: PaneChange) => void): () => void {
  changeWatchers.add(fn);
  return () => changeWatchers.delete(fn);
}

function changed(change: Partial<PaneChange> & { base: string }): void {
  const full: PaneChange = { dirs: [], moved: [], removed: [], ...change };
  full.dirs = [...new Set(full.dirs)];
  for (const watcher of changeWatchers) watcher(full);
}

// ── undo ─────────────────────────────────────────────────────────────────────────────────────

type Step = { label: string; undo: () => Promise<void>; done: boolean };
const steps: Step[] = [];

function remember(label: string, undo: () => Promise<void>): () => void {
  const step: Step = { label, undo, done: false };
  steps.push(step);
  if (steps.length > 50) steps.shift();
  return () => void run(step);
}

async function run(step: Step): Promise<void> {
  if (step.done) return;
  step.done = true;
  const at = steps.indexOf(step);
  if (at >= 0) steps.splice(at, 1);
  try {
    await step.undo();
    toast(t("files.undone", { what: step.label }), { ms: 2200 });
  } catch (e) {
    toast(errorText(e, t("files.undo.failed")));
  }
}

/** Undo the last change made in a pane: Ctrl+Z in the Files tab or a folder's view. */
export function undoLast(): void {
  const step = steps.at(-1);
  if (!step) {
    toast(t("files.undo.none"), { ms: 1800 });
    return;
  }
  void run(step);
}

// ── the host ─────────────────────────────────────────────────────────────────────────────────

type Trashed = { id: string; path: string };

const post = <T>(base: string, op: string, body: unknown) => api.post<T>(`${base}/files/${op}`, body);

/** The names in a folder, for a clash to be seen before it is asked about. */
export async function namesIn(base: string, dir: string): Promise<string[]> {
  const listing = await api.get<{ kind: string; entries?: { name: string }[] }>(`${base}/files?path=${encodeURIComponent(dir)}`);
  return (listing.entries ?? []).map((e) => e.name);
}

function described(paths: readonly string[]): string {
  return paths.length === 1 ? baseName(paths[0]) : plural("files.items", paths.length);
}

/** A rename in place. Answers the new path, or null when it was refused (the reason is on screen). */
export async function renameItem(base: string, from: string, name: string): Promise<string | null> {
  const to = join(parentOf(from), name.trim());
  if (to === from) return from;
  try {
    await post(base, "rename", { from, to });
  } catch (e) {
    toast(errorText(e, t("files.rename.failed")));
    return null;
  }
  changed({ base, dirs: [parentOf(from)], moved: [[from, to]] });
  const undo = remember(t("files.step.rename"), async () => {
    await post(base, "rename", { from: to, to: from });
    changed({ base, dirs: [parentOf(from)], moved: [[to, from]] });
  });
  toast(t("files.renamed", { from: baseName(from), to: baseName(to) }), { undo });
  return to;
}

/** A new empty file or folder at `path`. */
export async function createItem(base: string, path: string, dir: boolean): Promise<boolean> {
  try {
    await post(base, dir ? "mkdir" : "create", { path });
  } catch (e) {
    toast(errorText(e, t(dir ? "files.mkdir.failed" : "files.create.failed")));
    return false;
  }
  changed({ base, dirs: [parentOf(path)] });
  remember(t(dir ? "files.step.mkdir" : "files.step.create"), async () => {
    await post(base, "delete", { paths: [path] });
    changed({ base, dirs: [parentOf(path)], removed: [path] });
  });
  return true;
}

/** Delete to the trash, with an Undo that brings it back; `permanent` asks first and skips the trash. */
export async function deleteItems(base: string, paths: readonly string[], permanent = false): Promise<boolean> {
  const items = outermost(paths);
  if (!items.length) return false;
  const what = described(items);
  if (permanent && !(await confirmDialog({ title: t("files.delete.permanent.title", { what }), body: t("files.delete.permanent.body"), action: t("files.delete.permanent.action"), danger: true }))) return false;
  let trashed: Trashed[] = [];
  try {
    const answer = await post<{ trashed?: Trashed[] }>(base, "delete", { paths: items, permanent });
    trashed = answer.trashed ?? [];
  } catch (e) {
    toast(errorText(e, t("files.delete.failed")));
    return false;
  }
  const dirs = items.map(parentOf);
  changed({ base, dirs, removed: items });
  // Gone for good says nothing more: the rows going is the answer, and a line saying it worked is
  // what the app's toasts are not for. A delete to the trash carries its way back.
  if (permanent || !trashed.length) return true;
  const restore = remember(t("files.step.delete"), async () => {
    await post(base, "restore", { ids: trashed.map((x) => x.id) });
    changed({ base, dirs });
  });
  toast(t("files.deleted", { what }), { undo: restore, ms: 8000 });
  return true;
}

/**
 * Move or copy `paths` into the folder `dir`. A name already there is asked about once for the whole
 * batch — replace it (the old one goes to the trash, so Undo brings it back), keep both under a free
 * name, or skip — the way a file manager asks. Copying into the folder an item is already in makes a
 * duplicate under a free name without asking.
 */
export async function transfer(base: string, paths: readonly string[], dir: string, copy: boolean, platform?: RevealPlatform): Promise<string[]> {
  let items = outermost(paths);
  if (items.some((p) => intoItself(p, dir))) {
    toast(t("files.move.itself"));
    return [];
  }
  if (!copy) items = items.filter((p) => parentOf(p) !== dir);
  if (!items.length) return [];
  let taken: string[];
  try {
    taken = await namesIn(base, dir);
  } catch (e) {
    toast(errorText(e));
    return [];
  }
  const clashes = items.filter((p) => !(copy && parentOf(p) === dir) && taken.some((name) => sameName(name, baseName(p), platform)));
  let choice: string | false = "keep";
  if (clashes.length) {
    choice = await confirmDialog({
      title: clashes.length === 1 ? t("files.clash.one", { name: baseName(clashes[0]), dir: baseName(dir) || "/" }) : t("files.clash.many", { count: clashes.length, dir: baseName(dir) || "/" }),
      body: t("files.clash.body"),
      choices: [{ label: t("files.clash.skip"), value: "skip" }, { label: t("files.clash.keep"), value: "keep" }, { label: t("files.clash.replace"), value: "replace", danger: true }],
    });
    if (!choice) return [];
  }
  const done: [string, string][] = [];
  const replaced: Trashed[] = [];
  let failure: unknown = null;
  for (const from of items) {
    const clash = clashes.includes(from);
    if (clash && choice === "skip") continue;
    const name = copy && parentOf(from) === dir ? freeName(baseName(from), taken, "copy", platform) : clash && choice === "keep" ? freeName(baseName(from), taken, "number", platform) : baseName(from);
    const to = join(dir, name);
    try {
      const answer = await post<{ path: string; replaced?: Trashed }>(base, copy ? "copy" : "rename", { from, to, replace: clash && choice === "replace" });
      if (answer.replaced) replaced.push(answer.replaced);
      done.push([from, to]);
      taken = [...taken, name];
    } catch (e) {
      failure = e;
      break;
    }
  }
  if (done.length) {
    changed({ base, dirs: [dir, ...done.map(([from]) => parentOf(from))], moved: copy ? [] : done });
    const undo = remember(t(copy ? "files.step.copy" : "files.step.move"), async () => {
      if (copy) await post(base, "delete", { paths: done.map(([, to]) => to) });
      else for (const [from, to] of [...done].reverse()) await post(base, "rename", { from: to, to: from });
      if (replaced.length) await post(base, "restore", { ids: replaced.map((x) => x.id) });
      changed({ base, dirs: [dir, ...done.map(([from]) => parentOf(from))], moved: copy ? [] : done.map(([from, to]) => [to, from]), removed: copy ? done.map(([, to]) => to) : [] });
    });
    toast(t(copy ? "files.copied" : "files.moved", { what: described(done.map(([, to]) => to)), dir: dir || t("files.top") }), { undo });
  }
  if (failure) toast(errorText(failure, t(copy ? "files.copy.failed" : "files.move.failed")));
  return done.map(([, to]) => to);
}

/** What was cut or copied, put into `dir`. A cut is used up by its paste, as everywhere. */
export async function paste(base: string, dir: string, platform?: RevealPlatform): Promise<string[]> {
  const held = clipboard();
  if (!held) return [];
  if (held.base !== base) {
    toast(t("files.paste.otherfolder"));
    return [];
  }
  if (held.mode === "cut") setClipboard(null);
  return transfer(base, held.paths, dir, held.mode === "copy", platform);
}

/** Files from the desktop, or the upload button, written into `dir`. */
export async function uploadInto(base: string, dir: string, files: readonly File[]): Promise<string[]> {
  if (!files.length) return [];
  const form = new FormData();
  form.append("path", dir);
  for (const file of files) form.append("files", file, file.name);
  const res = await fetch(`${base}/files/upload`, { method: "POST", headers: api.authHeaders(), body: form });
  if (!res.ok) {
    let reason = res.statusText;
    try { reason = ((await res.json()) as { detail?: string }).detail || reason; } catch { /* the status is the reason */ }
    throw new ApiError(res.status, reason);
  }
  const answer = (await res.json()) as { files?: string[] };
  const names = answer.files ?? [];
  changed({ base, dirs: [dir] });
  return names.map((name) => join(dir, name));
}
