// The Archivist's twenty tools in five groups, and the short line a chat step shows for each: the
// tool's own name (what the Archivist writes in its reasoning) and the one argument that says what it
// was about. The chat's step renderer asks `atlasToolStep` before its generic fallback.

export const ATLAS_TOOL_GROUPS = [
  { id: "capture", tools: ["RawStore", "MediaAnalyze", "WebClip"] },
  { id: "wiki", tools: ["WikiSearch", "WikiRead", "WikiCreate", "WikiPatch", "WikiMerge"] },
  { id: "graph", tools: ["GraphLink", "GraphNeighbors", "GraphCommunities"] },
  { id: "bridge", tools: ["WikiLint", "BridgeCalendar", "BridgeDelegate", "SuggestNext"] },
  { id: "telegram", tools: ["TgListChats", "TgReadChat", "TgSearchMessages", "TgDownloadMedia", "TgImportSavedMessages"] },
] as const;

export const ATLAS_TOOLS: readonly string[] = ATLAS_TOOL_GROUPS.flatMap((g) => g.tools);

/** Which argument names the subject of a call, per tool. */
const SUBJECT: Record<string, string[]> = {
  RawStore: ["filename", "source"],
  MediaAnalyze: ["raw_id", "mode"],
  WebClip: ["url"],
  WikiSearch: ["query"],
  WikiRead: ["slug"],
  WikiCreate: ["title"],
  WikiPatch: ["slug", "reason"],
  WikiMerge: ["source_slug", "target_slug"],
  GraphLink: ["from_slug", "relation", "to_slug"],
  GraphNeighbors: ["slug"],
  GraphCommunities: [],
  WikiLint: ["checks"],
  BridgeCalendar: ["title", "start_at"],
  BridgeDelegate: ["title", "action"],
  SuggestNext: [],
  TgListChats: ["query", "kind"],
  TgReadChat: ["chat_id"],
  TgSearchMessages: ["query"],
  TgDownloadMedia: ["chat_id", "message_id"],
  TgImportSavedMessages: ["since_date"],
};

/** The detail of one Atlas tool call, "" for a tool that is not the Archivist's. */
export function atlasToolDetail(name: string, args: Record<string, unknown>): string {
  const keys = SUBJECT[name];
  if (!keys) return "";
  return keys
    .map((k) => args[k])
    .filter((v) => v !== undefined && v !== null && v !== "")
    .map((v) => (Array.isArray(v) ? v.join(", ") : typeof v === "string" ? v : JSON.stringify(v)))
    .join(" · ")
    .slice(0, 90);
}

export function isAtlasTool(name: string): boolean {
  return ATLAS_TOOLS.includes(name);
}
