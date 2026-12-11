// A page of a canvas drawn still, at its own size, with nothing to press: what the host photographs
// for an export. The document is exactly as large as what it draws plus a margin, wherever the window
// ends, and every artboard is a frame asked to settle and say so, so the picture is taken of pages
// that finished drawing.
//
// The drawing is the canvas's own (Elements.tsx and the geometry), so an export shows what the
// operator sees; only the frame around it differs: no view to pan, no handles, no bars.

import { useCallback, useEffect, useLayoutEffect, useMemo, useReducer, useRef } from "react";
import { FRAME_SANDBOX } from "../bridge";
import { STRIP_H, bounds } from "../model";
import { boardName, viewOf, type RawDoc } from "./doc";
import { ArrowView, ElementView, type ElementEnv } from "./Elements";
import { pageItems, sceneOf } from "./geometry";

/** What the page reports once it is ready to be photographed. `boards` are the artboards' frames
 *  in the document's own pixels, each under the id of the node that wraps it. */
export type Composed = { total: number; missing: string[]; width: number; height: number; boards: { path: string; x: number; y: number; w: number; h: number; id: string }[] };

export type StaticCanvasProps = {
  doc: RawDoc;
  /** The design's page to draw; empty for a design that has none. */
  page: string;
  /** The artboards and elements to draw, by path and id; null for everything on the page. */
  only: readonly string[] | null;
  /** Where the artboards' files and the pictures load from, ending in a slash. */
  base: string;
  /** The files the version has: an artboard without its file is left out rather than drawn as an error. */
  files: readonly string[];
  onComposed: (report: Composed) => void;
};

const MARGIN = 48;
/** How long an artboard is given to say it has settled before the picture is taken without it. */
const PATIENCE_MS = 25_000;

export function StaticCanvas({ doc, page, only, base, files, onComposed }: StaticCanvasProps) {
  const design = useMemo(() => viewOf(doc), [doc]);
  const pageId = page || design.pages[0]?.id || null;
  const wanted = useMemo(() => (only ? new Set(only) : null), [only]);
  const sizes = useRef(new Map<string, { w: number; h: number }>());
  const [measure, remeasure] = useReducer((n: number) => n + 1, 0);
  const measured = useCallback((id: string, next: { w: number; h: number } | null) => {
    const kept = sizes.current.get(id);
    if (!next || (kept && Math.abs(kept.w - next.w) < 0.5 && Math.abs(kept.h - next.h) < 0.5)) return;
    sizes.current.set(id, next);
    remeasure();
  }, []);
  const env = useMemo<ElementEnv>(() => ({ assetUrl: (asset) => `${base}_blob/${encodeURIComponent(asset)}`, measured }), [base, measured]);
  const scene = useMemo(() => sceneOf(design, pageId, (id) => sizes.current.get(id) ?? null), [design, pageId, measure]); // eslint-disable-line react-hooks/exhaustive-deps
  const have = useMemo(() => new Set(files), [files]);
  const shown = useMemo(() => pageItems(scene).filter((id) => !wanted || wanted.has(id)), [scene, wanted]);
  const boards = design.boards.filter((board) => board.page === pageId && shown.includes(board.path) && have.has(board.path));
  const elements = design.elements.filter((element) => element.page === pageId && shown.includes(element.id));
  const stacking = new Map(design.order.map((id, index) => [id, index + 1]));
  // An artboard's name stands above it, so the drawing reaches that far up.
  const area = bounds([
    ...elements.flatMap((element) => { const box = scene.boxOf(element.id); return box ? [box] : []; }),
    ...boards.map((board) => ({ x: board.x, y: board.y - STRIP_H, w: board.w, h: board.h + STRIP_H })),
  ]) ?? { x: 0, y: 0, w: 320, h: 200 };
  const width = Math.ceil(area.w + MARGIN * 2);
  const height = Math.ceil(area.h + MARGIN * 2);
  const left = MARGIN - area.x;
  const top = MARGIN - area.y;
  const numbers = new Map(design.boards.filter((board) => board.page === pageId).map((board, index) => [board.path, index + 1]));

  // Every artboard is asked to settle (the runtime's capture: animations ended, pictures loaded)
  // and the report waits for each to answer, for the fonts, and for the words to be measured.
  const frames = useRef(new Map<string, HTMLIFrameElement>());
  const waiting = useRef<Set<string> | null>(null);
  const missing = useRef<string[]>([]);
  const reported = useRef(false);
  const latest = useRef({ width, height, boards, left, top });
  latest.current = { width, height, boards, left, top };
  const report = useCallback(() => {
    if (reported.current) return;
    reported.current = true;
    const now = latest.current;
    // Two frames on: the measured sizes have been drawn, so the size reported is the size on the page.
    requestAnimationFrame(() => requestAnimationFrame(() => {
      const last = latest.current;
      onComposed({
        total: now.boards.length,
        missing: [...missing.current, ...(waiting.current ?? [])],
        width: last.width,
        height: last.height,
        boards: last.boards.map((board, index) => ({ path: board.path, x: last.left + board.x, y: last.top + board.y, w: board.w, h: board.h, id: `dae-board-${index}` })),
      });
    }));
  }, [onComposed]);
  useEffect(() => {
    const pending = new Set(boards.map((board) => board.path));
    waiting.current = pending;
    let fontsReady = false;
    const settle = () => { if (fontsReady && !pending.size) report(); };
    const onMessage = (event: MessageEvent) => {
      const data = event.data as { dae?: number; type?: string; ready?: boolean } | null;
      if (!data || data.dae !== 1 || data.type !== "captured") return;
      const found = [...frames.current.entries()].find(([, frame]) => frame.contentWindow === event.source);
      if (!found || !pending.has(found[0])) return;
      if (!data.ready) missing.current.push(found[0]);
      pending.delete(found[0]);
      settle();
    };
    window.addEventListener("message", onMessage);
    const fonts = (document as Document & { fonts?: { ready: Promise<unknown> } }).fonts;
    void (fonts ? fonts.ready : Promise.resolve()).then(() => { fontsReady = true; settle(); });
    const timer = window.setTimeout(report, PATIENCE_MS);
    return () => { window.removeEventListener("message", onMessage); window.clearTimeout(timer); };
    // Once, for the page as first drawn: what is drawn does not change afterwards.
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  // The document is the drawing's size before anything else happens, whatever the window is.
  useLayoutEffect(() => {
    document.documentElement.style.width = `${width}px`;
    document.documentElement.style.height = `${height}px`;
  }, [width, height]);

  return (
    <div className="cv-plane cv-static" style={{ width, height }} data-page={pageId ?? ""}>
      <div className="cv-static-world" style={{ left, top }}>
        {elements.map((element) => {
          const z = stacking.get(element.id) ?? 0;
          if (element.type === "arrow") {
            const route = scene.routeOf(element.id);
            return route ? <ArrowView key={element.id} element={element} route={route} z={z} /> : null;
          }
          const box = scene.boxOf(element.id);
          return box ? <ElementView key={element.id} element={element} box={box} z={z} env={env} /> : null;
        })}
        {boards.map((board, index) => (
          <div key={board.path} id={`dae-board-${index}`} className="cv-static-board" data-board={board.path} style={{ left: board.x, top: board.y, width: board.w, height: board.h, zIndex: stacking.get(board.path) ?? 0, borderRadius: board.radius || undefined }}>
            <iframe
              ref={(node) => { if (node) frames.current.set(board.path, node); else frames.current.delete(board.path); }}
              title={boardName(board)}
              sandbox={FRAME_SANDBOX}
              referrerPolicy="no-referrer"
              scrolling="no"
              width={board.w}
              height={board.h}
              src={`${base}${board.path.split("/").map(encodeURIComponent).join("/")}?dae-capture`}
              onLoad={(event) => event.currentTarget.contentWindow?.postMessage({ dae: 1, type: "capture" }, "*")}
            />
          </div>
        ))}
        {boards.map((board) => (
          <div key={`name:${board.path}`} className="cv-static-name" style={{ left: board.x, top: board.y - STRIP_H, width: board.w }}>{`${numbers.get(board.path) ?? 0}. ${boardName(board)}`}</div>
        ))}
      </div>
    </div>
  );
}
