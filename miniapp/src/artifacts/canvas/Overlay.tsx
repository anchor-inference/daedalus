// What the canvas draws over its plane while the operator works on it: the outline of what is
// chosen, the handles that resize it, an arrow's ends and bends, the guides a drag snapped to with
// the gaps they made equal, and the marquee. All of it is in the window's pixels, the same size at
// any zoom, placed from the plane's geometry and the view; only the handles take the pointer, and
// they say what they are in data attributes the canvas reads when a press lands on one.

import type { Box, Point } from "./doc";
import type { Route } from "./geometry";
import type { Guide, Handle, Spacing } from "./snap";
import type { View } from "../model";

export type Outline = { id: string; box: Box; handles: readonly Handle[]; line?: boolean };

export const BOX_HANDLES: readonly Handle[] = ["nw", "n", "ne", "e", "se", "s", "sw", "w"];
export const WIDTH_HANDLES: readonly Handle[] = ["e", "w"];

const HANDLE_AT: Record<Handle, [number, number]> = { nw: [0, 0], n: [0.5, 0], ne: [1, 0], e: [1, 0.5], se: [1, 1], s: [0.5, 1], sw: [0, 1], w: [0, 0.5] };

export type OverlayProps = {
  view: View;
  outlines: readonly Outline[];
  /** The one arrow chosen alone: its ends and bends can be dragged. */
  arrow: { id: string; route: Route; bends: readonly Point[] } | null;
  guides: readonly Guide[];
  spacing: readonly Spacing[];
  marquee: Box | null;
  /** What an arrow's end being dragged would attach to. */
  target: Box | null;
  /** The size shown under what is being resized or drawn. */
  badge: { box: Box; text: string } | null;
};

export function Overlay({ view, outlines, arrow, guides, spacing, marquee, target, badge }: OverlayProps) {
  const sx = (x: number) => view.x + x * view.zoom;
  const sy = (y: number) => view.y + y * view.zoom;
  const rect = (box: Box) => ({ left: sx(box.x), top: sy(box.y), width: box.w * view.zoom, height: box.h * view.zoom });
  const many = outlines.length > 1;
  return (
    <div className="cv-overlay" aria-hidden="true">
      {target && <div className="cv-target" style={rect(target)} />}
      {outlines.map((outline) => {
        const at = rect(outline.box);
        return (
          <div key={outline.id} className={`cv-outline ${outline.line ? "line" : ""} ${many ? "many" : ""}`} data-outline={outline.id} style={at}>
            {!many && outline.handles.map((handle) => (
              <span key={handle} className={`cv-handle ${handle}`} data-handle={handle} data-for={outline.id} style={{ left: `${HANDLE_AT[handle][0] * 100}%`, top: `${HANDLE_AT[handle][1] * 100}%` }} />
            ))}
          </div>
        );
      })}
      {arrow && (
        <>
          <span className="cv-knob end" data-end="from" data-for={arrow.id} style={{ left: sx(arrow.route.start.x), top: sy(arrow.route.start.y) }} />
          <span className="cv-knob end" data-end="to" data-for={arrow.id} style={{ left: sx(arrow.route.end.x), top: sy(arrow.route.end.y) }} />
          {arrow.bends.map((bend, index) => (
            <span key={index} className="cv-knob bend" data-bend={index} data-for={arrow.id} style={{ left: sx(bend.x), top: sy(bend.y) }} />
          ))}
          {arrow.bends.length === 0 && <span className="cv-knob ghost" data-bend="new" data-for={arrow.id} style={{ left: sx(arrow.route.mid.x), top: sy(arrow.route.mid.y) }} />}
        </>
      )}
      {guides.map((guide, index) => (
        guide.axis === "x"
          ? <div key={`g${index}`} className="cv-guide x" data-guide="x" data-at={guide.at} style={{ left: sx(guide.at), top: sy(guide.from), height: (guide.to - guide.from) * view.zoom }} />
          : <div key={`g${index}`} className="cv-guide y" data-guide="y" data-at={guide.at} style={{ top: sy(guide.at), left: sx(guide.from), width: (guide.to - guide.from) * view.zoom }} />
      ))}
      {spacing.flatMap((item, index) => item.gaps.map((gap, at) => (
        item.axis === "x"
          ? <div key={`s${index}.${at}`} className="cv-gap x" data-gap={Math.round(item.gap)} style={{ left: sx(gap.from), width: (gap.to - gap.from) * view.zoom, top: sy(gap.at) }}><span>{Math.round(item.gap)}</span></div>
          : <div key={`s${index}.${at}`} className="cv-gap y" data-gap={Math.round(item.gap)} style={{ top: sy(gap.from), height: (gap.to - gap.from) * view.zoom, left: sx(gap.at) }}><span>{Math.round(item.gap)}</span></div>
      )))}
      {marquee && <div className="cv-marquee" style={rect(marquee)} />}
      {badge && <div className="cv-size" style={{ left: sx(badge.box.x + badge.box.w / 2), top: sy(badge.box.y + badge.box.h) + 8 }}>{badge.text}</div>}
    </div>
  );
}
