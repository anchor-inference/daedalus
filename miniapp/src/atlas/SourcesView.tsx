// Where the knowledge comes from: the Telegram account (its sign-in, the chats it may read, the
// importer), the other ways things arrive (files, web clips, the vault edited by hand) and a way to the
// calendar's own connections. The Telegram session can only read: the screen says so where the chats
// are chosen, because that is the question the operator has when ticking a private chat.

import { useEffect, useMemo, useState } from "react";
import { api } from "../api";
import { onEvent, useStreamUp } from "../events";
import { relTime, usd } from "../format";
import { locale, plural, t } from "../i18n";
import { Icon, type IconName } from "../icons";
import { atlasPath } from "../router";
import { go, Page, PageHeader, useMedia } from "../shell";
import { invalidate, prime, peek, useQuery } from "../store";
import { errorText } from "../ui";
import { Banner, Button, EmptyState, RowSkeleton, Segmented, Select, Switch, confirmDialog } from "../ui/primitives";
import { STATUS_KEY } from "./api";
import { applyProgress, countWords, importProgress, phoneStage, rangeWords, sinceOf, skippedSummary, tgChatsKey, tgErrorKey, tgErrorOf, TG_IMPORTS_KEY, TG_STATUS_KEY, wizardStep, type TgAccount, type TgChat, type TgError, type TgJob, type TgLogin, type TgPolicy, type TgStatus } from "./telegram";
import type { CompileEstimate, CompileView, Page as Listing, RawItem } from "./types";
import { CompilePanel, modelWords, money } from "./compile";
import { RemovalSheet } from "./RemovalCard";

type ProgressEvent = Partial<TgJob> & { job_id?: string };

function postLogin(path: string, body: Record<string, unknown>): Promise<TgLogin> {
  return api.post<TgLogin>(path, body);
}

function ErrorLine({ error }: { error: TgError | null }) {
  if (!error) return null;
  const key = tgErrorKey(error.code);
  const text = key ? t(key, { seconds: error.retry_after ?? 0 }) : error.message;
  return <div className="atlas-tg-error" role="alert" data-error={error.code || "other"}><Icon name="alert" size={14} />{text}</div>;
}

/** The optional api_id/api_hash of one's own, folded: the environment's pair is used when it is set. */
function Credentials({ value, onChange, configured }: { value: { id: string; hash: string }; onChange: (v: { id: string; hash: string }) => void; configured: boolean }) {
  return (
    <details className="atlas-tg-creds" open={!configured || undefined}>
      <summary><span className="atlas-chev" aria-hidden><Icon name="chevron" size={12} /></span>{t("atlas.tg.creds")}</summary>
      <p className="atlas-tg-hint">{configured ? t("atlas.tg.credsEnv") : t("atlas.tg.credsNeeded")}</p>
      <div className="atlas-tg-credrow">
        <label className="atlas-tg-field"><span>api_id</span><input className="field" inputMode="numeric" value={value.id} onChange={(e) => onChange({ ...value, id: e.target.value.replace(/\D/g, "") })} autoComplete="off" /></label>
        <label className="atlas-tg-field"><span>api_hash</span><input className="field" value={value.hash} onChange={(e) => onChange({ ...value, hash: e.target.value.trim() })} autoComplete="off" spellCheck={false} /></label>
      </div>
    </details>
  );
}

function credsBody(creds: { id: string; hash: string }): Record<string, unknown> {
  return creds.id && creds.hash ? { api_id: Number(creds.id), api_hash: creds.hash } : {};
}

/** The sign-in: QR or phone, then the code, then the cloud password if the account has one. */
function SignIn({ status, toast }: { status: TgStatus; toast: (text: string) => void }) {
  const live = useStreamUp();
  const [login, setLogin] = useState<TgLogin>(status.login);
  const [method, setMethod] = useState<"qr" | "phone">(status.login.method === "phone" ? "phone" : "qr");
  const [phone, setPhone] = useState("");
  const [code, setCode] = useState("");
  const [password, setPassword] = useState("");
  const [creds, setCreds] = useState({ id: "", hash: "" });
  const [error, setError] = useState<TgError | null>(null);
  const [busy, setBusy] = useState(false);
  const step = wizardStep(status, login);
  useEffect(() => setLogin(status.login), [status.login]);
  // The login moves on Telegram's side (a QR scanned, a refresh): the event says so, and without the
  // stream the state is read every two seconds while a login is under way.
  useEffect(() => onEvent(["atlas.telegram.login"], (event) => setLogin(event.payload as unknown as TgLogin)), []);
  const waiting = step === "qr" || step === "code" || step === "password";
  useEffect(() => {
    if (!waiting || live) return;
    const timer = window.setInterval(() => {
      void api.get<TgLogin>("/api/atlas/telegram/auth/state").then(setLogin, () => undefined);
    }, 2000);
    return () => window.clearInterval(timer);
  }, [waiting, live]);
  useEffect(() => {
    if (login.state === "done") {
      invalidate(TG_STATUS_KEY);
      invalidate(STATUS_KEY);
    }
  }, [login.state]);
  const act = async (fn: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try {
      await fn();
    } catch (e) {
      const err = tgErrorOf(e);
      setError(err);
      if (!err.code) toast(errorText(e));
    } finally {
      setBusy(false);
    }
  };
  const startQr = () => act(async () => setLogin(await postLogin("/api/atlas/telegram/auth/qr/start", credsBody(creds))));
  const sendCode = () => act(async () => setLogin(await postLogin("/api/atlas/telegram/auth/send-code", { phone: phone.trim(), ...credsBody(creds) })));
  const verifyCode = () => act(async () => {
    const r = await api.post<{ status: string; login: TgLogin }>("/api/atlas/telegram/auth/verify-code", { code: code.trim() });
    setLogin(r.login);
    setCode("");
    if (r.status === "ok") invalidate(TG_STATUS_KEY);
  });
  const verifyPassword = () => act(async () => {
    const r = await api.post<{ status: string; login: TgLogin }>("/api/atlas/telegram/auth/verify-password", { password });
    setLogin(r.login);
    setPassword("");
    if (r.status === "ok") invalidate(TG_STATUS_KEY);
  });
  const cancel = () => act(async () => {
    setLogin(await postLogin("/api/atlas/telegram/auth/cancel", {}));
    setCode("");
    setPassword("");
  });
  const stage = phoneStage(step);
  const expires = login.expires_at ? Math.max(0, Math.round((Date.parse(login.expires_at) - Date.now()) / 1000)) : 0;
  return (
    <div className="atlas-tg-signin" data-step={step}>
      {step === "choose" && (
        <>
          <Segmented value={method} onChange={setMethod} label={t("atlas.tg.method")} options={[{ id: "qr", label: t("atlas.tg.byQr") }, { id: "phone", label: t("atlas.tg.byPhone") }]} />
          {method === "qr" ? (
            <div className="atlas-tg-step">
              <p className="atlas-tg-hint">{t("atlas.tg.qrHint")}</p>
              <Credentials value={creds} onChange={setCreds} configured={status.configured} />
              <div className="atlas-tg-actions"><Button variant="primary" busy={busy} onClick={() => void startQr()} data-action="tg-qr">{t("atlas.tg.showQr")}</Button></div>
            </div>
          ) : (
            <form className="atlas-tg-step" onSubmit={(e) => {
              e.preventDefault();
              void sendCode();
            }}>
              <Stepper stage={1} />
              <label className="atlas-tg-field"><span>{t("atlas.tg.phone")}</span><input className="field" type="tel" inputMode="tel" autoComplete="tel" value={phone} onChange={(e) => setPhone(e.target.value)} placeholder="+7 999 123-45-67" required /></label>
              <Credentials value={creds} onChange={setCreds} configured={status.configured} />
              <div className="atlas-tg-actions">
                <span className="atlas-tg-hint">{t("atlas.tg.codeWhere")}</span>
                <Button type="submit" variant="primary" busy={busy} disabled={phone.replace(/\D/g, "").length < 7} data-action="tg-send">{t("atlas.tg.sendCode")}</Button>
              </div>
            </form>
          )}
        </>
      )}
      {step === "qr" && (
        <div className="atlas-tg-step atlas-tg-qr">
          <div className="atlas-tg-qrbox">{login.qr_svg ? <img src={`data:image/svg+xml;charset=utf-8,${encodeURIComponent(login.qr_svg)}`} alt={t("atlas.tg.qrAlt")} /> : <span className="spinner" aria-hidden />}</div>
          <ol className="atlas-tg-qrsteps">
            <li>{t("atlas.tg.qr1")}</li>
            <li>{t("atlas.tg.qr2")}</li>
            <li>{t("atlas.tg.qr3")}</li>
          </ol>
          <div className="atlas-tg-live" role="status">{t("atlas.tg.qrWaiting")}{expires > 0 && <span className="num"> · {t("atlas.tg.qrRefresh", { n: expires })}</span>}</div>
          <div className="atlas-tg-actions"><Button onClick={() => void cancel()} data-action="tg-cancel">{t("common.cancel")}</Button></div>
        </div>
      )}
      {step === "code" && (
        <form className="atlas-tg-step" onSubmit={(e) => {
          e.preventDefault();
          void verifyCode();
        }}>
          <Stepper stage={stage} />
          <p className="atlas-tg-hint">{t(`atlas.tg.via.${login.code_via && ["app", "sms", "call", "email"].includes(login.code_via) ? login.code_via : "other"}`, { phone: login.phone_masked ?? "" })}</p>
          <label className="atlas-tg-field"><span>{t("atlas.tg.code")}</span><input className="field atlas-tg-code" inputMode="numeric" autoComplete="one-time-code" value={code} onChange={(e) => setCode(e.target.value.replace(/\D/g, "").slice(0, 8))} required autoFocus /></label>
          <div className="atlas-tg-actions">
            <Button onClick={() => void cancel()}>{t("atlas.tg.startOver")}</Button>
            <Button type="submit" variant="primary" busy={busy} disabled={code.length < 4} data-action="tg-verify">{t("atlas.tg.verify")}</Button>
          </div>
        </form>
      )}
      {step === "password" && (
        <form className="atlas-tg-step" onSubmit={(e) => {
          e.preventDefault();
          void verifyPassword();
        }}>
          {login.method !== "qr" && <Stepper stage={3} />}
          <p className="atlas-tg-hint">{t("atlas.tg.passwordHint")}</p>
          <label className="atlas-tg-field"><span>{t("atlas.tg.password")}</span><input className="field" type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} required autoFocus /></label>
          {login.password_hint && <div className="atlas-tg-hint">{t("atlas.tg.hintIs", { hint: login.password_hint })}</div>}
          <div className="atlas-tg-actions">
            <Button onClick={() => void cancel()}>{t("atlas.tg.startOver")}</Button>
            <Button type="submit" variant="primary" busy={busy} disabled={!password} data-action="tg-password">{t("atlas.tg.signIn")}</Button>
          </div>
        </form>
      )}
      {step === "failed" && (
        <div className="atlas-tg-step">
          <ErrorLine error={login.error ?? { code: login.state === "expired" ? "code_expired" : "", message: t("atlas.tg.failed") }} />
          <div className="atlas-tg-actions"><Button variant="primary" onClick={() => void cancel()} data-action="tg-restart">{t("atlas.tg.startOver")}</Button></div>
        </div>
      )}
      <ErrorLine error={error} />
    </div>
  );
}

function Stepper({ stage }: { stage: 1 | 2 | 3 }) {
  return (
    <ol className="atlas-tg-stepper" aria-label={t("atlas.tg.steps")}>
      {([1, 2, 3] as const).map((n) => <li key={n} className={n === stage ? "on" : n < stage ? "done" : ""} aria-current={n === stage ? "step" : undefined}>{t(`atlas.tg.stage${n}`)}</li>)}
    </ol>
  );
}

function AccountRow({ account, toast }: { account: TgAccount; toast: (text: string) => void }) {
  const logout = async () => {
    const yes = await confirmDialog({ title: t("atlas.tg.logoutTitle"), body: t("atlas.tg.logoutBody"), action: t("atlas.tg.logout"), danger: true });
    if (!yes) return;
    try {
      const r = await api.post<{ logged_out: boolean; telegram_confirmed: boolean }>("/api/atlas/telegram/logout", {});
      if (!r.telegram_confirmed) toast(t("atlas.tg.logoutUnconfirmed"));
      invalidate(TG_STATUS_KEY);
      invalidate(STATUS_KEY);
    } catch (e) {
      toast(errorText(e));
    }
  };
  return (
    <div className="atlas-tg-account" data-account={account.id}>
      <span className="atlas-tg-avatar" aria-hidden>{(account.display_name || account.username || "?").slice(0, 1).toUpperCase()}</span>
      <span className="atlas-tg-who">
        <b>{account.display_name || account.username}</b>
        <span className="num">{account.phone_masked}{account.username && ` · @${account.username}`}</span>
      </span>
      {account.status === "error" && <span className="atlas-state tone-failed">{account.error || t("atlas.tg.accountError")}</span>}
      <Button size="sm" variant="danger" onClick={() => void logout()} data-action="tg-logout">{t("atlas.tg.logout")}</Button>
    </div>
  );
}

const CHAT_KINDS = ["all", "saved", "private", "groups", "channels"] as const;
const CHAT_ICON: Record<string, IconName> = { saved: "pushpin", private: "user", bot: "bots", group: "chat", channel: "globe" };

function Chats({ toast }: { toast: (text: string) => void }) {
  const [query, setQuery] = useState("");
  const [kind, setKind] = useState<(typeof CHAT_KINDS)[number]>("all");
  const [words, setWords] = useState("");
  useEffect(() => {
    const timer = window.setTimeout(() => setWords(query), 200);
    return () => window.clearTimeout(timer);
  }, [query]);
  const key = tgChatsKey(words, kind);
  const { data, error, loading } = useQuery<{ chats: TgChat[]; policy: TgPolicy }>(key, { staleMs: 15000 });
  const set = async (chat: TgChat, on: boolean) => {
    const policy = on ? "allowed" : chat.kind === "saved" ? "denied" : "default";
    const was = peek<{ chats: TgChat[]; policy: TgPolicy }>(key);
    if (was) prime(key, { ...was, chats: was.chats.map((c) => c.id === chat.id ? { ...c, policy, readable: on } : c) });
    try {
      await api.patch("/api/atlas/telegram/chats/policy", { chats: [{ chat_id: chat.id, policy }] });
      invalidate("/api/atlas/telegram/chats");
    } catch (e) {
      if (was) prime(key, was);
      toast(errorText(e));
    }
  };
  const readable = data?.chats.filter((c) => c.readable).length ?? 0;
  return (
    <section className="atlas-src-sec" aria-labelledby="atlas-tg-chats">
      <h3 id="atlas-tg-chats" className="atlas-src-h">{t("atlas.tg.chats")}<span className="num">{data ? t("atlas.tg.readableOf", { n: readable, total: data.chats.length }) : ""}</span></h3>
      <Banner tone="info" icon="eye">{t("atlas.tg.readOnly")}</Banner>
      <div className="atlas-tg-chatbar">
        <input className="field" value={query} onChange={(e) => setQuery(e.target.value)} placeholder={t("atlas.tg.findChat")} aria-label={t("atlas.tg.findChat")} />
        <Segmented value={kind} onChange={setKind} label={t("atlas.tg.chatKind")} options={CHAT_KINDS.map((k) => ({ id: k, label: t(`atlas.tg.kind.${k}`) }))} className="atlas-tg-kinds" />
      </div>
      {error && !data && <div className="atlas-tg-error" role="alert">{errorText(error)}</div>}
      {!data && loading && <RowSkeleton />}
      {data && data.chats.length === 0 && <div className="atlas-side-note">{t("atlas.tg.noChats")}</div>}
      <ul className="atlas-tg-chatlist">
        {data?.chats.map((c) => (
          <li key={c.id} className={`atlas-tg-chat ${c.readable ? "on" : ""}`} data-chat={c.id} data-kind={c.kind}>
            <Icon name={CHAT_ICON[c.kind] ?? "chat"} size={16} />
            <span className="atlas-tg-chat-main">
              <span className="atlas-tg-chat-title">{c.kind === "saved" ? t("atlas.tg.saved") : c.title}</span>
              <span className="atlas-tg-chat-meta">{t(`atlas.tg.chatKind.${c.kind}`)}{c.username && ` · @${c.username}`}{c.last_message_at && ` · ${relTime(c.last_message_at)}`}{c.policy === "denied" && ` · ${t("atlas.tg.denied")}`}</span>
            </span>
            <Switch checked={c.readable} onChange={(on) => void set(c, on)} label={t("atlas.tg.allowChat", { title: c.kind === "saved" ? t("atlas.tg.saved") : c.title })} />
          </li>
        ))}
      </ul>
    </section>
  );
}

function JobCard({ job, onChange, toast }: { job: TgJob; onChange: (job: TgJob) => void; toast: (text: string) => void }) {
  // The countdown is the client's own: the host says when the wait ends once, and a second's tick
  // redraws the card. The clock is read at each draw, never kept, so a card mounted long before the
  // wait began does not count from a stale moment.
  const [, setTick] = useState(0);
  const p = importProgress(job, Date.now());
  const waiting = p.waitLeft > 0;
  useEffect(() => {
    if (!waiting) return;
    const timer = window.setInterval(() => setTick((n) => n + 1), 1000);
    return () => window.clearInterval(timer);
  }, [waiting]);
  const act = async (what: "pause" | "resume" | "cancel") => {
    if (what === "cancel" && !(await confirmDialog({ title: t("atlas.tg.cancelTitle"), body: t("atlas.tg.cancelBody"), action: t("atlas.tg.cancelImport"), danger: true }))) return;
    try {
      const r = await api.post<{ job: TgJob }>(`/api/atlas/telegram/import/${encodeURIComponent(job.id)}/${what}`, {});
      onChange(r.job);
      invalidate(TG_IMPORTS_KEY);
    } catch (e) {
      const err = tgErrorOf(e);
      toast(tgErrorKey(err.code) ? t(tgErrorKey(err.code)!, { seconds: err.retry_after ?? 0 }) : errorText(e));
    }
  };
  const skipped = skippedSummary(job.stats ?? {});
  return (
    <div className={`atlas-tg-job status-${job.status}`} data-job={job.id} data-status={job.status}>
      <div className="atlas-tg-jobhead">
        <b>{job.source_kind === "tg_saved" ? t("atlas.tg.saved") : job.chat_title}</b>
        <span className={`atlas-state tone-${job.status === "running" ? "running" : job.status === "failed" ? "failed" : job.status === "paused" ? "waiting" : "idle"}`}>{t(`atlas.tg.job.${job.status}`)}</span>
      </div>
      <progress max={1} value={p.fraction ?? undefined} aria-label={t("atlas.tg.progress")} />
      <div className="atlas-tg-jobline num">
        {countWords(job, t)}
        {job.stats?.drops ? ` · ${plural("atlas.tg.drops", job.stats.drops)}` : ""}
        {job.stats?.files ? ` · ${plural("atlas.tg.files", job.stats.files)}` : ""}
      </div>
      {p.waitLeft > 0 && <div className="atlas-tg-flood" role="status" data-flood={p.waitLeft}><Icon name="clock" size={14} />{t("atlas.tg.flood", { n: p.waitLeft })}</div>}
      {skipped.length > 0 && <div className="atlas-tg-skipped">{t("atlas.tg.skipped")} {skipped.map((s) => t(`atlas.tg.skip.${s.reason}`, { n: s.n })).join(" · ")}</div>}
      {job.error && <div className="atlas-tg-error" role="alert">{job.error}</div>}
      {(p.canPause || p.canResume || p.canCancel) && (
        <div className="atlas-tg-actions">
          {p.canPause && <Button size="sm" icon="pause" onClick={() => void act("pause")} data-action="tg-pause">{t("atlas.tg.pause")}</Button>}
          {p.canResume && <Button size="sm" icon="play" variant="primary" onClick={() => void act("resume")} data-action="tg-resume">{t("atlas.tg.resume")}</Button>}
          {p.canCancel && <Button size="sm" variant="quiet" onClick={() => void act("cancel")} data-action="tg-cancel-import">{t("atlas.tg.cancelImport")}</Button>}
        </div>
      )}
      <TryDay job={job.id} toast={toast} />
    </div>
  );
}

type DryRun = {
  job: string; day: string; days: number; of_day: number; messages: { ref: string; at: string; text: string }[];
  looked_up?: { item: string; url: string; kind: string; status: string; title: string; note: string; continuation: number }[];
  episode: { title: string; summary_md: string; quotes: { item: string; quote: string }[] } | null;
  pages: { action: "create" | "patch"; title: string; kind?: string; summary?: string; slug?: string; items: string[] }[];
  episode_only: string[]; spend: { model: string; billing: string; calls: number; cost_usd: number | null } | null;
};

/** One day of an import filed as a batch would be, written nowhere: what the assistant would make of it, and what
 *  that one call cost, so a large import is tried on a day before it is let loose on years. */
function TryDay({ job, toast }: { job: string; toast: (text: string) => void }) {
  const [open, setOpen] = useState(false);
  const days = useQuery<{ days: { day: string; messages: number }[] }>(open ? `/api/atlas/import/${encodeURIComponent(job)}/days` : null, { staleMs: 60000 }).data?.days ?? [];
  const [day, setDay] = useState("");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<DryRun | null>(null);
  const run = async () => {
    setBusy(true);
    try {
      setResult(await api.post<DryRun>(`/api/atlas/import/${encodeURIComponent(job)}/dry-run`, day ? { day } : {}));
    } catch (e) {
      toast(errorText(e));
    } finally {
      setBusy(false);
    }
  };
  if (!open) return <Button size="sm" icon="eye" onClick={() => setOpen(true)} data-action="tg-try-day">{t("atlas.dry.open")}</Button>;
  return (
    <div className="atlas-dry" data-dry={job}>
      <div className="atlas-dry-head">
        {days.length > 0 && (
          <Select value={day || days[0].day} label={t("atlas.dry.day")} onChange={setDay}
            options={days.map((d) => ({ id: d.day, label: `${d.day} · ${plural("atlas.dry.messages", d.messages)}` }))} />
        )}
        <Button size="sm" variant="primary" busy={busy} onClick={() => void run()} data-action="tg-dry-run">{t("atlas.dry.run")}</Button>
      </div>
      <p className="atlas-day-quiet">{t("atlas.dry.note")}</p>
      {result && (
        <div className="atlas-dry-result" data-day={result.day}>
          <div className="atlas-src-sub">{t("atlas.dry.summary", { day: result.day, n: result.messages.length })}</div>
          {result.episode && (
            <div className="atlas-dry-episode">
              <b>{result.episode.title}</b>
              <p>{result.episode.summary_md}</p>
              {result.episode.quotes.map((q, i) => <blockquote key={i} className="atlas-quote">{q.quote}</blockquote>)}
            </div>
          )}
          <ul className="atlas-did">
            {result.pages.map((page, i) => (
              <li key={i} className="atlas-did-row" data-action-kind={page.action}>
                <span className="atlas-did-t">{t(page.action === "create" ? "atlas.dry.create" : "atlas.dry.patch", { title: page.title })}</span>
                <span className="atlas-did-when num">{plural("atlas.dry.messages", page.items.length)}</span>
              </li>
            ))}
          </ul>
          <details className="atlas-dry-messages">
            {/* A bare count as the summary read as a row of the list above with its title missing. */}
            <summary><span className="atlas-chev" aria-hidden><Icon name="chevron" size={12} /></span>{t("atlas.dry.showMessages", { n: result.messages.length })}</summary>
            <ul className="atlas-did">
              {result.messages.map((m) => (
                <li key={m.ref} className="atlas-did-row" data-ref={m.ref}>
                  <span className="atlas-did-t">{m.text}</span>
                  <span className="atlas-did-when num">{m.at.slice(11, 16)}</span>
                </li>
              ))}
            </ul>
          </details>
          {(result.looked_up ?? []).length > 0 && (
            <ul className="atlas-did atlas-dry-looked" data-looked={result.looked_up!.length}>
              {result.looked_up!.map((f, i) => (
                <li key={i} className="atlas-did-row" data-status={f.status} data-url={f.url}>
                  <span className="atlas-did-t">{t(`atlas.dry.looked.${f.status === "read" ? "read" : f.status === "login" ? "login" : "not"}`, { what: f.title || f.url, why: f.note })}</span>
                  {f.continuation > 0 && <span className="atlas-did-when num">{plural("atlas.dry.continuing", f.continuation)}</span>}
                </li>
              ))}
            </ul>
          )}
          {result.episode_only.length > 0 && <p className="atlas-day-quiet">{plural("atlas.dry.episodeOnly", result.episode_only.length)}</p>}
          {!result.spend && <p className="atlas-day-quiet">{t("atlas.dry.free")}</p>}
          {result.spend && <p className="atlas-day-quiet num">{t("atlas.dry.spend", { model: result.spend.model, usd: result.spend.cost_usd !== null ? money(result.spend.cost_usd) : "—" })}</p>}
        </div>
      )}
    </div>
  );
}

function estimateWords(e: CompileEstimate, since: string): string {
  // What the operator removed before is skipped by the import, and the line says how much before he starts it.
  const removed = e.removed ? ` · ${plural("atlas.tg.removedSkipped", e.removed)}` : "";
  return estimateLine(e, since) + removed;
}

function estimateLine(e: CompileEstimate, since: string): string {
  const model = t("atlas.compile.with", { model: modelWords(e.compiler) });
  const range = since ? t("atlas.tg.rangeFrom", { from: rangeWords(since, null, locale()) }) : t("atlas.tg.rangeAll");
  if (e.messages === null) return `${range} · ${model} · ${t("atlas.tg.costPer", { usd: money(e.usd_per_drop) })}`;
  if (e.compiler?.billing !== "metered") return `${range} · ${plural("atlas.dry.messages", e.messages)} · ${model} · ${t("atlas.tg.costPlan")}`;
  if (e.messages) return `${range} · ${model} · ${t("atlas.tg.costAbout", { usd: money(e.usd), n: e.messages })}`;
  return `${range} · ${model} · ${t("atlas.tg.costPer", { usd: money(e.usd_per_drop) })}`;
}

const QUICK = ["3d", "week", "month", "year", "all"] as const;

function Importer({ status, toast }: { status: TgStatus; toast: (text: string) => void }) {
  const live = useStreamUp();
  const { data } = useQuery<{ jobs: TgJob[] }>(TG_IMPORTS_KEY, { staleMs: 5000 });
  const [current, setCurrent] = useState<TgJob | null>(status.imports.running);
  const compile = useQuery<CompileView>(`/api/atlas/compile${current ? `?job=${encodeURIComponent(current.id)}` : ""}`, { staleMs: 5000, pollMs: 15000 });
  const [since, setSince] = useState("");
  const [media, setMedia] = useState(true);
  const [maxMb, setMaxMb] = useState("25");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<TgError | null>(null);
  useEffect(() => {
    if (status.imports.running) setCurrent(status.imports.running);
    else if (!current) setCurrent(data?.jobs.find((j) => j.status === "running" || j.status === "paused") ?? null);
  }, [status.imports.running, data]);
  useEffect(() => onEvent(["atlas.import.progress"], (event) => setCurrent((job) => job ? applyProgress(job, event.payload as ProgressEvent) : job)), []);
  // Without the stream the running job is read every second and a half; a paused one needs nothing.
  const moving = current?.status === "running";
  useEffect(() => {
    if (!moving || live || !current) return;
    const id = current.id;
    const timer = window.setInterval(() => {
      void api.get<{ job: TgJob }>(`/api/atlas/telegram/import/${encodeURIComponent(id)}`).then((r) => setCurrent(r.job), () => undefined);
    }, 1500);
    return () => window.clearInterval(timer);
  }, [moving, live, current?.id]);
  useEffect(() => {
    if (current && current.status !== "running" && current.status !== "paused") invalidate(TG_IMPORTS_KEY);
  }, [current?.status]);
  // What the import will cost, said before it starts: the model that compiles it and the measured (or a
  // default) cost of a drop times the messages the chat has that no earlier import read. An estimate over
  // the threshold in the mode's settings asks to be confirmed.
  // The estimate follows the Since field: it once showed the whole chat whatever date was chosen.
  const estimate = useQuery<CompileEstimate>(current?.status === "running" || current?.status === "paused" ? null
    : `/api/atlas/telegram/import/estimate?chat_id=saved${since ? `&since_date=${since}` : ""}`, { staleMs: 10000 });
  const start = async () => {
    const e = estimate.data;
    const range = since ? t("atlas.tg.rangeFrom", { from: rangeWords(since, null, locale()) }) : t("atlas.tg.rangeAll");
    // The confirmation (asked when the estimate passes the mode's threshold) names the range in words, as the line
    // under the form does, so a date typed wrong is seen before thousands of messages are read.
    if (e?.confirm) {
      const body = `${t("atlas.tg.rangeConfirm", { range, n: e.messages ?? "?" })} ${t("atlas.tg.costBody", { model: modelWords(e.compiler), usd: usd(e.usd), n: e.messages ?? "?" })}`;
      if (!(await confirmDialog({ title: t("atlas.tg.costTitle"), body, action: t("atlas.tg.startImport") }))) return;
    }
    setBusy(true);
    setError(null);
    try {
      const r = await api.post<{ job: TgJob }>("/api/atlas/telegram/import", { chat_id: "saved", include_media: media, max_file_mb: Math.max(1, Math.min(2000, Number(maxMb) || 25)), ...(since ? { since_date: since } : {}) });
      setCurrent(r.job);
      invalidate(TG_IMPORTS_KEY);
    } catch (e) {
      setError(tgErrorOf(e));
    } finally {
      setBusy(false);
    }
  };
  const past = (data?.jobs ?? []).filter((j) => j.id !== current?.id);
  const active = current && (current.status === "running" || current.status === "paused");
  return (
    <section className="atlas-src-sec" aria-labelledby="atlas-tg-import">
      <h3 id="atlas-tg-import" className="atlas-src-h">{t("atlas.tg.import")}</h3>
      {compile.data && <CompilePanel view={compile.data} toast={toast} compact />}
      {current && <JobCard job={current} onChange={setCurrent} toast={toast} />}
      {!active && (
        <form className="atlas-tg-importform" onSubmit={(e) => {
          e.preventDefault();
          void start();
        }}>
          <label className="atlas-tg-field"><span>{t("atlas.tg.since")}</span><input className="field" type="date" value={since} onChange={(e) => setSince(e.target.value)} /></label>
          <span className="atlas-tg-quick" role="group" aria-label={t("atlas.tg.since")}>
            {QUICK.map((q) => {
              const value = sinceOf(q, new Date());
              return <Button key={q} size="sm" variant={since === value ? "primary" : "quiet"} onClick={() => setSince(value)} data-since={q}>{t(`atlas.tg.quick.${q}`)}</Button>;
            })}
          </span>
          <label className="atlas-tg-field"><span>{t("atlas.tg.maxMb")}</span><input className="field" inputMode="numeric" value={maxMb} onChange={(e) => setMaxMb(e.target.value.replace(/\D/g, ""))} disabled={!media} /></label>
          <span className="atlas-tg-switch"><Switch checked={media} onChange={setMedia} label={t("atlas.tg.withMedia")} /><span>{t("atlas.tg.withMedia")}</span></span>
          <Button type="submit" variant="primary" icon="download" busy={busy} data-action="tg-import">{t("atlas.tg.startImport")}</Button>
          {estimate.data && <p className="atlas-tg-estimate" data-estimate={estimate.data.usd}>{estimateWords(estimate.data, since)}</p>}
        </form>
      )}
      <ErrorLine error={error} />
      <LookUpAgain toast={toast} />
      {past.length > 0 && (
        <>
          <div className="atlas-src-sub">{t("atlas.tg.pastJobs")}</div>
          <ul className="atlas-tg-past">
            {past.slice(0, 8).map((j) => (
              <li key={j.id} data-job={j.id}>
                <span className="atlas-tg-past-t">{j.source_kind === "tg_saved" ? t("atlas.tg.saved") : j.chat_title}</span>
                <span className="atlas-tg-past-m num">{t(`atlas.tg.job.${j.status}`)} · {countWords(j, t)}{j.first_message_at ? ` · ${rangeWords(j.first_message_at, j.last_message_at, locale())}` : j.since_date ? ` · ${t("atlas.tg.rangeFrom", { from: rangeWords(j.since_date, null, locale()) })}` : ""} · {relTime(j.updated_at)}</span>
                <TryDay job={j.id} toast={toast} />
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}

/** Pages filed before links were opened ("a link to a profile"): looked up and patched from what they point at,
 *  one compile call each, under the same caps as compiling. */
function LookUpAgain({ toast }: { toast: (text: string) => void }) {
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState<string | null>(null);
  const run = async () => {
    setBusy(true);
    try {
      const r = await api.post<{ pages: { slug: string; patched: boolean }[]; asked: number }>("/api/atlas/enrich", { limit: 20 });
      // The outcome stays on the row it belongs to; a toast is for what went wrong.
      setDone(t("atlas.enrich.done", { n: r.pages.filter((p) => p.patched).length, of: r.asked }));
    } catch (e) {
      toast(errorText(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="atlas-tg-lookup">
      <span className="atlas-day-quiet" role="status">{done ?? t("atlas.enrich.hint")}</span>
      <Button size="sm" icon="search" busy={busy} onClick={() => void run()} data-action="look-up-again">{t("atlas.enrich.run")}</Button>
    </div>
  );
}

function TelegramCard({ toast }: { toast: (text: string) => void }) {
  const { data, error, refresh } = useQuery<TgStatus>(TG_STATUS_KEY, { staleMs: 5000 });
  const state = data?.logged_in ? "on" : "off";
  return (
    <section className="atlas-src-card atlas-tg" aria-labelledby="atlas-tg-h" data-source="telegram" data-state={state}>
      <header className="atlas-src-head">
        <span className="atlas-src-ico"><Icon name="send" size={18} /></span>
        <span className="atlas-src-name">
          <h2 id="atlas-tg-h">{t("atlas.tg.title")}</h2>
          <span className="atlas-src-sum">{t("atlas.tg.summary")}</span>
        </span>
        <span className={`atlas-state tone-${data?.logged_in ? "running" : "idle"}`}>{data?.logged_in ? t("atlas.tg.connected") : t("atlas.tg.notConnected")}</span>
      </header>
      {error && !data && <EmptyState icon="alert" tone="bad" title={t("atlas.tg.unavailable")} body={error} action={<Button onClick={() => void refresh()}>{t("common.retry")}</Button>} />}
      {!data && !error && <RowSkeleton />}
      {data && !data.logged_in && <SignIn status={data} toast={toast} />}
      {data?.logged_in && data.account && (
        <>
          <AccountRow account={data.account} toast={toast} />
          <Importer status={data} toast={toast} />
          <Chats toast={toast} />
        </>
      )}
    </section>
  );
}

function OtherSources({ toast }: { toast: (text: string) => void }) {
  const files = useQuery<Listing<RawItem>>("/api/atlas/raw?source_kind=file&limit=1", { staleMs: 60000 });
  const drops = useQuery<Listing<RawItem>>("/api/atlas/raw?source_kind=drop&limit=1", { staleMs: 60000 });
  const clips = useQuery<Listing<RawItem>>("/api/atlas/raw?source_kind=web&limit=3", { staleMs: 60000 });
  const vault = useQuery<{ path: string; pages: number; raws: number; bytes: number }>("/api/atlas/vault", { staleMs: 60000 });
  const [indexing, setIndexing] = useState(false);
  const [removing, setRemoving] = useState<string | null>(null);
  const phone = useMedia("(max-width: 1023px)");
  const reindex = async () => {
    setIndexing(true);
    try {
      await api.post("/api/atlas/vault/reindex", {});
      toast(t("atlas.src.reindexing"));
      window.setTimeout(() => {
        invalidate("/api/atlas/vault");
        invalidate(STATUS_KEY);
        setIndexing(false);
      }, 1500);
    } catch (e) {
      toast(errorText(e));
      setIndexing(false);
    }
  };
  const drop = atlasPath("incoming");
  const calendar = "/app/calendar?connections=1";
  return (
    <div className="atlas-src-grid">
      <article className="atlas-src-card small" data-source="files">
        <header className="atlas-src-head"><span className="atlas-src-ico"><Icon name="folder" size={18} /></span><span className="atlas-src-name"><h2>{t("atlas.src.files")}</h2><span className="atlas-src-sum">{t("atlas.src.filesSum")}</span></span></header>
        <div className="atlas-src-num num">{plural("atlas.src.items", (files.data?.total ?? 0) + (drops.data?.total ?? 0))}</div>
        <a className="btn small" href={drop} onClick={(e) => go(e, drop)}><Icon name="download" size={16} />{t("atlas.src.dropHere")}</a>
      </article>
      <article className="atlas-src-card small" data-source="web">
        <header className="atlas-src-head"><span className="atlas-src-ico"><Icon name="link" size={18} /></span><span className="atlas-src-name"><h2>{t("atlas.src.clips")}</h2><span className="atlas-src-sum">{t("atlas.src.clipsSum")}</span></span></header>
        <div className="atlas-src-num num">{plural("atlas.src.items", clips.data?.total ?? 0)}</div>
        <ul className="atlas-src-clips">{clips.data?.items.map((c) => (
          <li key={c.id} title={c.source_ref}>
            <span className="truncate">{c.source_ref || c.name}</span>
            <button type="button" className="iconbtn flat small" onClick={() => setRemoving(c.id)} aria-label={t("atlas.remove.source")} title={t("atlas.remove.source")}
              data-action="source-remove"><Icon name="trash" size={14} /></button>
          </li>
        ))}</ul>
        {removing && <RemovalSheet slugs={[]} raws={[removing]} phone={phone} toast={toast} onClose={(done) => {
          setRemoving(null);
          if (done) invalidate("/api/atlas/raw?source_kind=web&limit=3");
        }} />}
      </article>
      <article className="atlas-src-card small" data-source="vault">
        <header className="atlas-src-head"><span className="atlas-src-ico"><Icon name="book" size={18} /></span><span className="atlas-src-name"><h2>{t("atlas.src.vault")}</h2><span className="atlas-src-sum">{t("atlas.src.vaultSum")}</span></span></header>
        {vault.data && <code className="atlas-src-path">{vault.data.path}</code>}
        <div className="atlas-src-num num">{vault.data ? t("atlas.src.vaultCounts", { pages: vault.data.pages, raws: vault.data.raws }) : ""}</div>
        <Button size="sm" icon="reload" busy={indexing} onClick={() => void reindex()} data-action="reindex">{t("atlas.src.reindex")}</Button>
      </article>
      <article className="atlas-src-card small" data-source="calendar">
        <header className="atlas-src-head"><span className="atlas-src-ico"><Icon name="calendar" size={18} /></span><span className="atlas-src-name"><h2>{t("atlas.src.calendar")}</h2><span className="atlas-src-sum">{t("atlas.src.calendarSum")}</span></span></header>
        <a className="btn small" href={calendar} onClick={(e) => go(e, calendar)} data-action="calendar"><Icon name="plug" size={16} />{t("atlas.src.calendarOpen")}</a>
      </article>
    </div>
  );
}

/** Sources' Telegram tab (the account, the chats it may read, the imports) or its Vault tab (the folder, the
 *  files and clips kept, the calendar's connection). */
export function SourcesView({ part, toast }: { part: "telegram" | "vault"; toast: (text: string) => void }) {
  const sum = useMemo(() => t(part === "telegram" ? "atlas.src.subtitle" : "atlas.src.vaultSubtitle"), [part]);
  return (
    <>
      <PageHeader title={t(`atlas.sources.${part}`)} subtitle={sum} />
      <Page width="list" className="atlas-page atlas-sources" data-atlas-view={part}>
        {part === "telegram" ? <TelegramCard toast={toast} /> : <OtherSources toast={toast} />}
      </Page>
    </>
  );
}
