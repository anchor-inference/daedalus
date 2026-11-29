// Quick capture: from any screen of the app, a field that searches the wiki as it is typed into and,
// on Enter with no result chosen, drops what was typed (and a pasted picture) into Atlas. One field
// for both because the operator rarely knows beforehand whether the thing is already there.
//
// Opened by Ctrl/⌘ ⇧ Space anywhere (App.tsx installs the key) and by the Atlas column's row. Ctrl K
// stays the palette's: the palette finds places, this finds and keeps knowledge.

import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { api } from "../api";
import { t } from "../i18n";
import { Icon } from "../icons";
import { atlasPath, navigate } from "../router";
import { errorText } from "../ui";
import { Sheet } from "../ui/primitives";
import { postDrop, primeDrop } from "./api";
import type { NodeRow } from "./types";

let open = false;
const listeners = new Set<() => void>();
function set(next: boolean): void {
  open = next;
  listeners.forEach((l) => l());
}
export function openQuickCapture(): void {
  set(true);
}

/** Whether a key press is the capture's: Ctrl or ⌘ with Shift and Space, by the key's place, so a
 *  Russian layout and a Mac press the same keys. */
export function isCaptureKey(e: { code?: string; key: string; ctrlKey: boolean; metaKey: boolean; shiftKey: boolean; altKey: boolean }): boolean {
  return (e.ctrlKey || e.metaKey) && e.shiftKey && !e.altKey && (e.code === "Space" || e.key === " ");
}

/** The words of a search snippet, with the host's brackets made bold. */
export function snippetParts(snippet: string): { text: string; hit: boolean }[] {
  const out: { text: string; hit: boolean }[] = [];
  for (const part of snippet.split(/(\[[^\]]*\])/g)) {
    if (!part) continue;
    out.push(part.startsWith("[") && part.endsWith("]") ? { text: part.slice(1, -1), hit: true } : { text: part, hit: false });
  }
  return out;
}

export function QuickCaptureHost({ toast }: { toast: (text: string) => void }) {
  const shown = useSyncExternalStore((l) => (listeners.add(l), () => listeners.delete(l)), () => open);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!isCaptureKey(e)) return;
      e.preventDefault();
      set(!open);
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, []);
  if (!shown) return null;
  return <QuickCapture onClose={() => set(false)} toast={toast} />;
}

function QuickCapture({ onClose, toast }: { onClose: () => void; toast: (text: string) => void }) {
  const [text, setText] = useState("");
  const [picture, setPicture] = useState<File | null>(null);
  const [hits, setHits] = useState<NodeRow[]>([]);
  const [chosen, setChosen] = useState(-1);
  const [busy, setBusy] = useState(false);
  const [searching, setSearching] = useState(false);
  const field = useRef<HTMLTextAreaElement>(null);
  useEffect(() => field.current?.focus(), []);
  // At most one search in flight: a newer word cancels the older answer before it can land.
  useEffect(() => {
    const words = text.trim();
    if (words.length < 2) {
      setHits([]);
      setChosen(-1);
      return;
    }
    const controller = new AbortController();
    setSearching(true);
    const timer = window.setTimeout(() => {
      api.fetch(`/api/atlas/search?q=${encodeURIComponent(words)}&limit=8`, { signal: controller.signal })
        .then((r) => (r.ok ? r.json() : { items: [] }))
        .then((answer: { items: NodeRow[] }) => {
          setHits(answer.items ?? []);
          setChosen(-1);
        })
        .catch(() => undefined)
        .finally(() => !controller.signal.aborted && setSearching(false));
    }, 120);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [text]);
  const openHit = (hit: NodeRow) => {
    onClose();
    navigate(atlasPath("pages", hit.slug));
  };
  const drop = async () => {
    if (busy || (!text.trim() && !picture)) return;
    setBusy(true);
    try {
      const made = await postDrop(text, picture ? [picture] : [], `quick-${Date.now()}`, undefined, "quick");
      primeDrop(made.drop);
      toast(t("atlas.capture.dropped"));
      onClose();
    } catch (e) {
      toast(errorText(e));
    } finally {
      setBusy(false);
    }
  };
  // Ask: the words go to the assistant on Today, which sends them once it has its conversation open.
  const askAtlas = () => {
    if (!text.trim()) return;
    onClose();
    navigate(atlasPath("today", null, { ask: text.trim() }));
  };
  const onKey = (e: React.KeyboardEvent) => {
    if (e.key === "ArrowDown" && hits.length) {
      e.preventDefault();
      setChosen((c) => Math.min(hits.length - 1, c + 1));
    } else if (e.key === "ArrowUp" && hits.length) {
      e.preventDefault();
      setChosen((c) => Math.max(-1, c - 1));
    } else if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      if (chosen >= 0 && hits[chosen]) openHit(hits[chosen]);
      else void drop();
    }
  };
  const onPaste = (e: React.ClipboardEvent) => {
    const file = [...e.clipboardData.files].find((f) => f.type.startsWith("image/"));
    if (file) {
      e.preventDefault();
      setPicture(file);
    }
  };
  return (
    <Sheet title={t("atlas.capture.title")} onClose={onClose} size="md" className="atlas-capture"
      footer={<div className="atlas-capture-foot">
        <span className="atlas-capture-hint">{t(chosen >= 0 ? "atlas.capture.hint.open" : "atlas.capture.hint.drop")}</span>
        <button type="button" className="btn" onClick={askAtlas} disabled={busy || !text.trim()} data-action="capture-ask">
          <Icon name="atlas" size={16} />{t("atlas.capture.ask")}
        </button>
        <button type="button" className="btn primary" onClick={() => void drop()} disabled={busy || (!text.trim() && !picture)} data-action="capture-drop">
          <Icon name="download" size={16} />{t("atlas.capture.drop")}
        </button>
      </div>}>
      <textarea ref={field} className="atlas-capture-field" value={text} onChange={(e) => setText(e.target.value)} onKeyDown={onKey} onPaste={onPaste}
        rows={3} placeholder={t("atlas.capture.placeholder")} aria-label={t("atlas.capture.placeholder")} aria-controls="atlas-capture-hits" />
      {picture && (
        <div className="atlas-capture-file">
          <Icon name="image" size={16} /><span className="truncate">{picture.name || t("atlas.drop.picture")}</span>
          <button type="button" className="iconbtn flat" onClick={() => setPicture(null)} aria-label={t("atlas.drop.remove")}><Icon name="close" size={14} /></button>
        </div>
      )}
      <div id="atlas-capture-hits" className="atlas-capture-hits" role="listbox" aria-label={t("atlas.capture.found")}>
        {text.trim().length >= 2 && !searching && hits.length === 0 && <div className="atlas-capture-none">{t("atlas.capture.none")}</div>}
        {hits.map((hit, i) => (
          <button key={hit.slug} type="button" role="option" aria-selected={i === chosen} className={`atlas-capture-hit ${i === chosen ? "on" : ""}`} onClick={() => openHit(hit)} onMouseEnter={() => setChosen(i)} data-slug={hit.slug}>
            <span className="atlas-kind-chip" data-kind={hit.kind}>{t(`atlas.kind.${hit.kind}`)}</span>
            <span className="atlas-capture-hit-body">
              <span className="atlas-capture-hit-title">{hit.title}</span>
              {hit.snippet && <span className="atlas-capture-hit-snip">{snippetParts(hit.snippet).map((p, k) => (p.hit ? <b key={k}>{p.text}</b> : <span key={k}>{p.text}</span>))}</span>}
            </span>
          </button>
        ))}
      </div>
    </Sheet>
  );
}
