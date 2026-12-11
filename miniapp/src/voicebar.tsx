// The composer's voice note: the microphone, the bar that replaces the field while it records, and
// the strip that stands above the field when a recording could not be transcribed.
//
// While recording, the pill is one bar: ✕ throws the recording away, the waveform scrolls in from the
// right, ■ stops and puts the words in the field to be read over, and ↑ stops and sends at once. The
// words always land after whatever was already typed. See voicenote.ts for the machine and the rule.
//
// A recording that ran past a minute in a session is a long one: it goes to the meeting hook
// (meeting.tsx), which sends it as a job and shows its progress, and its words land the same way when
// they are in. From that minute on the bar offers Meeting notes; pressed, the recording's note is
// written as soon as its words are in.

import { useCallback, useEffect, useReducer, useRef, useState } from "react";
import { api, AsrStatus } from "./api";
import { Icon } from "./icons";
import { t } from "./i18n";
import { errorText, haptic } from "./ui";
import { blobToWav } from "./wav";
import { IDLE, NoteState, clock, forgetNote, keepNote, keptNote, noteStep, readRefusal, recordingName } from "./voicenote";
import { MEETING_AFTER_SECONDS } from "./meeting";

/** How many level samples the bar remembers: more than the widest bar can draw. */
const LEVELS = 400;
/** How often the microphone's level is read, in milliseconds: one bar each time. */
const LEVEL_MS = 70;

export type VoiceNote = {
  state: NoteState;
  supported: boolean;
  startedAt: number;
  levels: React.MutableRefObject<number[]>;
  start: () => void;
  stop: (send: boolean) => void;
  cancel: () => void;
  retry: () => void;
  attach: () => void;
  /** Whether the recording can become a file of the message; where nothing takes files the strip offers
   *  only retry and discard, and the recording stays kept until one of them settles it. */
  canAttach: boolean;
  discard: () => void;
  /** Whether the recording's meeting notes are written when it stops; offered only where a session keeps them. */
  meeting: boolean;
  canMeet: boolean;
  /** Ask for the recording's meeting notes, or take the request back. */
  toMeeting: () => void;
};

let micRefused: (() => void) | null = null;

/** What to do when the browser refuses the microphone, in place of saying so: Chrome's side panel can
 *  never show the permission question, and the panel has the extension ask for it in a tab instead. */
export function onMicRefused(handler: (() => void) | null): void {
  micRefused = handler;
}

/** Where a note is heard: its session's, or the host's own for the start page, which has none yet. */
export function transcribeUrl(sessionId: string): string {
  return sessionId ? `/api/sessions/${sessionId}/transcribe` : "/api/transcribe";
}

type Options = {
  /** The session the note is for; empty on the start page, where the message makes the session.
   *  It also names the note kept in this browser, so the start page keeps its own. */
  sessionId: string;
  /** The name the note waiting in this browser is kept under, when it is not the session's: a question
   *  card's field records beside the session's composer, and a failed note of one must not turn up in
   *  the other, nor be forgotten when the other's words come in. */
  keep?: string;
  asr: AsrStatus | null | undefined;
  /** The words, marked as a transcript, whether they go out at once, and the recogniser's own words with
   *  the model that tidied them when they were tidied. */
  onWords: (text: string, send: boolean, raw: string, by: string) => void;
  /** The recording as a file in the pill, for when the operator gives up on the words; absent where
   *  nothing takes a file, as an answer to a question whose asker cannot be handed one. */
  onAttach?: (file: File) => void;
  /** A long recording, or one marked for notes, with whether its notes are wanted and its words go out at
   *  once; absent on the start page, where there is no session to keep a job or a note in. */
  onLong?: (blob: Blob, notes: boolean, send: boolean) => void;
  toast: (text: string) => void;
};

export function useVoiceNote({ sessionId, keep = sessionId, asr, onWords, onAttach, onLong, toast }: Options): VoiceNote {
  const [state, dispatch] = useReducer(noteStep, IDLE);
  const [meeting, setMeeting] = useState(false);
  const meetingMode = useRef(false);
  const [startedAt, setStartedAt] = useState(0);
  const began = useRef(0);
  const recorder = useRef<MediaRecorder | null>(null);
  const audio = useRef<Blob | null>(null);
  // What the recorder's last bytes are for when it stops: words, or only keeping (the operator left the
  // session mid-sentence, and that is not a request to throw away what he said), or nothing (✕).
  const ending = useRef<"transcribe" | "keep" | "discard">("transcribe");
  const abort = useRef<AbortController | null>(null);
  const levels = useRef<number[]>([]);
  // Whether ↑ rather than ■ ended the recording; read when the recorder has delivered its last bytes.
  const sendOnStop = useRef(false);
  const meter = useRef<{ ctx: AudioContext; timer: number } | null>(null);
  const live = useRef({ sessionId, keep, onWords, onAttach, onLong, toast, autosend: !!asr?.autosend, maxSeconds: asr?.max_seconds ?? 0 });
  live.current = { sessionId, keep, onWords, onAttach, onLong, toast, autosend: !!asr?.autosend, maxSeconds: asr?.max_seconds ?? 0 };
  const supported = typeof MediaRecorder !== "undefined" && !!navigator.mediaDevices?.getUserMedia;

  const stopMeter = useCallback(() => {
    if (!meter.current) return;
    window.clearInterval(meter.current.timer);
    void meter.current.ctx.close().catch(() => undefined);
    meter.current = null;
  }, []);

  const release = useCallback((then: "keep" | "discard") => {
    const r = recorder.current;
    recorder.current = null;
    stopMeter();
    if (r) {
      ending.current = then;
      if (r.state !== "inactive") r.stop();
      r.stream.getTracks().forEach((track) => track.stop());
    }
    abort.current?.abort();
    abort.current = null;
  }, [stopMeter]);

  // A recording belongs to its session: another session starts clean, and finds its own waiting one.
  useEffect(() => {
    let alive = true;
    audio.current = null;
    void keptNote(keep).then((note) => {
      if (!alive || !note) return;
      audio.current = note.blob;
      dispatch({ type: "restored", error: note.error || t("voicenote.restored"), kept: note.kept });
    });
    return () => {
      alive = false;
      release("keep");
      dispatch({ type: "cancel" });
      dispatch({ type: "settled" });
    };
  }, [sessionId, keep, release]);

  const transcribe = useCallback(async (blob: Blob, kept: string, send: boolean, session: string, key: string) => {
    const controller = new AbortController();
    abort.current = controller;
    const post = async (name: string) => {
      const form = new FormData();
      if (name) form.append("recording", name);
      else form.append("audio", await blobToWav(blob), "recording.wav");
      return fetch(transcribeUrl(session), { method: "POST", headers: api.authHeaders(), body: form, signal: controller.signal });
    };
    try {
      let res = await post(kept);
      // The host lets a kept recording go after a week; this page still has the audio itself.
      if (res.status === 404 && kept) res = await post("");
      if (!res.ok) {
        const refusal = readRefusal(res.status, await res.json().catch(() => null));
        await keepNote(key, { blob, error: refusal.error, kept: refusal.kept, at: Date.now() });
        dispatch({ type: "failed", error: refusal.error, kept: refusal.kept });
        haptic("error");
        return;
      }
      const body = (await res.json()) as { text: string; raw_text?: string; tidied_by?: string };
      await forgetNote(key);
      audio.current = null;
      dispatch({ type: "heard" });
      live.current.onWords(body.text, send || live.current.autosend, body.raw_text ?? "", body.tidied_by ?? "");
      haptic("success");
    } catch (e) {
      if (controller.signal.aborted) return;
      const error = errorText(e);
      await keepNote(key, { blob, error, kept, at: Date.now() });
      dispatch({ type: "failed", error });
    } finally {
      if (abort.current === controller) abort.current = null;
    }
  }, []);

  const start = useCallback(async () => {
    if (state.phase !== "idle" || recorder.current) return;
    let stream: MediaStream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch {
      if (micRefused) micRefused();
      else live.current.toast(t("voicenote.denied"));
      return;
    }
    const type = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg;codecs=opus"].find((x) => MediaRecorder.isTypeSupported?.(x));
    const r = new MediaRecorder(stream, type ? { mimeType: type } : undefined);
    const parts: Blob[] = [];
    // The session the recording belongs to, fixed now: by the time it stops the page may show another.
    const owner = live.current.sessionId;
    const ownKey = live.current.keep;
    ending.current = "transcribe";
    r.ondataavailable = (e) => { if (e.data.size) parts.push(e.data); };
    r.onstop = () => {
      stream.getTracks().forEach((track) => track.stop());
      stopMeter();
      if (ending.current === "discard" || !parts.length) return;
      const blob = new Blob(parts, { type: r.mimeType || type || "audio/webm" });
      // Kept before anything is sent: whatever happens to the request, the recording outlives it.
      void keepNote(ownKey, { blob, error: "", kept: "", at: Date.now() });
      if (ending.current === "keep") return;
      const long = (Date.now() - began.current) / 1000 >= MEETING_AFTER_SECONDS;
      if (live.current.onLong && (long || meetingMode.current)) {
        // A long recording is the meeting hook's from here: it keeps its own copy of the audio until the
        // words are in, sends it as a job and shows how far along it is, so the copy kept for dictation goes.
        const notes = meetingMode.current;
        meetingMode.current = false;
        setMeeting(false);
        void forgetNote(ownKey);
        dispatch({ type: "cancel" });
        live.current.onLong(blob, notes, sendOnStop.current || live.current.autosend);
        return;
      }
      audio.current = blob;
      void transcribe(blob, "", sendOnStop.current, owner, ownKey);
    };
    levels.current = [];
    try {
      const Ctx = window.AudioContext ?? window.webkitAudioContext;
      const ctx = new Ctx();
      const analyser = ctx.createAnalyser();
      analyser.fftSize = 1024;
      ctx.createMediaStreamSource(stream).connect(analyser);
      const frame = new Float32Array(analyser.fftSize);
      const timer = window.setInterval(() => {
        analyser.getFloatTimeDomainData(frame);
        let sum = 0;
        for (let i = 0; i < frame.length; i++) sum += frame[i] * frame[i];
        const next = levels.current.length >= LEVELS ? levels.current.slice(1) : levels.current;
        next.push(Math.sqrt(sum / frame.length));
        levels.current = next;
      }, LEVEL_MS);
      meter.current = { ctx, timer };
    } catch {
      // No meter is a flat line, not a broken recording.
    }
    recorder.current = r;
    r.start(250);
    began.current = Date.now();
    sendOnStop.current = false;
    setStartedAt(began.current);
    dispatch({ type: "start" });
    haptic("light");
  }, [state.phase, stopMeter, transcribe]);

  const stop = useCallback((send: boolean) => {
    const r = recorder.current;
    if (!r) return;
    recorder.current = null;
    sendOnStop.current = send;
    dispatch({ type: "stop", send: send || live.current.autosend });
    if (r.state !== "inactive") r.stop();
  }, []);

  // The configured ceiling stops the recording and transcribes it; it used to throw it away. In a
  // session there is no such ceiling here: past a minute a recording is a long one, heard in pieces,
  // and the host refuses one longer than its meeting limit with the reason. The start page keeps it.
  const ceiling = !onLong;
  useEffect(() => {
    if (state.phase !== "recording" || !live.current.maxSeconds || !ceiling) return;
    const timer = window.setTimeout(() => stop(false), Math.max(0, startedAt + live.current.maxSeconds * 1000 - Date.now()));
    return () => window.clearTimeout(timer);
  }, [state.phase, startedAt, stop, ceiling]);

  const cancel = useCallback(() => {
    meetingMode.current = false;
    setMeeting(false);
    release("discard");
    audio.current = null;
    void forgetNote(live.current.keep);
    dispatch({ type: "cancel" });
  }, [release]);

  const retry = useCallback(() => {
    const blob = audio.current;
    if (!blob) return;
    dispatch({ type: "retry", send: false });
    void transcribe(blob, state.kept, false, live.current.sessionId, live.current.keep);
  }, [state.kept, transcribe]);

  const letGo = useCallback((kept: string) => {
    audio.current = null;
    void forgetNote(live.current.keep);
    if (kept) void api.delete(`${transcribeUrl(live.current.sessionId)}/${encodeURIComponent(kept)}`).catch(() => undefined);
    dispatch({ type: "settled" });
  }, []);

  const attach = useCallback(() => {
    const blob = audio.current;
    if (!blob || !live.current.onAttach) return;
    live.current.onAttach(new File([blob], recordingName(blob.type, new Date()), { type: blob.type || "audio/webm" }));
    letGo(state.kept);
  }, [letGo, state.kept]);

  const discard = useCallback(() => letGo(state.kept), [letGo, state.kept]);

  const toMeeting = useCallback(() => {
    if (!live.current.onLong) return;
    meetingMode.current = !meetingMode.current;
    setMeeting(meetingMode.current);
  }, []);

  return { state, supported, startedAt, levels, start: () => void start(), stop, cancel, retry, attach, canAttach: !!onAttach, discard, meeting, canMeet: !!onLong, toMeeting };
}

/** The microphone in the composer's row. It is there whether or not something is typed. */
export function MicButton({ note }: { note: VoiceNote }) {
  const busy = note.state.phase === "transcribing";
  return (
    <button type="button" className="iconbtn flat mic" onClick={note.start} disabled={!note.supported || note.state.phase !== "idle"} title={t(!note.supported ? "session.mic.none" : busy ? "session.mic.busy" : "session.mic.title")} aria-label={t("session.mic")}>
      <Icon name="mic" />
    </button>
  );
}

/** The pill while a note records or is being transcribed: ✕, the waveform and the time, ■ and ↑. */
export function VoiceBar({ note }: { note: VoiceNote }) {
  const recording = note.state.phase === "recording";
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!recording) return;
    const timer = window.setInterval(() => setNow(Date.now()), 250);
    return () => window.clearInterval(timer);
  }, [recording]);
  const seconds = recording ? (now - note.startedAt) / 1000 : 0;
  return (
    <div className="voicebar" role="group" aria-label={t(recording ? "voicenote.recording" : "voicenote.transcribing")} data-phase={note.state.phase}>
      <button type="button" className="iconbtn flat voicebar-cancel" onClick={note.cancel} aria-label={t("voicenote.cancel")} title={t("voicenote.cancel")}>
        <Icon name="close" />
      </button>
      {recording ? <Waveform levels={note.levels} /> : (
        <div className="voicebar-busy" role="status"><span className="voicebar-spinner" aria-hidden />{t("voicenote.transcribing")}</div>
      )}
      {recording && <span className="voicebar-time" aria-label={t("voicenote.elapsed", { time: clock(seconds) })}>{clock(seconds)}</span>}
      {recording && note.canMeet && (note.meeting || seconds >= MEETING_AFTER_SECONDS) && (
        <button type="button" className={`btn small voicebar-meeting ${note.meeting ? "on" : ""}`} aria-pressed={note.meeting} onClick={note.toMeeting} title={t(note.meeting ? "meeting.turn.off" : "meeting.turn.hint")}>
          {note.meeting && <Icon name="check" size={13} />}{t("meeting.turn")}
        </button>
      )}
      <button type="button" className="roundbtn voicebar-stop" onClick={() => note.stop(false)} disabled={!recording} aria-label={t("voicenote.stop")} title={t("voicenote.stop")}>
        <Icon name="stop" size={16} />
      </button>
      <button type="button" className="roundbtn primary voicebar-send" onClick={() => note.stop(true)} disabled={!recording} aria-label={t("voicenote.send")} title={t("voicenote.send")}>
        <Icon name="up" />
      </button>
    </div>
  );
}

/** Above the field when the words did not come: why, and the three ways on. The recording is kept meanwhile. */
export function VoiceNoteFailed({ note }: { note: VoiceNote }) {
  if (note.state.phase !== "failed") return null;
  return (
    <div className="voicenote-failed" role="alert">
      <Icon name="alert" size={16} />
      <span className="voicenote-failed-text">
        <span className="voicenote-failed-title">{t("voicenote.failed")}</span>
        {note.state.error && <span className="sub voicenote-failed-reason">{note.state.error}</span>}
      </span>
      <span className="voicenote-failed-actions">
        <button type="button" className="btn small primary" onClick={note.retry}>{t("voicenote.retry")}</button>
        {note.canAttach && <button type="button" className="btn small" onClick={note.attach}>{t("voicenote.attach")}</button>}
        <button type="button" className="iconbtn flat small" onClick={note.discard} aria-label={t("voicenote.discard")} title={t("voicenote.discard")}>
          <Icon name="trash" size={15} />
        </button>
      </span>
    </div>
  );
}

/** The microphone's level over the last seconds, newest at the right, quiet as a dotted baseline. */
function Waveform({ levels }: { levels: React.MutableRefObject<number[]> }) {
  const canvas = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const el = canvas.current;
    if (!el) return;
    const still = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
    const ink = getComputedStyle(el).color;
    let frame = 0;
    const draw = () => {
      const ratio = window.devicePixelRatio || 1;
      const width = el.clientWidth;
      const height = el.clientHeight;
      if (el.width !== Math.round(width * ratio) || el.height !== Math.round(height * ratio)) {
        el.width = Math.round(width * ratio);
        el.height = Math.round(height * ratio);
      }
      const g = el.getContext("2d");
      if (!g) return;
      g.setTransform(ratio, 0, 0, ratio, 0, 0);
      g.clearRect(0, 0, width, height);
      g.fillStyle = ink;
      const step = 4;
      const mid = height / 2;
      const values = levels.current;
      const count = Math.floor(width / step);
      for (let i = 0; i < count; i++) {
        // With reduced motion nothing scrolls: the line stays a quiet baseline and the clock moves.
        const level = still ? 0 : values[values.length - count + i] ?? -1;
        const x = i * step;
        if (level < 0.01) {
          if (level >= 0 || i % 2 === 0) g.fillRect(x, mid - 1, 2, 2);
          continue;
        }
        const bar = Math.max(2, Math.min(height, Math.sqrt(level) * height * 1.6));
        g.fillRect(x, mid - bar / 2, 2, bar);
      }
      if (!still) frame = requestAnimationFrame(draw);
    };
    draw();
    const redraw = still ? window.setInterval(draw, 1000) : 0;
    return () => {
      cancelAnimationFrame(frame);
      window.clearInterval(redraw);
    };
  }, [levels]);
  return <canvas ref={canvas} className="voicebar-wave" aria-hidden />;
}
