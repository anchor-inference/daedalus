// Small pieces the list, the panel's tab, the chat's cards and the viewer share, kept apart from the
// viewer so a chat that only lists artifacts never loads the canvas.

import { Icon } from "../icons";
import { t } from "../i18n";
import { relTimeLong } from "../format";
import { typeIcon, type Artifact } from "./model";

/** An artifact's kind in the reader's words; a kind this app does not know yet by its own name. */
export function kindName(type: string): string {
  return type === "design" ? t("artifacts.type.design") : type === "page" ? t("artifacts.type.page") : type === "whiteboard" ? t("artifacts.type.whiteboard") : type;
}

/** How a row says what an artifact is: its kind, its version and when it last changed. */
export function artifactMeta(item: Artifact): string {
  const version = item.version ? t("artifacts.version.short", { n: item.version }) : t("artifacts.version.none");
  return [kindName(item.type), version, relTimeLong(item.updated_at)].filter(Boolean).join(" · ");
}

export function ArtifactGlyph({ type }: { type: string }) {
  return <span className={`af-glyph ${type}`} aria-hidden="true"><Icon name={typeIcon(type)} size={16} /></span>;
}
