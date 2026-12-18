// A conversation that runs in a terminal and is shown here as well.
//
// `dae --remote-control` (or `/remote-control` in it) mirrors its own session into the app: the agent,
// its tools and the keys to its model stay on that computer, and the host keeps a copy it is sent. So
// this is not the remote chat of `remote.tsx`, whose agent runs on the host and only borrows the
// computer's hands. The conversation is drawn by the same screen; what differs is here: the line that
// says where it runs, the composer's place while nobody is there to read a message, the models the
// terminal offers, its list of tasks, and the marks of what came from the terminal.
//
// Away, the app is read-only on purpose. A message kept for later would reach an agent hours afterwards,
// in a folder that has moved on, so the field gives way to the command that brings the session back.

import { useEffect, useRef, useState } from "react";
import { api, type MirrorModel, type MirrorNotice, type MirrorTodo, type MirrorView, type RemoteBinding, type SessionDetail } from "./api";
import { CopyValue } from "./detailsparts";
import { effortWord } from "./effortselect";
import { useEvent } from "./events";
import { t } from "./i18n";
import { Icon } from "./icons";
import { shortFolder } from "./remote";
import { errorText } from "./ui";
import { MenuRow, Popover } from "./ui/primitives";
import "./mirror.css";

/** What the terminal says of itself, for a conversation that runs in one; nothing for every other. */
export function mirrorOf(detail: Pick<SessionDetail, "mirror"> | null | undefined): MirrorView | null {
  return detail?.mirror ?? null;
}

/**
 * The header's line: the computer, the folder, and whether the terminal is there. While a turn is at
 * work its own line stands beside this one and proves the terminal is there, so this one keeps to the
 * computer's name: whole, the two cut each other down to single letters.
 */
export function MirrorHead({ b, mirror, working = false }: { b: RemoteBinding; mirror: MirrorView; working?: boolean }) {
  const brief = working && mirror.state === "online";
  const state = t(`mirror.state.${mirror.state}`);
  return (
    <span className="remote-head mirror-head" data-mirror-state={mirror.state} data-remote-state={mirror.state === "online" ? "connected" : mirror.state} title={t("mirror.head.title", { device: b.device_name, folder: b.cwd })}>
      <Icon name="terminal" size={13} />
      <span className="truncate remote-device">{b.device_name}</span>
      {!brief && <><span className="sep">·</span><span className="truncate remote-folder">{shortFolder(b.cwd)}</span></>}
      <span className="remote-state" role="status" aria-label={state}><span className="remote-dot" aria-hidden />{!brief && state}</span>
    </span>
  );
}

/** A word safe to paste into a shell as it stands, which a session's id is; anything else is quoted. */
function shellWord(word: string): string {
  return /^[\w.:@%+=,/-]+$/.test(word) ? word : `'${word.replace(/'/g, `'\\''`)}'`;
}

/** The command that brings the session back, run in its folder. */
export function resumeCommand(mirror: Pick<MirrorView, "resume">): string {
  return `dae --resume ${shellWord(mirror.resume)} --remote-control`;
}

/**
 * The composer's place while the terminal is away. Reconnecting says only that: the client comes back by
 * itself. Closed, it says what brings the session back, and where to type it.
 */
export function MirrorAway({ b, mirror, toast }: { b: RemoteBinding; mirror: MirrorView; toast: (text: string) => void }) {
  const closed = mirror.state === "offline";
  return (
    <div className="composer mirror-away" role="status" data-mirror-away={mirror.state}>
      <div className="mirror-away-box">
        <Icon name="terminal" size={16} />
        <span className="mirror-away-text">
          <b>{t(closed ? "mirror.away.title" : "mirror.away.reconnecting", { device: b.device_name })}</b>
          <span>{t(closed ? "mirror.away.sub" : "mirror.away.reconnecting.sub", { folder: shortFolder(b.cwd) })}</span>
          {closed && <CopyValue value={resumeCommand(mirror)} shown={resumeCommand(mirror)} toast={toast} data={{ action: "copy-resume" }} />}
        </span>
      </div>
    </div>
  );
}

/** The agent's list of tasks, over the field: what it is on now and how many are done; opened, all of them. */
export function MirrorTasks({ todos }: { todos: readonly MirrorTodo[] }) {
  const [open, setOpen] = useState(false);
  if (!todos.length || todos.every((todo) => todo.status === "done")) return null;
  const now = todos.find((todo) => todo.status === "active") ?? todos.find((todo) => todo.status === "pending");
  return (
    <div className={`mirror-tasks ${open ? "open" : ""}`} role="region" aria-label={t("mirror.tasks")}>
      {open && (
        <ul className="mirror-tasks-list">
          {todos.map((todo, i) => (
            <li key={i} data-task-status={todo.status}>
              <Icon name={todo.status === "done" ? "check" : todo.status === "active" ? "play" : "dot"} size={14} />
              <span>{todo.text}</span>
            </li>
          ))}
        </ul>
      )}
      <button type="button" className="mirror-tasks-line" aria-expanded={open} onClick={() => setOpen((o) => !o)}>
        <Icon name="list" size={16} />
        <span className="mirror-tasks-now truncate">{now?.text}</span>
        <span className="mirror-tasks-count num">{todos.filter((todo) => todo.status === "done").length}/{todos.length}</span>
        <span className="mirror-tasks-chev" aria-hidden><Icon name="chevron" size={14} /></span>
      </button>
    </div>
  );
}

/** A line the terminal wrote into its own conversation: a notice of the agent's, not words of anybody's. */
export function MirrorNoticeLine({ notice }: { notice: MirrorNotice }) {
  return (
    <div className="mirror-notice" data-level={notice.level} role="status">
      <Icon name={notice.level === "info" ? "terminal" : "alert"} size={14} />
      <span>{notice.text}</span>
    </div>
  );
}

/** The mark over a message typed at the keyboard, the counterpart of the terminal's "from the app". */
export function FromTerminal() {
  return <span className="msg-origin msg-terminal" data-from-terminal=""><Icon name="terminal" size={12} />{t("mirror.from.terminal")}</span>;
}

/**
 * The model the terminal answers with, and the terminal's own list to choose from: the host's presets are
 * models this session cannot reach. The list is asked for when it is opened, since it is the terminal
 * that has it.
 */
export function MirrorModelSelect({ sessionId, mirror, open, onOpenChange, onChoose }: {
  sessionId: string;
  mirror: MirrorView;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onChoose: (model: string, effort: string) => void;
}) {
  const trigger = useRef<HTMLButtonElement>(null);
  const [models, setModels] = useState<MirrorModel[] | null>(null);
  const [failed, setFailed] = useState("");
  useEffect(() => {
    if (!open) return;
    let gone = false;
    setFailed("");
    api.get<{ models: MirrorModel[] }>(`/api/sessions/${sessionId}/mirror/models`)
      .then((answer) => { if (!gone) setModels(answer.models); })
      .catch((e) => { if (!gone) setFailed(errorText(e)); });
    return () => { gone = true; };
  }, [open, sessionId]);
  const current = models?.find((model) => model.id === mirror.model);
  // The level that stays when the model changes: the one in use where the new model has it, else its own.
  const effortFor = (model: MirrorModel) => (model.efforts?.includes(mirror.effort) ? mirror.effort : model.default ?? "");
  const pick = (model: string, effort: string) => { onOpenChange(false); onChoose(model, effort); };
  return (
    <>
      <button ref={trigger} type="button" className={`model-select ${open ? "on" : ""}`} onClick={() => onOpenChange(!open)} title={`${mirror.model_label} — ${t("composer.model.title")}`}
        aria-label={t("session.model.for")} aria-haspopup="dialog" aria-expanded={open}>
        <span className="model-label truncate">{mirror.model_label}</span>
        {mirror.effort && <span className="model-effort">{effortWord(mirror.effort, true)}</span>}
        <Icon name="chevron" size={14} />
      </button>
      {open && (
        <Popover anchor={trigger.current} onClose={() => onOpenChange(false)} className="mirror-models" align="end" width={300} label={t("session.model.for")}>
          <div className="menu-group" role="presentation">{t("mirror.models")}</div>
          {failed ? <p className="mirror-models-note" role="alert">{failed}</p> : !models ? <p className="mirror-models-note">{t("common.loading")}</p> : null}
          {!failed && models?.map((model) => (
            <MenuRow key={model.id} role="menuitemradio" label={model.label || model.id} checked={model.id === mirror.model} data={{ model: model.id }} onSelect={() => pick(model.id, effortFor(model))} />
          ))}
          {!failed && !!current?.efforts?.length && <>
            <div className="menu-group" role="presentation">{t("mirror.effort")}</div>
            {current.efforts.map((level) => (
              <MenuRow key={level} role="menuitemradio" label={effortWord(level, true)} checked={level === mirror.effort} data={{ effort: level }} onSelect={() => pick(current.id, level)} />
            ))}
          </>}
        </Popover>
      )}
    </>
  );
}

/** Say it when a request open on this screen was settled at the keyboard: the card leaves either way, and
 *  without a word it reads as though nobody had answered. */
export function useAnsweredInTerminal(sessionId: string, toast: (text: string) => void): void {
  useEvent(["permission.resolved", "ask.answered"], (event) => {
    if (event.session_id === sessionId && event.payload.via === "terminal") toast(t("mirror.answered.terminal"));
  }, [sessionId, toast]);
}
