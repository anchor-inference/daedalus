// What the secrets manager knows about a secret without its value, and the orderings it draws them in.
// A list from the host never carries a value (api_secrets.py): everything here works on names, grants
// and times, so nothing in this file can leak one.

export type SecretTarget = "session" | "project";

/** One place a secret is granted: a chat, or a project and every chat of it. */
export type SecretAccess = { kind: SecretTarget; id: string; title: string; granted_at: string };

/** How the open chat may use a secret: granted to the chat itself, to its project, or handed to the
 *  staff member whose session this is. */
export type SecretVia = SecretTarget | "staff";

/** A secret of the bank as the host shows it: everything but the value, and where it is granted. */
export type SecretView = {
  id: string;
  name: string;
  note: string;
  placeholder: string;
  env: string;
  created_at: string;
  updated_at: string;
  last_used_at: string | null;
  last_used_by: string;
  uses: number;
  readable: boolean;
  /** Every chat and project it is granted to; empty is a secret in the bank that nothing may use yet. */
  access: SecretAccess[];
  /** Listed for a chat: how that chat reaches it. Absent on a secret the chat cannot use. */
  via?: SecretVia;
};

/** What a draft carries: the name it goes by, how the chat reaches it, and what this draft did to put
 *  it there, so that taking the chip off undoes exactly that. `fresh`: the draft made the secret.
 *  `granted`: the draft granted it to the chat or its project. A grant someone else made, or a secret
 *  that has access elsewhere, stays as it is. */
export type AttachedSecret = { id: string; name: string; scope: SecretVia; fresh: boolean; granted?: { kind: SecretTarget; target_id: string } };

/** A sign-in saved from the browser's private form: the site and when, never the username or password. */
export type SavedLoginView = { id: string; site: string; name: string; created_at: string; updated_at: string; last_used_at: string | null; uses: number; readable: boolean };

export type SecretsList = {
  secrets: SecretView[];
  /** With a chat: the rest of the bank, which the chat may be granted from here. */
  others?: SecretView[];
  logins?: SavedLoginView[];
  /** Without a chat: the projects a secret can be granted to. */
  projects?: { id: string; name: string }[];
  project_id?: string | null;
  project_name?: string | null;
};

/** One line of the host's trail of who looked at or changed a secret: never the value. */
export type SecretAudit = { at: string; name: string; action: string; via: string };

/** Where a secret is named, and its trail: asked for the one secret that is open, never for the list. */
export type SecretUsage = { conversations: number; titles: { id: string; title: string }[]; audit?: SecretAudit[] };

/** The name as the host will keep it, shown while typing so the placeholder is no surprise. */
export function secretName(raw: string): string {
  return raw.trim().toLowerCase().replace(/[\s.-]+/g, "_");
}

export function validSecretName(raw: string): boolean {
  return /^[a-z][a-z0-9_]{0,47}$/.test(secretName(raw));
}

export const placeholderOf = (name: string) => `«secret:${name}»`;

/** Whether a secret answers a search: its name, its note, or a chat or project it is granted to. */
export function matchesSecret(secret: SecretView, query: string): boolean {
  const q = query.trim().toLowerCase();
  if (!q) return true;
  return [secret.name, secret.note, ...(secret.access ?? []).map((a) => a.title)].some((part) => part.toLowerCase().includes(q));
}

export type SecretSort = "used" | "name" | "changed";

const when = (iso: string | null | undefined) => (iso ? Date.parse(iso) || 0 : 0);

/** The list in the order asked for. "Recently used" puts the never-used last, newest change first
 *  among them, so a secret just handed over is not buried under thirty that ran last night. */
export function sortSecrets(list: SecretView[], sort: SecretSort): SecretView[] {
  // Two secrets may share a name in the bank (each project its own github_token): the first place each
  // is granted keeps them apart in a steady order.
  const byName = (a: SecretView, b: SecretView) => a.name.localeCompare(b.name) || (a.access?.[0]?.title ?? "").localeCompare(b.access?.[0]?.title ?? "");
  const out = [...list];
  if (sort === "name") return out.sort(byName);
  if (sort === "changed") return out.sort((a, b) => when(b.updated_at) - when(a.updated_at) || byName(a, b));
  return out.sort((a, b) => when(b.last_used_at) - when(a.last_used_at) || when(b.updated_at) - when(a.updated_at) || byName(a, b));
}

export type SecretTab = "chat" | "project" | "bank";

/** Which of a chat's three views a secret is listed in: what the chat itself was granted (or, in a
 *  staff member's session, handed), what it reaches through its project, or the whole bank. */
export function inTab(secret: SecretView, tab: SecretTab): boolean {
  if (tab === "chat") return secret.via === "session" || secret.via === "staff";
  if (tab === "project") return secret.via === "project";
  return true;
}

/** The access with the open chat and its project first, then projects before chats, each by title: the
 *  place the reader is in is the one a row names when it has room for one. */
export function orderAccess(access: SecretAccess[], here?: { session?: string; project?: string | null }): SecretAccess[] {
  const rank = (a: SecretAccess) => (a.kind === "session" && a.id === here?.session ? 0 : a.kind === "project" && a.id === here?.project ? 1 : a.kind === "project" ? 2 : 3);
  return [...access].sort((a, b) => rank(a) - rank(b) || a.title.localeCompare(b.title));
}

/** What the host wrote as the last user of a secret, taken apart: the tool, and the chat it ran in
 *  ("Exec in <chat id>", "MCP files (read) in <chat id>") or the site it typed into ("BrowserAct (agent)
 *  on https://…"). Anything else is shown as written. */
export function usedBy(raw: string): { tool: string; session?: string; site?: string } {
  const text = raw.trim();
  const chat = /^(.*\S)\s+in\s+([A-Za-z0-9_-]{6,})$/.exec(text);
  if (chat) return { tool: chat[1], session: chat[2] };
  const site = /^(.*\S)\s+on\s+(\S+)$/.exec(text);
  if (site) return { tool: site[1], site: site[2] };
  return { tool: text };
}
