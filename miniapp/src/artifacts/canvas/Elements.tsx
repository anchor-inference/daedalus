// The freeform elements of a canvas, drawn: words, stickies, shapes, sections, arrows, pen strokes,
// pictures and other artifacts. Each is one absolutely placed node in the canvas's own units, so the
// one transform on the world scales them with the artboards; an arrow is an SVG of its own, so it
// takes its place in the stacking order like anything else.
//
// The same components draw the canvas the operator edits, the read-only canvas of a shared link and
// the page the host photographs for an export, which is why nothing here listens to the pointer: what
// is under it is worked out from the geometry (geometry.ts), and the canvas draws its handles over
// these nodes rather than in them.

import { memo, useEffect, useLayoutEffect, useRef, type CSSProperties, type ReactNode } from "react";
import { renderMarkdown } from "../../md";
import { RawHtml } from "../../rawhtml";
import { isPalette, type Box, type CanvasElement, type Head } from "./doc";
import { arrowHead, strokePath, type Point, type Route } from "./geometry";
import "./plane.css";

export type ElementEnv = {
  /** The address a picture's asset is loaded from. */
  assetUrl: (asset: string) => string;
  /** How another artifact is shown in place of the plain card. */
  embed?: (element: CanvasElement) => ReactNode;
  /** A text or a sticky is as tall as its words: its drawn size, told whenever it changes. */
  measured?: (id: string, size: { w: number; h: number } | null) => void;
};

/** A colour of the format as CSS. A palette name is a token of the theme, so a teal card is the
 *  theme's teal in light and in dark; `role` says which of the name's tones is meant. */
export function paint(value: string | null, role: "fill" | "line" | "note" | "wash", fallback: string): string {
  if (value === null) return fallback;
  if (value === "none") return "transparent";
  if (!isPalette(value)) return value;
  if (role === "line") return `var(--cv-${value})`;
  if (role === "note") return `var(--cv-${value}-note)`;
  if (role === "wash") return `color-mix(in srgb, var(--cv-${value}) 7%, transparent)`;
  return `color-mix(in srgb, var(--cv-${value}) 16%, var(--cv-card))`;
}

function dash(style: CanvasElement["style"]): string | undefined {
  const width = Math.max(1, style.strokeWidth);
  return style.strokeStyle === "dashed" ? `${width * 4} ${width * 3}` : style.strokeStyle === "dotted" ? `${width} ${width * 2.5}` : undefined;
}

/** The words of an element with every link to a file kept with the artifact (`_blob/<id>`, as an
 *  uploaded file that is not a picture is written) pointed at where that file is served. Done in the
 *  markdown, before it is drawn: a relative address is not a link the renderer makes. */
export function blobLinks(text: string, assetUrl: (asset: string) => string): string {
  return text.replace(/\]\((?:\.\/)?_blob\/([^)\s/?#]+)\)/g, (_whole, asset: string) => `](${assetUrl(decodeURIComponent(asset))})`);
}

const Words = memo(function Words({ text, assetUrl }: { text: string; assetUrl?: (asset: string) => string }) {
  return <RawHtml className="cv-md md" html={renderMarkdown(assetUrl ? blobLinks(text, assetUrl) : text)} />;
});

function textStyle(element: CanvasElement, ink: string): CSSProperties {
  const { style } = element;
  return { fontSize: style.fontSize, fontWeight: style.fontWeight, color: ink, textAlign: style.align, justifyContent: style.valign === "middle" ? "center" : style.valign === "bottom" ? "flex-end" : "flex-start", padding: style.padding };
}

type ViewProps = {
  element: CanvasElement;
  box: Box;
  z: number;
  env: ElementEnv;
  /** Drawn in place of the element's words while they are typed. */
  field?: ReactNode;
  /** Hidden while its words are typed over it (the field is drawn by the canvas). */
  editing?: boolean;
};

function sameBox(a: Box, b: Box): boolean {
  return a.x === b.x && a.y === b.y && a.w === b.w && a.h === b.h;
}

/** One element that has a box. Memoised on the element as read from the index and on its box, so a
 *  drag of one element draws that one again and leaves the Markdown of the others alone. */
export const ElementView = memo(function ElementView({ element, box, z, env, field, editing }: ViewProps) {
  const node = useRef<HTMLDivElement>(null);
  const { style, type, id } = element;
  const grows = type === "text" || type === "sticky";
  const measured = env.measured;
  // Measured after every draw of an element whose words size it, and whenever its box changes for a
  // reason no draw is told of (a font that arrived, a picture in its words that loaded).
  useLayoutEffect(() => {
    if (!grows || !measured || !node.current) return;
    measured(id, { w: node.current.offsetWidth, h: node.current.offsetHeight });
  });
  useEffect(() => {
    if (!grows || !measured || !node.current || typeof ResizeObserver === "undefined") return;
    const target = node.current;
    const observer = new ResizeObserver(() => measured(id, { w: target.offsetWidth, h: target.offsetHeight }));
    observer.observe(target);
    return () => { observer.disconnect(); measured(id, null); };
  }, [grows, id, measured]);

  const base: CSSProperties = { left: box.x, top: box.y, zIndex: z, opacity: style.opacity < 1 ? style.opacity : undefined };
  const common = { ref: node, "data-el": id, "data-type": type } as const;

  if (type === "text") {
    return (
      <div {...common} className={`cv-el cv-text ${editing ? "editing" : ""}`} style={{ ...base, width: element.w || undefined, ...textStyle(element, paint(style.color, "line", "var(--fg)")) }}>
        {field ?? <Words text={element.text} assetUrl={env.assetUrl} />}
      </div>
    );
  }
  if (type === "sticky") {
    return (
      <div {...common} className={`cv-el cv-sticky ${editing ? "editing" : ""}`} style={{ ...base, width: box.w, minHeight: element.h, background: paint(style.fill, "note", "var(--cv-yellow-note)"), ...textStyle(element, paint(style.color, "line", "#1d1d1f")) }}>
        {field ?? <Words text={element.text} assetUrl={env.assetUrl} />}
      </div>
    );
  }
  const sized: CSSProperties = { ...base, width: box.w, height: box.h };
  if (type === "section") {
    const line = paint(style.stroke ?? style.fill, "line", "color-mix(in srgb, var(--fg-3) 70%, transparent)");
    return (
      <div {...common} className="cv-el cv-section" style={{ ...sized, borderColor: line, borderWidth: style.strokeWidth, borderStyle: style.strokeStyle, borderRadius: style.radius, background: paint(style.fill, "wash", "color-mix(in srgb, var(--fg-3) 5%, transparent)") }}>
        <div className="cv-section-title" style={{ fontSize: style.fontSize, fontWeight: style.fontWeight, color: paint(style.color, "line", "var(--fg)"), background: style.fill && isPalette(style.fill) ? `color-mix(in srgb, var(--cv-${style.fill}) 22%, var(--surface-1))` : undefined }}>
          {field ?? element.title}
        </div>
      </div>
    );
  }
  if (type === "image") {
    return (
      <div {...common} className="cv-el cv-image" style={{ ...sized, borderRadius: style.radius }}>
        {element.asset ? <img src={env.assetUrl(element.asset)} alt="" draggable={false} /> : null}
      </div>
    );
  }
  if (type === "embed") {
    return (
      <div {...common} className="cv-el cv-embed" style={{ ...sized, borderRadius: style.radius }}>
        {env.embed?.(element) ?? <div className="cv-embed-card">{element.title || element.artifact}</div>}
      </div>
    );
  }
  if (type === "path") {
    return (
      <svg {...(common as object)} className="cv-el cv-path" style={{ left: element.x, top: element.y, zIndex: z, opacity: base.opacity }} width="1" height="1" aria-hidden="true">
        <path d={strokePath(element.points)} fill="none" stroke={paint(style.stroke, "line", "var(--fg)")} strokeWidth={style.strokeWidth} strokeLinecap="round" strokeLinejoin="round" strokeDasharray={dash(style)} />
      </svg>
    );
  }
  // A shape. A box and an ellipse are CSS boxes, whose borders stay crisp at any size; the others
  // are an SVG stretched to the box under the words.
  const ink = paint(style.color, "line", "var(--fg)");
  const line = paint(style.stroke ?? (isPalette(style.fill) ? style.fill : null), "line", "var(--line-strong)");
  const fill = paint(style.fill, "fill", "var(--cv-card)");
  const words = field ?? (element.text ? <Words text={element.text} assetUrl={env.assetUrl} /> : null);
  if (element.shape === "line") {
    return (
      <svg {...(common as object)} className="cv-el cv-path" style={{ left: box.x, top: box.y, zIndex: z, opacity: base.opacity }} width="1" height="1" aria-hidden="true">
        <line x1="0" y1="0" x2={box.w} y2={box.h} stroke={paint(style.stroke, "line", "var(--fg)")} strokeWidth={Math.max(1, style.strokeWidth)} strokeLinecap="round" strokeDasharray={dash(style)} />
      </svg>
    );
  }
  if (element.shape === "rect" || element.shape === "ellipse") {
    return (
      <div {...common} className={`cv-el cv-shape ${element.shape} ${editing ? "editing" : ""}`} style={{ ...sized, background: fill, borderColor: line, borderWidth: style.strokeWidth, borderStyle: style.strokeStyle, borderRadius: element.shape === "ellipse" ? "50%" : style.radius }}>
        <div className="cv-words" style={textStyle(element, ink)}>{words}</div>
      </div>
    );
  }
  const points = element.shape === "diamond" ? "50,0 100,50 50,100 0,50" : "50,0 100,100 0,100";
  return (
    <div {...common} className={`cv-el cv-shape ${element.shape} ${editing ? "editing" : ""}`} style={sized}>
      <svg className="cv-shape-back" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
        <polygon points={points} fill={fill} stroke={line} strokeWidth={style.strokeWidth} strokeDasharray={dash(style)} strokeLinejoin="round" vectorEffect="non-scaling-stroke" />
      </svg>
      <div className="cv-words" style={{ ...textStyle(element, ink), padding: `${Math.max(style.padding, box.h * 0.22)}px ${Math.max(style.padding, box.w * 0.22)}px` }}>{words}</div>
    </div>
  );
}, (a, b) => a.element === b.element && sameBox(a.box, b.box) && a.z === b.z && a.env === b.env && a.field === b.field && a.editing === b.editing);

function HeadMark({ kind, at, angle, size, colour }: { kind: Head; at: Point; angle: number; size: number; colour: string }) {
  if (kind === "arrow") return <polyline points={arrowHead(at, angle, size)} fill="none" stroke={colour} strokeLinecap="round" strokeLinejoin="round" />;
  if (kind === "dot") return <circle cx={at.x} cy={at.y} r={size * 0.36} fill={colour} stroke="none" />;
  return null;
}

/** An arrow: its line, its heads and, where the line is halfway, its label. */
export const ArrowView = memo(function ArrowView({ element, route, z, field }: { element: CanvasElement; route: Route; z: number; field?: ReactNode }) {
  const { style } = element;
  const colour = paint(style.stroke, "line", "var(--cv-arrow)");
  const width = Math.max(0.5, style.strokeWidth);
  const head = 7 + width * 2.5;
  return (
    <>
      <svg className="cv-el cv-arrow" data-el={element.id} data-type="arrow" style={{ zIndex: z, opacity: style.opacity < 1 ? style.opacity : undefined }} width="1" height="1" aria-hidden="true">
        <g strokeWidth={width}>
          <path d={route.d} fill="none" stroke={colour} strokeLinecap="round" strokeLinejoin="round" strokeDasharray={dash(style)} />
          <HeadMark kind={style.head} at={route.end} angle={route.endAngle} size={head} colour={colour} />
          <HeadMark kind={style.tail} at={route.start} angle={route.startAngle} size={head} colour={colour} />
        </g>
      </svg>
      {(field || element.label) && (
        <div className="cv-arrow-label" data-el={element.id} data-label="" style={{ left: route.mid.x, top: route.mid.y, zIndex: z, fontSize: style.fontSize, color: paint(style.color, "line", "var(--fg-2)") }}>
          {field ?? element.label}
        </div>
      )}
    </>
  );
}, (a, b) => a.element === b.element && a.route.d === b.route.d && a.z === b.z && a.field === b.field);
