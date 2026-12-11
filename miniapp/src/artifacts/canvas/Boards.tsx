// An artboard on the canvas, and one artboard alone on a stage: focused over the canvas, or presented
// over the window. Both draw the artboard's file as a live page in its own sandboxed frame.

import { memo, useCallback, useEffect, useLayoutEffect, useRef, useState, type CSSProperties } from "react";
import { Icon } from "../../icons";
import { t } from "../../i18n";
import { IconButton } from "../../ui/primitives";
import { useLayer } from "../../ui/primitives/layers";
import { ArtifactFrame, type BridgeEdit, type BridgeError, type BridgeReady, type FrameHandle, type TweakValues } from "../bridge";
import type { CanvasMode } from "../editor";
import { fitScale } from "../model";
import { boardName, type Artboard } from "./doc";

function typing(target: EventTarget | null): boolean {
  const element = target as HTMLElement | null;
  return !!element && (element.tagName === "INPUT" || element.tagName === "TEXTAREA" || element.tagName === "SELECT" || element.isContentEditable);
}

export type BoardProps = {
  board: Artboard;
  /** The artboard's place in the canvas's stacking order. */
  z: number;
  /** No page takes the pointer: something is being drawn or dragged over the artboards. */
  shielded: boolean;
  /** The frame's address while it runs; null draws the plain card. */
  src: string | null;
  selected: boolean;
  values: TweakValues | undefined;
  /** The placeholder's name size in canvas units, so it reads at about the same size at any zoom. */
  labelSize: number;
  mode: CanvasMode;
  zoom: number;
  accent: string;
  /** An element of another artboard is chosen: this one steps back. */
  dim: boolean;
  register: (path: string, handle: FrameHandle | null) => void;
  onReady: (path: string, message: BridgeReady) => void;
  onError: (src: string, message: BridgeError) => void;
  onEdit: (path: string, message: BridgeEdit) => void;
};

/** How long a chosen artboard keeps its shield: the second press of a double click lands on the
 *  shield and focuses the artboard, rather than inside the page the first press opened. */
const SHIELD_LINGER_MS = 400;

/** One artboard. Until it is chosen, a clear shield lies over its page, so a drag across it pans the
 *  canvas and a double click focuses it; once chosen, the page takes the pointer. In Select mode
 *  no artboard has a shield: every page answers the pointer by saying which element it is on. */
export const Board = memo(function Board({ board, z, shielded, src, selected, values, labelSize, mode, zoom, accent, dim, register, onReady, onError, onEdit }: BoardProps) {
  const [open, setOpen] = useState(false);
  const handle = useCallback((frame: FrameHandle | null) => register(board.path, frame), [board.path, register]);
  useEffect(() => {
    if (!selected) {
      setOpen(false);
      return;
    }
    const timer = window.setTimeout(() => setOpen(true), SHIELD_LINGER_MS);
    return () => window.clearTimeout(timer);
  }, [selected]);
  const style: CSSProperties = { left: board.x, top: board.y, width: board.w, height: board.h, zIndex: z, borderRadius: board.radius || undefined };
  return (
    <div className={`af-board ${selected ? "selected" : ""} ${src ? "live" : "waiting"} ${dim ? "dim" : ""}`} data-board={board.path} style={style}>
      {src ? (
        <ArtifactFrame
          ref={handle}
          mode={mode}
          links
          zoom={zoom}
          accent={accent}
          onEdit={(message) => onEdit(board.path, message)}
          src={src}
          title={boardName(board)}
          width={board.w}
          height={board.h}
          className="af-board-frame"
          values={values}
          onReady={(message) => onReady(board.path, message)}
          onError={(message) => onError(src, message)}
        />
      ) : (
        <div className="af-board-wait" style={{ fontSize: labelSize || undefined }}><span>{boardName(board)}</span></div>
      )}
      {(shielded || (!open && !(mode !== "view" && src))) && <div className="af-board-shield" />}
    </div>
  );
});

export type StageProps = {
  variant: "focus" | "present";
  board: Artboard;
  src: string;
  values: TweakValues | undefined;
  errors: BridgeError[];
  at: number;
  count: number;
  onMove: (by: number) => void;
  onClose: () => void;
  onPresent?: () => void;
  /** Back along the links Play followed; absent while there is no way back. */
  onBack?: () => void;
  onReady: (path: string, message: BridgeReady) => void;
  onError: (src: string, message: BridgeError) => void;
  onEdit: (path: string, message: BridgeEdit) => void;
};

/**
 * One artboard over the canvas: focused, it fills the canvas's room under a bar of its own; presented,
 * it fills the window. A frame of a fixed size is shown whole, scaled down when the room is smaller,
 * never up; a fluid one (`expand: "fill"`) takes the room as it is. Escape leaves and the arrows step
 * through the artboards; both are heard on the window, as the stage has the screen to itself.
 */
export function Stage({ variant, board, src, values, errors, at, count, onMove, onClose, onPresent, onBack, onReady, onError, onEdit }: StageProps) {
  const room = useRef<HTMLDivElement>(null);
  const [space, setSpace] = useState({ width: 0, height: 0 });
  useLayer(onClose);
  useLayoutEffect(() => {
    const element = room.current;
    if (!element) return;
    const measure = () => setSpace({ width: element.clientWidth, height: element.clientHeight });
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (typing(event.target)) return;
      const back = event.key === "ArrowLeft" || event.key === "ArrowUp" || event.key === "PageUp";
      const forward = event.key === "ArrowRight" || event.key === "ArrowDown" || event.key === "PageDown" || (variant === "present" && event.key === " ");
      if (back || forward) {
        event.preventDefault();
        onMove(back ? -1 : 1);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onMove, variant]);
  // Into the stage, so the keys are heard here and not by whatever had the focus under it.
  const shell = useRef<HTMLDivElement>(null);
  useEffect(() => { shell.current?.focus({ preventScroll: true }); }, []);

  const scale = board.fill ? 1 : fitScale(board.w, board.h, space.width, space.height);
  const width = board.fill ? space.width : board.w;
  const height = board.fill ? space.height : board.h;
  const frame: CSSProperties = { width, height, transform: scale !== 1 ? `scale(${scale})` : undefined, borderRadius: board.radius || undefined };
  const counter = t("artifacts.counter", { at: at + 1, count });
  return (
    <div ref={shell} className={`af-stage ${variant}`} role="dialog" aria-modal={variant === "present"} aria-label={boardName(board)} tabIndex={-1} data-own-keys="">
      {variant === "focus" && (
        <div className="af-stage-bar">
          <IconButton icon="close" label={t("artifacts.focus.leave")} onClick={onClose} />
          {onBack && <button type="button" className="btn ghost small af-stage-back" onClick={onBack}><Icon name="back" size={14} />{t("artifacts.play.back")}</button>}
          <strong className="af-stage-name">{boardName(board)}</strong>
          {errors.length > 0 && <span className="af-stage-error" title={errors.map((item) => item.message).join("\n")}><Icon name="alert" size={14} />{errors[errors.length - 1].message}</span>}
          <span className="af-stage-gap" />
          <IconButton icon="back" label={t("artifacts.previous")} disabled={at <= 0} onClick={() => onMove(-1)} />
          <span className="af-stage-count">{counter}</span>
          <IconButton icon="forward" label={t("artifacts.next")} disabled={at >= count - 1} onClick={() => onMove(1)} />
          {onPresent && <IconButton icon="play" label={t("artifacts.present")} onClick={onPresent} />}
        </div>
      )}
      <div ref={room} className="af-stage-room">
        {space.width > 0 && (
          <div className="af-stage-fit" style={{ width: width * scale, height: height * scale }}>
            <ArtifactFrame
              key={src}
              src={src}
              title={boardName(board)}
              className="af-stage-frame"
              style={frame}
              values={values}
              mode="play"
              links
              onReady={(message) => onReady(board.path, message)}
              onError={(message) => onError(src, message)}
              onEdit={(message) => onEdit(board.path, message)}
            />
          </div>
        )}
      </div>
      {variant === "present" && (
        <div className="af-present-bar" data-ui="">
          {onBack && <button type="button" className="btn ghost small af-stage-back" onClick={onBack}><Icon name="undo" size={14} />{t("artifacts.play.back")}</button>}
          <IconButton icon="back" label={t("artifacts.previous")} disabled={at <= 0} onClick={() => onMove(-1)} />
          <span className="af-stage-count">{counter}</span>
          <IconButton icon="forward" label={t("artifacts.next")} disabled={at >= count - 1} onClick={() => onMove(1)} />
          <IconButton icon="close" label={t("artifacts.present.leave")} onClick={onClose} />
        </div>
      )}
    </div>
  );
}
