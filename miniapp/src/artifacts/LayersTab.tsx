// The artboard's elements as a tree, read from its source: the same elements, in the same order, as
// the numbers every address counts. Resting on a row outlines the element in the page, a press
// chooses it (Shift adds to what is chosen), the eye hides it, and a row dragged among its siblings
// moves the element among them in the source.

import { useEffect, useMemo, useRef, useState, type DragEvent as ReactDragEvent } from "react";
import { Icon } from "../icons";
import { t } from "../i18n";
import type { EditorHub } from "./editor";
import { addressOf, attrOf, inlineValue, type ElementNode, type SourceDoc } from "./source";

type Props = { hub: EditorHub; board: string; doc: SourceDoc };

/** What a row says after the tag: the element's own words, or what its author named it. */
export function caption(doc: SourceDoc, element: ElementNode): string {
  if (element.text !== null && element.text.trim()) return element.text.trim().replace(/\s+/g, " ").slice(0, 60);
  const label = attrOf(element, "aria-label") ?? attrOf(element, "alt");
  if (label) return label.slice(0, 60);
  const id = attrOf(element, "id");
  if (id) return `#${id}`;
  const first = element.children.map((tid) => doc.elements[tid]).find((child) => child.text !== null && child.text.trim());
  return first ? first.text!.trim().replace(/\s+/g, " ").slice(0, 60) : "";
}

type Drop = { parent: number | null; index: number; over: number; after: boolean };

export function LayersTab({ hub, board, doc }: Props) {
  // Folded subtrees are remembered by path: an element's number moves when one is added before it.
  const [folded, setFolded] = useState<ReadonlySet<string>>(() => new Set());
  const [dragging, setDragging] = useState<number | null>(null);
  const [drop, setDrop] = useState<Drop | null>(null);
  const chosen = new Set(hub.selection?.board === board ? hub.selection.items.map((item) => item.tid) : []);

  const rows = useMemo(() => {
    const out: ElementNode[] = [];
    const visit = (tid: number) => {
      const element = doc.elements[tid];
      out.push(element);
      if (!folded.has(element.path)) element.children.forEach(visit);
    };
    doc.roots.forEach(visit);
    return out;
  }, [doc, folded]);

  // What was chosen in the page is brought into view here: its row may be a screen of rows away.
  const list = useRef<HTMLDivElement>(null);
  const last = hub.selection?.board === board ? hub.selection.items[hub.selection.items.length - 1]?.tid ?? null : null;
  useEffect(() => {
    if (last === null) return;
    list.current?.querySelector(`[data-tid="${last}"]`)?.scrollIntoView({ block: "nearest" });
  }, [last, rows]);

  if (!rows.length) return <div className="af-ed-empty">{t("artifacts.edit.layers.none")}</div>;

  const siblingsOf = (element: ElementNode) => (element.parent === null ? doc.roots : doc.elements[element.parent].children);

  function onDragOver(event: ReactDragEvent<HTMLDivElement>, element: ElementNode) {
    const moved = dragging === null ? null : doc.elements[dragging];
    if (!moved || moved.parent !== element.parent || moved.tid === element.tid) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = "move";
    const rect = event.currentTarget.getBoundingClientRect();
    const after = event.clientY > rect.top + rect.height / 2;
    const siblings = siblingsOf(element);
    const from = siblings.indexOf(moved.tid);
    const place = siblings.indexOf(element.tid) + (after ? 1 : 0);
    // The place counted with the moved element taken out, which is how the edit names it.
    setDrop({ parent: element.parent, index: place > from ? place - 1 : place, over: element.tid, after });
  }

  function onDrop(event: ReactDragEvent<HTMLDivElement>) {
    event.preventDefault();
    const moved = dragging === null ? null : doc.elements[dragging];
    if (moved && drop) hub.apply(board, { kind: "move", target: addressOf(moved), index: drop.index });
    setDragging(null);
    setDrop(null);
  }

  return (
    <div ref={list} className="af-ed-layers" role="tree" aria-label={t("artifacts.edit.layers")} onMouseLeave={() => hub.hover(board, null)}>
      {rows.map((element) => {
        const hidden = inlineValue(element, "display") === "none";
        const parentHas = element.children.length > 0;
        const closed = folded.has(element.path);
        const selected = chosen.has(element.tid);
        const words = caption(doc, element);
        return (
          <div
            key={element.tid}
            role="treeitem"
            aria-level={element.depth + 1}
            aria-selected={selected}
            aria-expanded={parentHas ? !closed : undefined}
            tabIndex={selected || (!chosen.size && element.tid === rows[0].tid) ? 0 : -1}
            className={`af-ed-layer ${selected ? "selected" : ""} ${hidden ? "hidden" : ""} ${drop?.over === element.tid ? (drop.after ? "drop-after" : "drop-before") : ""} ${dragging === element.tid ? "dragging" : ""}`}
            data-tid={element.tid}
            style={{ paddingLeft: 4 + element.depth * 12 }}
            draggable={!element.implied && element.sound}
            onDragStart={(event) => { setDragging(element.tid); event.dataTransfer.effectAllowed = "move"; event.dataTransfer.setData("text/plain", String(element.tid)); }}
            onDragOver={(event) => onDragOver(event, element)}
            onDragLeave={() => setDrop((current) => (current?.over === element.tid ? null : current))}
            onDrop={onDrop}
            onDragEnd={() => { setDragging(null); setDrop(null); }}
            onMouseEnter={() => hub.hover(board, addressOf(element))}
            onClick={(event) => {
              const address = addressOf(element);
              const current = hub.selection?.board === board ? hub.selection.items : [];
              if (event.shiftKey) hub.select(board, selected ? current.filter((item) => item.tid !== element.tid) : [...current, address]);
              else hub.select(board, [address], true);
            }}
            onKeyDown={(event) => {
              if (event.key === "Enter" || event.key === " ") { event.preventDefault(); hub.select(board, [addressOf(element)], true); }
              else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
                event.preventDefault();
                const next = (event.currentTarget as HTMLElement)[event.key === "ArrowDown" ? "nextElementSibling" : "previousElementSibling"] as HTMLElement | null;
                next?.focus();
              }
            }}
          >
            {parentHas ? (
              <button type="button" className={`af-ed-fold ${closed ? "closed" : ""}`} tabIndex={-1} aria-label={t(closed ? "artifacts.edit.layers.unfold" : "artifacts.edit.layers.fold")}
                onClick={(event) => {
                  event.stopPropagation();
                  setFolded((current) => { const next = new Set(current); if (next.has(element.path)) next.delete(element.path); else next.add(element.path); return next; });
                }}>
                <Icon name="chevron" size={12} />
              </button>
            ) : <span className="af-ed-fold" />}
            <code className="af-ed-layer-tag">{element.tag}</code>
            <span className="af-ed-layer-text">{words}</span>
            {!element.implied && (
              <button type="button" className="af-ed-eye" tabIndex={-1} aria-pressed={hidden} aria-label={t(hidden ? "artifacts.edit.layers.show" : "artifacts.edit.layers.hide")} title={t(hidden ? "artifacts.edit.layers.show" : "artifacts.edit.layers.hide")}
                onClick={(event) => { event.stopPropagation(); hub.apply(board, { kind: "hide", target: addressOf(element), hidden: !hidden }); }}>
                <Icon name={hidden ? "eyeoff" : "eye"} size={14} />
              </button>
            )}
          </div>
        );
      })}
    </div>
  );
}
