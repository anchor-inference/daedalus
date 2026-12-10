// The properties of the chosen element: its size, where it sits, how it lays out what it holds, how
// it is painted, its type and its effects. Every control reads the element's inline style from the
// source where it has one, and the page's resolved value where it has none (drawn quieter: it comes
// from a rule or a parent, and setting it here writes it inline); every change is one edit of that
// inline style, made on all the chosen elements at once.

import { useState, type ReactNode } from "react";
import { Icon, type IconName } from "../icons";
import { plural, t } from "../i18n";
import { IconButton, Segmented, Select, Switch } from "../ui/primitives";
import { blurOf, formatShadow, gridCount, gridTemplate, gridUniform, parseColor, parseShadow, readQuantity, trimNumber, withBlur, type Shadow } from "./cssvalues";
import type { EditorHub, LiveElement } from "./editor";
import { ColorField, NumberField, Section } from "./fields";
import { inlineValue, type ElementNode } from "./source";

type Props = { hub: EditorHub; node: ElementNode; live: LiveElement | null; count: number; caption: string; palette: readonly string[]; fonts: readonly string[] };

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
  return <div className="af-ed-row">{label && <span className="af-ed-row-label">{label}</span>}{children}</div>;
}

function px(value: string | undefined): number {
  return readQuantity(value)?.n ?? 0;
}

const SIDES = ["top", "right", "bottom", "left"] as const;
const CORNERS = ["top-left", "top-right", "bottom-right", "bottom-left"] as const;
const CORNER_KEYS = ["borderTopLeftRadius", "borderTopRightRadius", "borderBottomRightRadius", "borderBottomLeftRadius"] as const;
const SIDE_KEYS = ["paddingTop", "paddingRight", "paddingBottom", "paddingLeft"] as const;

type SizeMode = "fixed" | "hug" | "fill";

export function PropertiesTab({ hub, node, live, count, caption, palette, fonts }: Props) {
  const computed = live?.computed ?? {};
  const inline = (name: string) => inlineValue(node, name);
  const has = (name: string) => inline(name) !== null;
  const shown = (name: string, key: string) => inline(name) ?? computed[key] ?? "";
  const preview = (props: StyleProps) => hub.preview(props);
  const commit = (props: StyleProps) => { hub.edit((targets) => ({ kind: "style", targets, props })); };
  const num = (label: ReactNode, name: string, css: string, key: string, options: { unit?: string; min?: number; max?: number; step?: number; base?: number; normal?: string } = {}) => {
    // What the page resolved is a measurement, to a thousandth of a pixel (`695.078px`); shown
    // for an element that sets nothing of its own, it is rounded to what anyone would type.
    const measured = readQuantity(computed[key]);
    const raw = inline(css) ?? (measured && measured.unit === "px" ? `${Math.round(measured.n * 10) / 10}px` : computed[key] ?? "");
    return (
      <NumberField
        label={label}
        name={name}
        value={options.normal !== undefined && (raw === "normal" || raw === "auto" || raw === "none") ? options.normal : raw}
        set={has(css)}
        unit={options.unit ?? "px"}
        min={options.min}
        max={options.max}
        step={options.step}
        base={options.base}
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
  const [template, setTemplate] = useState<string | null>(null);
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
  const [family, setFamily] = useState<string | null>(null);
  const familyValue = inline("font-family") ?? computed.fontFamily ?? "";
  const shadow = parseShadow(inline("box-shadow") ?? computed.boxShadow);
  const setShadow = (next: Partial<Shadow>, write: (props: StyleProps) => void) => write({ "box-shadow": formatShadow({ ...(shadow ?? { x: 0, y: 4, blur: 12, spread: 0, color: "rgba(0, 0, 0, 0.2)", inset: false }), ...next }) });
  const filter = inline("filter") ?? computed.filter ?? "none";
  const shadowNum = (label: string, name: string, key: "x" | "y" | "blur" | "spread", min?: number) => (
    <NumberField label={label} name={name} value={`${shadow?.[key] ?? 0}px`} unit="px" min={min}
      onPreview={(value) => setShadow({ [key]: px(value) }, preview)} onCommit={(value) => setShadow({ [key]: px(value ?? "0") }, commit)} />
  );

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

      <Section title={t("artifacts.edit.size")}>
        {(["width", "height"] as const).map((axis) => (
          <div className="af-ed-pair size" key={axis}>
            {num(axis === "width" ? "W" : "H", t(axis === "width" ? "artifacts.edit.width" : "artifacts.edit.height"), axis, axis, { min: 0, base: axis === "width" ? live?.rect.w : live?.rect.h })}
            <Select value={sizeMode(axis)} options={sizeOptions} onChange={(mode) => setSize(axis, mode)} label={t(axis === "width" ? "artifacts.edit.width.mode" : "artifacts.edit.height.mode")} />
          </div>
        ))}
        <div className="af-ed-pair">
          {num(t("artifacts.edit.min.w"), t("artifacts.edit.width.min"), "min-width", "minWidth", { min: 0, normal: "" })}
          {num(t("artifacts.edit.max.w"), t("artifacts.edit.width.max"), "max-width", "maxWidth", { min: 0, normal: "" })}
        </div>
        <div className="af-ed-pair">
          {num(t("artifacts.edit.min.h"), t("artifacts.edit.height.min"), "min-height", "minHeight", { min: 0, normal: "" })}
          {num(t("artifacts.edit.max.h"), t("artifacts.edit.height.max"), "max-height", "maxHeight", { min: 0, normal: "" })}
        </div>
      </Section>

      <Section title={t("artifacts.edit.position")}>
        <Segmented
          value={absolute ? "absolute" : "inline"}
          options={[{ id: "inline", label: t("artifacts.edit.position.inline") }, { id: "absolute", label: t("artifacts.edit.position.absolute") }]}
          onChange={(next) => commit(next === "absolute" ? { position: "absolute", left: inline("left") ?? "0px", top: inline("top") ?? "0px" } : { position: null, left: null, top: null, right: null, bottom: null })}
          label={t("artifacts.edit.position")}
          className="af-ed-wide"
        />
        {absolute && (
          <div className="af-ed-pair">
            {num("X", t("artifacts.edit.left"), "left", "left", { normal: "0px" })}
            {num("Y", t("artifacts.edit.top"), "top", "top", { normal: "0px" })}
          </div>
        )}
      </Section>

      <Section title={t("artifacts.edit.layout")}>
        <Segmented
          value={layout}
          options={[{ id: "block", label: t("artifacts.edit.layout.block") }, { id: "flex", label: t("artifacts.edit.layout.flex") }, { id: "grid", label: t("artifacts.edit.layout.grid") }]}
          onChange={(next) => commit(next === "grid"
            ? { display: "grid", "grid-template-columns": has("grid-template-columns") ? inline("grid-template-columns") : gridTemplate(2) }
            : { display: next })}
          label={t("artifacts.edit.layout")}
          className="af-ed-wide"
        />
        {layout === "flex" && (
          <>
            <div className="af-ed-flex">
              <AlignPad column={direction === "column"} justify={known(justify, justifyOptions, "flex-start")} align={known(align, alignOptions, "stretch")} onChange={(main, cross) => commit({ "justify-content": main, "align-items": cross })} />
              <div className="af-ed-flex-side">
                <IconChoice
                  value={direction}
                  options={[{ id: "row", icon: "down", turn: -90, name: t("artifacts.edit.direction.row") }, { id: "column", icon: "down", name: t("artifacts.edit.direction.column") }]}
                  onChange={(next) => commit({ "flex-direction": next })}
                  label={t("artifacts.edit.direction")}
                />
                {num(t("artifacts.edit.gap"), t("artifacts.edit.gap.name"), "gap", "columnGap", { min: 0, normal: "0px" })}
              </div>
            </div>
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
        {layout === "grid" && (
          <>
            <div className="af-ed-pair">
              <NumberField label={t("artifacts.edit.columns")} name={t("artifacts.edit.columns.name")} value={String(gridCount(inline("grid-template-columns") ?? computed.gridTemplateColumns) || 1)} set={has("grid-template-columns")} unit="" min={1} max={24}
                onPreview={(value) => preview({ "grid-template-columns": gridTemplate(px(value)) })} onCommit={(value) => commit({ "grid-template-columns": value === null ? null : gridTemplate(px(value)) })} />
              <NumberField label={t("artifacts.edit.rows")} name={t("artifacts.edit.rows.name")} value={has("grid-template-rows") ? String(gridCount(inline("grid-template-rows"))) : ""} set={has("grid-template-rows")} unit="" min={1} max={24} base={gridCount(computed.gridTemplateRows) || 1}
                onPreview={(value) => preview({ "grid-template-rows": gridTemplate(px(value)) })} onCommit={(value) => commit({ "grid-template-rows": value === null ? null : gridTemplate(px(value)) })} />
            </div>
            {ownColumns && (
              // Tracks the agent wrote its own way (`1fr 360px`) are more than a count: they are
              // shown as written and edited as text, and the count above replaces them only when asked.
              <Row label={t("artifacts.edit.columns.own")}>
                <input
                  className="af-ed-text"
                  aria-label={t("artifacts.edit.columns.own.name")}
                  value={template ?? columns ?? ""}
                  spellCheck={false}
                  onChange={(event) => setTemplate(event.target.value)}
                  onBlur={() => { if (template !== null && template.trim() && template.trim() !== columns) commit({ "grid-template-columns": template.trim() }); setTemplate(null); }}
                  onKeyDown={(event) => { if (event.key === "Enter") (event.target as HTMLInputElement).blur(); else if (event.key === "Escape") { event.stopPropagation(); setTemplate(null); } }}
                />
              </Row>
            )}
            <div className="af-ed-pair">
              {num(t("artifacts.edit.gap"), t("artifacts.edit.gap.name"), "gap", "columnGap", { min: 0, normal: "0px" })}
              <span />
            </div>
          </>
        )}
        <div className="af-ed-linked">
          {paddingSplit ? (
            <div className="af-ed-quad">
              {SIDES.map((side, index) => (
                <NumberField key={side} label={SIDE_LETTERS[index]} name={t(`artifacts.edit.padding.${side}`)} value={paddings[index]} set={has("padding") || has(`padding-${side}`)} unit="px" min={0}
                  onPreview={(value) => preview({ [`padding-${side}`]: value })}
                  onCommit={(value) => commit(writePadding(paddings.map((current, at) => (at === index ? value ?? "0px" : current))))} />
              ))}
            </div>
          ) : (
            <NumberField label={t("artifacts.edit.padding")} name={t("artifacts.edit.padding.name")} value={paddings[0]} set={has("padding")} unit="px" min={0}
              onPreview={(value) => preview({ padding: value })} onCommit={(value) => commit(value === null ? { padding: null, "padding-top": null, "padding-right": null, "padding-bottom": null, "padding-left": null } : writePadding([value, value, value, value]))} />
          )}
          <IconButton icon={paddingSplit ? "unlink" : "link"} size={28} pressed={!paddingSplit} label={t("artifacts.edit.padding.link")} onClick={() => setSplitPadding(!paddingSplit)} />
        </div>
      </Section>

      <Section title={t("artifacts.edit.appearance")}>
        <Row label={t("artifacts.edit.fill")}>
          <ColorField name={t("artifacts.edit.fill")} value={fill} resolved={computed.backgroundColor} set={has(fillIn)} palette={palette} onPreview={(value) => preview({ [fillIn]: value })} onCommit={(value) => commit({ [fillIn]: value })} />
        </Row>
        <Row label={t("artifacts.edit.opacity")}>
          <NumberField label="%" after name={t("artifacts.edit.opacity")} value={`${opacity}%`} set={has("opacity")} unit="%" min={0} max={100}
            onPreview={(value) => preview({ opacity: trimNumber(px(value) / 100) })} onCommit={(value) => commit({ opacity: value === null || px(value) >= 100 ? null : trimNumber(px(value) / 100) })} />
        </Row>
        <div className="af-ed-linked">
          {radiusSplit ? (
            <div className="af-ed-quad">
              {CORNERS.map((corner, index) => (
                <NumberField key={corner} label={CORNER_MARKS[index]} name={t(`artifacts.edit.radius.${corner}`)} value={radii[index]} set={radiusWhole !== null || has(`border-${corner}-radius`)} unit="px" min={0}
                  onPreview={(value) => preview({ [`border-${corner}-radius`]: value })}
                  onCommit={(value) => commit(writeRadius(radii.map((current, at) => (at === index ? value ?? "0px" : current))))} />
              ))}
            </div>
          ) : (
            <NumberField label={t("artifacts.edit.radius")} name={t("artifacts.edit.radius.name")} value={radiusWhole && !readQuantity(radiusWhole) && !radiusWhole.includes(" ") ? radiusWhole : radii[0]} set={radiusWhole !== null} unit="px" min={0}
              onPreview={(value) => preview({ "border-radius": value })} onCommit={(value) => commit(value === null ? { "border-radius": null } : writeRadius([value, value, value, value]))} />
          )}
          <IconButton icon={radiusSplit ? "unlink" : "link"} size={28} pressed={!radiusSplit} label={t("artifacts.edit.radius.link")} onClick={() => setSplitRadius(!radiusSplit)} />
        </div>
        <div className="af-ed-pair">
          <NumberField label={t("artifacts.edit.border")} name={t("artifacts.edit.border.width")} value={border.width} set={has("border") || has("border-width")} unit="px" min={0}
            onPreview={(value) => preview(writeBorder({ width: value }))} onCommit={(value) => commit(writeBorder({ width: value ?? "0px" }))} />
          <Select
            value={["none", "solid", "dashed", "dotted"].includes(border.style) ? border.style : "solid"}
            options={[{ id: "none", label: t("artifacts.edit.border.none") }, { id: "solid", label: t("artifacts.edit.border.solid") }, { id: "dashed", label: t("artifacts.edit.border.dashed") }, { id: "dotted", label: t("artifacts.edit.border.dotted") }]}
            onChange={(next) => commit(writeBorder({ style: next, width: px(border.width) > 0 || next === "none" ? border.width : "1px" }))}
            label={t("artifacts.edit.border.style")}
          />
        </div>
        {border.style !== "none" && px(border.width) > 0 && (
          <Row label={t("artifacts.edit.border.color")}>
            <ColorField name={t("artifacts.edit.border.color")} value={border.color} palette={palette} onPreview={(value) => preview(writeBorder({ color: value }))} onCommit={(value) => commit(writeBorder({ color: value ?? "currentColor" }))} />
          </Row>
        )}
      </Section>

      <Section title={t("artifacts.edit.type")}>
        <Row label={t("artifacts.edit.font")}>
          <input
            className="af-ed-text"
            aria-label={t("artifacts.edit.font")}
            list="af-ed-fonts"
            value={family ?? familyValue}
            spellCheck={false}
            onChange={(event) => setFamily(event.target.value)}
            onBlur={() => { if (family !== null && family.trim() !== familyValue) commit({ "font-family": family.trim() || null }); setFamily(null); }}
            onKeyDown={(event) => { if (event.key === "Enter") (event.target as HTMLInputElement).blur(); else if (event.key === "Escape") { event.stopPropagation(); setFamily(null); } }}
          />
          <datalist id="af-ed-fonts">{fonts.map((font) => <option key={font} value={font} />)}</datalist>
        </Row>
        <div className="af-ed-pair">
          {num(t("artifacts.edit.font.size"), t("artifacts.edit.font.size.name"), "font-size", "fontSize", { min: 1 })}
          <Select value={WEIGHTS.includes(weight) ? weight : "400"} options={WEIGHTS.map((id) => ({ id, label: t(`artifacts.edit.weight.${id}`) }))} onChange={(next) => commit({ "font-weight": next })} label={t("artifacts.edit.weight")} />
        </div>
        <div className="af-ed-pair">
          {num(t("artifacts.edit.line"), t("artifacts.edit.line.name"), "line-height", "lineHeight", { unit: "", min: 0, step: 0.1, base: 1.4 })}
          {num(t("artifacts.edit.tracking"), t("artifacts.edit.tracking.name"), "letter-spacing", "letterSpacing", { step: 0.1, normal: "0px" })}
        </div>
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
        title={t("artifacts.edit.effects")}
        action={shadow
          ? <IconButton icon="minus" size={28} label={t("artifacts.edit.shadow.remove")} onClick={() => commit({ "box-shadow": null })} />
          : <IconButton icon="plus" size={28} label={t("artifacts.edit.shadow.add")} onClick={() => setShadow({}, commit)} />}
      >
        {shadow && (
          <>
            <div className="af-ed-pair">
              {shadowNum("X", t("artifacts.edit.shadow.x"), "x")}
              {shadowNum("Y", t("artifacts.edit.shadow.y"), "y")}
            </div>
            <div className="af-ed-pair">
              {shadowNum(t("artifacts.edit.shadow.blur"), t("artifacts.edit.shadow.blur.name"), "blur", 0)}
              {shadowNum(t("artifacts.edit.shadow.spread"), t("artifacts.edit.shadow.spread.name"), "spread")}
            </div>
            <Row label={t("artifacts.edit.shadow")}>
              <ColorField name={t("artifacts.edit.shadow.color")} value={shadow.color} palette={palette} onPreview={(value) => setShadow({ color: value }, preview)} onCommit={(value) => setShadow({ color: value ?? "rgba(0, 0, 0, 0.2)" }, commit)} />
            </Row>
          </>
        )}
        <div className="af-ed-pair">
          <NumberField label={t("artifacts.edit.blur")} name={t("artifacts.edit.blur.name")} value={`${blurOf(filter)}px`} set={has("filter")} unit="px" min={0}
            onPreview={(value) => preview({ filter: withBlur(filter, px(value)) })} onCommit={(value) => commit({ filter: withBlur(filter, px(value ?? "0")) })} />
          <span />
        </div>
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
