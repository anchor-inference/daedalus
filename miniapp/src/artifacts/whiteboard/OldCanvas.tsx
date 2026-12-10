// The address a canvas had before canvases became whiteboards, /app/canvas/<id>, kept only to send the
// reader on to the whiteboard the canvas became (/app/artifacts/<id>). This is the one old address kept
// alive on purpose: chat messages written before the change link canvases this way, and a transcript is
// never rewritten. The host keeps which whiteboard each canvas became; an id it does not know (a canvas
// deleted before the change) lands on the list of artifacts with a word saying so.

import { useEffect } from "react";
import { api } from "../../api";
import { t } from "../../i18n";
import { navigate, pathFor } from "../../router";

export function OldCanvas({ id, toast }: { id: string | null; toast: (message: string) => void }) {
  useEffect(() => {
    let active = true;
    if (!id) {
      navigate(pathFor("artifacts"), { replace: true });
      return;
    }
    api.get<{ id: string; link: string }>(`/api/canvas-links/${encodeURIComponent(id)}`)
      .then((found) => { if (active) navigate(pathFor("artifacts", found.id), { replace: true }); })
      .catch(() => {
        if (!active) return;
        toast(t("whiteboard.moved.gone"));
        navigate(pathFor("artifacts"), { replace: true });
      });
    return () => { active = false; };
  }, [id, toast]);
  return <div className="af-loading" role="status">{t("common.loading")}</div>;
}
