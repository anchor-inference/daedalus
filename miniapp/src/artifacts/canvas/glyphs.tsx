// The canvas's own glyphs: its tools and the alignment row. They are drawn as the app's icons are
// (the same package, stroke and sizes) but kept out of the app's named set, whose names are a
// contract with the navigation config and the icon picker of Settings: a frame tool is not an icon
// anyone gives a page.

import { createElement } from "react";
import {
  AlignCenterHorizontal, AlignCenterVertical, AlignEndHorizontal, AlignEndVertical, AlignHorizontalSpaceAround, AlignStartHorizontal, AlignStartVertical, AlignVerticalSpaceAround,
  ArrowUp, ArrowUpRight, BringToFront, Circle, Diamond, Hash, Minus, SendToBack, Share2, SlidersHorizontal, Spline, Square, StickyNote, Triangle, Type,
} from "lucide";
import { ICON_STROKE, snapIconSize } from "../../icons";

type Node = readonly (readonly [tag: string, attrs: Readonly<Record<string, string | number | undefined>>])[];

const GLYPHS = {
  text: Type, frame: Hash, sticky: StickyNote, rect: Square, ellipse: Circle, diamond: Diamond, triangle: Triangle, line: Minus, arrow: ArrowUpRight,
  sliders: SlidersHorizontal, curve: Spline, send: ArrowUp, front: BringToFront, back: SendToBack, share: Share2,
  "align-left": AlignStartVertical, "align-center": AlignCenterVertical, "align-right": AlignEndVertical,
  "align-top": AlignStartHorizontal, "align-middle": AlignCenterHorizontal, "align-bottom": AlignEndHorizontal,
  "distribute-x": AlignHorizontalSpaceAround, "distribute-y": AlignVerticalSpaceAround,
} satisfies Record<string, unknown>;

export type GlyphName = keyof typeof GLYPHS;

export function Glyph({ name, size = 16 }: { name: GlyphName; size?: number }) {
  const px = snapIconSize(size);
  return (
    <svg className={`ic cv-glyph-${name}`} viewBox="0 0 24 24" width={px} height={px} fill="none" stroke="currentColor" strokeWidth={ICON_STROKE} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      {(GLYPHS[name] as unknown as Node).map(([tag, attrs], index) => createElement(tag, { key: index, ...attrs }))}
    </svg>
  );
}
