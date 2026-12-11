// The update dialog: what the new desktop release is, and the one next step that gets it installed.
//
// The operator used to update the desktop application from a terminal. Everything here is a button
// or a link instead, and the command the launcher still reports is never drawn: a command on screen
// reads as "you have to type this", which is the thing the dialog exists to retire.

import { type ReactNode, useEffect, useState } from "react";
import { t } from "./i18n";
import { Icon } from "./icons";
import { Sheet } from "./ui/dialogs";
import { relTimeLong } from "./format";
import { Row, SetGroup } from "./settingsrow";
import { Button, Segmented } from "./ui/primitives";
import { CODE_STEPS, checkLauncher, closeUpdate, codeStage, codeStepLine, codeVersion, downloadFraction, downloadProgress, failureText, openUpdate, releaseVersion, setChannel, startCodeUpdate, startDownload, startInstall, updateStage, useUpdates, type LauncherChannel, type LauncherCode, type LauncherCodeOffer } from "./updates";

export function UpdateHost() {
  const { state, dialogOpen } = useUpdates();
  if (state?.code?.update.state === "running") return <CodeUpdateScreen update={state.code.update} />;
  if (!dialogOpen || !state?.connected || !state.upgrade) return null;
  return <UpdateDialog />;
}

/** The whole window while the launcher moves the agent's code: which step it is on, the ones done,
 *  and how long the current one has taken. It replaces the app rather than sitting in a corner of
 *  it, because the server goes away in the middle and everything underneath then says it has no
 *  connection; the operator saw that and a spinner for twelve minutes and could not tell slow from
 *  stuck. It goes when the update ends (the page reloads on the new code, or the card says why not). */
function CodeUpdateScreen({ update }: { update: LauncherCode["update"] }) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 15_000);
    return () => window.clearInterval(timer);
  }, []);
  const current = update.step ? CODE_STEPS.indexOf(update.step) : -1;
  return (
    <div className="code-update-screen" role="status" aria-live="polite" data-code-update-screen>
      <div className="code-update-card">
        <div className="code-update-title"><span className="update-spinner" aria-hidden />{t("update.code.screen.title")}</div>
        <ol className="code-update-steps">
          {CODE_STEPS.map((step, index) => (
            <li key={step} data-state={index < current ? "done" : index === current ? "now" : "next"}>
              <span className="code-update-mark" aria-hidden>{index < current ? <Icon name="check" size={14} /> : index + 1}</span>
              <span>{t(`update.code.step.${step}`)}</span>
            </li>
          ))}
        </ol>
        <div className="code-update-line">{codeStepLine(update, now, true)}</div>
        <div className="code-update-promise">{t("update.code.promise")}</div>
      </div>
    </div>
  );
}

function UpdateDialog() {
  const { state } = useUpdates();
  // `closing` outlives the state: once the install has started the window is about to go, and a poll
  // that still reports "ready" must not put the button back under the operator's pointer.
  const [busy, setBusy] = useState<"" | "download" | "install">("");
  const [closing, setClosing] = useState(false);
  const [error, setError] = useState("");
  if (!state?.upgrade) return null;
  const upgrade = state.upgrade;
  const stage = updateStage(state);
  const download = state.download;
  const next = releaseVersion(upgrade.to);
  const current = state.version || releaseVersion(upgrade.from);

  const begin = async () => {
    setBusy("download");
    setError("");
    try {
      await startDownload();
    } catch (e) {
      setError(failureText(e));
    } finally {
      setBusy("");
    }
  };
  const install = async () => {
    setBusy("install");
    setError("");
    try {
      await startInstall();
      setClosing(true);
    } catch (e) {
      setError(failureText(e));
    } finally {
      setBusy("");
    }
  };

  const notes = (
    <a className="update-notes" href={upgrade.url} target="_blank" rel="noreferrer">
      {t("update.notes")}
      <Icon name="external" size={14} />
    </a>
  );
  let body: ReactNode;
  let action: ReactNode = null;
  if (closing) {
    body = <div className="update-closing" role="status"><span className="update-spinner" aria-hidden />{t("update.closing")}</div>;
  } else if (stage === "release") {
    body = <p className="update-text">{t(upgrade.package === "appimage" ? "update.release.appimage" : "update.release.package")}</p>;
    action = <a className="btn primary" href={upgrade.url} target="_blank" rel="noreferrer" data-update-action="release">{t("update.release.open")}</a>;
  } else if (stage === "elsewhere") {
    body = <p className="update-text">{t("update.elsewhere")}</p>;
    action = <a className="btn" href={upgrade.url} target="_blank" rel="noreferrer" data-update-action="release">{t("update.release.open")}</a>;
  } else if (stage === "ready" || stage === "direct") {
    body = <p className="update-text">{t(stage === "direct" ? "update.direct" : "update.ready")}</p>;
    action = <button className="btn primary" disabled={!!busy} onClick={() => void install()} data-update-action="install">{t(busy === "install" ? "update.installing" : "update.install")}</button>;
  } else if (stage === "downloading") {
    const fraction = downloadFraction(download);
    body = (
      <div className="update-progress" role="status">
        <span className="update-bar" role="progressbar" aria-label={t("update.downloading")} aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(fraction * 100)}>
          <i style={{ width: `${(fraction * 100).toFixed(1)}%` }} />
        </span>
        <span className="update-bytes" data-update-bytes>{download && download.total > 0 ? downloadProgress(download.done, download.total) : t("update.downloading")}</span>
      </div>
    );
  } else if (stage === "failed") {
    body = <p className="update-text update-error" role="alert">{download?.error || t("update.failed.generic")}</p>;
    action = <button className="btn primary" disabled={!!busy} onClick={() => void begin()} data-update-action="retry">{t("update.retry")}</button>;
  } else {
    action = <button className="btn primary" disabled={!!busy} onClick={() => void begin()} data-update-action="download">{t("update.download")}</button>;
  }

  return (
    <Sheet title={t("update.title", { version: next })} size="sm" className="update-sheet" onClose={closeUpdate}>
      <div className="update-head">
        <span className="update-current">{t("update.current", { version: current })}</span>
        {notes}
      </div>
      {body}
      {error && <p className="update-text update-error" role="alert">{error}</p>}
      {!closing && stage !== "release" && stage !== "elsewhere" && <p className="update-promise">{t("update.promise")}</p>}
      {action && <div className="sheet-foot">{action}</div>}
    </Sheet>
  );
}

/** Settings → About's card for the desktop application: its version, whether a newer one exists, and
 *  the two buttons that act on it. Without a launcher beside the server there is no application to
 *  speak of, and the card says so in one row rather than disappearing, so its absence is explained. */
export function DesktopAppCard({ toast }: { toast: (text: string) => void }) {
  const { state, checking } = useUpdates();
  const check = async () => {
    try {
      await checkLauncher();
    } catch (e) {
      toast(failureText(e));
    }
  };
  // A version number is the one thing here that is code; "not connected" is a sentence.
  const value = (text: string, code: boolean) => <span className={`settings-value ${code ? "mono" : ""}`} data-app-version>{text}</span>;
  let status = "";
  if (state?.connected) {
    if (state.error) status = t("update.status.error", { error: state.error });
    else if (state.upgrade) status = t("update.status.available", { version: releaseVersion(state.upgrade.to) });
    else if (state.checked_at) status = t("update.status.latest");
    else status = t("update.status.never");
    if (state.checked_at) status = `${status} · ${t("update.status.checked", { when: relTimeLong(state.checked_at) })}`;
  }
  return (
    <SetGroup title={t("update.card")} data-desktop-app="" data-setting="desktop.updates">
      <Row title={t("update.version")}>{state?.connected ? value(state.version || "—", true) : value(t("update.notconnected"), false)}</Row>
      {state?.connected && (
        <Row title={t("update.updates")} desc={<span data-update-status>{status}</span>}>
          <span className="update-row-actions">
            <Button size="sm" disabled={checking} onClick={() => void check()} data-update-check="">{t(checking ? "update.checking" : "update.check")}</Button>
            {state.upgrade && <Button size="sm" variant="primary" onClick={openUpdate} data-update-open="">{t("update.open")}</Button>}
          </span>
        </Row>
      )}
      <ChannelRows toast={toast} />
    </SetGroup>
  );
}

/** The update channel and, on Beta, the agent's code against main. The launcher and the desktop shell
 *  are not part of it — they are a signed release's and the description says so — and a Docker stack
 *  has no channel at all, which is said rather than left as a missing row. */
function ChannelRows({ toast }: { toast: (text: string) => void }) {
  const { state } = useUpdates();
  const [switching, setSwitching] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const stage = codeStage(state);
  const code = state?.code;
  if (stage === "none" || !code) return null;
  if (stage === "docker") return <Row title={t("update.channel")} desc={t("update.channel.docker")} data-update-channel="docker" />;
  const pick = async (channel: LauncherChannel) => {
    setSwitching(true);
    try {
      await setChannel(channel);
    } catch (e) {
      toast(failureText(e));
    } finally {
      setSwitching(false);
    }
  };
  const beta = code.channel === "beta";
  const offer = code.offer;
  let status = "";
  if (stage === "updating") status = codeStepLine(code.update);
  else if (offer) status = offer.at ? `${t("update.code.available", { version: codeVersion(offer.short) })} · ${relTimeLong(offer.at)}` : t("update.code.available", { version: codeVersion(offer.short) });
  else if (stage === "error") status = t("update.status.error", { error: code.error });
  else status = code.current ? `${t("update.code.latest")} · ${codeVersion(code.current.short)}` : t("update.code.latest");
  if (stage !== "updating" && code.checked_at) status = `${status} · ${t("update.status.checked", { when: relTimeLong(code.checked_at) })}`;
  return (
    <>
      <Row title={t("update.channel")} desc={t(beta ? "update.channel.beta.desc" : "update.channel.stable.desc")} data-update-channel={code.channel}>
        <Segmented<LauncherChannel> value={code.channel} label={t("update.channel")} onChange={(next) => { if (!switching && stage !== "updating") void pick(next); }}
          options={[{ id: "stable", label: t("update.channel.stable") }, { id: "beta", label: t("update.channel.beta") }]} />
      </Row>
      {(beta || stage === "updating") && (
        <Row title={t("update.code.title")} desc={(
          <>
            <span data-code-status>{status}</span>
            {offer && stage === "offer" && <span className="update-code-subject" data-code-subject>{offer.subject}</span>}
            {code.update.state === "failed" && stage !== "updating" && <span className="update-code-failed" role="alert" data-code-failed>{t("update.code.failed", { error: code.update.error })}</span>}
          </>
        )}>
          {stage === "updating" ? <span className="update-spinner" aria-hidden /> : offer && (
            <Button size="sm" variant="primary" onClick={() => setConfirming(true)} data-code-open="">{t("update.open")}</Button>
          )}
        </Row>
      )}
      {confirming && offer && <CodeUpdateDialog code={code} offer={offer} onClose={() => setConfirming(false)} />}
    </>
  );
}

/** What the update brings and the one button that starts it. Once started the dialog stays, saying
 *  the app is about to go away: the launcher stops this server to move the code. */
function CodeUpdateDialog({ code, offer, onClose }: { code: LauncherCode; offer: LauncherCodeOffer; onClose: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const running = code.update.state === "running";
  const go = async () => {
    setBusy(true);
    setError("");
    try {
      await startCodeUpdate();
    } catch (e) {
      setError(failureText(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Sheet title={t("update.code.dialog.title", { version: codeVersion(offer.short) })} size="sm" className="update-sheet" onClose={onClose}>
      <div className="update-head">
        <span className="update-current">{code.current?.short ? t("update.code.dialog.current", { version: codeVersion(code.current.short) }) : ""}</span>
        {offer.url && (
          <a className="update-notes" href={offer.url} target="_blank" rel="noreferrer">
            {t("update.notes")}
            <Icon name="external" size={14} />
          </a>
        )}
      </div>
      {running ? (
        <div className="update-closing" role="status"><span className="update-spinner" aria-hidden />{codeStepLine(code.update)}</div>
      ) : (
        <ul className="update-commits" data-code-commits>
          {(offer.commits.length ? offer.commits : [{ commit: offer.commit, subject: offer.subject }]).map((item) => (
            <li key={item.commit}><span className="mono">{item.commit.slice(0, 7)}</span> {item.subject}</li>
          ))}
          {offer.more && <li className="update-commits-more">{t("update.code.dialog.more")}</li>}
        </ul>
      )}
      {error && <p className="update-text update-error" role="alert">{error}</p>}
      {!running && <p className="update-promise">{t("update.code.promise")}</p>}
      {!running && (
        <div className="sheet-foot">
          <button className="btn primary" disabled={busy} onClick={() => void go()} data-code-action="update">{t(busy ? "update.code.dialog.starting" : "update.code.dialog.go")}</button>
        </div>
      )}
    </Sheet>
  );
}
