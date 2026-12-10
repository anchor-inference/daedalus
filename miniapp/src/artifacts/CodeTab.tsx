// The artboard's source in an editor: CodeMirror 6 with HTML's grammar and the app's own colours.
// What is typed here stays here until it is saved (the button, or Ctrl+S), and a save is one edit
// like any other: published against the version the text was read at, and one step of Undo. While
// nothing unsaved is typed, the text follows the panel's edits and the chosen element's span is
// marked and kept in view.
//
// Loaded only when the tab is opened: the editor is a quarter of a megabyte nobody who only looks at
// a design should fetch.

import { useEffect, useRef, useState } from "react";
import { defaultKeymap, history, historyKeymap, indentWithTab } from "@codemirror/commands";
import { html } from "@codemirror/lang-html";
import { HighlightStyle, bracketMatching, indentOnInput, syntaxHighlighting } from "@codemirror/language";
import { EditorState, StateEffect, StateField, type Extension } from "@codemirror/state";
import { Decoration, EditorView, drawSelection, highlightActiveLine, keymap, lineNumbers, type DecorationSet } from "@codemirror/view";
import { tags } from "@lezer/highlight";
import { t } from "../i18n";
import { Button } from "../ui/primitives";

type Props = {
  source: string;
  /** The chosen element's span in `source`, to mark. */
  span: { start: number; end: number } | null;
  readOnly: boolean;
  onSave: (text: string) => void;
};

const setSpan = StateEffect.define<{ start: number; end: number } | null>();
const mark = Decoration.mark({ class: "af-code-chosen" });
const spanField = StateField.define<DecorationSet>({
  create: () => Decoration.none,
  update(value, transaction) {
    let next = value.map(transaction.changes);
    for (const effect of transaction.effects) {
      if (!effect.is(setSpan)) continue;
      const span = effect.value;
      const size = transaction.newDoc.length;
      next = span && span.end > span.start && span.end <= size ? Decoration.set([mark.range(span.start, span.end)]) : Decoration.none;
    }
    return next;
  },
  provide: (field) => EditorView.decorations.from(field),
});

// The colours an answer's code blocks use, so code reads the same wherever the app shows it.
const colours = HighlightStyle.define([
  { tag: [tags.comment, tags.meta, tags.processingInstruction], color: "var(--fg-3)" },
  { tag: [tags.tagName, tags.keyword, tags.typeName, tags.angleBracket], color: "var(--accent)" },
  { tag: [tags.string, tags.attributeValue], color: "var(--live)" },
  { tag: [tags.number, tags.bool, tags.atom, tags.unit, tags.color], color: "var(--attention)" },
  { tag: [tags.attributeName, tags.propertyName], color: "var(--fg-2)" },
]);

const theme = EditorView.theme({
  "&": { height: "100%", color: "var(--fg)", backgroundColor: "transparent", fontSize: "var(--fs-mono)" },
  "&.cm-focused": { outline: "none" },
  ".cm-scroller": { fontFamily: "var(--mono)", lineHeight: "1.55", overflow: "auto" },
  ".cm-content": { caretColor: "var(--fg)", padding: "8px 0" },
  ".cm-gutters": { backgroundColor: "transparent", color: "var(--fg-3)", border: "0" },
  ".cm-lineNumbers .cm-gutterElement": { padding: "0 8px 0 12px", minWidth: "28px" },
  ".cm-activeLine": { backgroundColor: "var(--hover)" },
  ".cm-activeLineGutter": { backgroundColor: "transparent", color: "var(--fg-2)" },
  ".cm-cursor": { borderLeftColor: "var(--fg)" },
  "&.cm-focused > .cm-scroller > .cm-selectionLayer .cm-selectionBackground, .cm-selectionBackground": { backgroundColor: "color-mix(in srgb, var(--primary) 28%, transparent)" },
  ".cm-matchingBracket": { backgroundColor: "var(--selected)", outline: "none" },
  ".af-code-chosen": { backgroundColor: "color-mix(in srgb, var(--primary) 16%, transparent)" },
});

export default function CodeTab({ source, span, readOnly, onSave }: Props) {
  const holder = useRef<HTMLDivElement>(null);
  const view = useRef<EditorView | null>(null);
  const [dirty, setDirty] = useState(false);
  const latest = useRef({ source, onSave, dirty });
  latest.current = { source, onSave, dirty };

  const save = () => {
    const current = view.current;
    if (!current || readOnly) return;
    const text = current.state.doc.toString();
    if (text !== latest.current.source) latest.current.onSave(text);
    setDirty(false);
  };
  const saveRef = useRef(save);
  saveRef.current = save;

  useEffect(() => {
    if (!holder.current) return;
    const extensions: Extension[] = [
      lineNumbers(),
      history(),
      drawSelection(),
      indentOnInput(),
      bracketMatching(),
      highlightActiveLine(),
      html(),
      syntaxHighlighting(colours),
      theme,
      spanField,
      EditorView.lineWrapping,
      EditorState.readOnly.of(readOnly),
      EditorView.editable.of(!readOnly),
      keymap.of([{ key: "Mod-s", preventDefault: true, run: () => { saveRef.current(); return true; } }, indentWithTab, ...defaultKeymap, ...historyKeymap]),
      EditorView.updateListener.of((update) => {
        if (update.docChanged) setDirty(update.state.doc.toString() !== latest.current.source);
      }),
      EditorView.contentAttributes.of({ "aria-label": t("artifacts.edit.code") }),
    ];
    const made = new EditorView({ parent: holder.current, state: EditorState.create({ doc: latest.current.source, extensions }) });
    view.current = made;
    return () => {
      made.destroy();
      view.current = null;
    };
  }, [readOnly]);

  // The panel's edits arrive as a new source. Text typed here and not saved is the operator's: it is
  // kept, and saving it then goes through the same refusal and merge as any edit that met another.
  useEffect(() => {
    const current = view.current;
    if (!current || latest.current.dirty) return;
    const shown = current.state.doc.toString();
    if (shown === source) return;
    // Only the part that differs is replaced, so the view does not jump for a one-word change.
    let head = 0;
    const limit = Math.min(shown.length, source.length);
    while (head < limit && shown.charCodeAt(head) === source.charCodeAt(head)) head += 1;
    let tail = 0;
    while (tail < limit - head && shown.charCodeAt(shown.length - 1 - tail) === source.charCodeAt(source.length - 1 - tail)) tail += 1;
    current.dispatch({ changes: { from: head, to: shown.length - tail, insert: source.slice(head, source.length - tail) } });
    setDirty(false);
  }, [source]);

  useEffect(() => {
    const current = view.current;
    if (!current || latest.current.dirty) return;
    const fits = span && span.end <= current.state.doc.length ? span : null;
    current.dispatch({ effects: fits ? [setSpan.of(fits), EditorView.scrollIntoView(fits.start, { y: "center" })] : [setSpan.of(null)] });
  }, [span?.start, span?.end, source]);

  return (
    <div className="af-ed-code">
      <div ref={holder} className="af-ed-code-view" data-own-keys="" />
      {!readOnly && (
        <div className="af-ed-foot">
          <span className="af-ed-foot-note">{dirty ? t("artifacts.edit.code.unsaved") : ""}</span>
          <Button size="sm" disabled={!dirty} kbd="Ctrl+S" onClick={save}>{t("artifacts.edit.code.save")}</Button>
        </div>
      )}
    </div>
  );
}
