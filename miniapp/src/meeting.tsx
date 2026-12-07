// A long recording in the composer, and the meeting notes made from it.
//
// Dictation that runs past a minute, a recording the operator marked as a meeting while it was under
// way, and an audio file attached all go the same way: the browser turns the audio into a 16 kHz WAV
// (the host has no decoder for the WebM a browser records, which is what every meeting used to fail
// on), sends it, and follows the host's job as it hears the recording a piece at a time. A recording
// from the microphone puts its words in the field when they are in, as any voice note does. When notes
// are wanted, the host's model then writes one Markdown note, which opens in a window to be read over,
// edited and saved into the chat's Notes with one press.
//
// Nothing is lost to a reload. The audio stays in this browser (IndexedDB) until its words have
// arrived, and the job's id is kept beside it, so a page opened again follows the job where it got to,
// puts the words in the field if they never got there, and opens the note if it was written meanwhile.

import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";
import { errorText } from "./ui";
import { Icon } from "./icons";
import { t } from "./i18n";
import { renderMarkdown } from "./md";
import { RawHtml } from "./rawhtml";
import { Segmented } from "./ui/primitives";
import { Sheet } from "./ui/primitives/sheet";
import { blobToWav } from "./wav";
import { forgetNote, keepNote, keptNote, recordingName } from "./voicenote";

export type MeetingStatus = "queued" | "transcribing" | "tidying" | "heard" | "writing" | "done" | "failed";
export type MeetingJob = {
  id: string; session_id: string; name: string; notes_wanted: boolean; status: MeetingStatus;
  done: number; total: number; seconds: number;
  transcript: string; tidied: string; tidied_by: string; tidy_error: string;
  /** The words marked as a voice note's are, for the field; `raw_text` is set only when they were tidied. */
  text: string; raw_text: string;
  notes: { title?: string; actions?: unknown[] }; markdown: string; note_id: string;
  kept: string; error: string; calendar_event: string; created: string;
};

const UNDER_WAY: MeetingStatus[] = ["queued", "transcribing", "tidying", "writing"];
/** Before these are over the words are not final: tidying replaces the recogniser's with its own. */
const HEARING: MeetingStatus[] = ["queued", "transcribing", "tidying"];

/** How long a recording runs before the bar offers to make it a meeting, and before it is a long recording
 *  that goes to the host as a job with its progress shown rather than in one request. */
export const MEETING_AFTER_SECONDS = 60;

/** What the browser remembers of a session's long recording, beside the audio it keeps until the words are in. */
type Track = {
  id: string;
  name: string;
  /** The words go into the field (a recording from the microphone); an attached file's do not. */
  land: boolean;
  landed: boolean;
  /** ↑ ended the recording: the words go out as soon as they are in. */
  send: boolean;
  notes: boolean;
};

type View =
  | { phase: "preparing" }
  | { phase: "uploading"; fraction: number }
  | { phase: "job"; job: MeetingJob }
  | { phase: "failed"; error: string; retry: boolean };

const AUDIO_NAME = /\.(mp3|m4a|wav|ogg|oga|opus|webm|flac|aac|amr|wma)$/i;

/** An attachment the composer offers to make meeting notes from. */
export function isAudio(file: File): boolean {
  return file.type.startsWith("audio/") || (!file.type && AUDIO_NAME.test(file.name));
}

/** The name the recording is kept under in this browser, apart from a short voice note's. */
const audioKey = (sessionId: string) => `${sessionId}#meeting`;
const trackKey = (sessionId: string) => `daedalus.meeting.${sessionId}`;

function readTrack(sessionId: string): Track | null {
  try {
    const raw = localStorage.getItem(trackKey(sessionId));
    return raw ? (JSON.parse(raw) as Track) : null;
  } catch {
    return null;
  }
}

function writeTrack(sessionId: string, track: Track | null): void {
  try {
    if (track) localStorage.setItem(trackKey(sessionId), JSON.stringify(track));
    else localStorage.removeItem(trackKey(sessionId));
  } catch {
    // A private window without storage follows the job for as long as the page is open.
  }
}

/** Today in the reader's own calendar, as the date field writes it. */
function today(): string {
  const now = new Date();
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
}

type Options = {
  sessionId: string;
  toast: (text: string) => void;
  /** The words for the field: the marked text, whether they go out at once, and the raw text when they were tidied. */
  onWords: (text: string, send: boolean, raw: string, by: string) => void;
};

export function useMeeting({ sessionId, toast, onWords }: Options) {
  const [view, setView] = useState<View | null>(null);
  const [track, setTrackState] = useState<Track | null>(null);
  const [open, setOpen] = useState(false);
  const session = useRef(sessionId);
  session.current = sessionId;
  const live = useRef({ onWords, toast });
  live.current = { onWords, toast };

  const setTrack = useCallback((owner: string, next: Track | null) => {
    writeTrack(owner, next);
    if (session.current === owner) setTrackState(next);
  }, []);

  /** What a job's new state means for the field, the offer and the window. */
  const follow = useCallback((owner: string, job: MeetingJob) => {
    const kept = readTrack(owner);
    if (!kept || kept.id !== job.id) return;
    let next = kept;
    const heard = !!job.text && !HEARING.includes(job.status);
    if (heard && kept.land && !kept.landed) {
      next = { ...next, landed: true };
      if (session.current === owner) live.current.onWords(job.text, kept.send, job.raw_text, job.tidied_by);
    }
    // The words are on the host's disk and, from the microphone, in the field: the audio kept here goes.
    if (heard) void forgetNote(audioKey(owner));
    if (job.status === "failed" && !job.transcript) {
      if (session.current === owner) setView({ phase: "failed", error: job.error, retry: true });
      setTrack(owner, next);
      return;
    }
    if (job.status === "done" && next.notes && session.current === owner) setOpen(true);
    setTrack(owner, next);
    if (session.current === owner) setView({ phase: "job", job });
  }, [setTrack]);

  const send = useCallback(async (owner: string, blob: Blob, base: Omit<Track, "id" | "landed">, keep: boolean) => {
    if (session.current === owner) setView({ phase: "preparing" });
    const wav = await blobToWav(blob);
    const form = new FormData();
    // The name the host files it under; a WAV only when the browser could make one, else the audio as it came.
    form.append("audio", wav, wav.type === "audio/wav" ? base.name.replace(/\.[a-z0-9]+$/i, "") + ".wav" : base.name);
    form.append("keep", keep ? "true" : "false");
    form.append("notes", base.notes ? "true" : "false");
    try {
      const job = await api.upload<MeetingJob>(`/api/sessions/${owner}/meeting`, form, (fraction) => {
        if (session.current === owner) setView({ phase: "uploading", fraction });
      });
      const next: Track = { ...base, id: job.id, landed: false };
      writeTrack(owner, next);
      if (session.current === owner) setTrackState(next);
      follow(owner, job);
    } catch (e) {
      if (session.current === owner) setView({ phase: "failed", error: errorText(e), retry: true });
    }
  }, [follow]);

  /** A long recording from the microphone: kept here first, then sent. */
  const record = useCallback(async (blob: Blob, notes: boolean, sendWords: boolean) => {
    const owner = session.current;
    const name = recordingName(blob.type, new Date());
    await keepNote(audioKey(owner), { blob, error: "", kept: "", at: Date.now() });
    setTrack(owner, { id: "", name, land: true, landed: false, send: sendWords, notes });
    setOpen(false);
    await send(owner, blob, { name, land: true, send: sendWords, notes }, false);
  }, [send, setTrack]);

  /** An audio file attached to the composer, made into notes; its words do not go into the field. */
  const file = useCallback(async (audio: File, keep: boolean) => {
    const owner = session.current;
    await keepNote(audioKey(owner), { blob: audio, error: "", kept: "", at: Date.now() });
    setTrack(owner, { id: "", name: audio.name, land: false, landed: false, send: false, notes: true });
    setOpen(false);
    await send(owner, audio, { name: audio.name, land: false, send: false, notes: true }, keep);
  }, [send, setTrack]);

  const retry = useCallback(async () => {
    const owner = session.current;
    const kept = readTrack(owner);
    const audio = await keptNote(audioKey(owner));
    if (!kept || !audio) return;
    await send(owner, audio.blob, { name: kept.name, land: kept.land, send: false, notes: kept.notes }, false);
  }, [send]);

  /** A session opened, or opened again: its recording where it got to. */
  useEffect(() => {
    let alive = true;
    setView(null);
    setOpen(false);
    const kept = readTrack(sessionId);
    setTrackState(kept);
    if (!kept) return;
    if (!kept.id) {
      // The page went before the recording reached the host. The audio is here; it goes again on a press.
      void keptNote(audioKey(sessionId)).then((audio) => {
        if (!alive) return;
        if (audio) setView({ phase: "failed", error: t("meeting.restored"), retry: true });
        else writeTrack(sessionId, null);
      });
      return;
    }
    void api.get<MeetingJob>(`/api/sessions/${sessionId}/meeting/${kept.id}`).then((job) => {
      if (alive) follow(sessionId, job);
    }).catch(() => {
      // Cancelled elsewhere, or a week old: what is left of it here goes too.
      if (!alive) return;
      writeTrack(sessionId, null);
      setTrackState(null);
      void keptNote(audioKey(sessionId)).then((audio) => {
        if (alive && audio) setView({ phase: "failed", error: t("meeting.restored"), retry: true });
      });
    });
    return () => { alive = false; };
  }, [sessionId, follow]);

  const jobId = view?.phase === "job" && UNDER_WAY.includes(view.job.status) ? view.job.id : "";
  useEffect(() => {
    if (!jobId) return;
    const owner = session.current;
    let alive = true;
    const timer = window.setInterval(async () => {
      try {
        const job = await api.get<MeetingJob>(`/api/sessions/${owner}/meeting/${jobId}`);
        if (alive) follow(owner, job);
      } catch (e) {
        // A dropped connection or a host restarting is waited out; only a job the host no longer has ends it.
        if (alive && session.current === owner && (e as { status?: number }).status === 404) setView({ phase: "failed", error: errorText(e), retry: true });
      }
    }, 1500);
    return () => { alive = false; window.clearInterval(timer); };
  }, [jobId, follow]);

  const forget = useCallback(() => {
    const owner = session.current;
    void forgetNote(audioKey(owner));
    setTrack(owner, null);
    setView(null);
    setOpen(false);
  }, [setTrack]);

  /** Stop the job and let the recording go, here and on the host. */
  const cancel = useCallback(() => {
    const owner = session.current;
    const id = readTrack(owner)?.id;
    if (id) void api.delete(`/api/sessions/${owner}/meeting/${id}`).catch(() => undefined);
    forget();
  }, [forget]);

  const askNotes = useCallback(async () => {
    const owner = session.current;
    const kept = readTrack(owner);
    if (!kept?.id) return;
    try {
      const job = await api.post<MeetingJob>(`/api/sessions/${owner}/meeting/${kept.id}/notes`);
      setTrack(owner, { ...kept, notes: true });
      if (session.current === owner) setView({ phase: "job", job });
    } catch (e) {
      live.current.toast(errorText(e));
    }
  }, [setTrack]);

  const save = useCallback(async (title: string, body: string) => {
    const owner = session.current;
    const kept = readTrack(owner);
    if (!kept?.id) return;
    try {
      // Saved, the window and the card go and the chat's Notes count one more: the success shows there.
      await api.post(`/api/sessions/${owner}/meeting/${kept.id}/note`, { title, body });
      forget();
    } catch (e) {
      live.current.toast(errorText(e));
    }
  }, [forget]);

  const toCalendar = useCallback(async (day: string) => {
    const owner = session.current;
    if (view?.phase !== "job") return;
    try {
      await api.post(`/api/sessions/${owner}/meeting/${view.job.id}/calendar`, { day });
      setView({ phase: "job", job: { ...view.job, calendar_event: "added" } });
    } catch (e) {
      live.current.toast(errorText(e));
    }
  }, [view]);

  return { view, track, open, record, file, retry, cancel, askNotes, save, toCalendar, forget, reopen: () => setOpen(true), close: () => setOpen(false) };
}

export type Meeting = ReturnType<typeof useMeeting>;

/** Above the field while an audio file is attached: the offer, and whether to keep the recording. */
export function MeetingOffer({ file, onStart }: { file: File; onStart: (keep: boolean) => void }) {
  const [keep, setKeep] = useState(false);
  return (
    <div className="meeting-card meeting-offer" role="group" aria-label={t("meeting.offer")}>
      <Icon name="mic" size={16} />
      <span className="meeting-text">
        <span className="meeting-title">{t("meeting.offer")}</span>
        <span className="sub truncate">{t("meeting.offer.sub", { name:file.name })}</span>
      </span>
      <label className="meeting-keep sub"><input type="checkbox" checked={keep} onChange={(e) => setKeep(e.target.checked)} />{t("meeting.keep")}</label>
      <button type="button" className="btn small primary" onClick={() => onStart(keep)}>{t("meeting.start")}</button>
    </div>
  );
}

/** The line under the card's title: how far the recording has got. */
function progressLine(view: View): { line: string; fraction: number } {
  if (view.phase === "preparing") return { line: t("meeting.progress.prepare"), fraction: 0 };
  if (view.phase === "uploading") return { line: t("meeting.progress.upload", { percent:Math.floor(view.fraction * 100) }), fraction: view.fraction };
  if (view.phase !== "job") return { line: "", fraction: 0 };
  const job = view.job;
  if (job.status === "writing") return { line: t("meeting.progress.notes"), fraction: 1 };
  if (job.status === "tidying") return { line: t("meeting.progress.tidy", { done:job.done, total:job.total }), fraction: job.total ? job.done / job.total : 0 };
  if (job.status === "transcribing" && job.total) return { line: t("meeting.progress.transcribe", { done:job.done, total:job.total }), fraction: job.done / job.total };
  return { line: t("meeting.progress.start"), fraction: 0 };
}

/** Above the field: the recording's progress, its failure, or the offer of notes once its words are in. */
export function MeetingCard({ meeting }: { meeting: Meeting }) {
  const { view, track } = meeting;
  if (!view) return null;
  const close = (label: string, act: () => void) => (
    <button type="button" className="iconbtn flat small" onClick={act} aria-label={label} title={label}><Icon name="close" size={15} /></button>
  );
  if (view.phase === "failed") {
    return (
      <div className="meeting-card meeting-failed" role="alert">
        <Icon name="alert" size={16} />
        <span className="meeting-text"><span className="meeting-title">{t("meeting.failed")}</span><span className="sub">{view.error}</span></span>
        {view.retry && <button type="button" className="btn small primary" data-action="retry" onClick={() => void meeting.retry()}>{t("voicenote.retry")}</button>}
        {close(t("meeting.discard"), meeting.cancel)}
      </div>
    );
  }
  if (view.phase !== "job" || UNDER_WAY.includes(view.job.status)) {
    const { line, fraction } = progressLine(view);
    const writing = view.phase === "job" && view.job.status === "writing";
    return (
      <div className="meeting-card meeting-progress" role="status" data-phase={view.phase === "job" ? view.job.status : view.phase}>
        <span className="voicebar-spinner" aria-hidden />
        <span className="meeting-text">
          <span className="meeting-title">{t(writing || track?.notes ? "meeting.offer" : "meeting.long")}</span>
          <span className="sub">{line}</span>
          <span className="meeting-bar" style={{ ["--v" as string]: Math.round(fraction * 100) }}><i /></span>
        </span>
        {close(t("meeting.cancel"), meeting.cancel)}
      </div>
    );
  }
  const job = view.job;
  if (job.status === "done") {
    return (
      <div className="meeting-card meeting-ready" role="status">
        <Icon name="note" size={16} />
        <span className="meeting-text"><span className="meeting-title truncate">{job.notes.title || t("meeting.offer")}</span><span className="sub">{t("meeting.ready")}</span></span>
        <button type="button" className="btn small primary" data-action="open" onClick={meeting.reopen}>{t("meeting.open")}</button>
        {close(t("meeting.dismiss"), meeting.forget)}
      </div>
    );
  }
  // The words are in. A recording from the microphone that ran long is offered as notes; one whose notes
  // failed says why and offers them again. A short story told in a minute and a half gets the same offer:
  // the operator decides whether it was a meeting.
  return (
    <div className="meeting-card meeting-offer-notes" role="group" aria-label={t("meeting.offer")}>
      <Icon name="note" size={16} />
      <span className="meeting-text">
        <span className="meeting-title">{t("meeting.offer")}</span>
        <span className="sub">{job.error ? job.error : t("meeting.offer.after", { minutes:Math.max(1, Math.round(job.seconds / 60)) })}</span>
      </span>
      <button type="button" className="btn small primary" data-action="notes" onClick={() => void meeting.askNotes()}>{t(job.error ? "meeting.again" : "meeting.start")}</button>
      {close(t("meeting.dismiss"), meeting.forget)}
    </div>
  );
}

/** The note in a window: read it over, edit it, save it into the chat's Notes. */
export function MeetingNotesSheet({ meeting }: { meeting: Meeting }) {
  const job = meeting.view?.phase === "job" ? meeting.view.job : null;
  const [title, setTitle] = useState("");
  const [body, setBody] = useState("");
  const [mode, setMode] = useState<"read" | "edit">("read");
  const [day, setDay] = useState(today);
  const [saving, setSaving] = useState(false);
  const shown = meeting.open && job?.status === "done";
  // Filled once per note: the operator's edits are not overwritten by a poll that brings the same note again.
  const filled = useRef("");
  useEffect(() => {
    if (!shown || !job || filled.current === job.id + job.markdown.length) return;
    filled.current = job.id + job.markdown.length;
    setTitle(job.notes.title || "");
    // The note's own first line is its title; the editor holds the rest, and the title field the name.
    setBody(job.markdown.replace(/^# .*\n+/, ""));
    setMode("read");
  }, [shown, job]);
  if (!shown || !job) return null;
  const hasActions = (job.notes.actions ?? []).length > 0;
  const full = `# ${title.trim() || t("meeting.offer")}\n\n${body}`;
  const footer = (
    <div className="meeting-sheet-foot">
      {hasActions && (job.calendar_event
        ? <span className="sub meeting-added"><Icon name="check" size={14} />{t("meeting.calendar.done")}</span>
        : <span className="meeting-calendar">
            <input type="date" className="field small" value={day} onChange={(e) => setDay(e.target.value)} aria-label={t("meeting.calendar.day")} />
            <button type="button" className="btn small" data-action="calendar" onClick={() => void meeting.toCalendar(day)}>{t("meeting.calendar.add")}</button>
          </span>)}
      <span className="grow" />
      <button type="button" className="btn small" onClick={() => void navigator.clipboard?.writeText(full).then(() => undefined, () => undefined)}>{t("meeting.copy")}</button>
      <button type="button" className="btn small primary" data-action="save" disabled={saving} onClick={async () => { setSaving(true); await meeting.save(title.trim(), full); setSaving(false); }}>
        {t("meeting.save")}
      </button>
    </div>
  );
  return (
    <Sheet title={t("meeting.sheet")} onClose={meeting.close} size="lg" className="meeting-sheet" footer={footer}
      head={<Segmented label={t("meeting.sheet.mode")} value={mode} onChange={setMode} options={[{ id: "read", label: t("notes.mode.read") }, { id: "edit", label: t("notes.mode.write") }]} />}>
      <input className="field meeting-sheet-title" value={title} onChange={(e) => setTitle(e.target.value)} aria-label={t("meeting.sheet.title")} placeholder={t("meeting.offer")} />
      {mode === "edit"
        ? <textarea className="field meeting-sheet-body" value={body} onChange={(e) => setBody(e.target.value)} aria-label={t("meeting.sheet.body")} spellCheck />
        : <RawHtml className="md meeting-sheet-preview" html={renderMarkdown(body)} />}
      {job.tidy_error && <div className="sub meeting-sheet-note">{t("meeting.tidy.failed", { reason:job.tidy_error })}</div>}
    </Sheet>
  );
}
