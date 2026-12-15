import { useEffect, useState } from "react";
import { api, ApiError } from "./api";
import { useEvent } from "./events";
import { Icon } from "./icons";
import { t } from "./i18n";
import { errorText } from "./ui";
import "./research.css";

type Run = {
  id: string; topic: string; status: string; stage: string; reason: string;
  delivered?: boolean; synthesis?: string; limits: { seconds: number }; used: { seconds: number };
  tasks: { question: string; status: string }[];
  source_count: number;
};

const word = (key: string) => t(`research.${key}`);

function clock(seconds: number) {
  const whole = Math.floor(seconds);
  const parts = [Math.floor(whole / 60) % 60, whole % 60];
  if (whole >= 3600) parts.unshift(Math.floor(whole / 3600));
  return parts.map((value) => String(value).padStart(2, "0")).join(":");
}

export function Research({ session, selected, onStatus }: {
  session: string; selected?: string; onStatus: (status: string) => void;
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
        onStatus(latest?.delivered ? "" : latest?.status ?? "");
        if (latest?.status !== "running" && latest?.stage !== "delivering") return;
      } catch (e) {
        if (!current || (e instanceof ApiError && e.status === 403)) return;
        setLoadError(errorText(e));
      }
      timer = window.setTimeout(load, 5000);
    }
    void load();
    return () => { current = false; clearTimeout(timer); };
  }, [path, selected, refresh, onStatus]);

  async function act(action: string) {
    setBusy(true);
    setError("");
    try {
      await api.post(path, { action, id: run?.id });
      setRefresh((n) => n + 1);
    } catch (e) { setError(errorText(e)); }
    finally { setBusy(false); }
  }

  // Once accepted, the normal transcript owns both the question and the leader's answer.
  if (!run || run.delivered) return loadError ? <p role="alert">{loadError}</p> : null;
  const done = run.tasks.filter((item) => item.status === "done").length;
  const current = running && run.tasks.find((item) => item.status === "running");
  const stage = delivering ? "delivering" : running ? run.stage : run.status;
  const action = (id: string, icon: "pause" | "play" | "stop") =>
    <button type="button" className="iconbtn" disabled={busy} title={word(id)} aria-label={word(id)} onClick={() => void act(id)}>
      <Icon name={icon} size={16} />
    </button>;

  return <article className="research-turn">
    <div className="msg-wrap"><div className="msg user"><div className="msg-text">{run.topic}</div></div></div>
    <section className="research" data-status={run.status} aria-label={word("title")}>
      <header>
        <span className="research-symbol"><Icon name={running ? "search" : paused ? "pause" : "book"} size={19} /></span>
        <div>
          <small>{word("title")}</small>
          <strong role="status">{word(stage)}</strong>
        </div>
        {!delivering && <div className="research-actions">
          {running && action("pause", "pause")}
          {(paused || run.status === "partial") && action("resume", "play")}
          {(paused || running) && action("cancel", "stop")}
        </div>}
      </header>
      {current && <div className="research-current">{current.question}</div>}
      {run.reason && !running && !delivering && run.reason !== run.status && run.reason !== "coverage" &&
        <div className="research-current">{word(run.reason)}</div>}
      {(error || loadError) && <p role="alert">{error || loadError}</p>}
      <div className="research-track" role="progressbar" aria-label={word("questions")}
        aria-valuemin={0} aria-valuemax={run.tasks.length || 1} aria-valuenow={run.tasks.length ? done : undefined}>
        <span style={{ width: (run.tasks.length ? 100 * done / run.tasks.length : 0) + "%" }} />
      </div>
      <footer>
        <span><Icon name="checkcircle" size={15} />{word("questions")} <b>{done}/{run.tasks.length || "—"}</b></span>
        <span><Icon name="globe" size={15} />{word("sources")} <b>{run.source_count}</b></span>
        <span><Icon name="clock" size={15} />{clock(run.used.seconds)} / {clock(run.limits.seconds)}</span>
      </footer>
    </section>
    {!running && !delivering && run.synthesis && <div className="research-answer">{run.synthesis}</div>}
  </article>;
}
