// Connected calendars: what is connected and how its sync is going, and how to connect another. Each
// provider is a card; picking one shows the few steps it takes, in order, beside the form they fill.
// A conflict is offered as the two versions to keep, read from the account's conflict fields.

import { useEffect, useState, type CSSProperties } from "react";
import { useCopied } from "../ui/components";
import { api } from "../api";
import { relTime } from "../format";
import { plural, t } from "../i18n";
import { Icon } from "../icons";
import { Button, Field, IconButton, Sheet, Switch } from "../ui/primitives";
import { FamilyGlyph } from "../ui/provider-mark";
import { confirmAsync, errorText } from "../ui";
import { useQuery, invalidate } from "../store";
import { ACCOUNTS, CALENDARS, PALETTE, refreshPlanner } from "./data";
import { BrowserPanel } from "../browser/BrowserPanel";
import { useBrowserGroup } from "../browser/data";
import type { Account, Occurrence, Provider, SessionCalendar, SessionCheck, SignIn } from "./types";

const PROVIDERS: Provider[] = ["google", "outlook", "yandex", "icloud", "caldav", "ics"];
/** Where a CalDAV preset's server is; the reader types only the account and its app password. */
const SERVERS: Partial<Record<Provider, string>> = { yandex: "https://caldav.yandex.ru", icloud: "https://caldav.icloud.com" };
const CONSOLES: Partial<Record<Provider, string>> = {
  google: "https://console.cloud.google.com/apis/credentials",
  outlook: "https://entra.microsoft.com/#view/Microsoft_AAD_RegisteredApps/ApplicationsListBlade",
  yandex: "https://id.yandex.ru/security/app-passwords",
  icloud: "https://account.apple.com/account/manage",
};

/** The service an account was set up as. The host stores Yandex and iCloud as CalDAV with their
 *  server filled in, so the server says which it is. */
function providerOf(account: Account): Provider {
  // Google signed in, or Google read by its secret address: a subscription whose host is Google's.
  if (account.provider === "google_session" || (account.provider === "ics" && account.host === "calendar.google.com")) return "google";
  if (account.provider !== "caldav") return account.provider;
  const server = account.server_url ?? "";
  if (server.startsWith(SERVERS.yandex!)) return "yandex";
  if (server.startsWith(SERVERS.icloud!)) return "icloud";
  return "caldav";
}

/** Where an account lives, under its name: the CalDAV server and login, or the feed's host. */
function whereOf(account: Account): string {
  if (account.provider === "ics") return account.host ?? "";
  if (account.provider === "caldav") return [account.username, providerOf(account) === "caldav" ? account.server_url?.replace(/^https:\/\//, "") : ""].filter(Boolean).join(" · ");
  return "";
}

export function ProviderGlyph({ provider }: { provider: Provider }) {
  return (
    <span className={`cal-provider cal-provider-${provider}`} aria-hidden="true">
      <FamilyGlyph family={`cal-${provider}`} size={14} />
    </span>
  );
}

export function statusOf(account: Account): "ok" | "error" | "syncing" | "never" | "reauth_required" {
  if (account.status) return account.status;
  if (account.sync_error) return "error";
  return account.last_sync_at ? "ok" : "never";
}

/** The events of a connected calendar that wait for a choice: the account says how many, and the
 *  occurrences carry the flag, so a year around today is read for them and each gets its buttons. */
function AccountConflicts({ calendarId, count, busy, onResolve }: { calendarId: string; count: number; busy: string; onResolve: (eventId: string, choice: "local" | "remote") => void }) {
  const [from] = useState(() => new Date(Date.now() - 30 * 86400000).toISOString());
  const [to] = useState(() => new Date(Date.now() + 365 * 86400000).toISOString());
  const { data } = useQuery<Occurrence[]>(`/api/calendar/events?start=${encodeURIComponent(from)}&end=${encodeURIComponent(to)}&calendars=${encodeURIComponent(calendarId)}`, { staleMs: 3000 });
  const seen = new Set<string>();
  const found = (data ?? []).filter((o) => o.conflict && !seen.has(o.event_id) && seen.add(o.event_id));
  return (
    <div className="cal-account-conflict">
      <span><Icon name="alert" size={13} /> {plural("cal.conflict.count", count)}</span>
      {found.map((o) => (
        <div key={o.event_id} className="cal-account-conflict-row">
          <span className="cal-account-conflict-title">{t("cal.conflict.event", { title: o.title || t("cal.untitled") })}</span>
          <div className="cal-conflict-actions">
            <Button size="sm" disabled={busy === o.event_id} onClick={() => onResolve(o.event_id, "local")}>{t("cal.conflict.local")}</Button>
            <Button size="sm" disabled={busy === o.event_id} onClick={() => onResolve(o.event_id, "remote")}>{t("cal.conflict.remote.use")}</Button>
          </div>
        </div>
      ))}
    </div>
  );
}

export function ConnectionsSheet({ onClose, toast }: { onClose: () => void; toast: (text: string) => void }) {
  const { data: accounts, error, refresh } = useQuery<Account[]>(ACCOUNTS, { pollMs: 15000, staleMs: 3000 });
  const [adding, setAdding] = useState<Provider | null>(null);
  const [busy, setBusy] = useState("");

  const after = () => { refresh(); invalidate(CALENDARS); refreshPlanner(); };

  async function sync(account: Account) {
    setBusy(account.id);
    try { await api.post(`/api/calendar/accounts/${encodeURIComponent(account.id)}/sync`); }
    catch (exc) { toast(errorText(exc)); }
    finally { setBusy(""); after(); }
  }

  async function disconnect(account: Account) {
    if (!(await confirmAsync(t("cal.disconnect.title", { name: account.name }), { body: t(account.provider === "ics" ? "cal.disconnect.body.ics" : "cal.disconnect.body"), action: t("cal.disconnect") }))) return;
    try { await api.delete(`/api/calendar/accounts/${encodeURIComponent(account.id)}`); }
    catch (exc) { toast(errorText(exc)); }
    after();
  }

  async function resolve(eventId: string, choice: "local" | "remote") {
    setBusy(eventId);
    try { await api.post(`/api/calendar/events/${encodeURIComponent(eventId)}/resolve`, { choice }); }
    catch (exc) { toast(errorText(exc)); }
    finally { setBusy(""); after(); }
  }

  return (
    <Sheet title={adding ? t(`cal.provider.${adding}`) : t("cal.connections")} onClose={onClose} size="md" className="cal-connections-sheet"
      head={adding ? <Button variant="quiet" size="sm" className="cal-back" icon="back" onClick={() => setAdding(null)}>{t("cal.connect.back")}</Button> : undefined}>
      {adding ? <ConnectForm provider={adding} toast={toast} onDone={() => { setAdding(null); after(); }} /> : (
        <div className="cal-set">
          {error && !accounts && <div className="cal-error">{error}</div>}
          {accounts && accounts.length > 0 && (
            <>
              <div className="cal-set-label">{t("cal.connections.yours")}</div>
              <ul className="cal-set-card cal-accounts">
                {accounts.map((account) => {
                  const status = statusOf(account);
                  return (
                    <li key={account.id} className={`cal-set-row cal-account ${status}`}>
                      <ProviderGlyph provider={providerOf(account)} />
                      <div className="cal-account-main">
                        <b>{account.name}</b>
                        <span className="cal-account-meta">
                          {t(`cal.provider.${providerOf(account)}`)} · <span className={`cal-status ${status}`}>{status === "ok" ? t("cal.sync.ok", { when: relTime(account.last_sync_at) }) : t(`cal.sync.${status}`)}</span>
                        </span>
                        {account.sync_error && status !== "reauth_required" && <span className="cal-account-error">{account.sync_error}</span>}
                        {whereOf(account) && <span className="cal-account-where">{whereOf(account)}</span>}
                        {account.provider === "google_session" && <SessionAccount account={account} toast={toast} after={after} />}
                        {!!account.conflicts && account.calendar_id && <AccountConflicts calendarId={account.calendar_id} count={account.conflicts} busy={busy} onResolve={(id, choice) => void resolve(id, choice)} />}
                      </div>
                      <IconButton icon="reload" label={t("cal.sync.now.named", { name: account.name })} disabled={busy === account.id} onClick={() => void sync(account)} />
                      <IconButton icon="unlink" label={t("cal.disconnect.named", { name: account.name })} onClick={() => void disconnect(account)} />
                    </li>
                  );
                })}
              </ul>
            </>
          )}
          <div className="cal-set-label">{t("cal.connect.add")}</div>
          <div className="cal-set-card cal-provider-list">
            {PROVIDERS.map((provider) => (
              <button key={provider} type="button" className="cal-set-row cal-provider-card" onClick={() => setAdding(provider)}>
                <ProviderGlyph provider={provider} />
                <span className="cal-provider-text"><b>{t(`cal.provider.${provider}`)}</b><small>{t(`cal.provider.${provider}.what`)}</small></span>
                <Icon name="forward" size={14} />
              </button>
            ))}
          </div>
        </div>
      )}
    </Sheet>
  );
}

/** Wait for a sign-in the operator finishes by hand in the browser window the host opened. */
function useSignIn(toast: (text: string) => void, done: (account: Account) => void) {
  const [waiting, setWaiting] = useState<SignIn | null>(null);
  const [failed, setFailed] = useState("");
  useEffect(() => {
    if (!waiting || waiting.status !== "waiting") return;
    const timer = window.setTimeout(async () => {
      try {
        const next = await api.get<SignIn>(`/api/calendar/google-session/sign-ins/${encodeURIComponent(waiting.id)}`);
        if (next.status === "done" && next.account) { setWaiting(null); done(next.account); }
        else if (next.status !== "waiting") { setWaiting(null); setFailed(next.error); }
        else setWaiting(next);
      } catch (exc) { setWaiting(null); toast(errorText(exc)); }
    }, 1500);
    return () => window.clearTimeout(timer);
  }, [waiting, toast, done]);
  async function start(path: string, body: Record<string, unknown> = {}) {
    setFailed("");
    try { setWaiting(await api.post<SignIn>(path, body)); }
    catch (exc) { setFailed(errorText(exc)); }
  }
  async function cancel() {
    if (!waiting) return;
    try { await api.post(`/api/calendar/google-session/sign-ins/${encodeURIComponent(waiting.id)}/cancel`); }
    catch (exc) { toast(errorText(exc)); }
    setWaiting(null);
  }
  return { waiting: !!waiting, group: waiting?.group_id ?? null, failed, start, cancel };
}

/** The browser the operator signs in with, live, as the Browser panel shows any browser: the same view,
 *  the same "take control", the same sign-in card. It is the host's own browser for this connection,
 *  which no conversation can reach. */
function SignInLive({ groupId, toast }: { groupId: string; toast: (text: string) => void }) {
  const group = useBrowserGroup(groupId);
  const phone = window.matchMedia("(max-width: 700px)").matches;
  return (
    <div className="cal-signin-live">
      {group ? <BrowserPanel group={group} toast={toast} phone={phone} /> : <div className="cal-signin-wait">{t("cal.google.session.opening")}</div>}
    </div>
  );
}

/** Where a sign-in stands, said where it happens: the window the host opened, or why it could not. */
function SignInState({ sign, toast, cancellable = false }: { sign: ReturnType<typeof useSignIn>; toast: (text: string) => void; cancellable?: boolean }) {
  if (sign.waiting) {
    return (
      <div className="cal-signin" role="status">
        <div className="cal-signin-head">
          <b>{t("cal.google.session.waiting.title")}</b>
          {sign.group && <a className="btn small" href={`/app/browser/${encodeURIComponent(sign.group)}`} target="_blank" rel="noreferrer"><Icon name="external" size={13} /> {t("cal.google.session.full")}</a>}
          {cancellable && <Button size="sm" variant="quiet" onClick={() => void sign.cancel()}>{t("cal.google.session.cancel")}</Button>}
        </div>
        <span className="cal-gcal-hint">{t("cal.google.session.live")}</span>
        {sign.group && <SignInLive groupId={sign.group} toast={toast} />}
      </div>
    );
  }
  if (sign.failed) return <div className="cal-reauth" role="alert"><span><Icon name="alert" size={13} /> {t("cal.google.session.failed", { error: sign.failed })}</span></div>;
  return null;
}

/** The calendars a signed-in account offers, as boxes to tick; keeping them reads each at once. */
function SessionCalendars({ accountId, toast, onDone }: { accountId: string; toast: (text: string) => void; onDone: () => void }) {
  const [offered, setOffered] = useState<SessionCalendar[] | null>(null);
  const [chosen, setChosen] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    let live = true;
    api.get<SessionCalendar[]>(`/api/calendar/google-session/${encodeURIComponent(accountId)}/calendars`).then((found) => {
      if (!live) return;
      setOffered(found);
      setChosen(new Set(found.filter((c) => c.selected || (found.every((x) => !x.selected) && c.primary)).map((c) => c.remote_calendar_id)));
    }, (exc) => { toast(errorText(exc)); setOffered([]); });
    return () => { live = false; };
  }, [accountId, toast]);
  async function save() {
    setBusy(true);
    try { await api.put(`/api/calendar/google-session/${encodeURIComponent(accountId)}/calendars`, { remote_calendar_ids: [...chosen] }); onDone(); }
    catch (exc) { toast(errorText(exc)); }
    finally { setBusy(false); }
  }
  if (!offered) return <div className="cal-gcal-list">{t("cal.google.calendars.loading")}</div>;
  return (
    <div className="cal-gcal-list">
      <div className="cal-set-label">{t("cal.google.calendars.title")}</div>
      {offered.length === 0 && <span className="cal-account-where">{t("cal.google.calendars.empty")}</span>}
      {offered.map((c) => (
        <label key={c.remote_calendar_id} className="cal-gcal-cal">
          <input type="checkbox" checked={chosen.has(c.remote_calendar_id)} onChange={(e) => {
            const next = new Set(chosen);
            if (e.target.checked) next.add(c.remote_calendar_id); else next.delete(c.remote_calendar_id);
            setChosen(next);
          }} />
          <span className="cal-dot" style={{ "--c": c.color } as CSSProperties} />
          <span className="cal-gcal-name">{c.name}</span>
          <span className="cal-gcal-access">{t(c.writable ? "cal.google.access.write" : "cal.google.access.read")}</span>
        </label>
      ))}
      <Button size="sm" variant="primary" busy={busy} disabled={chosen.size === 0} onClick={() => void save()}>{t("cal.google.calendars.save")}</Button>
    </div>
  );
}

/** What a signed-in Google account adds to its row: signing in again, the write switch, the
 *  writes still waiting, the connection check, and the calendars it keeps. */
function SessionAccount({ account, toast, after }: { account: Account; toast: (text: string) => void; after: () => void }) {
  const [choosing, setChoosing] = useState(false);
  const [check, setCheck] = useState<SessionCheck | null>(null);
  const [checking, setChecking] = useState(false);
  const sign = useSignIn(toast, after);
  const base = `/api/calendar/google-session/${encodeURIComponent(account.id)}`;
  async function writes(on: boolean) {
    try { await api.put(`${base}/writes`, { on }); } catch (exc) { toast(errorText(exc)); }
    after();
  }
  async function runCheck() {
    setChecking(true);
    try { setCheck(await api.post<SessionCheck>(`${base}/check`)); } catch (exc) { toast(errorText(exc)); }
    finally { setChecking(false); after(); }
  }
  const broke = check?.steps.find((step) => !step.ok);
  return (
    <div className="cal-gcal-account">
      {account.status === "reauth_required" && (
        <div className="cal-reauth" role="alert">
          <span><Icon name="alert" size={13} /> {t("cal.google.reauth.banner")}</span>
          <Button size="sm" variant="primary" busy={sign.waiting} onClick={() => void sign.start(`${base}/reauth`)}>{t("cal.google.reauth.cta")}</Button>
        </div>
      )}
      <SignInState sign={sign} toast={toast} />
      {!!account.calendars?.length && (
        <ul className="cal-gcal-kept">
          {account.calendars.map((c) => (
            <li key={c.id} className="cal-gcal-cal">
              <span className="cal-dot" style={{ "--c": c.color } as CSSProperties} />
              <span className="cal-gcal-name">{c.name}</span>
              <span className="cal-gcal-access">{t(c.writable ? "cal.google.access.write" : "cal.google.access.read")}</span>
            </li>
          ))}
        </ul>
      )}
      <div className="cal-gcal-switch">
        <Switch checked={!!account.writes} onChange={(on) => void writes(on)} label={t("cal.google.writes")} />
        <span>{t("cal.google.writes")}</span>
      </div>
      {!!account.pending_writes && <span className="cal-account-where">{t("cal.google.pending", { count: account.pending_writes })}</span>}
      {!!account.held_writes && <span className="cal-account-where cal-held" data-held-writes>{plural("cal.google.held", account.held_writes)}</span>}
      <div className="cal-gcal-actions">
        <Button size="sm" busy={checking} onClick={() => void runCheck()}>{t("cal.google.check")}</Button>
        <Button size="sm" aria-expanded={choosing} onClick={() => setChoosing(!choosing)}>{t("cal.google.calendars.choose")}</Button>
      </div>
      {check && <span className={`cal-status ${check.ok ? "ok" : "error"}`}>{check.ok ? t("cal.google.check.ok") : t("cal.google.check.broke", { step: broke?.step ?? "", detail: broke?.detail ?? "" })}</span>}
      {choosing && <SessionCalendars accountId={account.id} toast={toast} onDone={() => { setChoosing(false); after(); }} />}
    </div>
  );
}

/** Google first offers the two ways that need no Google Cloud project: the secret iCal address,
 *  and signing in. The OAuth client of one's own stays, folded away, for those who have one. */
function GoogleConnect({ toast, onDone }: { toast: (text: string) => void; onDone: () => void }) {
  const [url, setUrl] = useState("");
  const [other, setOther] = useState(false);
  const [busy, setBusy] = useState(false);
  const [signedIn, setSignedIn] = useState<Account | null>(null);
  const [read, setRead] = useState<number | null>(null);
  const sign = useSignIn(toast, setSignedIn);
  const foreign = /^(https|webcal):\/\/(?!calendar\.google\.com\/)/.test(url.trim());
  async function quick(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    try {
      const made = await api.post<{ events: number }>("/api/calendar/google/ical", { name: t("cal.provider.google"), url, other_host: other });
      // The count stays on the card: it is how the operator sees the address was the right one.
      setRead(made.events);
    } catch (exc) { toast(errorText(exc)); }
    finally { setBusy(false); }
  }
  return (
    <div className="cal-connect cal-gcal">
      <form className="cal-gcal-option" onSubmit={quick}>
        <div className="cal-gcal-head"><b>{t("cal.google.ical.title")}</b><span className="cal-gcal-badge">{t("cal.google.ical.badge")}</span></div>
        <p className="cal-gcal-hint">{t("cal.google.ical.hint1")}<br />{t("cal.google.ical.hint2")}</p>
        <Field label={t("cal.google.ical.url")} type="url" required value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://calendar.google.com/calendar/ical/…/basic.ics" autoComplete="off" />
        {foreign && <label className="cal-gcal-cal"><input type="checkbox" checked={other} onChange={(e) => setOther(e.target.checked)} /><span>{t("cal.google.ical.other")}</span></label>}
        {read === null
          ? <div className="cal-gcal-actions"><Button variant="primary" type="submit" busy={busy} disabled={!url.trim() || (foreign && !other)}>{t("cal.connect")}</Button></div>
          : <div className="cal-gcal-actions" role="status"><span className="cal-gcal-read"><Icon name="check" size={13} /> {t("cal.google.ical.done", { count: read })}</span><Button size="sm" onClick={onDone}>{t("cal.connect.back")}</Button></div>}
      </form>
      <div className="cal-gcal-option">
        <div className="cal-gcal-head"><b>{t("cal.google.session.title")}</b><span className="cal-gcal-badge">{t("cal.google.session.badge")}</span></div>
        <p className="cal-gcal-hint">{t("cal.google.session.desc")}</p>
        {signedIn ? <SessionCalendars accountId={signedIn.id} toast={toast} onDone={onDone} /> : (
          <div className="cal-gcal-actions">
            <Button busy={sign.waiting} onClick={() => void sign.start("/api/calendar/google-session/start", { name: t("cal.provider.google") })}>{t("cal.google.session.start")}</Button>
          </div>
        )}
        <SignInState sign={sign} toast={toast} cancellable />
      </div>
      <details className="cal-advanced">
        <summary><Icon name="forward" size={12} /> {t("cal.google.advanced")}</summary>
        <CredentialsForm provider="google" toast={toast} onDone={onDone} />
      </details>
    </div>
  );
}

function ConnectForm({ provider, toast, onDone }: { provider: Provider; toast: (text: string) => void; onDone: () => void }) {
  if (provider === "google") return <GoogleConnect toast={toast} onDone={onDone} />;
  return <CredentialsForm provider={provider} toast={toast} onDone={onDone} />;
}

function CredentialsForm({ provider, toast, onDone }: { provider: Provider; toast: (text: string) => void; onDone: () => void }) {
  const [copied, copy] = useCopied();
  const [name, setName] = useState(t(`cal.provider.${provider}`));
  const [clientId, setClientId] = useState("");
  const [clientSecret, setClientSecret] = useState("");
  const [remoteId, setRemoteId] = useState("primary");
  const [server, setServer] = useState(SERVERS[provider] ?? "");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [url, setUrl] = useState("");
  const [color, setColor] = useState(PALETTE[provider === "ics" ? 2 : 0].hex);
  const [busy, setBusy] = useState(false);
  const oauth = provider === "google" || provider === "outlook";
  const redirect = `${window.location.origin}/api/calendar/oauth/callback`;
  const steps = [1, 2, 3, 4].map((n) => `cal.steps.${provider}.${n}`).filter((key) => t(key) !== `[${key}]`);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    try {
      if (oauth) {
        const started = await api.post<{ url: string }>("/api/calendar/oauth/start", { provider, name, client_id: clientId, client_secret: clientSecret, remote_calendar_id: remoteId || "primary" });
        window.location.assign(started.url);
        return;
      }
      if (provider === "ics") await api.post("/api/calendar/subscriptions", { name, url, color });
      // Yandex and iCloud are CalDAV with a known server, which the host fills in from the provider's name.
      else await api.post("/api/calendar/accounts", { provider, name, remote_calendar_id: remoteId || "primary", credentials: provider === "caldav" ? { server_url: server, username, password } : { username, password } });
      onDone();
    } catch (exc) { toast(errorText(exc)); }
    finally { setBusy(false); }
  }

  return (
    <form className="cal-connect" onSubmit={submit}>
      <ol className="cal-steps">
        {steps.map((key, i) => <li key={key}><span className="cal-step-n">{i + 1}</span><span>{t(key)}</span></li>)}
      </ol>
      {CONSOLES[provider] && <a className="btn small cal-console" href={CONSOLES[provider]} target="_blank" rel="noreferrer"><Icon name="external" size={14} /> {t(`cal.console.${provider}`)}</a>}
      {oauth && (
        <div className="cal-redirect">
          <span>{t("cal.redirect")}</span>
          <code>{redirect}</code>
          <IconButton icon={copied ? "check" : "copy"} size={28} label={t("cal.copy.redirect")} onClick={() => void copy(redirect)} />
        </div>
      )}
      <Field label={t("cal.connect.name")} required value={name} onChange={(e) => setName(e.target.value)} />
      {oauth && <>
        <Field label={t("cal.client.id")} required value={clientId} onChange={(e) => setClientId(e.target.value)} autoComplete="off" />
        <Field label={t("cal.client.secret")} type="password" required value={clientSecret} onChange={(e) => setClientSecret(e.target.value)} autoComplete="off" />
      </>}
      {(provider === "caldav") && <Field label={t("cal.server")} type="url" required value={server} onChange={(e) => setServer(e.target.value)} placeholder="https://" />}
      {!oauth && provider !== "ics" && <>
        <Field label={t("cal.username")} required value={username} onChange={(e) => setUsername(e.target.value)} autoComplete="username" />
        <Field label={t(provider === "caldav" ? "cal.password" : "cal.app.password")} type="password" required value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="current-password" />
      </>}
      {provider === "ics" && <>
        <Field label={t("cal.ics.url")} type="url" required value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://" />
        <div className="field-box">
          <span className="field-label" id="cal-ics-color">{t("cal.field.color")}</span>
          <div className="cal-swatches" role="group" aria-labelledby="cal-ics-color">{PALETTE.map((p) => <button key={p.id} type="button" className={`cal-swatch ${color === p.hex ? "on" : ""}`} style={{ "--c": p.hex } as CSSProperties} aria-pressed={color === p.hex} onClick={() => setColor(p.hex)} aria-label={t(`cal.color.${p.id}`)} title={t(`cal.color.${p.id}`)}>{color === p.hex && <Icon name="check" size={12} />}</button>)}</div>
        </div>
      </>}
      {provider !== "ics" && <Field label={t("cal.remote.id")} value={remoteId} onChange={(e) => setRemoteId(e.target.value)} hint={t("cal.remote.hint")} />}
      <div className="sheet-foot cal-foot">
        <span className="cal-spacer" />
        <Button variant="primary" type="submit" busy={busy}>{oauth ? t("cal.connect.signin") : provider === "ics" ? t("cal.subscribe") : t("cal.connect")}</Button>
      </div>
    </form>
  );
}
