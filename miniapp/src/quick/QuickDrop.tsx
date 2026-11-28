// Quick Drop: the box the desktop's Alt+Shift+D opens over whatever the operator is doing, to throw
// a thought, a clipboard or a piece of the screen into Atlas without going to it.
//
// It is the Quick window's other mode (QuickWindow.tsx), so it is signed in by the same cookie as
// the main window and sends through the same request the app's own stream does (`postDrop`, marked
// as coming from the desktop). The host answers as soon as the drop is stored — the Archivist
// compiles it afterwards — so the box confirms and closes without waiting for that. Enter drops,
// Shift+Enter is a new line, Esc hides the window and keeps what was typed; a drop the host could not
// take leaves the words and the pictures where they were and says why.

import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { postDrop } from "../atlas/api";
import { Icon } from "../icons";
import { t, useLang } from "../i18n";
import type { AppshotResult } from "./bridge";
import { appshotError, appshotFile } from "./quick";
import { CONFIRM_MS, dropFailure, isSignedOut, landClipboard, type Attached } from "./drop";
import "./quick.css";

const bridge = () => window.daedalus?.quick;

export function QuickDrop({ active }: { active: boolean }) {
  useLang();
  const [text, setText] = useState("");
  const [files, setFiles] = useState<Attached[]>([]);
  const [preview, setPreview] = useState<string | null>(null);
  const [sending, setSending] = useState(false);
  const [progress, setProgress] = useState<number | null>(null);
  const [capturing, setCapturing] = useState(false);
  const [sent, setSent] = useState(false);
  const [error, setError] = useState("");
  const [signedOut, setSignedOut] = useState(false);
  // A refused area on a Mac offers the way to the screen-recording permission, not only the sentence.
  const [needsPermission, setNeedsPermission] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const field = useRef<HTMLTextAreaElement>(null);
  const closing = useRef<number | undefined>(undefined);
  // Where the caret is to be put after the text was changed from outside the field (the clipboard).
  const placeCaret = useRef<number | null>(null);

  const focus = () => window.setTimeout(() => {
    const el = field.current;
    if (!el) return;
    el.focus();
    // A draft kept from last time is continued, not selected: the caret is after its last word.
    el.setSelectionRange(el.value.length, el.value.length);
  }, 0);

  // The window opened for this mode (again): the confirmation of the last drop is over, and the
  // caret is in the field. Nothing is cleared — Esc keeps the draft on purpose.
  useEffect(() => {
    const quick = bridge();
    if (!quick) return undefined;
    return quick.onShown((detail) => {
      if (detail.mode !== "drop") return;
      window.clearTimeout(closing.current);
      setSent(false);
      focus();
    });
  }, []);
  // The first time the mode is shown the page has just mounted and the event may have passed.
  useEffect(() => {
    if (active) focus();
  }, [active]);
  useEffect(() => () => window.clearTimeout(closing.current), []);

  // The window is as tall as what it shows: the box alone, or the box with pictures and a line.
  useLayoutEffect(() => {
    const quick = bridge();
    const el = root.current;
    if (!active || !quick || !el || typeof ResizeObserver === "undefined") return undefined;
    const observer = new ResizeObserver(() => quick.resize(Math.ceil(el.getBoundingClientRect().height)));
    observer.observe(el);
    return () => observer.disconnect();
  }, [active]);

  useLayoutEffect(() => {
    const el = field.current;
    if (!el || placeCaret.current === null) return;
    el.focus();
    el.setSelectionRange(placeCaret.current, placeCaret.current);
    placeCaret.current = null;
  }, [text]);

  function hide() {
    window.clearTimeout(closing.current);
    bridge()?.hide();
  }

  // Esc closes the large preview first and hides the window after it.
  useEffect(() => {
    if (!active) return undefined;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || e.defaultPrevented) return;
      e.preventDefault();
      if (preview) setPreview(null);
      else hide();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  function attach(file: File) {
    setFiles((now) => [...now, { file, url: file.type.startsWith("image/") ? URL.createObjectURL(file) : "" }]);
    setError("");
    setSignedOut(false);
  }

  // What the shell hands back for the area or the clipboard: a picture to attach, or the reason
  // there is none. Esc over the area overlay is the operator changing their mind, and needs no line.
  function take(shot: AppshotResult | null) {
    if (!shot) return;
    if (!shot.ok && shot.error === "dismissed") return;
    if (shot.ok) {
      attach(appshotFile(shot));
      setNeedsPermission(false);
    } else {
      setError(appshotError(shot.error, shot.detail));
      setNeedsPermission(shot.error === "permission");
    }
  }

  async function area() {
    const quick = bridge();
    if (!quick?.region || capturing) return;
    setCapturing(true);
    try {
      take(await quick.region());
    } finally {
      setCapturing(false);
      focus();
    }
  }

  async function clipboard() {
    const quick = bridge();
    if (!quick?.clipboard || capturing) return;
    setCapturing(true);
    try {
      const landed = landClipboard(await quick.clipboard(), text, field.current?.selectionStart ?? text.length);
      if (landed.text !== text) {
        placeCaret.current = landed.caret;
        setText(landed.text);
      }
      setNeedsPermission(false);
      if (landed.picture) take(landed.picture);
      if (landed.error) setError(landed.error);
      else if (!landed.picture) setError("");
    } finally {
      setCapturing(false);
      focus();
    }
  }

  // A picture pasted into the field is attached rather than lost, as in the main composer; a file
  // copied in a file manager arrives the same way. Text pastes as text.
  function onPaste(e: React.ClipboardEvent) {
    const pasted = [...e.clipboardData.files];
    if (!pasted.length) return;
    e.preventDefault();
    pasted.forEach(attach);
  }

  function onDrop(e: React.DragEvent) {
    if (!e.dataTransfer.files.length) return;
    e.preventDefault();
    [...e.dataTransfer.files].forEach(attach);
  }

  function removeFile(index: number) {
    setFiles((now) => {
      const gone = now[index];
      if (gone?.url) URL.revokeObjectURL(gone.url);
      return now.filter((_, i) => i !== index);
    });
  }

  // Typing again during the confirmation is a new drop: the window stays.
  function edit(value: string) {
    setText(value);
    window.clearTimeout(closing.current);
    if (sent) setSent(false);
    if (error) {
      setError("");
      setNeedsPermission(false);
    }
  }

  function onKeyDown(e: React.KeyboardEvent<HTMLTextAreaElement>) {
    // A key that picks a character in an input method is not Enter for the box.
    if (e.nativeEvent.isComposing || e.nativeEvent.keyCode === 229) return;
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      void send();
    }
  }

  async function send() {
    const words = text.trim();
    if (sending || (!words && !files.length)) return;
    setSending(true);
    setError("");
    setSignedOut(false);
    setNeedsPermission(false);
    try {
      await postDrop(words, files.map((item) => item.file), `desk-${crypto.randomUUID()}`, files.length ? setProgress : undefined, "desk");
      for (const item of files) if (item.url) URL.revokeObjectURL(item.url);
      setText("");
      setFiles([]);
      setPreview(null);
      setSent(true);
      // The host has the drop; compiling it is the Archivist's business and nothing here waits for it.
      closing.current = window.setTimeout(() => {
        setSent(false);
        hide();
      }, CONFIRM_MS);
    } catch (e) {
      setError(dropFailure(e));
      setSignedOut(isSignedOut(e));
    } finally {
      setSending(false);
      setProgress(null);
      focus();
    }
  }

  const hasBridge = !!bridge();
  const canSend = !sending && !sent && (!!text.trim() || files.length > 0);
  const line = sending ? (progress === null ? t("quickdrop.sending") : t("atlas.drop.uploading", { n: Math.round(progress * 100) }))
    : sent ? t("atlas.capture.dropped") : error;

  return (
    <div className="quick quick-drop" ref={root} hidden={!active} onDragOver={(e) => e.dataTransfer.types.includes("Files") && e.preventDefault()} onDrop={onDrop} data-mode="drop">
      <div className="quick-top">
        <span className="quick-drop-title"><Icon name="atlas" size={14} />{t("quickdrop.title")}</span>
        <span className="quick-hint" aria-hidden>{t("quickdrop.hint")}</span>
      </div>
      {files.length > 0 && (
        <div className="quick-chips" aria-label={t("quick.context.label")}>
          {files.map((item, index) => (
            <span key={`${item.file.name}:${index}`} className="quick-chip image">
              {item.url ? (
                <button type="button" className="quick-thumb" onClick={() => setPreview(preview === item.url ? null : item.url)} title={t("quick.appshot.preview")}>
                  <img src={item.url} alt={item.file.name} />
                </button>
              ) : <Icon name="attach" size={12} />}
              <span className="quick-chip-name">{item.file.name}</span>
              <button type="button" onClick={() => removeFile(index)} aria-label={t("common.remove")} disabled={sending}><Icon name="close" size={12} /></button>
            </span>
          ))}
        </div>
      )}
      {preview && <button type="button" className="quick-preview" onClick={() => setPreview(null)} title={t("quick.appshot.preview.close")}><img src={preview} alt="" /></button>}
      <div className="quick-box">
        <textarea
          ref={field}
          className="quick-field quick-drop-field"
          rows={1}
          value={text}
          placeholder={t("quickdrop.placeholder")}
          aria-label={t("quickdrop.placeholder")}
          spellCheck
          onChange={(e) => edit(e.target.value)}
          onKeyDown={onKeyDown}
          onPaste={onPaste}
        />
        <div className="quick-actions">
          {hasBridge && !!bridge()?.clipboard && (
            <button type="button" className="iconbtn flat quick-clipboard" onClick={() => void clipboard()} disabled={capturing || sending} title={t("quickdrop.clipboard")} aria-label={t("quickdrop.clipboard")}>
              <Icon name="paste" />
            </button>
          )}
          {hasBridge && !!bridge()?.region && (
            <button type="button" className="iconbtn flat quick-appshot-region" onClick={() => void area()} disabled={capturing || sending} title={t("quick.appshot.region")} aria-label={t("quick.appshot.region")}>
              <Icon name="region" />
            </button>
          )}
          <button type="button" className="roundbtn primary quick-send" onClick={() => void send()} disabled={!canSend} title={t("quickdrop.send")} aria-label={t("quickdrop.send")}>
            <Icon name="up" />
          </button>
        </div>
      </div>
      {line && (
        <div className={`quick-status ${error && !sending && !sent ? "bad" : ""}`} role="status">
          {sent && !sending && <Icon name="check" size={14} />}
          <span className="quick-status-text">{line}</span>
          {error && !sending && !sent && needsPermission && window.daedalus?.desk && <button type="button" className="btn small" onClick={() => window.daedalus?.desk?.openScreenSettings()}>{t("quick.appshot.permission.open")}</button>}
          {error && !sending && !sent && signedOut && <button type="button" className="btn small" onClick={() => bridge()?.open("/app/")}>{t("quick.open.app")}</button>}
        </div>
      )}
    </div>
  );
}
