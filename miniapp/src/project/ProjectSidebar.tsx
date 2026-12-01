// The left column in a project's focus mode: only what belongs to the project. The way back to every
// project, the project and how it is set up, its orchestrator, the team with each member's state and
// why a launch waits, the one-off helpers, the project's terminals and its pages. It takes the place of
// the sessions column (App.tsx decides which one is drawn, in one place), and keeps that column's
// frame — the head, the pinned block, the foot and the drag handle — so the shell around it does not
// move when a project is entered. Folded, it is gone like the other columns.

import { useState, type ReactNode, type RefObject } from "react";
import type { Ask, TerminalEnvName } from "../api";
import type { ProjectBoardData } from "../board/board";
import { useStreamUp } from "../events";
import { plural, t } from "../i18n";
import { EnvPill } from "../envpill";
import { Icon, type IconName } from "../icons";
import { SidebarFoot, SidebarHead, SidebarPinned, SidebarPlaces } from "../sidebar";
import { IconButton } from "../ui/primitives";
import { relTime } from "../format";
import { ORCHESTRATION, navigate, projectHome, projectPagePath, projectSessionPath, projectStaffPath } from "../router";
import { go } from "../shell";
import { HarnessBadge, StaffAvatar } from "../team/parts";
import { StaffSheet } from "../team/StaffSheet";
import type { Staff } from "../team/team";
import { invalidate, useOffline, useQuery } from "../store";
import { boardKey, useFocus, useProject, useUsage, staffKey } from "./data";
import { chipText, totalsLine } from "./usage";
import { FocusView, firstWait, splitTeam, staffTone, waitKey } from "./focus";
import { budgetCompact, useGoalBudget } from "./ProjectBudget";
import { operatorAttentionCount, type NextAction } from "./attention-model";
import { RevealButton } from "../reveal";
import { readLayout, writeLayout } from "../layout";

/** Where the Project tools fold remembers being shut. It opens by default: the team and the
 *  project's pages are what the column is for, and a fold the operator had to open on every visit
 *  hid them behind a click. A collapse is kept, because the column is drawn anew per project. */
const TOOLS_KEY = "focus.tools";

export type ProjectSidebarProps = {
  projectId: string;
  view: FocusView;
  /** The terminal the Terminals page shows, from its route. */
  terminal: string | null;
  toast: (text: string) => void;
  /** Room at the top for the entry pinned above every project: the main orchestrator's. */
  pinned?: ReactNode;
};

export function ProjectSidebar(p: ProjectSidebarProps) {
  const { project } = useProject(p.projectId);
  const projectEnv: TerminalEnvName = project?.settings.default_env ?? project?.folders[0]?.env ?? "container";
  const { team, board, terminals, sessions, wakeups: alarms, watches } = useFocus(p.projectId);
  const usage = useUsage(p.projectId);
  const live = useStreamUp();
  const offline = useOffline();
  const asks = useQuery<{ asks: Ask[] }>(`/api/asks?project=${encodeURIComponent(p.projectId)}&routed_to=operator`, { pollMs: live ? 60000 : 10000, staleMs: 2000 });
  const countBoard = useQuery<ProjectBoardData>(boardKey(p.projectId), { pollMs: live ? 60000 : 15000, staleMs: 3000 });
  const next = useQuery<{ actions: NextAction[] }>(`/api/projects/${encodeURIComponent(p.projectId)}/next-actions`, { pollMs: live ? 60000 : 15000, staleMs: 3000 });
  const budgetQuery = useGoalBudget(p.projectId);
  const budget = budgetQuery.data;
  const countKnown = !offline && !!asks.data && !asks.error && !!countBoard.data && !countBoard.error
    && !!next.data && !next.error && !!budget && !budgetQuery.error;
  const decisions = operatorAttentionCount(asks.data?.asks ?? [], countBoard.data?.tasks ?? [], next.data?.actions ?? [], budget);
  const spent = chipText(usage);
  const remaining = budgetCompact(budget);
  const [hiring, setHiring] = useState(false);
  const [toolsOpen, setToolsOpen] = useState(() => readLayout(TOOLS_KEY) !== "closed");
  const orchestrator = project?.settings.orchestrator;
  const orchestratorId = orchestrator?.enabled ? orchestrator.session_id : "";
  const orchestratorRow = orchestratorId ? sessions?.sessions.find((s) => s.id === orchestratorId) : undefined;
  const { team: members, oneOff } = splitTeam(team?.staff ?? []);
  const tasks = new Map((board?.tasks ?? []).map((task) => [task.id, task]));
  const openTasks = (board?.tasks ?? []).filter((task) => task.status !== "done" && task.status !== "dropped").length;
  // The page holds both: the orchestrator's alarms and the project's watches that are switched on.
  const wakeups = (orchestratorId ? alarms.filter((w) => w.enabled).length : 0) + watches.filter((w) => w.enabled).length;
  const here = (page: string) => p.view.kind === "page" && p.view.page === page;
  // A project is entered from orchestration mode's list, and its way back leads there.
  const allProjects = ORCHESTRATION;

  const orchestratorLive = orchestratorRow?.status === "running";
  return (
    <nav className="sidebar project-sidebar" aria-label={t("focus.label", { name: project?.name ?? "" })}>
      <SidebarHead />
      <SidebarPinned />
      {p.pinned && <div className="sidebar-pinned" aria-label={t("focus.pinned")}>{p.pinned}</div>}
      <div className="sidebar-body focus-body">
        <SidebarPlaces />
        <div className="sb-list">
          <a className="sb-row focus-back" href={allProjects} onClick={(e) => go(e, allProjects)}>
            <span className="sb-tile"><Icon name="back" size={16} /></span>
            <span className="sb-t">{t("focus.all")}</span>
          </a>
          {/* The project's name over a line of what it is: folders, team, autonomy, and what it cost
              today. The spend was two chips; as words they take the line's own size and colour. */}
          <div className="focus-project">
            <div className="focus-project-line">
              <span className="focus-project-name truncate">{project?.name ?? "…"}</span>
              {project && <EnvPill env={projectEnv} tiny />}
              {project && <RevealButton target={{ project_id: project.id }} className="focus-project-reveal" />}
            </div>
            {project && (
              <div className="focus-project-meta truncate">
                {[plural("focus.count.folders", project.folders.length), team ? plural("team.count.staff", team.counts.staff) : "", orchestrator?.enabled ? t("focus.autonomy", { level: t(`focus.autonomy.${orchestrator.autonomy}`) }) : ""].filter(Boolean).join(" · ")}
              </div>
            )}
            {(spent || remaining) && <div className="focus-project-spend">
              {spent && <span className="focus-spend" title={usage ? totalsLine(usage) : undefined}>{spent}</span>}
              {remaining && <span className="focus-spend" title={t("budget.summaryHint")}>{remaining}</span>}
            </div>}
          </div>

          <FocusRow
            icon="conductor"
            label={t("focus.nav.orchestrator")}
            href={projectHome(p.projectId)}
            current={p.view.kind === "orchestrator"}
            meta={!orchestrator?.enabled ? t("focus.orchestrator.off") : orchestratorLive ? t("focus.orchestrator.now") : orchestratorRow?.last_message_at ? relTime(orchestratorRow.last_message_at) : ""}
            tone={orchestratorLive ? "running" : ""}
            className={`orchestrator ${orchestratorLive ? "live" : ""} ${!orchestrator?.enabled ? "off" : ""}`}
          />
          <FocusRow icon="alert" label={t("focus.nav.attention")} href={projectPagePath(p.projectId, "attention")} current={here("attention")} meta={countKnown ? String(decisions) : "?"} tone={countKnown && decisions > 0 ? "count" : ""} metaTitle={countKnown ? undefined : t("focus.attention.countUnknown")} />
          <FocusRow icon="journal" label={t("focus.nav.journal")} href={projectPagePath(p.projectId, "journal")} current={here("journal")} />

          <details className="focus-advanced" open={toolsOpen} onToggle={(e) => { const next = e.currentTarget.open; setToolsOpen(next); writeLayout(TOOLS_KEY, next ? "open" : "closed"); }}>
            <summary className="sb-sec"><span className="sb-sec-link">{t("focus.nav.more")}<Icon name="chevron" size={12} /></span></summary>

            <div className="sb-sec focus-sec">
              <a className={`sb-sec-link ${here("team") ? "current" : ""}`} href={projectPagePath(p.projectId, "team")} onClick={(e) => go(e, projectPagePath(p.projectId, "team"))}>
                {t("focus.team")} <span className="n">{members.length}</span>
              </a>
              {team && <IconButton icon="plus" size={28} className="sb-sec-add" label={t("team.hire")} onClick={() => setHiring(true)} />}
            </div>
            {team && members.length === 0 && <div className="focus-none">{t("focus.nobody")}</div>}
            {members.map((m) => <StaffRow key={m.id} projectId={p.projectId} member={m} taskTitle={m.live?.task_id ? tasks.get(m.live.task_id)?.title : undefined} current={isCurrent(p.view, m)} projectEnv={project ? projectEnv : undefined} />)}

            {oneOff.length > 0 && (
              <>
                <div className="sb-sec focus-sec"><span>{t("focus.oneoff")} <span className="n">{oneOff.length}</span></span></div>
                {oneOff.map((m) => <StaffRow key={m.id} projectId={p.projectId} member={m} taskTitle={m.live?.task_id ? tasks.get(m.live.task_id)?.title : undefined} current={isCurrent(p.view, m)} projectEnv={project ? projectEnv : undefined} compact />)}
              </>
            )}

            {terminals && terminals.terminals.length > 0 && (
              <>
                <div className="sb-sec focus-sec">
                  <a className={`sb-sec-link ${here("terminals") ? "current" : ""}`} href={projectPagePath(p.projectId, "terminals")} onClick={(e) => go(e, projectPagePath(p.projectId, "terminals"))}>
                    {t("focus.terminals")} <span className="n">{terminals.terminals.length}</span>
                  </a>
                </div>
                {terminals.terminals.slice(0, 6).map((term) => (
                  <FocusRow
                    key={term.id}
                    icon="terminal"
                    label={term.title || t("term.untitled")}
                    href={projectPagePath(p.projectId, "terminals", { t: term.id })}
                    current={here("terminals") && p.terminal === term.id}
                    meta={term.status === "running" ? "" : term.exit_code !== null ? t("focus.terminal.code", { code: term.exit_code }) : term.exit_signal ?? ""}
                    className={term.status === "running" ? "" : "ended"}
                  />
                ))}
              </>
            )}

            <div className="sb-sec focus-sec"><span>{t("focus.project")}</span></div>
            <FocusRow icon="board" label={t("focus.page.board")} href={projectPagePath(p.projectId, "board")} current={here("board")} meta={board ? String(openTasks) : ""} />
            <FocusRow icon="pen" label={t("focus.page.brief")} href={projectPagePath(p.projectId, "brief")} current={here("brief")} />
            <FocusRow icon="clock" label={t("focus.page.wakeups")} href={projectPagePath(p.projectId, "wakeups")} current={here("wakeups")} meta={wakeups ? String(wakeups) : ""} />
            <FocusRow icon="folder" label={t("focus.page.folders")} href={projectPagePath(p.projectId, "folders")} current={here("folders")} meta={project ? String(project.folders.length) : ""} />
          </details>
        </div>
      </div>
      <SidebarFoot />
      {hiring && team && <StaffSheet team={team} onClose={() => setHiring(false)} onDone={() => invalidate(staffKey(p.projectId).split("?")[0])} toast={p.toast} />}
    </nav>
  );
}

/** A row of the column, the Agents column's 32 px line: a glyph, the name, and at the right edge a
 *  count or a word — in the live colour while the orchestrator works, in the attention colour for
 *  decisions that wait. */
function FocusRow({ icon, label, href, current, meta, metaTitle, tone = "", className = "" }: { icon: IconName; label: string; href: string; current: boolean; meta?: string; metaTitle?: string; tone?: "" | "running" | "count"; className?: string }) {
  return (
    <a className={`sb-row focus-row ${current ? "current" : ""} ${className}`} href={href} onClick={(e) => go(e, href)} aria-current={current ? "page" : undefined}>
      <span className="sb-tile"><Icon name={icon} size={16} /></span>
      <span className="sb-t focus-row-label">{label}</span>
      {meta && <span className={`focus-row-meta ${tone === "running" ? "sb-word running" : tone === "count" ? "needs-badge" : "sb-time num"}`} title={metaTitle} aria-label={metaTitle}>{meta}</span>}
    </a>
  );
}
/** Where a member's row leads: into the session it works in, a command-line member's own view, or
 *  the team page for a Daedalus member with no session. */
function openMember(projectId: string, member: Staff): void {
  const session = member.live?.session_id;
  if (session) navigate(projectSessionPath(projectId, session));
  else if (member.harness !== "daedalus") navigate(projectStaffPath(projectId, member.id));
  else navigate(projectPagePath(projectId, "team"));
}

/** Whether the centre shows this member: its conversation, or its command-line view. */
function isCurrent(view: FocusView, member: Staff): boolean {
  if (view.kind === "staff") return view.id === member.id;
  return view.kind === "session" && !!member.live?.session_id && member.live.session_id === view.id;
}

/** A member of the team: who, what they are on, what runs them, and a dot for how it goes. A launch
 *  waiting in the queue says why it waits — "queued" alone is the question the operator would then
 *  have to go and ask. */
function StaffRow({ projectId, member, taskTitle, current, compact, projectEnv }: { projectId: string; member: Staff; taskTitle?: string; current: boolean; compact?: boolean; projectEnv?: TerminalEnvName }) {
  const tone = staffTone(member);
  const wait = firstWait(member);
  const line = wait ? t("focus.wait.line", { reason: t(waitKey(wait.reason)), n: wait.position }) : taskTitle ?? t(`focus.tone.${tone}`);
  // One line: the face, the name, then what the member is on — a waiting launch's reason in the
  // attention colour — and the dot for how it goes. The role and the whole line are the tooltip.
  // Where the member runs is the project's, said once on the column's head; a member that runs
  // elsewhere says so by a quiet glyph, never the amber pill that stood on every host member's row.
  const env: TerminalEnvName = member.env || projectEnv || "container";
  const envOff = !!projectEnv && env !== projectEnv;
  const title = [member.role ? `${member.name} · ${member.role}` : member.name, wait?.detail || member.live?.waiting_for || line, projectEnv ? t(`side.row.env.${env}`) : ""].filter(Boolean).join("\n");
  return (
    <button className={`sb-row focus-staff ${current ? "current" : ""} ${compact ? "compact" : ""}`} onClick={() => openMember(projectId, member)} aria-current={current ? "page" : undefined} title={title}>
      <StaffAvatar name={member.name} color={member.color} size="small" />
      <span className="focus-staff-name">{member.name}</span>
      {!compact && <span className={`focus-staff-line truncate ${wait ? "waits" : ""}`}>{line}</span>}
      {compact && <span className="grow" />}
      {envOff && <span className="sb-env" role="img" aria-label={t(`side.row.env.${env}`)} title={t(`side.row.env.${env}`)}><Icon name={env === "host" ? "lock" : "terminal"} size={12} /></span>}
      <HarnessBadge harness={member.harness} />
      <span className={`focus-dot tone-${tone}`} aria-label={t(`focus.tone.${tone}`)} role="img" />
    </button>
  );
}
