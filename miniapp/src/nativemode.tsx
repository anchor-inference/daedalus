// What native mode looks like in the app: the block in Settings → Subscription accounts that says, per
// vendor, whether its client is installed and signed in and which route the vendor takes; the mark in a
// native chat's header; and the badge on a step the client ran itself rather than Daedalus.
//
// Choosing the key proxy's direct route for Claude or Codex asks first and says plainly what it does:
// it reuses the client's login tokens, which breaks the vendor's terms and can get the account banned.
// Antigravity has no such route and never will, so its block has no switch, only the reason.

import { useState } from "react";
import { api } from "./api";
import { CopyValue } from "./detailsparts";
import { t } from "./i18n";
import { Icon } from "./icons";
import { NATIVE_VENDORS, type NativeVendor, type NativeVendorStatus, loadNativeStatus, useNativeStatus, vendorName } from "./native";
import { Row, SetBlock, SetGroup } from "./settingsrow";
import { errorText } from "./ui";
import { Badge, Dot, Segmented, confirmDialog } from "./ui/primitives";
import "./native.css";

/** The header's mark of a chat that runs in a vendor's own client. Its title says what that costs. */
export function NativeMark({ vendor }: { vendor: NativeVendor | null }) {
  if (!vendor) return null;
  const name = vendorName(vendor);
  return (
    <span className="native-mark" data-native={vendor} title={t("native.head.title", { vendor: name })}>
      <Icon name="plug" size={11} />
      <span className="native-word">{t("native.head.mark", { vendor: name })}</span>
    </span>
  );
}

/** The badge on a tool call the client ran itself (`origin: "cli"`): its own shell, its own editor. */
export function CliBadge({ vendor }: { vendor: NativeVendor | null }) {
  const name = vendor ? vendorName(vendor) : t("native.tool.cli");
  return <span className="act-cli" data-origin="cli" title={t("native.tool.cli.title", { vendor: name })}>{t("native.tool.cli")}</span>;
}

type Mode = NativeVendorStatus["mode"];

function VendorBlock({ vendor, row, busy, onMode, toast }: { vendor: NativeVendor; row: NativeVendorStatus | undefined; busy: boolean; onMode: (mode: Mode) => void; toast: (text: string) => void }) {
  const name = vendorName(vendor);
  const installed = !!row?.installed;
  const signedIn = installed && !!row?.logged_in;
  const switchable = vendor !== "agy" && !!row?.direct_allowed;
  return (
    <SetGroup title={name} note={t("native.settings.title")} data-native-vendor={vendor}>
      <Row title={t("native.row.client")} desc={installed ? t("native.status.installed", { version: row?.version || "?" }) : t("native.status.missing")} data-native-row="client">
        <span className="native-state" data-native-installed={installed ? "yes" : "no"}>
          <Dot tone={installed ? "live" : "attention"} />
        </span>
      </Row>
      {installed && (
        <Row title={t("native.row.login")} desc={signedIn ? t("native.status.signedin") : t("native.status.signedout")} data-native-row="login" stack={!signedIn && !!row?.login_hint}>
          {!signedIn && row?.login_hint ? (
            <span className="native-login">
              <span className="native-login-says">{t("native.status.login")}</span>
              <CopyValue value={row.login_hint} toast={toast} max={48} data={{ "native-login": vendor }} />
            </span>
          ) : (
            <span className="native-state" data-native-signed-in={signedIn ? "yes" : "no"}><Dot tone={signedIn ? "live" : "attention"} /></span>
          )}
        </Row>
      )}
      {switchable ? (
        <Row title={t("native.row.route")} desc={t(row?.mode === "direct" ? "native.mode.direct.sub" : "native.mode.native.sub", { vendor: name })} stack data-native-row="route">
          <Segmented<Mode>
            className="native-route"
            label={t("native.row.route")}
            value={row?.mode ?? "native"}
            onChange={onMode}
            options={[
              { id: "native", label: t("native.mode.native"), disabled: busy },
              { id: "direct", label: t("native.mode.direct"), disabled: busy, badge: <Icon name="alert" size={12} /> },
            ]}
          />
        </Row>
      ) : vendor === "agy" ? (
        <SetBlock data-native-row="route">
          <span className="native-only">
            <Badge tone="live">{t("native.mark")}</Badge>
            <span className="sub">{t("native.agy.only")}</span>
          </span>
        </SetBlock>
      ) : null}
    </SetGroup>
  );
}

/** Settings → Subscription accounts, first: each vendor's own client and the route its chats take. */
export function NativeModeCard({ toast }: { toast: (text: string) => void }) {
  const status = useNativeStatus();
  const [busy, setBusy] = useState<NativeVendor | null>(null);
  if (status === null) return null;
  const choose = async (vendor: NativeVendor, mode: Mode) => {
    const name = vendorName(vendor);
    if (mode === "direct" && !(await confirmDialog({
      title: t("native.direct.confirm.title", { vendor: name }),
      body: t("native.direct.confirm.body", { vendor: name }),
      action: t("native.direct.confirm.action"),
      danger: true,
    }))) return;
    setBusy(vendor);
    try {
      await api.put("/api/native/mode", { vendor, mode, acknowledge_risk: mode === "direct" });
      await loadNativeStatus(true);
    } catch (e) {
      toast(errorText(e));
    } finally {
      setBusy(null);
    }
  };
  return (
    <div className="native-mode" data-setting="accounts.native">
      <p className="set-help">{t("native.settings.sub")}</p>
      {status === undefined
        ? <SetGroup><SetBlock><span className="sub">{t("common.loading")}</span></SetBlock></SetGroup>
        : NATIVE_VENDORS.map((vendor) => (
          <VendorBlock key={vendor} vendor={vendor} row={status.vendors[vendor]} busy={busy === vendor} onMode={(mode) => void choose(vendor, mode)} toast={toast} />
        ))}
    </div>
  );
}
