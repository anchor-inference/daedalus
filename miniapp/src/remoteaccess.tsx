// Settings → Public address → Remote access to the whole app: the native installation opens itself to
// the operator's phone through the tunnel's own app address, signed in with an app password and the
// two-factor code. The host holds the truth (`GET /api/remote-access`); this block says what is wanted,
// shows what came of it, and lists who is signed in.
//
// Everything that widens the door (the switch, the reach, the lifetimes, the password) is allowed only
// from the computer itself: a session that arrived through the door answers `local: false` and the
// controls draw read-only, so the page does not offer what the host would refuse. Revoking a session and
// signing this device out stay open to it, because that is how a lost phone is shut.

import { FormEvent, useState } from "react";
import { api } from "./api";
import { errorText } from "./ui";
import { useCopied } from "./ui/components";
import { Button, Select, Switch, confirmDialog } from "./ui/primitives";
import { addressStatus } from "./publicaddress";
import { relTimeLong } from "./format";
import { t } from "./i18n";
import { pathFor } from "./router";
import { Row, SetBlock, SetGroup } from "./settingsrow";
import { go } from "./shell";
import { prime, useQuery } from "./store";
import { QrCode } from "./twofactor";
import "./publicaddress.css";

export const REMOTE = "/api/remote-access";
const POLL_MS = 3000;
/** The host's own floor, checked here too so a short one is not sent only to be refused. */
export const MIN_PASSWORD = 10;
export const TTL_HOURS = [1, 4, 12, 24, 72, 168];
export const IDLE_HOURS = [0.25, 0.5, 1, 2, 4, 8, 24];

export type RemoteSession = { id: string; created_at: string; last_seen_at: string; expires_at: string; user_agent: string; address: string; current: boolean };
export type RemoteReach = "tailnet" | "public";
export type RemoteAccess = {
  available: boolean;
  local: boolean;
  enabled: boolean;
  reach: RemoteReach;
  /** Through the tunnel's app front; `reach` applies to it alone. */
  tunnel: boolean;
  /** On the home network over https with a certificate this computer made. */
  lan: boolean;
  lan_state: "off" | "up" | "failed";
  lan_address: string;
  lan_qr: string[];
  /** SHA-256 of the certificate, shown so it can be compared with what the phone's browser shows. */
  lan_fingerprint: string;
  lan_detail: string;
  ttl_hours: number;
  idle_hours: number;
  password_set: boolean;
  totp_enabled: boolean;
  provider: string;
  sees_traffic: boolean;
  state: "off" | "starting" | "up" | "reconnecting" | "failed";
  address: string;
  code: string;
  detail: string;
  /** A Tailscale sign-in the app's address waits for, when there is one. */
  sign_in?: string;
  qr: string[];
  sessions: RemoteSession[];
};
type RemoteChange = Partial<{ enabled: boolean; tunnel: boolean; lan: boolean; reach: RemoteReach; ttl_hours: number; idle_hours: number }>;

/** "Safari · iPhone" out of a user agent: the whole string is a hundred characters of history. Anything
 *  unrecognised is cut short rather than guessed at. */
export function shortAgent(agent: string): string {
  const ua = agent.trim();
  if (!ua) return t("remoteaccess.ua.unknown");
  // Order matters: Edge and Chrome both say Safari, and Chrome on iOS says CriOS.
  const browser = /Edg(?:e|A|iOS)?\//.test(ua) ? "Edge" : /OPR\/|Opera/.test(ua) ? "Opera" : /Firefox\/|FxiOS/.test(ua) ? "Firefox" : /Chrome\/|CriOS/.test(ua) ? "Chrome" : /Safari\//.test(ua) ? "Safari" : "";
  const system = /iPhone/.test(ua) ? "iPhone" : /iPad/.test(ua) ? "iPad" : /Android/.test(ua) ? "Android" : /Windows/.test(ua) ? "Windows" : /Mac OS X|Macintosh/.test(ua) ? "macOS" : /Linux|X11/.test(ua) ? "Linux" : "";
  if (browser || system) return [browser, system].filter(Boolean).join(" · ");
  return ua.length > 32 ? `${ua.slice(0, 31)}…` : ua;
}

/** A lifetime in the words of a select: 0.25 is "15 min", 72 is "72 h". */
export function hoursLabel(hours: number): string {
  return hours < 1 ? t("remoteaccess.minutes", { n: Math.round(hours * 60) }) : t("remoteaccess.hours", { n: hours });
}

function stateText(view: RemoteAccess): { text: string; tone: "" | "ok" | "attn" | "bad" } {
  switch (view.state) {
    case "up":
      return { text: t("remoteaccess.state.up"), tone: "ok" };
    case "failed":
      // The launcher's codes are the tunnel's: its own sentences say what to do. A code this page has
      // not heard of is worded as the general failure, with the English detail under it for support.
      return addressStatus({ state: "failed", confirmed: true, code: view.code });
    case "starting":
    case "reconnecting":
      return { text: t(`remoteaccess.state.${view.state}`), tone: "attn" };
    default:
      return { text: t("remoteaccess.state.off"), tone: "" };
  }
}

function PasswordForm({ busy, onSave, onCancel }: { busy: boolean; onSave: (password: string) => Promise<boolean>; onCancel: () => void }) {
  const [draft, setDraft] = useState("");
  async function save(e: FormEvent) {
    e.preventDefault();
    if (await onSave(draft)) setDraft("");
  }
  return (
    <form className="settings-block" data-setting="remote_access.password.form" onSubmit={save}>
      <label className="field-label" htmlFor="remote-password">{t("remoteaccess.password.label")}</label>
      <div className="share-field">
        <input id="remote-password" className="field" type="password" value={draft} onChange={(e) => setDraft(e.target.value)} autoComplete="new-password" spellCheck={false} maxLength={256} minLength={MIN_PASSWORD} />
        <Button type="submit" variant="primary" size="sm" disabled={busy || draft.length < MIN_PASSWORD}>{t("common.save")}</Button>
        <Button size="sm" onClick={onCancel}>{t("common.cancel")}</Button>
      </div>
      <span className="set-hint">{t("remoteaccess.password.note")}</span>
    </form>
  );
}

export function RemoteAccessBlock() {
  const { data } = useQuery<RemoteAccess>(REMOTE, { pollMs: POLL_MS, staleMs: 1000 });
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const [changing, setChanging] = useState(false);
  const [copied, copy] = useCopied();
  if (!data) return null;
  // A device that came in through the door must find its way out even where the launcher cannot open one.
  if (!data.available && data.local) {
    return <SetGroup data-remote-access="unavailable"><SetBlock><span className="set-hint">{t("remoteaccess.unavailable")}</span></SetBlock></SetGroup>;
  }
  const view = data;
  const editable = view.local;
  const lanStatus = view.lan_state === "up" ? { text: t("remoteaccess.state.up"), tone: "ok" } : view.lan_state === "failed" ? { text: view.lan_detail || t("remoteaccess.lan.failed"), tone: "bad" } : { text: t("remoteaccess.state.off"), tone: "" };
  // The switch speaks for the tunnel while it is wanted, and for the home network when it is the only way.
  const status = view.tunnel || !view.lan ? stateText(view) : lanStatus;
  // A way in is a chosen provider for the tunnel, or the home network; either alone is enough.
  const noWay = !view.lan && (!view.tunnel || !view.provider);
  const missing = [!view.password_set && t("remoteaccess.need.password"), !view.totp_enabled && t("remoteaccess.need.totp"), noWay && t("remoteaccess.need.way")].filter(Boolean).join(" ");
  const shown = view.enabled && view.tunnel && !!view.address && (view.state === "up" || view.state === "reconnecting");
  const lanShown = view.enabled && view.lan && view.lan_state === "up" && !!view.lan_address;
  const here = view.sessions.find((s) => s.current);
  const reaches = [
    ...(view.provider === "tailscale" || view.reach === "tailnet" ? [{ id: "tailnet" as const, label: t("remoteaccess.reach.tailnet"), hint: t("remoteaccess.reach.tailnet.sub") }] : []),
    { id: "public" as const, label: t("remoteaccess.reach.public"), hint: t("remoteaccess.reach.public.sub") },
  ];

  /** Every write answers the whole view, so the block is redrawn from the answer and not from a guess. */
  async function send<T>(work: () => Promise<T>, after?: (answer: T) => void): Promise<boolean> {
    setBusy(true);
    setProblem("");
    try {
      const answer = await work();
      after?.(answer);
      return true;
    } catch (e) {
      // The host's own sentence (a 409 names what is missing); the app has no better words for it.
      setProblem(errorText(e));
      return false;
    } finally {
      setBusy(false);
    }
  }
  const change = (body: RemoteChange) => send(() => api.put<RemoteAccess>(REMOTE, body), (v) => prime(REMOTE, v));
  const savePassword = (password: string) => send(() => api.post<RemoteAccess>(`${REMOTE}/password`, { password }), (v) => (prime(REMOTE, v), setChanging(false)));
  const revoke = (id: string) => send(() => api.delete<RemoteAccess>(`${REMOTE}/sessions/${encodeURIComponent(id)}`), (v) => prime(REMOTE, v));
  async function revokeAll() {
    if (!(await confirmDialog({ title: t("remoteaccess.revokeall.title"), body: t("remoteaccess.revokeall.body"), action: t("remoteaccess.revokeall"), danger: true }))) return;
    await send(() => api.delete<RemoteAccess>(`${REMOTE}/sessions`), (v) => prime(REMOTE, v));
  }
  async function signOutHere() {
    // Reloaded either way: a cookie the host already ended answers the same, and the login page is next.
    await api.post(`${REMOTE}/logout`).catch(() => undefined);
    window.location.reload();
  }
  async function copyAddress() {
    if (!(await copy(view.address))) setProblem(t("svc.copyfail"));
  }

  const hours = (list: number[], now: number) => [...new Set([...list, now])].sort((a, b) => a - b).map((h) => ({ id: String(h), label: hoursLabel(h) }));

  return (
    <>
      <SetGroup title={t("remoteaccess.title")} help={t("remoteaccess.help")} className="address-card" data-remote-access={view.state} data-remote-local={editable ? "yes" : "no"}>
        <Row title={t("remoteaccess.switch")} desc={<span className={`address-status ${status.tone}`} role={status.tone === "bad" ? "alert" : "status"} data-remote-status="">{status.text}</span>} data-setting="remote_access.enabled">
          <Switch checked={view.enabled} disabled={busy || !editable || (!view.enabled && !!missing)} onChange={(enabled) => void change({ enabled })} label={t("remoteaccess.switch")} />
        </Row>
        {!editable && <SetBlock><span className="set-hint" data-remote-readonly="">{t("remoteaccess.local")}</span></SetBlock>}
        {editable && !view.enabled && missing && <SetBlock><span className="set-hint" data-remote-missing="">{missing}</span></SetBlock>}
        {view.state === "failed" && view.detail && (
          <SetBlock>
            <details className="address-detail">
              <summary>{t("address.detail")}</summary>
              <code className="mono">{view.detail}</code>
            </details>
          </SetBlock>
        )}
        {editable && view.sign_in && (
          <Row title={t("address.signin.title")} data-setting="remote_access.signin">
            <a className="btn primary small" href={view.sign_in} target="_blank" rel="noopener" data-remote-signin="">{t("address.signin")}</a>
          </Row>
        )}
        {problem && <SetBlock><span className="login-error address-problem" role="alert" data-remote-problem="">{problem}</span></SetBlock>}
      </SetGroup>

      <SetGroup className="address-card" data-remote-settings="">
        <Row title={t("remoteaccess.tunnel")} desc={t("remoteaccess.tunnel.sub")} data-setting="remote_access.tunnel">
          <Switch checked={view.tunnel} disabled={busy || !editable} onChange={(tunnel) => void change({ tunnel })} label={t("remoteaccess.tunnel")} />
        </Row>
        {view.tunnel && (
          <Row title={t("remoteaccess.reach")} htmlFor="remote-reach" desc={t(`remoteaccess.reach.${view.reach}.sub`)} data-setting="remote_access.reach">
            <Select id="remote-reach" label={t("remoteaccess.reach")} value={view.reach} disabled={busy || !editable} onChange={(reach) => void change({ reach })} options={reaches} />
          </Row>
        )}
        {view.tunnel && view.sees_traffic && <SetBlock><span className="set-hint" role="note" data-remote-sees="">{t("remoteaccess.sees")}</span></SetBlock>}
        <Row title={t("remoteaccess.lan")} desc={<span className={`address-status ${lanStatus.tone}`} role={lanStatus.tone === "bad" ? "alert" : undefined} data-remote-lan-status="">{view.lan ? lanStatus.text : t("remoteaccess.lan.sub")}</span>} data-setting="remote_access.lan">
          <Switch checked={view.lan} disabled={busy || !editable} onChange={(lan) => void change({ lan })} label={t("remoteaccess.lan")} />
        </Row>
        <Row title={t("remoteaccess.password")} desc={view.password_set ? t("remoteaccess.password.set") : t("remoteaccess.password.none")} data-setting="remote_access.password">
          {editable && !changing && <Button size="sm" disabled={busy} onClick={() => setChanging(true)}>{view.password_set ? t("remoteaccess.password.change") : t("remoteaccess.password.setup")}</Button>}
        </Row>
        {editable && changing && <PasswordForm busy={busy} onSave={savePassword} onCancel={() => setChanging(false)} />}
        <Row title={t("remoteaccess.totp")} desc={view.totp_enabled ? t("remoteaccess.totp.on") : t("remoteaccess.totp.off")} data-setting="remote_access.totp">
          {!view.totp_enabled && <a href={pathFor("settings", "security")} onClick={(e) => go(e, pathFor("settings", "security"))}>{t("remoteaccess.totp.link")}</a>}
        </Row>
        <Row title={t("remoteaccess.ttl")} htmlFor="remote-ttl" desc={t("remoteaccess.ttl.sub")} data-setting="remote_access.ttl">
          <Select id="remote-ttl" label={t("remoteaccess.ttl")} value={String(view.ttl_hours)} disabled={busy || !editable} onChange={(h) => void change({ ttl_hours: Number(h) })} options={hours(TTL_HOURS, view.ttl_hours)} />
        </Row>
        <Row title={t("remoteaccess.idle")} htmlFor="remote-idle" desc={t("remoteaccess.idle.sub")} data-setting="remote_access.idle">
          <Select id="remote-idle" label={t("remoteaccess.idle")} value={String(view.idle_hours)} disabled={busy || !editable} onChange={(h) => void change({ idle_hours: Number(h) })} options={hours(IDLE_HOURS, view.idle_hours)} />
        </Row>
      </SetGroup>

      {shown && (
        <SetGroup title={t("remoteaccess.address")} className="address-card" data-remote-shown="">
          <SetBlock>
            <div className="share-field">
              <input className="field mono" readOnly value={view.address} title={view.address} onFocus={(e) => e.target.select()} aria-label={t("remoteaccess.address")} />
              <Button size="sm" icon={copied ? "check" : "copy"} onClick={() => void copyAddress()}>{t("common.copy")}</Button>
            </div>
            {view.qr.length > 0 && <QrCode rows={view.qr} label={t("remoteaccess.qr")} />}
          </SetBlock>
        </SetGroup>
      )}

      {lanShown && (
        <SetGroup title={t("remoteaccess.lan.address")} className="address-card" data-remote-lan-shown="">
          <SetBlock>
            <div className="share-field">
              <input className="field mono" readOnly value={view.lan_address} title={view.lan_address} onFocus={(e) => e.target.select()} aria-label={t("remoteaccess.lan.address")} />
              <Button size="sm" icon={copied ? "check" : "copy"} onClick={() => void copy(view.lan_address)}>{t("common.copy")}</Button>
            </div>
            {view.lan_qr.length > 0 && <QrCode rows={view.lan_qr} label={t("remoteaccess.lan.qr")} />}
            <div className="set-hint">{t("remoteaccess.lan.cert")}</div>
            <code className="mono address-fingerprint" data-remote-fingerprint="">{view.lan_fingerprint}</code>
          </SetBlock>
        </SetGroup>
      )}

      <SetGroup title={t("remoteaccess.sessions")} className="address-card" data-remote-sessions="" action={view.sessions.length > 0 ? <Button size="sm" disabled={busy} onClick={() => void revokeAll()}>{t("remoteaccess.revokeall")}</Button> : undefined}>
        {view.sessions.length === 0 && <SetBlock><span className="set-hint">{t("remoteaccess.sessions.none")}</span></SetBlock>}
        {view.sessions.map((s) => (
          <Row key={s.id} title={<>{shortAgent(s.user_agent)}{s.current && <> <span className="address-status ok" data-remote-current="">{t("remoteaccess.current")}</span></>}</>}
            desc={[s.address, t("devices.seen", { t: relTimeLong(s.last_seen_at) })].filter(Boolean).join(" · ")} data-remote-session={s.id}>
            <Button size="sm" disabled={busy} onClick={() => void revoke(s.id)}>{t("devices.revoke")}</Button>
          </Row>
        ))}
        {here && (
          <Row title={t("remoteaccess.signout")} desc={t("remoteaccess.signout.sub")} data-setting="remote_access.signout">
            <Button size="sm" onClick={() => void signOutHere()}>{t("remoteaccess.signout.action")}</Button>
          </Row>
        )}
      </SetGroup>
    </>
  );
}
