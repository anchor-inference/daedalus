// A new whiteboard from the app. It starts at version 0, with no board.json yet: the viewer draws an
// empty board for it, and the operator's first card is its first version.

import { api } from "../../api";
import { t } from "../../i18n";
import type { Artifact } from "../model";

export function newWhiteboard(scope: { session_id: string } | { project_id: string }): Promise<Artifact> {
  return api.post<Artifact>("/api/artifacts", { type: "whiteboard", title: t("whiteboard.untitled"), ...scope });
}
