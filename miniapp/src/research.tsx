import { ReactNode, useEffect, useState } from "react";
import { api, ApiError } from "./api";
import { useEvent } from "./events";
import { Icon } from "./icons";
import { t } from "./i18n";
import { errorText } from "./ui";
import { tokens, usd } from "./format";
import "./research.css";

export type Run = {
  id: string; started_at: string; topic: string; status: string; stage: string; reason: string;
  delivered?: boolean; synthesis?: string;
  limits: { seconds: number; usd?: number | null; tokens?: number | null };
  used: { seconds: number; total_usd?: number; total_tokens?: number; total_unpriced?: boolean };
  /** 0: counted before researchers, the answer turn and cache reads were included. */
  accounting?: number; finishing?: boolean; unverified_links?: string[]; rejected_follow_ups?: Record<string, number>;
  tasks: { question: string; status: string; returned: boolean }[];
  archive_failed?: boolean; source_count: number; ticking?: boolean; checks?: { done: number; total: number }; writing?: { done: number; total: number };
  experiments?: { done: number; total: number };
  /** Theses by verdict once the claims were grouped before writing: how far independent works agree. */
  theses?: Record<string, number>;
};

const word = (key: string) => t(`research.${key}`);
// A reason the host adds later reads as itself instead of as "[research.x.y]".
const cause = (prefix: string, key: string) => { const text = t(`research.${prefix}.${key}`); return text.startsWith("[") ? key : text; };
// "queued" is the run waiting for a slot; the task state of that name means a report awaits processing.
const stageWord = (stage: string) => word(stage === "queued" ? "waitingSlot" : stage);
/** The word for where a run is, for every place that names it. */
export const researchPhase = (run: Pick<Run, "status" | "stage" | "finishing">) =>
  stageWord(run.stage === "delivering" ? run.stage : run.status !== "running" ? run.status : run.finishing ? "finishing" : run.stage);
const counts = (items: Record<string, number> | undefined, prefix: string) =>
  Object.entries(items ?? {}).filter(([, n]) => n > 0).map(([key, n]) => `${cause(prefix, key)} ${n}`).join(" · ");

function Spent({ run }: { run: Run }) {
  const { total_tokens: count, total_usd: money } = run.used;
  if (count === undefined && money === undefined) return null;
  return <span><Icon name="coin" size={15} />{tokens(count)} · {usd(money)}{run.used.total_unpriced ? "+" : ""}</span>;
}

function SpendBlock({ run, used }: { run: Run; used?: Monitor["used"] }) {
  const limits = [run.limits.usd != null && usd(run.limits.usd), run.limits.tokens != null && tokens(run.limits.tokens)].filter(Boolean);
  const part = (key: string, share?: { tokens: number; usd: number }) => share &&
    <li><span>{word(key)}</span><b>{tokens(share.tokens)} · {usd(share.usd)}</b></li>;
  return <div className="dr-spend">
    <div className="dr-caption">{word("spend")}<b>{tokens(run.used.total_tokens)} · {usd(run.used.total_usd)}{run.used.total_unpriced ? "+" : ""}</b></div>
    {limits.length > 0 && <small>{t("research.spendLimit", { value: limits.join(" / ") })}</small>}
    {used && <ul>{part("spendEngine", used)}{part("spendChildren", used.children)}{part("spendLeader", used.leader)}</ul>}
    {run.used.total_unpriced && <small>{word("spendUnpriced")}</small>}
    {!run.accounting && <small role="note">{word("spendOld")}</small>}
  </div>;
}

/** What the run threw away or refused, so a thin answer can be explained. Kept folded: it is for finding out why, not for reading. */
function Diagnostics({ run, data }: { run: Run; data: Monitor }) {
  const dropped = counts(data.claims_dropped, "claimDrop");
  const turned = counts(run.rejected_follow_ups, "followUp");
  // The reasons belong to a stopped run; a monitor read from before it resumed must not show them.
  const stopped = run.status !== "running";
  const refusals = stopped ? data.rejections ?? [] : [];
  const draft = stopped ? data.unaudited_draft : "";
  if (!dropped && !turned && !draft && !refusals.length) return null;
  return <div className="dr-diagnostics">
    {dropped && <small>{word("claimsDropped")}: {dropped}</small>}
    {turned && <small>{word("followUpsRejected")}: {turned}</small>}
    {refusals.length > 0 && <details><summary>{word("rejections")} · {refusals.length}</summary>
      {refusals.map((item, i) => <div key={i} className="dr-refusal"><b>{cause("rejectedBy", item.by)}</b>
        {item.revision && <p>{item.revision}</p>}
        {item.issues.map((issue, j) => <p key={j}><small>{issue.kind}{issue.detail && " · " + issue.detail}{issue.quote && " · “" + issue.quote + "”"}</small></p>)}
      </div>)}
    </details>}
    {draft && <details><summary>{word("unaudited")}</summary><pre>{draft}</pre></details>}
  </div>;
}

/** Links the answer carries that no verified claim cites: the reader's cue to treat them as leads. */
function Unverified({ links }: { links: string[] }) {
  return <section className="research-unverified" role="note" aria-label={word("unverifiedLinks")}>
    <strong><Icon name="alert" size={15} />{word("unverifiedLinks")} · {links.length}</strong>
    <small>{word("unverifiedHint")}</small>
    <ul>{links.map((url) => <li key={url}>{url}</li>)}</ul>
  </section>;
}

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
  // The host's own rerun of the researchers' experiments, between verification and writing.
  const checking = run.stage === "verifying" ? run.checks && { ...run.checks, name: "checked" }
    : run.stage === "checking" ? run.experiments && { ...run.experiments, name: "experiments" } : undefined;
  const writing = run.stage === "writing" && run.writing;
  const theses = counts(run.theses, "thesis");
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
      <div className="research-checks">{word(checking.name)} <b>{checking.done}/{checking.total}</b></div>
      {track(checking.name, checking.done, checking.total, live)}
    </> : writing && writing.total > 0 ? <>
      <div className="research-checks">{word("sectionsWritten")} <b>{writing.done}/{writing.total}</b></div>
      {track("sectionsWritten", writing.done, writing.total, live)}
    </> : live && run.stage !== "collecting" && track(run.stage, 0, 0, true)}
    {theses && <div className="research-checks">{word("theses")} <b>{theses}</b></div>}
  </div>;
}

// Subscription lifetime follows the session, even while the chat virtualizes the card away.
export function useResearch(session: string, selected?: string) {
  const path = "/api/sessions/" + session + "/research";
  const [snapshot, setSnapshot] = useState<{ session: string; run?: Run }>();
  const [loadError, setLoadError] = useState("");
  const [refresh, setRefresh] = useState(0);

  useEvent(["research.changed"], (event) => {
    if (event.session_id === session) setRefresh((n) => n + 1);
  }, [session]);
  useEffect(() => {
    if (!session) return;
    let current = true;
    let timer: number | undefined;
    async function load() {
      try {
        const data = await api.get<{ runs: Run[] }>(path + "?selected=latest");
        if (!current) return;
        const latest = data.runs?.[0];
        setLoadError("");
        setSnapshot({ session, run: latest });
        if (latest?.status !== "running" && latest?.stage !== "delivering") return;
      } catch (e) {
        if (!current || (e instanceof ApiError && e.status === 403)) return;
        setLoadError(errorText(e));
      }
      timer = window.setTimeout(load, 5000);
    }
    void load();
    return () => { current = false; clearTimeout(timer); };
  }, [session, path, selected, refresh]);
  return { run: snapshot?.session === session ? snapshot.run : undefined, loadError, path,
    reload: () => setRefresh(n => n + 1) };
}

/** `topic` draws the question as the chat draws an operator's message; the card alone would show
 *  pasted markdown as plain text and a long question at full height. */
export function Research({ state, onOpen, topic }: { state: ReturnType<typeof useResearch>; onOpen: () => void; topic?: (text: string) => ReactNode }) {
  const { run, loadError, path, reload } = state;
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const running = run?.status === "running";
  const paused = run?.status === "paused";
  const delivering = run?.stage === "delivering";

  const [extending, setExtending] = useState("");
  const minutes = run ? run.limits.seconds / 60 : 0;
  const increments = [15, 30, 60].filter(extra => extra <= 1440 - minutes);
  // A run waiting for a slot has no engine yet, and the host refuses to extend it. Wrapping it up
  // works: the host marks the waiting run, and the engine honours the mark when it starts.
  const canExtend = running && !delivering && run?.stage !== "queued" && increments.length > 0;
  const choosing = canExtend && extending === run.id;
  async function act(action: string, target_minutes?: number) {
    setBusy(true);
    setError("");
    try {
      await api.post(path, { action, id: run?.id, target_minutes });
      setExtending("");
      reload();
    } catch (e) { setError(errorText(e)); }
    finally { setBusy(false); }
  }

  const failure = run?.archive_failed && <div role="alert">{word("archiveFailed")}{" "}
    {run.status !== "running" && !delivering && <button type="button" className="research-open" disabled={busy} onClick={() => void act("save")}>{word("retrySave")}</button>}
    {error && <p>{error}</p>}
  </div>;
  if (!run) return null;
  const question = <div className="msg-wrap">{topic ? topic(run.topic) : <div className="msg user"><div className="msg-text">{run.topic}</div></div>}</div>;
  const unverified = !!run.unverified_links?.length && <Unverified links={run.unverified_links ?? []} />;
  if (run.delivered) return <>{question}{failure}{unverified}</>;
  const done = run.tasks.filter((item) => item.status === "done").length;
  const current = running && (run.tasks.find(item => item.status === "running" && item.returned)
    ?? run.tasks.find(item => item.status === "running"));
  const finishing = !!run.finishing && running && !delivering;
  const stage = delivering ? "delivering" : !running ? run.status
    : finishing ? "finishing" : current && current.returned ? "processing" : run.stage;
  const action = (id: string, icon: "pause" | "play" | "stop" | "checkcircle") =>
    <button type="button" className="iconbtn" disabled={busy} title={word(id)} aria-label={word(id)} onClick={() => void act(id)}>
      <Icon name={icon} size={16} />
    </button>;

  return <article className="research-turn">
    {question}
    <section className="research" data-status={run.status} aria-label={word("title")}>
      <header>
        <button type="button" className="research-symbol" onClick={onOpen} title={word("details")} aria-label={word("details")}><Icon name={running ? "search" : paused ? "pause" : "book"} size={19} /></button>
        <div>
          <button type="button" className="research-open" onClick={onOpen}>{word("title")} · {word("details")}</button>
          <strong role="status">{stageWord(stage)}</strong>
        </div>
        {!delivering && <div className="research-actions">
          {(running || paused) && !run.finishing && action("finish", "checkcircle")}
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
        <Spent run={run} />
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
  used?: { tokens: number; usd: number; unpriced: boolean; children: SpendPart; leader: SpendPart };
  claims_dropped?: Record<string, number>;
  /** Only sent once the run has stopped, and the draft only when one was refused. */
  unaudited_draft?: string;
  rejections?: { by: "host" | "audit"; revision: string; issues: { kind: string; quote: string; detail: string }[]; length: number }[];
};
type SpendPart = { tokens: number; usd: number; unpriced: number };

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
    // The draft and the refusals belong to a stopped run. When it works again they are out of date,
    // and if the next read fails they would otherwise stay on screen for good.
    if (run.status === "running") setData((old) => old && (old.unaudited_draft || old.rejections?.length)
      ? { ...old, unaudited_draft: "", rejections: [] } : old);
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
  const state = (q: Monitor["tasks"][number]) => {
    const activity = data?.active[q.id];
    if (activity) return [activity.tool || t("subagents.now.thinking"),
      activity.steps ? t("subagents.now.steps", { n: activity.steps }) : ""].filter(Boolean).join(" · ");
    if (q.returned && q.status !== "done" && q.status !== "abandoned") return word(q.status === "running" ? "processing" : "queued");
    return word(q.status === "done" ? "covered" : q.status === "retired" ? "retired" : q.status === "abandoned" ? "abandoned" : q.status === "running" ? "running" : "waiting");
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
    <div className="dr-heading"><b role="status">{researchPhase(run)}</b><Elapsed run={run} /></div>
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
        <SpendBlock run={run} used={data.used} />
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
      {tab === "overview" && <Diagnostics run={run} data={data} />}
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
