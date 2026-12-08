// The commands on a file or a folder, one list for the Files tab's tree and a folder's view, and what
// both draw before a name. The pane that owns a folder says what may be done there (`PaneInfo`): a
// folder's view opened from a tab has no tree of its own to ask, so the tree registers what it knows
// under the folder's address and the view reads it from here.

import { useSyncExternalStore } from "react";
import type { IconName } from "./icons";
import type { MenuItem } from "./ui/dialogs";
import { copyText } from "./ui/components";
import { toast } from "./ui/dialogs";
import { t } from "./i18n";
import { downloadHref, previewKind } from "./preview";
import { fileIcon } from "./artifact";
import { type RevealPlatform, baseName, clipboard, deleteItems, mentionText, paste, setClipboard, transfer } from "./fileops";
import { parentOf } from "./explorer";

/** What the pane over a folder allows and how it reaches outside the page. */
export type PaneInfo = {
  /** Whether the agent may write here, and so the operator through the pane. */
  writable: boolean;
  /** Whether files may be uploaded here (a live link may leave its visitor reading only). */
  upload: boolean;
  /** Where the files are, for names and for Windows' rules about them. */
  platform?: RevealPlatform;
  /** "Show in Explorer" and its words, only where the operator's own file manager can be reached. */
  reveal?: { label: string; run: (path: string) => void };
  /** The path on disk, for "Copy path". */
  absolute: (path: string) => string;
  /** How the composer names a file of this pane. */
  mentionPath: (path: string) => string;
  /** Put the mention into the message being written; absent where there is no composer. */
  mention?: (text: string) => void;
};

const panes = new Map<string, PaneInfo>();
const watchers = new Set<() => void>();

export function registerPane(base: string, info: PaneInfo): () => void {
  panes.set(base, info);
  for (const watch of watchers) watch();
  return () => {
    if (panes.get(base) === info) panes.delete(base);
    for (const watch of watchers) watch();
  };
}

function subscribe(fn: () => void) {
  watchers.add(fn);
  return () => watchers.delete(fn);
}

/** What the tree registered for `base`, or null while no tree shows that folder. */
export function usePaneInfo(base: string): PaneInfo | null {
  return useSyncExternalStore(subscribe, () => panes.get(base) ?? null);
}

/** The words for the mention of these paths. */
export function mentionOf(pane: PaneInfo | null, paths: readonly string[]): string {
  return mentionText(paths.map((p) => pane?.mentionPath(p) ?? p));
}

// ── what a name is drawn with ───────────────────────────────────────────────────────────────

const CODE = /\.(tsx?|jsx?|mjs|cjs|py|rs|go|java|kt|c|h|cpp|hpp|cs|rb|php|swift|css|scss|less|sql|sh|bash|zsh|vue|svelte|proto)$/i;

/** A file's glyph: code gets its own, everything else what the attachment cards use. */
export function rowIcon(name: string): IconName {
  return CODE.test(name) ? "code" : fileIcon(name);
}

/** A family for the glyph's colour, so a TypeScript file and a picture differ at a glance. */
export function fileTint(name: string): string {
  const n = name.toLowerCase();
  if (/\.(tsx?|d\.ts)$/.test(n)) return "ts";
  if (/\.(m?jsx?|cjs)$/.test(n)) return "js";
  if (/\.py$/.test(n)) return "py";
  if (/\.(css|scss|less)$/.test(n)) return "css";
  if (/\.(html?|vue|svelte)$/.test(n)) return "html";
  if (/\.(sh|bash|zsh)$|^(makefile|procfile|dockerfile)$/.test(n)) return "sh";
  if (/\.(rs|go|java|kt|c|h|cpp|hpp|cs|rb|php|swift|proto)$/.test(n)) return "code";
  const kind = previewKind(n);
  if (kind === "json") return "json";
  if (kind === "markdown") return "md";
  if (kind === "image") return "img";
  if (kind === "pdf" || kind === "docx") return "doc";
  if (kind === "csv" || kind === "sheet") return "sheet";
  return "plain";
}

/** A folder drawn the way every file manager taught: a back with its tab, and a front that tips
 *  forward while the folder is open. */
export function FolderGlyph({ open = false, size = 16 }: { open?: boolean; size?: number }) {
  return (
    <svg className="folder-glyph" width={size} height={size} viewBox="0 0 24 24" aria-hidden="true">
      <path className="folder-back" d="M2.5 6A1.5 1.5 0 0 1 4 4.5h4.6l2 2H20A1.5 1.5 0 0 1 21.5 8v10.5A1.5 1.5 0 0 1 20 20H4a1.5 1.5 0 0 1-1.5-1.5z" />
      {open
        ? <path className="folder-front" d="M5.4 10.2A1.5 1.5 0 0 1 6.8 9.2h15a.9.9 0 0 1 .86 1.17l-2.4 8.5A1.5 1.5 0 0 1 18.8 20H4a1.5 1.5 0 0 1-1.5-1.5z" />
        : <path className="folder-front" d="M2.5 9.5A1.5 1.5 0 0 1 4 8h16a1.5 1.5 0 0 1 1.5 1.5v9A1.5 1.5 0 0 1 20 20H4a1.5 1.5 0 0 1-1.5-1.5z" />}
    </svg>
  );
}

// ── the commands ─────────────────────────────────────────────────────────────────────────────

export type Item = { path: string; dir: boolean };

/** What the pane drawing the rows does itself: opening, and the fields it draws in a row. */
export type MenuHooks = {
  open: (item: Item) => void;
  openFolder?: (path: string) => void;
  openBeside?: (item: Item) => void;
  rename: (path: string) => void;
  create: (dir: string, folder: boolean) => void;
  upload: (dir: string) => void;
  refresh?: () => void;
  collapse?: () => void;
};

async function copyWords(text: string): Promise<boolean> {
  const ok = await copyText(text);
  if (!ok) toast(t("svc.copyfail"));
  return ok;
}

function download(base: string, path: string) {
  const link = document.createElement("a");
  link.href = downloadHref(base, path);
  link.download = baseName(path);
  link.click();
}

/** The commands for the selected rows, as the right click and the row's "…" offer them. */
export function itemMenu(base: string, pane: PaneInfo | null, items: Item[], hooks: MenuHooks): MenuItem[] {
  if (!items.length) return [];
  const can = !!pane?.writable;
  const why = can ? undefined : t("files.readonly.hint");
  const held = clipboard();
  const one = items.length === 1 ? items[0] : null;
  const paths = items.map((i) => i.path);
  const edit: MenuItem[] = [
    { label: t("files.cut"), icon: "cut", kbd: "Ctrl+X", disabled: !can, hint: why, onSelect: () => setClipboard({ mode: "cut", base, paths }) },
    { label: t("files.copy"), icon: "copy", kbd: "Ctrl+C", onSelect: () => setClipboard({ mode: "copy", base, paths }) },
    ...(one ? [{ label: held ? t("files.paste.n", { n: held.paths.length }) : t("files.paste"), icon: "paste" as IconName, kbd: "Ctrl+V", disabled: !held || !can, hint: why, onSelect: () => void paste(base, one.dir ? one.path : parentOf(one.path), pane?.platform) }] : []),
    ...(one ? [{ label: t("files.duplicate"), icon: "fork" as IconName, kbd: "Ctrl+D", disabled: !can, hint: why, onSelect: () => void transfer(base, [one.path], parentOf(one.path), true, pane?.platform) }] : []),
    "-",
    ...(one ? [{ label: t("files.rename"), icon: "pen" as IconName, kbd: "F2", disabled: !can, hint: why, onSelect: () => hooks.rename(one.path) }] : []),
    { label: items.length > 1 ? t("files.delete.n", { n: items.length }) : t("files.delete"), icon: "trash", kbd: "Del", danger: can, disabled: !can, hint: why, onSelect: () => void deleteItems(base, paths) },
  ];
  const outside: MenuItem[] = [
    "-",
    ...(one ? [
      { label: t("explorer.copy"), icon: "copy" as IconName, kbd: "Shift+Alt+C", ticks: true, onSelect: () => copyWords(pane ? pane.absolute(one.path) : one.path) },
      { label: t("files.copy.relative"), icon: "copy" as IconName, ticks: true, onSelect: () => copyWords(one.path) },
    ] : []),
    ...(one && pane?.reveal ? [{ label: pane.reveal.label, icon: "folder" as IconName, kbd: "Shift+Alt+R", onSelect: () => pane.reveal!.run(one.path) }] : []),
    ...(pane?.mention ? [{ label: t("files.mention"), icon: "chat" as IconName, onSelect: () => pane.mention!(mentionOf(pane, paths)) }] : []),
  ];
  if (!one) return [{ group: t("files.selected", { n: items.length }) }, ...edit, ...outside];
  if (one.dir) return [
    ...(hooks.openFolder ? [{ label: t("files.openfolder"), icon: "folder" as IconName, onSelect: () => hooks.openFolder!(one.path) }] : []),
    { label: t("files.newfile"), icon: "file", disabled: !can, hint: why, onSelect: () => hooks.create(one.path, false) },
    { label: t("files.newfolder"), icon: "folderplus", disabled: !can, hint: why, onSelect: () => hooks.create(one.path, true) },
    ...(pane?.upload ? [{ label: t("files.uploadhere"), icon: "up" as IconName, onSelect: () => hooks.upload(one.path) }] : []),
    "-",
    ...edit,
    ...outside,
  ];
  return [
    { label: t("common.open"), icon: "eye", onSelect: () => hooks.open(one) },
    ...(hooks.openBeside ? [{ label: t("explorer.beside"), icon: "columns" as IconName, onSelect: () => hooks.openBeside!(one) }] : []),
    { label: t("panel.opennew"), icon: "external", onSelect: () => { window.open(downloadHref(base, one.path), "_blank", "noopener,noreferrer"); } },
    "-",
    ...edit,
    ...outside,
    { label: t("common.download"), icon: "download", onSelect: () => download(base, one.path) },
  ];
}

/** The commands on the empty space of a folder: what is made, pasted or shown there. */
export function folderMenu(base: string, pane: PaneInfo | null, dir: string, hooks: MenuHooks): MenuItem[] {
  const can = !!pane?.writable;
  const why = can ? undefined : t("files.readonly.hint");
  const held = clipboard();
  return [
    { label: t("files.newfile"), icon: "file", disabled: !can, hint: why, onSelect: () => hooks.create(dir, false) },
    { label: t("files.newfolder"), icon: "folderplus", disabled: !can, hint: why, onSelect: () => hooks.create(dir, true) },
    ...(pane?.upload ? [{ label: t("files.uploadhere"), icon: "up" as IconName, onSelect: () => hooks.upload(dir) }] : []),
    { label: held ? t("files.paste.n", { n: held.paths.length }) : t("files.paste"), icon: "paste", kbd: "Ctrl+V", disabled: !held || !can, hint: why, onSelect: () => void paste(base, dir, pane?.platform) },
    "-",
    ...(hooks.refresh ? [{ label: t("panel.reload"), icon: "reload" as IconName, onSelect: hooks.refresh }] : []),
    ...(hooks.collapse ? [{ label: t("explorer.collapse"), icon: "compact" as IconName, onSelect: hooks.collapse }] : []),
    ...(pane?.reveal ? [{ label: pane.reveal.label, icon: "folder" as IconName, onSelect: () => pane.reveal!.run(dir) }] : []),
    { label: t("explorer.copy"), icon: "copy", ticks: true, onSelect: () => copyWords(pane ? pane.absolute(dir) : dir) },
  ];
}

/**
 * The keys a pane of files answers the same way in the tree and in a folder's view. `selected` is
 * the selection, `dir` the folder a paste or a new item goes to. Answers whether the key was used.
 */
export function fileKeys(e: React.KeyboardEvent, base: string, pane: PaneInfo | null, selected: Item[], dir: string, hooks: MenuHooks & { selectAll: () => void }): boolean {
  const ctrl = e.ctrlKey || e.metaKey;
  const key = e.key.toLowerCase();
  const one = selected.length === 1 ? selected[0] : null;
  const paths = selected.map((i) => i.path);
  const can = !!pane?.writable;
  if (e.key === "F2" && one && can) { hooks.rename(one.path); return true; }
  if (e.key === "Delete" && selected.length && can) { void deleteItems(base, paths, e.shiftKey); return true; }
  if (ctrl && !e.shiftKey && !e.altKey) {
    if (key === "c" && selected.length) { setClipboard({ mode: "copy", base, paths }); return true; }
    if (key === "x" && selected.length && can) { setClipboard({ mode: "cut", base, paths }); return true; }
    if (key === "v" && can) { void paste(base, dir, pane?.platform); return true; }
    if (key === "d" && one && can) { void transfer(base, [one.path], parentOf(one.path), true, pane?.platform); return true; }
    if (key === "a") { hooks.selectAll(); return true; }
  }
  if (e.shiftKey && e.altKey && key === "r" && pane?.reveal) { pane.reveal.run(one?.path ?? dir); return true; }
  if (e.shiftKey && e.altKey && key === "c" && one) { void copyWords(pane ? pane.absolute(one.path) : one.path); return true; }
  if (e.key === "Escape" && clipboard()) { setClipboard(null); return true; }
  return false;
}
