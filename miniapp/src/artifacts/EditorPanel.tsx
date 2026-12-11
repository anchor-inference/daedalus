// The editor's panel beside the canvas. Properties: the artboard's layers on top, then what is chosen
// (an element of an artboard, or the canvas's own elements, which the canvas hands in). Code: the
// artboard's source. Tweaks: its tweaks. The artifact's comment threads are the last tab. A column
// on the right of a desktop's canvas; under the canvas on a phone and in a column as narrow as the
// chat's panel, where the canvas keeps the upper part of the view so what is being changed stays in
// sight.

import { Suspense, lazy, useEffect, useMemo, useState, type ReactNode } from "react";
import { t } from "../i18n";
import { IconButton, Tabs } from "../ui/primitives";
import type { TweakSpec, TweakStore } from "./bridge";
import { CommentsList, type CommentFlow } from "./Comments";
import type { Thread } from "./threads";
import { paletteOf } from "./cssvalues";
import type { EditorHub } from "./editor";
import { LayersTab, caption } from "./LayersTab";
import { PropertiesTab } from "./PropertiesTab";
import { TweaksTab } from "./TweaksTab";

const CodeTab = lazy(() => import("./CodeTab"));

type Tab = "properties" | "code" | "tweaks" | "comments";

export type EditorPanelProps = {
  hub: EditorHub;
  store: TweakStore;
  /** Under the canvas rather than beside it. */
  sheet: boolean;
  /** The source is shown and not typed into: a phone's keyboard over half a screen of code edits nothing well. */
  readOnlyCode: boolean;
  onClose: () => void;
  /** The artifact's comments, for their tab; absent for a version only looked at. */
  comments?: CommentFlow;
  where?: (thread: Thread) => string;
  /** The canvas is in Comment mode: the panel opens on the comments, and goes back to the
   *  properties when the canvas goes back to choosing elements. */
  commenting?: boolean;
  /** The properties of what is chosen on the canvas itself, in place of an artboard's element's. */
  canvas?: ReactNode;
  /** Save the chosen element of an artboard as a picture or an SVG. */
  onExport?: (format: "png" | "svg") => void;
};

const GENERIC = ["system-ui, sans-serif", "Georgia, serif", "ui-monospace, monospace"];

/** The font families a source names, for the family field's suggestions. */
function fontsOf(source: string): string[] {
  const found = new Set<string>();
  for (const match of source.matchAll(/font-family\s*:\s*([^;"}<]+|"[^"]*"[^;}<]*)/g)) {
    const value = match[1].replace(/&quot;/g, '"').trim();
    if (value && !value.startsWith("var(")) found.add(value);
  }
  return [...found, ...GENERIC.filter((value) => !found.has(value))].slice(0, 12);
}

export function EditorPanel({ hub, store, sheet, readOnlyCode, onClose, comments, where, commenting = false, canvas = null, onExport }: EditorPanelProps) {
  const [tab, setTab] = useState<Tab>(commenting && comments ? "comments" : "properties");
  useEffect(() => {
    if (commenting && comments) setTab("comments");
    else setTab((current) => (current === "comments" ? "properties" : current));
  }, [commenting]); // eslint-disable-line react-hooks/exhaustive-deps
  // Choosing something on the canvas is asking for its properties.
  const chose = canvas !== null;
  useEffect(() => {
    if (chose) setTab((current) => (current === "comments" && commenting ? current : "properties"));
  }, [chose]); // eslint-disable-line react-hooks/exhaustive-deps
  const board = hub.active;
  const editor = hub.editor(board);
  const doc = editor?.doc ?? null;
  const source = doc?.source ?? "";
  const palette = useMemo(() => paletteOf(source), [source]);
  const fonts = useMemo(() => fontsOf(source), [source]);
  const chosen = hub.selection?.board === board ? hub.chosen() : [];
  const node = chosen.length ? chosen[chosen.length - 1] : null;
  const live = hub.selection?.live && node && hub.selection.live.tid === node.tid && hub.selection.live.path === node.path ? hub.selection.live : null;

  let body;
  const nothing = <div className="af-ed-empty"><b>{t("artifacts.edit.none.element")}</b><span>{t("artifacts.edit.none.hint")}</span></div>;
  // A press on an element of any artboard chooses the artboard with it, so the properties never
  // ask for an artboard first; the tabs that are about one artboard do.
  if (tab === "comments" && comments) body = <CommentsList flow={comments} where={where ?? (() => "")} empty={<div className="af-ed-empty"><b>{t("artifacts.comments.none")}</b><span>{t("artifacts.comments.hint")}</span></div>} />;
  else if (tab === "properties" && canvas) body = canvas;
  else if (!board) body = tab === "properties" ? nothing : <div className="af-ed-empty">{t("artifacts.edit.none.board")}</div>;
  else if (!doc) body = <div className="af-ed-empty" role="status">{editor?.state === "error" ? t("artifacts.edit.notice.load") : t("common.loading")}</div>;
  else if (tab === "properties") {
    body = (
      <>
        <div className="af-ed-tree"><LayersTab hub={hub} board={board} doc={doc} /></div>
        {node
          ? <PropertiesTab key={`${board}#${node.tid}:${node.path}`} hub={hub} node={node} live={live} count={chosen.length} caption={caption(doc, node)} palette={palette} fonts={fonts} onExport={onExport} />
          : nothing}
      </>
    );
  } else if (tab === "tweaks") {
    body = doc.tweaks?.spec
      ? <TweaksTab hub={hub} board={board} spec={doc.tweaks.spec as TweakSpec} store={store} palette={palette} />
      : <div className="af-ed-empty">{t("artifacts.edit.tweaks.none")}</div>;
  } else {
    body = (
      <Suspense fallback={<div className="af-ed-empty" role="status">{t("common.loading")}</div>}>
        <CodeTab
          key={board}
          source={source}
          span={node && !node.implied ? { start: node.start, end: node.end } : null}
          readOnly={readOnlyCode}
          onSave={(text) => { if (hub.apply(board, { kind: "replace", source: text })) void hub.editor(board)?.flush(); }}
        />
      </Suspense>
    );
  }

  return (
    <aside className={`af-ed ${sheet ? "sheet" : ""}`} data-ui="" data-tab={tab} aria-label={t("artifacts.edit.panel")}>
      <div className="af-ed-head">
        <Tabs
          value={tab}
          onChange={(next) => setTab(next as Tab)}
          label={t("artifacts.edit.panel")}
          variant="panel"
          tabs={[
            { id: "properties", label: t("artifacts.edit.tab.properties") },
            { id: "code", label: t("artifacts.edit.tab.code") },
            { id: "tweaks", label: t("artifacts.edit.tab.tweaks") },
            ...(comments ? [{ id: "comments", icon: "chat" as const, label: t("artifacts.edit.tab.comments"), count: comments.threads?.filter((thread) => thread.status === "open").length || undefined }] : []),
          ]}
        />
        <IconButton icon={sheet ? "chevron" : "close"} size={28} label={t("artifacts.edit.panel.hide")} onClick={onClose} />
      </div>
      <div className={`af-ed-body ${tab}`}>{body}</div>
    </aside>
  );
}
