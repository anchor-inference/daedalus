// Atlas mode's landing: a composer that takes anything — typed text, pasted pictures, dragged files,
// several at once, a recorded voice note, a link — and under it the stream of drops. Each drop shows
// what was thrown in, the pipeline's trace as it runs, the pages it became, a question when the
// Archivist needs one, a failure with Retry, and Undo for everything the drop changed.
//
// It must feel instant: a drop is drawn the moment it is sent, from what the browser already holds,
// and the host's copy replaces it when the answer lands; after that its trace fills in from events
// (or a short poll while the event stream is down, see api.ts).

import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { WindowedRows } from "../virtual";
import { api } from "../api";
import { plural, t } from "../i18n";
import { Icon } from "../icons";
import { absDate, relTime, fullTime } from "../format";
import { messageBody } from "../project/goalmodel";
import { atlasPath, navigate } from "../router";
import { invalidate } from "../store";
import { go, Page, PageHeader, useMedia } from "../shell";
import { errorText } from "../ui";
import { Button, EmptyState, IconButton, RowSkeleton } from "../ui/primitives";
import { recordingName, clock } from "../voicenote";
import { byId, firstUrl, invalidateAll, postDrop, primeDrop, rawKind, useAtlasStatus, useDrops } from "./api";
import { RawList } from "./raws";
import { CompilePanel, dropSpendWords } from "./compile";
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

const HINTS = [
  { id: "thought", icon: "note" },
  { id: "link", icon: "link" },
  { id: "picture", icon: "image" },
  { id: "file", icon: "attach" },
  { id: "voice", icon: "mic" },
] as const;

/** The composer: the operator's words, files, a recording. ``hero`` adds, under it on a desktop and over it
 *  on a phone, the kinds of thing one can throw in, each of which does what it says. */
function Composer({ toast, hero = false }: { toast: (text: string) => void; hero?: boolean }) {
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
  // The same words asked of the Archivist instead of filed: the mode's two uses, side by side on one field.
  const ask = async () => {
    const words = text.trim();
    if (!words) return;
    try {
      const { session_id } = await api.post<{ session_id: string }>("/api/atlas/chat", {});
      await api.post(`/api/sessions/${session_id}/messages`, messageBody(words, {}));
      setText("");
      invalidate("/api/atlas/chat");
      navigate(atlasPath("chat"));
    } catch (e) {
      toast(errorText(e));
    }
  };
  const url = firstUrl(text);
  const hint = (id: (typeof HINTS)[number]["id"]) => {
    if (id === "voice") return void recorder.start();
    if (id === "picture" || id === "file") {
      const input = picker.current;
      if (!input) return;
      input.accept = id === "picture" ? "image/*" : "";
      input.click();
      return;
    }
    if (id === "link" && !text.trim()) setText("https://");
    field.current?.focus();
  };
  const box = (
    <div className={`atlas-composer ${over ? "over" : ""} ${hero ? "hero" : ""}`}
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
        <Button icon="chat" onClick={() => void ask()} disabled={!text.trim() || files.length > 0} data-action="drop-ask" title={t("atlas.drop.askTitle")} aria-label={t("atlas.drop.askTitle")}><span className="atlas-ask-label">{t("atlas.drop.ask")}</span></Button>
        <Button variant="primary" icon="up" onClick={() => void send()} disabled={!text.trim() && !files.length} data-action="drop-send">{t("atlas.drop.send")}</Button>
      </div>
    </div>
  );
  if (!hero) return box;
  return (
    <div className="atlas-composer-wrap">
      {box}
      <div className="atlas-drop-hints" role="group" aria-label={t("atlas.drop.hintsLabel")}>
        {HINTS.map((h) => (
          <button key={h.id} type="button" className="atlas-drop-hint" onClick={() => hint(h.id)} disabled={h.id === "voice" && !recorder.supported} data-hint={h.id}>
            <Icon name={h.icon} size={14} /><span>{t(`atlas.drop.kind.${h.id}`)}</span>
          </button>
        ))}
      </div>
    </div>
  );
}

/** What the empty stream says: what this place is, what happens to a drop, where else knowledge comes from. */
function Hero({ composer }: { composer: ReactNode }) {
  const sources = atlasPath("telegram");
  const wiki = atlasPath("pages");
  const chat = atlasPath("chat");
  return (
    <section className="atlas-hero" data-state="empty" aria-labelledby="atlas-hero-title">
      <div className="atlas-hero-head">
        <span className="atlas-hero-mark" aria-hidden><Icon name="download" size={24} /></span>
        <h1 id="atlas-hero-title" className="atlas-hero-title">{t("atlas.drop.heroTitle")}</h1>
        <p className="atlas-hero-sub">{t("atlas.drop.heroBody")}</p>
      </div>
      {composer}
      <p className="atlas-hero-next">{t("atlas.drop.heroNext")}</p>
      <p className="atlas-hero-links">
        <a href={sources} onClick={(e) => go(e, sources)} data-link="telegram"><Icon name="send" size={14} />{t("atlas.drop.fromTelegram")}</a>
        <a href={wiki} onClick={(e) => go(e, wiki)} data-link="vault"><Icon name="folder" size={14} />{t("atlas.drop.fromVault")}</a>
        <a href={chat} onClick={(e) => go(e, chat)} data-link="archivist"><Icon name="chat" size={14} />{t("atlas.drop.toArchivist")}</a>
      </p>
    </section>
  );
}

/** Beside the stream on a wide screen: who compiles and what it costs, what the mode knows, and the few
 *  questions under the budget. */
function KnowsSide({ toast }: { toast: (text: string) => void }) {
  const { data } = useAtlasStatus();
  const [filing, setFiling] = useState(false);
  async function fileAll() {
    setFiling(true);
    try {
      const done = await api.post<{ filed: number }>("/api/atlas/drops/file-all", {});
      toast(plural("atlas.drop.filedAll", done.filed));
      invalidateAll();
    } catch (e) {
      toast(errorText(e));
    } finally {
      setFiling(false);
    }
  }
  if (!data) return <aside className="atlas-drops-side" aria-busy="true" />;
  const c = data.counts;
  const chat = atlasPath("chat");
  const rows: [string, number, string][] = [["pages", c.nodes, atlasPath("pages")], ["links", c.edges, atlasPath("graph")], ["clusters", c.clusters, atlasPath("graph")], ["needs", c.needs_you, atlasPath("incoming")], ["lint", c.lint_open, atlasPath("journal")]];
  return (
    <aside className="atlas-drops-side" aria-label={t("atlas.drop.sideLabel")}>
      <a className={`atlas-side-archivist tone-${data.archivist.needs_you ? "waiting" : data.archivist.compiling ? "running" : "idle"}`} href={chat} onClick={(e) => go(e, chat)} data-link="archivist">
        <Icon name="chat" size={16} />
        <span className="atlas-side-archivist-t">
          <b>{t("atlas.view.chat")}</b>
          <span>{data.archivist.needs_you ? plural("atlas.drop.sideAsks", data.archivist.needs_you) : data.archivist.compiling ? plural("atlas.drop.sideCompiling", data.archivist.compiling) : t("atlas.drop.sideIdle")}</span>
        </span>
      </a>
      {data.archivist.needs_you > 0 && (
        <Button size="sm" icon="check" disabled={filing} onClick={() => void fileAll()} data-action="file-all">{t("atlas.drop.fileAll")}</Button>
      )}
      {data.compile && (
        <section className="atlas-side-sec" data-side="compile">
          <h2 className="atlas-side-h">{t("atlas.compile.title")}</h2>
          <CompilePanel view={data.compile} toast={toast} />
        </section>
      )}
      <section className="atlas-side-sec">
        <h2 className="atlas-side-h">{t("atlas.drop.sideKnows")}</h2>
        <dl className="atlas-knows">
          {rows.map(([id, n, href]) => (
            <a key={id} href={href} onClick={(e) => go(e, href)} className={`atlas-knows-row ${id === "needs" && n ? "attn" : ""}`} data-count={id}>
              <dt>{t(`atlas.drop.count.${id}`)}</dt><dd className="num">{n}</dd>
            </a>
          ))}
        </dl>
      </section>
      {data.recent.length > 0 && (
        <section className="atlas-side-sec">
          <h2 className="atlas-side-h">{t("atlas.drop.sideRecent")}</h2>
          <ul className="atlas-knows-recent">
            {data.recent.slice(0, 8).map((n) => {
              const href = atlasPath("pages", n.slug);
              return <li key={n.slug}><a href={href} onClick={(e) => go(e, href)} className="truncate" data-slug={n.slug}>{n.title}</a></li>;
            })}
          </ul>
        </section>
      )}
    </aside>
  );
}

const STATUS_TONE: Record<string, string> = { queued: "idle", processing: "running", done: "done", needs_clarification: "waiting", failed: "failed" };

function NodeLink({ node }: { node: DropNode }) {
  const href = atlasPath("pages", node.slug);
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
function dayOf(iso: string): string {
  return new Date(iso).toDateString();
}

/** A day's heading in the stream: "Today", "Yesterday", else the date in the reader's language. */
function dayLabel(iso: string): string {
  const day = new Date(iso);
  const today = new Date();
  const yesterday = new Date(today.getTime() - 86400000);
  if (day.toDateString() === today.toDateString()) return t("atlas.drop.today");
  if (day.toDateString() === yesterday.toDateString()) return t("atlas.drop.yesterday");
  return absDate(iso);
}

function DropRows({ drops, focus, toast }: { drops: Drop[]; focus: string | null; toast: (text: string) => void }) {
  const host = useRef<HTMLDivElement>(null);
  const keys = useMemo(() => drops.map((d) => d.id), [drops]);
  return (
    <div ref={host} className="atlas-stream">
      <WindowedRows keys={keys} host={host} rowSelector=":scope > .atlas-drop-row" estimate={200} overscan={1200} pin={focus ? keys.indexOf(focus) : -1} render={(i) => {
        const drop = drops[i];
        const day = i === 0 || dayOf(drops[i - 1].created_at) !== dayOf(drop.created_at);
        return (
          <div key={drop.id} className="atlas-drop-row">
            {day && <h3 className="atlas-day"><time dateTime={drop.created_at.slice(0, 10)}>{dayLabel(drop.created_at)}</time></h3>}
            <DropCard drop={drop} focused={focus === drop.id} toast={toast} />
          </div>
        );
      }} />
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
                  {/* The host writes each step's sentence in English; its step names it in the reader's language. */}
                  <span className="atlas-step-text">{s.slug ? s.text : byId("atlas.trace", s.step === "clarify" && !s.tool ? "answered" : s.step, s.text)}</span>
                </li>
              ))}
            </ol>
          )}
        </div>
      )}
      {drop.nodes.length > 0 && <div className="atlas-made-list">{drop.nodes.map((n) => <NodeLink key={n.slug} node={n} />)}</div>}
      {drop.revived && (
        <div className="atlas-drop-revived" role="note" data-part="drop-revived">
          <Icon name="reload" size={14} /><span>{t("atlas.drop.revived", { date: absDate(drop.revived) })}</span>
        </div>
      )}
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
      {!local && drop.status !== "processing" && drop.status !== "queued" && (drop.nodes.some((n) => !n.deleted) || drop.spend) && (
        <footer className="atlas-drop-foot">
          {drop.spend && <span className="atlas-drop-spend" data-spend-model={drop.spend.model} title={t("atlas.compile.dropSpend")}>{dropSpendWords(drop.spend)}</span>}
          {drop.nodes.some((n) => !n.deleted) && <Button size="sm" variant="quiet" icon="undo" disabled={busy} onClick={() => void act("undo", t("atlas.drop.undone"))} data-action="drop-undo">{t("atlas.drop.undo")}</Button>}
        </footer>
      )}
    </article>
  );
}

export function DropStream({ focus, toast }: { focus: string | null; toast: (text: string) => void }) {
  const phone = useMedia("(max-width: 1023px)");
  const wide = useMedia("(min-width: 1280px)");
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
  const empty = !!data && all.length === 0;
  const composer = <Composer toast={toast} hero={empty} />;
  return (
    <>
      <PageHeader title={t("atlas.view.drop")} subtitle={waiting ? plural("atlas.drop.waiting", waiting) : undefined}
        actions={phone ? <IconButton icon="search" label={t("atlas.capture.find")} onClick={() => openQuickCapture()} /> : <Button size="sm" icon="search" onClick={() => openQuickCapture()} kbd={QUICK_KEY}>{t("atlas.capture.find")}</Button>} />
      <Page width="full" className={`atlas-page atlas-drops ${empty ? "empty" : ""} ${wide && !empty ? "with-side" : ""}`}>
        {empty ? <Hero composer={composer} /> : (
          <div className="atlas-drops-grid">
            <div className="atlas-drops-main">
              {/* On a phone the composer is the last thing on the page, at the thumb and over the keyboard, as
                  in every chat of the app; on a desktop it heads the column. */}
              {!phone && composer}
              {error && !data && <EmptyState icon="alert" tone="bad" title={t("atlas.drop.loadError")} body={error} action={<Button onClick={() => void refresh()}>{t("common.retry")}</Button>} />}
              {loading && <RowSkeleton rows={5} lead="square" />}
              {all.length > 0 && <h2 className="atlas-stream-label">{t("atlas.drop.streamLabel")}</h2>}
              <DropRows drops={all} focus={focus} toast={toast} />
              {cursor && <div className="atlas-more"><Button onClick={() => void more()}>{t("atlas.drop.older")}</Button></div>}
              {phone && <div className="atlas-composer-dock">{composer}</div>}
            </div>
            {wide && <KnowsSide toast={toast} />}
          </div>
        )}
      </Page>
    </>
  );
}
