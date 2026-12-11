// The Properties of what is chosen on the canvas itself: the alignment row for several items, then
// one section for each thing an element has (its box, its look, its words, an arrow's line). Every
// field writes the same key of every chosen element that has it, as one edit.

import type { ReactNode } from "react";
import { Icon } from "../../icons";
import { t } from "../../i18n";
import { Segmented } from "../../ui/index";
import { Button } from "../../ui/primitives";
import { ColorField, NumberField, Section, Slider } from "../fields";
import { tidy } from "./actions";
import { PALETTE, boardName, elementLabel, isPalette, type Artboard, type Box, type CanvasElement, type Curve, type Head, type Style } from "./doc";
import { Glyph, type GlyphName } from "./glyphs";
import type { CanvasOp } from "./ops";
import type { Alignment } from "./snap";

const ALIGNMENTS: Alignment[] = ["left", "center", "right", "top", "middle", "bottom"];

/** The row that lines the chosen items up. Distribution needs three to have a gap to even out. */
export function AlignRow({ count, onAlign, onDistribute }: { count: number; onAlign: (how: Alignment) => void; onDistribute: (axis: "x" | "y") => void }) {
  const button = (name: GlyphName, label: string, press: () => void, off: boolean, action: string) => (
    <button key={action} type="button" className="cv-align-btn" aria-label={label} title={label} disabled={off} data-align={action} onClick={press}><Glyph name={name} /></button>
  );
  const alone = Math.min(count, 2) !== 2;
  const pair = Math.min(count, 3) !== 3;
  return (
    <div className="cv-align" role="toolbar" aria-label={t("artifacts.align")}>
      {ALIGNMENTS.map((how) => button(`align-${how}` as GlyphName, t(`artifacts.align.${how}`), () => onAlign(how), alone, how))}
      <span className="cv-align-gap" />
      {button("distribute-x", t("artifacts.align.distribute.x"), () => onDistribute("x"), pair, "distribute-x")}
      {button("distribute-y", t("artifacts.align.distribute.y"), () => onDistribute("y"), pair, "distribute-y")}
    </div>
  );
}

/** A name and its field. `hint` is the name in full where the column has room only for a short one. */
function Row({ label, hint, children }: { label: string; hint?: string; children: ReactNode }) {
  return <div className="af-ed-row"><span className="af-ed-row-label" title={hint ?? label}>{label}</span>{children}</div>;
}

/** One of a few, drawn rather than worded: a line's dashes, a side to align to. Words for three
 *  choices do not fit beside a label in every language, and a drawing of a dashed line needs none. */
function Choice<T extends string>({ value, options, onChange, label }: { value: T; options: { id: T; name: string; mark: ReactNode }[]; onChange: (id: T) => void; label: string }) {
  return (
    <div className="segmented inline sm af-ed-choice" role="radiogroup" aria-label={label}>
      {options.map((option) => (
        <button key={option.id} type="button" role="radio" aria-checked={value === option.id} aria-label={option.name} title={option.name} className={value === option.id ? "on" : ""} data-value={option.id} onClick={() => onChange(option.id)}>
          {option.mark}
        </button>
      ))}
    </div>
  );
}

function number(value: string | null, fallback: number): number {
  const parsed = value === null ? NaN : parseFloat(value);
  return Number.isFinite(parsed) ? parsed : fallback;
}

/** A colour of the format: the palette's nine names as swatches, none, and any other colour typed
 *  or picked. A palette name follows the theme; a typed colour is itself everywhere. */
function Paint({ slot, name, value, none, tone, onPick }: { slot: "fill" | "stroke" | "color"; name: string; value: string | null; none: boolean; tone: "line" | "note"; onPick: (value: string | null) => void }) {
  const custom = value && value !== "none" && !isPalette(value) ? value : "";
  return (
    <div className="cv-paint cv-vars" data-paint={slot}>
      <div className="cv-swatches" role="radiogroup" aria-label={name}>
        {none && <button type="button" role="radio" aria-checked={value === "none"} className={`cv-swatch none ${value === "none" ? "on" : ""}`} aria-label={t("artifacts.el.none")} title={t("artifacts.el.none")} data-color="none" onClick={() => onPick("none")} />}
        {PALETTE.map((colour) => (
          <button key={colour} type="button" role="radio" aria-checked={value === colour} className={`cv-swatch ${value === colour ? "on" : ""}`} aria-label={t(`artifacts.color.${colour}`)} title={t(`artifacts.color.${colour}`)} data-color={colour} style={{ background: `var(--cv-${colour}${tone === "note" ? "-note" : ""})` }} onClick={() => onPick(colour)} />
        ))}
      </div>
      <ColorField name={name} value={custom} set={!!custom} palette={[]} onCommit={(next) => onPick(next && next.trim() ? next.trim() : null)} />
    </div>
  );
}

function shared<T>(elements: readonly CanvasElement[], read: (element: CanvasElement) => T): T | null {
  const first = read(elements[0]);
  return elements.every((element) => read(element) === first) ? first : null;
}

export type ElementPropertiesProps = {
  /** The chosen elements, at least one. */
  elements: readonly CanvasElement[];
  /** How many items are chosen in all, artboards among them. */
  count: number;
  boxOf: (id: string) => Box | null;
  apply: (ops: CanvasOp[]) => void;
  onAlign: (how: Alignment) => void;
  onDistribute: (axis: "x" | "y") => void;
  onStack: (to: "front" | "back") => void;
};

export function ElementProperties({ elements, count, boxOf, apply, onAlign, onDistribute, onStack }: ElementPropertiesProps) {
  const one = elements.length === 1 ? elements[0] : null;
  const style = (patch: Partial<Record<keyof Style, unknown>>, only?: (element: CanvasElement) => boolean) =>
    apply(elements.filter((element) => !only || only(element)).map((element) => ({ kind: "update" as const, id: element.id, style: patch })));
  const has = (...types: CanvasElement["type"][]) => elements.some((element) => types.includes(element.type));
  const all = (...types: CanvasElement["type"][]) => elements.every((element) => types.includes(element.type));
  const filled = has("shape", "sticky", "section");
  const stroked = has("shape", "section", "arrow", "path");
  const worded = has("text", "sticky", "shape", "section", "arrow");
  const box = one && one.type !== "arrow" ? boxOf(one.id) : null;
  const patch = (key: "x" | "y" | "w" | "h", value: string | null) => {
    if (!one || value === null) return;
    apply([{ kind: "update", id: one.id, patch: { [key]: tidy(Math.max(key === "w" || key === "h" ? 1 : -1e6, number(value, 0))) } }]);
  };
  const fill = shared(elements, (element) => element.style.fill);
  const stroke = shared(elements, (element) => element.style.stroke);
  const lined = elements.filter((element) => element.type === "arrow");
  const opacity = Math.round((shared(elements, (element) => element.style.opacity) ?? 1) * 100);
  return (
    <div className="af-ed-props cv-props" data-panel="element">
      <div className="af-ed-what">
        <span className="af-ed-tag">{one ? t(`artifacts.el.type.${one.type}`) : t("artifacts.el.count", { n: count })}</span>
        <span className="af-ed-what-text">{one ? elementLabel(one) : ""}</span>
        <button type="button" className="cv-align-btn" aria-label={t("artifacts.el.front")} title={t("artifacts.el.front")} data-stack="front" onClick={() => onStack("front")}><Glyph name="front" /></button>
        <button type="button" className="cv-align-btn" aria-label={t("artifacts.el.back")} title={t("artifacts.el.back")} data-stack="back" onClick={() => onStack("back")}><Glyph name="back" /></button>
      </div>
      <AlignRow count={count} onAlign={onAlign} onDistribute={onDistribute} />
      {box && one && (
        <Section name="size" title={t("artifacts.el.size")}>
          {one.type !== "path" && (
            <>
              <Row label={t("artifacts.el.width")}>
                <NumberField label="px" after name={t("artifacts.edit.width")} value={`${tidy(box.w)}px`} unit="px" min={1} onCommit={(value) => patch("w", value)} />
              </Row>
              <Row label={t("artifacts.el.height")}>
                <NumberField label="px" after name={t("artifacts.edit.height")} value={`${tidy(box.h)}px`} unit="px" min={1} disabled={one.type === "text"} onCommit={(value) => patch("h", value)} />
              </Row>
            </>
          )}
          <Row label={t("artifacts.el.position")}>
            <NumberField label="X" name={t("artifacts.el.x")} value={`${tidy(box.x)}px`} unit="px" onCommit={(value) => patch("x", value)} />
            <NumberField label="Y" name={t("artifacts.el.y")} value={`${tidy(box.y)}px`} unit="px" onCommit={(value) => patch("y", value)} />
          </Row>
        </Section>
      )}
      <Section name="appearance" title={t("artifacts.el.appearance")}>
        {filled && (
          <Row label={t("artifacts.el.fill")}>
            <Paint slot="fill" name={t("artifacts.el.fill")} value={fill} none={!all("sticky")} tone={all("sticky") ? "note" : "line"} onPick={(value) => style({ fill: value }, (element) => element.type === "shape" || element.type === "sticky" || element.type === "section")} />
          </Row>
        )}
        <Row label={t("artifacts.el.opacity")} hint={t("artifacts.el.opacity.name")}>
          <NumberField label="%" after name={t("artifacts.el.opacity.name")} value={`${opacity}`} unit="" min={0} max={100} onCommit={(value) => style({ opacity: Math.min(1, Math.max(0, number(value, 100) / 100)) })} />
          <Slider name={t("artifacts.edit.opacity.slider")} value={opacity} onCommit={(value) => style({ opacity: Math.min(1, Math.max(0, value / 100)) })} />
        </Row>
        {has("shape", "section", "image", "embed") && (
          <Row label={t("artifacts.el.radius")} hint={t("artifacts.el.radius.name")}>
            <NumberField label="px" after name={t("artifacts.el.radius.name")} value={`${shared(elements, (element) => element.style.radius) ?? 0}px`} unit="px" min={0} max={400} onCommit={(value) => style({ radius: Math.max(0, number(value, 0)) })} />
          </Row>
        )}
      </Section>
      {stroked && (
        <Section name="stroke" title={t("artifacts.el.stroke")}>
          <Row label={t("artifacts.el.color")}>
            <Paint slot="stroke" name={t("artifacts.el.stroke")} value={stroke} none={!all("arrow", "path")} tone="line" onPick={(value) => style({ stroke: value }, (element) => element.type !== "text" && element.type !== "sticky")} />
          </Row>
          <Row label={t("artifacts.el.stroke.width")}>
            <NumberField label="px" after name={t("artifacts.el.stroke.width")} value={`${shared(elements, (element) => element.style.strokeWidth) ?? 1}px`} unit="px" min={0} max={40} step={0.5} onCommit={(value) => style({ strokeWidth: Math.max(0, number(value, 1)) })} />
          </Row>
          <Row label={t("artifacts.el.stroke.style")}>
            <Choice<Style["strokeStyle"]> value={shared(elements, (element) => element.style.strokeStyle) ?? "solid"} label={t("artifacts.el.stroke.style")} onChange={(value) => style({ strokeStyle: value })} options={(["solid", "dashed", "dotted"] as const).map((id) => ({ id, name: t(`artifacts.el.stroke.${id}`), mark: <span className={`af-ed-stroke ${id}`} /> }))} />
          </Row>
        </Section>
      )}
      {worded && (
        <Section name="text" title={t("artifacts.el.text")}>
          <Row label={t("artifacts.el.size")} hint={t("artifacts.el.font.size")}>
            <NumberField label="px" after name={t("artifacts.el.font.size")} value={`${shared(elements, (element) => element.style.fontSize) ?? 16}px`} unit="px" min={6} max={400} onCommit={(value) => style({ fontSize: Math.min(400, Math.max(6, number(value, 16))) })} />
          </Row>
          <Row label={t("artifacts.el.weight")} hint={t("artifacts.el.font.weight")}>
            <NumberField label="" name={t("artifacts.el.font.weight")} value={`${shared(elements, (element) => element.style.fontWeight) ?? 400}`} unit="" min={100} max={900} step={100} onCommit={(value) => style({ fontWeight: Math.min(900, Math.max(100, Math.round(number(value, 400) / 100) * 100)) })} />
          </Row>
          <Row label={t("artifacts.el.color")}>
            <Paint slot="color" name={t("artifacts.el.text.color")} value={shared(elements, (element) => element.style.color)} none={false} tone="line" onPick={(value) => style({ color: value })} />
          </Row>
          {has("text", "sticky", "shape") && (
            <Row label={t("artifacts.el.align")} hint={t("artifacts.el.align.name")}>
              <Choice<Style["align"]> value={shared(elements, (element) => element.style.align) ?? "left"} label={t("artifacts.el.align.name")} onChange={(value) => style({ align: value })} options={[{ id: "left", name: t("artifacts.el.align.left"), mark: <Icon name="compact" size={16} /> }, { id: "center", name: t("artifacts.el.align.center"), mark: <Icon name="aligncenter" size={16} /> }, { id: "right", name: t("artifacts.el.align.right"), mark: <Icon name="alignend" size={16} /> }]} />
            </Row>
          )}
          {has("sticky", "shape") && (
            <Row label={t("artifacts.el.valign")} hint={t("artifacts.el.valign.name")}>
              <Choice<Style["valign"]> value={shared(elements, (element) => element.style.valign) ?? "top"} label={t("artifacts.el.valign.name")} onChange={(value) => style({ valign: value })} options={[{ id: "top", name: t("artifacts.el.valign.top"), mark: <Glyph name="align-top" /> }, { id: "middle", name: t("artifacts.el.valign.middle"), mark: <Glyph name="align-middle" /> }, { id: "bottom", name: t("artifacts.el.valign.bottom"), mark: <Glyph name="align-bottom" /> }]} />
            </Row>
          )}
        </Section>
      )}
      {lined.length > 0 && (
        <Section name="arrow" title={t("artifacts.el.arrow")}>
          <Row label={t("artifacts.el.curve")}>
            <Segmented<Curve> value={shared(lined, (element) => element.style.curve) ?? "smooth"} label={t("artifacts.el.curve")} onChange={(value) => style({ curve: value }, (element) => element.type === "arrow")} options={[{ id: "straight", label: t("artifacts.el.curve.straight") }, { id: "smooth", label: t("artifacts.el.curve.smooth") }, { id: "elbow", label: t("artifacts.el.curve.elbow") }]} />
          </Row>
          {(["tail", "head"] as const).map((end) => (
            <Row key={end} label={t(`artifacts.el.${end}`)}>
              <Segmented<Head> value={shared(lined, (element) => element.style[end]) ?? "none"} label={t(`artifacts.el.${end}`)} onChange={(value) => style({ [end]: value }, (element) => element.type === "arrow")} options={[{ id: "none", label: t("artifacts.el.head.none") }, { id: "arrow", label: t("artifacts.el.head.arrow") }, { id: "dot", label: t("artifacts.el.head.dot") }]} />
            </Row>
          ))}
          {lined.some((element) => element.bends.length > 0) && (
            <button type="button" className="btn small" data-action="straighten" onClick={() => apply(lined.map((element) => ({ kind: "update" as const, id: element.id, patch: { bends: null } })))}>{t("artifacts.el.bends.remove")}</button>
          )}
        </Section>
      )}
    </div>
  );
}

/** What the panel says of artboards chosen as items of the canvas. One: its name, its place and
 *  its size, each a field. Several: how many, and the row that lines them up. An artboard's own
 *  elements are edited by pressing into its page. */
export function BoardsChosen({ boards, apply, onAlign, onDistribute, onExport }: { boards: readonly Artboard[]; apply: (ops: CanvasOp[]) => void; onAlign: (how: Alignment) => void; onDistribute: (axis: "x" | "y") => void; onExport?: (path: string, format: "png" | "svg") => void }) {
  const one = boards.length === 1 ? boards[0] : null;
  const patch = (key: "x" | "y" | "w" | "h" | "radius", value: string | null) => {
    if (!one || value === null) return;
    // An artboard is a page drawn at a size: never narrower than a control, never past what a browser draws.
    const sized = key === "w" || key === "h";
    apply([{ kind: "board", path: one.path, patch: { [key]: tidy(Math.min(sized ? 8000 : 1e6, Math.max(sized ? 40 : key === "radius" ? 0 : -1e6, number(value, 0)))) } }]);
  };
  return (
    <div className="af-ed-props cv-props" data-panel="boards">
      <div className="af-ed-what">
        <span className="af-ed-tag">{one ? t("artifacts.el.type.board") : t("artifacts.el.count", { n: boards.length })}</span>
        <span className="af-ed-what-text">{one ? boardName(one) : ""}</span>
      </div>
      <AlignRow count={boards.length} onAlign={onAlign} onDistribute={onDistribute} />
      {one && (
        <>
          <Section name="size" title={t("artifacts.el.size")}>
            <Row label={t("artifacts.el.width")}>
              <NumberField label="px" after name={t("artifacts.edit.width")} value={`${tidy(one.w)}px`} unit="px" min={40} max={8000} onCommit={(value) => patch("w", value)} />
            </Row>
            <Row label={t("artifacts.el.height")}>
              <NumberField label="px" after name={t("artifacts.edit.height")} value={`${tidy(one.h)}px`} unit="px" min={40} max={8000} onCommit={(value) => patch("h", value)} />
            </Row>
            <Row label={t("artifacts.el.position")}>
              <NumberField label="X" name={t("artifacts.el.x")} value={`${tidy(one.x)}px`} unit="px" onCommit={(value) => patch("x", value)} />
              <NumberField label="Y" name={t("artifacts.el.y")} value={`${tidy(one.y)}px`} unit="px" onCommit={(value) => patch("y", value)} />
            </Row>
            <Row label={t("artifacts.el.radius")} hint={t("artifacts.el.radius.name")}>
              <NumberField label="px" after name={t("artifacts.el.radius.name")} value={`${tidy(one.radius)}px`} unit="px" min={0} onCommit={(value) => patch("radius", value)} />
            </Row>
          </Section>
          {onExport && (
            <Section name="export" title={t("artifacts.edit.export")} fold>
              <div className="af-ed-actions">
                <Button size="sm" icon="download" data-export-board="png" onClick={() => onExport(one.path, "png")}>PNG</Button>
                <Button size="sm" icon="download" data-export-board="svg" onClick={() => onExport(one.path, "svg")}>SVG</Button>
              </div>
            </Section>
          )}
        </>
      )}
    </div>
  );
}
