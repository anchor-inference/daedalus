// The artboard's tweaks: the levers its source declares as CSS custom properties, each with the
// control its `editor` names. Turning one tells the page at once and writes nothing; "Save as
// default" writes the values on show into the source's tweaks block, where the agent and every
// later reader find them. A lever every artboard of the design declares is turned on all of them.

import { t } from "../i18n";
import { Button, Segmented, Select, Switch } from "../ui/primitives";
import { tweakValues, type TweakEditor, type TweakSpec, type TweakStore, type TweakValue } from "./bridge";
import type { EditorHub } from "./editor";
import { ColorField, NumberField } from "./fields";

type Props = { hub: EditorHub; board: string; spec: TweakSpec; store: TweakStore; palette: readonly string[] };

function nameOf(name: string, entry: TweakEditor): string {
  return entry.label || name.replace(/^--/, "").replace(/-/g, " ");
}

export function TweaksTab({ hub, board, spec, store, palette }: Props) {
  const defaults = tweakValues(spec, undefined);
  const values = tweakValues(spec, store.values[board]);
  const names = Object.keys(spec).filter((name) => /^--[A-Za-z0-9_-]+$/.test(name));
  const changed = names.some((name) => values[name] !== defaults[name]);
  const set = (name: string, value: TweakValue) => {
    for (const [path, other] of Object.entries(store.specs)) if (path === board || (other && name in other)) store.set(path, name, value);
  };
  if (!names.length) return <div className="af-ed-empty">{t("artifacts.edit.tweaks.none")}</div>;
  return (
    <div className="af-ed-tweaks">
      {names.map((name) => {
        const entry = spec[name];
        const label = nameOf(name, entry);
        const value = values[name];
        let control;
        if (entry.editor === "color") {
          control = <ColorField name={label} value={String(value ?? "")} palette={palette} onPreview={(next) => set(name, next)} onCommit={(next) => set(name, next ?? String(defaults[name] ?? ""))} />;
        } else if (entry.editor === "boolean") {
          control = <Switch checked={value === true || value === "true" || value === "1"} onChange={(next) => set(name, next)} label={label} />;
        } else if (entry.editor === "enum") {
          const options = (entry.options ?? []).map((option) => ({ id: String(option), label: String(option) }));
          control = options.length <= 3
            ? <Segmented value={String(value ?? "")} options={options} onChange={(next) => set(name, next)} label={label} />
            : <Select value={String(value ?? "")} options={options} onChange={(next) => set(name, next)} label={label} />;
        } else if (entry.editor === "range") {
          const min = entry.min ?? 0;
          const max = entry.max ?? 100;
          const step = entry.step ?? 1;
          const current = typeof value === "number" ? value : parseFloat(String(value ?? min)) || min;
          control = (
            <span className="af-ed-range">
              <input type="range" aria-label={label} min={min} max={max} step={step} value={current} onChange={(event) => set(name, Number(event.target.value))} />
              <NumberField label="" name={label} value={`${current}${entry.unit ?? ""}`} unit={entry.unit ?? ""} min={min} max={max} step={step} onPreview={(next) => set(name, parseFloat(next))} onCommit={(next) => set(name, next === null ? Number(defaults[name] ?? min) : parseFloat(next))} />
            </span>
          );
        } else {
          control = <input className="af-ed-text" aria-label={label} value={String(value ?? "")} onChange={(event) => set(name, event.target.value)} />;
        }
        return (
          <div className="af-ed-tweak" key={name} data-tweak={name}>
            <span className="af-ed-tweak-name" title={name}>{label}</span>
            {control}
          </div>
        );
      })}
      <div className="af-ed-foot">
        <Button size="sm" variant="quiet" disabled={!changed} onClick={() => { for (const path of Object.keys(store.specs)) store.reset(path); store.reset(board); }}>{t("artifacts.edit.tweaks.reset")}</Button>
        <Button size="sm" disabled={!changed} onClick={() => { hub.apply(board, { kind: "tweaks", values: Object.fromEntries(names.map((name) => [name, values[name]])) }); }}>{t("artifacts.edit.tweaks.save")}</Button>
      </div>
    </div>
  );
}
