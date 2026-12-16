// Native mode: a chat on a subscription model whose turns run through the vendor's own client
// (Claude Code, Codex, Antigravity's agy) under that client's own login, rather than through the key
// proxy, which reused the client's login tokens and got an account suspended.
//
// The host reports each client (installed, signed in, its models, which route the vendor takes) at
// `GET /api/native/status`. The app reads that one answer for the model picker, the settings block
// and the marks on a native chat, so a client signed out in one place reads signed out everywhere.

import { useEffect, useState } from "react";
import { api, inPanel, type Preset, type ProviderConf } from "./api";
import { t } from "./i18n";
import { confirmDialog } from "./ui/primitives";
import { inShare } from "./visit";

export type NativeVendor = "claude" | "codex" | "agy";
export const NATIVE_VENDORS: NativeVendor[] = ["claude", "codex", "agy"];
export type NativeModel = { id: string; label: string; efforts: string[] };
export type NativeVendorStatus = {
  installed: boolean;
  version: string;
  logged_in: boolean;
  /** The command that signs the client in, run in a terminal where the host runs. */
  login_hint: string;
  models: NativeModel[];
  mode: "native" | "direct";
  /** Whether the vendor has a key proxy route at all: never for agy. */
  direct_allowed: boolean;
};
export type NativeStatus = { vendors: Partial<Record<NativeVendor, NativeVendorStatus>> };

const STATUS_PATH = "/api/native/status";

/** The key proxy providers that reuse a client's login, by the vendor whose client it is. */
export const DIRECT_PROVIDERS: Record<string, NativeVendor> = { claude: "claude", codex: "codex" };

export function nativeProvider(vendor: NativeVendor): string {
  return `native-${vendor}`;
}

/** The vendor a native provider or preset id names (`native-claude`, `native-codex.gpt-5`), else null. */
export function nativeVendorOf(...names: (string | null | undefined)[]): NativeVendor | null {
  for (const name of names) {
    const match = /^native-(claude|codex|agy)(?:[./]|$)/.exec(name ?? "");
    if (match) return match[1] as NativeVendor;
  }
  return null;
}

export function vendorName(vendor: NativeVendor): string {
  return t(`native.vendor.${vendor}`);
}

// One read shared by every reader on the page, and read again after the operator changes a route:
// the picker, the settings block and a chat's header all ask, and three reads of one answer, or a
// header still saying "direct" after the switch, would be the cost of each keeping its own.
let cached: NativeStatus | null = null;
let pending: Promise<NativeStatus | null> | null = null;
const listeners = new Set<(status: NativeStatus | null) => void>();

export function loadNativeStatus(fresh = false): Promise<NativeStatus | null> {
  // The extension's side panel and a live link's visitor may reach only their own doors, which do not
  // serve the clients' status: asking there is refused and counted as a reach past the door, so neither
  // lists native models.
  if (inPanel() || inShare()) return Promise.resolve(null);
  if (!fresh && cached) return Promise.resolve(cached);
  if (!fresh && pending) return pending;
  pending = api.get<NativeStatus>(STATUS_PATH)
    .then((status) => {
      cached = status && typeof status === "object" && status.vendors ? status : { vendors: {} };
      for (const listener of listeners) listener(cached);
      return cached;
    })
    // A host without native mode answers 404; the app then simply offers no native models.
    .catch(() => null)
    .finally(() => { pending = null; });
  return pending;
}

/** The status, read once per page and again whenever someone calls `loadNativeStatus(true)`:
 *  undefined while the first read is out, null when the host does not report native clients. */
export function useNativeStatus(): NativeStatus | null | undefined {
  const [status, setStatus] = useState<NativeStatus | null | undefined>(cached ?? undefined);
  useEffect(() => {
    let gone = false;
    listeners.add(setStatus);
    void loadNativeStatus().then((next) => { if (!gone) setStatus(next); });
    return () => { gone = true; listeners.delete(setStatus); };
  }, []);
  return status;
}

/** Forget the shared answer; for tests, which load a page's worth of states one after another. */
export function resetNativeStatus(): void {
  cached = null;
  pending = null;
}

/** The native presets each client reports, keyed `native-<vendor>.<model>`, as the picker lists presets. */
export function nativePresets(status: NativeStatus | null): Record<string, Preset> {
  const out: Record<string, Preset> = {};
  for (const vendor of NATIVE_VENDORS) {
    const row = status?.vendors[vendor];
    if (!row?.installed) continue;
    for (const model of row.models ?? []) {
      out[`${nativeProvider(vendor)}.${model.id}`] = {
        provider: nativeProvider(vendor), model: model.id, label: model.label || model.id,
        thinking: (model.efforts ?? []).length > 0, reasoning_effort: "", images: true, context_window: 0, max_output_tokens: 0,
      };
    }
  }
  return out;
}

/** The efforts a native model takes, as its client reported them, or null for any other preset. The
 *  picker offered every level on every model, and agy's Claude stops at high while its orchestrators
 *  take none. */
export function nativeEfforts(presetId: string, status: NativeStatus | null): string[] | null {
  const vendor = nativeVendorOf(presetId);
  if (!vendor) return null;
  const model = presetId.slice(presetId.indexOf(".") + 1);
  return status?.vendors[vendor]?.models?.find((m) => m.id === model)?.efforts ?? null;
}

/** A native preset's own name, for a chat whose model the host reports by its id: the chip read
 *  "native-claude.opus" where every other chat reads a model's name. Anything else comes back as it is. */
export function nativeLabel(model: string, status: NativeStatus | null): string {
  if (!nativeVendorOf(model)) return model;
  return nativePresets(status)[model]?.label ?? model;
}

/** The providers the native presets belong to, named for the picker's providers column. */
export function nativeProviders(status: NativeStatus | null): Record<string, ProviderConf> {
  const out: Record<string, ProviderConf> = {};
  for (const vendor of NATIVE_VENDORS) {
    if (!status?.vendors[vendor]?.installed) continue;
    out[nativeProvider(vendor)] = { kind: "native", name: t(`provider.name.native-${vendor}`), base_url: "", timeout_seconds: 0, billing: "subscription" };
  }
  return out;
}

/** What stops a native client answering, in the picker's word for it, or "" when it is ready. */
export function nativeWarning(row: NativeVendorStatus | undefined): string {
  if (!row) return "";
  if (!row.installed) return t("native.status.missing.short");
  if (!row.logged_in) return t("prov.status.signin");
  return "";
}

/** The route mark a preset's row carries: native, or the key proxy's direct route of a vendor that has
 *  a native client, with what that route does said in its title. */
export function routeMark(provider: string, status: NativeStatus | null): { route: "native" | "direct"; word: string; title: string } | null {
  const vendor = nativeVendorOf(provider);
  if (vendor) return { route: "native", word: t("native.mark"), title: t("native.mark.title", { vendor: vendorName(vendor) }) };
  const direct = DIRECT_PROVIDERS[provider];
  if (!direct) return null;
  const off = status?.vendors[direct]?.mode === "native";
  return { route: "direct", word: t("native.direct.mark"), title: t(off ? "native.direct.off.title" : "native.direct.title", { vendor: vendorName(direct) }) };
}

const UNATTENDED_KEY = "daedalus.native.unattended.";

/**
 * Before a goal or a schedule first runs a native chat unattended: the notice that this is the riskiest
 * use of a subscription under its terms, once per chat. Answers whether to go on; a "yes" is remembered
 * for that chat, so the notice does not become a question asked before every goal.
 */
export async function unattendedNotice(sessionId: string, vendor: NativeVendor, what: "goal" | "schedule"): Promise<boolean> {
  const key = `${UNATTENDED_KEY}${sessionId}`;
  try {
    if (localStorage.getItem(key)) return true;
  } catch {
    // Storage refused (a private window): the notice is shown each time rather than never.
  }
  const ok = await confirmDialog({
    title: t("native.unattended.title"),
    body: t("native.unattended.body", { what: t(`native.unattended.${what}`), vendor: vendorName(vendor) }),
    action: t("native.unattended.action"),
  });
  if (ok) {
    try {
      localStorage.setItem(key, "1");
    } catch {
      // As above: nothing to remember it in.
    }
  }
  return ok;
}
