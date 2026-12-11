// The viewer's Share: a public link to the artifact. The box says whether a link is out, makes one,
// copies it, chooses whether it follows the live version or stays on the one shown now, and turns
// it off. The link is the app's own address with the host's token, so whoever holds it needs no
// account: that is said in the box before the link is made.

import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../api";
import { t } from "../i18n";
import { Icon } from "../icons";
import { invalidate } from "../store";
import { errorText } from "../ui";
import { copyText } from "../ui/components";
import { Button, Popover, Segmented } from "../ui/primitives";

/** The link in force, as the host answers it: `version` null follows the live version. */
export type ShareLink = { token: string; url_path: string; version: number | null; created_at?: string | null };

/** The address handed on: the app's own origin, whatever host the operator opened it at. */
export function shareUrl(link: ShareLink, origin: string): string {
  return `${origin.replace(/\/$/, "")}${link.url_path.startsWith("/") ? "" : "/"}${link.url_path}`;
}

export function ShareMenu({ artifactId, version, shared, narrow, toast, small = false, onShared }: { artifactId: string; version: number; shared: boolean; narrow: boolean; toast: (message: string) => void; small?: boolean; onShared?: (shared: boolean) => void }) {
  const button = useRef<HTMLSpanElement>(null);
  const [open, setOpen] = useState(false);
  const [link, setLink] = useState<ShareLink | null | undefined>(undefined);
  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState(false);
  const path = `/api/artifacts/${encodeURIComponent(artifactId)}/share`;

  const load = useCallback(() => {
    api.get<ShareLink | null>(path).then((answer) => setLink(answer && answer.token ? answer : null)).catch((error) => { setLink(null); toast(errorText(error)); });
  }, [path, toast]);
  useEffect(() => {
    if (open) load();
  }, [load, open]);
  useEffect(() => { setLink(undefined); setOpen(false); }, [artifactId]);

  async function act(run: () => Promise<ShareLink | null>) {
    if (busy) return;
    setBusy(true);
    try {
      const made = await run();
      setLink(made);
      setCopied(false);
      // The viewer's own mark follows at once; the host's event says the same a moment later.
      onShared?.(made !== null);
      invalidate("/api/artifacts");
    } catch (error) {
      toast(errorText(error));
    } finally {
      setBusy(false);
    }
  }
  const make = (pinned: number | null) => act(() => api.post<ShareLink>(path, { version: pinned }));
  const revoke = () => act(async () => { await api.delete(path); return null; });
  const address = link ? shareUrl(link, window.location.origin) : "";
  const copy = async () => {
    if (!address) return;
    if (await copyText(address)) setCopied(true);
    else toast(t("artifacts.share.copy.failed"));
  };
  const on = link ? true : link === null ? false : shared;

  return (
    <>
      <span ref={button} className="af-share-anchor">
        <Button variant={small ? "default" : "quiet"} size={small ? "sm" : "md"} icon="share" className={on ? "af-shared" : ""} aria-label={t("artifacts.share")} aria-expanded={open} aria-haspopup="dialog" onClick={() => setOpen((now) => !now)} data-action="share" data-shared={on ? "true" : "false"}>
          {!narrow && <span className="af-bar-word">{t("artifacts.share")}</span>}
        </Button>
      </span>
      {open && (
        <Popover anchor={button.current} onClose={() => setOpen(false)} label={t("artifacts.share")} role="dialog" side="bottom" align="end" width={340} className="af-share">
          <div className="af-share-body" data-share-state={link === undefined ? "loading" : link ? "on" : "off"}>
            <b className="af-share-title">{t(link ? "artifacts.share.on" : "artifacts.share.title")}</b>
            <span className="af-share-note">{t("artifacts.share.note")}</span>
            {link === undefined && <span className="af-share-note" role="status">{t("common.loading")}</span>}
            {link === null && (
              <Button variant="primary" icon="link" busy={busy} onClick={() => void make(null)} data-action="share-create">{t("artifacts.share.create")}</Button>
            )}
            {link && (
              <>
                <div className="af-share-link">
                  <input className="af-share-url" readOnly value={address} aria-label={t("artifacts.share.link")} onFocus={(event) => event.currentTarget.select()} />
                  <Button size="sm" icon={copied ? "check" : "copy"} onClick={() => void copy()} data-action="share-copy">{t(copied ? "artifacts.share.copied" : "artifacts.share.copy")}</Button>
                </div>
                <Segmented<"live" | "pinned">
                  value={link.version === null ? "live" : "pinned"}
                  label={t("artifacts.share.follow")}
                  onChange={(next) => void make(next === "live" ? null : version)}
                  options={[{ id: "live", label: t("artifacts.share.live") }, { id: "pinned", label: t("artifacts.share.pinned", { n: link.version ?? version }) }]}
                />
                <span className="af-share-note">{link.version === null ? t("artifacts.share.live.hint") : t("artifacts.share.pinned.hint", { n: link.version })}</span>
                <div className="af-share-foot">
                  <a className="btn small ghost" href={address} target="_blank" rel="noreferrer" data-action="share-open"><Icon name="external" size={14} />{t("artifacts.share.open")}</a>
                  <Button size="sm" variant="danger" busy={busy} onClick={() => void revoke()} data-action="share-revoke">{t("artifacts.share.revoke")}</Button>
                </div>
              </>
            )}
          </div>
        </Popover>
      )}
    </>
  );
}
