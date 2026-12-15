import type { Settings } from "./api";

export type ResearchStart = {
  action: "start"; question: string; consent: boolean; profile: string;
  parallel: number; verifiers: number;
  worker_preset: string; reviewer_preset: string; leader_effort: string; worker_effort: string; reviewer_effort: string;
};

export function researchQuestion(text: string) {
  const match = /^[\/\\](?:research|deep[-_ ]?research)(?:\s+([\s\S]*))?$/i.exec(text.trim());
  return match ? match[1]?.trim() ?? "" : null;
}

// A new chat has no session endpoint yet. Send the profile name so the host sets the actual limits.
export function researchChoices(settings: Settings, leader: string) {
  const policy = settings.subagents?.models;
  const models = Object.entries(settings.presets).filter(([id, preset]) =>
    preset.model && (settings.providers_available ?? []).includes(preset.provider) &&
    (policy?.mode === "session" ? id === leader : policy?.mode === "chosen" ? policy.presets.includes(id) : true)
  ).map(([id]) => id);
  return {
    leader, models, max_active: settings.subagents?.max_active, labels: Object.fromEntries(models.map((id) => [id, settings.presets[id].label || id])),
    runs: [], presets: { standard: { seconds: 900 }, deep: { seconds: 3600 }, exhaustive: { seconds: 14400 } },
  };
}

let arriving: { session: string; run: string } | null = null;

export function showResearchOnArrival(session: string, run: string) {
  arriving = { session, run };
}

export function takeResearch(session: string) {
  if (arriving?.session !== session) return null;
  const item = arriving;
  arriving = null;
  return item;
}
