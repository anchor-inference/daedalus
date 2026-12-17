import { useEffect, useState } from "react";
import { api } from "./api";
import { t } from "./i18n";
import { isAudio } from "./meeting";
import { blobToWav } from "./wav";
import { Icon } from "./icons";
import { ModelSelect } from "./modelselect";
import { Select } from "./ui/primitives/select";
import { errorText } from "./ui";
import type { ResearchStart } from "./researchstart";
import "./research.css";

type Choices = { max_active?: number; models: string[]; leader: string; labels: Record<string, string>; presets: Record<string, { seconds: number }> };
const word = (key: string) => t(`research.${key}`);

// Audio goes through the same recogniser as dictation, before the session or paid run exists.
// The server's limit on the question; the planner turns it into short searches, so a dictated question fits.
export const QUESTION_LIMIT = 20000;

/** The chat's name for a first message: its first non-empty line, without heading or emphasis marks. */
export function chatTitle(text: string) {
  const line = text.split("\n").map((row) => row.replace(/^\s*(#{1,6}\s+|[-*>]\s+)/, "").replace(/[*_`]+/g, "").trim()).find(Boolean) ?? "";
  return line.length <= 120 ? line : line.slice(0, 119).trimEnd() + "…";
}

export async function researchFiles(session: string, files: File[], progress: (n: number) => void) {
  if (files.length > 6 || files.reduce((total, file) => total + file.size, 0) > 24 * 1024 * 1024) {
    throw new Error(word("fileLimit"));
  }
  const prepared: File[] = [];
  for (const file of files) {
    if (!isAudio(file)) {
      prepared.push(file);
      continue;
    }
    const form = new FormData();
    form.append("audio", await blobToWav(file), "recording.wav");
    const path = session ? `/api/sessions/${session}/transcribe` : "/api/transcribe";
    const result = await api.upload<{ transcript: string }>(path, form, progress);
    if (!result.transcript?.trim()) throw new Error(word("emptyAudio"));
    prepared.push(new File([result.transcript], "transcript.txt", { type: "text/plain" }));
  }
  return prepared;
}

export function startResearch(session: string, request: ResearchStart, files: File[], progress: (n: number) => void) {
  const path = "/api/sessions/" + session + "/research";
  if (!files.length) return api.post<{ id: string }>(path, request);
  const form = new FormData();
  form.append("command", JSON.stringify(request));
  for (const file of files) form.append("files", file);
  return api.upload<{ id: string }>(path + "/upload", form, progress);
}

export function useResearchMode(session: string, model: string, choices: Choices | undefined, attached: boolean, busy: boolean, leaderEffort: string) {
  const [enabled, setEnabled] = useState(false);
  const [worker, setWorker] = useState("");
  const [reviewer, setReviewer] = useState("");
  const [workerEffort, setWorkerEffort] = useState<string>();
  const [reviewerEffort, setReviewerEffort] = useState<string>();
  const [picker, setPicker] = useState("");
  const [parallel, setParallel] = useState(8);
  const [verifiers, setVerifiers] = useState(8);
  const [profile, setProfile] = useState("deep");
  const [consent, setConsent] = useState(false);
  const [remote, setRemote] = useState<Choices>();
  const [error, setError] = useState("");
  function toggle(on: boolean) {
    setEnabled(on);
    setConsent(false);
    setPicker("");
    setWorkerEffort(undefined);
    setReviewerEffort(undefined);
    setWorker("");
    setReviewer("");
    setProfile("deep");
    setParallel(8);
    setVerifiers(8);
    setRemote(undefined);
    setError("");
  }
  useEffect(() => { toggle(false); }, [session]);
  useEffect(() => { setConsent(false); }, [model, attached]);
  useEffect(() => {
    if (!session || !enabled) return;
    let current = true;
    setRemote(undefined);
    setError("");
    void api.get<Choices>(`/api/sessions/${session}/research?selected=`).then((data) => {
      if (current) setRemote(data);
    }).catch((e) => { if (current) setError(errorText(e)); });
    return () => { current = false; };
  }, [enabled, session, model]);

  const data = choices ?? remote;
  const capacity = Math.min(12, data?.max_active ?? 10);
  const slots = Array.from({ length: capacity }, (_, i) => ({ id: String(i + 1), label: String(i + 1) }));
  function width(key: string, value: number, change: (n: number) => void) {
    return <div><span>{word(key)}</span><Select label={word(key)} disabled={busy}
      value={String(Math.min(capacity, value))} options={slots} onChange={(id) => change(Number(id))} /></div>;
  }
  const models = data?.models ?? [];
  const leader = data?.leader ?? "";
  function role(name: string, preset: string, choose: (value: string) => void, effort: string, change: (value: string) => void) {
    return <div><span>{word(name)}</span>
      <ModelSelect allowedPresets={models} triggerLabel={word(name)} model={preset || leader} fallback={null}
        open={picker === name} onOpenChange={(open) => setPicker(open && !busy ? name : "")}
        onChoose={(choice) => { if ("preset" in choice) choose(choice.preset); }}
        thinking={!!effort} effort={effort} onChooseEffort={(level) => change(level === "off" ? "" : level)} />
    </div>;
  }
  const ready = !!data && models.includes(leader) && (!worker || models.includes(worker)) && (!reviewer || models.includes(reviewer));
  const canSend = ready && consent;
  function request(question: string): ResearchStart {
    return { action: "start", question, consent, profile, parallel: Math.min(parallel, capacity),
      verifiers: Math.min(verifiers, capacity), worker_preset: worker, reviewer_preset: reviewer,
      leader_effort: leaderEffort || "none", worker_effort: (workerEffort ?? leaderEffort) || "none",
      reviewer_effort: (reviewerEffort ?? leaderEffort) || "none" };
  }

  const bar = enabled && <div className="research-bar" role="group" aria-label={word("title")}>
    <div className="research-heading"><Icon name="search" size={16} /><strong>{word("title")}</strong>
      <button type="button" className="iconbtn small" aria-label={t("common.close")} disabled={busy} onClick={() => toggle(false)}><Icon name="close" size={15} /></button>
    </div>
    {data && <div className="research-controls">
      {role("searchRole", worker, setWorker, workerEffort ?? leaderEffort, setWorkerEffort)}
      {role("checkRole", reviewer, setReviewer, reviewerEffort ?? leaderEffort, setReviewerEffort)}
      <div><span>{word("time")}</span><Select label={word("duration")} value={profile} disabled={busy} onChange={setProfile}
        options={Object.entries(data.presets).map(([id, limit]) => ({ id, label: limit.seconds / 60 + " " + word("minutes"), hint: word(id) }))} /></div>
    </div>}
    {data && <div className="research-controls research-widths">
      <span>{word("concurrency")}</span>
      {width("parallel", parallel, setParallel)}
      {width("verifiers", verifiers, setVerifiers)}
    </div>}
    {error || (data && !ready) ? <span role="alert">{error || word("modelBlocked")}</span> :
      <label><input type="checkbox" checked={consent} disabled={busy || !ready} onChange={(e) => setConsent(e.target.checked)} />
        {word(attached ? "filesConsent" : "publicConsent")}</label>}
  </div>;
  return { enabled, toggle, bar, canSend, consent, request };
}
