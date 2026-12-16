import { useEffect, useState } from "react";
import { api, ApiError } from "./api";
import { useEvent } from "./events";
import { Icon } from "./icons";
import { t } from "./i18n";
import { errorText } from "./ui";
import "./research.css";

export type Run = {
  id: string; topic: string; status: string; stage: string; reason: string;
  delivered?: boolean; synthesis?: string; limits: { seconds: number }; used: { seconds: number };
  tasks: { question: string; status: string; returned: boolean }[];
  archive_failed?: boolean; source_count: number; ticking?: boolean; checks?: { done: number; total: number };
};

const word = (key: string) => t(`research.${key}`);

function clock(seconds: number) {
  const whole = Math.floor(seconds);
  const parts = [Math.floor(whole / 60) % 60, whole % 60];
  if (whole >= 3600) parts.unshift(Math.floor(whole / 3600));
  return parts.map((value) => String(value).padStart(2, "0")).join(":");
}

function Elapsed({ run }: { run: Run }) {
  const [seconds, setSeconds] = useState(run.used.seconds);
  useEffect(() => {
    setSeconds(run.used.seconds);
    if (!run.ticking) return;
    const received = performance.now();
    const timer = window.setInterval(() => {
      // A disconnected tab must not imply the server is still running.
      const delta = (performance.now() - received) / 1000;
      if (delta < 12) setSeconds(run.used.seconds + delta);
    }, 1000);
    return () => window.clearInterval(timer);
  }, [run]);
  return <time>{clock(seconds)}</time>;
}

function Progress({ run, done }: { run: Run; done: number }) {
  const live = run.status === "running" || run.stage === "delivering";
  const collecting = run.stage === "collecting";
  const returned = run.tasks.filter(q => q.returned || q.status === "done").length;
  const active = run.tasks.filter(q => q.status === "running");
  const processing = active.filter(q => q.returned).length;
  const checking = run.stage === "verifying" && run.checks;
  const track = (name: string, value: number, total: number, active: boolean) =>
    <div className="research-track" data-active={active} role="progressbar" aria-label={word(name)}
      aria-valuemin={0} aria-valuemax={total || 1} aria-valuenow={total ? value : undefined}>
      <span style={{ width: (total ? 100 * value / total : 0) + "%" }} />
    </div>;
  const row = (name: string, count: number, working: number) =>
    <div className="research-step">
      <div className="research-checks">
        <Icon name={name === "researched" ? "search" : "checkcircle"} size={15} />
        {word(name)}
        {live && working > 0 && <span>{word("activeCount")} {working}</span>}
        <b>{count}/{run.tasks.length}</b>
      </div>
      {track(name, count, run.tasks.length, live && working > 0)}
    </div>;
  return <div className="research-progress">
    {collecting && run.tasks.length > 0 ? <>
      {row("researched", returned, active.length - processing)}
      {row("processed", done, processing)}
    </> : run.tasks.length > 0 && track("questions", done, run.tasks.length, false)}
    {checking && checking.total > 0 ? <>
      <div className="research-checks">{word("checked")} <b>{checking.done}/{checking.total}</b></div>
      {track("checked", checking.done, checking.total, live)}
    </> : live && run.stage !== "collecting" && track(run.stage, 0, 0, true)}
  </div>;
}

export function Research({ session, selected, onRun, onOpen }: {
  session: string; selected?: string; onRun: (run?: Run) => void; onOpen: () => void;
}) {
  const path = "/api/sessions/" + session + "/research";
  const [run, setRun] = useState<Run>();
  const [loadError, setLoadError] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const running = run?.status === "running";
  const paused = run?.status === "paused";
  const delivering = run?.stage === "delivering";

  useEvent(["research.changed"], (event) => {
    if (event.session_id === session) setRefresh((n) => n + 1);
  }, [session]);
  useEffect(() => {
    let current = true;
    let timer: number | undefined;
    async function load() {
      try {
        const data = await api.get<{ runs: Run[] }>(path + "?selected=latest");
        if (!current) return;
        const latest = data.runs?.[0];
        setLoadError("");
        setRun(latest);
        onRun(latest);
        if (latest?.status !== "running" && latest?.stage !== "delivering") return;
      } catch (e) {
        if (!current || (e instanceof ApiError && e.status === 403)) return;
        setLoadError(errorText(e));
      }
      timer = window.setTimeout(load, 5000);
    }
    void load();
    return () => { current = false; clearTimeout(timer); };
  }, [path, selected, refresh, onRun]);

  const [extending, setExtending] = useState("");
  const minutes = run ? run.limits.seconds / 60 : 0;
  const increments = [15, 30, 60].filter(extra => extra <= 1440 - minutes);
  const canExtend = running && !delivering && increments.length > 0;
  const choosing = canExtend && extending === run.id;
  async function act(action: string, target_minutes?: number) {
    setBusy(true);
    setError("");
    try {
      await api.post(path, { action, id: run?.id, target_minutes });
      setExtending("");
      setRefresh((n) => n + 1);
    } catch (e) { setError(errorText(e)); }
    finally { setBusy(false); }
  }

  // Once accepted, the normal transcript owns both the question and the leader's answer.
  const failure = run?.archive_failed && <div role="alert">{word("archiveFailed")}{" "}
    {run.status !== "running" && !delivering && <button type="button" className="research-open" disabled={busy} onClick={() => void act("save")}>{word("retrySave")}</button>}
    {error && <p>{error}</p>}
  </div>;
  if (!run || run.delivered) return loadError ? <p role="alert">{loadError}</p> : failure || null;
  const done = run.tasks.filter((item) => item.status === "done").length;
  const current = running && (run.tasks.find(item => item.status === "running" && item.returned)
    ?? run.tasks.find(item => item.status === "running"));
  const stage = delivering ? "delivering" : !running ? run.status
    : current && current.returned ? "processing" : run.stage;
  const action = (id: string, icon: "pause" | "play" | "stop") =>
    <button type="button" className="iconbtn" disabled={busy} title={word(id)} aria-label={word(id)} onClick={() => void act(id)}>
      <Icon name={icon} size={16} />
    </button>;

  return <article className="research-turn">
    <div className="msg-wrap"><div className="msg user"><div className="msg-text">{run.topic}</div></div></div>
    <section className="research" data-status={run.status} aria-label={word("title")}>
      <header>
        <button type="button" className="research-symbol" onClick={onOpen} title={word("details")} aria-label={word("details")}><Icon name={running ? "search" : paused ? "pause" : "book"} size={19} /></button>
        <div>
          <button type="button" className="research-open" onClick={onOpen}>{word("title")} · {word("details")}</button>
          <strong role="status">{word(stage)}</strong>
        </div>
        {!delivering && <div className="research-actions">
          {running && action("pause", "pause")}
          {(paused || run.status === "partial") && action("resume", "play")}
          {(paused || running) && action("cancel", "stop")}
        </div>}
      </header>
      {failure}
      {current && <div className="research-current">{current.question}</div>}
      {run.reason && !running && !delivering && run.reason !== run.status && run.reason !== "coverage" &&
        <div className="research-current">{word(run.reason)}</div>}
      {(error || loadError) && <p role="alert">{error || loadError}</p>}
      <Progress run={run} done={done} />
      <footer>
        {run.stage !== "collecting" && <span><Icon name="checkcircle" size={15} />{word("questions")} <b>{done}/{run.tasks.length || "—"}</b></span>}
        <span><Icon name="globe" size={15} />{word("sources")} <b>{run.source_count}</b></span>
        <span><Icon name="clock" size={15} /><Elapsed run={run} /> · ≈ {minutes} {word("minutes")}
          {canExtend && <button type="button" className="iconbtn small" disabled={busy} aria-expanded={choosing}
            title={word("extend")} aria-label={word("extend")} onClick={() => setExtending(choosing ? "" : run.id)}>
            <Icon name={choosing ? "close" : "plus"} size={16} />
          </button>}
        </span>
      </footer>
      {choosing && <div className="research-extend" role="group" aria-label={word("extend")}>
        <span>{word("targetHint")}</span>
        {increments.map(extra =>
          <button key={extra} disabled={busy} onClick={() => void act("extend", minutes + extra)}>
            +{extra} {word("minutes")}
          </button>)}
      </div>}
    </section>
    {!running && !delivering && run.synthesis && <div className="research-answer">{run.synthesis}</div>}
  </article>;
}

type Monitor = {
  model: string;
  active: Record<string, { tool?: string; steps: number }>;
  events: [number, string, string][];
  tasks: { id: string; question: string; child: string; returned: boolean; read: string[]; status: string }[];
  sources: { id: string; title: string; url: string; discovered?: boolean; supported: boolean }[];
};

const sections = ["overview", "questions", "sources", "feed"] as const;
type Section = typeof sections[number];

export function ResearchPanel({ session, run, open, files }: { session: string; run: Run; files: () => void; open: (child: string) => void }) {
  const [data, setData] = useState<Monitor>();
  const [error, setError] = useState("");
  const [tab, setTab] = useState<Section>("overview");
  const [expanded, setExpanded] = useState("");
  const [filter, setFilter] = useState("all");
  useEffect(() => {
    let current = true;
    api.get<Monitor>("/api/sessions/" + session + "/research?selected=monitor:" + run.id).then((next) => {
      if (current) { setData(next); setError(""); }
    }).catch((e) => { if (current) setError(errorText(e)); });
    return () => { current = false; };
  }, [session, run]);
  useEffect(() => {
    if (expanded) document.getElementById("dr-" + expanded)?.scrollIntoView({ block: "nearest" });
  }, [expanded, tab]);
  const go = (next: Section, id = "") => {
    setTab(next);
    setFilter("all");
    setExpanded(next === tab && expanded === id ? "" : id);
  };
  const done = run.tasks.filter((q) => q.status === "done").length;
  const tasks = data?.tasks ?? [];
  const sources = data?.sources ?? [];
  const events = (data?.events ?? []).slice().reverse();
  const workers = tasks.filter((q) => q.child).sort((a, b) => Number(!!data?.active[b.id]) - Number(!!data?.active[a.id]));
  const phase = run.stage === "delivering" || run.status === "running" ? run.stage : run.status;
  const state = (q: Monitor["tasks"][number]) => {
    const activity = data?.active[q.id];
    if (activity) return [activity.tool || t("subagents.now.thinking"),
      activity.steps ? t("subagents.now.steps", { n: activity.steps }) : ""].filter(Boolean).join(" · ");
    if (q.returned && q.status !== "done") return word(q.status === "running" ? "processing" : "queued");
    return word(q.status === "done" ? "covered" : q.status === "retired" ? "retired" : q.status === "running" ? "running" : "waiting");
  };
  const log = (tab === "overview" ? events.slice(0, 4) : events).map(([time, action, id], i) => {
    const source = sources.find((s) => s.id === id);
    const target = source?.title || source?.url || tasks.find((q) => q.id === id)?.question;
    return <button className="dr-event" key={events.length - i} disabled={!target}
      onClick={() => go(source ? "sources" : "questions", id)}>
      <time>{clock(time)}</time><Icon name={source ? "globe" : "activity"} size={15} />
      <span>{word(action)}{(action === "checked" || action === "extended") && " · " + id}{target && <small>{target}</small>}</span>
    </button>;
  });
  const visible = sources.filter((s) => filter === "all" || (filter === "cited") === s.supported).reverse();
  return <div className="dr-panel">
    <div className="dr-heading"><b role="status">{word(phase)}</b><Elapsed run={run} /></div>
    <Progress run={run} done={done} />
    <div className="dr-counts">
      <button onClick={() => go("questions")}><Icon name="checkcircle" size={15} />{word("questions")} <b>{done}/{run.tasks.length}</b></button>
      <button onClick={() => go("sources")}><Icon name="globe" size={15} />{word("sources")} <b>{run.source_count}</b></button>
    </div>
    <div className="dr-nav">{sections.map((key) => <button key={key} aria-pressed={tab === key} onClick={() => go(key)}>
      {key === "overview" ? t("panel.tab.overview") : word(key)}
    </button>)}</div>
    {error && <p role="alert">{error}</p>}
    {data && <div className="dr-scroll" key={tab}>
      {tab === "overview" && <>
        {!run.archive_failed && <button className="dr-link" onClick={files}><Icon name="folder" size={15} />{t("panel.tab.files")} · research/{run.id.slice(0, 8)}…</button>}
        {workers.length > 0 && <><div className="dr-caption">{t("panel.tab.subagents")} · {workers.length}</div>
          {workers.slice(0, Math.max(3, Object.keys(data.active).length)).map((q) =>
            <button className="dr-row" key={q.id} onClick={() => open(q.child)} title={word("session")}>
              <Icon name={data.active[q.id] ? "activity" : "spawn"} size={18} />
              <span><span className="dr-title">{q.question}</span><small>{q.id} · {word("sources")} {q.read.length} · {state(q)} · {data.model}</small></span>
              <Icon name="external" size={14} />
            </button>)}
          {workers.length > Math.max(3, Object.keys(data.active).length) && <button className="dr-link" onClick={() => go("questions")}>{word("questions")} · {tasks.length}</button>}
        </>}
        <div className="dr-caption">{word("recent")}<button className="dr-link" onClick={() => go("feed")}>{word("feed")} →</button></div>
      </>}
      {(tab === "overview" || tab === "feed") && (log.length ? log : <p>{word("noEvents")}</p>)}
      {tab === "questions" && tasks.map((q) => <div key={q.id} id={"dr-" + q.id}>
        <button className="dr-row" aria-expanded={expanded === q.id} onClick={() => go(tab, q.id)}>
          <Icon name={q.status === "done" ? "checkcircle" : q.status === "running" ? "activity" : "clock"} size={16} />
          <span>{q.question}<small>{state(q)} · {word("sources")} {q.read.length}</small></span><Icon name="chevron" size={14} />
        </button>
        {expanded === q.id && <div className="dr-inset">
          {q.child && <button className="dr-link" onClick={() => open(q.child)}><Icon name="spawn" size={15} />{word("session")}</button>}
          {sources.filter((s) => q.read.includes(s.id)).map((s) => <button className="dr-link" key={s.id} onClick={() => go("sources", s.id)}>{s.title || s.url}</button>)}
        </div>}
      </div>)}
      {tab === "sources" && <>
        <div className="dr-filters">{["all", "cited", "other"].map((key) => <button key={key} aria-pressed={filter === key} onClick={() => { setFilter(key); setExpanded(""); }}>{word(key)}</button>)}</div>
        {!visible.length && <p>{word("noSources")}</p>}
        {visible.map((s) => <div key={s.id} id={"dr-" + s.id}>
          <button className="dr-row" aria-expanded={expanded === s.id} onClick={() => setExpanded(expanded === s.id ? "" : s.id)}>
            <Icon name={s.supported ? "checkcircle" : "globe"} size={16} />
            <span>{s.discovered ? word("discovered") : s.title || s.id}<small>{s.url}</small></span><Icon name="chevron" size={14} />
          </button>
          {expanded === s.id && <div className="dr-inset">
            {/^https?:\/\//i.test(s.url) && <a className="dr-link" target="_blank" rel="noopener noreferrer" href={s.url}><Icon name="external" size={14} />{s.url}</a>}
            {tasks.filter((q) => q.read.includes(s.id)).map((q) => <button className="dr-link" key={q.id} onClick={() => go("questions", q.id)}>{q.question}</button>)}
          </div>}
        </div>)}
      </>}
    </div>}
  </div>;
}
