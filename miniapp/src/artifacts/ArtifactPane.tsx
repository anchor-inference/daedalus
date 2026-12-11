// The chat's Artifacts tab: the chat's artifacts as a list, and one of them open in the tab itself, so
// a page or a design the agent is making is looked at beside the conversation rather than on a page
// that takes its place. The way to every artifact stays at the top of the list, and an open one has a
// way to its own page, where it has the whole window.

import { lazy, Suspense } from "react";
import { t } from "../i18n";
import { Icon } from "../icons";
import { navigate, pathFor } from "../router";
import { IconButton, Row } from "../ui/primitives";
import { invalidate } from "../store";
import { errorText } from "../ui";
import { newDesign } from "./create";
import { ArtifactGlyph, artifactMeta } from "./parts";
import type { Artifact } from "./model";
import "./artifacts.css";

const ArtifactView = lazy(() => import("./ArtifactView").then((module) => ({ default: module.ArtifactView })));

export type ArtifactPaneProps = {
  artifacts: Artifact[] | undefined;
  /** The artifact open in the tab, or null for the list. */
  open: string | null;
  onOpen: (id: string | null) => void;
  sessionId: string;
  projectId: string | null;
  toast: (message: string) => void;
};

export function ArtifactPane({ artifacts, open, onOpen, sessionId, projectId, toast }: ArtifactPaneProps) {
  if (open) {
    const page = pathFor("artifacts", open, { session: sessionId, project: projectId });
    return (
      <div className="af-pane open" data-tool-page="artifacts">
        <Suspense fallback={<div className="af-loading">{t("common.loading")}</div>}>
          <ArtifactView
            key={open}
            id={open}
            narrow
            toast={toast}
            sessionId={sessionId}
            context
            exits={{ back: () => onOpen(null), gone: () => onOpen(null) }}
            tools={<IconButton icon="expand" label={t("artifacts.page.open")} href={page} />}
          />
        </Suspense>
      </div>
    );
  }
  const all = pathFor("artifacts", null, { session: sessionId, project: projectId });
  return (
    <div className="af-pane" data-tool-page="artifacts">
      <div className="af-pane-head">
        <a className="btn ghost small" href={all} onClick={(event) => { event.preventDefault(); navigate(all); }}>
          <Icon name="shapes" size={14} />{t("panel.artifacts.all")}
        </a>
        <IconButton icon="plus" label={t("artifacts.new")} onClick={() => void newDesign({ session_id: sessionId }).then((made) => { invalidate("/api/artifacts"); onOpen(made.id); }).catch((exc) => toast(errorText(exc)))} />
      </div>
      <div className="tool-list af-pane-list" role="list">
        {artifacts === undefined ? <div className="tool-empty">…</div> : artifacts.length === 0 ? <div className="tool-empty">{t("panel.artifacts.none")}</div> : artifacts.map((item) => (
          <div role="listitem" key={item.id}>
            <Row height={44} title={item.title || t("artifacts.untitled")} meta={artifactMeta(item)} lead={<ArtifactGlyph type={item.type} shared={item.shared} />} onOpen={() => onOpen(item.id)} data={{ artifact: item.id }} className="af-row" />
          </div>
        ))}
      </div>
    </div>
  );
}
