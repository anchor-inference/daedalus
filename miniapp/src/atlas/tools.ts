// The assistant's steps as the operator reads them: what it did, in words ("Searched memory · Tokyo",
// "Linked pages · 3 times"), never the name of the tool that did it. The names are the agent's means; the
// operator asked a person-like assistant a question, and a row reading `WikiSearch` is machinery showing.
// The chat's step renderer asks `atlasStep` before its generic fallback, and groups a run of one family
// under the family's own sentence.

import { plural, t } from "../i18n";

/** Each tool of the assistant's registry (`config.ATLAS_TOOLS` on the host), by the family its steps fold into. */
const FAMILY: Record<string, "find" | "read" | "write" | "link" | "act"> = {
  WikiSearch: "find", WikiList: "find", Timeline: "find", MemoryLookup: "find", ChatLookup: "find", TgListChats: "find", TgSearchMessages: "find",
  WikiRead: "read", GraphNeighbors: "read", GraphCommunities: "read", Profile: "read", TgReadChat: "read",
  WikiCreate: "write", WikiPatch: "write", WikiMerge: "write", WikiReshape: "write", RawStore: "write", MediaAnalyze: "write", WebClip: "write", TgDownloadMedia: "write",
  GraphLink: "link",
  WikiLint: "act", BridgeCalendar: "act", BridgeDelegate: "act", SuggestNext: "act", RemindMe: "act", TgImportSavedMessages: "act",
  WikiCount: "find", WebSearch: "find", HelperKeep: "write", Helper: "act",
  WikiStrike: "write", WikiBulk: "write", WikiUndo: "write", RawRead: "read", LifeRun: "act",
};

/** The names the host's registry gives the assistant's tools; a check asserts none of them reaches a screen. */
export const ATLAS_TOOLS: readonly string[] = Object.keys(FAMILY);

/** Which argument names the subject of a call, per tool: the words a step shows after its sentence. */
const SUBJECT: Record<string, string[]> = {
  RawStore: ["filename"], MediaAnalyze: [], WebClip: ["url"], WikiSearch: ["query"], WikiList: ["value", "by"], Timeline: ["period_from", "period_to"],
  MemoryLookup: ["query", "entries"], ChatLookup: ["query"], WikiRead: ["slug"], WikiCreate: ["title"], WikiPatch: ["slug"], WikiMerge: ["source_slug", "target_slug"],
  WikiReshape: ["slug", "title"], GraphLink: ["from_slug", "to_slug"], GraphNeighbors: ["slug"], GraphCommunities: [], WikiLint: [], BridgeCalendar: ["title", "start_at"],
  BridgeDelegate: ["title"], SuggestNext: [], RemindMe: ["text", "at"], Profile: ["section"], TgListChats: ["query"], TgReadChat: [], TgSearchMessages: ["query"],
  TgDownloadMedia: [], TgImportSavedMessages: ["since_date"],
  WikiCount: ["of", "by"], WebSearch: ["query"], HelperKeep: ["path"], Helper: ["title"],
  WikiStrike: ["what", "match"], WikiBulk: ["op", "value"], WikiUndo: [], RawRead: ["raw_id", "slug"], LifeRun: ["job"],
};

export function isAtlasTool(name: string): boolean {
  return name in FAMILY;
}

/** The family a turn's folded summary counts the step under ("looked things up 3 times"), "" for any other tool. */
export function atlasFamily(name: string): string {
  return name in FAMILY ? `atlas.${FAMILY[name]}` : "";
}

/** The subject of one call, "" when it has none worth showing. */
export function atlasToolDetail(name: string, args: Record<string, unknown>): string {
  return (SUBJECT[name] ?? [])
    .map((k) => args[k])
    .filter((v) => v !== undefined && v !== null && v !== "")
    .map((v) => (Array.isArray(v) ? v.join(", ") : typeof v === "string" ? v : JSON.stringify(v)))
    .join(" · ")
    .slice(0, 90);
}

/** One step's row: the sentence (`.on` while it runs, `.off` once done, as the chat's own steps), its subject,
 *  and the family a run of such steps folds into. */
export function atlasStep(name: string, args: Record<string, unknown>, running: boolean): { verb: string; family: string; detail: string } {
  const key = name === "Profile" && args.action === "note" ? "ProfileNote" : name;
  const verb = t(`atlas.step.${key}.${running ? "on" : "off"}`);
  return { verb, family: atlasFamily(name), detail: atlasToolDetail(name, args) };
}

/** A folded run of one family: "Searched 3 times", "Linked pages 2 times". */
export function atlasGroup(family: string, n: number, running: boolean): string {
  return plural(`atlas.steps.${family.slice("atlas.".length)}${running ? "" : ".done"}`, n);
}
