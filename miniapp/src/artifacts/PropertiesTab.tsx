// The properties of the chosen element: its size, where it sits, how it lays out what it holds, how
// it is painted, its type, its effects, where it leads, and its attributes as written. Every control
// reads the element's inline style from the source where it has one, and the page's resolved value
// where it has none (drawn quieter: it comes from a rule or a parent, and setting it here writes it
// inline); every change is one edit of that inline style, made on all the chosen elements at once.
//
// The panel is rows of a name and its field under headed sections. A section's title shuts it, its
// plus brings out the fields most elements leave alone (the least and most a size may be, the
// margins, how a row spreads its items), and the two that are errands rather than properties
// (Export, Advanced) stay shut until asked for.

import { useState, type ReactNode } from "react";
import { Icon, type IconName } from "../icons";
import { plural, t } from "../i18n";
import { Button, IconButton, Select, Switch } from "../ui/primitives";
import { blurOf, formatShadow, gridCount, gridTemplate, gridUniform, parseColor, parseShadow, readQuantity, trimNumber, withBlur, type Shadow } from "./cssvalues";
import type { EditorHub, LiveElement } from "./editor";
import { Glyph, type GlyphName } from "./canvas/glyphs";
import { ColorField, NumberField, Section, Slider } from "./fields";
import { addressOf, applySplices, attrOf, inlineValue, parseSource, type ElementNode } from "./source";

type Props = {
  hub: EditorHub;
  node: ElementNode;
  live: LiveElement | null;
  count: number;
  caption: string;
  palette: readonly string[];
  fonts: readonly string[];
  /** Save the chosen element as a file; absent where the artifact cannot be exported. */
  onExport?: (format: "png" | "svg") => void;
};

type StyleProps = Record<string, string | null>;

/** One of a few, drawn as glyphs: a direction, an alignment. */
function IconChoice<T extends string>({ value, options, onChange, label }: { value: T | null; options: { id: T; icon: IconName; name: string; turn?: number }[]; onChange: (id: T) => void; label: string }) {
  return (
    <div className="segmented inline sm af-ed-choice" role="radiogroup" aria-label={label}>
      {options.map((option) => (
        <button key={option.id} type="button" role="radio" aria-checked={value === option.id} aria-label={option.name} title={option.name} className={value === option.id ? "on" : ""} data-value={option.id} onClick={() => onChange(option.id)}>
          <span style={option.turn ? { display: "inline-flex", transform: `rotate(${option.turn}deg)` } : undefined}><Icon name={option.icon} size={16} /></span>
        </button>
      ))}
    </div>
  );
}

const PLACES = ["flex-start", "center", "flex-end"] as const;
type Place = (typeof PLACES)[number];

/** Where a flex box puts what it holds, as nine places on a square: across the page and down it,
 *  whichever way the box runs. A box that spreads its items out or stretches them has no one place,
 *  and none is marked; a press still sets one. */
function AlignPad({ column, justify, align, onChange }: { column: boolean; justify: string; align: string; onChange: (justify: Place, align: Place) => void }) {
  const across = ["left", "center", "right"] as const;
  const down = ["top", "middle", "bottom"] as const;
  return (
    <div className="af-ed-pad" role="radiogroup" aria-label={t("artifacts.edit.pad")}>
      {PLACES.flatMap((y, row) => PLACES.map((x, col) => {
        const on = column ? justify === y && align === x : justify === x && align === y;
        const name = `${t(`artifacts.edit.pad.${down[row]}`)}, ${t(`artifacts.edit.pad.${across[col]}`)}`;
        return (
          <button key={`${row}${col}`} type="button" role="radio" aria-checked={on} aria-label={name} title={name} className={on ? "on" : ""} data-place={`${down[row]}-${across[col]}`} onClick={() => (column ? onChange(y, x) : onChange(x, y))}>
            <span />
          </button>
        );
      }))}
    </div>
  );
}

function Row({ label, children }: { label?: string; children: ReactNode }) {
  return <div className="af-ed-row">{label && <span className="af-ed-row-label" title={label}>{label}</span>}{children}</div>;
}

/** A line of text written once it is left or Enter is pressed: a font, an address, a class. */
function TextField({ name, value, placeholder, list, onCommit }: { name: string; value: string; placeholder?: string; list?: string; onCommit: (value: string) => void }) {
  const [draft, setDraft] = useState<string | null>(null);
  return (
    <input
      className="af-ed-text"
      aria-label={name}
      list={list}
      value={draft ?? value}
      placeholder={placeholder}
      spellCheck={false}
      autoComplete="off"
      onChange={(event) => setDraft(event.target.value)}
      onBlur={() => { if (draft !== null && draft.trim() !== value) onCommit(draft.trim()); setDraft(null); }}
      onKeyDown={(event) => { if (event.key === "Enter") (event.target as HTMLInputElement).blur(); else if (event.key === "Escape") { event.stopPropagation(); setDraft(null); } }}
    />
  );
}

const ATTRIBUTE_NAME = /^[A-Za-z_:][-A-Za-z0-9_:.]*$/;
/** What the anchor an element is wrapped in is given, so that being a link changes nothing else
 *  about it: no box of its own between the element and its parent's layout, no colour, no line. */
const LINK_STYLE = "display: contents; color: inherit; text-decoration: none;";

function px(value: string | undefined): number {
  return readQuantity(value)?.n ?? 0;
}

const SIDES = ["top", "right", "bottom", "left"] as const;
const CORNERS = ["top-left", "top-right", "bottom-right", "bottom-left"] as const;
const CORNER_KEYS = ["borderTopLeftRadius", "borderTopRightRadius", "borderBottomRightRadius", "borderBottomLeftRadius"] as const;
const SIDE_KEYS = ["paddingTop", "paddingRight", "paddingBottom", "paddingLeft"] as const;
const MARGIN_KEYS = ["marginTop", "marginRight", "marginBottom", "marginLeft"] as const;

type SizeMode = "fixed" | "hug" | "fill";

export function PropertiesTab({ hub, node, live, count, caption, palette, fonts, onExport }: Props) {
  const computed = live?.computed ?? {};
  const inline = (name: string) => inlineValue(node, name);
  const has = (name: string) => inline(name) !== null;
  const shown = (name: string, key: string) => inline(name) ?? computed[key] ?? "";
  const preview = (props: StyleProps) => hub.preview(props);
  const commit = (props: StyleProps) => { hub.edit((targets) => ({ kind: "style", targets, props })); };
  const num = (label: ReactNode, name: string, css: string, key: string, options: { unit?: string; min?: number; max?: number; step?: number; base?: number; normal?: string; after?: boolean } = {}) => {
    // What the page resolved is a measurement, to a thousandth of a pixel (`695.078px`); shown
    // for an element that sets nothing of its own, it is rounded to what anyone would type.
    const measured = readQuantity(computed[key]);
    const raw = inline(css) ?? (measured && measured.unit === "px" ? `${Math.round(measured.n * 10) / 10}px` : computed[key] ?? "");
    // A unit drawn after the value is the value's own: `100%` is not followed by `px`, nor is `auto`.
    const own = readQuantity(raw);
    const mark = options.after && typeof label === "string" && label === (options.unit ?? "px") ? (own && own.unit === label ? label : "") : label;
    return (
      <NumberField
        label={mark}
        name={name}
        value={options.normal !== undefined && (raw === "normal" || raw === "auto" || raw === "none") ? options.normal : raw}
        set={has(css)}
        unit={options.unit ?? "px"}
        min={options.min}
        max={options.max}
        step={options.step}
        base={options.base}
        after={options.after}
        onPreview={(value) => preview({ [css]: value })}
        onCommit={(value) => commit({ [css]: value })}
      />
    );
  };

  // -- size ---------------------------------------------------------------------------------------
  const parentDisplay = live?.parent?.display ?? "";
  const parentFlex = parentDisplay.includes("flex");
  const mainAxis = parentFlex ? (live!.parent!.flexDirection.startsWith("column") ? "height" : "width") : null;
  const grows = () => {
    const flex = inline("flex");
    const grow = inline("flex-grow");
    return (!!flex && /^[1-9]/.test(flex.trim())) || (!!grow && Number(grow) > 0);
  };
  const absolute = (inline("position") ?? computed.position) === "absolute";
  // A box that is laid out as a block of its own (not a word in a line) is as wide as the room it
  // is given unless something says otherwise.
  const blockLevel = /^(block|flex|grid|list-item|flow-root|table)$/.test(computed.display ?? "");
  // Across a flex parent a child is stretched unless it or the parent says otherwise.
  const stretched = () => {
    const self = inline("align-self");
    if (self && self !== "auto") return self === "stretch";
    return /^(normal|stretch|)$/.test(live?.parent?.alignItems ?? "");
  };
  const sizeMode = (axis: "width" | "height"): SizeMode => {
    const value = inline(axis);
    if (parentFlex && mainAxis === axis && grows()) return "fill";
    if (value === "100%") return "fill";
    if (value && /^(fit-content|max-content|min-content)$/.test(value)) return "hug";
    if (value && value !== "auto") return "fixed";
    // No size of its own: the layout around it decides, and the panel says what that comes to. A
    // heading with no width is as wide as its column, and calling that "hug" would be wrong.
    if (absolute) return "hug";
    if (parentFlex) return mainAxis !== axis && stretched() ? "fill" : "hug";
    if (axis === "width" && (blockLevel || parentDisplay.includes("grid"))) return "fill";
    return "hug";
  };
  const setSize = (axis: "width" | "height", mode: SizeMode) => {
    const main = parentFlex && mainAxis === axis;
    const cross = parentFlex && mainAxis !== axis;
    const props: StyleProps = {};
    if (main) Object.assign(props, { flex: null, "flex-grow": null });
    if (mode === "fixed") {
      props[axis] = `${Math.round(axis === "width" ? live?.rect.w ?? px(computed.width) : live?.rect.h ?? px(computed.height))}px`;
      if (cross && inline("align-self") === "stretch") props["align-self"] = null;
    } else if (mode === "hug") {
      // In a flex parent a child stretches across by default; hugging has to say otherwise. So has
      // a block's width, which is the whole row unless it is told to fit what it holds.
      props[axis] = !parentFlex && !absolute && axis === "width" && (blockLevel || parentDisplay.includes("grid")) ? "fit-content" : null;
      if (cross) props["align-self"] = "flex-start";
    } else if (main) {
      props[axis] = null;
      props.flex = "1";
    } else if (cross) {
      props[axis] = null;
      props["align-self"] = "stretch";
    } else props[axis] = axis === "width" && blockLevel && !absolute ? null : "100%";
    commit(props);
  };
  const sizeOptions = [
    { id: "fixed" as const, label: t("artifacts.edit.size.fixed") },
    { id: "hug" as const, label: t("artifacts.edit.size.hug") },
    { id: "fill" as const, label: t("artifacts.edit.size.fill") },
  ];

  // -- layout ---------------------------------------------------------------------------------------
  const display = inline("display") ?? computed.display ?? "block";
  const layout: "block" | "flex" | "grid" = display.includes("flex") ? "flex" : display.includes("grid") ? "grid" : "block";
  const direction = (inline("flex-direction") ?? computed.flexDirection ?? "row").startsWith("column") ? "column" : "row";
  const wraps = (inline("flex-wrap") ?? computed.flexWrap ?? "nowrap").startsWith("wrap");
  const align = inline("align-items") ?? computed.alignItems ?? "normal";
  const justify = inline("justify-content") ?? computed.justifyContent ?? "normal";
  const columns = inline("grid-template-columns");
  const ownColumns = columns !== null && !gridUniform(columns);
  const paddings = SIDES.map((side, index) => inline(`padding-${side}`) ?? computed[SIDE_KEYS[index]] ?? "0px");
  const [splitPadding, setSplitPadding] = useState<boolean | null>(null);
  const paddingSplit = splitPadding ?? !paddings.every((value) => value === paddings[0]);
  const writePadding = (values: string[]): StyleProps => ({
    padding: values.every((value) => value === values[0]) ? values[0] : values.join(" "),
    "padding-top": null, "padding-right": null, "padding-bottom": null, "padding-left": null,
  });

  // -- appearance -----------------------------------------------------------------------------------
  const background = inline("background");
  // A plain colour or a variable written as the shorthand is edited where it is written.
  const fillIn = background !== null && !inline("background-color") && (parseColor(background) || /^var\(/.test(background)) ? "background" : "background-color";
  const fill = fillIn === "background" ? background! : inline("background-color") ?? computed.backgroundColor ?? "";
  const opacity = Math.round((readQuantity(inline("opacity") ?? computed.opacity)?.n ?? 1) * 100);
  const radii = CORNERS.map((corner, index) => inline(`border-${corner}-radius`) ?? computed[CORNER_KEYS[index]] ?? "0px");
  const [splitRadius, setSplitRadius] = useState<boolean | null>(null);
  const radiusSplit = splitRadius ?? !radii.every((value) => value === radii[0]);
  const radiusWhole = inline("border-radius");
  const writeRadius = (values: string[]): StyleProps => ({
    "border-radius": values.every((value) => value === values[0]) ? values[0] : values.join(" "),
    "border-top-left-radius": null, "border-top-right-radius": null, "border-bottom-right-radius": null, "border-bottom-left-radius": null,
  });
  const border = { width: computed.borderTopWidth ?? "0px", style: computed.borderTopStyle ?? "none", color: computed.borderTopColor ?? "#000000" };
  const writeBorder = (next: Partial<typeof border>): StyleProps => {
    const merged = { ...border, ...next };
    const width = px(merged.width);
    // A width asked for on an element with no border style gets a solid one, or nothing would show.
    const style = merged.style === "none" && next.style === undefined && width > 0 ? "solid" : merged.style;
    const none = style === "none" || width <= 0;
    return { border: none ? null : `${trimNumber(width)}px ${style} ${merged.color}`, "border-width": null, "border-style": null, "border-color": null };
  };

  // -- typography and effects -------------------------------------------------------------------------
  const textAlign = (inline("text-align") ?? computed.textAlign ?? "start").replace("start", "left").replace("end", "right");
  const weight = String(readQuantity(inline("font-weight") ?? computed.fontWeight)?.n ?? ((inline("font-weight") ?? computed.fontWeight) === "bold" ? 700 : 400));
  const familyValue = inline("font-family") ?? computed.fontFamily ?? "";
  const shadow = parseShadow(inline("box-shadow") ?? computed.boxShadow);
  const setShadow = (next: Partial<Shadow>, write: (props: StyleProps) => void) => write({ "box-shadow": formatShadow({ ...(shadow ?? { x: 0, y: 4, blur: 12, spread: 0, color: "rgba(0, 0, 0, 0.2)", inset: false }), ...next }) });
  const filter = inline("filter") ?? computed.filter ?? "none";
  const shadowNum = (label: string, name: string, key: "x" | "y" | "blur" | "spread", min?: number) => (
    <NumberField label={label} name={name} value={`${shadow?.[key] ?? 0}px`} unit="px" min={min}
      onPreview={(value) => setShadow({ [key]: px(value) }, preview)} onCommit={(value) => setShadow({ [key]: px(value ?? "0") }, commit)} />
  );

  // -- growing, margins, and where the element sits in its parent ---------------------------------
  // `flex: 1` written by the agent is kept in its own words: a grow typed here changes the number
  // in it and leaves the rest of the shorthand as it was.
  const flexShort = inline("flex");
  const growShown = inline("flex-grow") ?? (flexShort && /^\d*\.?\d+$/.test(flexShort.trim()) ? flexShort.trim() : computed.flexGrow ?? "0");
  const writeGrow = (value: string | null): StyleProps => {
    const n = value === null ? null : trimNumber(Math.max(0, px(value)));
    if (flexShort && /^\d*\.?\d+$/.test(flexShort.trim())) return { flex: n === null || n === "0" ? null : n, "flex-grow": null };
    return { "flex-grow": n };
  };
  const margins = SIDES.map((side, index) => inline(`margin-${side}`) ?? computed[MARGIN_KEYS[index]] ?? "0px");
  const parentColumn = parentFlex && live!.parent!.flexDirection.startsWith("column");
  /** The element put at one edge or the middle of its parent, across or down. Along a row's run
   *  that is done with the free room (an `auto` margin takes it), across it with `align-self`; one
   *  placed by hand is pinned to the edge. Down a plain block nothing can be said: its children
   *  follow one another, so those three are not offered. */
  const place = (axis: "x" | "y", to: "start" | "center" | "end"): StyleProps => {
    const [before, after] = axis === "x" ? ["left", "right"] : ["top", "bottom"];
    if (absolute) {
      return to === "center"
        ? { [before]: "0px", [after]: "0px", [`margin-${before}`]: "auto", [`margin-${after}`]: "auto" }
        : { [before]: to === "start" ? "0px" : "auto", [after]: to === "end" ? "0px" : "auto", [`margin-${before}`]: null, [`margin-${after}`]: null };
    }
    const along = parentFlex ? (axis === "x") !== parentColumn : axis === "x";
    if (along) return { [`margin-${before}`]: to === "start" ? null : "auto", [`margin-${after}`]: to === "end" ? null : "auto" };
    return { "align-self": to === "start" ? "flex-start" : to === "end" ? "flex-end" : "center" };
  };
  const placeable = (axis: "x" | "y") => absolute || parentFlex || axis === "x";
  const places: { how: string; glyph: GlyphName; axis: "x" | "y"; to: "start" | "center" | "end" }[] = [
    { how: "left", glyph: "align-left", axis: "x", to: "start" }, { how: "center", glyph: "align-center", axis: "x", to: "center" }, { how: "right", glyph: "align-right", axis: "x", to: "end" },
    { how: "top", glyph: "align-top", axis: "y", to: "start" }, { how: "middle", glyph: "align-middle", axis: "y", to: "center" }, { how: "bottom", glyph: "align-bottom", axis: "y", to: "end" },
  ];

  // -- where it leads, and its attributes as written -----------------------------------------------
  const board = hub.selection?.board ?? null;
  const doc = board ? hub.editor(board)?.doc ?? null : null;
  /** The anchor the element is, or the nearest one it is inside: a link is that anchor's address. */
  const anchor = (() => {
    for (let at: ElementNode | null = node; at; at = at.parent !== null && doc ? doc.elements[at.parent] ?? null : null) if (at.tag === "a") return at;
    return null;
  })();
  const destination = anchor ? attrOf(anchor, "href") ?? "" : "";
  const setDestination = (value: string) => {
    if (!board || !doc) return;
    if (anchor) { hub.apply(board, { kind: "attr", targets: [addressOf(anchor)], name: "href", value: value || null }); return; }
    if (!value || node.implied || !node.sound) return;
    // Not an anchor and not inside one: it is wrapped in one, in the source, and the page read
    // again. The wrap is refused when HTML would read the result as another tree (an anchor
    // around a table's row), exactly as the editor's own wraps are.
    const open = `<a href="${value.replace(/&/g, "&amp;").replace(/"/g, "&quot;")}" style="${LINK_STYLE}">`;
    const source = applySplices(doc.source, [{ start: node.start, end: node.start, text: open }, { start: node.end, end: node.end, text: "</a>" }]);
    const next = parseSource(source);
    const wrapper = next.elements[node.tid];
    if (next.elements.length !== doc.elements.length + 1 || !wrapper || wrapper.tag !== "a" || wrapper.size !== node.size + 1) { hub.refuse("reparse"); return; }
    hub.apply(board, { kind: "replace", source });
  };
  const setAttribute = (name: string, value: string | null) => { hub.edit((targets) => ({ kind: "attr", targets, name, value })); };
  const others = node.attrs.filter((attr) => !["style", "class", "id"].includes(attr.name.toLowerCase()) && !(node === anchor && attr.name.toLowerCase() === "href"));
  const addAttribute = (text: string) => {
    const match = /^([^\s=]+)\s*(?:=\s*(?:"([^"]*)"|'([^']*)'|(.*)))?$/.exec(text);
    if (!match || !ATTRIBUTE_NAME.test(match[1]) || match[1].toLowerCase() === "style") return;
    setAttribute(match[1], match[2] ?? match[3] ?? match[4] ?? "");
  };

  const alignOptions = [
    { id: "flex-start", label: t("artifacts.edit.align.start") },
    { id: "center", label: t("artifacts.edit.align.center") },
    { id: "flex-end", label: t("artifacts.edit.align.end") },
    { id: "stretch", label: t("artifacts.edit.align.stretch") },
    { id: "baseline", label: t("artifacts.edit.align.baseline") },
  ];
  const justifyOptions = [
    { id: "flex-start", label: t("artifacts.edit.align.start") },
    { id: "center", label: t("artifacts.edit.align.center") },
    { id: "flex-end", label: t("artifacts.edit.align.end") },
    { id: "space-between", label: t("artifacts.edit.justify.between") },
    { id: "space-around", label: t("artifacts.edit.justify.around") },
  ];
  const known = (value: string, options: { id: string }[], fallback: string) => {
    const clean = value.replace(/^start$/, "flex-start").replace(/^end$/, "flex-end").replace(/^normal$/, fallback);
    return options.some((option) => option.id === clean) ? clean : fallback;
  };

  const borderOn = border.style !== "none" && px(border.width) > 0;
  const borderStyles = ["none", "solid", "dashed", "dotted"] as const;
  const texty = node.text !== null || !!live?.editable;

  return (
    <div className="af-ed-props">
      <div className="af-ed-what">
        <code className="af-ed-tag">{node.tag}</code>
        <span className="af-ed-what-text">{count > 1 ? plural("artifacts.edit.count", count) : caption}</span>
        <IconButton icon="copy" size={28} label={t("artifacts.edit.duplicate")} kbd="Ctrl+D" onClick={() => { hub.edit((targets) => ({ kind: "duplicate", targets })); }} />
        <IconButton icon="columns" size={28} label={t("artifacts.edit.wrap.flex")} kbd="Ctrl+G" onClick={() => { hub.edit((targets) => ({ kind: "wrap", targets, css: WRAP_FLEX })); }} />
        <IconButton icon="grid" size={28} label={t("artifacts.edit.wrap.grid")} onClick={() => { hub.edit((targets) => ({ kind: "wrap", targets, css: WRAP_GRID })); }} />
        <IconButton icon="trash" size={28} label={t("artifacts.edit.delete")} kbd="Del" onClick={() => { hub.edit((targets) => ({ kind: "remove", targets })); }} />
      </div>
      <div className="cv-align" role="group" aria-label={t("artifacts.edit.place")} data-place-row="">
        {places.map((item) => (
          <button key={item.how} type="button" className="cv-align-btn" disabled={!placeable(item.axis)} aria-label={t(`artifacts.align.${item.how}`)} title={t(`artifacts.align.${item.how}`)} data-place={item.how} onClick={() => commit(place(item.axis, item.to))}>
            <Glyph name={item.glyph} />
          </button>
        ))}
      </div>

      <Section
        name="size"
        title={t("artifacts.edit.size")}
        moreOpen={["min-width", "max-width", "min-height", "max-height"].some(has)}
        more={
          <>
            <Row label={t("artifacts.edit.min")}>
              {num("W", t("artifacts.edit.width.min"), "min-width", "minWidth", { min: 0, normal: "" })}
              {num("H", t("artifacts.edit.height.min"), "min-height", "minHeight", { min: 0, normal: "" })}
            </Row>
            <Row label={t("artifacts.edit.max")}>
              {num("W", t("artifacts.edit.width.max"), "max-width", "maxWidth", { min: 0, normal: "" })}
              {num("H", t("artifacts.edit.height.max"), "max-height", "maxHeight", { min: 0, normal: "" })}
            </Row>
          </>
        }
      >
        {(["width", "height"] as const).map((axis) => (
          <Row key={axis} label={t(axis === "width" ? "artifacts.edit.width" : "artifacts.edit.height")}>
            {num("px", t(axis === "width" ? "artifacts.edit.width" : "artifacts.edit.height"), axis, axis, { min: 0, after: true, base: axis === "width" ? live?.rect.w : live?.rect.h })}
            <Select value={sizeMode(axis)} options={sizeOptions} onChange={(mode) => setSize(axis, mode)} label={t(axis === "width" ? "artifacts.edit.width.mode" : "artifacts.edit.height.mode")} className="af-ed-mode" />
          </Row>
        ))}
        <Row label={t("artifacts.edit.position")}>
          <Select
            value={absolute ? "absolute" : "inline"}
            options={[{ id: "inline", label: t("artifacts.edit.position.inline") }, { id: "absolute", label: t("artifacts.edit.position.absolute") }]}
            onChange={(next) => commit(next === "absolute" ? { position: "absolute", left: inline("left") ?? "0px", top: inline("top") ?? "0px" } : { position: null, left: null, top: null, right: null, bottom: null })}
            label={t("artifacts.edit.position")}
          />
        </Row>
        {absolute && (
          <Row label={t("artifacts.edit.offset")}>
            {num("X", t("artifacts.edit.left"), "left", "left", { normal: "0px" })}
            {num("Y", t("artifacts.edit.top"), "top", "top", { normal: "0px" })}
          </Row>
        )}
        <Row label={t("artifacts.edit.grow")}>
          <NumberField label="" name={t("artifacts.edit.grow.name")} value={growShown} set={has("flex-grow") || has("flex")} unit="" min={0} step={1}
            onPreview={(value) => preview(writeGrow(value))} onCommit={(value) => commit(writeGrow(value))} />
        </Row>
      </Section>

      <Section
        name="layout"
        title={t("artifacts.edit.layout")}
        moreOpen={SIDES.some((side) => has(`margin-${side}`)) || has("margin") || has("flex-wrap") || ownColumns}
        more={
          <>
            <div className="af-ed-row"><span className="af-ed-row-label">{t("artifacts.edit.margin")}</span></div>
              <div className="af-ed-quad">
                {SIDES.map((side, index) => (
                  <NumberField key={side} label={SIDE_LETTERS[index]} name={t(`artifacts.edit.margin.${side}`)} value={margins[index]} set={has("margin") || has(`margin-${side}`)} unit="px"
                    onPreview={(value) => preview({ [`margin-${side}`]: value })} onCommit={(value) => commit({ [`margin-${side}`]: value })} />
                ))}
              </div>
            {layout === "flex" && (
              <>
                <Row label={t("artifacts.edit.align")}>
                  <Select value={known(align, alignOptions, "stretch")} options={alignOptions} onChange={(next) => commit({ "align-items": next })} label={t("artifacts.edit.align")} />
                </Row>
                <Row label={t("artifacts.edit.justify")}>
                  <Select value={known(justify, justifyOptions, "flex-start")} options={justifyOptions} onChange={(next) => commit({ "justify-content": next })} label={t("artifacts.edit.justify")} />
                </Row>
                <Row label={t("artifacts.edit.wrap.short")}>
                  <Switch checked={wraps} onChange={(next) => commit({ "flex-wrap": next ? "wrap" : null })} label={t("artifacts.edit.wrap")} />
                </Row>
              </>
            )}
            {layout === "grid" && ownColumns && (
              // Tracks the agent wrote its own way (`1fr 360px`) are more than a count: they are
              // shown as written and edited as text, and the count above replaces them only when asked.
              <Row label={t("artifacts.edit.columns.own")}>
                <TextField name={t("artifacts.edit.columns.own.name")} value={columns ?? ""} onCommit={(next) => { if (next) commit({ "grid-template-columns": next }); }} />
              </Row>
            )}
          </>
        }
      >
        <Row label={t("artifacts.edit.layout")}>
          <Select
            value={layout}
            options={[{ id: "block", label: t("artifacts.edit.layout.block") }, { id: "flex", label: t("artifacts.edit.layout.flex") }, { id: "grid", label: t("artifacts.edit.layout.grid") }]}
            onChange={(next) => commit(next === "grid"
              ? { display: "grid", "grid-template-columns": has("grid-template-columns") ? inline("grid-template-columns") : gridTemplate(2) }
              : { display: next })}
            label={t("artifacts.edit.layout")}
          />
        </Row>
        {layout === "flex" && (
          <>
            <Row label={t("artifacts.edit.direction")}>
              <IconChoice
                value={direction}
                options={[{ id: "row", icon: "down", turn: -90, name: t("artifacts.edit.direction.row") }, { id: "column", icon: "down", name: t("artifacts.edit.direction.column") }]}
                onChange={(next) => commit({ "flex-direction": next })}
                label={t("artifacts.edit.direction")}
              />
            </Row>
            <Row label={t("artifacts.edit.inside")}>
              <AlignPad column={direction === "column"} justify={known(justify, justifyOptions, "flex-start")} align={known(align, alignOptions, "stretch")} onChange={(main, cross) => commit({ "justify-content": main, "align-items": cross })} />
            </Row>
            <Row label={t("artifacts.edit.gap")}>
              {num("px", t("artifacts.edit.gap.name"), "gap", "columnGap", { min: 0, normal: "0px", after: true })}
            </Row>
          </>
        )}
        {layout === "grid" && (
          <>
            <Row label={t("artifacts.edit.columns")}>
              <NumberField label="" name={t("artifacts.edit.columns.name")} value={String(gridCount(inline("grid-template-columns") ?? computed.gridTemplateColumns) || 1)} set={has("grid-template-columns")} unit="" min={1} max={24}
                onPreview={(value) => preview({ "grid-template-columns": gridTemplate(px(value)) })} onCommit={(value) => commit({ "grid-template-columns": value === null ? null : gridTemplate(px(value)) })} />
            </Row>
            <Row label={t("artifacts.edit.rows")}>
              <NumberField label="" name={t("artifacts.edit.rows.name")} value={has("grid-template-rows") ? String(gridCount(inline("grid-template-rows"))) : ""} set={has("grid-template-rows")} unit="" min={1} max={24} base={gridCount(computed.gridTemplateRows) || 1}
                onPreview={(value) => preview({ "grid-template-rows": gridTemplate(px(value)) })} onCommit={(value) => commit({ "grid-template-rows": value === null ? null : gridTemplate(px(value)) })} />
            </Row>
            <Row label={t("artifacts.edit.gap")}>
              {num("px", t("artifacts.edit.gap.name"), "gap", "columnGap", { min: 0, normal: "0px", after: true })}
            </Row>
          </>
        )}
        <Row label={t("artifacts.edit.padding")}>
          {paddingSplit ? <span className="af-ed-mixed">{paddings.map((value) => trimNumber(px(value))).join(" · ")}</span> : (
            <NumberField label="px" after name={t("artifacts.edit.padding.name")} value={paddings[0]} set={has("padding")} unit="px" min={0}
              onPreview={(value) => preview({ padding: value })} onCommit={(value) => commit(value === null ? { padding: null, "padding-top": null, "padding-right": null, "padding-bottom": null, "padding-left": null } : writePadding([value, value, value, value]))} />
          )}
          <IconButton icon={paddingSplit ? "unlink" : "link"} size={28} pressed={!paddingSplit} label={t("artifacts.edit.padding.link")} onClick={() => setSplitPadding(!paddingSplit)} />
        </Row>
        {paddingSplit && (
          <div className="af-ed-quad">
            {SIDES.map((side, index) => (
              <NumberField key={side} label={SIDE_LETTERS[index]} name={t(`artifacts.edit.padding.${side}`)} value={paddings[index]} set={has("padding") || has(`padding-${side}`)} unit="px" min={0}
                onPreview={(value) => preview({ [`padding-${side}`]: value })}
                onCommit={(value) => commit(writePadding(paddings.map((current, at) => (at === index ? value ?? "0px" : current))))} />
            ))}
          </div>
        )}
      </Section>

      <Section name="appearance" title={t("artifacts.edit.appearance")}>
        <Row label={t("artifacts.edit.fill")}>
          <ColorField name={t("artifacts.edit.fill")} value={fill} resolved={computed.backgroundColor} set={has(fillIn)} palette={palette} none={t("artifacts.edit.fill.none")} onPreview={(value) => preview({ [fillIn]: value })} onCommit={(value) => commit({ [fillIn]: value })} />
        </Row>
        <Row label={t("artifacts.edit.opacity")}>
          <NumberField label="%" after name={t("artifacts.edit.opacity.name")} value={`${opacity}%`} set={has("opacity")} unit="%" min={0} max={100}
            onPreview={(value) => preview({ opacity: trimNumber(px(value) / 100) })} onCommit={(value) => commit({ opacity: value === null || px(value) >= 100 ? null : trimNumber(px(value) / 100) })} />
          <Slider name={t("artifacts.edit.opacity.slider")} value={opacity} onPreview={(value) => preview({ opacity: trimNumber(value / 100) })} onCommit={(value) => commit({ opacity: value >= 100 ? null : trimNumber(value / 100) })} />
        </Row>
        <Row label={t("artifacts.edit.radius")}>
          {radiusSplit ? <span className="af-ed-mixed">{radii.map((value) => trimNumber(px(value))).join(" · ")}</span> : (
            <NumberField label="px" after name={t("artifacts.edit.radius.name")} value={radiusWhole && !readQuantity(radiusWhole) && !radiusWhole.includes(" ") ? radiusWhole : radii[0]} set={radiusWhole !== null} unit="px" min={0}
              onPreview={(value) => preview({ "border-radius": value })} onCommit={(value) => commit(value === null ? { "border-radius": null } : writeRadius([value, value, value, value]))} />
          )}
          <IconButton icon={radiusSplit ? "unlink" : "link"} size={28} pressed={!radiusSplit} label={t("artifacts.edit.radius.link")} onClick={() => setSplitRadius(!radiusSplit)} />
        </Row>
        {radiusSplit && (
          <div className="af-ed-quad">
            {CORNERS.map((corner, index) => (
              <NumberField key={corner} label={CORNER_MARKS[index]} name={t(`artifacts.edit.radius.${corner}`)} value={radii[index]} set={radiusWhole !== null || has(`border-${corner}-radius`)} unit="px" min={0}
                onPreview={(value) => preview({ [`border-${corner}-radius`]: value })}
                onCommit={(value) => commit(writeRadius(radii.map((current, at) => (at === index ? value ?? "0px" : current))))} />
            ))}
          </div>
        )}
        <Row label={t("artifacts.edit.border")}>
          <div className="segmented inline sm af-ed-choice af-ed-border" role="radiogroup" aria-label={t("artifacts.edit.border.style")}>
            {borderStyles.map((style) => {
              const on = (borderOn ? border.style : "none") === style;
              return (
                <button key={style} type="button" role="radio" aria-checked={on} aria-label={t(`artifacts.edit.border.${style}`)} title={t(`artifacts.edit.border.${style}`)} className={on ? "on" : ""} data-value={style}
                  onClick={() => commit(writeBorder({ style, width: px(border.width) > 0 || style === "none" ? border.width : "1px" }))}>
                  <span className={`af-ed-stroke ${style}`} />
                </button>
              );
            })}
          </div>
        </Row>
        {borderOn && (
          <>
            <Row label={t("artifacts.edit.border.width.short")}>
              <NumberField label="px" after name={t("artifacts.edit.border.width")} value={border.width} set={has("border") || has("border-width")} unit="px" min={0}
                onPreview={(value) => preview(writeBorder({ width: value }))} onCommit={(value) => commit(writeBorder({ width: value ?? "0px" }))} />
            </Row>
            <Row label={t("artifacts.edit.color")}>
              <ColorField name={t("artifacts.edit.border.color")} value={border.color} palette={palette} onPreview={(value) => preview(writeBorder({ color: value }))} onCommit={(value) => commit(writeBorder({ color: value ?? "currentColor" }))} />
            </Row>
          </>
        )}
      </Section>

      <Section name="type" title={t("artifacts.edit.type")} fold={!texty} key={texty ? "type-open" : "type-shut"}>
        <Row label={t("artifacts.edit.font")}>
          <TextField name={t("artifacts.edit.font")} list="af-ed-fonts" value={familyValue} onCommit={(next) => commit({ "font-family": next || null })} />
          <datalist id="af-ed-fonts">{fonts.map((font) => <option key={font} value={font} />)}</datalist>
        </Row>
        <Row label={t("artifacts.edit.font.size")}>
          {num("px", t("artifacts.edit.font.size.name"), "font-size", "fontSize", { min: 1, after: true })}
          <Select value={WEIGHTS.includes(weight) ? weight : "400"} options={WEIGHTS.map((id) => ({ id, label: t(`artifacts.edit.weight.${id}`) }))} onChange={(next) => commit({ "font-weight": next })} label={t("artifacts.edit.weight")} className="af-ed-mode" />
        </Row>
        <Row label={t("artifacts.edit.line")}>
          {num("", t("artifacts.edit.line.name"), "line-height", "lineHeight", { unit: "", min: 0, step: 0.1, base: 1.4 })}
        </Row>
        <Row label={t("artifacts.edit.tracking")}>
          {num("px", t("artifacts.edit.tracking.name"), "letter-spacing", "letterSpacing", { step: 0.1, normal: "0px", after: true })}
        </Row>
        <Row label={t("artifacts.edit.color")}>
          <ColorField name={t("artifacts.edit.color")} value={shown("color", "color")} resolved={computed.color} set={has("color")} palette={palette} onPreview={(value) => preview({ color: value })} onCommit={(value) => commit({ color: value })} />
        </Row>
        <Row label={t("artifacts.edit.text.align")}>
          <IconChoice
            value={textAlign}
            options={[
              { id: "left", icon: "compact", name: t("artifacts.edit.text.left") },
              { id: "center", icon: "aligncenter", name: t("artifacts.edit.text.center") },
              { id: "right", icon: "alignend", name: t("artifacts.edit.text.right") },
              { id: "justify", icon: "alignjustify", name: t("artifacts.edit.text.justify") },
            ]}
            onChange={(next) => commit({ "text-align": next })}
            label={t("artifacts.edit.text.align")}
          />
        </Row>
      </Section>

      <Section
        name="effects"
        title={t("artifacts.edit.effects")}
        action={shadow
          ? <IconButton icon="minus" size={28} label={t("artifacts.edit.shadow.remove")} onClick={() => commit({ "box-shadow": null })} />
          : <IconButton icon="plus" size={28} label={t("artifacts.edit.shadow.add")} onClick={() => setShadow({}, commit)} />}
      >
        {shadow && (
          <>
            <Row label={t("artifacts.edit.shadow.offset")}>
              {shadowNum("X", t("artifacts.edit.shadow.x"), "x")}
              {shadowNum("Y", t("artifacts.edit.shadow.y"), "y")}
            </Row>
            <Row label={t("artifacts.edit.shadow.blur")}>
              {shadowNum("", t("artifacts.edit.shadow.blur.name"), "blur", 0)}
            </Row>
            <Row label={t("artifacts.edit.shadow.spread")}>
              {shadowNum("", t("artifacts.edit.shadow.spread.name"), "spread")}
            </Row>
            <Row label={t("artifacts.edit.color")}>
              <ColorField name={t("artifacts.edit.shadow.color")} value={shadow.color} palette={palette} onPreview={(value) => setShadow({ color: value }, preview)} onCommit={(value) => setShadow({ color: value ?? "rgba(0, 0, 0, 0.2)" }, commit)} />
            </Row>
          </>
        )}
        {(shadow || blurOf(filter) > 0 || has("filter")) && (
          <Row label={t("artifacts.edit.blur")}>
            <NumberField label="px" after name={t("artifacts.edit.blur.name")} value={`${blurOf(filter)}px`} set={has("filter")} unit="px" min={0}
              onPreview={(value) => preview({ filter: withBlur(filter, px(value)) })} onCommit={(value) => commit({ filter: withBlur(filter, px(value ?? "0")) })} />
          </Row>
        )}
      </Section>

      <Section name="link" title={t("artifacts.edit.link")}>
        <Row label={t("artifacts.edit.link.to")}>
          <TextField name={t("artifacts.edit.link.name")} value={destination} placeholder="https://…" onCommit={setDestination} />
        </Row>
      </Section>

      {onExport && (
        <Section name="export" title={t("artifacts.edit.export")} fold>
          <div className="af-ed-actions">
            <Button size="sm" icon="download" data-export-element="png" onClick={() => onExport("png")}>PNG</Button>
            <Button size="sm" icon="download" data-export-element="svg" onClick={() => onExport("svg")}>SVG</Button>
          </div>
        </Section>
      )}

      <Section name="advanced" title={t("artifacts.edit.advanced")} fold>
        <Row label={t("artifacts.edit.attr.class")}>
          <TextField name={t("artifacts.edit.attr.class.name")} value={attrOf(node, "class") ?? ""} onCommit={(next) => setAttribute("class", next || null)} />
        </Row>
        <Row label={t("artifacts.edit.attr.id")}>
          <TextField name={t("artifacts.edit.attr.id.name")} value={attrOf(node, "id") ?? ""} onCommit={(next) => setAttribute("id", next || null)} />
        </Row>
        {others.map((attr) => (
          <div className="af-ed-attr" key={attr.name} data-attr={attr.name}>
            <code>{attr.name}</code>
            <TextField name={t("artifacts.edit.attr.value", { name: attr.name })} value={attr.value} onCommit={(next) => setAttribute(attr.name, next)} />
            <IconButton icon="close" size={28} label={t("artifacts.edit.attr.remove", { name: attr.name })} onClick={() => setAttribute(attr.name, null)} />
          </div>
        ))}
        <Row label={t("artifacts.edit.attr.add")}>
          <TextField key={others.length} name={t("artifacts.edit.attr.add.name")} value="" placeholder={'name="value"'} onCommit={addAttribute} />
        </Row>
      </Section>
    </div>
  );
}

/** What Ctrl+G wraps the chosen elements in, and its grid counterpart: written the way the design
 *  skill writes them, so the panel reads back what it wrote. */
export const WRAP_FLEX = "display: flex; gap: 8px;";
export const WRAP_GRID = `display: grid; grid-template-columns: ${gridTemplate(2)}; gap: 8px;`;

const WEIGHTS = ["100", "200", "300", "400", "500", "600", "700", "800", "900"];
// Marks, not words: the side or the corner a field is for, as every design tool draws them.
const SIDE_LETTERS = ["↑", "→", "↓", "←"];
const CORNER_MARKS = ["◜", "◝", "◞", "◟"];
