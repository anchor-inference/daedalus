// A raw item drawn by what it is: a picture as a thumbnail that opens full size, a voice note as a
// player, a PDF or any other file as a tile that opens or downloads it. The bytes come through the
// one raw route with the auth header (api.ts, rawBlob), so the same parts work in a browser, the
// desktop launcher and Telegram.

import { useState } from "react";
import { t } from "../i18n";
import { Icon } from "../icons";
import { bytes } from "../format";
import { rawBlob, rawKind, useRawBlob } from "./api";
import type { RawItem } from "./types";

/** Opens a raw item's bytes in a new tab (a PDF, a picture at full size), or saves them. */
export async function openRaw(raw: RawItem, save = false): Promise<void> {
  const url = await rawBlob(raw.url);
  const a = document.createElement("a");
  a.href = url;
  if (save) a.download = raw.name;
  else {
    a.target = "_blank";
    a.rel = "noopener";
  }
  a.click();
}

export function RawThumb({ raw, className = "" }: { raw: RawItem; className?: string }) {
  const src = useRawBlob(`${raw.url}?variant=thumb`);
  return (
    <button type="button" className={`atlas-thumb ${className}`} onClick={() => void openRaw(raw)} aria-label={t("atlas.raw.openPicture", { name: raw.name })} title={raw.name} data-raw={raw.id}>
      {src ? <img src={src} alt={raw.name} loading="lazy" draggable={false} /> : <span className="atlas-thumb-wait" aria-hidden>{src === "" ? <Icon name="image" size={20} /> : null}</span>}
    </button>
  );
}

export function RawAudio({ raw }: { raw: RawItem }) {
  const [asked, setAsked] = useState(false);
  const src = useRawBlob(asked ? raw.url : null);
  return (
    <div className="atlas-audio" data-raw={raw.id}>
      <Icon name="voice" size={16} />
      {asked && src ? (
        <audio controls autoPlay preload="metadata" src={src} aria-label={raw.name} />
      ) : (
        <button type="button" className="btn small atlas-audio-play" onClick={() => setAsked(true)} aria-label={t("atlas.raw.play", { name: raw.name })} disabled={asked && src === null}>
          <Icon name="play" size={14} />{t("atlas.raw.playShort")}
        </button>
      )}
      <span className="atlas-audio-name truncate">{raw.name}</span>
    </div>
  );
}

export function RawFile({ raw }: { raw: RawItem }) {
  const kind = rawKind(raw);
  return (
    <div className="atlas-file" data-raw={raw.id}>
      <span className="atlas-file-mark" aria-hidden><Icon name={kind === "pdf" ? "file" : kind === "text" ? "note" : "attach"} size={16} /></span>
      <span className="atlas-file-body">
        <span className="atlas-file-name truncate">{raw.name}</span>
        <span className="atlas-file-meta">{kind === "pdf" ? "PDF" : raw.mime || t("atlas.raw.file")} · {bytes(raw.size)}</span>
      </span>
      <button type="button" className="iconbtn flat" onClick={() => void openRaw(raw)} aria-label={t("atlas.raw.open", { name: raw.name })} title={t("common.open")}><Icon name="external" size={16} /></button>
      <button type="button" className="iconbtn flat" onClick={() => void openRaw(raw, true)} aria-label={t("atlas.raw.save", { name: raw.name })} title={t("atlas.raw.saveShort")}><Icon name="download" size={16} /></button>
    </div>
  );
}

/** Every raw item of a drop or a page: the pictures together as a strip, then players and tiles. */
export function RawList({ raws }: { raws: RawItem[] }) {
  if (!raws.length) return null;
  const pictures = raws.filter((r) => rawKind(r) === "image");
  const rest = raws.filter((r) => rawKind(r) !== "image");
  return (
    <div className="atlas-raws">
      {pictures.length > 0 && <div className="atlas-thumbs">{pictures.map((r) => <RawThumb key={r.id} raw={r} />)}</div>}
      {rest.map((r) => (rawKind(r) === "audio" ? <RawAudio key={r.id} raw={r} /> : <RawFile key={r.id} raw={r} />))}
    </div>
  );
}
