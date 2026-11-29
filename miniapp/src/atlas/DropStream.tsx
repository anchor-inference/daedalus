// Atlas mode's landing: a composer that takes anything — typed text, pasted pictures, dragged files,
// several at once, a recorded voice note, a link — and under it the stream of drops. Each drop shows
// what was thrown in, the pipeline's trace as it runs, the pages it became, a question when the
// Archivist needs one, a failure with Retry, and Undo for everything the drop changed.
//
// It must feel instant: a drop is drawn the moment it is sent, from what the browser already holds,
// and the host's copy replaces it when the answer lands; after that its trace fills in from events
// (or a short poll while the event stream is down, see api.ts).

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { WindowedRows } from "../virtual";
import { api } from "../api";
import { plural, t } from "../i18n";
import { Icon } from "../icons";
import { relTime, fullTime } from "../format";
import { atlasPath } from "../router";
import { go, Page, PageHeader, useMedia } from "../shell";
import { errorText } from "../ui";
import { Button, EmptyState, IconButton, RowSkeleton } from "../ui/primitives";
import { recordingName, clock } from "../voicenote";
import { byId, firstUrl, invalidateAll, postDrop, primeDrop, rawKind, useDrops } from "./api";
import { RawList } from "./raws";
import { openQuickCapture } from "./QuickCaptureModal";
import { QUICK_KEY } from "./AtlasShell";
import type { Drop, DropNode, RawItem } from "./types";

type Pending = { file: File; key: string; preview: string | null };

/** A drop drawn before the host has answered: the text, the files as the browser holds them. */
function localDrop(id: string, text: string, files: Pending[]): Drop {
  const now = new Date().toISOString();
  const raws: RawItem[] = files.map((p, i) => ({
    id: `${id}-${i}`, sha256: "", source_kind: "drop", source_ref: "", path: "", mime: p.file.type, size: p.file.size, extracted_text: "",
    status: "pending", created_at: now, deduplicated: false, name: p.file.name, url: p.preview ?? "",
  }));
  return { id, raw_id: null, author_input: text, status: "queued", step: "queued", trace: [], clarification: null, created_nodes: [], error: "", created_at: now, updated_at: now, raws, nodes: [] };
}

/** The recorder of a voice note: the raw recording is what Atlas keeps, so nothing is transcribed
 *  here — the Archivist hears it. */
function useRecorder(onFile: (file: File) => void, toast: (text: string) => void) {
  const [since, setSince] = useState(0);
  const [now, setNow] = useState(0);
  const rec = useRef<MediaRecorder | null>(null);
  useEffect(() => {
    if (!since) return;
    const timer = window.setInterval(() => setNow(Date.now()), 250);
    return () => window.clearInterval(timer);
  }, [since]);
  const supported = typeof MediaRecorder !== "undefined" && !!navigator.mediaDevices?.getUserMedia;
  const start = async () => {
    if (rec.current) return;
    let stream: MediaStream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch {
      toast(t("voicenote.denied"));
      return;
    }
    const type = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg;codecs=opus"].find((x) => MediaRecorder.isTypeSupported?.(x));
    const r = new MediaRecorder(stream, type ? { mimeType: type } : undefined);
    const parts: Blob[] = [];
    let keep = true;
    r.ondataavailable = (e) => e.data.size && parts.push(e.data);
    r.onstop = () => {
      stream.getTracks().forEach((track) => track.stop());
      if (keep && parts.length) {
        const blob = new Blob(parts, { type: r.mimeType || type || "audio/webm" });
        onFile(new File([blob], recordingName(blob.type, new Date()), { type: blob.type || "audio/webm" }));
      }
    };
    (r as MediaRecorder & { discard?: () => void }).discard = () => (keep = false);
    rec.current = r;
    r.start(250);
    setSince(Date.now());
    setNow(Date.now());
  };
  const stop = (keep: boolean) => {
    const r = rec.current as (MediaRecorder & { discard?: () => void }) | null;
    if (!r) return;
    if (!keep) r.discard?.();
    rec.current = null;
    setSince(0);
    if (r.state !== "inactive") r.stop();
  };
  return { supported, recording: since > 0, seconds: since ? (now - since) / 1000 : 0, start, stop };
}

function Composer({ toast }: { toast: (text: string) => void }) {
  const [text, setText] = useState("");
  const [files, setFiles] = useState<Pending[]>([]);
  const [over, setOver] = useState(false);
  const [progress, setProgress] = useState<number | null>(null);
  const field = useRef<HTMLTextAreaElement>(null);
  const picker = useRef<HTMLInputElement>(null);
  const add = useCallback((list: File[]) => {
    setFiles((cur) => [...cur, ...list.map((file, i) => ({ file, key: `${Date.now()}-${i}-${file.name}`, preview: file.type.startsWith("image/") ? URL.createObjectURL(file) : null }))]);
  }, []);
  const recorder = useRecorder((file) => add([file]), toast);
  const send = async () => {
    if (!text.trim() && !files.length) return;
    const id = `local-${Date.now()}`;
    const sent = files;
    const words = text;
    primeDrop(localDrop(id, words, sent));
    setText("");
    setFiles([]);
    setProgress(sent.length ? 0 : null);
    try {
      const made = await postDrop(words, sent.map((p) => p.file), id, sent.length ? setProgress : undefined);
      primeDrop(made.drop, id);
    } catch (e) {
      toast(errorText(e));
      // Put back what was typed and attached, so nothing the operator threw in is lost to a failure.
      setText(words);
      setFiles(sent);
      invalidateAll();
    } finally {
      setProgress(null);
    }
  };
  const url = firstUrl(text);
  return (
    <div className={`atlas-composer ${over ? "over" : ""}`}
      onDragOver={(e) => { if (e.dataTransfer.types.includes("Files")) { e.preventDefault(); setOver(true); } }}
      onDragLeave={() => setOver(false)}
      onDrop={(e) => { e.preventDefault(); setOver(false); add([...e.dataTransfer.files]); }}>
      {recorder.recording ? (
        <div className="voicebar atlas-voicebar" role="group" aria-label={t("voicenote.recording")} data-phase="recording">
          <button type="button" className="iconbtn flat voicebar-cancel" onClick={() => recorder.stop(false)} aria-label={t("voicenote.cancel")}><Icon name="close" /></button>
          <span className="atlas-rec-dot" aria-hidden />
          <span className="voicebar-time">{clock(recorder.seconds)}</span>
          <span className="atlas-rec-label">{t("atlas.drop.recording")}</span>
          <button type="button" className="roundbtn voicebar-stop" onClick={() => recorder.stop(true)} aria-label={t("atlas.drop.recordStop")}><Icon name="stop" size={16} /></button>
        </div>
      ) : (
        <textarea ref={field} className="atlas-composer-field" value={text} rows={3} placeholder={t("atlas.drop.placeholder")} aria-label={t("atlas.drop.placeholder")}
          onChange={(e) => setText(e.target.value)}
          onPaste={(e) => {
            const pasted = [...e.clipboardData.files];
            if (pasted.length) {
              e.preventDefault();
              add(pasted);
            }
          }}
          onKeyDown={(e) => {
            if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
              e.preventDefault();
              void send();
            }
          }} />
      )}
      {(files.length > 0 || url) && (
        <div className="atlas-composer-attached">
          {url && <span className="atlas-linkcard" title={url}><Icon name="link" size={14} /><span className="truncate">{url}</span></span>}
          {files.map((p) => (
            <span key={p.key} className="atlas-pending" title={p.file.name}>
              {p.preview ? <img src={p.preview} alt="" /> : <Icon name={p.file.type.startsWith("audio/") ? "voice" : "file"} size={16} />}
              <span className="truncate">{p.file.name}</span>
              <button type="button" className="iconbtn flat" onClick={() => setFiles((cur) => cur.filter((x) => x.key !== p.key))} aria-label={t("atlas.drop.remove")}><Icon name="close" size={14} /></button>
            </span>
          ))}
        </div>
      )}
      <div className="atlas-composer-row">
        <input ref={picker} type="file" multiple hidden onChange={(e) => { add([...(e.target.files ?? [])]); e.target.value = ""; }} />
        <button type="button" className="iconbtn flat" onClick={() => picker.current?.click()} aria-label={t("atlas.drop.attach")} title={t("atlas.drop.attach")}><Icon name="attach" /></button>
        <button type="button" className="iconbtn flat" onClick={() => void recorder.start()} disabled={!recorder.supported || recorder.recording} aria-label={t("atlas.drop.record")} title={t(recorder.supported ? "atlas.drop.record" : "session.mic.none")}><Icon name="mic" /></button>
        <span className="atlas-composer-hint">{progress !== null ? t("atlas.drop.uploading", { n: Math.round(progress * 100) }) : t("atlas.drop.hint")}</span>
        <Button variant="primary" icon="up" onClick={() => void send()} disabled={!text.trim() && !files.length} data-action="drop-send">{t("atlas.drop.send")}</Button>
      </div>
    </div>
  );
}

const STATUS_TONE: Record<string, string> = { queued: "idle", processing: "running", done: "done", needs_clarification: "waiting", failed: "failed" };

function NodeLink({ node }: { node: DropNode }) {
  const href = atlasPath("wiki", node.slug);
  if (node.deleted) return <span className="atlas-made gone" title={t("atlas.drop.gone")}><s>{node.title}</s></span>;
  return (
    <a className="atlas-made" href={href} onClick={(e) => go(e, href)} data-slug={node.slug}>
      <span className="atlas-made-act">{t(node.action === "patched" ? "atlas.drop.patched" : "atlas.drop.created")}</span>
      <span className="atlas-made-t">{node.title}</span>
    </a>
  );
}

function Clarify({ drop, onDrop, toast }: { drop: Drop; onDrop: (d: Drop) => void; toast: (text: string) => void }) {
  const c = drop.clarification!;
  const [words, setWords] = useState("");
  const [busy, setBusy] = useState(false);
  const answer = async (option: string | null, text: string) => {
    setBusy(true);
    try {
      onDrop(await api.post<Drop>(`/api/atlas/drops/${encodeURIComponent(drop.id)}/clarify`, { option, text }));
    } catch (e) {
      toast(errorText(e));
    } finally {
      setBusy(false);
    }
  };
  if (c.answered) return null;
  return (
    <div className="atlas-clarify" role="group" aria-label={t("atlas.drop.question")}>
      <div className="atlas-clarify-q"><Icon name="ask" size={16} /><span>{c.question}</span></div>
      <div className="atlas-clarify-opts">
        {c.options.map((o) => (
          <Button key={o.id} variant={o.id === c.default ? "primary" : "default"} size="sm" disabled={busy} onClick={() => void answer(o.id, "")} data-option={o.id}>{byId("atlas.clarify.option", o.id, o.label)}</Button>
        ))}
      </div>
      {c.free_text && (
        <form className="atlas-clarify-free" onSubmit={(e) => { e.preventDefault(); if (words.trim()) void answer(null, words.trim()); }}>
          <input className="field" value={words} onChange={(e) => setWords(e.target.value)} placeholder={t("atlas.drop.ownWords")} aria-label={t("atlas.drop.ownWords")} />
          <button type="submit" className="iconbtn flat" disabled={busy || !words.trim()} aria-label={t("atlas.drop.answer")}><Icon name="up" size={16} /></button>
        </form>
      )}
    </div>
  );
}

/** The stream, windowed: an import of thousands of drops keeps a screenful of cards in the page. A
 *  card's height varies (pictures, a trace, a question), so each is measured as it is drawn. */
function DropRows({ drops, focus, toast }: { drops: Drop[]; focus: string | null; toast: (text: string) => void }) {
  const host = useRef<HTMLDivElement>(null);
  const keys = useMemo(() => drops.map((d) => d.id), [drops]);
  return (
    <div ref={host} className="atlas-stream">
      <WindowedRows keys={keys} host={host} rowSelector=":scope > .atlas-drop" estimate={180} overscan={1200} pin={focus ? keys.indexOf(focus) : -1} render={(i) => <DropCard key={drops[i].id} drop={drops[i]} focused={focus === drops[i].id} toast={toast} />} />
    </div>
  );
}

function DropCard({ drop, focused, toast }: { drop: Drop; focused: boolean; toast: (text: string) => void }) {
  const [busy, setBusy] = useState(false);
  const [open, setOpen] = useState(drop.status !== "done");
  const local = drop.id.startsWith("local-");
  const replace = (next: Drop) => primeDrop(next);
  const act = async (path: string, said: string) => {
    setBusy(true);
    try {
      const answer = await api.post<Drop | { drop: Drop }>(`/api/atlas/drops/${encodeURIComponent(drop.id)}/${path}`, {});
      replace("drop" in answer ? answer.drop : answer);
      toast(said);
    } catch (e) {
      toast(errorText(e));
    } finally {
      setBusy(false);
    }
  };
  // A drop still moving keeps its trace open; one that settles folds it to a line, unless the reader opened it.
  useEffect(() => {
    if (drop.status === "processing" || drop.status === "needs_clarification" || drop.status === "failed") setOpen(true);
  }, [drop.status]);
  const done = drop.trace.filter((s) => s.status === "done").length;
  const ref = useRef<HTMLElement>(null);
  useEffect(() => {
    if (focused) ref.current?.scrollIntoView({ block: "center" });
  }, [focused]);
  const kinds = drop.raws.map(rawKind);
  const what = drop.raws.length === 0 ? (firstUrl(drop.author_input) ? "link" : "text") : kinds.every((k) => k === "image") ? "image" : kinds.every((k) => k === "audio") ? "audio" : "files";
  return (
    <article ref={ref} className={`atlas-drop ${focused ? "focused" : ""}`} data-drop={drop.id} data-status={drop.status} aria-busy={drop.status === "processing" || drop.status === "queued"}>
      <header className="atlas-drop-head">
        <Icon name={what === "image" ? "image" : what === "audio" ? "voice" : what === "link" ? "link" : what === "files" ? "attach" : "note"} size={16} />
        <span className="atlas-drop-what">{what === "image" || what === "files" ? plural(`atlas.drop.what.${what}`, drop.raws.length) : t(`atlas.drop.what.${what}`)}</span>
        <span className={`atlas-state tone-${STATUS_TONE[drop.status]}`}>{t(`atlas.drop.status.${drop.status}`)}</span>
        <time className="atlas-drop-time num" dateTime={drop.created_at} title={fullTime(drop.created_at)}>{relTime(drop.created_at)}</time>
      </header>
      {drop.author_input && <p className="atlas-drop-text">{drop.author_input}</p>}
      {drop.raws.length > 0 && (local ? (
        <div className="atlas-raws"><div className="atlas-thumbs">{drop.raws.map((r) => (r.url ? <span key={r.id} className="atlas-thumb"><img src={r.url} alt="" /></span> : <span key={r.id} className="atlas-pending"><Icon name="file" size={16} /><span className="truncate">{r.name}</span></span>))}</div></div>
      ) : <RawList raws={drop.raws} />)}
      {(drop.trace.length > 0 || drop.status === "queued") && (
        <div className="atlas-trace-wrap">
          <button type="button" className="atlas-trace-toggle" onClick={() => setOpen((o) => !o)} aria-expanded={open}>
            <span className={`atlas-chev ${open ? "" : "turned"}`}><Icon name="chevron" size={14} /></span>
            <span>{drop.status === "queued" ? t("atlas.drop.queuedLine") : plural("atlas.drop.steps", drop.trace.length)}</span>
            {drop.status === "done" && drop.trace.length > 0 && <span className="atlas-trace-sum">{t("atlas.drop.stepsDone", { n: done })}</span>}
          </button>
          {open && drop.trace.length > 0 && (
            <ol className="atlas-trace">
              {drop.trace.map((s, i) => (
                <li key={i} className={`atlas-step st-${s.status}`} data-step={s.step}>
                  <span className="atlas-step-mark" aria-hidden>{s.status === "running" ? <span className="atlas-spin" /> : s.status === "failed" ? <Icon name="close" size={12} /> : <Icon name="check" size={12} />}</span>
                  {s.tool && <code className="atlas-tool">{s.tool}</code>}
                  {/* The host writes each step's sentence in English; its step names it in the reader's language. */}
                  <span className="atlas-step-text">{s.slug ? s.text : byId("atlas.trace", s.step === "clarify" && !s.tool ? "answered" : s.step, s.text)}</span>
                </li>
              ))}
            </ol>
          )}
        </div>
      )}
      {drop.nodes.length > 0 && <div className="atlas-made-list">{drop.nodes.map((n) => <NodeLink key={n.slug} node={n} />)}</div>}
      {drop.unread && (
        <div className="atlas-unread" role="status" data-unread={drop.unread.reason}>
          <Icon name="alert" size={16} />
          <span className="atlas-unread-text">{byId("atlas.unread", drop.unread.reason, t("atlas.unread.other"))}</span>
          {!local && <Button size="sm" icon="reload" disabled={busy} onClick={() => void act("read-again", t("atlas.unread.queued"))} data-action="drop-read-again">{t("atlas.unread.again")}</Button>}
        </div>
      )}
      {drop.status === "needs_clarification" && drop.clarification && <Clarify drop={drop} onDrop={replace} toast={toast} />}
      {drop.status === "failed" && (
        <div className="atlas-failed" role="alert">
          <Icon name="alert" size={16} />
          <span className="atlas-failed-text">{drop.error || t("atlas.drop.failed")}</span>
          <Button size="sm" variant="primary" icon="reload" disabled={busy} onClick={() => void act("retry", t("atlas.drop.retried"))} data-action="drop-retry">{t("common.retry")}</Button>
        </div>
      )}
      {!local && drop.status !== "processing" && drop.status !== "queued" && drop.nodes.some((n) => !n.deleted) && (
        <footer className="atlas-drop-foot">
          <Button size="sm" variant="quiet" icon="undo" disabled={busy} onClick={() => void act("undo", t("atlas.drop.undone"))} data-action="drop-undo">{t("atlas.drop.undo")}</Button>
        </footer>
      )}
    </article>
  );
}

export function DropStream({ focus, toast }: { focus: string | null; toast: (text: string) => void }) {
  const phone = useMedia("(max-width: 1023px)");
  const { data, error, loading, refresh } = useDrops();
  const [older, setOlder] = useState<Drop[]>([]);
  const [next, setNext] = useState<string | null | undefined>(undefined);
  const items = data?.items ?? [];
  const cursor = next === undefined ? data?.next ?? null : next;
  const more = async () => {
    if (!cursor) return;
    try {
      const page = await api.get<{ items: Drop[]; next: string | null }>(`/api/atlas/drops?limit=30&before=${encodeURIComponent(cursor)}`);
      setOlder((cur) => [...cur, ...page.items]);
      setNext(page.next);
    } catch (e) {
      toast(errorText(e));
    }
  };
  const listed = [...items, ...older.filter((d) => !items.some((x) => x.id === d.id))];
  // A drop named by the address (a notification, a page's "made by") may be far older than the first
  // page of the stream: it is read on its own and drawn first, or the link opened on a stream without it.
  // Read again whenever the stream is, so its card follows the drop as the list's cards do.
  const [linked, setLinked] = useState<Drop | null>(null);
  const missing = !!focus && !!data && !listed.some((d) => d.id === focus);
  useEffect(() => {
    if (!missing || !focus) return;
    let gone = false;
    api.get<Drop>(`/api/atlas/drops/${encodeURIComponent(focus)}`).then((drop) => { if (!gone) setLinked(drop); }, () => undefined);
    return () => { gone = true; };
  }, [missing, focus, data]);
  const all = missing && linked?.id === focus ? [linked, ...listed] : listed;
  const waiting = all.filter((d) => d.status === "needs_clarification").length;
  return (
    <>
      <PageHeader title={t("atlas.view.drop")} subtitle={waiting ? plural("atlas.drop.waiting", waiting) : undefined}
        actions={phone ? <IconButton icon="search" label={t("atlas.capture.find")} onClick={() => openQuickCapture()} /> : <Button size="sm" icon="search" onClick={() => openQuickCapture()} kbd={QUICK_KEY}>{t("atlas.capture.find")}</Button>} />
      <Page width="reading" className="atlas-page atlas-drops">
      <Composer toast={toast} />
      {error && !data && <EmptyState icon="alert" tone="bad" title={t("atlas.drop.loadError")} body={error} action={<Button onClick={() => void refresh()}>{t("common.retry")}</Button>} />}
      {loading && <RowSkeleton rows={5} lead="square" />}
      {data && all.length === 0 && <EmptyState icon="download" title={t("atlas.drop.empty")} body={t("atlas.drop.emptyBody")} />}
      <DropRows drops={all} focus={focus} toast={toast} />
      {cursor && <div className="atlas-more"><Button onClick={() => void more()}>{t("atlas.drop.older")}</Button></div>}
      </Page>
    </>
  );
}
