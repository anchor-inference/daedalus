// The Telegram account as the sources screen reads it: the shapes the host answers, the step of the
// sign-in a login's state means, and an import's progress with its flood-wait countdown. Pure, so the
// tests walk the sign-in without a browser.

export type TgLoginState = "idle" | "qr_waiting" | "code_sent" | "password_required" | "done" | "failed" | "expired";
export type TgError = { code: string; message: string; retry_after?: number };
export type TgLogin = {
  state: TgLoginState;
  method: "qr" | "phone" | null;
  qr_svg?: string;
  expires_at?: string;
  phone_masked?: string;
  code_via?: string;
  password_hint?: string;
  error: TgError | null;
  updated_at: string;
};
export type TgAccount = { id: string; user_id: string; username: string; display_name: string; phone_masked: string; status: "active" | "error"; error: string };
export type TgChatKind = "saved" | "private" | "bot" | "group" | "channel";
export type TgChat = { id: string; title: string; kind: TgChatKind; username: string; unread_count: number; last_message_at: string; policy: "allowed" | "denied" | "default"; readable: boolean };
export type TgJobStatus = "running" | "paused" | "done" | "failed" | "cancelled";
export type TgJob = {
  id: string;
  chat_id: string;
  chat_title: string;
  source_kind: "tg_saved" | "tg_chat";
  status: TgJobStatus;
  total_estimated: number;
  processed_count: number;
  last_message_id: number;
  flood_wait_seconds: number;
  flood_wait_until: string | null;
  include_media: boolean;
  max_file_mb: number;
  since_date: string | null;
  /** Whether `total_estimated` counts the chosen range; when not, the page says "N so far". */
  total_known?: boolean;
  first_message_at?: string | null;
  last_message_at?: string | null;
  stats: Record<string, number>;
  skipped: { message_id: number; kind: string; size: number; reason: string }[];
  error: string;
  created_at: string;
  updated_at: string;
};
export type TgPolicy = { allowlist: string[]; denylist: string[] };
export type TgStatus = { configured: boolean; logged_in: boolean; account: TgAccount | null; login: TgLogin; policy: TgPolicy; imports: { running: TgJob | null; recent: TgJob[] } };

export const TG_STATUS_KEY = "/api/atlas/telegram/status";
export const TG_IMPORTS_KEY = "/api/atlas/telegram/imports";
export const tgChatsKey = (query: string, kind: string) => `/api/atlas/telegram/chats?query=${encodeURIComponent(query)}&kind=${kind}&limit=200`;

/** Where the sign-in is, as the screen draws it. */
export type WizardStep = "account" | "choose" | "qr" | "code" | "password" | "failed";

/** The step a login's state means. The phone number is typed in "choose", before any login exists;
 *  a failed or expired login is its own step, with its reason and a way to start again. */
export function wizardStep(status: Pick<TgStatus, "logged_in"> | null | undefined, login: TgLogin | null | undefined): WizardStep {
  if (status?.logged_in) return "account";
  switch (login?.state) {
    case "qr_waiting":
      return "qr";
    case "code_sent":
      return "code";
    case "password_required":
      return "password";
    case "failed":
    case "expired":
      return "failed";
    default:
      return "choose";
  }
}

/** The numbered stepper over the phone path: 1 number, 2 code, 3 password. */
export function phoneStage(step: WizardStep): 1 | 2 | 3 {
  return step === "password" ? 3 : step === "code" ? 2 : 1;
}

/** Every failure the host names, as the key of its sentence; an unknown code says the host's own words. */
export const TG_ERRORS = [
  "telegram_not_configured", "api_credentials_invalid", "already_logged_in", "login_in_progress", "no_login_in_progress", "phone_invalid", "phone_banned",
  "code_invalid", "code_expired", "password_invalid", "flood_wait", "not_logged_in", "session_revoked", "chat_not_allowed", "chat_not_found", "import_running",
  "job_not_found", "job_finished", "telegram_unavailable",
] as const;

export function tgErrorKey(code: string | undefined | null): string | null {
  return code && (TG_ERRORS as readonly string[]).includes(code) ? `atlas.tg.err.${code}` : null;
}

/** The `detail` of a failed Telegram request: `{code, message, retry_after}` from these routes, or
 *  FastAPI's own shape for a malformed body. */
export function tgErrorOf(error: unknown): TgError {
  const data = (error as { data?: Record<string, unknown> } | null)?.data;
  const detail = data?.detail;
  if (detail && typeof detail === "object" && "code" in (detail as Record<string, unknown>)) return detail as TgError;
  return { code: "", message: error instanceof Error ? error.message : String(error ?? "") };
}

/** How far an import is: a fraction for the bar (null while the size is not known), the seconds of a
 *  flood wait left at `now`, and whether it can be paused, resumed or cancelled. */
export function importProgress(job: Pick<TgJob, "status" | "processed_count" | "total_estimated" | "flood_wait_seconds" | "flood_wait_until" | "total_known">, now: number): { fraction: number | null; waitLeft: number; canPause: boolean; canResume: boolean; canCancel: boolean } {
  // An estimate that is not a count of the chosen range draws an indeterminate bar: a three-day import once showed
  // "12 of ~4657" from the chat's whole count, and looked as if it were about to read months.
  const known = job.total_known !== false && job.total_estimated > 0;
  const fraction = job.status === "done" ? 1 : known ? Math.min(1, job.processed_count / job.total_estimated) : null;
  let waitLeft = 0;
  if (job.status === "running" && job.flood_wait_seconds > 0) {
    waitLeft = job.flood_wait_until ? Math.max(0, Math.ceil((Date.parse(job.flood_wait_until) - now) / 1000)) : job.flood_wait_seconds;
  }
  return { fraction, waitLeft, canPause: job.status === "running", canResume: job.status === "paused", canCancel: job.status === "running" || job.status === "paused" };
}

/** A progress event folded into the job it is about: the event carries the moving parts only. */
export function applyProgress(job: TgJob, event: Partial<TgJob> & { job_id?: string }): TgJob {
  if (event.job_id && event.job_id !== job.id) return job;
  const next = { ...job };
  for (const key of ["status", "processed_count", "total_estimated", "total_known", "last_message_id", "flood_wait_seconds", "flood_wait_until", "stats", "error"] as const) {
    if (event[key] !== undefined) (next as Record<string, unknown>)[key] = event[key];
  }
  return next;
}

/** The skipped files of a job counted by reason, for one line under the bar. */
export function skippedSummary(stats: Record<string, number>): { reason: string; n: number }[] {
  return Object.entries(stats)
    .filter(([k, v]) => (k.startsWith("skipped_") || k === "failed_media") && v > 0)
    .map(([k, n]) => ({ reason: k.replace(/^skipped_/, ""), n }));
}

/** "12 of 14" while the range's count is known (and "12 of 12" once done), else "12 so far". */
export function countWords(job: Pick<TgJob, "status" | "processed_count" | "total_estimated" | "total_known">, t: (key: string, vars?: Record<string, string | number>) => string): string {
  const known = job.status === "done" || (job.total_known !== false && job.total_estimated > 0);
  if (!known) return t("atlas.tg.soFar", { n: job.processed_count });
  return t("atlas.tg.processed", { n: job.processed_count, total: job.status === "done" ? job.processed_count : Math.max(job.total_estimated, job.processed_count) });
}

/** The day a quick choice of the import form starts from, as the date field holds it (local, YYYY-MM-DD); '' is everything. */
export function sinceOf(choice: "3d" | "week" | "month" | "year" | "all", today: Date): string {
  if (choice === "all") return "";
  const back = { "3d": 2, week: 6, month: 29, year: 364 }[choice];
  const day = new Date(today.getFullYear(), today.getMonth(), today.getDate() - back);
  return `${day.getFullYear()}-${String(day.getMonth() + 1).padStart(2, "0")}-${String(day.getDate()).padStart(2, "0")}`;
}

/** The range an import covers, in words: "since 27 Nov" for the form, "27–29 Nov" for a finished job. */
export function rangeWords(from: string | null | undefined, to: string | null | undefined, locale: string): string {
  const fmt = (iso: string) => new Date(iso.length === 10 ? `${iso}T00:00:00` : iso).toLocaleDateString(locale, { day: "numeric", month: "short", year: "numeric" });
  if (from && to) {
    const a = fmt(from);
    const b = fmt(to);
    return a === b ? a : `${a} – ${b}`;
  }
  return from ? fmt(from) : "";
}
