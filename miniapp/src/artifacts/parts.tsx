// Small pieces the list, the panel's tab, the chat's cards and the viewer share, kept apart from the
// viewer so a chat that only lists artifacts never loads the canvas.

import { Icon } from "../icons";
import { t } from "../i18n";
import { relTimeLong } from "../format";
import { typeIcon, type Artifact } from "./model";

/** An artifact's kind in the reader's words; a kind this app does not know yet by its own name. */
export function kindName(type: string): string {
  return type === "design" ? t("artifacts.type.design") : type === "page" ? t("artifacts.type.page") : type;
}

/** How a row says what an artifact is: its kind, its version, when it last changed, and that a link
 *  to it is out, since that is the one thing about it someone else can see. */
export function artifactMeta(item: Artifact): string {
  const version = item.version ? t("artifacts.version.short", { n: item.version }) : t("artifacts.version.none");
  return [kindName(item.type), version, relTimeLong(item.updated_at), item.shared ? t("artifacts.shared") : ""].filter(Boolean).join(" · ");
}

export function ArtifactGlyph({ type, shared = false }: { type: string; shared?: boolean }) {
  return (
    <span className={`af-glyph ${type} ${shared ? "shared" : ""}`} aria-hidden="true">
      <Icon name={typeIcon(type)} size={16} />
      {shared && <span className="af-glyph-link" data-shared="true"><Icon name="link" size={12} /></span>}
    </span>
  );
}
