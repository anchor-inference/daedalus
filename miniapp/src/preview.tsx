// File previews: images, Markdown, CSV, PDF, Word, Excel, audio/video and plain text — inline in
// the right panel, in a sheet on a phone, and in a dialog for attachments waiting in the composer. Everything is fetched with the
// auth header (an <img src> cannot carry one) and shown from a blob URL; the office formats are
// converted in the browser by libraries loaded only when such a file is opened.

import { Sheet, toast } from "./ui/dialogs";
import { Segmented } from "./ui/primitives";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { api, inPanel } from "./api";
import { FileTile, fileTileIcon } from "./filetile";
import { Icon } from "./icons";
import { renderMarkdown } from "./md";
import { errorText, fmtBytes } from "./ui";
import { t } from "./i18n";
import { SourceView, JsonView, PatchView, ImageView } from "./previewparts";
import { RawHtml } from "./rawhtml";
import { HtmlPreview, HtmlNavigation } from "./htmlpreview";
import { parseCsv } from "./csv";
export { parseCsv } from "./csv";
import { FileSkeleton } from "./feedback";
import { createSharedFetch, type Joined } from "./sharedfetch";
import { routed } from "./visit";
import { useEdgeFade } from "./edgefade";

/** Where the bytes come from: a file under a session API root, or a File object from the composer.
 * `lines` ("20-40", or a single number) is what an answer cited: the file opens as source with that range marked.
 * `mime` is the type the host recorded, when it knows one: it says what a file is where its name does not. */
export type PreviewSource = { base: string; path: string; lines?: string; mime?: string } | { file: File };

export const sessionBase = (sessionId: string) => `/api/sessions/${sessionId}`;

export type PreviewKind = "image" | "markdown" | "csv" | "pdf" | "docx" | "sheet" | "audio" | "video" | "text" | "html" | "json" | "diff" | "other";

const IMAGE_RE = /\.(png|jpe?g|gif|webp|bmp|svg|avif|ico)$/i;
const TEXT_RE = /\.(txt|log|json|jsonl|ya?ml|toml|ini|cfg|conf|env|py|ts|tsx|js|jsx|mjs|cjs|sh|bash|zsh|sql|xml|rs|go|java|kt|c|h|cpp|hpp|cs|rb|php|swift|css|scss|less|diff|patch|lock|gitignore|dockerfile|makefile|tex|bib|srt|vtt)$/i;

export function previewKind(name: string): PreviewKind {
  const n = name.toLowerCase();
  if (/\.(json|jsonl)$/.test(n)) return "json";
  if (/\.(diff|patch)$/.test(n)) return "diff";
  if (IMAGE_RE.test(n)) return "image";
  if (/\.(md|markdown|mdx)$/.test(n)) return "markdown";
  if (/\.(csv|tsv)$/.test(n)) return "csv";
  if (/\.pdf$/.test(n)) return "pdf";
  if (/\.docx$/.test(n)) return "docx";
  if (/\.(xlsx|xlsm|xls|ods)$/.test(n)) return "sheet";
  if (/\.(mp3|wav|ogg|oga|m4a|flac|aac|opus)$/.test(n)) return "audio";
  if (/\.(mp4|webm|mov|m4v|ogv)$/.test(n)) return "video";
  if (/\.(html?|htm)$/.test(n)) return "html";
  if (TEXT_RE.test(n) || !/\.[a-z0-9]{1,8}$/.test(n)) return "text";
  return "other";
}

/** How much of a file of an unknown kind is read to tell text from binary. */
const SNIFF_BYTES = 8192;

/** Whether the first bytes of a file are text: no NUL, and valid UTF-8 (a character cut at the end of
 *  the sample is allowed — the sample ends wherever it ends). */
export function looksLikeText(head: Uint8Array): boolean {
  if (head.includes(0)) return false;
  try {
    new TextDecoder("utf-8", { fatal: true }).decode(head, { stream: true });
    return true;
  } catch {
    return false;
  }
}

/** Kinds no viewer reads, known by name: an archive, a program, a font, a database. Opening one only
 *  to be offered its download is a wasted download, so these go straight to the download. */
const BINARY_RE = /\.(zip|gz|tgz|bz2|xz|zst|7z|rar|tar|exe|dll|so|dylib|bin|iso|dmg|msi|deb|rpm|apk|ipa|jar|class|o|a|lib|obj|pyc|wasm|woff2?|ttf|otf|eot|sqlite3?|db|psd|ai|sketch|fig|doc|xls|ppt|pptx|odt|odp|key|numbers|pages|heic|tiff?|raw|cr2|nef|mkv|avi|wmv|flv)$/i;

/** Whether a file opens in the viewer: a kind it draws, or one it may find to be text once it reads the
 *  first bytes. */
export function canPreview(name: string): boolean {
  return previewKind(name) !== "other" || !BINARY_RE.test(name);
}

/** What a file's row draws before its name: the glyph of its kind, or a folder's. */
export function fileGlyph(name: string, dir = false): ReactNode {
  if (dir) return <Icon name="folder" size={16} />;
  const kind = previewKind(name);
  const family = kind === "docx" ? "document" : kind === "csv" ? "sheet" : kind === "markdown" ? "text" : kind === "json" || kind === "diff" || kind === "html" ? "code" : kind === "other" ? "file" : kind;
  return <Icon name={fileTileIcon(family)} size={16} />;
}

/** How much of a long file name's end is kept when the name alone is wider than its line: the
 *  extension and the characters before it, which tell versions and dates apart. */
const NAME_TAIL = 10;

/** A file's name that, when it must give way at all, gives way in its middle and keeps its end
 *  ("langpt-users-all-2…11-26.xlsx"): cut at its end it lost the extension and the date. */
export function FileName({ name }: { name: string }) {
  if (name.length <= NAME_TAIL * 2) return <span className="file-name"><span className="file-name-head">{name}</span></span>;
  return <span className="file-name"><span className="file-name-head">{name.slice(0, -NAME_TAIL)}</span><span className="file-name-tail">{name.slice(-NAME_TAIL)}</span></span>;
}

/** The address a browser tab can open the file at: the token travels in the query, since a tab carries no header. */
export function downloadHref(base: string, path: string): string {
  let token: string | null = null;
  try {
    token = sessionStorage.getItem("daedalus_token");
  } catch {
    /* private mode */
  }
  // A live link's page names the file under its own prefix: a link carries no header, only its address.
  return routed(`${base}/download?path=${encodeURIComponent(path)}${token ? `&token=${encodeURIComponent(token)}` : ""}`);
}

/**
 * Saves a file from the side panel. A link there goes out with no credential and answered 401, so
 * the bytes are read with the panel's own and handed to the browser as a blob; the extension's frame
 * allows the download. Anywhere else the link itself does this and this is not called.
 */
export async function saveFromPanel(href: string, filename: string): Promise<void> {
  try {
    const res = await api.fetch(href);
    if (!res.ok) throw new Error(res.status === 404 ? t("preview.nofile") : t("preview.failed", { status: res.status }));
    const url = URL.createObjectURL(await res.blob());
    const link = document.createElement("a");
    link.href = url;
    link.download = filename;
    document.body.append(link);
    link.click();
    link.remove();
    // A download reads the blob after the click returns; a minute is long past that for any file.
    window.setTimeout(() => URL.revokeObjectURL(url), 60_000);
  } catch (e) {
    toast(errorText(e));
  }
}

/** What a press on a file with no preview does: the link's own address in a new tab, or the panel's save. */
export function openOrSave(href: string, filename: string): void {
  if (inPanel()) void saveFromPanel(href, filename);
  else window.open(href, "_blank", "noreferrer");
}

function sourceName(src: PreviewSource): string {
  return "file" in src ? src.file.name : src.path.split("/").pop() || src.path;
}

const downloads = createSharedFetch<Blob>();

/** The bytes of a source. A file on the host is read once however many viewers ask for it at the
 *  same moment (sharedfetch.ts); a file from the composer is already here. */
function sourceBlob(src: PreviewSource, onProgress: (value: number | null) => void): Joined<Blob> {
  if ("file" in src) return { promise: Promise.resolve(src.file), release: () => undefined };
  const url = `${src.base}/download?path=${encodeURIComponent(src.path)}`;
  return downloads.join(url, (signal, progress) => fetchBlob(url, signal, progress), onProgress);
}

async function fetchBlob(url: string, signal: AbortSignal, progress: (value: number | null) => void): Promise<Blob> {
  const res = await api.fetch(url, { signal });
  if (!res.ok) throw new Error(res.status === 404 ? t("preview.nofile") : t("preview.failed", { status: res.status }));
  if (!res.body) return res.blob();
  const reader = res.body.getReader();
  const total = Number(res.headers.get("content-length"));
  const chunks: Uint8Array<ArrayBuffer>[] = [];
  let received = 0;
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    chunks.push(value);
    received += value.length;
    progress(total > 0 ? Math.min(1, received / total) : null);
  }
  return new Blob(chunks, { type: res.headers.get("content-type") || "application/octet-stream" });
}

/** A blob URL for the source, revoked when the component that asked for it goes away. */
export function useBlobUrl(src: PreviewSource | null): { url: string | null; blob: Blob | null; error: string | null; progress: number | null } {
  const [state, setState] = useState<{ url: string | null; blob: Blob | null; error: string | null; progress: number | null }>({ url: null, blob: null, error: null, progress: null });
  const key = src === null ? "" : "file" in src ? `file:${src.file.name}:${src.file.size}:${src.file.lastModified}` : `${src.base}:${src.path}`;
  useEffect(() => {
    if (!src) return;
    let url: string | null = null;
    let gone = false;
    setState({ url: null, blob: null, error: null, progress: null });
    const read = sourceBlob(src, (progress) => { if (!gone) setState((s) => ({ ...s, progress })); });
    read.promise
      .then((blob) => {
        if (gone) return;
        url = URL.createObjectURL(blob);
        setState({ url, blob, error: null, progress: 1 });
      })
      .catch((e) => !gone && setState({ url: null, blob: null, error: errorText(e), progress: null }));
    return () => {
      gone = true;
      read.release();
      if (url) URL.revokeObjectURL(url);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);
  return state;
}

/** An image fetched with the auth header. */
export function AuthImg({ src, alt, className, onClick }: { src: PreviewSource; alt: string; className?: string; onClick?: () => void }) {
  const { url, error } = useBlobUrl(src);
  if (error) return <span className="sub">{alt}: {error}</span>;
  if (!url) return <span className={`${className ?? ""} img-loading`} aria-busy="true" />;
  return <img className={className} src={url} alt={alt} onClick={onClick} style={onClick ? { cursor: "zoom-in" } : undefined} />;
}

// ── parsers ────────────────────────────────────────────────────────────────────────────

/** A cell longer than this wraps in a column of a readable width; a shorter one keeps to its line. */
const LONG_CELL = 32;

/**
 * A sheet or a CSV as a table that ends at its last row and scrolls both ways inside its own frame,
 * the head row staying in view. A long cell wraps in its column instead of being cut, the one way
 * to read it that works the same under a pointer and a finger, in the panel and in the sheet; the
 * short ones (numbers, dates, names) stay on their line, so a wide sheet scrolls sideways rather
 * than folding every column, and the edge that has more behind it fades.
 */
function Grid({ rows, note }: { rows: string[][]; note?: string }) {
  const frame = useRef<HTMLDivElement>(null);
  useEdgeFade(frame, rows);
  if (!rows.length) return <div className="empty">{t("preview.empty")}</div>;
  const width = Math.max(...rows.map((r) => r.length));
  const cell = (text: string) => (text.length > LONG_CELL ? "long" : undefined);
  return (
    <>
      <div ref={frame} className="preview-grid" tabIndex={0} role="region" aria-label={t("preview.table")}>
        <table>
          <thead>
            <tr>
              <th className="num">#</th>
              {Array.from({ length: width }, (_, i) => <th key={i} className={cell(rows[0][i] ?? "")}>{rows[0][i] ?? ""}</th>)}
            </tr>
          </thead>
          <tbody>
            {rows.slice(1).map((r, i) => (
              <tr key={i}>
                <td className="num">{i + 1}</td>
                {Array.from({ length: width }, (_, j) => <td key={j} className={cell(r[j] ?? "")}>{r[j] ?? ""}</td>)}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {note && <div className="sub preview-grid-note">{note}</div>}
    </>
  );
}

// ── cited lines ────────────────────────────────────────────────────────────────────────

/** "20-40" or "20" → the inclusive line range, or null when it is neither. */
export function parseRange(spec: string): { from: number; to: number } | null {
  const m = /^\s*(\d+)\s*(?:[-–:]\s*(\d+))?\s*$/.exec(spec);
  if (!m) return null;
  const from = Number(m[1]);
  const to = m[2] ? Number(m[2]) : from;
  return from >= 1 && to >= from ? { from, to } : null;
}

const TEXT_LIMIT = 512_000;

/** What the viewer learned about the file once it arrived: for the host's toolbar (download, size). */
export type ViewerInfo = { url: string | null; size: number | null; name: string; kind: PreviewKind; loading: boolean; progress: number | null };

/** The file itself, rendered inline into whatever hosts it: the preview dialog, the right panel's
 *  Preview tab, a phone sheet. It fetches, parses and draws; the host draws the chrome around it. */
export function Viewer({ src, onInfo, onNavigation, className }: { src: PreviewSource; onInfo?: (info: ViewerInfo) => void; onNavigation?: (nav: HtmlNavigation | null) => void; className?: string }) {
  const name = sourceName(src);
  // A cited range is about the source, so a Markdown or CSV file opens as text rather than rendered;
  // the rendered view stays one press away. The range once decided the view outright, with the
  // Preview button disabled, and a file an answer cited by lines could never be read rendered.
  const cited = "path" in src && src.lines ? parseRange(src.lines) : null;
  const [source, setSource] = useState(!!cited);
  const [binary, setBinary] = useState(false);
  const { url, blob, error, progress } = useBlobUrl(src);
  // A name the list of kinds does not know (".proto", ".hcl", ".nfo", a lock file) used to be "no
  // preview, download": the bytes now decide. Text in UTF-8 without a NUL reads as text whatever the
  // name ends with; anything else keeps the download card.
  const [sniffed, setSniffed] = useState<boolean | null>(null);
  useEffect(() => {
    setSniffed(null);
    if (previewKind(name) !== "other" || !blob) return;
    let gone = false;
    void blob.slice(0, SNIFF_BYTES).arrayBuffer().then((head) => { if (!gone) setSniffed(looksLikeText(new Uint8Array(head))); }, () => { if (!gone) setSniffed(false); });
    return () => { gone = true; };
  }, [blob, name]);
  const natural = previewKind(name) === "other" && sniffed ? "text" : previewKind(name);
  const kind = binary ? "other" : source && ["markdown", "csv", "html", "json", "diff", "text"].includes(natural) ? "text" : natural;
  const [pdfUrl, setPdfUrl] = useState<string | null>(null);
  const [pdfError, setPdfError] = useState<string | null>(null);
  const [body, setBody] = useState<{ html?: string; text?: string; rows?: string[][]; sheets?: { name: string; rows: string[][] }[]; error?: string } | null>(null);
  const [sheet, setSheet] = useState(0);

  useEffect(() => {
    setPdfUrl(null);
    setPdfError(null);
    if (kind !== "pdf" || !blob) return;
    // The native PDF viewer cannot run in a sandboxed frame. A data URL gives its document an
    // opaque origin while keeping the viewer usable; the original blob URL remains a download.
    const reader = new FileReader();
    reader.onload = () => setPdfUrl(String(reader.result));
    reader.onerror = () => setPdfError(t("preview.nofile"));
    reader.readAsDataURL(new Blob([blob], { type: "application/pdf" }));
    return () => { reader.onload = null; reader.onerror = null; reader.abort(); };
  }, [blob, kind]);

  useEffect(() => {
    setBody(null);
    setSheet(0);
    if (!blob) return;
    let gone = false;
    const done = (b: typeof body) => !gone && setBody(b);
    (async () => {
      try {
        if (kind === "markdown" || kind === "text" || kind === "csv" || kind === "html" || kind === "json" || kind === "diff") {
          const text = await blob.slice(0, TEXT_LIMIT).text();
          if (text.includes("\0")) { if (!gone) setBinary(true); return; }
          const clipped = blob.size > TEXT_LIMIT ? `\n\n${t("preview.more", { size: fmtBytes(blob.size - TEXT_LIMIT) })}` : "";
          if (kind === "markdown") done({ html: renderMarkdown(text + clipped) });
          else if (kind === "csv") {
            const rows = parseCsv(text, 2000, /\.tsv$/i.test(name) ? "\t" : undefined);
            done({ rows, error: rows.length >= 2000 ? t("preview.rows") : undefined });
          } else done({ text: text + clipped });
        } else if (kind === "docx") {
          const mammoth = await import("mammoth");
          const r = await mammoth.convertToHtml({ arrayBuffer: await blob.arrayBuffer() });
          done({ html: r.value });
        } else if (kind === "sheet") {
          const XLSX = await import("xlsx");
          const wb = XLSX.read(await blob.arrayBuffer(), { type: "array" });
          const sheets = wb.SheetNames.map((n) => {
            const rows = XLSX.utils.sheet_to_json<unknown[]>(wb.Sheets[n], { header: 1, raw: false, defval: "" }) as unknown[][];
            return { name: n, rows: rows.slice(0, 2000).map((r) => r.map((c) => (c === null || c === undefined ? "" : String(c)))) };
          });
          done({ sheets });
        } else done({});
      } catch (e) {
        done({ error: errorText(e) });
      }
    })();
    return () => {
      gone = true;
    };
  }, [blob, kind]);

  const sniffing = previewKind(name) === "other" && !!blob && sniffed === null;
  const failure = error ?? pdfError ?? (body?.rows ? null : body?.error);
  const loading = !failure && (!url || sniffing || (kind === "pdf" && !pdfUrl) || (kind !== "image" && kind !== "pdf" && kind !== "audio" && kind !== "video" && kind !== "other" && !body));

  useEffect(() => { onInfo?.({ url, size: blob?.size ?? null, name, kind, loading, progress }); }, [url, blob, name, kind, loading, progress, onInfo]);

  return (
    // The kind is an attribute, not a class: as the class `sheet` a workbook's viewer took on the
    // Sheet dialog's own surface and width, and drew a grey card past the panel's edge and down to
    // its foot.
    <div className={`viewer ${className ?? ""}`} data-kind={kind}>
      {!onInfo && loading && <div className={`preview-progress ${progress === null ? "busy" : ""}`} role="progressbar" aria-label={t("common.loading")}><i style={progress === null ? undefined : { width: `${progress * 100}%` }} /></div>}
      {["markdown", "html", "json", "diff"].includes(previewKind(name)) && (
        <div className="source-tools">
          <Segmented label={t("preview.view")} value={source ? "source" : "rendered"} onChange={(id) => setSource(id === "source")}
            options={[{ id: "rendered", label: t("preview.rendered") }, { id: "source", label: t("preview.source") }]} />
        </div>
      )}
      {body?.sheets && body.sheets.length > 1 && (
        <div className="preview-tabs">
          <Segmented label={t("preview.sheets")} value={String(sheet)} onChange={(id) => setSheet(Number(id))} options={body.sheets.map((s, i) => ({ id: String(i), label: s.name }))} />
        </div>
      )}
      <div className="preview-body">
        {failure && <div className="empty">{failure}</div>}
        {loading && <FileSkeleton />}
        {!failure && url && kind === "image" && <ImageView url={url} name={name} />}
        {!failure && pdfUrl && kind === "pdf" && <iframe className="preview-frame" src={pdfUrl} title={name} />}
        {!failure && url && kind === "audio" && <audio className="preview-media" controls src={url} />}
        {!failure && url && kind === "video" && <video className="preview-media" controls src={url} />}
        {!failure && body?.html && kind === "markdown" && <RawHtml className="answer preview-doc" html={body.html} />}
        {!failure && body?.html && kind === "docx" && <RawHtml className="answer preview-doc docx" html={body.html} />}
        {!failure && body?.text !== undefined && kind === "html" && <HtmlPreview text={body.text} base={"base" in src ? src.base : undefined} path={"path" in src ? src.path : name} onNavigation={onNavigation} />}
        {!failure && body?.text !== undefined && kind === "text" && <SourceView text={body.text} name={name} range={cited} />}
        {!failure && body?.text !== undefined && kind === "json" && <JsonView text={body.text} />}
        {!failure && body?.text !== undefined && kind === "diff" && <PatchView text={body.text} />}
        {!failure && body?.rows && <Grid rows={body.rows} note={body.error} />}
        {!failure && body?.sheets && <Grid rows={body.sheets[sheet]?.rows ?? []} note={(body.sheets[sheet]?.rows.length ?? 0) >= 2000 ? t("preview.rows") : undefined} />}
        {!failure && url && kind === "other" && !sniffing && (
          <div className="preview-none">
            <FileTile family="file" size="lg" />
            <b>{name}</b>
            <span>{t("preview.none")}</span>
            <a className="btn" href={url} download={name}><Icon name="download" size={16} />{t("preview.download")} {fmtBytes(blob?.size ?? 0)}</a>
          </div>
        )}
      </div>
    </div>
  );
}

/** The viewer in a sheet: for a file waiting in the composer, an attachment in the conversation, and
 *  phones without the panel. The sheet is as wide as the file asks: a picture, a PDF or a table wants
 *  the room, a page of text reads best at a column's width. */
export function FilePreview({ src, onClose }: { src: PreviewSource; onClose: () => void }) {
  const name = sourceName(src);
  const cited = "path" in src && src.lines ? parseRange(src.lines) : null;
  const [info, setInfo] = useState<ViewerInfo | null>(null);
  const kind = info?.kind ?? previewKind(name);
  return (
    <Sheet
      size={kind === "other" ? "md" : "xl"}
      className={`preview kind-${kind}`}
      ariaLabel={name}
      onClose={onClose}
      title={(
        <span className="preview-name" title={"file" in src ? name : src.path}>
          <span className="preview-glyph" aria-hidden>{fileGlyph(name)}</span>
          <span className="preview-file"><FileName name={name} /></span>
          {cited && <span className="sub">{t("preview.lines", { range: cited.from === cited.to ? cited.from : `${cited.from}–${cited.to}` })}</span>}
          {info?.size != null && <span className="sub"> · {fmtBytes(info.size)}</span>}
        </span>
      )}
      head={info?.url ? (
        <a className="iconbtn small preview-download" href={info.url} download={name} title={t("common.download")} aria-label={t("common.download")}>
          <Icon name="download" size={16} />
        </a>
      ) : undefined}
    >
      {info?.loading && <div className="preview-progress busy" role="progressbar" aria-label={t("common.loading")}><i /></div>}
      <Viewer src={src} onInfo={setInfo} />
    </Sheet>
  );
}
