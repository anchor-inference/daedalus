// Quick Chat: the box the desktop's global shortcut opens over whatever the operator is doing.
//
// It is the app's own page (/app/quick) in a small frameless window of the desktop application, so it
// is signed in by the same cookie as the main window and sends through the same requests: words to
// the companion's endpoint, files through the ordinary upload, dictation through the host's speech
// recognition. `@` attaches a conversation, a project or a file as context, `$` asks for a skill,
// the chip at the top picks where Enter sends. Esc hides the window; the draft stays for next time.
// The shell's voice shortcut opens the box already dictating, and its area appshot attaches a
// rectangle dragged on the screen. The window is shared with Quick Drop (QuickWindow.tsx), which
// shows this box `hidden` while it is the one in front: nothing here may then take the keyboard, the
// window's height or its Esc.
//
// The Computer chip, offered where this computer can be driven, turns the request into on-screen
// work: the scope picker opens inline, and Enter starts a new conversation of kind 'computer', gives
// it control within the chosen window, app, monitor or desktop for the chosen time, sends the words
// and shows that conversation in the main window, where its banner carries Stop. A grant refused
// after the conversation was made keeps that conversation for the next try, so a retry does not
// leave an empty chat behind for every refusal.

import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { api, ApiError, type AsrStatus, type Project, type SessionList, type SkillEntry } from "../api";
import { Icon } from "../icons";
import { t, useLang } from "../i18n";
import { sessionPath } from "../router";
import { invalidate, useQuery } from "../store";
import { errorText } from "../ui";
import { CodeField, type CodeFieldHandle } from "../codefield";
import { COMPUTER, refusalText, type ComputerState } from "../computer";
import { ComputerScopePicker, type ScopeChoice } from "../computerpicker";
import { MicButton, VoiceBar, VoiceNoteFailed, useVoiceNote } from "../voicebar";
import { landWords } from "../voicenote";
import type { AppshotResult, WindowChoice } from "./bridge";
import {
  appshotError,
  appshotFile,
  composeMessage,
  contextKey,
  contextLabel,
  computerGrant,
  computerSession,
  DEFAULT_TARGET,
  delivery,
  lastSession,
  mentionChoices,
  projectForNew,
  removeTrigger,
  skillChoices,
  trigger,
  type Companion,
  type ContextItem,
  type TargetKind,
  type Trigger,
} from "./quick";
import "./quick.css";

type Attached = { file: File; url: string };
type Picker = "target" | "windows" | null;

const bridge = () => window.daedalus?.quick;

export function QuickChat({ active = true }: { active?: boolean }) {
  useLang();
  const [authed, setAuthed] = useState<boolean | null>(null);
  const [text, setText] = useState("");
  const [caret, setCaret] = useState(0);
  const [companion, setCompanion] = useState<Companion | null | undefined>(undefined);
  const [target, setTarget] = useState<TargetKind | null>(null);
  const [context, setContext] = useState<ContextItem[]>([]);
  const [skill, setSkill] = useState<SkillEntry | null>(null);
  const [files, setFiles] = useState<Attached[]>([]);
  const [preview, setPreview] = useState<string | null>(null);
  const [picker, setPicker] = useState<Picker>(null);
  const [windows, setWindows] = useState<WindowChoice[] | null>(null);
  const [highlight, setHighlight] = useState(0);
  const [fileHits, setFileHits] = useState<{ path: string; session: string; sessionTitle: string }[]>([]);
  const [sending, setSending] = useState(false);
  const [capturing, setCapturing] = useState(false);
  const [sent, setSent] = useState<{ to: string; path: string } | null>(null);
  const [error, setError] = useState("");
  // A refused appshot on a Mac offers the way to the permission, not only the sentence.
  const [needsPermission, setNeedsPermission] = useState(false);
  // The `@` or `$` the operator closed with Esc: the list stays shut until the text changes.
  const [dismissed, setDismissed] = useState<number | null>(null);
  const root = useRef<HTMLDivElement>(null);
  // The main composer's field, so a fenced block typed or pasted here is drawn as the same code card.
  const field = useRef<CodeFieldHandle>(null);
  // Computer mode: on, the picker kept mounted until its closing transition ends, and its choice.
  const [computer, setComputer] = useState(false);
  const [pickerMounted, setPickerMounted] = useState(false);
  const [unfolded, setUnfolded] = useState(false);
  const [choice, setChoice] = useState<ScopeChoice | null>(null);
  const computerSessionMade = useRef("");

  const sessions = useQuery<SessionList>(authed ? "/api/sessions" : null, { staleMs: 5000 });
  const projects = useQuery<Project[]>(authed ? "/api/projects" : null, { staleMs: 15000 });
  const skills = useQuery<SkillEntry[]>(authed ? "/api/skills" : null, { staleMs: 60000 });
  const asr = useQuery<AsrStatus>(authed ? "/api/asr" : null, { staleMs: 60000 });
  const desktop = useQuery<ComputerState>(authed ? COMPUTER : null, { staleMs: 5000 });
  const canDrive = !!desktop.data?.native && !!desktop.data.available;
  const list = sessions.data?.sessions ?? [];
  const last = useMemo(() => lastSession(list, companion?.session_id ?? ""), [list, companion]);
  const shown: TargetKind = target ?? DEFAULT_TARGET;

  const checkAuth = useCallback(() => {
    api.get("/api/auth/me").then(() => setAuthed(true)).catch((e) => setAuthed(e instanceof ApiError && (e.status === 401 || e.status === 403) ? false : true));
  }, []);
  useEffect(checkAuth, [checkAuth]);
  // The window is made before the operator has used it, possibly before they signed in; a press that
  // shows it again asks once more while the answer was no, or the box would say so for good.
  const authedNow = useRef(authed);
  authedNow.current = authed;

  // An installation without the companion answers 404, and the companion is then no target at all.
  const loadCompanion = useCallback(() => {
    api.get<Companion>("/api/companion").then(setCompanion).catch(() => setCompanion(null));
  }, []);
  useEffect(() => {
    if (authed) loadCompanion();
  }, [authed, loadCompanion]);
  // A target that went away (the companion was removed, the last chat archived) falls back.
  useEffect(() => {
    if ((target === "companion" && companion === null) || (target === "last" && !last && !sessions.loading)) setTarget(null);
  }, [target, companion, last, sessions.loading]);

  const take = useCallback((shots: AppshotResult[]) => {
    for (const shot of shots) {
      // Esc over the area overlay: the operator changed their mind, and an error line would scold them.
      if (!shot.ok && shot.error === "dismissed") continue;
      if (shot.ok) {
        const file = appshotFile(shot);
        setFiles((now) => [...now, { file, url: URL.createObjectURL(file) }]);
        setError("");
        setNeedsPermission(false);
      } else {
        setError(appshotError(shot.error, shot.detail));
        setNeedsPermission(shot.error === "permission");
      }
    }
  }, []);

  // Each press of the voice shortcut since the page last looked; acted on once dictation's status is known.
  const [voiceWanted, setVoiceWanted] = useState(0);
  // The request is collected rather than read off quick:shown: a press that opened the window for the
  // first time sent the event before this page was listening for it.
  const collectVoice = useCallback((quick: NonNullable<ReturnType<typeof bridge>>) => {
    void quick.voice?.().then((asked) => { if (asked) setVoiceWanted((n) => n + 1); }).catch(() => undefined);
  }, []);

  // The field takes the caret only while this box is the one in front: its focus() moves the page's
  // selection into itself, and doing that from a box that is `hidden` left Quick Drop's field focused
  // but deaf to typing. The box asks for its caret again when it is put in front (below).
  const inFront = useRef(active);
  inFront.current = active;
  const focus = () => window.setTimeout(() => { if (inFront.current) field.current?.focus(); }, 0);
  useEffect(() => {
    const quick = bridge();
    if (!quick) return;
    void quick.pending().then(take).catch(() => undefined);
    collectVoice(quick);
    return quick.onShown((detail) => {
      // Quick Drop's press is not this box's: it must not take the pictures or the voice request.
      if (detail.mode === "drop") return;
      if (authedNow.current === false) checkAuth();
      setSent(null);
      invalidate("/api/sessions");
      invalidate(COMPUTER);
      loadCompanion();
      void quick.pending().then(take).catch(() => undefined);
      collectVoice(quick);
      focus();
    });
  }, [take, loadCompanion, collectVoice, checkAuth]);
  useEffect(() => void focus(), [authed]);
  // Put in front again by Quick Chat's shortcut, the box is shown a moment after the event that
  // asked for the caret: the caret goes in when it is shown.
  useEffect(() => {
    if (active) focus();
  }, [active]);

  // The window is as tall as what it shows: the box alone, or the box with a list open.
  useLayoutEffect(() => {
    const quick = bridge();
    const el = root.current;
    if (!active || !quick || !el || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => quick.resize(Math.ceil(el.getBoundingClientRect().height)));
    observer.observe(el);
    return () => observer.disconnect();
  });

  const typed = picker ? null : trigger(text, caret);
  const found: Trigger | null = typed && typed.start !== dismissed ? typed : null;
  const mentions = useMemo(() => (found?.char === "@" ? mentionChoices(found.query, list, projects.data ?? [], fileHits) : []), [found?.char, found?.query, list, projects.data, fileHits]);
  const skillHits = useMemo(() => (found?.char === "$" ? skillChoices(found.query, skills.data ?? []) : []), [found?.char, found?.query, skills.data]);
  const options = found?.char === "@" ? mentions.length : found?.char === "$" ? skillHits.length : 0;
  useEffect(() => setHighlight(0), [found?.char, found?.query]);

  // Files are searched in the last conversation's folder, the one place a quick question is likely
  // to be about; two letters at least, and a pause in the typing.
  useEffect(() => {
    const query = found?.char === "@" ? found.query.trim() : "";
    if (query.length < 2 || !last) {
      setFileHits([]);
      return;
    }
    const timer = window.setTimeout(() => {
      api.get<{ results: { path: string; kind: string }[] }>(`/api/sessions/${encodeURIComponent(last.id)}/files/search?q=${encodeURIComponent(query)}&limit=4`)
        .then((r) => setFileHits(r.results.filter((hit) => hit.kind !== "dir").map((hit) => ({ path: hit.path, session: last.id, sessionTitle: last.title }))))
        .catch(() => setFileHits([]));
    }, 200);
    return () => window.clearTimeout(timer);
  }, [found?.char, found?.query, last]);

  const textNow = useRef(text);
  textNow.current = text;
  const note = useVoiceNote({
    sessionId: "",
    asr: asr.data,
    onWords: (words, go) => {
      const landed = landWords(textNow.current, words, go);
      if (landed.send) void send(landed.text);
      else {
        setText(landed.text);
        setCaret(landed.text.length);
        focus();
      }
    },
    onAttach: (file) => setFiles((now) => [...now, { file, url: "" }]),
    toast: setError,
  });
  const recording = note.state.phase === "recording" || note.state.phase === "transcribing";

  // The voice shortcut starts dictation, and stops it when pressed while the box is listening — the
  // same key both ways, so the hands stay where they were. It waits for the host to say whether it
  // can transcribe; a host that cannot is told plainly rather than the press being ignored.
  const noteNow = useRef(note);
  noteNow.current = note;
  useEffect(() => {
    if (!voiceWanted || authed === null) return;
    if (authed && asr.data === undefined && !asr.error) return;
    setVoiceWanted(0);
    if (!authed) return;
    if (!asr.data?.configured) {
      setError(t("quick.voice.unavailable"));
      return;
    }
    const current = noteNow.current;
    if (current.state.phase === "recording") current.stop(false);
    else if (current.state.phase === "idle") current.start();
  }, [voiceWanted, authed, asr.data, asr.error]);

  function edit(value: string, at: number) {
    setText(value);
    setCaret(at);
    setDismissed(null);
    if (sent) setSent(null);
  }

  // The caret after a completion is put in place in the same frame the text changes: set a moment
  // later, it landed after the first letters typed next and split the word.
  const placeCaret = useRef<number | null>(null);
  // The field grows with what is typed up to a cap set in quick.css, and the window grows with it.
  useLayoutEffect(() => {
    const el = field.current;
    if (!el || placeCaret.current === null) return;
    el.focus();
    el.setSelectionRange(placeCaret.current, placeCaret.current);
    placeCaret.current = null;
  }, [text, recording]);

  function complete(item: ContextItem | SkillEntry) {
    if (!found) return;
    const next = removeTrigger(text, found, caret);
    edit(next.text, next.caret);
    if ("description" in item) setSkill(item);
    else setContext((now) => (now.some((x) => contextKey(x) === contextKey(item)) ? now : [...now, item]));
    placeCaret.current = next.caret;
  }

  function hide() {
    setPicker(null);
    bridge()?.hide();
  }

  // The field has handled a plain Enter inside a code block (the code's next line) before this is
  // called, so Enter here sends only from outside code, as in the main composer.
  function onKeyDown(e: React.KeyboardEvent<HTMLDivElement>) {
    if (e.nativeEvent.isComposing || e.nativeEvent.keyCode === 229) return;
    if (options && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
      e.preventDefault();
      setHighlight((h) => (h + (e.key === "ArrowDown" ? 1 : options - 1)) % options);
      return;
    }
    if (options && (e.key === "Enter" || e.key === "Tab") && !e.shiftKey) {
      e.preventDefault();
      complete(found?.char === "@" ? mentions[highlight] : skillHits[highlight]);
      return;
    }
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      void send();
    }
  }

  // Esc closes what is open first — a list, the large preview — and hides the window last.
  useEffect(() => {
    if (!active) return undefined;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || e.defaultPrevented) return;
      e.preventDefault();
      if (preview) setPreview(null);
      else if (picker) setPicker(null);
      else if (found && options) setDismissed(found.start);
      else hide();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  async function appshot(windowId?: string) {
    const quick = bridge();
    if (!quick || capturing) return;
    setPicker(null);
    setCapturing(true);
    try {
      const shot = await quick.capture(windowId);
      if (shot) take([shot]);
    } finally {
      setCapturing(false);
      focus();
    }
  }

  async function appshotRegion() {
    const quick = bridge();
    if (!quick?.region || capturing) return;
    setPicker(null);
    setCapturing(true);
    try {
      const shot = await quick.region();
      if (shot) take([shot]);
    } finally {
      setCapturing(false);
      focus();
    }
  }

  async function chooseWindow() {
    const quick = bridge();
    if (!quick) return;
    setWindows(null);
    setPicker("windows");
    const answer = await quick.windows();
    if (!answer) return setPicker(null);
    if (!answer.ok) {
      setPicker(null);
      setError(appshotError(answer.error, answer.detail));
      return;
    }
    setWindows(answer.windows);
  }

  function removeFile(index: number) {
    setFiles((now) => {
      const gone = now[index];
      if (gone?.url) URL.revokeObjectURL(gone.url);
      return now.filter((_, i) => i !== index);
    });
  }

  // The fold opens a frame after the picker is mounted, so it has a closed height to grow from; it
  // is unmounted when the closing transition ends, or after it at the latest where motion is off and
  // no transition runs.
  useEffect(() => {
    if (computer) {
      let second = 0;
      const first = requestAnimationFrame(() => { second = requestAnimationFrame(() => setUnfolded(true)); });
      return () => { cancelAnimationFrame(first); cancelAnimationFrame(second); };
    }
    setUnfolded(false);
    const timer = window.setTimeout(() => setPickerMounted(false), 400);
    return () => window.clearTimeout(timer);
  }, [computer]);

  // The line asking for a choice goes once one is made.
  const choiceReady = !!choice?.ready;
  useEffect(() => {
    if (choiceReady) setError((now) => (now === t("quick.computer.need") ? "" : now));
  }, [choiceReady]);

  function toggleComputer() {
    const next = !computer;
    if (next) setPickerMounted(true);
    setComputer(next);
    setPicker(null);
    focus();
  }

  function targetLabel(kind: TargetKind): string {
    if (kind === "companion") return companion?.name || t("quick.target.companion");
    if (kind === "last") return last?.title || t("quick.target.last");
    return t("quick.target.new");
  }

  async function send(override?: string) {
    const words = (override ?? text).trim();
    if (sending || (!words && !files.length)) return;
    if (computer) return sendComputer(words);
    const plan = delivery(shown, files.length, companion ?? null, last);
    if (!plan) return setError(t("quick.error.target"));
    const body = composeMessage(words, skill, context);
    const to = targetLabel(shown);
    setSending(true);
    setError("");
    try {
      let session = "";
      if (plan.kind === "companion") {
        const answer = await api.post<{ ok: boolean; session_id: string }>("/api/companion/message", { text: body, source: "quick_chat" });
        session = answer.session_id || companion?.session_id || "";
      } else {
        session = plan.kind === "new"
          ? (await api.post<{ id: string }>("/api/sessions", { autotitle: true, title: words.slice(0, 80) || t("quick.title.appshot"), project_id: projectForNew(context) })).id
          : plan.session;
        await post(session, body);
      }
      cleared();
      setSent({ to, path: session ? sessionPath(session) : "" });
      invalidate("/api/sessions");
    } catch (e) {
      setError(errorText(e));
    } finally {
      setSending(false);
      focus();
    }
  }

  async function post(session: string, body: string) {
    const clientMessageId = crypto.randomUUID();
    if (files.length) {
      const form = new FormData();
      form.append("text", body);
      form.append("client_message_id", clientMessageId);
      form.append("follow_up", "true");
      for (const item of files) form.append("files", item.file, item.file.name);
      await api.upload(`/api/sessions/${encodeURIComponent(session)}/upload`, form);
    } else {
      await api.post(`/api/sessions/${encodeURIComponent(session)}/messages`, { text: body, follow_up: true, client_message_id: clientMessageId });
    }
  }

  function cleared() {
    for (const item of files) if (item.url) URL.revokeObjectURL(item.url);
    setText("");
    setCaret(0);
    setFiles([]);
    setContext([]);
    setSkill(null);
  }

  /** A Computer request: a new conversation of kind 'computer', control given to it, then the words. */
  async function sendComputer(words: string) {
    if (!choice?.ready || !choice.scope) return setError(t("quick.computer.need"));
    const body = composeMessage(words, skill, context);
    setSending(true);
    setError("");
    let stage: "session" | "grant" | "message" = "session";
    try {
      const session = computerSessionMade.current || (await api.post<{ id: string }>("/api/sessions", computerSession(words, context))).id;
      computerSessionMade.current = session;
      stage = "grant";
      await api.post(`${COMPUTER}/grant`, computerGrant(session, choice.scope, choice.minutes));
      stage = "message";
      await post(session, body);
      computerSessionMade.current = "";
      cleared();
      setComputer(false);
      const path = sessionPath(session);
      setSent({ to: t("quick.target.computer"), path });
      invalidate("/api/sessions");
      invalidate(COMPUTER);
      // The agent is about to work on the screen: its conversation, with the banner and Stop, is shown.
      open(path);
    } catch (e) {
      setError(stage === "grant" ? refusalText(e) : errorText(e));
    } finally {
      setSending(false);
      focus();
    }
  }

  function open(path: string) {
    const quick = bridge();
    if (quick) quick.open(path);
    else window.location.assign(path);
  }

  if (authed === false) {
    return (
      <div className="quick" ref={root} hidden={!active}>
        <div className="quick-signedout" role="alert">
          <span>{t("quick.signedout")}</span>
          <button type="button" className="btn small primary" onClick={() => open("/app/")}>{t("quick.open.app")}</button>
        </div>
      </div>
    );
  }

  const targets: TargetKind[] = [...(companion ? ["companion" as const] : []), ...(last ? ["last" as const] : []), "new"];
  const canSend = !sending && (!!text.trim() || files.length > 0) && (!computer || !!choice?.ready);
  const hasBridge = !!bridge();
  const hasRegion = !!bridge()?.region;

  return (
    <div className="quick" ref={root} hidden={!active}>
      <div className="quick-top">
        <button type="button" className="quick-target" aria-haspopup="listbox" aria-expanded={picker === "target"} onClick={() => setPicker(picker === "target" ? null : "target")}
          title={t("quick.target.title")} disabled={computer}>
          <Icon name={computer ? "monitor" : shown === "companion" ? "bots" : shown === "new" ? "compose" : "inbox"} size={14} />
          <span className="quick-target-name">{computer ? t("quick.target.computer") : targetLabel(shown)}</span>
          {!computer && <Icon name="down" size={12} />}
        </button>
        {canDrive && (
          <button type="button" className={`quick-mode ${computer ? "on" : ""}`} aria-pressed={computer} onClick={toggleComputer} title={t("quick.mode.computer.title")}>
            <Icon name="monitor" size={14} />
            <span>{t("quick.mode.computer")}</span>
          </button>
        )}
        {companion?.paused && shown === "companion" && !computer && <span className="quick-paused">{t("quick.companion.paused")}</span>}
        <span className="quick-hint" aria-hidden>{t("quick.hint")}</span>
      </div>
      {picker === "target" && (
        <div className="quick-list combo-list" role="listbox" aria-label={t("quick.target.title")}>
          {targets.map((kind) => (
            <button key={kind} type="button" role="option" aria-selected={kind === shown} className="combo-item quick-option" data-selected={kind === shown ? "" : undefined}
              onClick={() => { setTarget(kind); setPicker(null); focus(); }}>
              <span className="quick-option-kind">{t(`quick.target.${kind}`)}</span>
              {kind !== "new" && <span className="quick-option-sub">{targetLabel(kind)}</span>}
              {kind === shown && <Icon name="check" size={14} />}
            </button>
          ))}
        </div>
      )}
      {(pickerMounted || computer) && (
        <div className={`quick-computer ${unfolded ? "open" : ""}`} inert={!computer || undefined}>
          <div className="quick-computer-inner">
            <ComputerScopePicker compact busy={sending} onChange={setChoice} />
          </div>
        </div>
      )}
      {(context.length > 0 || skill || files.length > 0) && (
        <div className="quick-chips" aria-label={t("quick.context.label")}>
          {skill && (
            <span className="quick-chip skill"><Icon name="skill" size={12} />{skill.name}
              <button type="button" onClick={() => setSkill(null)} aria-label={t("common.remove")}><Icon name="close" size={12} /></button>
            </span>
          )}
          {context.map((item) => (
            <span key={contextKey(item)} className={`quick-chip ${item.kind}`}>
              <Icon name={item.kind === "session" ? "inbox" : item.kind === "project" ? "folder" : "file"} size={12} />{contextLabel(item)}
              <button type="button" onClick={() => setContext((now) => now.filter((x) => contextKey(x) !== contextKey(item)))} aria-label={t("common.remove")}><Icon name="close" size={12} /></button>
            </span>
          ))}
          {files.map((item, index) => (
            <span key={`${item.file.name}:${index}`} className="quick-chip image">
              {item.url ? (
                <button type="button" className="quick-thumb" onClick={() => setPreview(preview === item.url ? null : item.url)} title={t("quick.appshot.preview")}>
                  <img src={item.url} alt={item.file.name} />
                </button>
              ) : <Icon name="attach" size={12} />}
              <span className="quick-chip-name">{item.file.name}</span>
              <button type="button" onClick={() => removeFile(index)} aria-label={t("common.remove")}><Icon name="close" size={12} /></button>
            </span>
          ))}
        </div>
      )}
      {preview && <button type="button" className="quick-preview" onClick={() => setPreview(null)} title={t("quick.appshot.preview.close")}><img src={preview} alt="" /></button>}
      <VoiceNoteFailed note={note} />
      <div className="quick-box">
        {recording ? <VoiceBar note={note} /> : (
          <CodeField
            ref={field}
            className="quick-field"
            value={text}
            placeholder={t(computer ? "quick.computer.placeholder" : "quick.placeholder")}
            ariaLabel={t(computer ? "quick.computer.placeholder" : "quick.placeholder")}
            onChange={(value) => edit(value, field.current?.selectionStart ?? value.length)}
            onSelect={() => setCaret(field.current?.selectionStart ?? 0)}
            onKeyDown={onKeyDown}
          />
        )}
        <div className="quick-actions">
          {asr.data?.configured && !recording && <MicButton note={note} />}
          {hasBridge && !recording && (
            <>
              <button type="button" className="iconbtn flat quick-appshot" onClick={() => void appshot()} disabled={capturing} title={t("quick.appshot.screen")} aria-label={t("quick.appshot.screen")}>
                <Icon name="camera" />
              </button>
              {hasRegion && (
                <button type="button" className="iconbtn flat small quick-appshot-region" onClick={() => void appshotRegion()} disabled={capturing} title={t("quick.appshot.region")} aria-label={t("quick.appshot.region")}>
                  <Icon name="region" size={16} />
                </button>
              )}
              <button type="button" className="iconbtn flat small quick-appshot-window" onClick={() => void chooseWindow()} disabled={capturing} title={t("quick.appshot.window")} aria-label={t("quick.appshot.window")}>
                <Icon name="apps" size={16} />
              </button>
            </>
          )}
          {!recording && (
            <button type="button" className="roundbtn primary quick-send" onClick={() => void send()} disabled={!canSend} title={t("quick.send")} aria-label={t("quick.send")}>
              <Icon name="up" />
            </button>
          )}
        </div>
      </div>
      {found && options > 0 && (
        <div className="quick-list combo-list" role="listbox" aria-label={t(found.char === "@" ? "quick.mention.title" : "quick.skill.title")}>
          {found.char === "@"
            ? mentions.map((item, index) => (
              <button key={contextKey(item)} type="button" role="option" aria-selected={index === highlight} className="combo-item quick-option" data-highlighted={index === highlight ? "" : undefined}
                onMouseDown={(e) => e.preventDefault()} onClick={() => complete(item)}>
                <span className="quick-option-kind">{t(`quick.mention.${item.kind}`)}</span>
                <span className="quick-option-sub">{contextLabel(item)}</span>
              </button>
            ))
            : skillHits.map((item, index) => (
              <button key={item.id} type="button" role="option" aria-selected={index === highlight} className="combo-item quick-option" data-highlighted={index === highlight ? "" : undefined}
                onMouseDown={(e) => e.preventDefault()} onClick={() => complete(item)}>
                <span className="quick-option-kind mono">{item.name}</span>
                <span className="quick-option-sub">{item.description}</span>
              </button>
            ))}
        </div>
      )}
      {picker === "windows" && (
        <div className="quick-windows" role="listbox" aria-label={t("quick.appshot.window")}>
          {windows === null ? <div className="sub">{t("common.loading")}</div>
            : windows.length === 0 ? <div className="sub">{t("quick.appshot.nowindows")}</div>
              : windows.map((item) => (
                <button key={item.id} type="button" role="option" aria-selected={false} className="quick-window" onClick={() => void appshot(item.id)} title={item.name}>
                  <img src={item.thumbnail} alt="" />
                  <span>{item.name}</span>
                </button>
              ))}
        </div>
      )}
      {(sent || error || sending) && (
        <div className={`quick-status ${error ? "bad" : ""}`} role="status">
          {sending ? <span>{t("quick.sending")}</span>
            : error ? (
              <>
                <span className="quick-status-text">{error}</span>
                {needsPermission && window.daedalus?.desk && <button type="button" className="btn small" onClick={() => window.daedalus?.desk?.openScreenSettings()}>{t("quick.appshot.permission.open")}</button>}
              </>
            )
              : sent && (
                <>
                  <Icon name="check" size={14} />
                  <span className="quick-status-text">{t("quick.sent", { to: sent.to })}</span>
                  {sent.path && <button type="button" className="btn small" onClick={() => open(sent.path)}>{t("quick.open")}</button>}
                </>
              )}
        </div>
      )}
    </div>
  );
}
