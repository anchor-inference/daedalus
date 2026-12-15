import { useEffect, useState } from "react";
import { api } from "./api";
import { useEvent } from "./events";
import { t } from "./i18n";
import { errorText } from "./ui";
import { Select } from "./ui/primitives/select";
import { Sheet } from "./ui/dialogs";
import { Button } from "./ui/primitives";
import { Icon } from "./icons";
import type { ResearchStart } from "./researchstart";
import "./research.css";

type Limits = Record<string, number | null>;
type Run = {
  worker_preset?: string; reviewer_preset?: string; id: string; topic: string; status: string; stage: string; reason: string; preset: string;
  limits: Limits; used: { seconds: number; calls: number; tokens: number; searches: number; usd: number; estimated?: boolean; unpriced?: boolean };
  tasks: { id: string; question: string; depends: string[]; status: string; rounds: number; provider: string; query: string }[];
  sources: Record<string, { id: string; title: string; url: string; verification: string; notice: string; published: string; full_text: string }>;
  evidence: Record<string, { source: string; quote: string; page?: number; start: number; end: number }>;
  findings: { task: string; summary: string; claims: { id: string; text: string; verdict: string; reason: string; evidence: string[] }[] }[];
  gaps: string[];
};
type Listing = { labels?: Record<string, string>; models?: string[]; leader?: string; presets: Record<string, Limits>; runs: Run[] };

const word = (id: string) => t(`research.${id}`);

function download(name: string, body: string) {
  const link = document.createElement("a");
  link.href = URL.createObjectURL(new Blob([body], { type: "text/plain;charset=utf-8" }));
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

type Launch = { choices: Listing; start: (request: ResearchStart) => Promise<void> };
type ResearchProps = { session: string; topic?: string; selected?: string; launch?: Launch };

export function ResearchSheet({ onClose, ...props }: ResearchProps & { onClose: () => void }) {
  return <Sheet title={word("title")} size="sm" className="research-sheet" onClose={onClose}>
    <Research {...props} />
  </Sheet>;
}

export function Research({ session, topic, selected, launch }: ResearchProps) {
  const dialog = topic !== undefined;
  const [worker, setWorker] = useState("");
  const [reviewer, setReviewer] = useState("");
  const path = "/api/sessions/" + session + "/research";
  const [open, setOpen] = useState(dialog);
  const [saved, setListing] = useState<Listing>();
  const listing = launch?.choices ?? saved;
  const [id, setId] = useState(selected ?? "");
  const [parent, setParent] = useState("");
  const [task, setTask] = useState("");
  const [question, setQuestion] = useState(topic ?? "");
  const [consent, setConsent] = useState(false);
  const [profile, setProfile] = useState(dialog ? "deep" : "standard");
  const [custom, setCustom] = useState<Limits>();
  const [files, setFiles] = useState<Record<string, string>>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const run = listing?.runs.find((r) => r.id === id && r.tasks);
  const limits = custom ?? run?.limits ?? listing?.presets[profile] ?? listing?.presets.standard;
  const models = (listing?.models ?? []).map((name) => ({ id: name, label: listing?.labels?.[name] || name, hint: listing?.labels?.[name] ? name : undefined }));
  const leader = listing?.leader ?? "";
  const unavailable = !!listing?.models && !listing.models.includes(leader);
  const running = run?.status === "running";
  const paused = run?.status === "paused";
  const active = listing?.runs.some((r) => r.status === "running");

  useEvent(["research.changed"], (event) => {
    if (open && event.session_id === session && (!id || id === event.payload.run_id)) setRefresh((n) => n + 1);
  }, [open, session, id]);
  useEffect(() => {
    if (!open || launch) return;
    let current = true;
    const load = () => api.get<Listing>(path + "?selected=" + encodeURIComponent(id)).then((data) => {
      if (!current) return;
      if (dialog && !listing && !topic) {
        const background = data.runs.find((item) => item.status === "running");
        if (background) setId(background.id);
      }
      setListing(data);
    }).catch((e) => { if (current) setError(errorText(e)); });
    void load();
    const timer = window.setInterval(load, active ? 5000 : 30000);
    return () => { current = false; clearInterval(timer); };
  }, [open, path, refresh, active, id]);

  function select(value: string) {
    setId(value);
    setCustom(undefined);
    setFiles(undefined);
    setQuestion("");
    setTask("");
    setParent("");
    setConsent(false);
    setError("");
  }

  async function act(action: string) {
    setBusy(true);
    setError("");
    try {
      if (launch) {
        await launch.start({ action: "start", question: question.trim(), consent, profile,
          worker_preset: worker || leader, reviewer_preset: reviewer || leader });
      } else if (action === "view") {
        setFiles(await api.get<Record<string, string>>(path + "/" + id));
      } else {
        const answer = await api.post<{ id: string }>(path, { action, id, task, question, consent, profile, limits, worker_preset: worker, reviewer_preset: reviewer, depends: parent ? [parent] : [] });
        select(answer.id);
        setRefresh((n) => n + 1);
      }
    } catch (e) { setError(errorText(e)); }
    finally { setBusy(false); }
  }
  const button = (action: string, disabled = false) => (
    <button type="button" disabled={busy || disabled} onClick={() => void act(action)}>{word(action)}</button>
  );
  const content = <>
    {dialog && !id && <div className="research-intro"><Icon name="search" size={20} /><span>{word("info")}</span></div>}
    {error && <p role="alert">{error}</p>}
    {listing && <div className="research-body">
      {(listing.runs.length > 0 || !dialog) && <Select disabled={busy} label={word("title")} value={id} onChange={select} size="md" options={[
        { id: "", label: word("new") },
        ...listing.runs.map((r) => ({ id: r.id, label: word(r.status) + " · " + r.topic })),
      ]} />}
      {run && <>
        <strong>{run.topic}</strong>
        <div role="status">{word(run.status)} · {word(run.stage)} · {run.preset}</div>
        {run.worker_preset && <small>{word("collector")} · {run.worker_preset}</small>}
        {run.reviewer_preset && <small>{word("reviewer")} · {run.reviewer_preset}</small>}
        {run.reason && <div>{Object.hasOwn(run.limits, run.reason) && word("limitsReached") + " · "}{word(run.reason)}</div>}
        {running && <div>{word("workers")} · {run.tasks.filter((item) => item.status === "running").map((item) => item.id).join(", ") || "—"}</div>}
        <div className="research-actions">
          {running && button("pause")}
          {(paused || run.status === "partial") && button("resume", active)}
          {(paused || running) && button("cancel")}
          {button("view")}
        </div>
        <details open><summary>{word("budget")}{run.used.estimated && " ≈"}</summary>
          {(["seconds", "tokens", "calls", "searches", "usd"] as const).map((k) =>
            <div className="research-meter" key={k}>
              <span>{word(k)}</span>
              {run.limits[k] != null && <progress value={run.used[k]} max={run.limits[k] ?? 1} />}
              <span>{k === "usd" && run.used.unpriced ? word("unpriced") : Number(run.used[k].toFixed(k === "usd" ? 5 : 0))} / {run.limits[k] ?? "—"}</span>
            </div>)}
        </details>
        <details open><summary>{word("plan")} · {run.tasks.filter((item) => item.status === "done").length}/{run.tasks.length}</summary>
        {run.tasks.map((task) => <div key={task.id} className="research-task" data-status={task.status}>
          <b>{task.id} · {word(task.status)}</b> {task.depends.length > 0 && " ← " + task.depends.join(", ")}
          <div>{task.question}</div>
          {task.query && <small>{task.provider} · {task.query}</small>}
        </div>)}
        </details>
        {run.gaps.map((gap, index) => <div key={index}>? {gap}</div>)}
        <details><summary>{word("sources")} · {Object.keys(run.sources).length} · {word("verified")} {Object.values(run.sources).filter((s) => s.verification === "matched").length}</summary>
          {Object.values(run.sources).map((s) => <p key={s.id}>
            <a href={s.url} target="_blank" rel="noreferrer">{s.title || s.url}</a><br />
            {s.published} · {word(s.verification)} · {word(s.full_text)}
            {s.notice !== "unknown" && <strong> · {word(s.notice)}</strong>}
          </p>)}
        </details>
        <details><summary>{word("findings")} · {run.findings.length}</summary>
          {run.findings.map((f, i) => <div key={i}><p>{f.task} · {word("interim")} · {f.summary}</p>
            {f.claims.map((c) => <details key={c.id}>
              <summary>{c.id} · {word(c.verdict)} · {c.text}</summary>
              <div>{c.reason}</div>
              {c.evidence.map((key) => {
                const quote = run.evidence[key];
                const src = run.sources[quote.source];
                return <blockquote key={key}>{quote.quote}<br />
                  <a href={src.url + (quote.page ? "#page=" + quote.page : "")} target="_blank" rel="noreferrer">
                    {src.title || src.id} · {quote.page ? word("page") + " " + quote.page : quote.start + "–" + quote.end}
                  </a>
                </blockquote>;
              })}
            </details>)}
          </div>)}
        </details>
        {files && <>
          <div className="research-actions">{Object.entries(files).map(([name, body]) =>
            <button key={name} onClick={() => download(name, body)}>{name}</button>)}</div>
          <pre>{files["report.md"]}</pre>
        </>}
      </>}
      {(!id || run) && !running && limits && <>
        {paused && <Select label={word("edit")} value={task} options={[
          { id: "", label: word("add") },
          ...run.tasks.filter((item) => item.status === "pending" && !item.rounds).map((item) => ({ id: item.id, label: item.id + " · " + item.question })),
        ]} onChange={(key) => {
          setTask(key);
          setQuestion(run.tasks.find((item) => item.id === key)?.question ?? "");
          setConsent(false);
        }} />}
        {run && !task && <Select label={word("after")} value={parent} options={[
          { id: "", label: word("independent") },
          ...run.tasks.map((item) => ({ id: item.id, label: word("after") + " " + item.id + " · " + item.question })),
        ]} onChange={setParent} />}
        <textarea aria-label={word(run ? "another" : "topic")} value={question} maxLength={600} placeholder={word(run ? "another" : "topic")} onChange={(e) => setQuestion(e.target.value)} />
        {!run && <>
          <div className="research-time" role="group" aria-label={word("duration")}>
            {Object.entries(listing.presets).map(([p, budget]) =>
              <button type="button" key={p} aria-pressed={profile === p} onClick={() => { setProfile(p); setCustom(undefined); }}>
                <strong>{word(p)}</strong><span>{Number(budget.seconds) / 60} {word("minutes")}</span>
              </button>)}
          </div>
          {unavailable ? <p role="alert">{word("modelBlocked")}</p> : models.length > 0 && <>
            <div className="research-choice"><span>{word("collector")}</span>
              <Select size="md" label={word("collector")} options={models} value={worker || leader} onChange={setWorker} /></div>
            <div className="research-choice"><span>{word("reviewer")}</span>
              <Select size="md" label={word("reviewer")} options={models} value={reviewer || leader} onChange={setReviewer} /></div>
            <small>{word("leader")} · {listing.labels?.[leader] || leader}</small>
          </>}
        </>}
        {!launch && <details><summary>{word(run ? "limits" : "advanced")}</summary>
          {Object.entries(limits).map(([k, v]) => <label key={k}>{word(k)}
            <input type="number" min={0} step={k === "usd" ? "any" : 1} value={v ?? ""}
              onChange={(e) => setCustom({ ...limits, [k]: e.target.value === "" ? null : Number(e.target.value) })} />
          </label>)}
        </details>}
        <label><input type="checkbox" checked={consent} onChange={(e) => setConsent(e.target.checked)} />{word("consent")}</label>
        <Button variant="primary" disabled={busy || !question.trim() || !consent || (!paused && active) || (!run && unavailable)}
          onClick={() => void act(!run ? "start" : paused ? (task ? "edit" : "add") : "extend")}>
          {word(!run ? "start" : paused ? (task ? "edit" : "add") : "extend")}
        </Button>
      </>}
    </div>}
  </>;
  if (dialog) return <div className="research research-dialog">{content}</div>;
  return <details className="research" onToggle={(e) => setOpen(e.currentTarget.open)}>
    <summary>{word("title")}{active && " · " + word("running")}</summary>
    {content}
  </details>;
}
