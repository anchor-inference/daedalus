// Listings stay with the mounted explorer when the reader switches to Preview. Opening a folder
// is the only thing that reads its children; searching never recursively downloads the workspace.
//
// The tree is a file manager as well as a reader: a selection of one row or many, the commands on
// it from the right click, the row's "…" and the keys a file manager uses (F2, Delete, Ctrl+C/X/V,
// Ctrl+Z), a name changed in its row, and rows dragged onto folders — or onto the composer, where a
// file becomes an @-mention. What changes the disk is fileops.ts; this file draws and selects.

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, ApiError, SessionFolder } from "./api";
import { useCopied } from "./ui/components";
import { MenuItem, OverflowMenu } from "./ui/dialogs";
import { openContextMenu } from "./ui/context-menu";
import { folderBase, folderName } from "./folders";
import { EnvPill } from "./envpill";
import { Icon } from "./icons";
import { FileName, PreviewSource } from "./preview";
import { errorText, fmtBytes } from "./ui";
import { plural, t } from "./i18n";
import { Entry, GrepHit, NameHit, Row, SearchMode, Tree, ancestorsOf, collapseAll, dropTree, emptyTree, filterLoaded, groupGrep, join, keyMove, loadedRows, markMatches, moveTree, openFolder, openFolders, parentOf, rangeOf, readGrep, readNameSearch, setError, setListing, setLoading, splitPath, toggleFolder, typeAhead, visibleRows } from "./explorer";
import { DRAG_TYPE, type RevealPlatform, baseName, clipboard, createItem, dragging, intoItself, nameProblem, renameItem, setDragging, stemLength, transfer, undoLast, uploadInto, watchChanges, watchClipboard } from "./fileops";
import { FolderGlyph, type Item, type MenuHooks, type PaneInfo, fileKeys, fileTint, folderMenu, itemMenu, mentionOf, registerPane, rowIcon } from "./filemenu";
import { useReveal } from "./reveal";
import { carriesFiles } from "./filedrop";
import { FileSkeleton } from "./feedback";
import { visitFiles } from "./visit";
import "./explorerpanel.css";

/** A row as the pane draws it: a tree entry, a name hit, a content hit's file (`count`) or one of its
 *  lines, or the field a new file's name is typed into (`creating`). */
type ViewRow = Row & { line?: number; snippet?: string; count?: number; found?: boolean; creating?: boolean };

/** How long a dragged row rests over a closed folder before the folder opens under it. */
const OPEN_ON_HOVER_MS = 650;

/**
 * A folder's files. `base` is the session's own address; with more than one entry in `folders` the
 * pane offers a switch between them, and `home` is the one `base` already means. The header names the
 * folder by its real path — `rootPath` for the home folder, a listed folder's own `path` otherwise —
 * because a session's or a project's name is a title in any language, not a place on a disk.
 * A single click on a file glances at it (`onPreview`: the tab the next glance replaces); a double
 * click or Enter opens it to keep (`onOpen`), and a double click on a folder opens its view
 * (`onOpenFolder`). `onMention` puts an @-mention into the message being written.
 */
export function Explorer({ base: sessionBase, sessionId, rootPath, env, upload: canUpload = false, folders = [], home = "", onPreview, onOpen, onOpenFolder, onOpenBeside, onMention, toast, refresh = 0, written = [] }: { base: string; sessionId?: string; rootPath?: string; env?: "container" | "host"; upload?: boolean; folders?: SessionFolder[]; home?: string; onPreview: (src: PreviewSource) => void; onOpen?: (src: PreviewSource) => void; onOpenFolder?: (src: { base: string; path: string }) => void; onOpenBeside?: (src: PreviewSource) => void; onMention?: (text: string) => void; toast?: (text: string) => void; refresh?: number; written?: string[] }) {
  const [folder, setFolder] = useState(home);
  const shown = folders.find((f) => f.id === (folder || home));
  const base = folderBase(sessionBase, folder, home);
  const athome = !folder || folder === home;
  // The pane writes only where the agent could: a folder the session may not write offers no upload,
  // no rename and no delete, nor does a live link that leaves its visitor the files to read only (the
  // host refuses them too).
  const writable = canUpload && visitFiles() === "all" && (shown ? shown.writable : athome);
  const where = shown?.path || (athome ? rootPath ?? "" : "");
  const shownEnv = shown?.env ?? (athome ? env : undefined);
  const [copied, copy] = useCopied();
  const [tree, setTree] = useState<Tree>(emptyTree);
  const current = useRef(tree);
  current.current = tree;
  const [selected, setSelected] = useState<Set<string>>(() => new Set());
  const [focusKey, setFocusKey] = useState("");
  const anchor = useRef("");
  const [renaming, setRenaming] = useState<string | null>(null);
  const [creating, setCreating] = useState<{ dir: string; folder: boolean } | null>(null);
  const [dropAt, setDropAt] = useState<string | null>(null);
  const [, setClipSeen] = useState(0);
  const [showHidden, setShowHidden] = useState(false);
  const [query, setQuery] = useState("");
  const [mode, setMode] = useState<SearchMode>("name");
  const [search, setSearch] = useState<{ hits: (NameHit | GrepHit)[]; busy: boolean; note: string }>({ hits: [], busy: false, note: "" });
  const [uploading, setUploading] = useState(false);
  const [generation, setGeneration] = useState(0);
  const list = useRef<HTMLDivElement>(null);
  const upload = useRef<HTMLInputElement>(null);
  const uploadDir = useRef("");
  const requests = useRef(new Map<string, AbortController>());
  const prefix = useRef({ text: "", at: 0 });
  const hover = useRef<{ dir: string; timer: number } | null>(null);
  const pressing = useRef(false);
  const revealer = useReveal();
  const platform: RevealPlatform | undefined = revealer?.platform ?? (/^[A-Za-z]:\\/.test(where) ? "windows" : undefined);

  const load = useCallback(async (path: string) => {
    requests.current.get(path)?.abort();
    const controller = new AbortController();
    requests.current.set(path, controller);
    setTree((s) => setLoading(s, path));
    try {
      const res = await fetch(`${base}/files?path=${encodeURIComponent(path)}`, { headers: api.authHeaders(), signal: controller.signal });
      if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
      const data = await res.json() as { kind: string; entries: Entry[] };
      if (data.kind !== "dir" || !Array.isArray(data.entries)) throw new Error(t("explorer.notfolder"));
      if (!controller.signal.aborted) setTree((s) => setListing(s, path, data.entries));
    } catch (e) {
      if (!controller.signal.aborted) setTree((s) => setError(s, path, errorText(e)));
    } finally {
      if (requests.current.get(path) === controller) requests.current.delete(path);
    }
  }, [base]);
  useEffect(() => {
    setTree(emptyTree());
    setSelected(new Set());
    setFocusKey("");
    void load("");
    const pending = requests.current;
    return () => { for (const c of pending.values()) c.abort(); pending.clear(); };
  }, [load]);
  useEffect(() => {
    const paths = openFolders(current.current);
    setTree((s) => Object.fromEntries(Object.entries(s).map(([p, f]) => [p, f.open ? f : { ...f, entries: null }])));
    for (const path of paths) void load(path);
  }, [refresh, generation, load]);
  useEffect(() => watchClipboard(() => setClipSeen((n) => n + 1)), []);
  // A change made here or in a folder's view: what moved keeps its place in the tree and in the
  // selection, and the folders whose listing changed are read again.
  useEffect(() => watchChanges((change) => {
    if (change.base !== base) return;
    const follow = (path: string) => {
      for (const [from, to] of change.moved) if (path === from || path.startsWith(`${from}/`)) return to + path.slice(from.length);
      return change.removed.some((gone) => path === gone || path.startsWith(`${gone}/`)) ? null : path;
    };
    setTree((s) => {
      let next = s;
      for (const [from, to] of change.moved) next = moveTree(next, from, to);
      for (const gone of change.removed) next = dropTree(next, gone);
      return next;
    });
    setSelected((s) => new Set([...s].map(follow).filter((p): p is string => p !== null)));
    for (const dir of change.dirs) if (dir === "" || current.current[dir]?.entries) void load(dir);
  }), [base, load]);

  useEffect(() => {
    if (!query.trim()) { setSearch({ hits: [], busy: false, note: "" }); return; }
    let gone = false;
    setSearch({ hits: [], busy: true, note: "" });
    const timer = window.setTimeout(async () => {
      try {
        const data = await api.get<unknown>(`${base}/files/${mode === "name" ? "search" : "grep"}?q=${encodeURIComponent(query.trim())}&limit=200`);
        const result = mode === "name" ? readNameSearch(data) : readGrep(data);
        if (!result) throw new ApiError(404, "");
        if (!gone) setSearch({ hits: "results" in result ? result.results : result.hits, busy: false, note: result.truncated ? t("explorer.truncated") : "" });
      } catch (e) {
        if (gone) return;
        if (e instanceof ApiError && e.status === 404) setSearch({ hits: filterLoaded(loadedRows(current.current, showHidden), query.trim()), busy: false, note: t(mode === "name" ? "explorer.local" : "explorer.local.content") });
        else if (e instanceof ApiError && e.status === 501) setSearch({ hits: [], busy: false, note: t("explorer.nogrep") });
        else setSearch({ hits: [], busy: false, note: errorText(e) });
      }
    }, 220);
    return () => { gone = true; window.clearTimeout(timer); };
  }, [base, query, mode, showHidden, refresh, generation]);

  // What the pane allows, for a folder's view of the same folder opened as a tab.
  const absolute = useCallback((path: string) => {
    if (!where) return path;
    const windows = where.includes("\\");
    const rel = windows ? path.replace(/\//g, "\\") : path;
    return rel ? `${where.replace(/[\\/]+$/, "")}${windows ? "\\" : "/"}${rel}` : where;
  }, [where]);
  const pane = useMemo<PaneInfo>(() => ({
    writable,
    upload: writable,
    platform,
    reveal: revealer && sessionId ? { label: revealer.label, run: (path: string) => void revealer.reveal({ session_id: sessionId, ...(athome ? {} : { folder_id: folder }), path }) } : undefined,
    absolute,
    // The agent reads a path of its own folder as it is; another folder of the project only by where it is.
    mentionPath: (path: string) => (athome ? path : absolute(path)),
    mention: onMention,
  }), [writable, platform, revealer, sessionId, athome, folder, absolute, onMention]);
  useEffect(() => registerPane(base, pane), [base, pane]);

  const blank = { mtime: 0, open: false, loading: false, error: null, hidden: false, ignored: false };
  const grepHits = search.hits.filter((h): h is GrepHit => "line" in h);
  const matchFiles = groupGrep(grepHits);
  // A content search reads as the files it found, each with its count, and the lines under it; a name
  // search as the paths it found. Both are rows of the same tree, so the keyboard walks them alike.
  const treeRows: ViewRow[] = !query.trim() ? visibleRows(tree, { showHidden }) : [];
  if (creating && !query.trim()) {
    // The field for a new name sits first in its folder, under the folder's row.
    const at = creating.dir ? treeRows.findIndex((r) => r.path === creating.dir) : -1;
    if (creating.dir === "" || at >= 0) {
      const depth = creating.dir ? treeRows[at].depth + 1 : 0;
      treeRows.splice(at + 1, 0, { ...blank, path: join(creating.dir, "\u0000new"), name: "", dir: creating.folder, size: 0, depth, creating: true });
    }
  }
  const rows: ViewRow[] = !query.trim() ? treeRows
    : grepHits.length ? matchFiles.flatMap((g) => [
      { ...blank, path: g.path, name: baseName(g.path), dir: false, size: 0, depth: 0, count: g.hits.length, found: true },
      ...g.hits.map((h) => ({ ...blank, path: h.path, name: h.path, dir: false, size: 0, depth: 1, line: h.line, snippet: h.text })),
    ])
    : search.hits.map((h) => ({ ...blank, path: h.path, name: baseName(h.path), dir: "kind" in h && h.kind === "dir", size: "size" in h ? h.size : 0, depth: 0, found: true }));
  const keyOf = (r: ViewRow) => `${r.path}:${r.line ?? ""}`;
  const index = Math.max(0, rows.findIndex((r) => keyOf(r) === focusKey));
  const chosen = rows.find((r) => keyOf(r) === focusKey && !r.creating);
  const walkable = rows.filter((r) => r.line === undefined && !r.creating);
  const dirOf = useMemo(() => {
    const known = new Map<string, boolean>();
    for (const r of loadedRows(tree, true)) known.set(r.path, r.dir);
    for (const r of rows) if (!r.creating) known.set(r.path, r.dir);
    return known;
  }, [tree, rows]);
  const items: Item[] = [...selected].filter((p) => dirOf.has(p)).map((p) => ({ path: p, dir: !!dirOf.get(p) }));
  const folderPath = chosen ? chosen.dir ? chosen.path : parentOf(chosen.path) : "";
  const held = clipboard();
  const cut = new Set(held?.mode === "cut" && held.base === base ? held.paths : []);

  function toggle(row: Row) {
    const next = toggleFolder(current.current, row.path);
    setTree(next.tree);
    if (next.load) void load(row.path);
  }
  function selectOnly(path: string, line?: number) {
    setSelected(new Set([path]));
    setFocusKey(`${path}:${line ?? ""}`);
    anchor.current = path;
  }
  const source = (row: ViewRow): PreviewSource => ({ base, path: row.path, ...(row.line ? { lines: String(row.line) } : {}) });
  /** A file glanced at (one click, Space) or opened to keep (a double click, Enter); a folder opens or closes. */
  function open(row: ViewRow, keep = false) {
    selectOnly(row.path, row.line);
    if (row.dir) {
      if (query) { setQuery(""); void reveal(row.path); }
      else toggle(row);
    } else if (keep && onOpen) onOpen(source(row));
    else onPreview(source(row));
  }
  async function reveal(path: string) {
    setQuery("");
    for (const dir of [...ancestorsOf(path), path]) {
      setTree((s) => openFolder(s, dir).tree);
      if (!current.current[dir]?.entries) await load(dir);
    }
    selectOnly(path);
  }
  function focusAt(i: number, extend = false) {
    const row = rows[i];
    if (!row) return;
    setFocusKey(keyOf(row));
    if (extend && anchor.current && row.line === undefined) setSelected(new Set(rangeOf(walkable, anchor.current, row.path)));
    else { setSelected(new Set([row.path])); anchor.current = row.path; }
    // The selection is decided here; the row's focus handler must not decide it again.
    pressing.current = true;
    list.current?.querySelectorAll<HTMLElement>("[role=treeitem]")[i]?.focus();
    pressing.current = false;
  }
  function startRename(path: string) {
    if (!writable) return;
    setCreating(null);
    selectOnly(path);
    setRenaming(path);
  }
  function startCreate(dir: string, isFolder: boolean) {
    if (!writable) return;
    setRenaming(null);
    setQuery("");
    if (dir) void reveal(dir).then(() => setCreating({ dir, folder: isFolder }));
    else setCreating({ dir, folder: isFolder });
  }
  function pickUpload(dir: string) {
    uploadDir.current = dir;
    upload.current?.click();
  }
  async function send(files: File[], dir: string) {
    if (!files.length || !writable) return;
    setUploading(true);
    try {
      const made = await uploadInto(base, dir, files);
      if (dir) setTree((s) => openFolder(s, dir).tree);
      if (made.length) { setSelected(new Set(made)); setFocusKey(`${made[0]}:`); }
    } catch (e) { toast?.(errorText(e)); }
    finally { setUploading(false); if (upload.current) upload.current.value = ""; }
  }
  function reload() {
    if (tree[""]?.error) void load("");
    setGeneration((n) => n + 1);
  }
  const hooks: MenuHooks = {
    open: (item) => { const row = rows.find((r) => r.path === item.path && r.line === undefined); if (row) open(row, true); else onOpen?.({ base, path: item.path }); },
    openFolder: onOpenFolder ? (path) => onOpenFolder({ base, path }) : undefined,
    openBeside: onOpenBeside ? (item) => onOpenBeside({ base, path: item.path }) : undefined,
    rename: startRename,
    create: startCreate,
    upload: pickUpload,
    refresh: reload,
    collapse: () => { setTree((s) => collapseAll(s)); setQuery(""); },
  };
  function pick(id: string) {
    setFolder(id);
    setQuery("");
    setSelected(new Set());
    setFocusKey("");
  }
  async function copyWhere() {
    if (!where) return;
    if (!await copy(where, "where")) toast?.(t("svc.copyfail"));
  }
  function onKey(e: React.KeyboardEvent) {
    if ((e.target as HTMLElement).closest(".explorer-actions, input")) return;
    if ((e.ctrlKey || e.metaKey) && !e.shiftKey && e.key.toLowerCase() === "z") { e.preventDefault(); undoLast(); return; }
    if (fileKeys(e, base, pane, items, folderPath, { ...hooks, selectAll: () => setSelected(new Set(walkable.map((r) => r.path))) })) { e.preventDefault(); return; }
    if (e.key === "Enter" && rows[index] && !rows[index].dir) { e.preventDefault(); open(rows[index], true); return; }
    if (e.key === " " && rows[index] && !rows[index].dir) { e.preventDefault(); open(rows[index]); return; }
    if (e.shiftKey && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
      e.preventDefault();
      let j = index + (e.key === "ArrowDown" ? 1 : -1);
      while (rows[j] && (rows[j].line !== undefined || rows[j].creating)) j += e.key === "ArrowDown" ? 1 : -1;
      focusAt(j, true);
      return;
    }
    const move = keyMove(rows, index, e.key);
    if (move) {
      e.preventDefault();
      focusAt(move.index);
      if (move.do === "open") open(rows[move.index]);
      else if (move.do) toggle(rows[move.index]);
    } else if (e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey) {
      e.preventDefault();
      prefix.current = { text: Date.now() - prefix.current.at < 700 ? prefix.current.text + e.key : e.key, at: Date.now() };
      focusAt(typeAhead(rows, index, prefix.current.text));
    }
  }
  function onRowClick(e: React.MouseEvent, row: ViewRow) {
    pressing.current = false;
    if ((e.target as HTMLElement).closest("input, .explorer-name-error")) return;
    if ((e.target as HTMLElement).closest(".explorer-row-more")) {
      e.stopPropagation();
      const chosenItems = selected.has(row.path) ? items : [{ path: row.path, dir: row.dir }];
      if (!selected.has(row.path)) selectOnly(row.path);
      const rect = (e.target as HTMLElement).closest(".explorer-row-more")!.getBoundingClientRect();
      openContextMenu({ x: rect.left, y: rect.bottom + 4, items: itemMenu(base, pane, chosenItems, hooks), owner: list.current! });
      return;
    }
    if (row.line !== undefined) { open(row); return; }
    if ((e.target as HTMLElement).closest(".tree-chevron") && row.dir && !query) { selectOnly(row.path); toggle(row); return; }
    if (e.ctrlKey || e.metaKey) {
      setSelected((s) => { const next = new Set(s); if (next.has(row.path)) next.delete(row.path); else next.add(row.path); return next; });
      setFocusKey(keyOf(row));
      anchor.current = row.path;
    } else if (e.shiftKey && anchor.current) {
      setSelected(new Set(rangeOf(walkable, anchor.current, row.path)));
      setFocusKey(keyOf(row));
    } else open(row);
  }
  function onRowDoubleClick(e: React.MouseEvent, row: ViewRow) {
    if ((e.target as HTMLElement).closest("input, .tree-chevron, .explorer-row-more") || row.line !== undefined) return;
    if (row.dir) {
      // The first click of the two opened or closed it; the double click means "show me this folder".
      setTree((s) => openFolder(s, row.path).tree);
      if (!current.current[row.path]?.entries) void load(row.path);
      onOpenFolder?.({ base, path: row.path });
    } else if (onOpen) onOpen(source(row));
  }
  function onContextMenu(e: React.MouseEvent) {
    if ((e.target as HTMLElement).closest("input")) return;
    e.preventDefault();
    const rowEl = (e.target as HTMLElement).closest<HTMLElement>("[role=treeitem]");
    const row = rowEl ? rows[Number(rowEl.dataset.index)] : null;
    if (!row || row.creating) {
      setSelected(new Set());
      openContextMenu({ x: e.clientX, y: e.clientY, items: folderMenu(base, pane, "", hooks), owner: list.current! });
      return;
    }
    const chosenItems = selected.has(row.path) ? items : [{ path: row.path, dir: row.dir }];
    if (!selected.has(row.path)) selectOnly(row.path, row.line);
    openContextMenu({ x: e.clientX, y: e.clientY, items: itemMenu(base, pane, chosenItems, hooks), owner: list.current! });
  }

  // ── dragging rows, and files from the desktop ──
  function onDragStart(e: React.DragEvent, row: ViewRow) {
    const paths = selected.has(row.path) ? [...selected] : [row.path];
    if (!selected.has(row.path)) selectOnly(row.path);
    const carried = { base, paths, mention: mentionOf(pane, paths) };
    setDragging(carried);
    e.dataTransfer.effectAllowed = "copyMove";
    e.dataTransfer.setData(DRAG_TYPE, JSON.stringify(carried));
    // Plain text is what a text field takes: dropped into the composer, the files become @-mentions.
    e.dataTransfer.setData("text/plain", `${carried.mention} `);
  }
  function dropDir(target: EventTarget): { dir: string; row: ViewRow | null } {
    const rowEl = (target as HTMLElement).closest?.<HTMLElement>("[role=treeitem]");
    const row = rowEl ? rows[Number(rowEl.dataset.index)] ?? null : null;
    if (!row || row.creating || row.line !== undefined) return { dir: "", row: null };
    return { dir: row.dir && !row.found ? row.path : parentOf(row.path), row };
  }
  function endDrag() {
    if (hover.current) window.clearTimeout(hover.current.timer);
    hover.current = null;
    setDropAt(null);
  }
  function onDragOver(e: React.DragEvent) {
    const carried = dragging();
    const files = !carried && carriesFiles(e.dataTransfer);
    if (!files && (!carried || carried.base !== base)) return;
    const { dir, row } = dropDir(e.target);
    if (files ? !writable : !writable || carried!.paths.some((p) => intoItself(p, dir))) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = files || e.ctrlKey || e.altKey ? "copy" : "move";
    if (dropAt !== dir) setDropAt(dir);
    if (row?.dir && !row.open && !row.found && hover.current?.dir !== row.path) {
      if (hover.current) window.clearTimeout(hover.current.timer);
      hover.current = { dir: row.path, timer: window.setTimeout(() => toggle(row), OPEN_ON_HOVER_MS) };
    }
  }
  function onDrop(e: React.DragEvent) {
    const carried = dragging();
    const files = !carried && carriesFiles(e.dataTransfer) ? Array.from(e.dataTransfer.files) : [];
    if (!files.length && (!carried || carried.base !== base)) return;
    e.preventDefault();
    const { dir } = dropDir(e.target);
    endDrag();
    setDragging(null);
    if (files.length) void send(files, dir);
    else void transfer(base, carried!.paths, dir, e.ctrlKey || e.altKey, platform).then((done) => { if (done.length) { setSelected(new Set(done)); setFocusKey(`${done[0]}:`); } });
  }

  const folderItems: MenuItem[] = folders.map((f) => ({
    label: folderName(f),
    icon: f.id === (folder || home) ? "check" : "folder",
    hint: f.path,
    aside: <><EnvPill env={f.env === "host" ? "host" : "container"} tiny />{!f.writable && <span className="chip explorer-readonly">{t("project.readonly.short")}</span>}</>,
    onSelect: () => pick(f.id),
  }));
  const [whereHead, whereTail] = splitPath(where);
  const writtenHere = (path: string) => athome && written.includes(path);
  const siblingsOf = (dir: string) => (tree[dir]?.entries ?? []).map((e) => e.name);
  const statusParts = chosen ? chosen.path.split("/") : [];
  const many = items.length > 1;
  return (
    <div className="files explorer">
      <div className="explorer-head">
        <Icon name="folder" size={14} />
        {/* The real path, its middle given up first on a narrow panel: the last part is the folder's
            own name, the one thing the reader checks. The whole path is in the title and is what a
            press copies, since the visible text may be cut. */}
        {where
          ? <button className="explorer-where" title={where} aria-label={t("explorer.where.copy", { path: where })} onClick={() => void copyWhere()}>
            <span className="explorer-where-head">{whereHead}</span><span className="explorer-where-tail">{whereTail}</span>
            {copied === "where" && <Icon name="check" size={12} />}
          </button>
          : <span className="explorer-where">{shown ? folderName(shown) : t("panel.tab.files")}</span>}
        {folders.length > 1 && <OverflowMenu className="explorer-switch" small icon="chevron" label={t("explorer.folder")} items={folderItems} />}
        {shownEnv && <EnvPill env={shownEnv === "host" ? "host" : "container"} tiny />}
        {shown && !shown.writable && <span className="chip explorer-readonly" title={t("explorer.folder.readonly.title")}><Icon name="lock" size={12} />{t("project.readonly.short")}</span>}
        <span className="grow" />
        {writable && <>
          <button className="iconbtn small" aria-label={t("files.newfile")} title={t("files.newfile")} onClick={() => startCreate(folderPath, false)}><Icon name="file" size={15} /></button>
          <button className="iconbtn small" aria-label={t("files.newfolder")} title={t("files.newfolder")} onClick={() => startCreate(folderPath, true)}><Icon name="folderplus" size={15} /></button>
          <input ref={upload} type="file" multiple hidden onChange={(e) => void send(Array.from(e.target.files ?? []), uploadDir.current)} />
          <button className="iconbtn small" disabled={uploading} aria-label={t("session.files.upload")} title={t("explorer.upload.title")} onClick={() => pickUpload(folderPath)}><Icon name="up" size={16} /></button>
        </>}
        <OverflowMenu className="explorer-more" small label={t("explorer.tools")} items={[
          { label: t("explorer.hidden"), checked: showHidden, onSelect: () => setShowHidden((v) => !v) },
          { label: t("panel.reload"), icon: "reload", onSelect: reload },
          { label: t("explorer.collapse"), icon: "compact", onSelect: hooks.collapse! },
          ...(pane.reveal ? [{ label: pane.reveal.label, icon: "folder" as const, onSelect: () => pane.reveal!.run("") }] : []),
          ...(folders.length > 1 ? ["-" as const, ...folderItems] : []),
        ]} />
      </div>
      {uploading && <div className="preview-progress busy" role="progressbar" aria-label={t("session.files.uploading")}><i /></div>}
      <div className={`explorer-filter ${query ? "filled" : ""}`}>
        <Icon name="search" size={14} />
        <input type="search" aria-label={t("explorer.filter")} placeholder={t("explorer.filter")} value={query} onChange={(e) => setQuery(e.target.value)} />
        <span className="explorer-mode" role="radiogroup" aria-label={t("explorer.mode")}>
          {(["name", "content"] as SearchMode[]).map((m) => <button key={m} type="button" role="radio" aria-checked={mode === m} className={mode === m ? "on" : ""} onClick={() => setMode(m)}>{t(m === "name" ? "explorer.mode.names" : "explorer.mode.text")}</button>)}
        </span>
      </div>
      {query.trim() && !search.busy && (grepHits.length > 0 || search.note) && <div className="explorer-note" role="status">
        {grepHits.length > 0 && <span>{plural("explorer.matches", grepHits.length, { files: plural("explorer.matches.files", matchFiles.length) })}</span>}
        {search.note && <span>{search.note}</span>}
      </div>}
      {tree[""]?.error && <div className="empty">{tree[""].error}</div>}
      {(query ? search.busy : !tree[""]?.entries && tree[""]?.loading) && <FileSkeleton />}
      <div className={`explorer-tree ${dropAt === "" ? "drop-root" : ""}`} role="tree" aria-label={t("panel.tab.files")} aria-multiselectable="true" ref={list} onKeyDown={onKey} onContextMenu={onContextMenu}
        onDragOver={onDragOver} onDrop={onDrop} onDragLeave={(e) => { if (!list.current?.contains(e.relatedTarget as Node)) endDrag(); }}
        onClick={(e) => { if (e.target === list.current) { setSelected(new Set()); setFocusKey(""); } }}>
        {rows.map((row, i) => {
          if (row.creating) return (
            <div key="new" className="filerow tree-row creating" style={{ paddingLeft: 4 + row.depth * 14 }} data-index={i}>
              <span className="tree-chevron" aria-hidden />
              <span className="explorer-icon">{row.dir ? <FolderGlyph /> : <Icon name="file" size={16} />}</span>
              <NameField initial="" placeholder={t(row.dir ? "files.newfolder.name" : "files.newfile.name")} siblings={siblingsOf(creating!.dir)} dir={row.dir} platform={platform}
                onCommit={async (name) => {
                  const dir = creating!.dir, path = join(dir, name), isFolder = creating!.folder;
                  setCreating(null);
                  if (await createItem(base, path, isFolder)) {
                    selectOnly(path);
                    if (!isFolder) onOpen?.({ base, path });
                  }
                  list.current?.focus();
                }}
                onCancel={() => { setCreating(null); list.current?.focus(); }} />
            </div>
          );
          const line = row.snippet !== undefined;
          const isOn = selected.has(row.path) && (line ? keyOf(row) === focusKey : true);
          const isRenaming = renaming === row.path && !line;
          const dim = row.hidden || row.ignored;
          return <div key={keyOf(row)} role="treeitem" data-index={i} aria-level={row.depth + 1} aria-expanded={row.dir ? row.open : row.count !== undefined ? true : undefined} aria-selected={isOn} aria-busy={row.loading} tabIndex={i === index ? 0 : -1}
            className={`filerow tree-row ${dim ? "dim" : ""} ${isOn ? "selected" : ""} ${keyOf(row) === focusKey ? "focused" : ""} ${line ? "grep-row" : ""} ${cut.has(row.path) ? "cut" : ""} ${dropAt !== null && dropAt === row.path && row.dir ? "drop" : ""}`}
            data-path={row.path} data-line={row.line} style={{ paddingLeft: line ? 30 : 4 + row.depth * 14, ["--depth" as string]: row.depth }}
            draggable={!line && !isRenaming} onDragStart={(e) => onDragStart(e, row)} onDragEnd={() => { setDragging(null); endDrag(); }}
            onMouseDown={() => { pressing.current = true; }}
            onFocus={() => {
              // The keyboard on a row chooses it, as it always did; a press is left to the click,
              // which knows whether Ctrl or Shift was held.
              if (pressing.current) { pressing.current = false; return; }
              setFocusKey(keyOf(row));
              if (!selected.has(row.path) || selected.size > 1) { setSelected(new Set([row.path])); anchor.current = row.path; }
            }} onClick={(e) => onRowClick(e, row)} onDoubleClick={(e) => onRowDoubleClick(e, row)} title={isRenaming || line ? undefined : row.path}>
            {line ? <>
              <span className="explorer-ln">{row.line}</span>
              <code className="grep-snippet">{markMatches(row.snippet!, query).map((part, k) => part.hit ? <mark key={k}>{part.text}</mark> : part.text)}</code>
            </> : <>
              {row.depth > 0 && <span className="tree-indent" aria-hidden />}
              <span className={`tree-chevron ${row.dir && row.open || row.count !== undefined ? "open" : ""}`} aria-hidden>{(row.dir || row.count !== undefined) && (row.loading ? "…" : <Icon name="chevron" size={12} />)}</span>
              <span className="explorer-icon" data-tint={row.dir ? "folder" : fileTint(row.name)}>{row.dir ? <FolderGlyph open={row.open && !row.found} /> : <Icon name={rowIcon(row.name)} size={16} />}</span>
              {isRenaming
                ? <NameField initial={row.name} self={row.name} siblings={siblingsOf(parentOf(row.path))} dir={row.dir} platform={platform}
                  onCommit={async (name) => { setRenaming(null); const to = await renameItem(base, row.path, name); if (to) selectOnly(to); list.current?.focus(); }}
                  onCancel={() => { setRenaming(null); list.current?.focus(); }} />
                : <span className="title"><FileName name={row.name} /></span>}
              {row.found && parentOf(row.path) && !isRenaming && <span className="explorer-loc">{parentOf(row.path)}</span>}
              {writtenHere(row.path) && <span className="written-badge" title={t("explorer.written")} aria-label={t("explorer.written")} />}
              {row.count !== undefined && <span className="explorer-count">{row.count}</span>}
              {!isRenaming && row.count === undefined && <span className="explorer-actions">
                {!row.dir && row.size > 0 && <span className="file-size">{fmtBytes(row.size)}</span>}
                <button type="button" className="iconbtn small explorer-row-more" tabIndex={-1} aria-label={t("explorer.row.menu", { name: row.name })} title={t("explorer.row.menu", { name: row.name })}><Icon name="more" size={15} /></button>
              </span>}
            </>}
            {row.error && <span className="tree-error" title={row.error}>!</span>}
          </div>;
        })}
      </div>
      {!rows.length && !search.busy && tree[""]?.entries && <div className="empty">{t("session.files.empty")}</div>}
      {(chosen || held) && <div className="explorer-status">
        {/* Where the selected file sits, each folder of it a way back to that folder in the tree: what
            the breadcrumbs above the tree did, moved under it so the tree starts at the top. */}
        {many ? <span className="explorer-status-path">{t("files.selected", { n: items.length })}</span>
          : chosen ? <span className="explorer-status-path" title={chosen.path}>
            {statusParts.map((part, k) => <span key={k}>{k > 0 && "/"}{k < statusParts.length - 1
              ? <button type="button" onClick={() => void reveal(statusParts.slice(0, k + 1).join("/"))}>{part}</button>
              : <b>{part}{chosen.line ? `:${chosen.line}` : ""}</b>}</span>)}
          </span> : <span className="explorer-status-path" />}
        {held && held.base === base && <span className="explorer-status-clip" title={t("files.clip.clear")}><Icon name={held.mode === "cut" ? "cut" : "copy"} size={12} />{t("files.clip", { n: held.paths.length })}</span>}
        {!many && chosen && !chosen.dir && chosen.size > 0 && <span className="explorer-status-size">{fmtBytes(chosen.size)}</span>}
        {!many && chosen && writtenHere(chosen.path) && <span className="explorer-status-written">{t("explorer.written.run")}</span>}
      </div>}
    </div>
  );
}

/**
 * A name typed in place: a rename in its row, or a new file's name under its folder. The name without
 * its extension is selected, so typing replaces the name and keeps the type. What is wrong with the
 * name is said under the field as it is typed; Enter with a problem does nothing, Escape gives up,
 * and leaving the field keeps a good name and drops a bad one.
 */
export function NameField({ initial, self, siblings, dir, platform, placeholder, onCommit, onCancel }: { initial: string; self?: string; siblings: readonly string[]; dir: boolean; platform?: RevealPlatform; placeholder?: string; onCommit: (name: string) => void; onCancel: () => void }) {
  const [value, setValue] = useState(initial);
  const field = useRef<HTMLInputElement>(null);
  const done = useRef(false);
  useEffect(() => {
    const el = field.current;
    if (!el) return;
    el.focus({ preventScroll: true });
    el.setSelectionRange(0, stemLength(initial, dir));
    el.scrollIntoView?.({ block: "nearest" });
  }, [initial, dir]);
  const name = value.trim();
  const problem = name && name !== self ? nameProblem(name, siblings, { self, platform }) : null;
  function finish(keep: boolean) {
    if (done.current) return;
    done.current = true;
    if (keep && name && !problem && name !== self) onCommit(name);
    else onCancel();
  }
  return <>
    <input ref={field} className={`explorer-name ${problem ? "bad" : ""}`} value={value} placeholder={placeholder} spellCheck={false} autoComplete="off" aria-invalid={!!problem} aria-label={placeholder ?? t("files.rename")}
      onChange={(e) => setValue(e.target.value)} onClick={(e) => e.stopPropagation()} onDoubleClick={(e) => e.stopPropagation()}
      onKeyDown={(e) => {
        e.stopPropagation();
        if (e.key === "Enter") { e.preventDefault(); if (!problem) finish(true); }
        else if (e.key === "Escape") { e.preventDefault(); finish(false); }
      }}
      onBlur={() => finish(!problem)} />
    {problem && <span className="explorer-name-error" role="alert">{problem}</span>}
  </>;
}
