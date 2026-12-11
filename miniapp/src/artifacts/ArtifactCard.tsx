// The artifacts a turn made or changed, as cards in the conversation under the answer: the kind's
// icon, the title, the kind and version, and Open. The card asks the host for the artifact rather
// than trusting the tool's words, so one renamed or rewritten since is drawn as it is now.
//
// Open puts the artifact beside the chat, in the panel's Artifacts tab, where the conversation stays
// in view; the square button takes it to its own page. Away from a chat (a project's orchestrator,
// a page with no panel for it) Open goes to the page.

import { t } from "../i18n";
import { Icon } from "../icons";
import { navigate, pathFor } from "../router";
import { useQuery } from "../store";
import { besideChat, typeIcon, type ArtifactDetail } from "./model";
import { kindName } from "./parts";

export function ArtifactCard({ id }: { id: string }) {
  const { data, error } = useQuery<ArtifactDetail>(`/api/artifacts/${encodeURIComponent(id)}`, { staleMs: 30000 });
  const artifact = data?.artifact;
  const gone = !data && error !== null;
  const page = pathFor("artifacts", id);
  const open = () => navigate(besideChat(id, window.location) ?? page);
  const meta = gone ? t("artifacts.card.gone") : artifact ? [kindName(artifact.type), artifact.version ? t("artifacts.version.n", { n: artifact.version }) : t("artifacts.version.none"), ...(artifact.shared ? [t("artifacts.shared")] : [])].join(" · ") : "";
  return (
    <div className="artifact af-card" data-artifact={id}>
      <button type="button" className="artifact-main" onClick={open} disabled={gone} title={t("common.open")}>
        <span className={`artifact-glyph ${artifact?.shared ? "shared" : ""}`} aria-hidden><Icon name={typeIcon(artifact?.type ?? "")} size={16} />{artifact?.shared && <span className="af-glyph-link" data-shared="true"><Icon name="link" size={12} /></span>}</span>
        <span className="artifact-text">
          <span className="artifact-name truncate">{artifact?.title || (gone ? id : t("common.loading"))}</span>
          <span className="artifact-meta truncate">{meta}</span>
        </span>
      </button>
      <span className="artifact-actions">
        <a className="iconbtn small af-card-page" href={page} aria-label={t("artifacts.page.open")} title={t("artifacts.page.open")} onClick={(event) => { if (event.metaKey || event.ctrlKey || event.shiftKey) return; event.preventDefault(); navigate(page); }}>
          <Icon name="expand" size={16} />
        </a>
        <button type="button" className="btn small primary af-card-open" onClick={open} disabled={gone}>{t("common.open")}</button>
      </span>
    </div>
  );
}

/** Every artifact the turn touched, once each, under the answer. Nothing is drawn for a turn that touched none. */
export function ArtifactCards({ ids }: { ids: string[] }) {
  if (!ids.length) return null;
  return (
    <div className="artifacts af-cards" aria-label={t("artifacts.card.list")}>
      {ids.map((id) => <ArtifactCard key={id} id={id} />)}
    </div>
  );
}
