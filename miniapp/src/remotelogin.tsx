// The sign-in of a remote door: the host answers `remote: true` in the auth config there, and then the
// only way in is the app password and a code (the six digits, or a recovery code in the same field).
// Nothing else is offered: no Telegram widget, no pairing link, because neither can work through the door.
//
// Its own request and not the api client: a throttled answer carries `Retry-After`, which the client
// drops, and the wait is the one thing the operator needs from a 429.

import { FormEvent, useState } from "react";
import { Icon } from "./icons";
import { plural, t } from "./i18n";
import { errorText } from "./ui";
import { Button, Field } from "./ui/primitives";

/** The wait the host asked for, in words: whole minutes, rounded up, never "0 minutes". */
export function waitText(seconds: number): string {
  return plural("fmt.minutes", Math.max(1, Math.ceil(seconds / 60)));
}

export function RemoteLoginForm({ onDone }: { onDone: () => void }) {
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const response = await fetch("/api/remote-access/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ password, code: code.trim() }),
      });
      if (response.ok) return onDone();
      let said = "";
      try {
        const body = await response.json();
        said = typeof body?.detail === "string" ? body.detail : "";
      } catch {
        /* a proxy's page: the status alone is left */
      }
      const retry = Number(response.headers.get("Retry-After"));
      // The two answers a person meets most are said in their language; the host's sentence, in English,
      // is for the rest. Its own wording of a 429 named the same wait a second time.
      if (response.status === 429 && retry > 0) setError(t("login.remote.wait", { t: waitText(retry) }));
      else if (response.status === 400) setError(t("login.remote.wrong"));
      else setError(said || `${response.status}`);
      // A wrong password stays out of the page; the code is never right twice.
      setPassword("");
      setCode("");
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="login-pair login-code" data-remote-login="" onSubmit={(e) => void submit(e)}>
      <Field id="remote-login-password" label={t("login.remote.password")} type="password" value={password} onChange={(e) => setPassword(e.target.value)}
        autoComplete="current-password" autoFocus />
      <Field id="remote-login-code" label={t("login.code.label")} mono value={code} onChange={(e) => setCode(e.target.value)} placeholder={t("login.code.placeholder")}
        autoComplete="one-time-code" inputMode="text" maxLength={20} spellCheck={false} />
      <Button variant="primary" type="submit" className="login-wide" disabled={!password || !code.trim() || busy}>{t("login.code.submit")}</Button>
      {error && <div className="login-error" role="alert"><Icon name="alert" size={14} />{error}</div>}
    </form>
  );
}
