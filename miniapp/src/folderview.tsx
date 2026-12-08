// A folder opened as a tab, the way a file manager's window shows one: its files as a table with the
// columns a reader sorts by (name, when it changed, what kind it is, how big), or as icons with the
// pictures drawn small. A double click walks into a folder or opens a file; Backspace goes up. The
// commands, the keys and the dragging are the tree's own (filemenu.tsx, fileops.ts), so a file is
// handled the same wherever it is seen.

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "./api";
import { Icon } from "./icons";
import { FileName, downloadHref, previewKind } from "./preview";
import { errorText, fmtBytes } from "./ui";
import { plural, t } from "./i18n";
import { type Entry, isHidden, isIgnored, join, parentOf, rangeOf } from "./explorer";
import { DRAG_TYPE, createItem, dragging, intoItself, renameItem, setDragging, transfer, undoLast, uploadInto, watchChanges, watchClipboard, clipboard } from "./fileops";
import { FolderGlyph, type Item, type MenuHooks, fileKeys, fileTint, folderMenu, itemMenu, mentionOf, rowIcon, usePaneInfo } from "./filemenu";
import { NameField } from "./explorerpanel";
import { openContextMenu } from "./ui/context-menu";
import { carriesFiles } from "./filedrop";
import { FileSkeleton } from "./feedback";
import "./folderview.css";

type Sort = { key: "name" | "date" | "type" | "size"; dir: 1 | -1 };
const VIEW_KEY = "daedalus.folderview.mode";

function readMode(): "table" | "icons" {
  try { return localStorage.getItem(VIEW_KEY) === "icons" ? "icons" : "table"; } catch { return "table"; }
}

/** What a file is, in words, for the Type column. */
export function kindLabel(entry: Pick<Entry, "name" | "dir">): string {
  if (entry.dir) return t("folderview.kind.folder");
  const kind = previewKind(entry.name);
  if (kind !== "other" && kind !== "text") return t(`folderview.kind.${kind}`);
  const ext = /\.([^.]+)$/.exec(entry.name)?.[1];
  return ext ? t("folderview.kind.ext", { ext: ext.toUpperCase() }) : t("folderview.kind.file");
}

/** The entries in the order asked for, folders first as everywhere else in the app. */
export function sortEntries(entries: Entry[], sort: Sort): Entry[] {
  const byName = (a: Entry, b: Entry) => a.name.localeCompare(b.name, undefined, { sensitivity: "base", numeric: true });
  return [...entries].sort((a, b) => {
    if (a.dir !== b.dir) return a.dir ? -1 : 1;
    const d = sort.dir;
    if (sort.key === "date") return d * (a.mtime - b.mtime) || byName(a, b);
    if (sort.key === "size") return d * ((a.size || 0) - (b.size || 0)) || byName(a, b);
    if (sort.key === "type") return d * kindLabel(a).localeCompare(kindLabel(b)) || byName(a, b);
    return d * byName(a, b);
  });
}

function when(mtime: number): string {
  if (!mtime) return "";
  const date = new Date(mtime * 1000);
  const today = new Date();
  const same = date.toDateString() === today.toDateString();
  return same ? date.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" }) : date.toLocaleDateString(undefined, { day: "numeric", month: "short", year: date.getFullYear() === today.getFullYear() ? undefined : "numeric" });
}

export function FolderView({ base, path, onOpen, onNavigate }: { base: string; path: string; onOpen: (src: { base: string; path: string }) => void; onNavigate: (path: string) => void }) {
  const pane = usePaneInfo(base);
  const [entries, setEntries] = useState<Entry[] | null>(null);
  const [error, setError] = useState("");
  const [mode, setMode] = useState(readMode);
  const [sort, setSort] = useState<Sort>({ key: "name", dir: 1 });
  const [showHidden, setShowHidden] = useState(false);
  const [selected, setSelected] = useState<Set<string>>(() => new Set());
  const anchor = useRef("");
  const [renaming, setRenaming] = useState<string | null>(null);
  const [creating, setCreating] = useState<boolean | null>(null);
  const [dropAt, setDropAt] = useState<string | null>(null);
  const [, setClipSeen] = useState(0);
  const box = useRef<HTMLDivElement>(null);
  const upload = useRef<HTMLInputElement>(null);
  const uploadDir = useRef(path);

  const load = useCallback(async () => {
    try {
      const data = await api.get<{ kind: string; entries?: Entry[] }>(`${base}/files?path=${encodeURIComponent(path)}`);
      if (data.kind !== "dir") throw new Error(t("explorer.notfolder"));
      setEntries(data.entries ?? []);
      setError("");
    } catch (e) {
      setError(errorText(e));
      setEntries([]);
    }
  }, [base, path]);
  useEffect(() => {
    setEntries(null);
    setSelected(new Set());
    void load();
  }, [load]);
  useEffect(() => watchClipboard(() => setClipSeen((n) => n + 1)), []);
  useEffect(() => watchChanges((change) => {
    if (change.base !== base) return;
    if (change.dirs.includes(path) || change.moved.some(([from, to]) => parentOf(from) === path || parentOf(to) === path)) void load();
    setSelected((s) => new Set([...s].map((p) => change.moved.find(([from]) => from === p)?.[1] ?? p).filter((p) => !change.removed.includes(p))));
  }), [base, path, load]);
  useEffect(() => { try { localStorage.setItem(VIEW_KEY, mode); } catch { /* the choice lasts for the visit */ } }, [mode]);

  const shown = useMemo(() => sortEntries((entries ?? []).filter((e) => showHidden || !(isHidden(e.name) || isIgnored(e.name) || e.ignored)), sort), [entries, sort, showHidden]);
  const rows = shown.map((e) => ({ ...e, path: join(path, e.name) }));
  const items: Item[] = rows.filter((r) => selected.has(r.path)).map((r) => ({ path: r.path, dir: r.dir }));
  const held = clipboard();
  const cut = new Set(held?.mode === "cut" && held.base === base ? held.paths : []);
  const can = !!pane?.writable;

  const hooks: MenuHooks = {
    open: (item) => (item.dir ? onNavigate(item.path) : onOpen({ base, path: item.path })),
    rename: (p) => { if (can) { setCreating(null); setSelected(new Set([p])); setRenaming(p); } },
    create: (dir, folder) => { if (!can) return; if (dir !== path) onNavigate(dir); else { setRenaming(null); setCreating(folder); } },
    upload: (dir) => { uploadDir.current = dir; upload.current?.click(); },
    refresh: () => void load(),
  };
  function select(e: React.MouseEvent, p: string) {
    if (e.ctrlKey || e.metaKey) setSelected((s) => { const next = new Set(s); if (next.has(p)) next.delete(p); else next.add(p); return next; });
    else if (e.shiftKey && anchor.current) setSelected(new Set(rangeOf(rows, anchor.current, p)));
    else setSelected(new Set([p]));
    if (!e.shiftKey) anchor.current = p;
  }
  function onKey(e: React.KeyboardEvent) {
    if ((e.target as HTMLElement).closest("input")) return;
    if ((e.ctrlKey || e.metaKey) && !e.shiftKey && e.key.toLowerCase() === "z") { e.preventDefault(); undoLast(); return; }
    if (fileKeys(e, base, pane, items, path, { ...hooks, selectAll: () => setSelected(new Set(rows.map((r) => r.path))) })) { e.preventDefault(); return; }
    if (e.key === "Backspace" && path) { e.preventDefault(); onNavigate(parentOf(path)); return; }
    const at = rows.findIndex((r) => r.path === anchor.current);
    if (e.key === "Enter" && rows[at]) { e.preventDefault(); hooks.open(rows[at]); return; }
    const columns = mode === "icons" ? Math.max(1, Math.floor((box.current?.querySelector(".fv-icons")?.clientWidth ?? 400) / 108)) : 1;
    const step = e.key === "ArrowDown" ? columns : e.key === "ArrowUp" ? -columns : mode === "icons" && e.key === "ArrowRight" ? 1 : mode === "icons" && e.key === "ArrowLeft" ? -1 : e.key === "Home" ? -Infinity : e.key === "End" ? Infinity : 0;
    if (!step || !rows.length) return;
    e.preventDefault();
    const next = Math.max(0, Math.min(rows.length - 1, at < 0 ? 0 : at + step));
    if (e.shiftKey && anchor.current) setSelected(new Set(rangeOf(rows, anchor.current, rows[next].path)));
    else { setSelected(new Set([rows[next].path])); anchor.current = rows[next].path; }
    box.current?.querySelector<HTMLElement>(`[data-path="${CSS.escape(rows[next].path)}"]`)?.scrollIntoView({ block: "nearest" });
  }
  function onContextMenu(e: React.MouseEvent) {
    if ((e.target as HTMLElement).closest("input")) return;
    e.preventDefault();
    const el = (e.target as HTMLElement).closest<HTMLElement>("[data-path]");
    const p = el?.dataset.path;
    if (!p) {
      setSelected(new Set());
      openContextMenu({ x: e.clientX, y: e.clientY, items: folderMenu(base, pane, path, hooks), owner: box.current! });
      return;
    }
    const row = rows.find((r) => r.path === p)!;
    const chosen = selected.has(p) ? items : [{ path: p, dir: row.dir }];
    if (!selected.has(p)) { setSelected(new Set([p])); anchor.current = p; }
    openContextMenu({ x: e.clientX, y: e.clientY, items: itemMenu(base, pane, chosen, hooks), owner: box.current! });
  }
  function onDragStart(e: React.DragEvent, p: string) {
    const paths = selected.has(p) ? [...selected] : [p];
    if (!selected.has(p)) setSelected(new Set([p]));
    const carried = { base, paths, mention: mentionOf(pane, paths) };
    setDragging(carried);
    e.dataTransfer.effectAllowed = "copyMove";
    e.dataTransfer.setData(DRAG_TYPE, JSON.stringify(carried));
    e.dataTransfer.setData("text/plain", `${carried.mention} `);
  }
  function target(e: React.DragEvent): string {
    const el = (e.target as HTMLElement).closest<HTMLElement>("[data-path]");
    const row = el ? rows.find((r) => r.path === el.dataset.path) : undefined;
    return row?.dir ? row.path : path;
  }
  function onDragOver(e: React.DragEvent) {
    const carried = dragging();
    const files = !carried && carriesFiles(e.dataTransfer);
    if (!files && (!carried || carried.base !== base)) return;
    const dir = target(e);
    if (!can || (carried && carried.paths.some((p) => intoItself(p, dir)))) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = files || e.ctrlKey || e.altKey ? "copy" : "move";
    if (dropAt !== dir) setDropAt(dir);
  }
  function onDrop(e: React.DragEvent) {
    const carried = dragging();
    const files = !carried && carriesFiles(e.dataTransfer) ? Array.from(e.dataTransfer.files) : [];
    if (!files.length && (!carried || carried.base !== base)) return;
    e.preventDefault();
    const dir = target(e);
    setDropAt(null);
    setDragging(null);
    if (files.length) void uploadInto(base, dir, files).catch((err) => openError(err));
    else void transfer(base, carried!.paths, dir, e.ctrlKey || e.altKey, pane?.platform);
  }
  function openError(err: unknown) { setError(errorText(err)); }
  function sortBy(key: Sort["key"]) {
    setSort((s) => ({ key, dir: s.key === key ? (s.dir === 1 ? -1 : 1) : key === "date" || key === "size" ? -1 : 1 }));
  }
  const nameOf = (row: Entry & { path: string }) => renaming === row.path
    ? <NameField initial={row.name} self={row.name} siblings={(entries ?? []).map((e) => e.name)} dir={row.dir} platform={pane?.platform}
      onCommit={async (name) => { setRenaming(null); const to = await renameItem(base, row.path, name); if (to) setSelected(new Set([to])); box.current?.focus(); }}
      onCancel={() => { setRenaming(null); box.current?.focus(); }} />
    : <span className="fv-name"><FileName name={row.name} /></span>;
  const glyph = (row: Entry & { path: string }, size: number) => row.dir ? <FolderGlyph size={size} /> : <span className="explorer-icon" data-tint={fileTint(row.name)} style={{ width: size, height: size }}><Icon name={rowIcon(row.name)} size={size} /></span>;
  const newField = creating !== null && (
    <NameField initial="" siblings={(entries ?? []).map((e) => e.name)} dir={creating} platform={pane?.platform} placeholder={t(creating ? "files.newfolder.name" : "files.newfile.name")}
      onCommit={async (name) => {
        const folder = creating, p = join(path, name);
        setCreating(null);
        if (await createItem(base, p, folder)) { setSelected(new Set([p])); if (!folder) onOpen({ base, path: p }); }
        box.current?.focus();
      }}
      onCancel={() => { setCreating(null); box.current?.focus(); }} />
  );
  const rowProps = (row: Entry & { path: string }) => ({
    "data-path": row.path,
    className: `fv-row ${selected.has(row.path) ? "selected" : ""} ${cut.has(row.path) ? "cut" : ""} ${isHidden(row.name) || row.ignored ? "dim" : ""} ${dropAt === row.path ? "drop" : ""}`,
    role: "row",
    "aria-selected": selected.has(row.path),
    draggable: renaming !== row.path,
    title: row.path,
    onClick: (e: React.MouseEvent) => { if (!(e.target as HTMLElement).closest("input")) select(e, row.path); },
    onDoubleClick: (e: React.MouseEvent) => { if (!(e.target as HTMLElement).closest("input")) hooks.open(row); },
    onDragStart: (e: React.DragEvent) => onDragStart(e, row.path),
    onDragEnd: () => { setDragging(null); setDropAt(null); },
  });
  const arrow = (key: Sort["key"]) => (sort.key === key ? <Icon name={sort.dir === 1 ? "up" : "down"} size={11} /> : null);
  return (
    <div className="folder-view">
      <div className="fv-bar">
        <button type="button" className="iconbtn small" disabled={!path} onClick={() => onNavigate(parentOf(path))} aria-label={t("folderview.up")} title={t("folderview.up")}><Icon name="up" size={15} /></button>
        <span className="fv-count">{entries ? plural("folderview.count", shown.length) : ""}</span>
        <span className="grow" />
        <button type="button" className={`iconbtn small ${showHidden ? "on" : ""}`} aria-pressed={showHidden} onClick={() => setShowHidden((v) => !v)} aria-label={t("explorer.hidden")} title={t("explorer.hidden")}><Icon name={showHidden ? "eye" : "eyeoff"} size={15} /></button>
        <span className="seg fv-mode" role="radiogroup" aria-label={t("folderview.mode")}>
          <button type="button" role="radio" aria-checked={mode === "table"} className={mode === "table" ? "on" : ""} onClick={() => setMode("table")} aria-label={t("folderview.table")} title={t("folderview.table")}><Icon name="list" size={14} /></button>
          <button type="button" role="radio" aria-checked={mode === "icons"} className={mode === "icons" ? "on" : ""} onClick={() => setMode("icons")} aria-label={t("folderview.icons")} title={t("folderview.icons")}><Icon name="grid" size={14} /></button>
        </span>
        {pane?.upload && <input ref={upload} type="file" multiple hidden onChange={(e) => { void uploadInto(base, uploadDir.current, Array.from(e.target.files ?? [])).catch(openError); e.target.value = ""; }} />}
      </div>
      {error && <div className="empty">{error}</div>}
      {!entries && <FileSkeleton />}
      <div ref={box} className={`fv-body ${dropAt === path ? "drop-root" : ""}`} tabIndex={0} role="grid" aria-multiselectable="true" aria-label={t("folderview.label", { name: path || "/" })}
        onKeyDown={onKey} onContextMenu={onContextMenu} onDragOver={onDragOver} onDrop={onDrop}
        onDragLeave={(e) => { if (!box.current?.contains(e.relatedTarget as Node)) setDropAt(null); }}
        onClick={(e) => { if (e.target === e.currentTarget) setSelected(new Set()); }}>
        {entries && (mode === "table" ? <>
          <div className="fv-head" role="row">
            <button type="button" onClick={() => sortBy("name")}>{t("folderview.col.name")}{arrow("name")}</button>
            <button type="button" onClick={() => sortBy("date")}>{t("folderview.col.date")}{arrow("date")}</button>
            <button type="button" onClick={() => sortBy("type")}>{t("folderview.col.type")}{arrow("type")}</button>
            <button type="button" className="r" onClick={() => sortBy("size")}>{t("folderview.col.size")}{arrow("size")}</button>
          </div>
          {newField && <div className="fv-row creating"><span className="fv-c1">{creating ? <FolderGlyph /> : <Icon name="file" size={16} />}{newField}</span></div>}
          {rows.map((row) => (
            <div key={row.path} {...rowProps(row)}>
              <span className="fv-c1">{glyph(row, 16)}{nameOf(row)}</span>
              <span className="fv-c">{when(row.mtime)}</span>
              <span className="fv-c">{kindLabel(row)}</span>
              <span className="fv-c r">{row.dir ? "" : fmtBytes(row.size)}</span>
            </div>
          ))}
        </> : <div className="fv-icons">
          {newField && <div className="fv-row creating"><span className="fv-thumb">{creating ? <FolderGlyph size={48} /> : <Icon name="file" size={40} />}</span>{newField}</div>}
          {rows.map((row) => (
            <div key={row.path} {...rowProps(row)}>
              <span className="fv-thumb">{!row.dir && previewKind(row.name) === "image" ? <img alt="" loading="lazy" src={downloadHref(base, row.path)} /> : glyph(row, row.dir ? 52 : 40)}</span>
              {nameOf(row)}
            </div>
          ))}
        </div>)}
        {entries && !rows.length && creating === null && <div className="empty">{t("folderview.empty")}</div>}
      </div>
    </div>
  );
}
