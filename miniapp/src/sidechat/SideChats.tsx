// The side chats beside a conversation: the prompt coach and the side question (/btw). Each is a chat of
// its own from the moment it opens, and they share one frame that stands where the operator puts it —
// the lower part of the right panel (the default), the panel's whole height, or a window over the chat
// that is moved by its title bar and resized by its edges. A phone draws the frame as a bottom sheet,
// which grows to the full height and never floats. With both open, the frame's head is two tabs.
//
// The conversations themselves never move. They are rendered once into a node of their own, and that
// node is carried between the frames: a portal into a frame would mount the chat again on every change
// of place, dropping a streaming answer, a half-typed message and its attachments on the way.

import { type MutableRefObject, type PointerEvent as ReactPointerEvent, type ReactNode, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { PromptCoach } from "../coach/PromptCoach";
import { SideQuestion, type SideDraft } from "../btw/SideQuestion";
import { t } from "../i18n";
import { Icon, type IconName } from "../icons";
import { OverflowMenu, Sheet, useLayer } from "../ui/dialogs";
import { EDGES, type Edge, type Rect, type SideChatMode, clampRect, defaultRect, moveRect, readRect, resizeRect, writeRect } from "./layout";

export type SideChatKind = "coach" | "btw";
export type CoachOpen = { draft: string; raise: number };
export type BtwOpen = { question: string; ask: number; prefill?: string };

export type SideChatsProps = {
  parentId: string;
  phone: boolean;
  coach: CoachOpen | null;
  btw: BtwOpen | null;
  /** The one shown when both are open. */
  active: SideChatKind;
  onActive: (kind: SideChatKind) => void;
  onClose: (kind: SideChatKind) => void;
  mode: SideChatMode;
  onMode: (mode: SideChatMode) => void;
  /** The right panel's lower part, while the panel is drawn with one; a docked chat waits unseen without it. */
  slot: HTMLElement | null;
  toast: (text: string) => void;
  /** The coach's prompt into the chat's message. */
  onInsert: (prompt: string) => void;
  onOpenFile?: (path: string) => void;
  /** A side chat's own session, drawn by the screen that owns the frame. */
  chat: (sessionId: string, options: { draft?: SideDraft; emptyState?: ReactNode; placeholder?: string }) => ReactNode;
};

const ICON: Record<SideChatKind, IconName> = { coach: "wand", btw: "ask" };
const TITLE: Record<SideChatKind, string> = { coach: "coach.title", btw: "btw.title" };

export function SideChats(props: SideChatsProps) {
  const { coach, btw, phone, mode, onMode, slot } = props;
  const kinds = (["coach", "btw"] as const).filter((kind) => (kind === "coach" ? coach : btw));
  const active: SideChatKind = kinds.includes(props.active) ? props.active : kinds[0] ?? "coach";
  const host = useMemo(() => {
    const node = document.createElement("div");
    node.className = "side-chat-bodies";
    return node;
  }, []);
  const restart = { coach: useRef<(() => void) | null>(null), btw: useRef<(() => void) | null>(null) };
  const frame = useRef<HTMLDivElement | null>(null);
  const shown = phone ? (mode === "full" ? "full" : "docked") : mode;

  // The control pressed to move the frame is drawn again in the new place; the keyboard goes back to it,
  // and a chat that was being typed in keeps its caret (Mount below).
  const refocus = useRef<string | null>(null);
  const place = (next: SideChatMode, focusOn: string) => {
    refocus.current = focusOn;
    onMode(next);
  };
  useEffect(() => {
    const key = refocus.current;
    if (!key) return;
    refocus.current = null;
    requestAnimationFrame(() => frame.current?.querySelector<HTMLElement>(`[data-side="${key}"]`)?.focus());
  }, [shown]);

  // A chat opened, or asked for again, takes the keyboard: the composer is where the question goes.
  const opened = `${coach?.raise ?? 0}:${btw?.ask ?? 0}:${active}`;
  useEffect(() => {
    if (!kinds.length) return;
    let tries = 0;
    let raf = 0;
    const seek = () => {
      const field = host.querySelector<HTMLElement>(`[data-side-chat="${active}"] .composer-field`);
      if (field && host.isConnected) {
        if (!host.contains(document.activeElement)) field.focus();
        return;
      }
      if (++tries < 120) raf = requestAnimationFrame(seek);
    };
    raf = requestAnimationFrame(seek);
    return () => cancelAnimationFrame(raf);
  }, [opened]);

  const closeActive = useCallback(() => props.onClose(active), [props.onClose, active]);
  const menu = (
    <OverflowMenu small className="coach-menu" label={t(active === "coach" ? "coach.menu" : "btw.menu")}
      items={active === "coach" ? [{ label: t("coach.restart"), icon: "reload", onSelect: () => restart.coach.current?.() }] : [{ label: t("btw.new"), icon: "plus", onSelect: () => restart.btw.current?.() }]} />
  );
  const bodies = createPortal(
    <>
      {coach && (
        <div className="side-chat-body" data-side-chat="coach" hidden={active !== "coach"}>
          <PromptCoach parentId={props.parentId} draft={coach.draft} phone={phone} toast={props.toast} onClose={() => props.onClose("coach")}
            onInsert={props.onInsert} onOpenFile={props.onOpenFile} restart={restart.coach} chat={(id) => props.chat(id, {})} />
        </div>
      )}
      {btw && (
        <div className="side-chat-body" data-side-chat="btw" hidden={active !== "btw"}>
          <SideQuestion parentId={props.parentId} question={btw.question} prefill={btw.prefill} ask={btw.ask} restart={restart.btw}
            chat={(id, options) => props.chat(id, { ...options, placeholder: t("btw.followup") })} />
        </div>
      )}
    </>,
    host,
  );
  if (!kinds.length) return bodies;

  const title = t(TITLE[active]);
  const head = (drag?: (event: ReactPointerEvent<HTMLDivElement>) => void) => (
    <Head kinds={kinds} active={active} onActive={props.onActive} title={title} menu={menu} drag={drag}>
      {(phone || shown !== "floating") && (
        <button type="button" className="iconbtn small" data-side="height" onClick={() => place(shown === "full" ? "docked" : "full", "height")}
          aria-label={t(shown === "full" ? "side.half" : "side.full")} title={t(shown === "full" ? "side.half" : "side.full")}>
          <Icon name={shown === "full" ? "shorter" : "taller"} size={16} />
        </button>
      )}
      {!phone && (
        <button type="button" className="iconbtn small" data-side="place" onClick={() => place(shown === "floating" ? "docked" : "floating", "place")}
          aria-label={t(shown === "floating" ? "side.dock" : "side.detach")} title={t(shown === "floating" ? "side.dock" : "side.detach")}>
          <Icon name={shown === "floating" ? "panel" : "detach"} size={16} />
        </button>
      )}
      {!phone && (
        <button type="button" className="iconbtn small" data-side="close" onClick={closeActive} aria-label={t("common.close")} title={t("common.close")}>
          <Icon name="close" size={16} />
        </button>
      )}
    </Head>
  );

  if (phone) {
    return (
      <>
        {bodies}
        <Sheet size="full" className={`side-chat-sheet ${shown === "full" ? "tall" : ""}`} ariaLabel={title} onClose={closeActive}
          head={<div ref={frame} className="side-chat-sheet-head">{head()}</div>}>
          <Mount node={host} className="side-chat-mount" />
        </Sheet>
      </>
    );
  }
  if (shown === "floating") {
    return <>{bodies}<Floating frame={frame} title={title} head={head} host={host} onEscape={closeActive} /></>;
  }
  return (
    <>
      {bodies}
      {slot && createPortal(
        <div ref={frame} className={`side-chat-docked ${shown === "full" ? "full" : ""}`} role="region" aria-label={title}>
          {head()}
          <Mount node={host} className="side-chat-mount" />
        </div>,
        slot,
      )}
    </>
  );
}

/** The frame's head: the chat's name, or a tab for each when both are open, then its menu and the controls. */
function Head({ kinds, active, onActive, title, menu, drag, children }: { kinds: readonly SideChatKind[]; active: SideChatKind; onActive: (kind: SideChatKind) => void; title: string; menu: ReactNode; drag?: (event: ReactPointerEvent<HTMLDivElement>) => void; children: ReactNode }) {
  return (
    <div className={`side-chat-head ${drag ? "movable" : ""}`} onPointerDown={drag} title={drag ? t("coach.drag") : undefined}>
      {kinds.length > 1 ? (
        <div className="side-chat-tabs grow" role="tablist" aria-label={t("helpers.group")}>
          {kinds.map((kind) => (
            <button key={kind} type="button" role="tab" aria-selected={kind === active} className={`side-chat-tab ${kind === active ? "on" : ""}`} onClick={() => onActive(kind)}>
              <Icon name={ICON[kind]} size={14} /><span className="truncate">{t(TITLE[kind])}</span>
            </button>
          ))}
        </div>
      ) : (
        <>
          <Icon name={ICON[active]} size={16} />
          <span className="side-chat-title grow truncate">{title}</span>
        </>
      )}
      {menu}
      {children}
    </div>
  );
}

/**
 * The window over the chat: moved by its head, resized by any edge or corner, kept inside the screen,
 * and left where and as large as the operator last had it. Escape closes the chat shown in it, through
 * the layer stack, so a menu or a sheet opened from inside it closes first, and the chat's own handlers
 * (the composer's palette) see a handled key and leave it alone.
 */
function Floating({ frame, title, head, host, onEscape }: { frame: MutableRefObject<HTMLDivElement | null>; title: string; head: (drag: (event: ReactPointerEvent<HTMLDivElement>) => void) => ReactNode; host: HTMLElement; onEscape: () => void }) {
  useLayer(onEscape);
  const viewport = () => ({ width: window.innerWidth, height: window.innerHeight });
  const [rect, setRect] = useState<Rect>(() => {
    const remembered = readRect();
    return remembered ? clampRect(remembered, viewport()) : defaultRect(viewport());
  });
  const rectNow = useRef(rect);
  rectNow.current = rect;
  useEffect(() => {
    const onResize = () => setRect((now) => clampRect(now, viewport()));
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
  }, []);
  const follow = (event: ReactPointerEvent<HTMLElement>, next: (start: Rect, dx: number, dy: number) => Rect) => {
    if (event.button !== 0) return;
    event.preventDefault();
    const start = rectNow.current;
    const from = { x: event.clientX, y: event.clientY };
    let last = start;
    const move = (e: PointerEvent) => {
      last = next(start, e.clientX - from.x, e.clientY - from.y);
      setRect(last);
    };
    const up = () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
      window.removeEventListener("pointercancel", up);
      document.body.classList.remove("side-chat-dragging");
      writeRect(last);
    };
    // While the pointer is down nothing under it (the chat's text, an iframe of a preview) takes it.
    document.body.classList.add("side-chat-dragging");
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
    window.addEventListener("pointercancel", up);
  };
  const drag = (event: ReactPointerEvent<HTMLDivElement>) => {
    if ((event.target as HTMLElement).closest("button, [role=tab], [role=menu]")) return;
    follow(event, (start, dx, dy) => moveRect(start, dx, dy, viewport()));
  };
  const resize = (edge: Edge) => (event: ReactPointerEvent<HTMLDivElement>) => follow(event, (start, dx, dy) => resizeRect(start, edge, dx, dy, viewport()));
  return createPortal(
    <div ref={frame} className="side-window" style={{ left: rect.x, top: rect.y, width: rect.width, height: rect.height }} role="dialog" aria-label={title}>
      {head(drag)}
      <Mount node={host} className="side-chat-mount" />
      {EDGES.map((edge) => <div key={edge} className={`side-resize ${edge}`} onPointerDown={resize(edge)} aria-hidden="true" />)}
    </div>,
    document.body,
  );
}

/** Where a moved node lost the keyboard, to give it back once the node stands in its new frame. */
const lostFocus = new WeakMap<HTMLElement, HTMLElement>();

/**
 * Hangs ``node`` inside this element while it is drawn. Taking a node out of the document takes the
 * keyboard from whatever in it held it; the element is remembered and focused again in the new place,
 * so a message being typed when the chat was detached is still being typed in the window.
 */
function Mount({ node, className }: { node: HTMLElement; className: string }) {
  const box = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const parent = box.current;
    if (!parent) return;
    parent.appendChild(node);
    const was = lostFocus.get(node);
    lostFocus.delete(node);
    if (was && node.contains(was)) was.focus({ preventScroll: true });
    return () => {
      const focused = document.activeElement;
      if (focused instanceof HTMLElement && node.contains(focused)) lostFocus.set(node, focused);
      if (node.parentNode === parent) parent.removeChild(node);
    };
  }, [node]);
  return <div ref={box} className={className} />;
}
