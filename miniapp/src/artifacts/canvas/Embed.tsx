// Another artifact placed on a canvas: an `embed` element draws the page or design it names live,
// through the same sandboxed frame and the same signed address on the services door as the artifact's
// own viewer, so a page on a canvas is exactly as walled off as the page opened by itself. A page
// shows its index.html; a design its launch artboard, or the first one it lists.
//
// The frame follows the artifact's live version: when the agent writes it, the frame loads the new
// files.

import { useCallback, useEffect, useState } from "react";
import { api, ApiError } from "../../api";
import { useEvent } from "../../events";
import { Icon } from "../../icons";
import { t } from "../../i18n";
import { navigate, pathFor } from "../../router";
import { ArtifactFrame } from "../bridge";
import { frameSrc, parseDesign, typeIcon, type ArtifactDetail, type FrameAnswer } from "../model";
import { kindName } from "../parts";

type Shown =
  | { state: "loading" }
  | { state: "gone" }
  | { state: "nodoor"; title: string; type: string }
  | { state: "empty"; title: string; type: string }
  | { state: "failed"; message: string }
  | { state: "ready"; title: string; type: string; src: string };

/** The file a frame of the artifact opens: a page's index.html, a design's launch or first artboard. */
async function entryOf(id: string, detail: ArtifactDetail): Promise<string | null> {
  const files = detail.version.files ?? [];
  const pages = files.filter((file) => /\.html?$/i.test(file.path)).map((file) => file.path);
  if (detail.artifact.type === "design" && files.some((file) => file.path === "canvas.json")) {
    const index = parseDesign(await api.getText(`/api/artifacts/${encodeURIComponent(id)}/file/canvas.json`).catch(() => ""));
    const chosen = index?.launch.file ?? index?.boards[0]?.path ?? null;
    if (chosen && pages.includes(chosen)) return chosen;
  }
  return pages.includes("index.html") ? "index.html" : pages[0] ?? null;
}

async function load(id: string): Promise<Shown> {
  let detail: ArtifactDetail;
  try {
    detail = await api.get<ArtifactDetail>(`/api/artifacts/${encodeURIComponent(id)}`);
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) return { state: "gone" };
    throw error;
  }
  const { title, type } = detail.artifact;
  const entry = await entryOf(id, detail);
  if (!entry) return { state: "empty", title, type };
  let frame: FrameAnswer;
  try {
    frame = await api.get<FrameAnswer>(`/api/artifacts/${encodeURIComponent(id)}/frame`);
  } catch (error) {
    if (error instanceof ApiError && error.status === 409) return { state: "nodoor", title, type };
    throw error;
  }
  const base = frame.base.endsWith("/") ? frame.base : `${frame.base}/`;
  return { state: "ready", title, type, src: frameSrc(base, entry, detail.version.files ?? []) };
}

export function Embed({ artifact: id }: { artifact: string }) {
  const [shown, setShown] = useState<Shown>({ state: "loading" });
  const reload = useCallback(() => {
    let active = true;
    load(id).then((next) => { if (active) setShown(next); }).catch((error) => { if (active) setShown({ state: "failed", message: error instanceof Error ? error.message : String(error) }); });
    return () => { active = false; };
  }, [id]);
  useEffect(() => reload(), [reload]);
  useEvent(["artifact.changed"], (event) => {
    if ((event.payload as { id?: string }).id === id) reload();
  }, [id, reload]);

  const title = "title" in shown ? shown.title : "";
  const type = "type" in shown ? shown.type : "";
  const open = pathFor("artifacts", id);
  return (
    <>
      <div className="cv-frame-head" title={title || id}>
        <Icon name={type ? typeIcon(type) : "shapes"} size={14} />
        <span className="cv-frame-name">{title || t("artifacts.embed")}</span>
        {type && <span className="cv-frame-kind">{kindName(type)}</span>}
        <a
          className="cv-frame-open"
          href={open}
          aria-label={t("artifacts.embed.open")}
          title={t("artifacts.embed.open")}
          data-ui=""
          onPointerDown={(event) => event.stopPropagation()}
          onClick={(event) => { event.preventDefault(); navigate(open); }}
        >
          <Icon name="external" size={14} />
        </a>
      </div>
      <div className="cv-frame-body">
        {shown.state === "loading" ? (
          <div className="cv-frame-wait" />
        ) : shown.state === "ready" ? (
          <ArtifactFrame src={shown.src} title={shown.title} />
        ) : (
          <div className="cv-frame-notice" role="status">
            <Icon name={shown.state === "gone" ? "trash" : shown.state === "nodoor" ? "globe" : "alert"} size={40} />
            <strong>{t(`artifacts.embed.${shown.state}`)}</strong>
            {shown.state === "failed" && <span>{shown.message}</span>}
          </div>
        )}
      </div>
    </>
  );
}
