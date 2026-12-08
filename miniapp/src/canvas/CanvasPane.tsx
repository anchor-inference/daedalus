// The chat's Canvas tab: the chat's canvases as a list, and one of them open in the tab itself, so a
// canvas is read and drawn on beside the conversation instead of on a page that takes its place. The
// way to every canvas stays at the top of the list, for a canvas that belongs to another chat.
//
// An open canvas grows into a layer over almost the whole window and back again without being drawn
// anew. The editor is rendered once, into an element of its own, and that element is moved between
// the tab and the layer: rendered twice, the trip to full screen and back fetched the canvas again,
// emptied its Undo, dropped the selection and fitted the view from scratch.

import { lazy, Suspense, useLayoutEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Icon } from "../icons";
import { t } from "../i18n";
import { useLayer } from "../ui/primitives/layers";
import { navigate, pathFor } from "../router";
import { IconButton } from "../ui/primitives";
import type { CanvasItem } from "./model";
import { CanvasRow } from "./parts";
import "./canvas.css";

const CanvasEditor = lazy(() => import("./CanvasEditor").then((module) => ({ default: module.CanvasEditor })));

export type CanvasPaneProps = {
  canvases: CanvasItem[] | undefined;
  /** The canvas open in the tab, or null for the list. */
  open: string | null;
  onOpen: (id: string | null) => void;
  toast: (message: string) => void;
};

export function CanvasPane({ canvases, open, onOpen, toast }: CanvasPaneProps) {
  if (open) return <OpenCanvas key={open} id={open} onOpen={onOpen} toast={toast} />;
  const all = pathFor("canvas", null);
  return (
    <div className="cv-pane" data-tool-page="canvas">
      <div className="cv-pane-head">
        <a className="btn ghost small" href={all} onClick={(event) => { event.preventDefault(); navigate(all); }}>
          <Icon name="grid" size={14} />{t("panel.canvas.all")}
        </a>
      </div>
      <div className="tool-list cv-pane-list" role="list">
        {canvases === undefined ? <div className="tool-empty">…</div> : canvases.length === 0 ? <div className="tool-empty">{t("panel.canvas.none")}</div> : canvases.map((canvas) => (
          <CanvasRow key={canvas.id} item={canvas} onOpen={() => onOpen(canvas.id)} />
        ))}
      </div>
    </div>
  );
}

function OpenCanvas({ id, onOpen, toast }: { id: string; onOpen: (id: string | null) => void; toast: (message: string) => void }) {
  const [full, setFull] = useState(false);
  const [host] = useState(() => {
    const element = document.createElement("div");
    element.className = "cv-dock-host";
    return element;
  });
  const exits = useMemo(() => ({
    back: () => onOpen(null),
    gone: () => onOpen(null),
    open: (next: string) => onOpen(next),
  }), [onOpen]);
  const tools = full
    ? <IconButton icon="close" label={t("canvas.full.close")} onClick={() => setFull(false)} />
    : <IconButton icon="expand" label={t("canvas.full")} onClick={() => setFull(true)} />;
  return (
    <>
      {/* The dock comes before the editor: its layout effect puts the element in the page before the
          board's own measures itself, and a board measured out of the page is a board of no size. */}
      {full ? (
        <>
          <div className="cv-pane-away"><Icon name="expand" size={16} /><span>{t("canvas.full.away")}</span></div>
          {createPortal(<FullLayer host={host} onClose={() => setFull(false)} />, document.body)}
        </>
      ) : <Dock host={host} className="cv-pane-dock" />}
      {createPortal(
        <Suspense fallback={<div className="cv-editor"><div className="cv-loading">{t("common.loading")}</div></div>}>
          <CanvasEditor id={id} exits={exits} toast={toast} narrow={!full} tools={tools} />
        </Suspense>,
        host,
      )}
    </>
  );
}

/** Where the editor's element stands now. React owns the box, not what is in it: the element is put
 *  in when the box appears and leaves with it. */
function Dock({ host, className }: { host: HTMLElement; className: string }) {
  const box = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    box.current?.appendChild(host);
  }, [host]);
  return <div ref={box} className={className} />;
}

/** The canvas over the window, with a margin of the chat still showing around it so it reads as the
 *  same canvas lifted out of the tab rather than a page that replaced the chat. A press on that margin
 *  or the cross in the bar puts it back. So does Escape, unless a field or the board itself has the
 *  focus: on the board Escape clears the selection, and a key that also closed the layer would throw
 *  the operator out of the view they were working in. The layer joins the app's stack of layers, or the
 *  panel under it, which closes on Escape, would hear the key first and close with the canvas in it. */
function FullLayer({ host, onClose }: { host: HTMLElement; onClose: () => void }) {
  useLayer(() => {
    const active = document.activeElement;
    if (active?.closest("input, textarea, select, [contenteditable], .cv-board")) return;
    onClose();
  });
  return (
    <div className="cv-full-backdrop" onPointerDown={(event) => { if (event.target === event.currentTarget) onClose(); }}>
      <div className="cv-full" role="dialog" aria-modal="true" aria-label={t("canvas.full")}>
        <Dock host={host} className="cv-full-dock" />
      </div>
    </div>
  );
}
