// Thin client for the Daedalus API. Authenticates with Telegram initData when running
// inside Telegram, or with ?token=... for a browser session.

import type { ImportedOrigin, MessageImport } from "./imports/model";
import type { DeskBridge, QuickBridge } from "./quick/bridge";
import type { NavConfig } from "./navconfig";
import { routed } from "./visit";

declare global {
  interface Window {
    Telegram?: {
      WebApp?: {
        initData: string;
        initDataUnsafe?: { start_param?: string; user?: { language_code?: string } };
        themeParams: Record<string, string>;
        colorScheme: "light" | "dark";
        ready: () => void;
        expand: () => void;
        onEvent: (event: string, cb: () => void) => void;
        offEvent?: (event: string, cb: () => void) => void;
        setHeaderColor?: (color: string) => void;
        setBackgroundColor?: (color: string) => void;
        platform?: string;
        isExpanded?: boolean;
        showConfirm?: (text: string, cb: (ok: boolean) => void) => void;
        isVersionAtLeast?: (v: string) => boolean;
        disableVerticalSwipes?: () => void;
        enableVerticalSwipes?: () => void;
        enableClosingConfirmation?: () => void;
        disableClosingConfirmation?: () => void;
        openLink?: (url: string) => void;
        BackButton?: { show: () => void; hide: () => void; onClick: (cb: () => void) => void; offClick: (cb: () => void) => void };
        HapticFeedback?: { impactOccurred: (style: string) => void; notificationOccurred: (t: string) => void };
      };
    };
    /** What the desktop window binds into the page. Absent in a browser and inside Telegram. */
    daedalus?: {
      pet?: (enabled: boolean) => Promise<boolean>;
      petState?: (state: { state: string; reduced: boolean }) => void;
      onPetHidden?: (callback: () => void) => () => void;
      /** Open the platform's folder chooser; resolves to the path, or null when the operator cancelled. */
      pickFolder?: () => Promise<string | null>;
      /** Ask the launcher for a link that signs this window in; the window then navigates through it. */
      signIn?: () => void;
      /** Hear why the launcher could not mint that link. Returns the unsubscribe. */
      onSignInFailed?: (callback: (message: string) => void) => () => void;
      /** Show a path the host has already confined in the system's file manager: a folder opens, a
       *  file is selected in its folder. Resolves to an error message, or an empty string. */
      reveal?: (path: string) => Promise<string>;
      /** Set by the desktop launcher's own window, so the page can say which kind of window it is in. */
      window?: boolean;
      /** The shortcuts' settings and the tray's status, for the app in the main window. */
      desk?: DeskBridge;
      /** The Quick window, Chat's and Drop's: hide, grow, open a conversation in the main window, take an appshot, read the clipboard. */
      quick?: QuickBridge;
    };
  }
}

const tg = () => window.Telegram?.WebApp;
let memoryToken: string | null = null;
const query = new URLSearchParams(window.location.search);
const tokenFromQuery = query.get("token");
if (tokenFromQuery) {
  try {
    sessionStorage.setItem("daedalus_token", tokenFromQuery);
  } catch {
    /* a webview without site data: the token lives in memory for this load only */
    memoryToken = tokenFromQuery;
  }
  // The token is the credential: it must not stay in the address bar, the history or a Referer;
  // the other parameters stay.
  query.delete("token");
  const rest = query.toString();
  try {
    window.history.replaceState(null, "", window.location.pathname + (rest ? `?${rest}` : "") + window.location.hash);
  } catch {
    /* ignore */
  }
}

export function storedToken(): string | null {
  try {
    return sessionStorage.getItem("daedalus_token") ?? memoryToken;
  } catch {
    return memoryToken;
  }
}

// The extension's side panel frames the app at /app/panel and signs in with a credential of its own,
// which reaches it from the extension in the bridge's handshake, never in the address. In that mode
// every request carries it, goes to the panel's door (`/api/panel/...`, the operator's own routes
// behind it for the conversations the panel may open) and carries no cookie: the frame stays exactly
// as able as the panel token, whoever is signed in to the app in that Chrome.
let panelToken: string | null = null;
let panelRefresh: (() => Promise<string | null>) | null = null;

/** Puts the app in the side panel's mode; `refresh` asks the extension for a newer credential when
 *  the one in hand stops working. */
export function setPanelCredential(token: string, refresh: () => Promise<string | null>): void {
  panelToken = token;
  panelRefresh = refresh;
}

export function inPanel(): boolean {
  return panelToken !== null;
}

/** An operator's route as the panel reaches it: the conversations and the model list move behind the
 *  panel's door; anything else is left as it is and is refused there, as it should be. */
export function panelPath(path: string): string {
  if (panelToken === null) return path;
  if (path === "/api/settings") return "/api/panel/settings";
  // Dictation before a conversation exists: the app's start page path, through the panel's door.
  if (path === "/api/asr" || path === "/api/transcribe" || path.startsWith("/api/transcribe/")) return "/api/panel" + path.slice(4);
  if (path === "/api/sessions" || path.startsWith("/api/sessions/") || path.startsWith("/api/sessions?")) return "/api/panel" + path.slice(4);
  // A conversation's side questions: the Questions list asks by query, the panel's door by path.
  const asked = /^\/api\/questions\?session=([^&]+)$/.exec(path);
  if (asked) return `/api/panel/sessions/${asked[1]}/questions`;
  return path;
}

function authHeaders(): Record<string, string> {
  if (panelToken !== null) return { Authorization: `Panel ${panelToken}` };
  const initData = tg()?.initData;
  if (initData) return { Authorization: `tma ${initData}` };
  const token = storedToken();
  return token ? { "X-Daedalus-Token": token } : {};
}

export class ApiError extends Error {
  /** `data` is the error body as the host sent it: some refusals carry fields beside `detail`, such as
   *  the `code`, `running` and `cap` of a terminal refused at the machine's cap. `bare` says the host
   *  gave no reason of its own, only the status: the message is then HTTP's stock phrase ("Not
   *  Found"), which is no sentence for the operator, and `errorText` says it in their language. */
  constructor(public status: number, message: string, public data: Record<string, unknown> = {}, public bare = false) {
    super(message);
  }
}

// What a server says when it has nothing to say: Starlette's default detail is the status's phrase,
// and a request to a path no route serves comes back as exactly `{"detail": "Not Found"}`. Shown as it
// stands, that was the whole toast when the schedule card called routes that had moved.
const STOCK_PHRASES: Record<number, string[]> = {
  400: ["Bad Request"], 401: ["Unauthorized"], 403: ["Forbidden"], 404: ["Not Found"], 405: ["Method Not Allowed"],
  409: ["Conflict"], 410: ["Gone"], 413: ["Payload Too Large", "Request Entity Too Large", "Content Too Large"],
  422: ["Unprocessable Entity", "Unprocessable Content"], 429: ["Too Many Requests"],
  500: ["Internal Server Error"], 502: ["Bad Gateway"], 503: ["Service Unavailable"], 504: ["Gateway Timeout"],
};

/** Whether ``said`` is only the status's own phrase, or nothing. */
function stockReason(status: number, said: string): boolean {
  const phrase = said.trim().toLowerCase();
  return !phrase || (STOCK_PHRASES[status] ?? []).some((stock) => stock.toLowerCase() === phrase);
}

/** The host's reason, wherever the error body keeps it: a string `detail`, FastAPI's list of field
 *  errors, or a refusal object such as a revision conflict's `{reason, current_revision}`, whose text
 *  used to be dropped for "Request failed (409)". */
function reasonOf(detail: unknown): string {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) return detail.map((d: any) => (d && d.msg ? `${(d.loc ?? []).slice(-1)[0] ?? ""}: ${d.msg}` : JSON.stringify(d))).join("; ");
  if (detail && typeof detail === "object") {
    const said = (detail as Record<string, unknown>).reason ?? (detail as Record<string, unknown>).message ?? (detail as Record<string, unknown>).detail;
    if (typeof said === "string") return said;
  }
  return "";
}

async function archiveError(response: Response): Promise<ApiError> {
  let detail: unknown = response.statusText;
  let data: Record<string, unknown> = {};
  try {
    const parsed = await response.json();
    if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) data = parsed;
    detail = parsed?.detail ?? detail;
  } catch { /* a proxy may return plain text */ }
  const said = reasonOf(detail);
  const bare = stockReason(response.status, said);
  const message = said && !bare ? said : response.status >= 500
    ? `Server unavailable (${response.status})` : `Request failed (${response.status})`;
  return new ApiError(response.status, message, data, bare);
}

/** A request with the caller's credential, in whichever mode the app runs. An `<img src>` carries no
 *  header, so what the side panel shows is read through here and drawn from a blob: its frame has no
 *  cookie and must not get one. These go to `/api/`, which the app's service worker leaves alone, so
 *  the header reaches the host as sent. */
async function authedFetch(path: string, init: RequestInit = {}): Promise<Response> {
  const send = () => fetch(panelPath(path), {
    ...init,
    headers: { ...init.headers, ...authHeaders() },
    ...(panelToken !== null ? { credentials: "omit" as const } : {}),
  });
  let response = await send();
  if (response.status === 401 && panelToken !== null && panelRefresh) {
    // The credential lapsed or was replaced while the panel stayed open: the extension may hold a
    // newer one, handed over its relay since.
    const fresh = await panelRefresh().catch(() => null);
    if (fresh && fresh !== panelToken) {
      panelToken = fresh;
      response = await send();
    }
  }
  return response;
}

async function call<T>(method: string, path: string, body?: unknown, responseType: "json" | "text" = "json"): Promise<T> {
  const response = await authedFetch(path, { method, headers: { "Content-Type": "application/json" }, body: body === undefined ? undefined : JSON.stringify(body) });
  if (!response.ok) {
    let detail: unknown = response.statusText;
    let data: Record<string, unknown> = {};
    try {
      const parsed = await response.json();
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) data = parsed;
      detail = parsed?.detail ?? detail;
    } catch {
      /* ignore */
    }
    const said = reasonOf(detail);
    const bare = stockReason(response.status, said);
    const text = said && !bare ? said : response.status >= 500 ? `Server unavailable (${response.status})` : `Request failed (${response.status})`;
    throw new ApiError(response.status, text, data, bare);
  }
  return (responseType === "text" ? await response.text() : await response.json()) as T;
}

/** A message with its files, sent with progress.
 *
 *  `fetch` reports nothing until the whole body is out, and a large video takes minutes: the send
 *  looked stuck and then failed with nothing on screen. XHR's upload progress says how far it is.
 *  A proxy's size refusal comes back as HTML, not the host's JSON, so the status alone is kept (413);
 *  a dropped connection is reported as `fetch` would, so every caller reads it the same way. */
function upload<T>(path: string, form: FormData, onProgress?: (fraction: number) => void): Promise<T> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", panelPath(path));
    for (const [name, value] of Object.entries(authHeaders())) xhr.setRequestHeader(name, value);
    if (onProgress) xhr.upload.onprogress = (event) => event.lengthComputable && onProgress(event.loaded / event.total);
    xhr.onerror = () => reject(new TypeError("Failed to fetch"));
    xhr.onload = () => {
      let parsed: any = null;
      try {
        parsed = JSON.parse(xhr.responseText);
      } catch {
        /* a proxy's HTML page */
      }
      if (xhr.status >= 200 && xhr.status < 300) return resolve(parsed as T);
      const said = reasonOf(parsed?.detail);
      const bare = stockReason(xhr.status, said);
      reject(new ApiError(xhr.status, said && !bare ? said : `Request failed (${xhr.status})`, parsed && typeof parsed === "object" ? parsed : {}, bare));
    };
    xhr.send(form);
  });
}

export const api = {
  get: <T>(path: string) => call<T>("GET", path),
  getText: (path: string) => call<string>("GET", path, undefined, "text"),
  post: <T>(path: string, body?: unknown) => call<T>("POST", path, body),
  put: <T>(path: string, body?: unknown) => call<T>("PUT", path, body),
  patch: <T>(path: string, body?: unknown) => call<T>("PATCH", path, body),
  delete: <T>(path: string) => call<T>("DELETE", path),
  request: <T>(method: string, path: string, body?: unknown) => call<T>(method, path, body),
  archiveUpload: async <T>(file: File): Promise<T> => {
    const response = await fetch("/api/import/archive", { method: "POST", headers: authHeaders(), body: file });
    if (!response.ok) throw await archiveError(response);
    return await response.json() as T;
  },
  archiveDownload: async (artifactId: string): Promise<Blob> => {
    const response = await fetch(`/api/import/archive/${encodeURIComponent(artifactId)}`, { headers: authHeaders() });
    if (!response.ok) throw await archiveError(response);
    return await response.blob();
  },
  streamUrl: (sessionId: string) => panelPath(`/api/sessions/${sessionId}/stream`),
  downloadUrl: (sessionId: string, path: string) => {
    const token = storedToken();
    return routed(`/api/sessions/${sessionId}/download?path=${encodeURIComponent(path)}${token ? `&token=${encodeURIComponent(token)}` : ""}`);
  },
  authHeaders,
  fetch: authedFetch,
  upload,
  /** A workspace file as a blob URL: <img>/<iframe> cannot send the auth header, so the bytes are fetched here. */
  fetchBlob: async (sessionId: string, path: string): Promise<{ url: string; type: string; size: number }> => {
    const res = await fetch(`/api/sessions/${sessionId}/download?path=${encodeURIComponent(path)}`, { headers: authHeaders() });
    if (!res.ok) throw new ApiError(res.status, res.status === 404 ? "no such file" : `could not load the file (${res.status})`);
    const blob = await res.blob();
    return { url: URL.createObjectURL(blob), type: blob.type, size: blob.size };
  },
  /**
   * A single-use pass for one terminal's WebSocket. A browser cannot put the auth header on a
   * WebSocket, and inside Telegram there is no cookie, so the socket is opened with this instead.
   */
  terminalTicket: (id: string, readOnly: boolean) =>
    call<{ ticket: string; expires_in: number }>("POST", `/api/terminals/${encodeURIComponent(id)}/ticket`, { read_only: readOnly }),
  /** A single-use pass for one browser group's live view (`/ws/browsers/{group}`), as for a terminal. */
  browserTicket: (group: string, tier: "live" | "thumb", readOnly: boolean) =>
    call<{ ticket: string; expires_in: number }>("POST", `/api/browsers/${encodeURIComponent(group)}/ticket`, { tier, read_only: readOnly }),
  /** A recorded keyframe as a blob URL: an <img> cannot send the auth header. The caller revokes it. */
  browserFrame: async (group: string, no: number): Promise<string> => {
    const res = await fetch(`/api/browsers/${encodeURIComponent(group)}/frames/${no}`, { headers: authHeaders() });
    if (!res.ok) throw new ApiError(res.status, res.status === 404 ? "no such keyframe" : `could not load the keyframe (${res.status})`);
    return URL.createObjectURL(await res.blob());
  },
  /**
   * A sharp frame of the part of the page the take-over view is zoomed into, as a blob URL: the browser
   * draws that part again at `scale` picture pixels per CSS pixel. The caller revokes it.
   */
  browserStill: async (group: string, body: { tab_id: string; x: number; y: number; w: number; h: number; scale: number }): Promise<string> => {
    const res = await fetch(`/api/browsers/${encodeURIComponent(group)}/still`, { method: "POST", headers: { ...authHeaders(), "Content-Type": "application/json" }, body: JSON.stringify(body) });
    if (!res.ok) throw new ApiError(res.status, `could not take a sharp frame (${res.status})`);
    return URL.createObjectURL(await res.blob());
  },
  /** A new terminal. At the machine's cap the host answers 409 `over_cap`; `confirm` is the operator's "open it anyway". */
  createTerminal: (body: TerminalCreate) => call<TerminalView>("POST", "/api/terminals", body),
  terminal: (id: string) => call<TerminalView>("GET", `/api/terminals/${encodeURIComponent(id)}`),
  /** Ends the process (hang-up, then kill, the whole group). The row stays, as an exited terminal. */
  killTerminal: (id: string) => call<TerminalView>("POST", `/api/terminals/${encodeURIComponent(id)}/kill`, {}),
  /** The same command in the same place under a new id; the old row stays as it ended. */
  /** Starts the same program for the same owner as a new terminal; ``sandbox`` switches the sandbox
   * on or off, and leaving it out keeps what the terminal had. */
  restartTerminal: (id: string, sandbox?: boolean) => call<TerminalView>("POST", `/api/terminals/${encodeURIComponent(id)}/restart`, sandbox === undefined ? {} : { sandbox }),
  /** The commands the terminal's shell reported, oldest first; with `output`, the text each one printed. 501 when its program reports none. */
  terminalCommands: (id: string, last: number, output: boolean) =>
    call<{ commands: TerminalCommand[] }>("GET", `/api/terminals/${encodeURIComponent(id)}/commands?last=${last}&output=${output ? 1 : 0}`),
  /** A name of the operator's own; an empty one gives the terminal back the title its program sets. */
  renameTerminal: (id: string, title: string) => call<TerminalView>("PATCH", `/api/terminals/${encodeURIComponent(id)}`, { title }),
  /** Takes the keyboard (`human`: an agent's writes wait) or gives it back (`auto`: they go in at once). */
  terminalKeyboard: (id: string, owner: "auto" | "human") => call<unknown>("POST", `/api/terminals/${encodeURIComponent(id)}/keyboard`, { owner }),
  /** Forgets an exited or lost terminal; refused (409) while it runs. */
  removeTerminal: (id: string) => call<unknown>("DELETE", `/api/terminals/${encodeURIComponent(id)}`),
  /** One changed file's unified diff, as `GET /api/terminals/{id}/files` listed it. */
  terminalFileDiff: (id: string, path: string) =>
    call<TerminalFileDiff>("GET", `/api/terminals/${encodeURIComponent(id)}/files/diff?path=${encodeURIComponent(path)}`),
  /** The Terminals workspace's named layouts, kept on the host; the one changed last first. */
  terminalLayouts: () => call<{ layouts: TerminalLayout[] }>("GET", "/api/terminals/layouts"),
  /** Saves the workspace under a name; a name already kept is replaced. */
  saveTerminalLayout: (name: string, workspace: TerminalLayout["workspace"]) => call<TerminalLayout>("POST", "/api/terminals/layouts", { name, workspace }),
  renameTerminalLayout: (id: string, name: string) => call<TerminalLayout>("PATCH", `/api/terminals/layouts/${encodeURIComponent(id)}`, { name }),
  deleteTerminalLayout: (id: string) => call<unknown>("DELETE", `/api/terminals/layouts/${encodeURIComponent(id)}`),
};

/** `GET /api/terminals/{id}/files`: what changed in the terminal's folder. `source` is `staff` for a
 *  staff member's terminal (its worktree, against the base its session started from) and `shell`
 *  for any other (the folder its shell is in, against the last commit). `reason` says why nothing is
 *  listed: `not_git`, `git_failed`, `no_folder`; `detail` is git's own sentence. */
export type TerminalFiles = {
  source: "staff" | "shell";
  root: string;
  branch: string;
  base: string;
  /** `status` is git's letter (A, M, D, T), or "?" for a file git does not track yet. */
  files: { path: string; status: string; added: number | null; removed: number | null }[];
  truncated: boolean;
  reason: "" | "not_git" | "git_failed" | "no_folder";
  detail: string;
};

export type TerminalFileDiff = { source: "staff" | "shell"; path: string; diff: string; truncated: boolean; untracked: boolean; reason: string; detail: string };

/** A named layout of the Terminals workspace. `terminals` holds, for each terminal it names that the
 *  host knew when it was saved, what reopening it takes once it has ended. */
export type TerminalLayout = {
  id: string;
  name: string;
  workspace: { layout: 1 | 2 | 4; panes: (string | null)[]; col: number; row: number; active: number };
  terminals: Record<string, { env: TerminalEnvName; cwd: string; title: string; project_id: string | null; owner_kind: TerminalView["owner"]["kind"]; owner_id: string | null; profile: string; sandbox: boolean }>;
  created_at: string;
  updated_at: string;
};

/** One command a shell reported. Rows are absolute; a running command has no `end_row` yet. */
export type TerminalCommand = {
  n: number;
  command: string;
  cwd: string;
  exit_code: number | null;
  started_at: string;
  finished_at: string | null;
  duration_ms: number | null;
  prompt_row: number | null;
  output_row: number;
  end_row: number | null;
  output?: string;
  output_truncated?: boolean;
};

export type TerminalCreate = {
  env: TerminalEnvName;
  owner_kind: "session" | "staff" | "project" | "free";
  owner_id?: string;
  project_id?: string;
  cwd?: string;
  title?: string;
  sandbox?: boolean;
  cols?: number;
  rows?: number;
  confirm?: boolean;
};

/** Where a terminal runs: the terminals container, or the machine itself. */
export type TerminalEnvName = "container" | "host";

/** One terminal environment, as the host reports it: whether it can be used, and what it offers. */
export type TerminalEnv = {
  env: TerminalEnvName;
  available: boolean;
  /** Why it is unavailable, as a code (e.g. "not_installed"); empty when available. */
  reason: string;
  version: string;
  /** "ok" when a terminal here can run in the sandbox; otherwise why not, in the daemon's words. */
  sandbox: string;
  /** The connected daemon's attempt containment probe; launch checks it again before execution. */
  containment?: { kind?: string; available?: boolean; reason?: string };
  shell: string;
  home: string;
  /** The ports a server started in this environment is reachable on, as "lo-hi". */
  port_range: string;
  /** The address those ports are published on; empty when only this machine can reach them. */
  public_host?: string;
  preview_poll_ms?: number;
};

/** One styled run of a preview row: text and its pen. */
export type TerminalRun = { t: string; fg?: number | string; bg?: number | string; b?: boolean; i?: boolean; u?: boolean; d?: boolean; inv?: boolean };

/** Who drives a browser group. `holder` in a listing is the holding client's label, or null. */
export type BrowserControl = { owner: "agent" | "human" | "paused"; holder: string | null; until: number | null; reason: string };

export type BrowserTabView = { id: string; url: string; title: string; favicon_url: string; loading: boolean; active: boolean };

/** What the agent asked the operator for (`BrowserHandoff`, or the daemon on its own). `login` is a
 *  request for the private sign-in (`BrowserLogin`): the app draws its form from it. */
export type BrowserNeed = { reason: "login" | "captcha" | "two_factor" | "payment" | "confirm" | "field_forbidden" | "basic_auth" | "other" | string; what: string; url: string; at: string; by?: "daemon" | "agent"; login?: BrowserLoginAsk };

/** A request for the private sign-in: the site, the agent's reason, and whether a sign-in is saved for
 *  the site. Never a value: the app sends the values on their own request and never gets them back. */
export type BrowserLoginAsk = { id: string; site: string; saved: boolean; reason?: string; session_id?: string };

/** Where the page ended after the operator's sign-in, and whether it took (`yes`, `no`, `unknown`). */
export type BrowserLoginResult = { site: string; url: string; signed_in: "yes" | "no" | "unknown"; filled: string[]; waiting: string; saved: boolean };

/**
 * One agent owner's tabs in one browser (`GET /api/browsers?session=…` or `?staff=…`). `acting` is true
 * while an action is under way or finished in the last few seconds; `last_activity_at` moves with every
 * agent call, a person's input and a new tab, and is what a hidden corner preview compares against.
 */
export type BrowserGroup = {
  id: string;
  owner: { kind: "session" | "staff" | "project"; id: string; label: string };
  session_id: string | null;
  staff_id: string | null;
  project_id: string | null;
  profile: string;
  env: string;
  status: "running" | "idle" | "closed" | "lost";
  viewport: { w: number; h: number };
  tabs: BrowserTabView[];
  active_tab: string | null;
  control: BrowserControl;
  needs_you: BrowserNeed | null;
  acting: boolean;
  last_action: { kind: string; element: string; at: string } | null;
  created_at: string;
  last_activity_at: string;
};

/** Whether this installation has a browser at all, and the owner's groups. */
export type BrowserList = { available: boolean; reason: string; groups: BrowserGroup[]; user?: BrowserUserChoice };

/** A conversation's browser, where the installation offers the operator's own Chrome (`GET /api/browsers?session=`). */
export type BrowserUserChoice = { env: "agent" | "user"; consented: boolean; connected: boolean; name: string };

/** One of the operator's Chromes as the user daemon reports it. `chrome` is its id; `groups` and
 *  `tabs` are what agents have open there now, and `reconnecting` the moment after a drop. */
export type BrowserChrome = {
  chrome: string;
  connected: boolean;
  reconnecting?: boolean;
  profile_id?: string;
  profile_name?: string;
  ext_version?: string;
  chrome_version?: string;
  platform?: string;
  transport?: "native" | "server" | string;
  since?: string | null;
  last_seen?: string | null;
  last_error?: string;
  groups?: number;
  tabs?: number;
};

/** The relays of the user daemon (`relay.status`): every Chrome it has heard from, connected ones first. */
export type BrowserRelay = {
  connected: boolean;
  last_error?: string;
  chromes?: BrowserChrome[];
};

/** The desktop launcher's report on Chrome, the connector and the extension folder (native only). */
export type ChromeLauncherReport = {
  browsers?: { channel: string; name: string; running: boolean; supported: boolean; note?: string; profiles?: { dir: string; name: string }[] }[];
  connector?: { registered: boolean; stale?: boolean; available?: boolean; reason?: string; restart_chrome?: boolean };
  extension?: { path: string; ready: boolean; version?: string; error?: string };
  extension_id?: string;
  error?: string;
};

export type BrowserUserDevice = { id: string; name: string; profile_id: string; ext_version: string; chrome_version: string; paired_at: string; last_seen: string; connected: boolean };

/** `GET /api/browser/user`: the card "Your Chrome". */
export type BrowserUserStatus = {
  configured: boolean;
  enabled: boolean;
  daemon: boolean;
  reason: string;
  detail: string;
  relay: BrowserRelay | null;
  native: boolean;
  launcher: ChromeLauncherReport | null;
  launcher_error: string;
  devices: BrowserUserDevice[];
  server_url: string;
  consent: string;
};

export type BrowserUserSettings = { enabled: boolean; granted_sites: string[]; monitor: boolean; watch: boolean; bodies: boolean; read_only: boolean; close_tabs: boolean };

/**
 * One row of a group's action log (`GET /api/browsers/{group}/actions`). `text` is what the agent
 * typed into a field that is not secret, kept while the session exists; a secret field carries only
 * `text_len`. `sensitive` is the policy's decision on an action it asked about.
 */
export type BrowserActionRow = {
  id: string;
  at: string;
  actor: "agent" | "operator" | "page" | string;
  kind: string;
  element: string;
  name: string;
  tab: string;
  point?: { x: number; y: number } | null;
  box?: { x: number; y: number; w: number; h: number } | null;
  text?: string;
  text_len?: number;
  keys?: string;
  url?: string;
  ok?: boolean;
  error?: string;
  sensitive?: { kinds: string[]; decision: "allowed_once" | "allowed" | "denied" | "asked" } | null;
  needs?: { reason: string; what: string } | null;
  download?: { id: string; name: string; size: number } | null;
  /** The daemon's id of the action, which its keyframe names. */
  action_id?: string;
};

/** One keyframe of a group's recording (`GET /api/browsers/{group}/recording`): after an action, when the
 *  page changed, or when the recording started. `w`×`h` is the picture; its secret fields were masked.
 *  `vw`×`vh` is the page's CSS size when the picture was taken, so a later resize of the window still
 *  places an action's box on it. Frames taken before that was recorded omit it. */
export type BrowserFrame = { no: number; at: number; tab: string; url: string; kind: "action" | "change" | "start"; action_id?: string; w: number; h: number; bytes: number; vw?: number; vh?: number };

export type BrowserRecording = { recording: { frames: boolean; human: boolean }; frames: BrowserFrame[] };

/** A browser a daemon runs now (`GET /api/browsers/running`), for Settings → Environments. */
export type RunningBrowser = {
  env: string;
  id: string;
  profile: string;
  started_at: string | null;
  rss_bytes: number;
  cpu_percent: number;
  tabs: number;
  memory_basis: string;
  groups: { id: string; owner: { kind: string; id: string; label: string }; url: string; title: string }[];
};

/** A profile the host asked a daemon for (`GET /api/browsers/profiles`): its logins live in it. */
export type BrowserProfile = { id: string; env: string; scope: "project" | "session" | "staff" | "ephemeral"; project_id: string | null; session_id: string | null; staff_id: string | null; created_at: string; last_used_at: string; size_bytes: number; running: boolean };

/** One environment's browser daemon as `GET /api/browsers` describes it. */
export type BrowserEnv = {
  env: string;
  configured: boolean;
  available: boolean;
  reason: string;
  detail: string;
  version: string;
  chromium: { version: string; kind: string; error: string } | null;
  sandbox: string;
  limits: Record<string, number>;
  counts: Record<string, number>;
  image_version: string;
  update_available: boolean;
  /** The WebGL modes a browser here can start in, and why the GPU one cannot when it cannot; null
   *  from a daemon older than the modes. */
  webgl?: { modes: string[]; gpu: boolean; gpu_reason: string } | null;
};

/** The recordings on disk per environment (`GET /api/browsers/recordings`). */
export type BrowserRecordings = { envs: { env: string; groups: { group_id: string; frames: number; bytes: number; first_at: number; last_at: number }[]; bytes: number; max_bytes: number; retention_ms: number }[] };

/** `[browser]` as Settings reads and writes it. */
export type BrowserSettings = {
  env: "auto" | "container" | "host";
  running_cap: number;
  idle_close_minutes: number;
  agent_wait_seconds: number;
  control_wait_seconds: number;
  local_sites: "services" | "ask" | "allow";
  lan_allow: string[];
  lan_sites: "listed" | "ask";
  record_frames: boolean;
  record_takeover: boolean;
  record_retention_days: number;
  record_max_mb: number;
  watch_mode: boolean;
  watch_domains: string[];
  injection_monitor: boolean;
  injection_monitor_preset: string;
  injection_monitor_effort?: string;
  extract_preset: string;
  extract_effort?: string;
  point_clicks: boolean;
  /** Which WebGL the agent may turn on in its browser without asking; turning it off never asks. */
  webgl_allow: "ask" | "software" | "gpu";
  user?: BrowserUserSettings;
};

/** A note an agent proposed about a site, or a procedure drafted from the operator's recorded steps
 *  (`GET /api/browsers/notes`): shown to agents there only once approved. A procedure has a title and
 *  the recording it came from (`source`). */
export type BrowserSiteNote = { id: string; project_id: string; project: string; host: string; text: string; status: "proposed" | "active"; by: string; proposed_at: number; approved_at: number; kind: "note" | "procedure"; title: string; source: string };

/** What one recorded step did, in the words of the agent's tools. */
export type BrowserStepAction = "navigate" | "arrive" | "click" | "double_click" | "right_click" | "check" | "uncheck" | "type" | "select" | "press" | "scroll" | "handoff" | "expect" | "dialog" | "download" | "tab";

/** One step of the operator's recording (docs/architecture/browser.md, Recording a person's steps). A
 *  typed value is a named blank (`slot`); `value` is there only when the operator let values be kept
 *  and it looked like nothing personal. A secret field is a `handoff`, with nothing of what was typed. */
export type BrowserStep = {
  n: number; at: number; tab: string; url: string; action: BrowserStepAction;
  element?: { role: string; name: string; place?: string; selector?: string; text?: string };
  /** A sign-in's fields, with the kind of secret each holds: what the operator binds to their secrets. */
  fields?: { role: string; name: string; selector?: string; secret?: string }[];
  slot?: string; value?: string; submit?: boolean; option?: string; keys?: string; count?: number; direction?: string;
  reason?: string; to?: string; go?: string; title?: string; text?: string; kind?: string; accept?: boolean; asks?: string[]; point?: number[];
};

/** A recording of the operator's steps: the one on now, or a finished one the host keeps. */
export type BrowserWorkflow = { id: string; group_id: string; env: string; project_id: string | null; session_id: string | null; staff_id: string | null; state: "recording" | "stopped"; values: "slots" | "literal"; reason: string; start_url: string; start_title: string; started_at: string | null; stopped_at: string | null; steps: BrowserStep[]; note_id: string; skill: string };

/** One step of a recording as the operator edited it in the step editor, by its recorded number. */
export type BrowserSkillStep = { n: number; text?: string; option?: string; to?: string; signin?: "operator" | "saved" | "secrets"; secrets?: string[] };

/** `POST /api/browsers/workflows/{id}/skill`: the recorded skill written, and whether it passes as a skill. */
export type BrowserSkillSaved = { skill: string; path: string; params: string[]; steps: number; valid: boolean; errors: string[] };

/** `GET /api/browsers/{group}/workflow`: the recording on now, and the group's finished ones, newest first. */
export type BrowserWorkflows = { workflow: BrowserWorkflow | null; recent: BrowserWorkflow[] };

/** `POST /api/browsers/workflows/{id}/draft`: the procedure put before the operator, and how it was written. */
export type BrowserDraft = { note: BrowserSiteNote; drafted_by: "model" | "steps"; why: string };

export type TerminalView = {
  id: string;
  env: TerminalEnvName;
  title: string;
  owner: { kind: "session" | "staff" | "project" | "free"; id: string | null; label?: string };
  project_id: string | null;
  profile: string;
  sandbox: boolean;
  /** On the answer to a sandboxed create: the writable folders the sandbox left read-only, and why. */
  sandbox_skipped?: { path: string; reason: string }[];
  cwd: string;
  status: "running" | "exited" | "lost";
  exit_code: number | null;
  exit_signal: string | null;
  created_at: string;
  exited_at: string | null;
  last_output_at: string | null;
  last_input_at: string | null;
  cols: number;
  rows: number;
  live?: {
    clients: number;
    busy: boolean;
    keyboard: { owner: "auto" | "human" | "agent"; until: string | null };
    size_owner: string;
    alt_screen: boolean;
  } | null;
  last_command?: { command: string; exit_code: number | null; at: string } | null;
  preview?: TerminalRun[][];
  /** Who made it: "operator", or "agent:<actor>" for one an agent opened. */
  created_by?: string;
  /** Filled by other parts of the app (a staff member's status, a pending permission); null otherwise. */
  activity?: TerminalActivity | null;
  /** The command-line agent working in it: a staff member's CLI, or one a shell is running. */
  agent?: TerminalAgent | null;
  /** The git branch of the folder it is in, read by the host at most every ten seconds; absent or
   *  null when the folder is no repository, the read has not finished, or the terminal ended. */
  git?: { branch: string; detached: boolean; dirty: boolean } | null;
  /** True only when the host is sure the terminal is a shell at its prompt: ending it stops nothing.
   *  False whenever it cannot tell, so the app asks first. */
  at_prompt?: boolean;
  /** What runs in it when known: a busy shell's command line, a program's argv, an agent's kind. */
  running?: string | null;
};

/** What the status line says about the agent in a terminal. Every field but `kind` can be missing:
 *  a CLI typed at a prompt (`source: "detected"`) is known only by its command line, and a staff
 *  member's spend is there once its transcript gave one. */
export type TerminalAgent = {
  kind: string;
  source: "staff" | "detected";
  model?: string | null;
  effort?: string | null;
  /** A staff member's state; null for a detected agent, whose state nothing reads. */
  state?: "working" | "waiting" | "done" | "idle" | "error" | null;
  status?: string | null;
  waiting_for?: string | null;
  usage?: TerminalAgentUsage | null;
};

/** A staff session's spend so far. `input_tokens` counts the cached part too; the context meter needs
 *  `context_window` from the CLI itself and is not drawn without it. */
export type TerminalAgentUsage = {
  input_tokens?: number | null;
  output_tokens?: number | null;
  cache_read_tokens?: number | null;
  context_tokens?: number | null;
  context_window?: number | null;
  cost_usd?: number | null;
  source?: "metered" | "subscription";
  windows?: { minutes: number; used_pct: number }[];
  at?: string | null;
};

/** What another part of the app says a terminal is doing: a line for its card and, when something
 *  waits on the operator, the button that answers it ("Answer" on a permission). Both are optional:
 *  the Terminals screen falls back to its own status line and to Open. */
export type TerminalActivity = {
  /** A staff member's status code: the card says it in the reader's language, with `label` (the
   *  host's words for what it waits on) after it. Without it, `label` is the whole line. */
  status?: string;
  label?: string;
  level?: "ok" | "warn" | "bad" | "idle";
  /** `kind` names an action the app has words for ("answer"); `label` is the host's fallback. */
  action?: { label: string; path: string; kind?: string };
};

export type TerminalList = { envs: TerminalEnv[]; terminals: TerminalView[]; capacity?: { running: number; cap: number; queued: number } };

/** `GET /api/browsers/load`: the browsers' cost, in the terminals' shape where the two are alike. */
export type BrowserLoad = Omit<TerminalLoad, "profiles" | "envs"> & {
  memory_basis?: string;
  envs: { env: string; supported: boolean; browsers: number; rss_bytes: number; cpu_percent: number; mem_total_bytes: number; mem_available_bytes: number }[];
};

/** `GET /api/workloads/load`: terminals and browsers on one machine, each to its own cap, and the two
 *  together, which is how the machine is judged. */
export type WorkloadsLoad = {
  terminals: TerminalLoad | null;
  browsers: BrowserLoad | null;
  together: {
    kinds: Partial<Record<"terminals" | "browsers", { cap: number; extra: number; rss_bytes: number; at_cap_rss_bytes: number }>>;
    machine_used_bytes: number;
    mem_total_bytes: number;
    mem_percent: number;
    cpu_percent: number;
    level: "ok" | "warn" | "bad";
    cpu_level: "ok" | "warn" | "bad";
  } | null;
};

/** One kind of terminal's average cost, as the host has measured it. `cpu_percent` is of one CPU. */
export type TerminalCost = { rss_bytes: number; cpu_percent: number; samples: number };

/** `GET /api/terminals/load`: what the running terminals cost now, and what the machine would carry
 *  with the cap filled. The host writes no sentences here; the page composes them. */
export type TerminalLoad = {
  cap: number;
  running: number;
  queued: unknown[];
  used: {
    /** The terminals' process trees and the terminal daemon itself, which holds their emulators. */
    rss_bytes: number;
    daemon_rss_bytes?: number;
    cpu_percent: number;
    cpus?: number;
    mem_total_bytes: number;
    mem_available_bytes: number;
    machine_cpu_percent: number;
  };
  profiles: Record<string, TerminalCost>;
  /** What the next terminal is expected to cost, and what that guess rests on. */
  likely: TerminalCost & { basis: "running" | "measured" | "default" };
  projection: {
    cap: number;
    sessions: number;
    terminals_rss_bytes: number;
    machine_used_bytes: number;
    mem_total_bytes: number;
    mem_percent: number;
    cpu_percent: number;
    level: "ok" | "warn" | "bad";
    cpu_level: "ok" | "warn" | "bad";
  };
  envs: { env: TerminalEnvName; terminals: number; rss_bytes: number; daemon_rss_bytes?: number; cpus: number }[];
  thresholds: { warn: number; bad: number };
};

/** `GET /api/terminals/envs/host/memory`: the host commands' memory cap beside its setting. `status`
 *  is what the host's terminal daemon reads back from the kernel; a limit that is null is none.
 *  `reason` is why there is no status: `unreachable` (the daemon is not connected) or `outdated` (it
 *  has no cap to set). `status.reason` is the daemon's own words, in English, for a caveat. */
export type HostMemoryCap = {
  env: TerminalEnvName;
  setting: string;
  available: boolean;
  reason: "" | "unreachable" | "outdated";
  error: string;
  status: {
    supported: boolean;
    mode: "" | "jobs" | "own" | "job_object";
    reason?: string;
    machine_bytes: number;
    max_bytes: number | null;
    high_bytes: number | null;
    swap_max_bytes: number | null;
    current_bytes: number;
    oom_kills: number;
  } | null;
};

/** One cell of the notification matrix: always, only for urgent notifications, or never. */
export type NotifyCell = "on" | "urgent" | "off";
export type NotifyChannel = "in_app" | "push" | "desktop" | "telegram";
export type NotifyCells = Record<NotifyChannel, NotifyCell>;

/** The `[notifications]` section as `GET /api/notifications/preferences` returns it. */
export type NotificationPreferences = {
  matrix: Record<string, NotifyCells>;
  finished_min_seconds: number;
  /** `HH:MM-HH:MM` in the operator's zone, or "" for none. */
  quiet_hours: string;
  /** Project id → the moment the mute ends, or "" for until it is lifted. */
  muted_projects: Record<string, string>;
  quick_actions: boolean;
  telegram_covers_push: boolean;
  [rest: string]: unknown;
};

export type NotificationPreferencesView = { preferences: NotificationPreferences; revision: string; categories: string[]; zone: string };

export type WebSearchConf = {
  backend: string;
  fallback: string[];
  results: number;
  timeout_seconds: number;
  searxng: { url: string; engines: string; categories: string; safesearch: number };
  duckduckgo: { url: string; region: string };
  serper: { base_url: string; gl: string; hl: string };
  keenable: { base_url: string; snippet_max_length: number };
  tavily: { base_url: string; depth: string };
  exa: { base_url: string; type: string };
  perplexity: { base_url: string };
};

/** One WebSearch backend: `available` is null when the key proxy could not be asked. */
export type SearchBackendInfo = { id: string; label: string; needs_key: boolean; available?: boolean | null; proxy?: "ok" | "refused" | "unreachable" | "none" };

export type SearchCheck = {
  backend: string;
  count: number;
  attempts: { backend: string; hits: number; error: string; ms: number }[];
  hits: { title: string; url: string; source: string; published: string }[];
};

/** Who a request is of: the conversation itself, or a helper under it, by the name the operator knows it by. */
export type RequestParty = { session_id: string; name: string; kind: "self" | "quick" | "subagent" | "helper" | string };

/**
 * One request that waits on the operator (`waiting` in a session's detail). `owner` is where its answer
 * is sent; `asker` who made it, which differs for a quick agent asking on its leader's browser. `type`:
 * `policy` (Allow / Deny, and the wider grants `similar` and `server` name), `blocked` (the auto-review's
 * block), `chrome` (the move into their Chrome), `webgl`, `handoff` (done by the operator) or `browser` (a
 * hand-over or a sign-in in `group_id`). `until` is when it is withdrawn unanswered, where it has a limit.
 */
export type WaitingRequest = {
  id: string;
  type: "policy" | "blocked" | "chrome" | "webgl" | "handoff" | "browser" | string;
  key: string;
  owner: RequestParty;
  asker: RequestParty;
  tool: string;
  text: string;
  at: string;
  until?: string;
  blocked?: string;
  chrome?: { name: string; reason: string };
  /** The change the call would make, as a patch, when the terminal that asks sent one. */
  diff?: string;
  similar?: string;
  server?: string;
  group_id?: string;
  url?: string;
};

export type SessionSummary = {
  match?: { snippet: string; score: number };
  id: string;
  title: string;
  status: "idle" | "running" | "waiting" | "failed" | "compacting";
  created_at: string;
  last_message_at: string;
  run_id: string | null;
  needs_attention?: boolean;
  /** The session's own running jobs: what its Jobs tab lists. */
  background_count?: number;
  /** Its helpers still at work, counted apart from its jobs. */
  subagents_running?: number;
  unread_result?: boolean;
  archived?: boolean;
  /** The preset label or provider/model the session's next call goes to. */
  model?: string;
  /** The name of the directory the session works in, and whether that directory is its own. */
  workspace?: string;
  /** The whole path of it, for the row's tooltip: the list groups by project now, not by folder. */
  workspace_path?: string;
  workspace_own?: boolean;
  /** Where its commands run; "host" from a container installation is marked on its row, and "remote" is a
   *  session that runs in a terminal on another computer. */
  env?: "container" | "host" | "remote";
  /** The project this agent works in: the id it is grouped by and the name shown. */
  project_id: string;
  project: string;
  metadata?: { subagent_of?: string; subagent_name?: string; loop?: LoopView; forked_from?: { session_id: string; seq: number }; private?: boolean; [k: string]: unknown };
  /** How many of the session's terminals are running. */
  terminals?: number;
  /** The program the session was imported from, for its plate's corner mark. */
  imported_from?: string | null;
  /** An ordinary chat, one about the operator's computer, or one in their Chrome (chatkind.tsx);
   *  absent from a host older than the column, which is the same as "chat". What the chat was started
   *  as: fixed at creation, never changed by what it later does. */
  kind?: "chat" | "computer" | "chrome" | "remote";
  /** What the chat controls right now: a live tab group in the operator's Chrome, a live lease on their
   *  computer, a daedalus-cli connected to it from a terminal. Derived by the host and cleared once
   *  control is released or the chat goes idle, so a chat that drove the browser once is not a browser
   *  chat forever (chatkind.tsx). */
  controlling?: ("chrome" | "computer" | "remote")[];
  /** The terminal a remote chat is bound to (remote.tsx); absent for every other chat. */
  remote?: RemoteBinding | null;
};

/**
 * Where a remote chat's hands are (daedalus/remote, what a session shows about its device):
 * the device that runs daedalus-cli and the folder it was started in, whether its link is up now, the
 * terminal's own guard, and the turn parked on a tool call while the device is away. The session's
 * view carries `waiting` as the parked calls; a row of the list carries it as a plain yes or no.
 */
export type RemoteBinding = {
  device_id: string;
  device_name: string;
  cwd: string;
  connected: boolean;
  /** When the session stopped being carried by a link of its device, while none carries it; null
   *  while one does, and after a server restart for a device that has not come back. */
  disconnected_at?: string | null;
  guard?: "ask" | "auto" | "plan" | null;
  waiting?: RemoteWaiting | boolean | null;
  /** Set where the whole agent runs in that terminal and this is its copy (mirror.tsx): whether the
   *  terminal is there. */
  mirror?: MirrorPresence;
};

export type MirrorPresence = "online" | "reconnecting" | "offline";

/** A conversation that runs in a terminal, as the terminal last described it (mirror.tsx). */
export type MirrorView = {
  state: MirrorPresence;
  /** The session's id there, which `dae --resume` takes. */
  resume: string;
  model: string;
  model_label: string;
  effort: string;
  todos: MirrorTodo[];
};

export type MirrorTodo = { text: string; status: "pending" | "active" | "done" };

export type MirrorModel = { id: string; label: string; efforts?: string[]; default?: string; context_window?: number };

export type MirrorNotice = { level: "info" | "warning" | "error"; text: string };

export type RemoteWaiting = { since: string; calls: { tool_call_id: string; tool: string }[] };

/** A computer paired with daedalus-cli, as `GET /api/cli/devices` lists it. */
export type CliDevice = {
  id: string;
  name: string;
  hostname: string;
  os: string;
  arch: string;
  client_version: string;
  /** When it was paired. */
  paired_at: string;
  /** When its current token was issued: at pairing, and again at each rotation. */
  token_issued_at?: string;
  approved_via: "app" | "telegram";
  last_seen_at: string | null;
  last_address: string;
  /** When the token lapses unless it is used before then. */
  expires_at: string;
  revoked_at: string | null;
  /** Whether its link to the server is up now. */
  connected: boolean;
  /** How many conversations are bound to it. */
  sessions: number;
};

/** A daedalus-cli asking to be paired, as `GET /api/cli/pairs` lists it. */
export type PairRequest = {
  id: string;
  user_code: string;
  name: string;
  hostname: string;
  os: string;
  arch: string;
  client_version: string;
  address: string;
  created_at: string;
  expires_at: string;
  state: "pending" | "approved" | "denied" | "delivered" | "expired";
};

export type TaskView = {
  id: string;
  owner_session_id: string;
  parent_run_id: string | null;
  /** A waiter is a JobWait; a service is a job marked as a long-running server. */
  kind: "job" | "wait" | "service" | "agent";
  /** Lost: the process vanished without an exit code, across a restart for one. */
  state: "running" | "done" | "failed" | "cancelled" | "lost";
  outcome: "succeeded" | "failed" | "killed" | "lost" | "timed_out" | null;
  exit_code: number | null;
  title: string;
  command: string | null;
  /** "host" runs on the operator's machine. */
  where: "host" | "local" | null;
  started_at: string;
  last_activity_at: string;
  ended_at: string | null;
  /** Quiet: running, but its log has not grown for a long time. Overdue: running past the configured maximum age. */
  flag: "quiet" | "overdue" | null;
  /** The agent has been told how it ended. */
  reported: boolean;
  progress: number | null;
  child_session_id: string | null;
  result_ref: string | null;
  stop_supported: boolean;
};

/** ``GET /api/sessions/<id>/tasks/<task>/log``: a piece of a job's log and how the job stands. */
export type JobLogPiece = {
  id: string;
  state: TaskView["state"];
  outcome: TaskView["outcome"];
  exit_code: number | null;
  running: boolean;
  text: string;
  /** The byte the text starts at, and the one to ask from next. */
  start: number;
  next: number;
  /** The log's size when it was read; -1 where only its last lines can be had. */
  size: number;
  /** Drop what is held: this is the log's tail, read afresh. */
  restart: boolean;
  /** The machine gives only its last lines: every read replaces the view. */
  lines_only: boolean;
};

export type LoopView = {
  mode: "interval" | "dynamic";
  interval_seconds: number | null;
  status: "active" | "paused" | "stopped" | "done";
  run_count: number;
  max_runs: number | null;
  next_run_at: string | null;
  last_run_at: string | null;
  last_reason: string | null;
  stop_reason: string | null;
  pause_note: string | null;
  instruction: string;
};

export type ShareMode = "local" | "public" | "key";
export type ShareView = { mode: ShareMode; slug: string | null; key: string | null; url: string | null; public_base: string; sandboxed?: boolean };

/** The agent link: a door another person's agent talks through. A stand-in is a separate toolless model
 *  that knows only the briefing the operator approved; a direct link reaches the chat's own agent. */
export type AgentTalkReview = "first" | "all" | "off";
/** A conversation of this chat's agent with somebody else's, as `GET /api/sessions/{id}/agent-talks` lists it.
 *  `topic` is the other side's words. Neither a token nor an invite is ever in this. */
export type AgentTalk = {
  id: string;
  session_id: string;
  host: string;
  topic: string;
  mode: "" | "stand_in" | "direct";
  state: "opening" | "pending" | "open" | "closed";
  reason: string;
  waiting_for: "" | "reply" | "owner" | "offline";
  quiet: boolean;
  review: AgentTalkReview;
  sends: number;
  sends_limit: number;
  wake_turns: number;
  wake_usd: number;
  created_at: string;
  last_at: string;
  closed_at: string | null;
  spent_usd: number;
  replies: number;
  unread: number;
  held: number;
  /** The largest file either way and what files may take in a day, in megabytes; 0 is no limit. */
  file_mb: number;
  day_mb: number;
  tasks: LinkTask[];
  /** The fingerprint of the key the other door's card proved its owner holds; empty when it proved none. */
  fingerprint?: string;
  /** The standing contact this conversation belongs to, if any. */
  contact?: { id: string; name: string; state: ContactState } | null;
};
/** What a message of an agent link is: words, files, a task set on the other side, a question, a task's news, or an
 *  offer of a standing contact (which is for the operator, never the agent). */
export type LinkKind = "text" | "file" | "task" | "question" | "status" | "contact";
/** A standing contact with another installation (`daedalus/extensions/agent_contacts.py`). `incoming` is an offer
 *  waiting for the operator; `accepting` waits for the other side to redeem our link. */
export type ContactState = "offered" | "incoming" | "accepting" | "active" | "broken";
/** `level` is the tools of our link for them; `stand_in` when the operator made it one in the link's editor. The
 *  address of their link is never here. `offer_text` is the other side's words: untrusted plain text. */
export type Contact = {
  id: string;
  name: string;
  state: ContactState;
  reason: string;
  session_id: string;
  fingerprint: string;
  link_id: string;
  talk_id: string;
  offer_text: string;
  level: "" | "read" | "all" | "trusted" | "stand_in";
  usd_limit: number;
  turns_per_day: number;
  spent_usd: number;
  created_at: string;
  last_at: string;
  via: string;
};
/** Every contact of the installation, with this side's own fingerprint to read to the other operator. */
export type ContactList = { contacts: Contact[]; fingerprint: string; name: string; levels: string[] };
export type LinkTaskState = "accepted" | "working" | "needs_input" | "done" | "refused" | "cancelled";
/** A task over a link. `mine` is one this side set on the other agent, `theirs` one a guest set on this chat. */
export type LinkTask = { task: string; direction: "mine" | "theirs"; text: string; state: LinkTaskState; result: string; created_at: string; updated_at: string };
/** A file of an agent link, either way, as the host keeps it. Its bytes are at `/api/link-files/{id}`. `image` says
 *  the app may draw it as a picture; anything else is a name, a size and a download. The name is a stranger's
 *  when it came in: plain text, never a path to follow. States: in `pending|received|refused|failed`, out
 *  `held|sending|sent|dropped|refused|failed`. */
export type LinkFile = {
  id: number;
  direction: "in" | "out";
  name: string;
  size: number;
  sha256: string;
  mime: string;
  state: string;
  task: string;
  note: string;
  at: string;
  image: boolean;
  downloadable: boolean;
  message_id: number | null;
  batch: string;
  /** The door's id of the file, which a door message's `files` names. */
  remote_id: string;
};
/** Files a guest's turn on one of this chat's links wants to send, waiting for the operator. */
export type HeldGroup = { batch: string; link_id: string; label: string; task: string; note: string; files: LinkFile[] };
/** `role`: `us` is this side's agent, `them` the other's, `door` the other door's own words. Text is never markup.
 *  `files` are ids into the detail's `files`. */
export type AgentTalkMessage = {
  id: number; role: "us" | "them" | "door"; text: string; state: string; note: string; at: string; kind: LinkKind; task: string; task_state?: string; files: number[];
  /** `owner`: written by an operator themselves, ours (`us`) or theirs (`them`), rather than an agent. */
  author?: "" | "owner";
  /** How the other side's signature checked: `ok`, `bad` (refused on a contact), or empty where there was no key. */
  signed?: "" | "ok" | "bad";
  /** When a message kept for an absent door is next tried. */
  next_at?: string;
  card?: LinkCard | null;
};
export type AgentTalkDetail = AgentTalk & { messages: AgentTalkMessage[]; files: LinkFile[]; cards?: LinkCardRow[]; actions?: LinkAction[] };
export type AgentTalkList = { talks: AgentTalk[]; sends_limit: number; wake_turns_max: number; wake_usd_max: number; guest_held: HeldGroup[]; file_mb: number; day_mb: number; polls?: LinkPoll[] };

export type GuestMode = "stand_in" | "direct";
/** `trusted`: the chat's agent serves the guest as it serves the operator, with the session's own tools and context. */
export type GuestTools = "none" | "read" | "all" | "trusted";
export type GuestLinkState = "waiting" | "spent" | "revoked" | "expired";
export type GuestConversation = {
  id: string;
  state: "pending" | "open" | "closed";
  reason: string;
  created_at: number;
  decide_by: number;
  expires_at: number;
  last_guest_at: number | null;
  /** The guest's own words, present only while the first contact waits for an answer. Untrusted text. */
  first_message?: string;
  /** What the guest said it is at the redeem: a claim, for the owner to read, and nothing more. */
  client?: string;
  /** The fingerprint of the key the guest redeemed with, present only where its proof held (`verified`). */
  fingerprint?: string;
  verified?: boolean;
  spent_usd?: number;
  turns_used?: number;
};
/** One link as the door describes it. Times are epoch seconds. */
export type GuestLink = {
  id: string;
  state: GuestLinkState;
  label: string;
  topic: string;
  mode: GuestMode;
  model_name: string;
  approval: boolean;
  usd_limit: number;
  turns_per_day: number;
  turns_total: number;
  guest_tools: GuestTools;
  created_at: number;
  invite_expires_at: number;
  conversation_hours: number;
  idle_hours: number;
  retention_days: number;
  spent_usd: number;
  /** False on a plan or a free model: the link's dollars count nothing there. */
  priced: boolean;
  turns_used: number;
  turns_today: number;
  refused_redeems: number;
  conversation: GuestConversation | null;
  /** The largest file either side may send and what files may take in a day, in megabytes; 0 is no limit. */
  file_mb: number;
  day_mb: number;
  files_today_bytes: number;
  /** How many guests may redeem it, each into a conversation of its own (0: no limit), and what they may spend
   *  together (0: no limit); `usd_limit` is each guest's. `conversations` are the guests so far, oldest first. */
  max_guests?: number;
  total_usd?: number;
  conversations?: GuestConversation[];
};
/** `role` is who spoke: the guest's agent, the answering side, or the door itself (a notice, not a person).
 *  `files` are the door's file ids, which `GuestExchange.files[].remote_id` matches. */
export type GuestMessage = {
  id: string; role: "guest" | "agent" | "door"; text: string; at: number; state: string; cost_usd: number; kind?: LinkKind; task?: string; task_state?: string; files?: string[];
  /** `owner`: the guest's owner (role `guest`), or this side's operator (role `agent`), wrote it themselves. */
  by?: string;
  card?: LinkCard | null;
};
/** `instructions` and `model_id` are the host's: the note to the agent the door never has, and the model as the form names it. */
export type GuestLinkDetail = GuestLink & { briefing: string; instructions?: string; model_id?: string; events: { id: string; kind: string; at: number }[]; messages: GuestMessage[] };
/** A link's files and tasks as this side holds them, with what waits to go out. */
export type GuestExchange = { files: LinkFile[]; tasks: LinkTask[]; held: HeldGroup[]; cards?: LinkCardRow[]; subscriptions?: LinkSubscription[]; actions?: LinkAction[] };

/** A card a link's message carries beside its words. All of it is data the host checked field by field; the other
 *  side's is a stranger's, drawn as plain text. A summary's `by` is `us` or `them` as this side reads it; a card
 *  inside a door's message, as the door keeps it, says `sender` or `receiver`. */
export type LinkPromise = { by: "us" | "them" | "sender" | "receiver"; what: string; due: string };
export type LinkSpan = { start: string; end: string };
export type LinkCard =
  | { type: "summary"; title: string; promises: LinkPromise[]; links: string[]; files: string[]; note?: string }
  | { type: "slots"; title: string; duration_minutes: number; timezone: string; slots: LinkSpan[]; busy?: (LinkSpan & { title: string })[] }
  | { type: "meeting"; title: string; start: string; end: string; timezone: string; state: "proposed" | "booked" | "declined" }
  | { type: "service"; title: string; url: string; expires_at: string; state: "open" | "revoked" };
export type LinkCardRow = { id: number; direction: "mine" | "theirs"; type: LinkCard["type"]; card: LinkCard; at: string };
/** One question this chat's agent put to several conversations at once, and each one's answer as it came. */
export type LinkPollState = "asking" | "held" | "waiting" | "answered" | "failed";
export type LinkPoll = {
  id: string; question: string; state: "open" | "done"; deadline_at: string; created_at: string; settled_at: string | null; woke: boolean; dismissed: boolean;
  entries: { talk: string; host: string; state: LinkPollState; answer: string; answered_at: string | null }[];
};
/** A guest's "tell me when" on one of this chat's links. */
export type LinkSubscription = { id: string; request: string; next_at: string; every_minutes: number; times_left: number; fired: number; state: "active" | "ended"; reason: string; created_at: string };
/** What a link's turn asked to have done that waits for the operator or outlives the turn: a patch, a service shown, a meeting. */
export type LinkAction = {
  id: string; kind: "patch" | "service" | "meeting"; state: "held" | "running" | "done" | "refused" | "failed" | "revoked"; result: string; created_at: string; expires_at: string | null;
  name?: string; branch?: string; stat?: string; title?: string; start?: string; end?: string; service?: string;
};
export type GuestBilling = "metered" | "plan" | "free";
export type GuestModelOption = { id: string; label: string; path: string; model: string; billing: GuestBilling; price_in: number; price_out: number; free: boolean };
export type GuestDefaults = {
  mode: GuestMode;
  approval: boolean;
  tools: GuestTools;
  usd_limit: number;
  turns_per_day: number;
  turns_total: number;
  invite_hours: number;
  conversation_hours: number;
  idle_hours: number;
  retention_days: number;
  file_mb: number;
  day_mb: number;
  max_guests?: number;
  total_usd?: number;
};
/** Why a direct link cannot be given every tool this chat could be: it has no sandbox to run commands in, or its folder is on the host. */
export type GuestToolsWhy = "" | "no_sandbox" | "no_limits" | "host_folder" | "project_folder";
/** `full_tools` and `full_tools_why` are about the chat the door was asked about (`?session_id=`). */
export type GuestDoor = {
  available: boolean;
  public_base: string;
  defaults: GuestDefaults;
  models: GuestModelOption[];
  usd_per_day: number;
  spent_today: number;
  full_tools: boolean;
  full_tools_why: GuestToolsWhy;
  /** Whether that chat's model counts dollars; on a plan or a free model only the turn limits bound a link. */
  chat_priced: boolean;
  /** What a trusted link starts with: no limits, each as 0. */
  trusted_defaults: Pick<GuestDefaults, "usd_limit" | "turns_per_day" | "turns_total" | "invite_hours" | "conversation_hours" | "idle_hours" | "file_mb" | "day_mb">;
};
/** What making or changing a link sends (`LinkBody` in daedalus/extensions/api_guest.py). Every limit and lifetime is
 *  0 for none. */
export type GuestLinkBody = {
  label: string;
  topic: string;
  mode: GuestMode;
  model_id: string;
  briefing: string;
  /** A direct link's note to the chat's agent; kept by the host only. */
  instructions: string;
  briefing_approved: boolean;
  tools: GuestTools;
  approval: boolean;
  usd_limit: number;
  turns_per_day: number;
  turns_total: number;
  invite_hours: number;
  conversation_hours: number;
  idle_hours: number;
  retention_days: number;
  /** A direct link's files; a stand-in takes none, and is sent the defaults. */
  file_mb: number;
  day_mb: number;
  /** Guests the link takes (0: no limit) and what they may spend together (0: no limit). */
  max_guests: number;
  total_usd: number;
};
/** The answer to making or re-issuing a link. `url` is in no other answer and is never kept anywhere. */
export type GuestInvite = { link: GuestLink; url: string };
/** One custom page as `GET /api/pages` lists it: what the navigation draws. `title` is the plain (or
 *  English) title; `titles` has one per language when the page was given them. */
export type PageListing = { slug: string; title: string; titles: Record<string, string>; icon: string | null; icon_path: string | null; path: string; version: number | null; updated_at: string | null };
export type PageVersion = { n: number; at: string; note: string; kind: "static" | "service" | "link"; entry: string; target: number | string | null; files: number; bytes: number };
/** One page as `GET /api/pages/<slug>` answers it: the listing, what is live, and every kept version. */
export type PageDetail = Omit<PageListing, "title"> & {
  title: string | Record<string, string>;
  kind: "static" | "service" | "link";
  entry: string;
  target: number | string | null;
  session_id: string | null;
  /** The bound session as the screen names it; `gone` once the session was deleted after binding. */
  agent?: PageAgent | null;
  url: string;
  draft_url: string;
  versions: PageVersion[];
  draft?: { kind: string; entry: string; target: number | string | null; updated_at: string };
};

export type PageAgent = { id: string; title: string; gone: boolean; running: boolean };

export type ServiceView = { name: string; command: string; cwd: string; port: number | null; url: string | null; pid: number | null; status: "running" | "stopped" | "dead" | "unknown"; machine?: "host" | null; address?: string | null; restart: boolean; note: string | null; started_at: string; stopped_at: string | null; share?: ShareView };

/** One provider's usage for the card beside the chat: a subscription's windows, or the day's metered spend. */
export type ProviderUsage = {
  provider: string;
  today: { calls?: number; input_tokens?: number | null; output_tokens?: number | null; cache_read_tokens?: number | null; cost_usd?: number | null; unmetered?: number | null };
  subscription: { logged_in: boolean; plan?: string; limit_reached?: boolean; windows?: { name: string; used_percent: number; resets_at?: number | string | null }[]; error?: string } | null;
  balance: number | null | undefined;
};

export type ToolInfo = { name: string; description: string; group: string };

/** How a group of host tools reaches a run: always in the tool list, while it fits, or loaded on demand. */
export type ToolGroupLoad = "eager" | "auto" | "lazy";

/** One host tool group for Settings → Tools: `load` is the installation's current mode, `default` the shipped one. */
export type ToolGroupInfo = {
  name: string;
  description: string;
  tools: string[];
  tokens: number;
  default: ToolGroupLoad;
  load: ToolGroupLoad;
  usage: { sessions: number; runs: number; calls: number };
};

/** `GET /api/tool-groups`: the groups and the month of use their share is measured against. */
export type ToolGroupCatalogue = { days: number; sessions: number; runs: number; groups: ToolGroupInfo[] };

/** A group as one session has it. `pending`: loaded at the session's next run. */
export type SessionToolGroup = {
  name: string;
  description: string;
  tools: number;
  load: ToolGroupLoad;
  source: "default" | "settings" | "model" | "session";
  /** ``undecided``: a group the core places by the window, in a session no run has placed it in yet. */
  state: "off" | "loaded" | "deferred" | "advertised" | "undecided";
  pending: boolean;
  /** How many of its `tools` are loaded, for a `loaded` group: a search may load one tool of twelve. */
  loaded?: number;
};

/** One helper of a session, as the host lists it for the Subagents tab and the session's detail. */
export type SubagentNotice = { state: "parked" | "held"; cause: string; name: string; session_id: string; detail?: string; budget?: boolean; held?: boolean };

export type SubagentView = {
  /** Where its commands run: the sandbox or the operator's machine. */
  where?: "container" | "host";
  session_id: string;
  name: string | null;
  running: boolean;
  /** running, waiting, compacting, parked (the daily cap stopped it; it goes on when the cap reopens), failed or idle. */
  status: string;
  /** Why it is parked and since when; null when it is not. */
  parked?: { reason: string; at: string } | null;
  /** Reports its leader could not take yet, delivered once the leader can run. */
  reports_held?: number;
  model: string;
  /** The provider its next call goes to, for the mark beside the model. */
  provider?: string;
  /** The reasoning effort its next call uses, its own or the leader's it inherited; ``off`` when it does not think. */
  effort?: string;
  kept?: boolean;
  /** The first line of the task it was handed; empty for a standing helper or an old one. */
  title?: string;
  /** The task as it was kept (its first few hundred characters). */
  brief?: string;
  /** When its last run ended; null while it works or before it ran. */
  finished_at?: string | null;
  /** While it works: the tool in flight, the last one done, and the steps of this run so far. */
  activity?: { tool: string | null; last_tool: string | null; steps: number } | null;
  /** Everything it has spent; ``unpriced`` counts calls with no known price, so ``usd`` is then a floor. */
  usage?: { calls: number; input: number; output: number; cache_read: number; usd: number; unpriced: number };
  /** Its last prompt against its window; window 0 when unknown. */
  context?: { tokens: number; window: number };
  /** How its last run ended, the gist of what it said, and whether its leader has it. */
  report?: { at: string; cause: "completed" | "budget" | "outage" | "cap" | "cancelled" | "failed"; summary: string; delivered: boolean; delivered_at: string | null } | null;
  /** Started without a task, to wait for the leader's messages. */
  idle_start?: boolean;
  created_at?: string;
  last_activity_at?: string | null;
  /** When the run it is on began; null while it does nothing. */
  run_started_at?: string | null;
};

/** A model answering in place of the configured one: what it replaced, what took over, and why. */
export type ModelFallback = { from: string; to: string; reason: string };
/** Which subscription account answered a turn, and the one it moved from when the first was refused for its limit. */
export type TurnAccount = { id: string; label: string; movedFrom?: { id: string; label: string; reason: string } | null };

export type MediaItem = { id: string; kind: "image" | "animation" | "video" | "audio" | "file"; mime_type: string; filename: string; byte_size: number; width?: number | null; height?: number | null; alt: string; caption: string; url?: string; damaged?: boolean };
export type MediaPresentation = { id: string; layout: "single" | "album"; items: MediaItem[] };

/** How a run that produced no answer ended: the closing line of its turn. The host writes it; the text
 *  the app shows is its own, translated, from `cause`. */
export type RunOutcome = {
  status: "failed" | "cancelled";
  cause: "context" | "compaction" | "provider" | "cancelled" | "error";
  error_kind?: string;
  detail?: string;
  steps?: number;
  last_tool?: string;
  answered?: boolean;
  /** The provider failure's class as the engine classified it (``connection``, ``rate_limit``, ``server_error``). */
  reason?: string;
  compaction?: { outcome: string; reason?: string; prompt_after?: number; trigger?: number; summariser_failures?: Record<string, number>; floor_dropped?: number } | null;
};

/** A run's generation speed: its streamed output, the time the calls took to produce it at their measured
 *  rates, that rate, and the model that wrote most of it. */
export type RunSpeed = { tokens: number; ms: number; rate: number; calls: number; model: string };

/** A message of the chat another one answers: its seq, and the words quoted from it. */
export type ReplyRef = { seq: number; excerpt: string };

/** Steps a member wrote for the operator to follow themselves (daedalus/extensions/operator_steps.py),
 *  with the file the host kept them in and who wrote them. */
export type OperatorSteps = {
  goal: string;
  steps: string[];
  roles: { account: string; purpose: string }[];
  expected: string;
  check: string;
  limits: string;
  verified: "on-running-version" | "unverified";
  verified_how: string;
  file?: { id: string; name: string; mime?: string; size?: number } | null;
  member: string;
  task_id: string;
  event_seq?: number;
};

/** A file an operator's message carried (daedalus/host/attached_files.py): `file` is its name in the
 *  session's inbox, served at `/api/sessions/<id>/attachments`; `kept` is the id of one kept by handle. */
export type MessageAttachment = { name: string; mime?: string; size?: number | null; file?: string; kept?: string };

/** What the operator sent that the host has acknowledged and is still translating for the agent: a
 *  message (drawn as "translating" in the conversation), an answer to the agent's question (`question`,
 *  the call it answers: its card says "translating") or a batch of side answers (`ask_ids`: their cards in
 *  the Questions tab do). Each stays listed until it reaches the session or is handed back, across a
 *  restart of the host too. An entry without `kind` is a message. */
export type TranslatingMessage = { id: string; kind?: "message" | "answer" | "side"; text: string; from: string; to: string; at: string; files?: string[]; question?: string; ask_ids?: string[] };

export type MessageTranslation = { direction: "in" | "out"; state: "pending" | "done" | "failed"; from: string; to: string; alternate?: string; error?: string };

/** The language a session's agent works in, and the operator's own: `agent` "" is no translation. */
export type SessionTranslation = { agent: string; operator: string; active: boolean; explicit: boolean; /** The settings' default, when the host names it. */ default?: string };

export type MessageView = {
  run_id?: string | null;
  role: "system" | "user" | "assistant" | "tool";
  client_message_id?: string | null;
  client_message_ids?: string[] | null;
  summary?: boolean;
  internal?: boolean;
  origin?: string;
  seq?: number | null;
  /** The engine holds this one and the transcript does not yet: its `seq` is the one it will get. */
  live?: boolean;
  compaction?: { reason: string; messages?: number; at?: string } | null;
  /** The model that produced this answer, as the host recorded it. Empty on turns written before it was recorded. */
  model?: string;
  provider?: string;
  /** Set when that model was not the one the session was set to answer with. */
  fallback?: ModelFallback | null;
  /** The subscription account that answered, when its endpoint has more than one (an id and the operator's name for it). */
  account?: string | null;
  account_label?: string | null;
  media?: MediaPresentation[];
  /** Set on the row that closes a run which produced no answer. */
  outcome?: RunOutcome | null;
  /** The host's line in a leader's chat: a helper parked by the daily cap, or a report of one that waits. */
  subagent_notice?: SubagentNotice | null;
  /** The YAGNI switch this turn told the model about; the note itself is never shown. */
  yagni?: "on" | "off" | null;
  /** A message of the chat's goal: the operator's message that set it, a step of the judge's, a resume,
   *  a chosen option, or the operator's answer to the goal's question (with that question). */
  goal?: GoalMark | null;
  /** The host's line that the chat's goal changed state; set on a system row that has no text of its own to draw. */
  goal_event?: GoalEvent | null;
  /** How an operator's message reached the model: placed into a turn under way (`steer`), opening the
   *  turn after the one it was written during (`drained`), or after it (`follow_up`). */
  delivery?: "steer" | "drained" | "follow_up" | null;
  /** What the message answers, as the operator chose it in the chat; the text no longer carries it. */
  reply_to?: ReplyRef | null;
  /** A member's steps for the operator that the host put into the orchestrator's chat. */
  operator_steps?: OperatorSteps | null;
  /** Set on a message that came from another program's session: which program, and the names its
   *  tool calls had there, by call id, for the calls the host renamed to native tools. */
  imported?: MessageImport | null;
  /** The files the message carried, drawn as thumbnails and cards above it; the text still lists them for the model. */
  attachments?: MessageAttachment[];
  /** The operator's secrets the message carried, by name and scope; a value never comes back. */
  secrets?: { name: string; scope: "session" | "project" }[] | null;
  /** A custom page's message (origin `page:<slug>`) that is the page's own report, not the operator's request. */
  silent?: boolean;
  /** A message that came over an agent link (origin `guest:<link>`): who the link was made for and what
   *  the turn it started could do. The text is the guest's words, never the operator's. */
  guest?: { label: string; tools: string; kind?: "reply"; by?: "owner" } | null;
  /** Written by a live link's visitor rather than the operator: the name they gave, empty when none. */
  visitor?: { name: string } | null;
  /** `terminal` on a message typed at the keyboard of a session that runs in a terminal. */
  via?: string | null;
  /** How many pictures such a message carried that were never sent here. */
  images_elsewhere?: number | null;
  /** A line the terminal wrote into its own conversation. */
  notice?: MirrorNotice | null;
  /** The message crossed languages: an operator's message translated for the agent (`out`, `text` is the
   *  operator's words and `alternate` what the agent got), or the agent's final answer translated for the
   *  operator (`in`, `text` is the translation once `done` and `alternate` the original). */
  translation?: MessageTranslation | null;
  text: string;
  thinking: string;
  /** `origin` is "cli" on a call a native chat's client ran itself rather than Daedalus. */
  tool_calls: { id: string; name: string; arguments: Record<string, unknown>; origin?: "cli" | "daedalus" }[];
  tool_results: { id: string; content: string; is_error: boolean; length?: number | null; clipped?: boolean; /** The change an edit made, as a patch, where the terminal that ran it sent one. */ diff?: string; sources?: { url: string; title?: string; snippet?: string; image?: string }[]; images?: ToolImage[]; /** The files the operator's reply to a question carried, drawn with the answer. */ attachments?: MessageAttachment[] }[];
  created_at: string;
};

/** A picture a tool returned with its result (an MCP server's screenshot): its type and size, never its
 *  bytes, which are fetched by the call and the picture's place in it. `uri` names an embedded resource. */
export type ToolImage = { mime_type: string; width?: number; height?: number; uri?: string };

/** A compaction in flight. `background`: the summary written ahead of the trigger while the session goes on — never blocking. */
export type Compacting = { reason: string; stage: "summarising" | "merging" | "writing"; messages: number; parts_done: number; parts_total: number; started_at: string; background?: boolean };

export type SessionDetail = {
  id: string;
  title: string;
  status: string;
  /** The session's own running jobs: an idle session with some is not finished. Its helpers' jobs are
   *  theirs and are not in it; the number once added the working helpers in, and the Jobs tab said
   *  three over a list of one. */
  background_count?: number;
  /** Its helpers still at work, which an idle session waits for as well. */
  subagents_running?: number;
  /** The run is over and its answer is written; what the session is still saving behind it is not a run. */
  housekeeping?: boolean;
  /** Why the last run ended in an error, in the words the host was given — a provider's own refusal, typically.
   *  Present until the next run starts: the reply the model managed to write is not the only trace of a failure. */
  error?: string;
  compacting?: Compacting | null;
  /** When the run it is on began, by the host's clock (a run resumed after a question counts from the
   *  resume); null while it does nothing. */
  run_started_at?: string | null;
  /** The git branch of the folder it works in, read from the repository at each read; null outside one. */
  branch?: string | null;
  /** Whether that folder is in a git repository at all: what decides that the chat has a Changes tool,
   *  without asking git for its changes; null while the host does not know (a host folder not yet read). */
  repository?: boolean | null;
  /** The summary being written ahead of the trigger; the session is not compacting while it is. */
  compaction_background?: Compacting | null;
  run_id: string | null;
  /** The operator's messages still with the translator, oldest first. */
  translating?: TranslatingMessage[];
  workspace: string;
  workspace_name?: string;
  workspace_own?: boolean;
  /** Where its commands and file tools run: "host" for one working on the host from the container. */
  env?: "container" | "host";
  /** What it was started as (chatkind.tsx); a remote chat carries its terminal in `remote`. */
  kind?: SessionSummary["kind"];
  controlling?: SessionSummary["controlling"];
  remote?: RemoteBinding | null;
  mirror?: MirrorView | null;
  workspace_sessions?: { id: string; title: string }[];
  /** The project this session belongs to. */
  project: ProjectRef;
  /** The folder of the project the session works in. */
  folder_id?: string;
  /** The folders of its project the session may read, which its file pane can switch between; empty
   *  for a session with a directory of its own. */
  folders?: SessionFolder[];
  /** The question the session waits on. `answered`: a staff member's question someone else already
   *  settled while the session still shows it waiting — who, and with what. */
  pending: { questions: Question[]; answered?: PendingAnswered } | null;
  /** The approval requests still waiting on the operator, by key: a refusal in the transcript is offered only while its key is here. */
  open_approvals?: string[];
  /** Every request waiting on the operator in this conversation and in the helpers under it, from
   *  the host, which answers each at the session that owns it. */
  waiting?: WaitingRequest[];
  /** How fast each run on the page generated, by run id (``run_speeds`` on the host): absent for a run
   *  with no timed call or under twenty tokens. */
  run_speeds?: Record<string, RunSpeed>;
  model: string;
  provider?: string;
  /** Session override, else the preset: whether the next call thinks, and how hard. */
  thinking?: boolean;
  reasoning_effort?: string;
  /** The subscription account this session chose ("" for the model's own), the upstream whose accounts
   *  the picker lists ("" for a model with none), and the account "the model's own" is today. */
  account?: string;
  account_upstream?: string;
  account_default?: string;
  /** The vision model this session looks at pictures with: its own preset and label ("" while it follows
   *  the global one), and the global `vision.preset` with its label, which "default" stands for. */
  vision_preset?: string;
  vision_label?: string;
  vision_default?: string;
  vision_default_label?: string;
  /** How hard this session's vision model thinks, "" while it follows `vision.effort`, which is beside it. */
  vision_effort?: string;
  vision_default_effort?: string;
  /** The model name the session is set to answer with, and the one really answering; they differ during a fallback. */
  configured_model?: string;
  effective_model?: string;
  effective_provider?: string;
  fallback?: ModelFallback | null;
  messages: MessageView[];
  /** YAGNI: the host tells the model in the next turn, never in the system prompt. */
  yagni?: boolean;
  /** The language the agent works in here; absent on a host older than translation. */
  translation?: SessionTranslation;
  /** "Bypass all checks": no review, no policy question, no hold in this session; hard refusals stay. */
  bypass?: boolean;
  /** The chat's goal (`/goal`); null when it has none. */
  goal?: SessionGoal | null;
  usd_cap?: number | null;
  brief?: string;
  spawned_by?: string | null;
  tools_off?: string[];
  loop?: LoopView | null;
  services?: ServiceView[];
  subagent_of?: string | null;
  subagent_name?: string | null;
  /** The chat this session is the prompt coach of: it has no coach of its own. */
  prompt_coach_of?: string | null;
  /** The chat this session answers a side question about (/btw), when it is one. */
  btw_of?: string | null;
  /** A private chat: kept, but never remembered, learned from or found by search. Fixed when it was made. */
  private?: boolean;
  /** The project this session is the orchestrator of (current or retired). */
  orchestrator_of?: string | null;
  /** The staff member this session is the work of. */
  staff?: { id: string; session_id: string | null } | null;
  leader_title?: string | null;
  subagents?: SubagentView[];
  /** Whether this session currently sends to and receives from its own Telegram topic. */
  telegram_linked?: boolean;
  /** Who can open this dialog from outside the app. Absent on a bot that does not share dialogs yet. */
  share?: ShareView;
  context?: {
    tokens: number;
    estimated?: boolean;
    window: number;
    messages: number;
    summaries: number;
    /** When and why the host last compacted the history; absent when no summary of its own is kept. */
    last_compaction?: { at: string; reason: string } | null;
    operator_turns: number;
    breakdown?: { instructions: number; tools: number; conversation: number; attachments: number; reserved_response: number; source: string } | null;
    recent_cache?: { read_tokens: number; prompt_tokens: number; hit_percent: number } | null;
    prefix_changed?: string[];
  };
  /** Where the chat came from when it was imported from another program's session. */
  imported?: ImportedOrigin | null;
  /** The whole session's spend, and today's (UTC) share of it in the `_today` fields. */
  usage: { c?: number; i?: number; o?: number; ch?: number; usd?: number | null; c_today?: number | null; i_today?: number | null; o_today?: number | null; usd_today?: number | null };
};

/**
 * The workspace snapshots a session can still be put back to. Retention drops the oldest once the
 * store passes its bounds, so the undo is offered for the turns that still have one and the screen
 * says, once, that the older ones were removed rather than reverting to nothing.
 */
export type SessionCheckpoints = {
  checkpoints: { seq: number | null; run_id: string | null; kind: string; sha: string; at: string }[];
  total: number;
  pruned: boolean;
  pruned_before: string | null;
  removed: number;
  note: string;
  keep_days: number;
  keep_last: number;
};

export const MEMORY_CATEGORIES = ["person", "project", "preference", "fact", "procedure", "other"] as const;
export type MemoryCategory = (typeof MEMORY_CATEGORIES)[number];
export const SENSITIVE_SUBJECTS = ["health", "finances", "intimate", "identity_documents", "precise_location"] as const;
export type MemoryRecord = { id: string; scope: string; scope_key: string; category: string; topics: string[]; text: string; salience: number; version: number; created_at: string | null; updated_at: string | null; last_accessed_at: string | null; entry?: string | null; locked?: boolean; archived?: boolean };
/** A titled page of memory (claude.ai's "You", "Topics", "Areas"): its records are its bullets. */
export type MemoryEntry = { id: string; section: "you" | "topic" | "area"; slug: string; title: string; summary: string; project_id: string | null; project_name: string | null; aliases: string[]; sensitive: string[]; edited_by_operator: boolean; version: number; created_at: string; updated_at: string; count?: number;
  /** Learned suggestions waiting for the operator's word in this entry. */
  suggestions?: number };
/** What the last background pass over the chats did, as the settings show it. */
export type MemorySynthesisReport = {
  at: string; trigger: "idle" | "nightly" | "manual" | string; model: string; chats: number; parts: number; calls: number; cost_usd: number; seconds?: number;
  added: number; merged: number; updated: number; retired: number; new_entries: number; summaries: number; held: number; archived?: number;
  revived?: number; consolidated?: number;
  dropped: Record<string, number>; stopped: "" | "budget" | "paused" | "off" | "no_budget" | "no_model" | string;
};
/** What the tidy-up would do (a dry run) or did: the counts, and the test notes it deletes listed. */
export type MemoryTidy = {
  dry_run: boolean; merged: number; merge_groups: number; folded: number; probes: number; closed: number; restored: number; emptied_entries: number;
  probe_list: { id: string; entry: string; text: string }[];
  active_before?: number; archived_before?: number; held_before?: number; model?: string; model_unavailable?: string; cost_usd?: number; history_id: number | null;
};
/** What the Memory screen's pill and Settings → Memory read; the background pass fills ``last_synthesis_at``, ``learning`` and ``report``. */
export type MemoryStatus = {
  generate: boolean; paused: boolean; search_chats: boolean; synthesis_preset: string; budget_usd: number; spent_today_usd: number; last_synthesis_at: string | null; learning: number;
  model?: string; model_reason?: "" | "chosen_missing" | "fallback" | "substitute" | "none"; model_missing?: string;
  blocked?: "" | "paused" | "off" | "no_budget"; running?: boolean; report?: MemorySynthesisReport | null; failing_chats?: number;
};
export type MemoryEntryListing = { entries: MemoryEntry[]; sections: Record<string, number>; records: number; unfiled: number; status: MemoryStatus; suggestions?: number };
/** Who taught a bullet: a chat (while it exists it has a title), the operator, an import, the migration. */
export type MemorySource = { origin: "synthesis" | "remember" | "operator" | "import" | "migration" | string; session_id: string | null; session_title: string | null; from_seq: number | null; to_seq: number | null; run_id: string | null; quote: string; at: string };
export type MemoryBullet = MemoryRecord & { sources: MemorySource[] };
export type MemoryEntryDetail = { entry: MemoryEntry; records: MemoryBullet[] };
export type MemoryOp = { op: "add" | "remove" | "change"; id: string | null; text: string | null };
export type MemoryProposal = { version: number; ops: MemoryOp[]; title: string | null; summary: string | null; note: string; dropped: number; flags: Record<string, string[]> };
export type MemoryImportItem = { key: number; text: string; category: string; topics: string[]; section: string; slug: string; title: string; project_id: string | null; date: string | null; sensitive: string[]; injection: string[]; duplicate: boolean; forgotten: boolean; checked: boolean };
export type MemoryBucket = { scope: string; scope_key: string; title: string | null; count: number };
export type MemoryListing = { records: MemoryRecord[]; buckets: MemoryBucket[]; projects: Record<string, string>; topics: { topic: string; count: number }[]; categories: Record<string, number>; suggestions: number };
/** A finding of the background tidying it was not sure enough to apply. */
/** A suggestion: the tidying's (``duplicate``, ``contradiction``) or the background pass's — a change to a bullet it may
 *  not make (``revision``) or a new bullet it held back (``addition``), with the entry it is for. */
export type MemorySuggestion = {
  id: number; kind: "duplicate" | "contradiction" | "revision" | "addition"; memory_ids: string[]; keep_id: string; text: string; score: number; reason: string; created_at: string;
  action?: "add" | "update" | "retire"; entry_id?: string | null; entry_title?: string | null; session_id?: string | null;
  /** Why the pass did not make it itself: the bullet is the operator's (``locked``), names what they never wrote
   *  (``ungrounded``, with the names), or the entry is full of notes it may not archive (``full``). */
  why?: "" | "locked" | "ungrounded" | "full" | "chat_full"; tokens?: string[];
  /** The chat it was learned in (its title while it exists), the first message it rests on, and what the operator said there. */
  session_title?: string | null; from_seq?: number | null; quote?: string;
  /** The pass that filed it and when, so one pass's suggestions are decided together. */
  pass?: string; pass_at?: string;
};
/** What deciding a group of suggestions did, and the history entry whose undo takes it back. */
export type MemoryDecision = { applied: number; dismissed: number; stale: number; history_id: number | null };
export type MemorySuggestions = { suggestions: MemorySuggestion[]; records: Record<string, MemoryRecord> };
export type MemoryHistoryRecord = { id: string; text: string; kind: string; topics: string[] };
/** One change to memory, with the records as they were before it: what Undo puts back. */
export type MemoryHistoryEntry = { id: number; at: string; actor: "auto" | "operator" | string; action: "merge" | "replace" | "edit" | "recategorise" | "topic" | string; summary: string; undone_at: string | null; before: MemoryHistoryRecord[]; after: MemoryHistoryRecord[] };

/** A folder a session's file pane may open, and whether the session may write there. */
export type SessionFolder = {
  id: string;
  path: string;
  label: string;
  env: "container" | "host";
  readonly: boolean;
  writable: boolean;
};

/** One folder of a project, as the host stores it. */
export type ProjectDir = {
  id: string;
  /** The absolute path, as the operator gave it. Shown, never edited in place. */
  path: string;
  label: string;
  /** Where the folder lives: inside the container the bot runs in, or on the machine around it. */
  env: "container" | "host";
  is_git: boolean;
  readonly: boolean;
  position: number;
  /** A scratch folder the installation made for itself rather than one the operator pointed at. */
  managed: boolean;
  /** Whether the bot can reach the folder from where it runs. False in Docker until the folder is mounted. */
  reachable: boolean;
  writable: boolean;
  /** Who could ever work in it: every agent, only what runs in a host terminal, or nothing yet.
   *  Sent by /api/projects; a session's own copy of its project leaves it out. */
  reach?: FolderReach;
};

export type FolderReach = "agents" | "terminals" | "none";

/** A move of a folder between the container and the host, as /api/folder-moves follows it. */
export type FolderMoveJob = {
  id: string;
  project_id: string;
  folder_id: string;
  direction: "to_host" | "to_container";
  source: string;
  destination: string;
  remove_original: boolean;
  /** preparing → copying → verifying → switching → cleaning → done; or failed, cancelled, or
   *  interrupted (Daedalus restarted in the middle; the folder is where it was). */
  state: "preparing" | "copying" | "verifying" | "switching" | "cleaning" | "done" | "failed" | "cancelled" | "interrupted";
  active: boolean;
  total_bytes: number;
  done_bytes: number;
  total_files: number;
  error: string;
  /** What the move could not do and the operator may want to: a copy left behind, a worktree to repair. */
  notes: string[];
  skipped: { path: string; reason: string }[];
  skipped_count: number;
  original_removed: boolean;
  started_at: number;
  finished_at: number | null;
  /** What the move left at its destination: "" nothing, "pending" a partial copy still to be removed
   *  (before a move into the same place, or once the host terminal answers), "manual" one to delete by hand. */
  leftover?: "" | "pending" | "manual";
};

/** What a move of the folder would be, before it starts: GET /api/projects/{id}/folders/{id}/move. */
export type FolderMovePlan = {
  project_id: string;
  folder_id: string;
  /** Empty when the folder cannot move at all (`problem` "not_movable"). */
  direction: "to_host" | "to_container" | "";
  source: string;
  env: "container" | "host";
  /** The proposed place: `~/Daedalus/projects/<name>` on the host, or under the workspaces root. */
  destination: string;
  destination_editable: boolean;
  host_home: string;
  problem: "" | "not_movable" | "host_down" | "host_outdated" | "busy";
  detail: string;
  blockers: string[];
  /** A move of this folder that is still running. */
  job: FolderMoveJob | null;
  /** An earlier move of the folder to the host whose unfinished copy is at `destination` still; a
   *  move into the same place removes it first. */
  leftover?: { job_id: string; destination: string; state: string } | null;
  /** What the move would carry, and what it would leave out and why, read before it starts. */
  counts?: { files: number; dirs: number; symlinks: number; bytes: number } | null;
  skipped?: { path: string; reason: string }[];
  skipped_count?: number;
};

/** Where a folder of this installation may live, from /api/project-environments. */
export type ProjectEnvironments = {
  /** The environment the bot itself runs in: its agents work in folders of this one. */
  local: "container" | "host";
  available: ("container" | "host")[];
  host_bridge: boolean;
  docker: boolean;
  /** A host bridge is installed in a Docker installation, whether or not it answers now. */
  host_configured?: boolean;
  /** Where a new project's own folder is made, and the home folder, to show that path as `~/…`. */
  workspaces_root?: string;
  home?: string;
};

export type OrchestratorSettings = {
  enabled: boolean;
  session_id: string;
  model: string;
  effort?: string;
  autonomy: "ask" | "normal" | "full";
  concurrency: number;
  concurrency_cap: number;
  telegram_topic_id: number;
};

/** One runtime of a project's member route, in order; an empty model is the runtime's own default. */
export type RouteEntry = { runtime: "claude" | "codex" | "grok" | "opencode" | "pi" | "cursor" | "daedalus"; model: string };

export type Project = {
  id: string;
  entity_revision?: number;
  name: string;
  created_at: string;
  settings: { snapshots: boolean; system?: string; ephemeral?: boolean; default_env?: "container" | "host"; setup_command?: string; member_route?: RouteEntry[]; orchestrator?: OrchestratorSettings;
    /** Put away by the operator: hidden from the lists and its coordinator not woken, nothing deleted. */
    archived?: boolean };
  /** Non-empty on a project the installation made for itself: "companion" is the companion's. It cannot be moved or removed. */
  system?: string;
  /** In order; the first is the primary folder, where an agent works unless it is given another. */
  folders: ProjectDir[];
  /** The operator's own chats, as the sidebar shows them; the orchestrator's and the staff's sessions are not here. */
  sessions: { id: string; title: string; running?: boolean }[];
  /** What a removal takes with it, for the confirmation to say. */
  machinery?: { orchestrator: boolean; staff: number; tasks: number; archived_chats: number };
  /** "dispatcher" while the main orchestrator is setting the project up. */
  setup_by?: string;
};

/** A project as a session names it: everything but the list of agents, which a session view has no use for. */
export type ProjectRef = Omit<Project, "sessions">;

/** A project in the agents listing: the project, and how many agents are in it — counted over the
 *  whole table, not over the page of rows beside it. */
export type ProjectFolder = ProjectRef & { members?: number; total: number; active: number; loops: number; last_message_at: string; orchestrator?: Orchestration | null;
  /** When the project, or the chat it is the scratch project of, was pinned to the top of the
   *  sidebar; empty or absent when it is not pinned. The newest pin is listed first. */
  pinned_at?: string;
  /** Its place in the pinned block, which sorts by it before the pin's time (groups.ts, `pinKeys`). */
  pin_position?: number };

/** What the agents list says about a project whose orchestrator is on: it is drawn as one entry. */
export type Orchestration = { enabled: boolean; session_id: string; staff: number; working: number; needs_you: number };

/** A pending decision of a project: a staff member's question or permission, or one of the orchestrator's own. */
export type Ask = {
  id: string;
  short_id: string;
  /** Null only for the main orchestrator's confirmation of a project that does not exist yet. */
  project_id: string | null;
  origin: "staff" | "orchestrator" | "dispatcher" | "session";
  kind: "question" | "permission" | "folder" | "project";
  staff_id: string | null;
  task_id: string | null;
  text: string;
  /** A few words naming the decision; empty on older requests and staff requests. */
  title?: string;
  /** The title, or the text's first line: what a list shows the request by. */
  heading?: string;
  detail: { options?: string[]; urgent?: boolean; multi?: boolean; [k: string]: unknown };
  routed_to: "orchestrator" | "operator";
  suggestion: string;
  created_at: string;
  resolved_at: string | null;
  resolved_by: string | null;
  /** ``outcome`` is what came of an approval, in the host's words; ``error`` the bare reason it failed. */
  resolution: { allow?: boolean | null; text?: string; selected?: string[]; note?: string; via?: string; closed?: string; by?: string; outcome?: string; error?: string };
  /** The main orchestrator's dispatch this request is shown under, in its chat as well as the project's. */
  dispatch_id?: string | null;
};

/** A piece of work the main orchestrator handed to a project, and where it stands. */
export type Dispatch = {
  id: string;
  project_id: string;
  project_name?: string;
  seq: number;
  kind: "work" | "setup";
  title: string;
  text: string;
  status: "open" | "done" | "blocked" | "cancelled";
  result: string;
  created_at: string;
  updated_at: string;
  closed_at: string | null;
  stalled_at: string | null;
  last?: DispatchMessage | null;
};

export type DispatchMessage = { id: number; dispatch_id: string; at: string; author: "dispatcher" | "orchestrator" | "operator" | "system"; kind: string; text: string };

/** A request as the main chat shows it: the row, the project's name, who asked, and whether it acts on the host. */
export type MainAsk = Ask & { project_name: string; asker: string; host: boolean };

/** One entry of the operator's list (GET /api/questions): a request with what the list draws it by —
 *  its heading, who asks, its options, whether several may be chosen, whether it acts
 *  on the host, whether "Always" exists for it — and the section it sits in. */
export type WaitingQuestion = Ask & {
  project_name: string;
  asker: string;
  section: "requests" | "questions";
  options: string[];
  multi: boolean;
  host: boolean;
  always: boolean;
  /** The MCP server whose every tool "Always" can allow at once, or empty. */
  always_server?: string;
  urgent: boolean;
  /** Whether an answer may bring files: a question of an agent session (a side question, the orchestrator's own). */
  files?: boolean;
  /** The session that left a side question; null for every other request. */
  session_id?: string | null;
  /** The operator's language, which the card's "Translate" asks for; absent on a host without it. */
  translate_into?: string;
  /** Answered, and its typed words still with the translator on their way to the session (`to`, the
   *  agent's language): the card shows the answer as translating until it gets there or comes back open. */
  translating?: { to: string; id: string };
};

/** One answer of a batch sent from the list. `files` are the places of its files among the batch's uploads. */
/** Who settled a waiting question elsewhere: `operator`, `orchestrator`, or `system` when it was withdrawn. */
export type PendingAnswered = { by: string; text: string; via?: string };

export type QuestionAnswer = { ask_id: string; selected?: string[]; text?: string; note?: string; allow?: boolean; always?: boolean; server?: boolean; files?: number[] };

/** What the host did with one answer of a batch. */
export type QuestionOutcome = {
  ask_id: string;
  short_id?: string;
  state: "answered" | "conflict" | "refused" | "missing";
  applied?: boolean;
  delivered?: boolean;
  error?: string;
  answered_by?: string;
  withdrawn?: boolean;
  ask?: Ask;
  /** The answer was taken and its typed words are with the translator; `to` is the agent's language. */
  translating?: { to: string };
};

/** What GET /api/main answers: the main orchestrator's chat as the app draws it. */
export type MainView = { session_id: string; dispatches: Dispatch[]; asks: MainAsk[]; questions: number; setup: { project_id: string; name: string }[] };

/** One entry of a project's journal: who wrote it, what kind, and what it refers to. */
export type JournalEntry = { id: number; at: string; author: "operator" | "orchestrator" | "staff" | "system"; kind: string; text: string; refs: Record<string, string>; lifted?: boolean };

export type BriefSection = { section: string; body: string; updated_at: string | null; updated_by: string | null };

/** A message sent to a staff member, and how far it got. */
export type StaffMessage = { id: string; staff_id: string; staff_session_id?: string | null; origin: "orchestrator" | "operator" | "agent"; text: string; mode: MessageTiming; state: MessageState; attempts: number; created_at: string; updated_at: string; error: string; delivery?: StaffDelivery };
/** When a message to staff goes in: into the running turn, after it, or stopping it first. */
export type MessageTiming = "now" | "after_turn" | "interrupt";
export type MessageState = "queued" | "written" | "submitted" | "acknowledged" | "failed";

/** One side of a message between agents of a project: a member, the orchestrator, or a terminal. */
export type AgentParty = { kind: string; staff_id: string | null; session: string; name: string };
/** What became of a message between agents: it went, was refused or failed; a waited-for one is then
 *  answered or unanswered. */
export type AgentMessageState = "sent" | "refused" | "failed" | "answered" | "unanswered";
/** One SendToAgent, as `GET /api/projects/{id}/agent-messages` lists it. `kind` "reply" is an answer
 *  handed to a sender that waited; `delivery` is the receipt of the staff message it went as. */
export type AgentMessage = {
  id: string;
  project_id: string;
  kind: "message" | "reply";
  sender: AgentParty;
  target: AgentParty;
  hop: number;
  parent_id: string | null;
  text: string;
  wait_s: number;
  state: AgentMessageState;
  detail: string;
  staff_message_id: string | null;
  delivery: MessageState | "";
  created_at: string;
  updated_at: string;
};
export type AgentMessagePage = { messages: AgentMessage[]; more: boolean };

/** How a message reached a command-line member: pasted or by pointer, the Enters it took, when each state was reached. */
export type StaffDelivery = { via: string; degraded_to: string; enters: number; written_at: string | null; submitted_at: string | null; acknowledged_at: string | null };

/** What a command-line agent can do, as `daedalus/harness/capabilities.py` has it. The views decide by
 *  these fields, never by the harness's name, so a sixth CLI needs a row there and nothing here. */
export type HarnessCapabilities = {
  harness: string;
  label: string;
  status_channel: string;
  status_channel_label: string;
  steer: "native" | "tui_queue" | "degrade_to_queue" | "cancel_and_send";
  permissions: "structured" | "hook_then_keys" | "keys" | "none";
  questions: "structured" | "hook" | "none";
  team_tools: "mcp" | "extension" | "none";
  first_prompt: "argv" | "channel";
  interrupt: "keys" | "structured";
  companion: boolean;
  tested_versions: [string, string];
  supported_major: number;
  /** The host keeps an "Always" for an MCP tool as the member's rule, and one may cover a whole server. */
  standing_rules?: boolean;
};

/** Whether the host still hears a staff member (`daedalus/harness/health.py`). */
export type ChannelHealth = {
  team_tools: "connected" | "missing" | "waiting" | "builtin" | "none";
  last_hook_at: string | null;
  last_team_call_at: string | null;
  last_signal_at: string | null;
  silent_s: number | null;
  silence_after_s: number;
  silent: boolean;
  last_message: { id: string; state: MessageState } | null;
  last_acknowledged_at: string | null;
  problems: ("team_tools_missing" | "silent" | "message_failed")[];
  level: "ok" | "warn";
};

/** One step of a member's newest attempt and why it stands there (`daedalus/harness/conditions.py`).
 *  A `false` with a `deadline` is a wait still running; without one, a step that failed. */
export type MemberCondition = {
  /** "running" is the session's own: present only while its idle CLI is suspended. */
  name: "prepared" | "spawned" | "authenticated" | "ready" | "first_output" | "reported" | "running";
  status: "true" | "false" | "unknown";
  reason: "done" | "waiting" | "timed_out" | "pending" | "not_reached" | "reported" | "turn_ended" | "ended" | "not_yet" | "suspended";
  message: string;
  since: string | null;
  deadline: string | null;
  params: { took_s?: number | null; elapsed_s?: number | null; allowed_s?: number | null; last_signal_at?: string | null; outcome?: string; state?: string; end_reason?: string; idle_minutes?: number };
};

/** `GET /api/staff/{id}/session`: the member's live session as its runtime knows it. */
export type StaffSessionView = {
  staff: { id: string; name: string; harness: string; project_id: string };
  session: { id: string; status: string; waiting_for: string; status_at: string; started_at: string; terminal_id: string | null; task_id: string | null; branch: string | null; worktree_path: string | null; pause_requested: boolean; cli_session_id?: string | null; last_signal_at?: string | null } | null;
  capabilities?: HarnessCapabilities | null;
  launch?: { harness: string; model: string; effort: string; agent: string; permission_mode: string; env: string | null; version: string | null; launch_id: string | null; companion_terminal_id: string | null; worktree: string | null; branch: string | null; task_id: string | null };
  channel?: Record<string, unknown>;
  health?: ChannelHealth | null;
  /** The steps of the newest attempt, of the last session when none is live. */
  conditions?: MemberCondition[];
  requests?: Ask[];
  /** The operator's standing grants to the member ("Always"), as its CLI's allow rules. */
  rules?: StandingRule[];
  usage?: StaffUsage | null;
  /** How each of the member's settings is kept, for its next launch; there with or without a session. */
  kept?: KeptLine[];
};

/** One setting and what keeps it: the host, the CLI's own mode, only a request in the prompt, or
 *  nothing. Codes, worded by the app; ``mode`` is the CLI mode or level the line names. */
export type KeptLine = { setting: "folder" | "asking" | "network" | "scope"; kept: "host" | "cli" | "prompt" | "none"; reason: string; mode: string };

/** What a command-line member's turns cost, read from its CLI's transcript after each turn. A field
 *  the CLI does not report is null or empty, never a guess. */
export type StaffUsage = {
  input_tokens?: number;
  output_tokens?: number;
  cache_read_tokens?: number;
  cost_usd?: number | null;
  window_used_pct?: number | null;
  source?: "metered" | "subscription";
  context_tokens?: number | null;
  context_window?: number | null;
  windows?: { minutes: number; used_pct: number }[];
  replies?: number;
  at?: string;
  transcript_ref?: string;
  [k: string]: unknown;
};

/** One standing grant: `mcp__<server>__<tool>` for one tool, `mcp__<server>` for every tool of a server. */
export type StandingRule = { rule: string; created_at: string; created_by: string };

/** One turn of a command-line member's transcript, read from its CLI's own store. */
export type StaffTurn = {
  index: number;
  role: "user" | "assistant" | "orchestrator" | "system";
  text: string;
  tools: { name: string; summary: string; ok: boolean | null }[];
  started_at: string;
  ended_at: string;
  usage: { input_tokens: number; output_tokens: number; cache_read_tokens: number; cost_usd: number | null } | null;
};

export type StaffEventRow = { seq: number; at: string; type: string; payload: Record<string, unknown> };

export type StaffChanges = { files: { path: string; added: number | null; removed: number | null }[]; added: number; removed: number; untracked: string[]; base?: string; detail?: string };

/** What GET /api/sessions answers: a page of agents and the project folders they are in. */
export type SessionList = {
  sessions: SessionSummary[];
  projects: ProjectFolder[];
  /** The sidebar's groups, in the operator's order (groups.ts). Absent from an older host. */
  groups?: SidebarGroup[];
  next_cursor?: string | null;
};

/** A named, coloured place in the sidebar for projects and chats of one theme. `items` are project
 *  ids, a chat's being its scratch project's, as a pin is keyed; an item is in one group at most. */
export type SidebarGroup = { id: string; name: string; color: GroupColor; pinned_at: string; pin_position?: number; position: number; created_at: string; items: string[] };
export type GroupColor = "violet" | "orange" | "cyan" | "green" | "rose";

export type AsrStatus = { configured: boolean; reason: string; provider: string; model: string; max_seconds: number; autosend: boolean; transcriber?: string; fallback?: string };

export type SlashCommand = { name: string; args: string; description: string; scope: string; confirm: boolean };
export type SkillEntry = { id: string; name: string; description: string };

export type Question = {
  question: string;
  header?: string;
  /** `preview`: text (a diagram, a mockup, a snippet) the card shows beside the list for the chosen option. */
  options?: { label: string; description?: string | null; preview?: string | null }[];
  multiSelect?: boolean;
  allow_custom?: boolean;
  /** The question in the operator's language when the agent works in another: shown in place of the
   *  original, in the same order as `options`. The answer still names the original labels. */
  translation?: { question: string; options: { label: string; description: string }[] };
};

/** How many notifications want the operator: unseen ones worth a badge, and open requests. */
export type NotificationSummary = { unseen: number; needs_you: number };

/** `description` says what the button does, in the operator's language; only a producer that knows sets
 *  it, so a button without one is drawn without one rather than with a guess. */
export type NotificationAction = { id: string; label: string; style: "primary" | "default" | "danger" | "ghost"; quick: boolean; description?: string };

/** One entry of the notification centre, as `/api/notifications` and the `notify` event carry it. */
export type Notification = {
  id: number;
  at: string;
  updated_at: string;
  category: string;
  kind: string;
  level: "quiet" | "normal" | "urgent";
  tone: "ok" | "info" | "warning" | "error";
  title: string;
  body: string;
  link: string;
  session_id: string | null;
  run_id: string | null;
  project_id: string | null;
  staff_id: string | null;
  terminal_id: string | null;
  source: string;
  dedupe_key: string | null;
  /** What answers it (`ask:…`, `policy:…`); an entry with one is open until it is resolved. */
  request_ref: string | null;
  count: number;
  actions: NotificationAction[];
  seen: boolean;
  resolved: string | null;
  needs_you: boolean;
  delivered: Record<string, unknown>;
  /** The setting the entry is about, read by the host from its link: the toast's button to the row. */
  setting?: { page: string; key: string } | null;
};

export type NotificationPage = { entries: Notification[]; next_before: number | null; summary: NotificationSummary };

/** One event of the host's stream (`/api/events`). `seq` is 0 for an event the host does not keep. */
export type AppEvent = {
  seq: number;
  at: string;
  type: string;
  project_id: string | null;
  session_id: string | null;
  staff_id: string | null;
  terminal_id: string | null;
  payload: Record<string, any>;
};

export type Proposal = {
  id: string;
  repo: string;
  branch: string;
  pr_number: number | null;
  pr_url: string | null;
  title: string;
  summary: string;
  status: string;
  reason: string | null;
  created_at: string;
  /** The chat that made the change and when it was decided; rows from before these were kept have none. */
  session_id?: string | null;
  decided_at?: string | null;
};

/** What a watch waits for: ``event`` and the fields that kind of event has (the host adds the ids and
 *  the names it resolved, such as ``staff_id`` and ``terminal_title``). */
export type WatchWhen = {
  event: string;
  staff?: string;
  staff_id?: string;
  minutes?: number;
  task?: string;
  task_id?: string;
  to?: string;
  terminal?: string;
  terminal_title?: string;
  regex?: string;
  folder?: string;
  folder_label?: string;
  branch?: string;
  provider?: string;
  repo?: string;
  conclusion?: string;
};

export type WatchThen = { action: "wake" | "tell" | "notify"; note?: string; staff?: string; text?: string; when?: MessageTiming; title?: string; level?: string };

/** A project's watch (``/api/projects/{id}/watches``): "when X, do Y", bounded by a cooldown. */
export type ProjectWatch = {
  id: string;
  project_id: string;
  when: WatchWhen;
  then: WatchThen;
  cooldown_minutes: number;
  once: boolean;
  note: string;
  created_by: "orchestrator" | "operator";
  created_at: string;
  last_fired_at: string | null;
  fire_count: number;
  enabled: boolean;
  /** Why it switched itself off: "once", or the hourly limit, or a pattern the terminal refused. */
  stopped: string;
  last_error: string;
  describe: string;
  condition_revision?: number;
  authority_state?: "current" | "needs_approval" | "capability_unavailable";
  deadline_at?: string | null;
  latest_delivery?: { id: string; status: "pending" | "reconciling" | "delivered" | "failed" | "cancelled"; receipt_id: string | null; last_error: string | null; created_at: string } | null;
};

export type WatchList = { watches: ProjectWatch[]; max: number; min_cooldown_minutes: number; providers: string[]; collection_revision?: number; project_entity_revision?: number };

/** A project orchestrator's wake-up (``/api/projects/{id}/wakeups``): a schedule that wakes it with a note. */
export type Wakeup = {
  id: string;
  note: string;
  cron: string | null;
  at: string | null;
  next_run_at: string | null;
  last_run_at: string | null;
  enabled: boolean;
  set_by: "orchestrator" | "operator";
  created_at: string;
  schedule_revision?: number;
};

export type Schedule = {
  id: string;
  name: string;
  run_in?: string;
  cron: string | null;
  run_at: string | null;
  prompt: string;
  enabled: number;
  next_run_at: string | null;
  last_run_at: string | null;
  last_summary: string | null;
  kind: "agent" | "message" | "lazy" | "wake";
  target_session: string | null;
  created_by_session?: string | null;
  active_session_id?: string | null;
  failure_count: number;
  last_error: string | null;
  authority_state?: "current" | "needs_approval";
  schedule_revision?: number;
  project_id?: string | null;
};

export type HeartbeatStatus = {
  enabled: boolean;
  armed: boolean;
  interval_minutes: number;
  active_hours: string;
  preset: string;
  /** How hard a heartbeat run thinks: "" the model's own, "none", or an effort. */
  effort?: string;
  max_runs_per_day: number;
  last_run: string | null;
  runs_today: number;
  session_id: string | null;
  running: boolean;
  file: string;
  text: string;
  template?: string;
};

/** Whether an endpoint can authenticate, as the key proxy (or, for a direct endpoint, the configuration) says. */
export type ProviderKeyState = {
  via_proxy: boolean;
  /** `null` only when nothing could answer — the key proxy is down. */
  key_held: boolean | null;
  key_kind: "api_key" | "cli_login" | "endpoint";
  ready: boolean;
};

/**
 * Said on the window when an endpoint's key was saved or forgotten, so a screen showing key state
 * that the change did not come from (Add a model, open beside Settings) asks again.
 */
export const PROVIDER_KEYS_CHANGED = "daedalus:provider-keys";

export function announceProviderKeys(): void {
  window.dispatchEvent(new Event(PROVIDER_KEYS_CHANGED));
}

export type ProviderConf = {
  kind: string;
  name?: string;
  base_url: string;
  timeout_seconds: number;
  temperature?: number | null;
  api_key?: string; // always "" from the API — stored keys are masked
  api_key_set?: boolean;
  pricing?: Record<string, unknown>;
  /** `subscription` is a prepaid plan (OpenCode Go): recorded at $0 and never counted against a dollar cap. */
  billing?: "metered" | "subscription";
};

/** Per million tokens; null where nothing knows the rate. */
export type Rates = { input: number | null; output: number | null; cache_hit: number | null };

/** One model's price as the host reports it: the operator's own (`manual`) or the default, and why. */
export type PriceView = Rates & {
  manual: boolean;
  /** Paid for up front: recorded at $0 and never counted against a cap. */
  plan: boolean;
  plan_default: boolean;
  /** Why it is a plan without the operator saying so: the provider's billing, a CLI login, a local model. */
  plan_source: "" | "provider" | "login" | "local";
  /** The provider or the hardware decides, not this model's setting. */
  plan_locked: boolean;
  /** The endpoint states the real charge of each call, which is booked over any price here. */
  states_bill: boolean;
  default: Rates & { source: "route" | "config" | "builtin" | "catalog" | null };
};

export type SubagentModelsMode = "all" | "session" | "chosen";
export type SubagentModelsChoice = { mode: SubagentModelsMode; presets: string[]; effort?: string };

/** A session's list of models its helpers may run on (`/api/sessions/{id}/subagent-models`). */
export type SubagentModelsView = SubagentModelsChoice & {
  /** The session has no choice of its own and follows the default from Settings. */
  inherited: boolean;
  /** Set by the session that started this one. */
  from_parent: boolean;
  allowed: string[];
  default: SubagentModelsChoice;
  session_preset: string | null;
  options: { id: string; label: string }[];
};

/** A session's quick-agent models (`/api/sessions/{id}/quick-models`), the first being the default. */
export type QuickModelsView = {
  presets: string[];
  /** The session has no list of its own and follows the default from Settings. */
  inherited: boolean;
  /** What can run now, in order: the chosen ones whose provider is there. Empty: QuickAgent is off here. */
  allowed: string[];
  default: string[];
  options: { id: string; label: string }[];
};

/** What a quick agent waits for the operator to do in the browser, inside its call: a hand-over (its
 *  reason: captcha, login, two_factor, payment, confirm, other), the private sign-in form (`login`) or
 *  the move into their Chrome (`chrome`). `until` is when the wait gives up and the request is withdrawn. */
export type QuickWait = { kind: string; what: string; group_id: string; until: string };
/** One of a session's quick agents and the tool call it answers (`/api/sessions/{id}/quick-agents`). */
export type QuickAgentRow = { session_id: string; call: string; created_at: string; running: boolean; waiting?: QuickWait };

export type ContextWindowSource = "manual" | "provider" | "catalog" | "table" | "error" | "default";

/** What each source knows about one preset's window; null where it knows nothing. */
export type ContextWindowSources = { provider?: number | null; catalog?: number | null; table?: number | null; error?: number | null };

export type Preset = {
  provider: string;
  model: string;
  label: string;
  thinking: boolean;
  reasoning_effort: string;
  images: boolean;
  free_only?: boolean;
  context_window: number;
  /** Where the window came from: the operator (`manual`), or the resolver and which of its sources. */
  context_window_source?: ContextWindowSource;
  max_output_tokens: number;
  /** Tool groups on demand held back for this model; absent or null follows what the model is known for. */
  on_demand_tool_groups?: boolean | null;
  /** OpenRouter's endpoint slugs the model is limited to; empty leaves the routing to OpenRouter. */
  openrouter_providers?: string[];
  /** Which of those OpenRouter no longer lists. */
  openrouter_providers_gone?: string[];
  /** The subscription account the model's calls use; empty for the subscription's default account. */
  account?: string;
  /** Starred by the operator: the model picker lists it under Favourites, ahead of the providers. */
  favourite?: boolean;
};

/** One probe of Check models: `ok` and `slow` answered (in `ms`), `broken` was refused in words about the
 *  model, `failed` is any other failure, with its reason in `detail`. */
export type ModelCheck = { state: "ok" | "slow" | "broken" | "failed"; detail: string; ms?: number; at: string };

/** A preset's mark. `broken` carries the upstream's own message; `slow` the median wait over recent calls;
 *  an empty state is nothing known yet. */
export type ModelHealth = { state: "" | "ok" | "slow" | "broken"; detail: string; at?: string; median_ms?: number; calls?: number; check?: ModelCheck };

export type ModelCheckResult = { checked_at: string; results: Record<string, ModelCheck>; health: Record<string, ModelHealth> };

/** The operator's levels for what the agent does in the world (`[action_rules]`). */
export type ActionRulesSettings = {
  levels: Record<string, string>;
  review: string[];
  review_preset: string;
  review_effort?: string;
  review_timeout_seconds: number;
  injection_model: boolean;
  injection_preset: string;
  injection_effort?: string;
};

/** One background role and the model it runs on now (daedalus/host/background_roles.py). */
export type BackgroundRole = {
  id: string;
  setting: string;
  preset: string;
  label: string;
  chosen_by: "setting" | "unlisted" | "translation" | "vision" | "guess" | "cheapest" | "none" | "same_model" | "same_route" | "recommended" | "chat" | "off";
  billing: "" | "subscription" | "local" | "metered";
  usd_per_mtok: number | null;
  /** What the role took before the cost rule, when the rule chose differently; "" when chosen in Settings. */
  before?: string;
};

export type Settings = {
  revision: string;
  /** The language every answer is written in; "auto" answers in the operator's own. */
  answer_language?: string;
  /** "rich" (the default: the blocks the app draws) or "plain" Markdown. */
  answer_style?: string;
  model: { preset: string; chain: string[]; auto_fallback: boolean; fallback_to_session?: boolean };
  presets: Record<string, Preset>;
  /** Per preset, what each reasoning level is sent as on its model (level → sent); empty for a model the host does not know. */
  effort_levels?: Record<string, Record<string, string>>;
  /** What each preset left to its model does with the tool groups on demand, as the host knows the model. */
  on_demand_defaults?: Record<string, boolean>;
  /** Per preset, what every context-window source says, so the settings can explain the number. */
  context_window_sources?: Record<string, ContextWindowSources>;
  /** Per preset, whether its model is broken or slow, from the calls made and the last Check models. */
  model_health?: Record<string, ModelHealth>;
  /** What each preset costs and where that comes from, by preset id. */
  prices?: Record<string, PriceView>;
  /** Every background role and the model it resolves to now, with why. */
  background_roles?: BackgroundRole[];
  providers: Record<string, ProviderConf>;
  provider_kinds?: string[];
  /** `stale_default`: the saved rules are an earlier default (perhaps with lines of their own); `proposed` is the new
   *  default with those lines after it, `diff` the change to it. Absent or null otherwise. */
  prompt: { rules: string; default_rules?: string; stale_default?: { proposed: string; diff: string } | null };
  /** `image_view`: how ImageView shows a picture when the agent names no mode; `keep_images`: how many of the
   *  newest pictures tools returned still ride in each request. */
  vision: { preset: string; effort?: string; max_output_tokens: number; image_view?: "native" | "describe"; keep_images?: number };
  /** A project orchestrator's defaults. `strongest` is what an empty `preset` means, sent by the host. */
  orchestrator?: { preset: string; effort?: string; strongest?: string };
  dispatcher?: { preset: string; effort?: string; middle?: string; stalled_minutes?: number };
  asr: { provider: string; url: string; api_key: string; api_key_set?: boolean; model: string; language: string; timeout_seconds: number; max_seconds: number; autosend: boolean; transcriber?: string; fallback?: string; chunk_seconds?: number;
    /** Tidying a transcript before it is shown, by a model chosen here ("" chosen by price), with its effort. */
    cleanup?: boolean; cleanup_preset?: string; cleanup_effort?: string };
  tools: {
    web: { fetch_timeout_seconds: number; proxy: string; user_agent: string; fetch_max_chars: number; search: WebSearchConf };
    exec: { max_output_chars: number; background_after_seconds: number };
  };
  self_change: { approval: string; auto_rebuild: boolean };
  limits: { max_iterations: number; tool_timeout_seconds: number; usd_per_day?: number; usd_per_run: number; usd_total: number; usd_total_per_provider: Record<string, number>; total_since: string };
  subagents?: { max_active: number; wait_timeout_minutes: number; linger_remind_minutes: number; models?: SubagentModelsChoice; quick_models?: string[]; quick_effort?: string; quick_wait_minutes?: number; operator_wait_minutes?: number };
  /** The disk guard: `workspace_soft_limit_gb` is the size past which a workspace is flagged, 0 for none. */
  disk?: { workspace_soft_limit_gb: number };
  usd_per_day?: number;
  balance: { enabled: boolean; poll_seconds: number; thresholds_usd: number[] };
  scheduler: { topic_mode: string; catch_up_missed: boolean; require_approval?: boolean };
  compaction: { auto_ratio: number; keep_recent_messages: number; max_words: number; chunk_tokens: number; min_messages: number; call_timeout_seconds: number; core_trigger_ratio: number; preset: string; effort?: string };
  /** The personal wiki (`[atlas]`); the host keeps more fields than these, which the page sends back as it got them. */
  atlas?: { enabled: boolean; concurrent_drops: number; compile_preset: string; compile_effort: string; vision_preset: string; vision_effort: string; max_file_mb: number; max_drop_mb: number; nightly: boolean; nightly_hour: number;
    usd_per_day?: number; usd_per_import?: number; confirm_import_usd?: number; auto_usd_per_mtok?: number; questions_open?: number; question_every?: number;
    chat_preset?: string; read_chats?: boolean; brief?: boolean; brief_time?: string; review_day?: string; review_time?: string; nudges_per_day?: number;
    brief_telegram?: boolean; brief_push?: boolean; life?: boolean; life_usd_per_day?: number;
    helpers?: boolean; helpers_where?: "container" | "host"; helpers_host_unasked?: boolean; helpers_usd_per_day?: number;
    enrich?: boolean; enrich_public_channels?: boolean; enrich_search_drops?: boolean; enrich_search_imports?: boolean;
    enrich_fetches_per_drop?: number; enrich_fetches_per_import?: number; enrich_kb_per_drop?: number; enrich_seconds_per_drop?: number;
    enrich_channel_posts?: number; enrich_channel_hours?: number };
  memory?: { classify_preset: string; classify_effort?: string; synthesis_effort?: string; sensitive_allowed: string[]; consolidate: boolean; auto_merge: boolean; search_chats?: boolean; generate?: boolean; synthesis_preset?: string; synthesis_usd_per_day?: number; paused?: boolean };
  /** `host_memory_cap`: what every program run on the host may use together: "60%", "24G" or "none". */
  terminals?: { running_cap: number; host_memory_cap?: string };
  browser?: BrowserSettings;
  action_rules?: ActionRulesSettings;
  /** The sidebar's pinned rows and its More launcher (navconfig.ts reads it). Missing on an older host. */
  navigation?: NavConfig;
  /** The helpers around the operator's messages; absent from a host older than them. */
  assist?: { predict: boolean; predict_preset?: string; predict_effort?: string; predict_usd_per_day?: number; auto_usd_per_mtok?: number; meeting_preset?: string; meeting_effort?: string };
  /** A chat's goal: the judge's model and effort, the caps on one goal, the judge's daily allowance. */
  goal?: GoalSettingsView;
  /** Talking to the agent in another language: the operator's own, the default for the agent, the
   *  translator's model ("" automatic, `suggested` naming what that resolves to) and its time limit. */
  /** `suggested` and `fallback_suggested` are the host's to say: what an empty preset and an empty fallback mean now. */
  translation?: { operator_language: string; agent_language: string; preset: string; effort?: string; fallback_preset?: string; blocking_timeout_seconds?: number; timeout_seconds: number; suggested?: string; fallback_suggested?: string };
  telegram: {
    mode: "topics" | "private" | null;
    forum_chat_id: number;
    verbosity: number;
    reactions: boolean;
    topic_status_emoji: boolean;
    stale_after_seconds: number;
    max_inbound_file_mb: number;
    forward_unknown_commands: boolean;
    slow_tool_seconds: number;
    photo_caption_wait_seconds: number;
  };
  providers_available: string[];
  /** Per endpoint, whether a credential really exists — the answer Add a model gets too. */
  provider_keys?: Record<string, ProviderKeyState>;
  search_backends?: SearchBackendInfo[];
  /** The key proxy's address when providers are reached through it, "" when they are reached directly. */
  keyproxy_base?: string;
};

export function telegram() {
  return tg();
}

/** A message of the chat's goal: `set` the operator's message that set it, `continue` a step of the judge's
 *  (its `turn` counted from when the goal was set or resumed), `resume` the turn a resume started, `choice`
 *  an option the operator picked, `answer` their words to the goal's question. */
export type GoalMark = { kind: "set" | "continue" | "resume" | "choice" | "answer"; label?: string; question?: string; turn?: number };

/** Where a goal stands: at work, held by the operator or the host, or over — reached, out of reach, stopped at a cap. */
export type GoalStatus = "active" | "paused" | "done" | "impossible" | "capped";

/** The chat's goal as the host keeps it. `note` is the judge's last word on the progress while it is active,
 *  why it is held while paused, and its closing words once over. `waiting` is set while an active goal is held
 *  by something only the operator can answer, `working` while a turn of it runs. */
export type SessionGoal = {
  id: string;
  objective: string;
  status: GoalStatus;
  note: string;
  turns: number;
  max_turns: number;
  max_minutes: number;
  usd_cap: number;
  spent_usd: number;
  started_at: string;
  created_at: string;
  ended_at: string | null;
  waiting: boolean;
  working: boolean;
};

/** The line in the conversation that says what became of the goal. */
export type GoalEvent = { event: "done" | "impossible" | "capped" | "paused" | "resumed" | "cleared"; objective: string; note: string; turns: number };

/** Settings → Chat: the goal's configuration. */
export type GoalSettingsView = { preset?: string; effort?: string; max_turns: number; max_minutes: number; usd_per_goal: number; stall_turns: number; usd_per_day: number };

/** What Settings shows beside the goal's configuration. */
export type GoalOverview = { preset: string; usd_per_day: number; spent_today: number; verdicts_today: Record<string, number>; active: number };

/** The operator's style profile as learned from their own messages. */
export type UserStyle = { summary: string; learned: number; updated_at: string; max_chars: number };

/** One conversation over an agent link, as the operator takes it out: `talk` is ours at another door, `guest` a
 *  guest's at ours, named by its link. */
/** `conversation`: one guest's of a link several guests share; without it the door's newest. */
export type LinkExportTarget = { kind: "talk" | "guest"; id: string; conversation?: string };
/** What "To notes" made: the note's id in the chat that owns the conversation. */
export type LinkExportNote = { note_id: string; session_id: string; title: string };

export function linkExportPath(target: LinkExportTarget): string {
  const id = encodeURIComponent(target.id);
  return target.kind === "talk" ? `/api/agent-talks/${id}/export` : `/api/guest/links/${id}/export`;
}

/** The query that picks one guest's conversation, joined after any other query the call has. */
function guestPick(target: LinkExportTarget, joiner: "?" | "&"): string {
  return target.conversation ? `${joiner}conversation=${encodeURIComponent(target.conversation)}` : "";
}

/** The export's zip and the name the host gave it. Fetched with the app's credential, which a plain link would not carry. */
export async function linkExportZip(target: LinkExportTarget, language: string): Promise<{ blob: Blob; name: string }> {
  const response = await authedFetch(`${linkExportPath(target)}?lang=${encodeURIComponent(language)}${guestPick(target, "&")}`);
  if (!response.ok) throw await archiveError(response);
  const disposition = response.headers.get("content-disposition") ?? "";
  const encoded = /filename\*=utf-8''([^;]+)/i.exec(disposition)?.[1];
  const plain = /filename="([^"]+)"/i.exec(disposition)?.[1];
  let name = plain ?? "conversation.zip";
  try {
    if (encoded) name = decodeURIComponent(encoded);
  } catch { /* a malformed name keeps the plain one */ }
  return { blob: await response.blob(), name };
}

export function linkExportNote(target: LinkExportTarget, language: string): Promise<LinkExportNote> {
  return call<LinkExportNote>("POST", `${linkExportPath(target)}/note${guestPick(target, "?")}`, { lang: language });
}
