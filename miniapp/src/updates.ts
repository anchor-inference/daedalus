// The desktop application's own updates, as the launcher beside the server reports them.
//
// One state for the whole page: the sidebar's button, the update dialog and Settings → About read the
// same answer, so a check started in Settings lights the sidebar and a download started in the dialog
// shows its progress in Settings as well. Each of them polling on its own would have asked the
// launcher three times over and could show three different answers for a few seconds.

import { useSyncExternalStore } from "react";
import { ApiError, api } from "./api";
import { t } from "./i18n";

export type LauncherDownload = { state: "idle" | "running" | "done" | "failed"; done: number; total: number; error: string; ready: boolean };
export type LauncherUpgrade = { from: string; to: string; url: string; command?: string; package: string };
export type LauncherChannel = "stable" | "beta";

export const CODE_STEPS = ["download", "environment", "app", "restart"] as const;
export type CodeStep = (typeof CODE_STEPS)[number] | "";

/** The line a running code update shows: which of the steps it is on, and for how long. Without a
 *  step (an older launcher) it is the general line it always was. */
export function codeStepLine(update: { step?: CodeStep; step_at?: string } | undefined, now = Date.now(), short = false): string {
  const step = update?.step;
  if (!step) return t("update.code.updating");
  const started = update?.step_at ? Date.parse(update.step_at) : NaN;
  const minutes = Number.isFinite(started) ? Math.max(0, Math.floor((now - started) / 60_000)) : -1;
  const at = { n: CODE_STEPS.indexOf(step) + 1, total: CODE_STEPS.length };
  // The short form is for the update screen, whose list already names the step.
  const line = short ? t("update.code.step.of", at) : t("update.code.step", { ...at, what: t(`update.code.step.${step}`) });
  return minutes >= 1 ? `${line} · ${t("update.code.step.minutes", { n: minutes })}` : line;
}
export type LauncherCodeOffer = { commit: string; short: string; at: string; subject: string; url: string; commits: { commit: string; subject: string }[]; more: boolean };
/** The update channel of a native installation (desktop/channel.go): on Beta the agent's code follows
 *  main without a release; `update` is how the launcher's last update of the code ended. */
export type LauncherCode = {
  channel: LauncherChannel;
  current: { commit: string; short: string; at: string } | null;
  offer: LauncherCodeOffer | null;
  checked_at: string;
  error: string;
  /** `step` is the part of a running update under way, from `step_at` (desktop/app.go codeStep); empty
   *  from a launcher older than the steps. */
  update: { state: "idle" | "running" | "done" | "failed"; error: string; at: string; step?: CodeStep; step_at?: string };
};
export type LauncherState = {
  connected: boolean;
  /** The installation runs natively; a Docker stack updates with its images and has no channel. */
  native?: boolean;
  /** Absent from a launcher older than the channel, which then is not offered. */
  code?: LauncherCode | null;
  version?: string;
  upgrade?: LauncherUpgrade | null;
  installable?: boolean;
  checked_at?: string;
  error?: string;
  download?: LauncherDownload;
  /** The launcher predates downloading ahead (0.15.1 and older): its upgrade fetches the release
   *  itself after the window has closed, so the dialog offers to install straight away. */
  direct?: boolean;
};

/** What the dialog offers, derived from the launcher's answer alone so it can be tested without a page.
 *
 *  - `none`: nothing to offer (no launcher, or up to date);
 *  - `release`: this copy cannot replace itself (an AppImage or a system package): the new installer is
 *    downloaded from the release page;
 *  - `elsewhere`: the update is installed from the desktop window on the computer the agent runs on,
 *    not from this browser;
 *  - `direct`: a launcher too old to download ahead, which installs in one step;
 *  - `download`, `downloading`, `ready`, `failed`: the in-app flow. */
export type UpdateStage = "none" | "release" | "elsewhere" | "direct" | "download" | "downloading" | "ready" | "failed";

export function updateStage(state: LauncherState | null): UpdateStage {
  if (!state?.connected || !state.upgrade) return "none";
  if (state.upgrade.package) return "release";
  if (!state.installable) return "elsewhere";
  if (state.direct) return "direct";
  const download = state.download;
  if (download?.ready) return "ready";
  if (download?.state === "running") return "downloading";
  if (download?.state === "failed") return "failed";
  return "download";
}

/** What the channel part of the card shows, from the launcher's answer alone:
 *
 *  - `none`: no launcher, or one older than the channel;
 *  - `docker`: a Docker stack, which updates with its images: explained, no switch;
 *  - `stable`: releases only, nothing more to say;
 *  - `updating`: the launcher is moving the code, and the app is about to go away and come back;
 *  - `offer`: main has a commit the code was never moved to;
 *  - `error`: the last look at main failed, and why;
 *  - `latest`: on Beta and level with main. */
export type CodeStage = "none" | "docker" | "stable" | "updating" | "offer" | "error" | "latest";

export function codeStage(state: LauncherState | null): CodeStage {
  const code = state?.connected ? state.code : null;
  if (!code) return "none";
  if (!state?.native) return "docker";
  if (code.update.state === "running") return "updating";
  if (code.channel !== "beta") return "stable";
  if (code.offer) return "offer";
  if (code.error) return "error";
  return "latest";
}

/** A commit of main as the card names it: "main @ 3f2a1bc". */
export function codeVersion(short: string | undefined | null): string {
  return t("update.code.version", { sha: (short ?? "").slice(0, 7) });
}

/** A release tag as a person reads it: "desktop-v0.15.2" is "0.15.2". */
export function releaseVersion(tag: string | undefined | null): string {
  return (tag ?? "").replace(/^desktop-v/, "").replace(/^v/, "");
}

/** "120 / 222 MB": both sides in whole megabytes, the unit once, since the two always share it. */
export function downloadProgress(done: number, total: number): string {
  const mb = (n: number) => Math.round(Math.max(0, n) / (1 << 20));
  return t("update.progress", { done: mb(done), total: mb(total) });
}

/** The share of the download that has arrived, 0 to 1; 0 while the size is not known yet. */
export function downloadFraction(download: LauncherDownload | undefined): number {
  if (!download || download.total <= 0) return 0;
  return Math.min(1, Math.max(0, download.done / download.total));
}

const RECHECK_MS = 30 * 60 * 1000;
const PROGRESS_MS = 1000;

let state: LauncherState | null = null;
let dialogOpen = false;
let checking = false;
const listeners = new Set<() => void>();
let snapshot: { state: LauncherState | null; dialogOpen: boolean; checking: boolean } = { state, dialogOpen, checking };

function emit(): void {
  snapshot = { state, dialogOpen, checking };
  for (const listener of listeners) listener();
}

let progressTimer: number | undefined;

/** Takes an answer in; while a download runs, asks again in a second so the bar moves without anyone
 *  holding a timer of their own. */
function accept(next: LauncherState, fromWrite = false): void {
  // A server answering with something else must not wipe what is known. After a write the state is
  // read once more; a read is never retried from here, or a bad answer would ask again in a loop.
  if (typeof next?.connected !== "boolean") {
    if (fromWrite) void refreshLauncher();
    return;
  }
  const wasUpdating = state?.code?.update.state === "running";
  state = next;
  window.clearTimeout(progressTimer);
  if (next.download?.state === "running") progressTimer = window.setTimeout(() => void refreshLauncher(), PROGRESS_MS);
  const updating = next.code?.update.state === "running";
  if (updating) watchCode();
  emit();
  // The update this page watched has finished and the server is back on the new code — with a new
  // app built from it. This page is still the old app: left in place it would talk to the new host
  // in the old app's words, the very mismatch the build exists to prevent. After a failure the
  // version from before is back and so is its app, so nothing needs loading.
  if (wasUpdating && next.code?.update.state === "done") reloadApp();
}

let reloadApp = (): void => window.location.reload();

/** For the tests: what a finished update does to the page instead of reloading it. */
export function onCodeUpdated(handler: () => void): void {
  reloadApp = handler;
}

const CODE_MS = 3000;
let watchingCode = false;

/** While the launcher updates the code, asks again every few seconds. The server goes away for
 *  minutes in the middle of it and every read then fails; the last answer ("running") stands, and
 *  the asking goes on until the server is back and the launcher says how the update ended. */
function watchCode(): void {
  if (watchingCode) return;
  watchingCode = true;
  const tick = async () => {
    await refreshLauncher();
    if (state?.code?.update.state === "running") window.setTimeout(() => void tick(), CODE_MS);
    else watchingCode = false;
  };
  window.setTimeout(() => void tick(), CODE_MS);
}

export async function refreshLauncher(): Promise<void> {
  try {
    accept(await api.get<LauncherState>("/api/system/launcher"));
  } catch {
    // An older server without the route, or one that is restarting: the last answer stands, and the
    // next focus or the half-hourly check asks again.
  }
}

/** Asks the launcher to look for a release now. Throws the server's reason so the caller can show it. */
export async function checkLauncher(): Promise<void> {
  checking = true;
  emit();
  try {
    accept(await api.post<LauncherState>("/api/system/launcher/check"), true);
  } finally {
    checking = false;
    emit();
  }
}

/** Starts the background download and verification; the progress arrives through the state. */
export async function startDownload(): Promise<void> {
  accept(await api.post<LauncherState>("/api/system/launcher/download"), true);
}

/** Switches the update channel; on Beta the answer already carries the launcher's first look at main. */
export async function setChannel(channel: LauncherChannel): Promise<void> {
  accept(await api.post<LauncherState>("/api/system/launcher/channel", { channel }), true);
}

/** Asks the launcher to move the code to main's newest commit. The answer only says it began: the
 *  launcher stops this server for the update, so the outcome is read afterwards (watchCode). */
export async function startCodeUpdate(): Promise<void> {
  await api.post<{ started: boolean }>("/api/system/launcher/update-code");
  // The launcher has claimed the update by the time it answers. Said here as well, because the next
  // read may already find the server gone, and the watch must not take the last answer from before
  // ("idle") for the end of an update it never saw begin.
  if (state?.code) {
    state = { ...state, code: { ...state.code, update: { state: "running", error: "", at: "" } } };
    emit();
  }
  watchCode();
  await refreshLauncher();
}

/** Hands the install to the launcher. The desktop window closes by itself within seconds after this. */
export async function startInstall(): Promise<void> {
  await api.post<{ started: boolean }>("/api/system/launcher/install");
}

/** The reason a refusal gives, or a generic sentence when it gave none a person can read. */
export function failureText(error: unknown): string {
  if (error instanceof ApiError && error.message) return error.message;
  return t("update.failed.generic");
}

export function openUpdate(): void {
  dialogOpen = true;
  emit();
}

export function closeUpdate(): void {
  dialogOpen = false;
  emit();
}

let started = false;

/** The first reader starts the checks: once now, every half hour, and whenever the window comes back,
 *  which is when an operator who left it open overnight looks at it again. */
function start(): void {
  if (started) return;
  started = true;
  void refreshLauncher().then(async () => {
    // The launcher's own background check starts after the window opens. Reading its status only
    // once here left the app's update button unaware of a release until focus or the next poll.
    if (!state?.connected) return;
    const checked = Date.parse(state.checked_at || "");
    if (Number.isFinite(checked) && Date.now() - checked < RECHECK_MS) return;
    try {
      await checkLauncher();
    } catch {
      await refreshLauncher();
    }
  });
  window.setInterval(() => void refreshLauncher(), RECHECK_MS);
  window.addEventListener("focus", () => void refreshLauncher());
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  start();
  return () => listeners.delete(listener);
}

export function useUpdates(): { state: LauncherState | null; dialogOpen: boolean; checking: boolean } {
  return useSyncExternalStore(subscribe, () => snapshot, () => snapshot);
}
