// The artifacts page: what the agent made to be looked at (pages and designs), newest first. Opened
// from a chat it can narrow to that chat's artifacts or its project's; from the navigation it shows
// every one. An artifact opens on the same address with its id, as a focus mode with the viewer
// filling the page.

import { useMemo, useState } from "react";
import { api } from "../api";
import { Icon } from "../icons";
import { t } from "../i18n";
import { back, navigate, pathFor, useRoute } from "../router";
import { invalidate, useQuery } from "../store";
import { errorText } from "../ui";
import { PageHeader, Segmented, useMedia } from "../ui/index";
import { Page } from "../shell";
import { Button, EmptyState, Row, RowSkeleton, deleteWithUndo, type MenuItem } from "../ui/primitives";
import { useEvent } from "../events";
import { ArtifactView } from "./ArtifactView";
import { listKey, type Artifact } from "./model";
import { newWhiteboard } from "./whiteboard/create";
import { ArtifactGlyph, artifactMeta } from "./parts";
import "./artifacts.css";

type Scope = "all" | "chat" | "project";
type Kind = "all" | "page" | "design" | "whiteboard";

export function ArtifactsScreen({ toast, selected }: { toast: (message: string) => void; selected: string | null }) {
  const route = useRoute();
  const sessionId = route.query.get("session");
  const projectId = route.query.get("project");
  const listPath = pathFor("artifacts", null, { session: sessionId, project: projectId });
  const exits = useMemo(() => ({ back: () => back(listPath), gone: () => navigate(listPath, { replace: true }) }), [listPath]);
  if (selected) return <ArtifactView key={selected} id={selected} exits={exits} toast={toast} sessionId={sessionId} />;
  return <ArtifactList toast={toast} sessionId={sessionId} projectId={projectId} />;
}

function ArtifactList({ toast, sessionId, projectId }: { toast: (message: string) => void; sessionId: string | null; projectId: string | null }) {
  const [scope, setScope] = useState<Scope>(sessionId ? "chat" : projectId ? "project" : "all");
  const [kind, setKind] = useState<Kind>("all");
  const [query, setQuery] = useState("");
  const [hidden, setHidden] = useState<Set<string>>(new Set());
  const phone = useMedia("(max-width: 1023px)");
  const key = scope === "chat" ? listKey({ session: sessionId }) : scope === "project" ? listKey({ project: projectId }) : listKey();
  const { data, loading, error, refresh } = useQuery<{ artifacts: Artifact[] }>(key, { pollMs: 30000, staleMs: 0 });
  useEvent(["artifact.changed"], () => void refresh(), [refresh]);
  const open = (id: string) => navigate(pathFor("artifacts", id, { session: sessionId, project: projectId }));
  // A whiteboard is the one kind the operator starts from here (the agent makes pages and designs). It
  // needs a chat or a project to belong to, so it is offered where the list is one chat's or project's.
  const home = scope === "chat" && sessionId ? { session_id: sessionId } : scope === "project" && projectId ? { project_id: projectId } : null;
  const create = home ? () => void newWhiteboard(home).then((made) => { invalidate("/api/artifacts"); open(made.id); }).catch((exc) => toast(errorText(exc))) : null;

  const all = useMemo(() => (Array.isArray(data?.artifacts) ? data!.artifacts : []).filter((item) => !hidden.has(item.id)), [data, hidden]);
  const shown = useMemo(() => {
    const words = query.trim().toLocaleLowerCase();
    return all.filter((item) => (kind === "all" || item.type === kind) && (!words || item.title.toLocaleLowerCase().includes(words)));
  }, [all, kind, query]);

  function remove(item: Artifact) {
    setHidden((set) => new Set(set).add(item.id));
    deleteWithUndo(
      t("artifacts.deleted", { title: item.title }),
      async () => { await api.delete(`/api/artifacts/${encodeURIComponent(item.id)}`); invalidate("/api/artifacts"); void refresh(); },
      () => setHidden((set) => { const next = new Set(set); next.delete(item.id); return next; }),
      (exc) => toast(errorText(exc)),
    );
  }

  function menuFor(item: Artifact): MenuItem[] {
    return [
      { label: t("common.open"), icon: "external", onSelect: () => open(item.id) },
      "-",
      { label: t("common.delete"), icon: "trash", danger: true, onSelect: () => remove(item) },
    ];
  }

  const scopes = [
    { id: "all" as const, label: t("artifacts.scope.all") },
    ...(sessionId ? [{ id: "chat" as const, label: t("artifacts.scope.chat") }] : []),
    ...(projectId ? [{ id: "project" as const, label: t("artifacts.scope.project") }] : []),
  ];
  const filters = (
    <>
      {create && <Button size="sm" icon="plus" onClick={create}>{t("whiteboard.new")}</Button>}
      {scopes.length > 1 && <Segmented<Scope> value={scope} onChange={setScope} label={t("artifacts.scope")} options={scopes} />}
      <Segmented<Kind> value={kind} onChange={setKind} label={t("artifacts.kind")} options={[{ id: "all", label: t("artifacts.kind.all") }, { id: "page", label: t("artifacts.kind.page") }, { id: "design", label: t("artifacts.kind.design") }, { id: "whiteboard", label: t("artifacts.kind.whiteboard") }]} />
    </>
  );
  const search = all.length > 5 && (
    <label className="af-search">
      <Icon name="search" size={16} />
      <input type="search" value={query} onChange={(event) => setQuery(event.target.value)} placeholder={t("artifacts.search")} aria-label={t("artifacts.search")} />
    </label>
  );
  return (
    <>
      <PageHeader title={t("nav.artifacts")} actions={!phone && <>{search}{filters}</>} />
      <Page width="list" className="artifacts-screen">
        {phone && <div className="af-filters">{search}{filters}</div>}
        {error && !data && <EmptyState icon="alert" tone="bad" title={t("artifacts.error")} body={error} action={<button type="button" className="btn primary" onClick={() => void refresh()}>{t("common.retry")}</button>} />}
        {loading && !data && <RowSkeleton rows={4} lead="square" />}
        {data && all.length === 0 && <EmptyState icon="shapes" title={t(scope === "chat" ? "artifacts.empty.chat" : scope === "project" ? "artifacts.empty.project" : "artifacts.empty.title")} body={t("artifacts.empty.body")} />}
        {data && all.length > 0 && shown.length === 0 && <EmptyState icon="search" title={t("artifacts.search.none")} />}
        {shown.length > 0 && (
          <div className="af-list" role="list">
            {shown.map((item) => (
              <div role="listitem" key={item.id}>
                <Row height={56} title={item.title || t("artifacts.untitled")} meta={artifactMeta(item)} lead={<ArtifactGlyph type={item.type} />} onOpen={() => open(item.id)} actions={menuFor(item)} data={{ artifact: item.id, type: item.type }} className="af-row" />
              </div>
            ))}
          </div>
        )}
      </Page>
    </>
  );
}
