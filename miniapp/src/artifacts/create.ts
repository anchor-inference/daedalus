// A new design from the app. It starts at version 0 with no index yet: the viewer draws an empty
// canvas for it, and the operator's first element is its first version.

import { api } from "../api";
import { t } from "../i18n";
import type { Artifact } from "./model";

export function newDesign(scope: { session_id: string } | { project_id: string }): Promise<Artifact> {
  return api.post<Artifact>("/api/artifacts", { type: "design", title: t("artifacts.new.title"), ...scope });
}
