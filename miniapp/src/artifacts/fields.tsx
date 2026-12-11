// The properties panel's controls: a number that is typed, stepped with the arrows or dragged by its
// label, and a colour that is typed or picked. Each shows a value while it is being changed (`onPreview`,
// which only the page sees) and writes it once at the end (`onCommit`, one step of Undo), so a drag
// across a hundred values is one edit of the source and not a hundred.

import { useEffect, useRef, useState, type CSSProperties, type KeyboardEvent as ReactKeyboardEvent, type PointerEvent as ReactPointerEvent, type ReactNode } from "react";
import { Icon } from "../icons";
import { t } from "../i18n";
import { Popover } from "../ui/primitives";
import { formatColor, fromHsv, hexOf, parseColor, readQuantity, shownValue, toHsv, typedValue, writeQuantity, type Hsv, type Rgba } from "./cssvalues";

export type SectionProps = {
  title: string;
  children?: ReactNode;
  /** A control of the section's own in its head: add a shadow, take it away. */
  action?: ReactNode;
  /** What the plus in the head brings out: the fields most elements leave alone. */
  more?: ReactNode;
  /** The extra fields start out shown, because one of them is set. */
  moreOpen?: boolean;
  /** Shut until asked for, with a chevron in the head: a section that is an errand, not a property. */
  fold?: boolean;
  /** What a check finds the section by, whatever language its title is in. */
  name?: string;
};

/** One group of the panel's fields. Its title shuts and opens it; a plus brings out the fields it
 *  keeps back. What is shut or brought out is remembered only while the panel shows this element. */
export function Section({ title, children, action, more, moreOpen = false, fold = false, name }: SectionProps) {
  const [open, setOpen] = useState(!fold);
  const [extra, setExtra] = useState(moreOpen);
  return (
    <section className={`af-ed-section ${open ? "" : "shut"}`} aria-label={title} data-section={name}>
      <div className="af-ed-section-head">
        <h4><button type="button" className="af-ed-section-title" aria-expanded={open} onClick={() => setOpen(!open)}>{title}</button></h4>
        {open && action}
        {open && more !== undefined && (
          <button type="button" className="iconbtn af-ed-more" aria-label={t(extra ? "artifacts.edit.less" : "artifacts.edit.more", { name: title })} title={t(extra ? "artifacts.edit.less" : "artifacts.edit.more", { name: title })} aria-pressed={extra} data-more="" onClick={() => setExtra(!extra)}>
            <Icon name={extra ? "minus" : "plus"} size={16} />
          </button>
        )}
        {fold && (
          <button type="button" className={`iconbtn af-ed-fold ${open ? "open" : ""}`} aria-hidden="true" tabIndex={-1} onClick={() => setOpen(!open)}>
            <Icon name="chevron" size={16} />
          </button>
        )}
      </div>
      {open && children}
      {open && extra && more}
    </section>
  );
}

/** A value from nothing to all of something, dragged: the opacity beside its number. It shows the
 *  value while it moves and writes it once, as the number fields do. */
export function Slider({ name, value, min = 0, max = 100, onPreview, onCommit }: { name: string; value: number; min?: number; max?: number; onPreview?: (value: number) => void; onCommit: (value: number) => void }) {
  const [draft, setDraft] = useState<number | null>(null);
  const shown = draft ?? value;
  const done = () => { if (draft !== null) { onCommit(draft); setDraft(null); } };
  return (
    <input
      type="range"
      className="af-ed-slider"
      aria-label={name}
      min={min}
      max={max}
      step={1}
      value={shown}
      style={{ "--at": `${((shown - min) / Math.max(1, max - min)) * 100}%` } as CSSProperties}
      onChange={(event) => { const next = Number(event.target.value); setDraft(next); onPreview?.(next); }}
      onPointerUp={done}
      onKeyUp={done}
      onBlur={done}
    />
  );
}

/** Keeps showing what was just written until the value handed in moves on: the page reports an
 *  element's new values a frame later, and without this a field would blink back to the old one. */
function useHeld(value: string): [string, (text: string) => void] {
  const [held, setHeld] = useState<{ text: string; from: string } | null>(null);
  useEffect(() => {
    if (held && held.from !== value) setHeld(null);
  }, [held, value]);
  useEffect(() => {
    if (!held) return;
    const timer = window.setTimeout(() => setHeld(null), 600);
    return () => window.clearTimeout(timer);
  }, [held]);
  return [held && held.from === value ? held.text : value, (text) => setHeld({ text, from: value })];
}

export type NumberFieldProps = {
  /** The short label that is also the handle a drag changes the value by. */
  label: ReactNode;
  /** The field's full name, for a pointer that rests on it and for a screen reader. */
  name: string;
  /** The CSS value on show: the inline one, or the resolved one when the element has none inline. */
  value: string;
  /** Whether the element's own style sets it; a resolved value is drawn quieter. */
  set?: boolean;
  unit: string;
  min?: number;
  max?: number;
  step?: number;
  /** The label is a unit and follows the value (`100 %`). */
  after?: boolean;
  /** Where a drag or an arrow starts from when the value is not a number (`auto`). */
  base?: number;
  disabled?: boolean;
  onPreview?: (value: string) => void;
  onCommit: (value: string | null) => void;
};

export function NumberField({ label, name, value, set = true, unit, min = -Infinity, max = Infinity, step = 1, after, base = 0, disabled, onPreview, onCommit }: NumberFieldProps) {
  const [shown, hold] = useHeld(shownValue(value, unit));
  const [draft, setDraft] = useState<string | null>(null);
  const input = useRef<HTMLInputElement>(null);
  const drag = useRef<{ x: number; start: number; unit: string; moved: boolean; last: string } | null>(null);

  const current = () => readQuantity(draft ?? value) ?? readQuantity(shown) ?? { n: base, unit };
  const bound = (n: number) => Math.min(max, Math.max(min, n));
  const write = (text: string | null) => {
    hold(text === null ? "" : shownValue(text, unit));
    setDraft(null);
    onCommit(text);
  };
  const commitDraft = () => {
    if (draft === null) return;
    if (draft.trim() === shown.trim()) {
      setDraft(null);
      return;
    }
    const typed = typedValue(draft, unit);
    const quantity = readQuantity(typed);
    write(typed !== null && quantity ? writeQuantity(bound(quantity.n), quantity.unit) : typed);
  };
  const nudge = (by: number) => {
    const from = current();
    const text = writeQuantity(bound(from.n + by), from.unit || unit);
    write(text);
  };

  function onKeyDown(event: ReactKeyboardEvent<HTMLInputElement>) {
    if (event.key === "ArrowUp" || event.key === "ArrowDown") {
      event.preventDefault();
      nudge((event.key === "ArrowUp" ? 1 : -1) * step * (event.shiftKey ? 10 : 1));
    } else if (event.key === "Enter") {
      event.preventDefault();
      commitDraft();
      input.current?.select();
    } else if (event.key === "Escape") {
      // The panel's, not the canvas's: the Escape that drops a half-typed value must not also drop
      // the element it was typed for.
      event.stopPropagation();
      setDraft(null);
      input.current?.blur();
    }
  }

  function onPointerDown(event: ReactPointerEvent<HTMLSpanElement>) {
    if (disabled || event.button !== 0) return;
    const from = current();
    drag.current = { x: event.clientX, start: from.n, unit: from.unit || unit, moved: false, last: "" };
    event.currentTarget.setPointerCapture(event.pointerId);
  }
  function onPointerMove(event: ReactPointerEvent<HTMLSpanElement>) {
    const state = drag.current;
    if (!state) return;
    const dx = Math.round(event.clientX - state.x);
    if (!state.moved && Math.abs(dx) < 3) return;
    state.moved = true;
    const text = writeQuantity(bound(state.start + dx * step * (event.shiftKey ? 10 : 1)), state.unit);
    if (text === state.last) return;
    state.last = text;
    setDraft(shownValue(text, unit));
    onPreview?.(text);
  }
  function onPointerUp() {
    const state = drag.current;
    drag.current = null;
    if (!state) return;
    if (state.moved && state.last) write(state.last);
    else input.current?.focus();
  }

  return (
    <label className={`af-ed-num ${set ? "" : "quiet"} ${after ? "after" : ""} ${disabled ? "off" : ""}`} title={name}>
      <span className="af-ed-num-label" onPointerDown={onPointerDown} onPointerMove={onPointerMove} onPointerUp={onPointerUp} onPointerCancel={onPointerUp}>{label}</span>
      <input
        ref={input}
        aria-label={name}
        value={draft ?? shown}
        disabled={disabled}
        inputMode="decimal"
        spellCheck={false}
        autoComplete="off"
        onFocus={(event) => event.target.select()}
        onChange={(event) => setDraft(event.target.value)}
        onBlur={commitDraft}
        onKeyDown={onKeyDown}
      />
    </label>
  );
}

type Drag = (x: number, y: number) => void;

/** A surface a pointer drags over: `onMove` with the pointer's place in it as two fractions. */
function useSurface(onMove: Drag, onEnd: () => void) {
  const active = useRef(false);
  const report = (event: ReactPointerEvent<HTMLDivElement>) => {
    const rect = event.currentTarget.getBoundingClientRect();
    onMove(Math.min(1, Math.max(0, (event.clientX - rect.left) / Math.max(1, rect.width))), Math.min(1, Math.max(0, (event.clientY - rect.top) / Math.max(1, rect.height))));
  };
  return {
    onPointerDown: (event: ReactPointerEvent<HTMLDivElement>) => {
      active.current = true;
      event.currentTarget.setPointerCapture(event.pointerId);
      report(event);
    },
    onPointerMove: (event: ReactPointerEvent<HTMLDivElement>) => { if (active.current) report(event); },
    onPointerUp: () => { if (active.current) { active.current = false; onEnd(); } },
    onPointerCancel: () => { if (active.current) { active.current = false; onEnd(); } },
  };
}

type EyeDropperLike = { open: () => Promise<{ sRGBHex: string }> };

function eyeDropper(): EyeDropperLike | null {
  const maker = (window as unknown as { EyeDropper?: new () => EyeDropperLike }).EyeDropper;
  return maker ? new maker() : null;
}

function Picker({ color, palette, onPreview, onCommit }: { color: Rgba; palette: readonly string[]; onPreview: (value: string) => void; onCommit: (value: string) => void }) {
  // Hue and saturation are kept here, not read back from the colour: at black or grey they have no
  // value of their own, and the handle would jump to the corner the moment the colour got there.
  const [hsv, setHsv] = useState<Hsv>(() => toHsv(color));
  // An element with no colour at all starts the picker opaque: a colour picked for it at its own
  // zero opacity would be written and never seen.
  const [alpha, setAlpha] = useState(color.a === 0 ? 1 : color.a);
  const latest = useRef({ hsv, alpha });
  latest.current = { hsv, alpha };
  const text = (next: Hsv, a: number) => formatColor(fromHsv(next, a));
  const move = (next: Hsv, a: number) => {
    setHsv(next);
    setAlpha(a);
    latest.current = { hsv: next, alpha: a };
    onPreview(text(next, a));
  };
  const end = () => onCommit(text(latest.current.hsv, latest.current.alpha));
  const plane = useSurface((x, y) => move({ ...latest.current.hsv, s: x, v: 1 - y }, latest.current.alpha), end);
  const hue = useSurface((x) => move({ ...latest.current.hsv, h: Math.min(359.9, x * 360) }, latest.current.alpha), end);
  const opacity = useSurface((x) => move(latest.current.hsv, Math.round(x * 100) / 100), end);
  const solid = hexOf(fromHsv(hsv));
  const pure = hexOf(fromHsv({ h: hsv.h, s: 1, v: 1 }));
  const dropper = typeof window !== "undefined" && "EyeDropper" in window;
  const pick = (value: string) => {
    const parsed = parseColor(value);
    if (!parsed) return;
    setHsv(toHsv(parsed));
    setAlpha(parsed.a);
    onCommit(formatColor(parsed));
  };
  return (
    <div className="af-ed-picker">
      <div className="af-ed-plane" style={{ background: `linear-gradient(to top, #000, transparent), linear-gradient(to right, #fff, ${pure})` }} {...plane}>
        <span className="af-ed-knob" style={{ left: `${hsv.s * 100}%`, top: `${(1 - hsv.v) * 100}%`, background: solid }} />
      </div>
      <div className="af-ed-picker-row">
        {dropper && (
          <button type="button" className="iconbtn small" aria-label={t("artifacts.edit.eyedropper")} title={t("artifacts.edit.eyedropper")} onClick={() => { void eyeDropper()?.open().then((result) => pick(result.sRGBHex)).catch(() => undefined); }}>
            <Icon name="pipette" size={16} />
          </button>
        )}
        <div className="af-ed-tracks">
          <div className="af-ed-track hue" role="slider" aria-label={t("artifacts.edit.hue")} aria-valuemin={0} aria-valuemax={360} aria-valuenow={Math.round(hsv.h)} tabIndex={0} {...hue}>
            <span className="af-ed-knob" style={{ left: `${(hsv.h / 360) * 100}%`, background: pure }} />
          </div>
          <div className="af-ed-track alpha" role="slider" aria-label={t("artifacts.edit.alpha")} aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(alpha * 100)} tabIndex={0} {...opacity}>
            <span className="af-ed-track-fill" style={{ background: `linear-gradient(to right, transparent, ${solid})` }} />
            <span className="af-ed-knob" style={{ left: `${alpha * 100}%`, background: solid }} />
          </div>
        </div>
      </div>
      {palette.length > 0 && (
        <div className="af-ed-swatches" role="group" aria-label={t("artifacts.edit.palette")}>
          {palette.map((value) => (
            <button key={value} type="button" className="af-ed-swatch" style={{ background: value }} aria-label={value} title={value} onClick={() => pick(value)} />
          ))}
        </div>
      )}
    </div>
  );
}

export type ColorFieldProps = {
  name: string;
  /** The CSS value on show; a colour the picker cannot read (a variable, a gradient) is text only. */
  value: string;
  /** What the page resolves the value to. A `var(--accent)` means the artboard's accent, and drawn
   *  in the app's own chip it would mean the app's: the chip shows this instead. */
  resolved?: string;
  set?: boolean;
  palette: readonly string[];
  /** What the field says when there is no colour at all, in place of the keyword. */
  none?: string;
  onPreview?: (value: string) => void;
  onCommit: (value: string | null) => void;
};

export function ColorField({ name, value, resolved, set = true, palette, none, onPreview, onCommit }: ColorFieldProps) {
  const [shown, hold] = useHeld(value);
  const [draft, setDraft] = useState<string | null>(null);
  const [open, setOpen] = useState(false);
  const swatch = useRef<HTMLButtonElement>(null);
  const parsed = parseColor(draft ?? shown);
  // No colour at all reads as the keyword, not as four zeros.
  const display = parsed ? (parsed.a >= 0.999 ? hexOf(parsed).toUpperCase() : parsed.a === 0 ? none ?? "transparent" : formatColor(parsed)) : shown || (none ?? "");
  const write = (text: string | null) => {
    hold(text ?? "");
    setDraft(null);
    onCommit(text);
  };
  const commitDraft = () => {
    if (draft === null) return;
    const clean = draft.trim();
    if (clean === display || clean === shown) {
      setDraft(null);
      return;
    }
    // Six bare digits are a hex colour somebody typed without its sign.
    write(clean ? (/^[0-9a-fA-F]{3}$|^[0-9a-fA-F]{6}$|^[0-9a-fA-F]{8}$/.test(clean) ? `#${clean}` : clean) : null);
  };
  // What the chip is painted with: the value when it is a colour, else what the element resolved
  // it to (a variable of the artboard's), else a gradient as written. Nothing at all is the chequer.
  const paint = parsed ? (draft ?? shown) : draft === null && parseColor(resolved) ? resolved ?? "" : /^(linear|radial|conic)/.test(shown) ? shown : "transparent";
  const nothing = (parseColor(paint)?.a ?? 1) === 0;
  return (
    <div className={`af-ed-color ${set ? "" : "quiet"} ${nothing ? "empty" : ""}`}>
      <button ref={swatch} type="button" className="af-ed-chip" aria-label={t("artifacts.edit.pick", { name })} title={t("artifacts.edit.pick", { name })} aria-haspopup="dialog" aria-expanded={open} onClick={() => setOpen((current) => !current)}>
        <span style={{ background: paint }} />
      </button>
      <input
        aria-label={name}
        value={draft ?? display}
        spellCheck={false}
        autoComplete="off"
        onFocus={(event) => event.target.select()}
        onChange={(event) => setDraft(event.target.value)}
        onBlur={commitDraft}
        onKeyDown={(event) => {
          if (event.key === "Enter") { event.preventDefault(); commitDraft(); }
          else if (event.key === "Escape") { event.stopPropagation(); setDraft(null); (event.target as HTMLInputElement).blur(); }
        }}
      />
      {open && (
        <Popover anchor={swatch.current} onClose={() => setOpen(false)} label={name} role="dialog" side="left" align="start" width={232} offset={12} className="af-ed-pop">
          <Picker
            color={parsed ?? parseColor(resolved) ?? { r: 128, g: 128, b: 128, a: 1 }}
            palette={palette}
            onPreview={(next) => { setDraft(next); onPreview?.(next); }}
            onCommit={(next) => write(next)}
          />
        </Popover>
      )}
    </div>
  );
}
