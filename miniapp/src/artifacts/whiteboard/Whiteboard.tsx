// A whiteboard open in the artifact viewer: its board.json drawn as a board the operator edits in place.
//
// What the operator does is kept as operations on single items (ops.ts) and saved as a new version of
// board.json, written whole, with the version it was based on. A save the host refuses because the
// board moved on meanwhile (the agent wrote it: 409) is not a dead end: the viewer reads the live board,
// puts its unsaved operations back on top of it and saves again, so the agent's cards and the
// operator's drag both stay. A newer version arriving while the operator is typing in a card or
// dragging one is held until they stop, so nothing is swapped out from under a half-typed edit.
//
// An older version shown from the versions drawer is the same board, read only.

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, ApiError } from "../../api";
import { Icon } from "../../icons";
import { t } from "../../i18n";
import { latinKey } from "../../navigation";
import { invalidate } from "../../store";
import { errorText } from "../../ui";
import { useMedia } from "../../ui/index";
import { Button } from "../../ui/primitives";
import type { Version } from "../model";
import { Board, type BoardAsset } from "./Board";
import { Embed } from "./Embed";
import { emptyDoc, readBoard, writeBoard, type CanvasDoc, type CanvasNode } from "./model";
import { UndoStack, applyOps, compact, rebase, type Op } from "./ops";
import "./whiteboard.css";

export const BOARD_FILE = "board.json";
const SAVE_DELAY_MS = 600;
const RETRY_MS = 5000;
/** Refusals in a row after which the viewer stops replaying and says so: the agent writing the board
 *  many times a second would otherwise keep the two in a loop. */
const CONFLICTS_MAX = 4;

type Status = "saved" | "editing" | "saving" | "offline" | "failed";
type Asset = { id: string; name: string; content_type: string };

function unreachable(error: unknown): boolean {
  return !(error instanceof ApiError) || error.status >= 500;
}

function conflicted(error: unknown): boolean {
  return error instanceof ApiError && error.status === 409 && error.data.error === "conflict";
}

/** board.json of version `n` (the live one when null), with the version it is. Version 0, or a version
 *  without the file, is an empty board. */
export async function readVersion(id: string, n: number | null): Promise<{ doc: CanvasDoc; version: number }> {
  const path = `/api/artifacts/${encodeURIComponent(id)}`;
  const detail = await api.get<{ version: Version }>(n === null ? path : `${path}?version=${n}`);
  const version = detail.version.n;
  if (!version || !(detail.version.files ?? []).some((file) => file.path === BOARD_FILE)) return { doc: emptyDoc(), version };
  const text = await api.getText(`${path}/file/${BOARD_FILE}?version=${version}`);
  return { doc: readBoard(text), version };
}

export type WhiteboardProps = {
  id: string;
  title: string;
  /** The version the viewer has: the live one, which the board follows, or an older one shown read only. */
  version: number;
  readOnly?: boolean;
  /** Drawn in a column as narrow as the chat's panel. */
  column?: boolean;
  toast: (message: string) => void;
};

export function Whiteboard({ id, title, version, readOnly = false, column = false, toast }: WhiteboardProps) {
  const [first, setFirst] = useState<{ doc: CanvasDoc; version: number } | null>(null);
  const [failure, setFailure] = useState("");
  // The live board is read once here and followed by the editor after; only an older version shown
  // read only is read again when another one is picked.
  const wanted = readOnly ? version : null;
  useEffect(() => {
    let active = true;
    setFirst(null);
    setFailure("");
    readVersion(id, wanted).then((found) => { if (active) setFirst(found); }).catch((error) => { if (active) setFailure(errorText(error)); });
    return () => { active = false; };
  }, [id, wanted]);
  if (!first) return <div className="wb-viewer af-loading" role={failure ? "alert" : "status"}>{failure || t("common.loading")}</div>;
  return <Editor key={`${id}:${readOnly ? first.version : "live"}`} id={id} title={title} initial={first} shownVersion={version} readOnly={readOnly} column={column} toast={toast} />;
}

function Editor({ id, title, initial, shownVersion, readOnly, column, toast }: { id: string; title: string; initial: { doc: CanvasDoc; version: number }; shownVersion: number; readOnly: boolean; column: boolean; toast: (message: string) => void }) {
  const phone = useMedia("(max-width: 1023px)");
  const [doc, setDoc] = useState<CanvasDoc>(initial.doc);
  const [status, setStatus] = useState<Status>("saved");
  const [undoState, setUndoState] = useState({ undo: false, redo: false });
  // What the host last confirmed, and the operations made on top of it: in flight, and waiting.
  const server = useRef(initial);
  const inflight = useRef<Op[] | null>(null);
  const pending = useRef<Op[]>([]);
  const docRef = useRef(doc);
  docRef.current = doc;
  const undo = useRef(new UndoStack());
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const busy = useRef(false);
  const conflicts = useRef(0);

  const flushRef = useRef<() => Promise<void>>(async () => undefined);

  const refreshUndo = () => setUndoState({ undo: undo.current.canUndo, redo: undo.current.canRedo });

  /** The board the operator sees: the host's, with every operation it has not confirmed on top. */
  const rebuild = useCallback(() => {
    setDoc(rebase(server.current.doc, [...(inflight.current ?? []), ...pending.current]));
  }, []);

  const schedule = useCallback((delay: number) => {
    if (timer.current) clearTimeout(timer.current);
    timer.current = setTimeout(() => void flushRef.current(), delay);
  }, []);

  const flush = useCallback(async () => {
    if (timer.current) clearTimeout(timer.current);
    if (readOnly || inflight.current || !pending.current.length) return;
    const batch = compact(pending.current);
    inflight.current = batch;
    pending.current = [];
    const next = applyOps(server.current.doc, batch);
    setStatus("saving");
    try {
      const result = await api.post<{ version: Version }>(`/api/artifacts/${encodeURIComponent(id)}/publish`, {
        base_version: server.current.version,
        files: { [BOARD_FILE]: writeBoard(next) },
      });
      server.current = { doc: next, version: result.version.n };
      inflight.current = null;
      conflicts.current = 0;
      invalidate("/api/artifacts");
      if (pending.current.length) {
        setStatus("editing");
        schedule(SAVE_DELAY_MS);
      } else setStatus("saved");
    } catch (error) {
      pending.current = [...batch, ...pending.current];
      inflight.current = null;
      if (conflicted(error) && conflicts.current < CONFLICTS_MAX) {
        // The board moved on since this window's base: read it as it is now and replay what this
        // window has not saved over it, then save that.
        conflicts.current += 1;
        try {
          server.current = await readVersion(id, null);
          rebuild();
          schedule(0);
        } catch (reading) {
          setStatus("offline");
          if (unreachable(reading)) schedule(RETRY_MS);
        }
      } else if (conflicted(error)) {
        setStatus("failed");
      } else if (unreachable(error)) {
        // Kept, not lost: the work stays queued and goes out with the next attempt.
        setStatus("offline");
        schedule(RETRY_MS);
      } else {
        // Refused as invalid: the batch cannot be saved as it is, and keeping it would refuse every
        // later save too. The board goes back to what the host has.
        pending.current = [];
        rebuild();
        setStatus("saved");
        toast(errorText(error));
      }
    }
  }, [id, readOnly, rebuild, schedule, toast]);
  flushRef.current = flush;

  const queue = useCallback((ops: Op[]) => {
    pending.current = [...pending.current, ...ops];
    setDoc((current) => applyOps(current, ops));
    setStatus("editing");
    schedule(SAVE_DELAY_MS);
  }, [schedule]);

  const onOps = useCallback((ops: Op[]) => {
    undo.current.record(docRef.current, ops);
    refreshUndo();
    queue(ops);
  }, [queue]);

  const replay = useCallback((ops: Op[] | null) => {
    refreshUndo();
    if (ops?.length) queue(ops);
  }, [queue]);

  const onUndo = useCallback(() => replay(undo.current.undo(docRef.current)), [replay]);
  const onRedo = useCallback(() => replay(undo.current.redo(docRef.current)), [replay]);

  /** Take the live board in, when nothing of this window's is waiting and the operator is not in the
   *  middle of something; a save of ours settles a newer version itself (409, then replay). */
  const pull = useCallback(async () => {
    if (readOnly || busy.current || inflight.current || pending.current.length) return;
    try {
      const latest = await readVersion(id, null);
      if (busy.current || inflight.current || pending.current.length || latest.version <= server.current.version) return;
      server.current = latest;
      rebuild();
    } catch { /* the viewer says when the artifact is gone; the next change tries again */ }
  }, [id, readOnly, rebuild]);

  // The viewer hands down each live version it hears of: the agent's, or the one this window just
  // wrote, which is already the board on screen and is not read again.
  useEffect(() => {
    if (!readOnly && shownVersion > server.current.version) void pull();
  }, [readOnly, shownVersion, pull]);

  const onBusy = useCallback((now: boolean) => {
    busy.current = now;
    if (!now) window.setTimeout(() => void pull(), 0);
  }, [pull]);

  useEffect(() => {
    if (readOnly) return;
    const onKey = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && latinKey(event) === "s") {
        event.preventDefault();
        void flushRef.current();
      }
    };
    const onLeave = (event: BeforeUnloadEvent) => { if (pending.current.length || inflight.current) event.preventDefault(); };
    const onOnline = () => { if (pending.current.length) void flushRef.current(); };
    window.addEventListener("keydown", onKey);
    window.addEventListener("beforeunload", onLeave);
    window.addEventListener("online", onOnline);
    return () => {
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("beforeunload", onLeave);
      window.removeEventListener("online", onOnline);
      // Leaving with work still waiting for its timer: send it now rather than drop it.
      if (pending.current.length) void flushRef.current();
      if (timer.current) clearTimeout(timer.current);
    };
  }, [readOnly]);

  const assets = useAssets(id);
  const asset = useCallback((assetId: string) => assets.get(assetId) ?? null, [assets]);
  const renderEmbed = useCallback((node: CanvasNode, near: boolean) => <Embed node={node} near={near} />, []);

  const statusIcon = status === "saved" ? "check" : status === "failed" || status === "offline" ? "alert" : "dot";
  return (
    <div className="wb-viewer" data-whiteboard={id}>
      <Board
        doc={doc}
        label={title}
        readOnly={readOnly}
        asset={asset}
        onOps={onOps}
        onUndo={onUndo}
        onRedo={onRedo}
        canUndo={undoState.undo}
        canRedo={undoState.redo}
        compact={phone}
        placement={column ? "column" : "page"}
        onBusy={onBusy}
        renderEmbed={renderEmbed}
      />
      {!readOnly && (
        <div className={`wb-status ${status}`} role="status" data-status={status}>
          <Icon name={statusIcon} size={14} />
          <span>{t(`whiteboard.status.${status}`)}</span>
          {status === "failed" && (
            <Button size="sm" onClick={() => { conflicts.current = 0; void flush(); }}>{t("common.retry")}</Button>
          )}
        </div>
      )}
    </div>
  );
}

/** The whiteboard's assets by id: what a file node `_blob/<id>` shows, read from the app's own origin. */
function useAssets(id: string): Map<string, BoardAsset> {
  const [list, setList] = useState<Asset[]>([]);
  useEffect(() => {
    let active = true;
    api.get<{ assets: Asset[] }>(`/api/artifacts/${encodeURIComponent(id)}/assets`).then((answer) => { if (active) setList(Array.isArray(answer.assets) ? answer.assets : []); }).catch(() => undefined);
    return () => { active = false; };
  }, [id]);
  return useMemo(() => new Map(list.map((item) => [item.id, {
    name: item.name,
    url: `/api/artifacts/${encodeURIComponent(id)}/assets/${encodeURIComponent(item.id)}`,
    image: /^image\//.test(item.content_type),
  }])), [id, list]);
}
