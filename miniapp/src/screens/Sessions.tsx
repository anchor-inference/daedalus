// The list in Agents mode's sidebar, under the frame's pinned block (sidebar.tsx): the projects and the
// chats apart, newest first. Which project is a project and which is a chat's own scratch folder is
// decided once, in grouping.ts (`isProject`), by the same rule the phone's Chats page splits by.
//
// Every row is one line of 32 px in three parts, and the title has the whole middle of it:
// - a 16 px slot at the left, the same on every chat row so every title starts at one x. It holds the
//   chat's one most telling property as a quiet glyph — its kind (computer, browser, remote), the
//   program it was imported from, a loop, a fork, private, the machine it runs on where that breaks
//   its group's rule, its subagents' number — or, inside a project, a quiet dot. Over the glyph sits
//   the chat's live state as a dot: needs you, working, failed, or a result not seen yet. A leader's
//   slot is the button that folds its subagents out, which hang under it on a tree line.
// - the title, cut with an ellipsis and whole in the tooltip;
// - one thing at the right edge: its state in a word while it asks for the reader or works ("needs
//   you" in the attention colour, "working" in the live one), else how many of its subagents work,
//   else when it last moved. Hovering or focusing the row puts its actions there instead.
// Everything the row does not draw — the kind in words, the machine, the loop's cadence, the fork's
// origin, the terminals, the model — is in its tooltip and its accessible name. The marks once stood
// in a row of pills between the title and the time, and an installation whose chats all run on the
// host drew the same amber "Host" on every row: a 276 px column left a title two words.
//
// Where chats run is said once, where it is the rule: a project whose chats run on the host says so
// by a lock on its own line, as does the Chats label for the chats outside projects, and only a chat
// that runs elsewhere than the rest of its group carries a mark. On a native installation everything
// runs on the host and nothing is said.
//
// A project is a folder with its count, or its state in a word while one of its chats asks or works.
// Projects start collapsed, the one holding the open chat opens itself, and a collapsed project still
// lists the chats that wait for the reader, because a closed folder must never hide a question.
//
// What the operator pins sits in a block of its own above both sections, newest pin first, and is not
// drawn again below it: a pinned project keeps its fold and its live chats, a pinned chat its row.
//
// The filters are one menu on the "Chats" label: which kind of chat, which state, the loops and the
// archive. They stood above the list as five rows of tabs and chips, which pushed the first project a
// quarter of the way down the window.
//
// The keyboard: `/` opens the search from anywhere outside a text field, the arrows walk the rows
// (left and right fold and unfold a project), Enter opens, Ctrl+Enter opens beside, F2 renames, E
// archives, P pins or unpins, and Delete deletes after the same confirmation the menu asks for.

import { CompanionFace } from "../companionavatar";
import { useContextActions } from "../ui/context-menu";
import { type CSSProperties, Fragment, type ReactNode, memo, useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { api, Project, type ProjectRef, SessionList, SessionSummary, type SidebarGroup } from "../api";
import { projectPath } from "../folders";
import { Skeleton, fmtInterval, statusWord } from "../ui/components";
import { type MenuItem, OverflowMenu, Sheet, confirmDialog, toast } from "../ui/dialogs";
import { Menu, isAction } from "../ui/primitives";
import { relTime, relTimeLong, untilShort } from "../format";
import { type Folder, type Row as RowModel, type SidebarDay, agentName, arrange, folderOpen, kindOf, liveRow, rememberFolder } from "../grouping";
import { Icon, type IconName } from "../icons";
import { MoveSessionSheet, ProjectSettingsSheet, useEnvironments } from "../projects";
import { MakeProjectSheet, asChatCommand, dropChat, endChatDrag, makeProjectCommand, startChatDrag, takesDrop } from "../chatproject";
import { closePane, startPaneDrag } from "../splitstore";
import { openNewProject } from "../project/NewProject";
import { openImport } from "../imports/ImportExplorer";
import { PlateMark, importedHarness } from "../imports/ImportedChat";
import { harnessMeta } from "../imports/model";
import { navigate, newAgentPath, pathFor, sessionPath, useRoute } from "../router";
import { besideSession } from "../shell";
import { subagentPath } from "../subagents";
import { agentsListing } from "../mode";
import { invalidate, useQuery } from "../store";
import { useStreamUp } from "../events";
import { WindowedRows } from "../virtual";
import { errorText } from "../ui";
import { latinKey } from "../navigation";
import { insideTerminal } from "../terminal/keys";
import { plural, t } from "../i18n";
import { useReveal } from "../reveal";
import { pinCommand, setPinned } from "../pins";
import { PrivateMark, isPrivate } from "../privatechat";
import { type ChatKind, KIND_TABS, byTab, kindIcon, kindPlate, tabCounts, useKindTab } from "../chatkind";
import { remoteRowWords } from "../remote";
import { type GroupDrag, type GroupView, type PinnedEntry, movedPin, pinKeys, reorderPins, usePinMoves, createGroup, draggedNow, dropSide, endGroupDrag, groupColor, groupOf, patchGroup, placeInGroup, reorderGroups, reordered, setGroupFocus, sidebarModel, startGroupDrag, useGroupDrag, useGroupFocus } from "../groups";
import { GroupBadge, GroupNameSheet, focusGroup, onNewGroup, useGroupCommands, useMoveToGroup } from "../groupui";

type SearchList = SessionList & { semantic: boolean; reason: string; partial: boolean; indexing: boolean };
type View = "all" | "attention" | "working" | "loops" | "archive";

/** How many chats an open project lists before "N more": enough for the work in hand, few enough
 *  that the "Chats" section below stays on screen with six projects open above it. */
const KIDS_SHOWN = 6;

/** Whether a key press belongs to a text field, where letters and Delete are the field's own. */
function typing(target: EventTarget | null): boolean {
  const el = target as HTMLElement | null;
  return !!el && (el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.tagName === "SELECT" || el.isContentEditable);
}

export function SessionsScreen({ onOpen, toast, current, project = "", projects = [], onProjects, onClearProject, searchOpen = false, onSearchOpen }: { onOpen: (id: string) => void; toast: (t: string) => void; current?: string; project?: string; projects?: Project[]; onProjects?: () => void; onClearProject?: () => void; searchOpen?: boolean; onSearchOpen?: (open: boolean) => void }) {
  const [view, setView] = useState<View>("all");
  // Which kind of chat the column shows (chatkind.tsx): remembered in this browser, and the mode New
  // chat starts in. A search looks through every kind, the way it looks past the status chips.
  const [tab, setTab] = useKindTab();
  // Loops is a cut of the whole list the server has no view for; the chip filters it here.
  const serverView = view === "loops" ? "all" : view;
  const listUrl = `/api/sessions?view=${serverView}`;
  // A run starting, finishing or asking arrives as an event while the stream is up, and the list is
  // read again then; the poll every minute is only the net under it.
  const live = useStreamUp();
  const { data, error, loading } = useQuery<SessionList>(listUrl, { pollMs: live ? 60000 : 5000, staleMs: 3000 });
  // The chips count over the whole list whichever chip is on, so a number never changes under the
  // pointer that is about to press it. The same address as the list under "All", so one request.
  const everything = useQuery<SessionList>("/api/sessions?view=all", { pollMs: live ? 60000 : 5000, staleMs: 3000 });
  const [extra, setExtra] = useState<SessionSummary[]>([]);
  const [next, setNext] = useState<string | null>(null);
  const [paging, setPaging] = useState(false);
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<SearchList | null>(null);
  const [pending, setPending] = useState(false);
  const [searchError, setSearchError] = useState("");
  const searchRef = useRef<HTMLInputElement>(null);
  const searching = !!query.trim();
  // The pages fetched past the first are kept while the first page's end stays where it was. Reset on
  // every poll, as they were, the rows scrolled into would vanish each minute under the reader.
  const firstCursor = data?.next_cursor ?? null;
  useEffect(() => {
    setExtra([]);
    setNext(firstCursor);
  }, [firstCursor, view]);
  useEffect(() => {
    setResults(null);
    setSearchError("");
    setPending(searching);
    if (!searching) return;
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      void fetch(`/api/sessions/search?q=${encodeURIComponent(query.trim())}&project=${encodeURIComponent(project)}`, { headers: api.authHeaders(), signal: controller.signal })
        .then(async (response) => {
          if (!response.ok) throw new Error(t("search.failed"));
          const answer: SearchList = await response.json();
          if (!controller.signal.aborted) setResults(answer);
        })
        .catch(() => { if (!controller.signal.aborted) setSearchError(t("search.failed")); })
        .finally(() => { if (!controller.signal.aborted) setPending(false); });
    }, 250);
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, [query, project, searching]);
  // `/` opens the search from anywhere a key is not already somebody's: Ctrl+K is the palette's,
  // and a focused terminal or text field keeps every letter. Heard on the window, after the
  // document: a screen with a search of its own (the calendar's `/`) takes the key there first and
  // marks it handled, and the column, mounted before that screen, used to steal it.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "/" || e.ctrlKey || e.metaKey || e.altKey || e.defaultPrevented) return;
      if (typing(e.target) || insideTerminal(e.target)) return;
      if (document.querySelector("[role=dialog], [role=menu]")) return;
      e.preventDefault();
      onSearchOpen?.(true);
      searchRef.current?.focus();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onSearchOpen]);
  // Opened from the head's button, the field takes the focus; closed, what it held is dropped, or the
  // list would stay narrowed to a search nobody can see.
  useEffect(() => {
    if (searchOpen) searchRef.current?.focus();
    else setQuery("");
  }, [searchOpen]);
  const lens = projects.find((p) => p.id === project);

  // The Agents list never shows what belongs to orchestration mode, found by a search or not.
  // A row a later page brought that has since moved up into the first page is drawn once.
  const raw = searching ? results : data ? { ...data, sessions: [...data.sessions, ...extra.filter((row) => !data.sessions.some((first) => first.id === row.id))], next_cursor: next } : data;
  const listing = useMemo(() => (raw ? agentsListing(raw) : raw), [raw]);
  const kindShown = searching ? "all" : tab;
  const sessions = useMemo(() => byTab(listing?.sessions ?? [], kindShown), [listing, kindShown]);
  const arranged = useMemo(
    () => arrange(sessions, listing?.projects ?? [], { project, results: searching, filter: view === "loops" ? "loops" : "all" }),
    [sessions, listing, project, searching, view],
  );
  // A kind tab is a filter like a status chip: a project is listed while it holds such a chat.
  const filtered = searching || view !== "all" || kindShown !== "all";
  // A chat's own project by its id, for "Make a project" on the chat's row: the day groups draw rows,
  // and a row has no other way to the project it would become.
  const chatProjects = useMemo(() => new Map(arranged.folders.filter((f) => f.chat).map((f) => [f.key, f.project])), [arranged]);
  // The groups apply to the everyday list. A search looks past them, as it looks past the chips, and
  // the archive is a list of what was put away, where nothing is lifted out of its order. A project lens
  // and a group's focus narrow the column in two different ways, so the lens wins while it is on.
  const allGroups = data?.groups ?? NO_GROUPS;
  const grouping = !searching && view !== "archive";
  const focusId = useGroupFocus();
  const focus = grouping && !lens ? focusId : "";
  const model = useMemo(
    () => sidebarModel(arranged.folders, grouping ? allGroups : NO_GROUPS, { filtered, pins: view !== "archive", focus }),
    [arranged, allGroups, grouping, filtered, view, focus],
  );
  const focused = model.focused;
  // A group ungrouped on another device lifts the focus on this one, or the column would list nothing
  // under a card naming a group that is gone; so does a project lens chosen meanwhile.
  useEffect(() => {
    if (focusId && data && Array.isArray(data.groups) && !data.groups.some((g) => g.id === focusId)) setGroupFocus("");
  }, [focusId, data]);
  useEffect(() => {
    if (focusId && project) setGroupFocus("");
  }, [focusId, project]);
  const groupOrder = useMemo(() => allGroups.map((g) => g.id), [allGroups]);
  // The whole block's order, read from the unfiltered listing: a drag or a key moves an item among every
  // pin, not only those a filter left on screen.
  const pinOrder = useMemo(() => pinKeys(everything.data ? agentsListing(everything.data) : null), [everything.data]);
  const focusOn = useCallback((id: string) => focusGroup(id, project ? onClearProject : undefined), [project, onClearProject]);
  // Everything outside the focused group sits folded at the bottom: the operator asked to see one
  // group, not to lose sight of the rest, and decided it starts folded.
  const [outsideOpen, setOutsideOpen] = useState(false);
  useEffect(() => setOutsideOpen(false), [focus]);
  // "New group" asked for from outside the list (New chat's menu) opens the same sheet as the label's.
  const [naming, setNaming] = useState(false);
  useEffect(() => onNewGroup(() => setNaming(true)), []);
  const drag = useGroupDrag();
  // Where the chats outside projects run, said once on the Chats label; only on an installation in a
  // container, where a chat may run on either side.
  const docker = !!useEnvironments().data?.docker;
  const looseRule = useMemo(
    () => (docker ? envRule([...model.pinned.flatMap((e) => (e.folder?.chat ? e.folder.rows : [])), ...model.days.flatMap((d) => d.rows)]) : undefined),
    [docker, model],
  );
  const counts = useMemo(() => {
    const top = (everything.data ? agentsListing(everything.data).sessions : []).filter((s) => !s.metadata?.subagent_of && (!project || s.project_id === project));
    return {
      all: top.length,
      attention: top.filter((s) => s.needs_attention || s.status === "waiting").length,
      working: top.filter((s) => kindOf(s, false) === "working").length,
      kinds: tabCounts(top),
    };
  }, [everything.data, project]);

  const list = useRef<HTMLDivElement>(null);
  // The rows sliding in when the tab changes say the list was replaced, not scrolled; skipped for a
  // reader who asked for less motion, and where the browser has no animations (the tests' DOM).
  const firstTab = useRef(true);
  useEffect(() => {
    if (firstTab.current) { firstTab.current = false; return; }
    const el = list.current;
    if (!el || typeof el.animate !== "function" || window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) return;
    el.animate([{ opacity: 0.25, transform: "translateY(6px)" }, { opacity: 1, transform: "none" }], { duration: 200, easing: "cubic-bezier(.2,.7,.2,1)" });
  }, [tab]);
  // Past the first page the list goes on by itself: the "More" button loads the next page as soon as
  // it scrolls into sight, and stays a button for a keyboard and for a failed page.
  const more = useRef<HTMLButtonElement>(null);
  const fetchingMore = useRef(false);
  const loadMore = useCallback(async () => {
    if (!next || fetchingMore.current) return;
    fetchingMore.current = true;
    setPaging(true);
    try {
      const page = await api.get<SessionList>(`/api/sessions?view=${serverView}&cursor=${encodeURIComponent(next)}`);
      setExtra((held) => [...held, ...page.sessions.filter((row) => !held.some((old) => old.id === row.id))]);
      setNext(page.next_cursor ?? null);
    } catch (e) {
      // The button stays for a retry; the watcher does not fire again until it leaves sight and returns.
      toast(errorText(e));
    } finally {
      fetchingMore.current = false;
      setPaging(false);
    }
  }, [next, serverView, toast]);
  useEffect(() => {
    const button = more.current;
    if (!button || searching || typeof IntersectionObserver === "undefined") return;
    const watcher = new IntersectionObserver((entries) => { if (entries.some((entry) => entry.isIntersecting)) void loadMore(); });
    watcher.observe(button);
    return () => watcher.disconnect();
  }, [loadMore, searching, next]);
  const onListKey = useCallback((e: React.KeyboardEvent) => {
    if (e.key !== "ArrowDown" && e.key !== "ArrowUp" && e.key !== "Home" && e.key !== "End") return;
    if (typing(e.target) || e.ctrlKey || e.metaKey || e.altKey) return;
    const rows = Array.from(list.current?.querySelectorAll<HTMLElement>("[data-nav]") ?? []);
    if (!rows.length) return;
    const at = rows.findIndex((row) => row === e.target);
    const to = e.key === "Home" ? 0 : e.key === "End" ? rows.length - 1 : at < 0 ? 0 : Math.max(0, Math.min(rows.length - 1, at + (e.key === "ArrowDown" ? 1 : -1)));
    e.preventDefault();
    rows[to].focus();
  }, []);

  // Escape anywhere in the column lifts a lens, the same key that clears the search. A field keeps
  // its own Escape, and an open menu or dialog closes first: those are drawn in a portal, whose keys
  // still bubble through React to here.
  const onColumnKey = (e: React.KeyboardEvent) => {
    if (e.key !== "Escape" || !((lens && onClearProject) || focused) || e.defaultPrevented || typing(e.target)) return;
    if (document.querySelector("[role=dialog], [role=menu]")) return;
    e.preventDefault();
    if (focused) setGroupFocus("");
    else onClearProject?.();
  };

  // The "Chats" label is the filters' menu: which kind of chat, which state, the loops, the archive.
  // Choices that set how the list reads keep the menu open, as a checkbox does.
  const kindItems: MenuItem[] = KIND_TABS.map((k) => ({
    label: t(k === "all" ? "side.show.all" : `kind.tab.${k}`), checked: tab === k, aside: everything.data ? <span className="num">{counts.kinds[k] ?? 0}</span> : undefined,
    onSelect: () => setTab(k),
  }));
  const chatsMenu: MenuItem[] = [
    { group: t("side.show") },
    ...kindItems,
    { group: t("side.state") },
    { label: t("agents.filter.all"), checked: view === "all", aside: everything.data ? <span className="num">{counts.all}</span> : undefined, onSelect: () => setView("all") },
    { label: t("side.filter.attention"), checked: view === "attention", aside: everything.data ? <span className="num">{counts.attention}</span> : undefined, onSelect: () => setView(view === "attention" ? "all" : "attention") },
    { label: t("side.filter.working"), checked: view === "working", aside: everything.data ? <span className="num">{counts.working}</span> : undefined, onSelect: () => setView(view === "working" ? "all" : "working") },
    "-",
    { label: t("ph.filter.loops"), icon: "loop", checked: view === "loops", onSelect: () => setView(view === "loops" ? "all" : "loops") },
    { label: t("agents.filter.archive"), icon: "archive", checked: view === "archive", onSelect: () => setView(view === "archive" ? "all" : "archive") },
  ];
  // What the label says while a filter is on, so a short list is never read as "my chats are gone".
  const viewWord = view === "attention" ? t("side.filter.attention") : view === "working" ? t("side.filter.working") : view === "loops" ? t("ph.filter.loops") : view === "archive" ? t("agents.filter.archive") : "";
  const filterWords = [tab !== "all" ? t(`kind.tab.${tab}`) : "", viewWord].filter(Boolean).join(" · ");
  const projectCount = model.projects.length;
  const pinnedCount = model.pinned.length;
  // What a section's label takes while something is dragged: a grouped project or chat dropped on
  // "Projects" or "Chats" leaves its group, a group dropped on "Pinned" is pinned and one dropped back
  // on "Groups" unpinned.
  const takeOut = (d: GroupDrag) => d.kind === "item" && !!groupOf(allGroups, d.projectId);
  const out = (d: GroupDrag) => { if (d.kind === "item") void placeInGroup(d.projectId, "", { groups: allGroups }); };
  const takePin = (d: GroupDrag) => d.kind === "group" && !d.pinned;
  const takeUnpin = (d: GroupDrag) => d.kind === "group" && d.pinned;
  const pinTo = (pinned: boolean) => (d: GroupDrag) => { if (d.kind === "group") void patchGroup(d.id, { pinned }); };
  const groupProps = { onOpen, current, filtered, toast, docker, groups: allGroups, order: groupOrder, onFocus: focusOn, chatProjects, rule: looseRule?.env };
  // No label on an installation without groups: the column of one that never made a group reads as it
  // did, and the first group is made from a row's "Move to group" or from New chat's menu. It also
  // stands while a pinned group is dragged, as the place that unpins it.
  // "3 projects, 1 chat", with a part that is none left out: "0 chats" read as something hidden that is not.
  const hiddenWords = { what: [model.hidden.projects ? plural("group.count.projects", model.hidden.projects) : "", model.hidden.chats ? plural("group.count.chats", model.hidden.chats) : ""].filter(Boolean).join(", ") || plural("group.count.projects", 0) };
  const showGroups = grouping &&(model.groups.length > 0 || (!!drag && takeUnpin(drag)));

  // Everything but a focused group: the whole column when none is focused, the folded rest when one is.
  const outside = (
    <>
      {data && !searching && view === "all" && arranged.total === 0 && projectCount === 0 && pinnedCount === 0 && model.groups.length === 0 && !focused && (
        <div className="empty">
          <b>{lens ? t("agents.empty.project", { name: lens.name }) : t("agents.empty")}</b>
          <div>{lens ? t("agents.empty.project.sub", { root: projectPath(lens) }) : t("agents.empty.sub")}</div>
        </div>
      )}
      {(pinnedCount > 0 || (grouping && !!drag && takePin(drag))) && (
        <>
          <DropLabel className={pinnedCount > 0 ? "sb-pinsec" : "sb-pinsec float"} take={grouping ? takePin : null} hint={t("group.drop.pin")} onTake={pinTo(true)}><span>{t("side.pinned")}</span></DropLabel>
          {pinnedCount > 0 && (
            <PinnedBlock entries={model.pinned} order={pinOrder} render={(e) => e.view
              ? <GroupSection view={e.view} inPinned {...groupProps} />
              : e.folder!.chat
                ? <PinnedChat folder={e.folder!} onOpen={onOpen} current={current} rule={looseRule?.env} />
                : <ProjectGroup folder={e.folder!} onOpen={onOpen} current={current} filtered={filtered} toast={toast} docker={docker} />} />
          )}
        </>
      )}
      {showGroups && (
        <>
          {/* Groups sit between the pinned block and the projects: a group is a place the operator made
              for several projects, read before the projects that belong to no theme. */}
          <DropLabel className="sb-sec-groups" take={takeUnpin} hint={t("group.drop.unpin")} onTake={pinTo(false)}>
            <span>{t("side.groups")}</span>
            <button type="button" className="sb-sec-new" data-action="new-group" onClick={() => setNaming(true)} title={t("group.new")}><Icon name="plus" size={14} /><span>{t("group.new.short")}</span></button>
          </DropLabel>
          {model.groups.map((v) => <GroupSection key={v.group.id} view={v} {...groupProps} />)}
        </>
      )}
      {(!searching || projectCount > 0) && (
        <>
          {/* The label is the way to every project, archived ones included; "New project" beside it
              makes one, in a new folder or in one already on the host or in the container. */}
          <DropLabel className="sb-sec-projects" take={grouping ? takeOut : null} hint={t("group.drop.out.projects")} onTake={out}>
            {onProjects ? <button type="button" className="sb-sec-link" data-action="all-projects" onClick={onProjects} title={t("side.allprojects.title")}>{t("side.projects")}</button> : <span>{t("side.projects")}</span>}
            {!searching && <button type="button" className="sb-sec-new" data-action="new-project" onClick={() => openNewProject("agents")} title={t("side.newproject.title")}><Icon name="plus" size={14} /><span>{t("side.newproject")}</span></button>}
          </DropLabel>
          {model.projects.map((f) => (
            <ProjectGroup key={f.key} folder={f} onOpen={onOpen} current={current} filtered={filtered} toast={toast} docker={docker} />
          ))}
        </>
      )}
      {(!searching || model.chats > 0) && (
        <DropLabel className="sb-sec-chats" take={grouping ? takeOut : null} hint={t("group.drop.out.chats")} onTake={out}>
          {searching ? <span>{t("side.chats")}</span> : (
            <Menu label={t("side.chats.menu")} side="bottom" align="start" items={chatsMenu} trigger={
              <button type="button" className={`sb-sec-link sb-chats-menu ${filterWords ? "on" : ""}`} aria-label={filterWords ? `${t("side.chats.menu")}: ${filterWords}` : t("side.chats.menu")}>
                <span>{t("side.chats")}</span>
                {filterWords && <span className="sb-sec-filter truncate">{filterWords}</span>}
                <Icon name="chevron" size={12} />
              </button>
            } />
          )}
          {model.chats > 0 && <EnvRuleMark rule={looseRule} />}
        </DropLabel>
      )}
      {!searching && data && kindShown !== "all" && view === "all" && arranged.shown === 0 ? (
        <div className="empty sb-kind-empty" data-kind-empty={kindShown}>
          {kindIcon(kindShown) && <span className={`sb-kind-empty-icon kind-${kindShown}`}><Icon name={kindIcon(kindShown)!} size={16} /></span>}
          <b>{t(`kind.empty.${kindShown}`)}</b>
          {kindShown !== "chat" && <div>{t(`kind.empty.${kindShown}.sub`)}</div>}
        </div>
      ) : ((results && !pending && arranged.shown === 0) || (!searching && data && filtered && arranged.shown === 0)) && <div className="empty sb-empty">{t("common.nothing")}</div>}
      {model.days.map((d) => <DayGroup key={d.day} day={d.day} rows={d.rows} onOpen={onOpen} current={current} chatProjects={chatProjects} rule={looseRule?.env} />)}
    </>
  );

  return (
    <>
      {(lens || focused || searchOpen) && (
        <div className="sb-tools" onKeyDown={onColumnKey}>
          {/* The lens narrows every list in the column, and a quiet chip naming a project was all that
              said so: an operator who forgot it was on read a column of two chats as "my dialogs are
              gone". So a lens is announced in words with its count and lifted in one click. A focused
              group is the same promise kept with the group's own card. */}
          {lens && onClearProject && (
            <div className="sb-lens" role="status" title={t("side.lens.hint")}>
              <Icon name="folder" size={14} />
              <span className="truncate">{everything.data ? plural("side.lens.count", counts.all, { name: lens.name }) : t("side.lens.only", { name: lens.name })}</span>
              <button type="button" className="sb-lens-clear" onClick={onClearProject} aria-label={t("ph.lens.clear", { name: lens.name })}>
                {t("side.lens.showall")}<Icon name="close" size={12} />
              </button>
            </div>
          )}
          {focused && <GroupCard view={focused} groups={allGroups} />}
          {searchOpen && (
            <label className={`sb-search ${query ? "filled" : ""}`}>
              <Icon name="search" size={16} />
              <input ref={searchRef} type="search" placeholder={t("side.search.placeholder")} value={query} maxLength={500} aria-label={t("search.label")}
                onChange={(e) => setQuery(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Escape") { e.preventDefault(); if (query) setQuery(""); else onSearchOpen?.(false); }
                  if (e.key === "ArrowDown") { e.preventDefault(); list.current?.querySelector<HTMLElement>("[data-nav]")?.focus(); }
                }} />
              <button type="button" className="sb-clear" onClick={() => onSearchOpen?.(false)} aria-label={t("side.search.close")} title={t("side.search.close")}><Icon name="close" size={14} /></button>
            </label>
          )}
        </div>
      )}
      <div ref={list} className="screen agents-screen sb-list" onKeyDown={(e) => { onListKey(e); onColumnKey(e); }}>
        {searching && <div className="search-notice sb-notice" role="status">
          <Icon name="search" size={13} />
          <span>
            {pending ? t("search.loading") : searchError || (results?.semantic ? t("search.semantic") : t("search.exact"))}
            {!pending && !searchError && results && !results.semantic && <> <a href="/app/settings/components">{t("search.enable")}</a></>}
            {results?.indexing && <span> {t("search.indexing")}</span>}
            {results?.partial && <span> {t("search.partial")}</span>}
          </span>
        </div>}
        {loading && !error && !data && <Skeleton rows={5} />}
        {error && !data && <div className="empty"><b>{t("agents.error")}</b><div>{error}</div></div>}
        {focused ? (
          <>
            <div className="sb-focus" data-focus={focused.group.id}>
              <GroupItems view={focused} {...groupProps} />
            </div>
            <div className="sb-sec sb-sec-outside">
              {/* The short words fit the 300 px column; the whole sentence is the name and the tooltip. */}
              <button type="button" className="sb-sec-link" data-action="outside" aria-expanded={outsideOpen} onClick={() => setOutsideOpen((open) => !open)}
                aria-label={t("group.hidden", hiddenWords)} title={t("group.hidden", hiddenWords)}>
                <span className="truncate">{t("group.hidden.short", hiddenWords)}</span>
                <Icon name="chevron" size={12} />
              </button>
            </div>
            {outsideOpen && outside}
          </>
        ) : outside}
        {!searching && next && <button ref={more} className="btn ghost load-more" disabled={paging} onClick={() => void loadMore()}>{t(paging ? "agents.loading" : "agents.more")}</button>}
      </div>
      {naming && <GroupNameSheet title={t("group.new")} action={t("group.create")} onDone={(name) => createGroup(name)} onClose={() => setNaming(false)} />}
    </>
  );
}

const NO_GROUPS: SidebarGroup[] = [];

/**
 * The pinned block, in the operator's order. A pinned item dragged inside it is moved, with a line where
 * it lands, and never dropped into the project or group it passes over: inside the block a drag means
 * "put it here", and joining a group is the Groups section's. The block hears the drag first (capture)
 * for that reason, and lets any other drag through to the rows. Alt+↑/↓ on a focused row moves it too,
 * and the row's menu has Move up and Move down for a phone.
 */
function PinnedBlock({ entries, order, render }: { entries: PinnedEntry[]; order: string[]; render: (entry: PinnedEntry) => ReactNode }) {
  const [line, setLine] = useState<{ key: string; side: "before" | "after" } | null>(null);
  const shown = useMemo(() => new Set(entries.map((e) => e.key)), [entries]);
  const dragged = (e: React.DragEvent) => {
    const d = draggedNow(e);
    const key = d ? (d.kind === "group" ? `group:${d.id}` : d.projectId) : "";
    return key && shown.has(key) ? key : "";
  };
  const target = (e: React.DragEvent) => {
    const item = (e.target as HTMLElement).closest<HTMLElement>("[data-pin]");
    if (!item?.dataset.pin) return null;
    const box = item.getBoundingClientRect();
    return { key: item.dataset.pin, side: e.clientY < box.top + box.height / 2 ? "before" as const : "after" as const };
  };
  const onKey = (e: React.KeyboardEvent) => {
    if (!e.altKey || e.ctrlKey || e.metaKey || e.shiftKey || (e.key !== "ArrowUp" && e.key !== "ArrowDown")) return;
    // Only on the item's own row: Alt+↑ on a chat inside a pinned group or project would move the whole
    // group, which is not what the focused row says.
    const item = (e.target as HTMLElement).closest<HTMLElement>("[data-pin]");
    const key = item && item.querySelector("[data-nav]") === e.target ? item.dataset.pin : "";
    const next = key ? movedPin(order, key, e.key === "ArrowUp" ? -1 : 1) : null;
    if (!key) return;
    e.preventDefault();
    if (next) void reorderPins(next);
  };
  return (
    <div className="sb-pinned" data-pinned="" onKeyDown={onKey}
      onDragOverCapture={(e) => {
        if (!dragged(e)) return;
        e.preventDefault();
        e.stopPropagation();
        e.dataTransfer.dropEffect = "move";
        const at = target(e);
        if (at && (at.key !== line?.key || at.side !== line?.side)) setLine(at);
      }}
      onDragLeave={(e) => { if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setLine(null); }}
      onDropCapture={(e) => {
        const key = dragged(e);
        if (!key) return;
        e.preventDefault();
        e.stopPropagation();
        setLine(null);
        endGroupDrag();
        const at = target(e);
        if (at && at.key !== key) void reorderPins(reordered(order, key, at.key, at.side));
      }}>
      {entries.map((e) => (
        <div key={e.key} className={`sb-pinitem ${line?.key === e.key ? `drop-${line.side}` : ""}`} data-pin={e.key}>{render(e)}</div>
      ))}
    </div>
  );
}

/** A section's label that takes a drop while something it can take is dragged: drawn then as a dashed
 *  zone saying what the drop does, as the row a chat would move into is ringed. `take` null takes
 *  nothing (a search, the archive). */
function DropLabel({ className, take, hint, onTake, children }: { className: string; take: ((d: GroupDrag) => boolean) | null; hint: string; onTake: (d: GroupDrag) => void; children: ReactNode }) {
  const drag = useGroupDrag();
  const [over, setOver] = useState(false);
  const active = !!drag && !!take && take(drag);
  useEffect(() => {
    if (!active) setOver(false);
  }, [active]);
  return (
    <div className={`sb-sec ${className} ${active ? "sb-dropzone" : ""} ${over ? "over" : ""}`}
      onDragOver={(e) => { const d = draggedNow(e); if (!d || !take?.(d)) return; e.preventDefault(); e.dataTransfer.dropEffect = "move"; if (!over) setOver(true); }}
      onDragLeave={(e) => { if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setOver(false); }}
      onDrop={(e) => { const d = draggedNow(e); setOver(false); if (!d || !take?.(d)) return; e.preventDefault(); endGroupDrag(); onTake(d); }}>
      {active ? <span className="sb-drophint">{hint}</span> : children}
    </div>
  );
}

/** "3 projects · 1 chat": what a folded group holds, or nothing for an empty one. */
function groupWords(view: GroupView, chats = view.chats): string {
  return [view.projects ? plural("group.count.projects", view.projects) : "", chats ? plural("group.count.chats", chats) : ""].filter(Boolean).join(" · ");
}

/** The card a focused group puts at the top of the column: its badge and name, its pin, how much it
 *  holds, and "Show all". A project or a chat dropped on it joins the group, since the group's own row
 *  is not drawn while it is focused. */
function GroupCard({ view, groups }: { view: GroupView; groups: SidebarGroup[] }) {
  const g = view.group;
  const pinned = !!g.pinned_at;
  const [over, setOver] = useState(false);
  const takes = (e: React.DragEvent) => { const d = draggedNow(e); return d?.kind === "item" && !g.items.includes(d.projectId) ? d : null; };
  return (
    <div className={`sb-gcard ${over ? "drop" : ""}`} role="status" data-group-card={g.id} title={t("group.focus.hint")} style={{ "--g": groupColor(g.color) } as CSSProperties}
      onDragOver={(e) => { if (!takes(e)) return; e.preventDefault(); e.dataTransfer.dropEffect = "move"; if (!over) setOver(true); }}
      onDragLeave={(e) => { if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setOver(false); }}
      onDrop={(e) => { const d = takes(e); setOver(false); if (!d || d.kind !== "item") return; e.preventDefault(); endGroupDrag(); void placeInGroup(d.projectId, g.id, { groups }); }}>
      <div className="sb-gcard-head">
        <GroupBadge group={g} />
        <span className="sb-gcard-name truncate">{g.name}</span>
        <button type="button" className={`iconbtn small quiet ${pinned ? "on" : ""}`} aria-pressed={pinned} onClick={() => void patchGroup(g.id, { pinned: !pinned })}
          aria-label={t(pinned ? "group.unpin.named" : "group.pin.named", { name: g.name })} title={t(pinned ? "pin.off" : "pin.on")}><Icon name="pushpin" size={14} /></button>
      </div>
      <div className="sb-gcard-foot">
        <span className="truncate">{groupWords(view, view.inside) || t("group.empty")}</span>
        <button type="button" className="sb-gcard-all" data-action="show-all" onClick={() => setGroupFocus("")} aria-label={t("group.showall.named", { name: g.name })}>
          {t("side.lens.showall")}<Icon name="close" size={12} />
        </button>
      </div>
    </div>
  );
}

type GroupSectionProps = {
  view: GroupView;
  onOpen: (id: string) => void;
  current?: string;
  filtered: boolean;
  toast: (text: string) => void;
  docker: boolean;
  /** Every group, for the writes' undo and for a drop's position among a group's items. */
  groups: SidebarGroup[];
  /** Every group's id in the operator's order, for a group dropped before or after this one. */
  order: string[];
  onFocus: (id: string) => void;
  chatProjects: Map<string, ProjectRef>;
  rule?: EnvName;
  /** Drawn in the pinned block: a group dropped on it is pinned, where in the Groups section one is
   *  put before or after it. */
  inPinned?: boolean;
  /** Where the insertion line stands among the items while one is dragged over them. */
  line?: number | null;
};

/** Where an item dragged over a group lands: before the item under the pointer in its top half, after
 *  it in its bottom half, at the end over the group's own row. The index is among the items drawn. */
function dropIndex(e: React.DragEvent, view: GroupView, open: boolean): number {
  const item = open ? (e.target as HTMLElement).closest<HTMLElement>("[data-gitem]") : null;
  const at = item ? view.items.findIndex((f) => f.key === item.dataset.gitem) : -1;
  if (!item || at < 0) return view.items.length;
  const box = item.getBoundingClientRect();
  return e.clientY < box.top + box.height / 2 ? at : at + 1;
}

/** The position the server is told for a drop at `index` among the items drawn: the place among the
 *  group's own items once the dragged one has left it, which counts the items a filter hides too. */
function dropPosition(view: GroupView, index: number, dragged: string): number {
  const rest = view.group.items.filter((id) => id !== dragged);
  const before = view.items.slice(index).find((f) => f.key !== dragged)?.key;
  return before ? rest.indexOf(before) : rest.length;
}

/** A group's projects and chats, as they are drawn under its row and at the top of a focused column:
 *  a project exactly as under "Projects", a chat as a loose chat's row, with the insertion line where a
 *  dragged item would land. */
function GroupItems({ view, line, onOpen, current, filtered, toast, docker, rule }: GroupSectionProps) {
  return (
    <>
      {view.items.map((f, i) => (
        <Fragment key={f.key}>
          {line === i && <div className="sb-gline" aria-hidden />}
          <div className="sb-gitem" data-gitem={f.key}>
            {f.chat
              ? <PinnedChat folder={f} onOpen={onOpen} current={current} rule={rule} inGroup />
              : <ProjectGroup folder={f} onOpen={onOpen} current={current} filtered={filtered} toast={toast} docker={docker} grouped />}
          </div>
        </Fragment>
      ))}
      {line === view.items.length && <div className="sb-gline" aria-hidden />}
      {view.items.length === 0 && <div className="sb-empty sub">{t("group.empty")}</div>}
    </>
  );
}

/**
 * A group: a row with its badge, its name and what it holds, and once open its projects and chats one
 * step in on a line in its colour. Folded is the default and is remembered per group, as a project's
 * fold is; the group holding the open chat opens itself, and a filter opens what it found. A project or
 * a loose chat dragged onto it joins it where the line shows; a group dragged onto it goes before or
 * after it, or, in the pinned block, is pinned.
 */
function GroupSection(props: GroupSectionProps) {
  const { view, current, filtered, groups, order, inPinned, onFocus } = props;
  const g = view.group;
  const key = `group:${g.id}`;
  const [open, setOpen] = useState(() => folderOpen(key));
  const mine = view.items.some((f) => holds(f.rows, current));
  const showing = open || mine || (filtered && view.items.length > 0);
  const toggle = useCallback((to?: boolean) => {
    const value = to ?? !showing;
    setOpen(value);
    rememberFolder(key, value);
  }, [key, showing]);
  const section = useRef<HTMLElement | null>(null);
  const head = useRef<HTMLDivElement | null>(null);
  const { items, layers, run } = useGroupCommands(g, { onFocus: () => onFocus(g.id) });
  useContextActions(head, items);
  const [drop, setDrop] = useState<{ into: number } | { side: "before" | "after" } | null>(null);
  const pinned = !!g.pinned_at;
  const state = folderState(view.items.flatMap((f) => f.rows));
  const words = groupWords(view);
  const onKey = (e: React.KeyboardEvent<HTMLDivElement>) => {
    if (e.target !== e.currentTarget) return;
    const plain = !e.ctrlKey && !e.metaKey && !e.altKey && !e.shiftKey;
    if ((e.key === "Enter" || e.key === " ") && plain) { e.preventDefault(); toggle(); }
    else if (e.key === "F2" && plain) { e.preventDefault(); run.rename(); }
    else if (latinKey(e) === "p" && plain) { e.preventDefault(); run.pin(); }
    else if (e.key === "ArrowRight" && plain) {
      e.preventDefault();
      if (!showing) toggle(true);
      else section.current?.querySelector<HTMLElement>(".sb-gkids [data-nav]")?.focus();
    } else if (e.key === "ArrowLeft" && plain && showing) { e.preventDefault(); toggle(false); }
  };
  // One of the group's own items dragged within its tree is reordered: the group hears it before the
  // rows do, or a loose chat passing over a project of the same group was moved into that project.
  const ownItem = (e: React.DragEvent) => {
    const d = draggedNow(e);
    return d?.kind === "item" && g.items.includes(d.projectId) && showing;
  };
  const onDragOver = (e: React.DragEvent<HTMLElement>) => {
    const d = draggedNow(e);
    if (!d || e.defaultPrevented) return;
    if (d.kind === "group" && d.id === g.id) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = "move";
    const next = d.kind === "group" ? { side: inPinned ? "after" as const : dropSide(e) } : { into: dropIndex(e, view, showing) };
    if (JSON.stringify(next) !== JSON.stringify(drop)) setDrop(next);
  };
  const onDrop = (e: React.DragEvent<HTMLElement>) => {
    const d = draggedNow(e);
    setDrop(null);
    if (!d || e.defaultPrevented || (d.kind === "group" && d.id === g.id)) return;
    e.preventDefault();
    endGroupDrag();
    if (d.kind === "group") {
      if (inPinned) { if (!d.pinned) void patchGroup(d.id, { pinned: true }); return; }
      if (d.pinned) void patchGroup(d.id, { pinned: false });
      void reorderGroups(reordered(order, d.id, g.id, dropSide(e)));
      return;
    }
    const index = dropIndex(e, view, showing);
    toggle(true);
    void placeInGroup(d.projectId, g.id, { position: dropPosition(view, index, d.projectId), groups });
  };
  const into = drop && "into" in drop ? drop.into : null;
  const label = [t(showing ? "group.fold" : "group.unfold", { name: g.name }), words, state ? stateWord(state) : ""].filter(Boolean).join(", ");
  return (
    <section ref={section} data-group={g.id} className={`sb-group ${showing ? "open" : ""} ${drop && "side" in drop ? `drop-${drop.side}` : ""}`} style={{ "--g": groupColor(g.color) } as CSSProperties}
      onDragOver={onDragOver} onDragLeave={(e) => { if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setDrop(null); }} onDrop={onDrop}
      onDragOverCapture={(e) => { if (!ownItem(e)) return; onDragOver(e); e.stopPropagation(); }}
      onDropCapture={(e) => { if (!ownItem(e)) return; onDrop(e); e.stopPropagation(); }}>
      <div ref={head} className={`sb-row sb-grow ${into !== null ? "drop" : ""}`} data-nav="group" data-group-head="" role="button" tabIndex={0} aria-expanded={showing} aria-label={label} title={g.name}
        onClick={() => toggle()} onKeyDown={onKey}
        draggable onDragStart={(e) => startGroupDrag(e, { kind: "group", id: g.id, name: g.name, pinned })} onDragEnd={endGroupDrag}>
        <GroupBadge group={g} />
        <span className="sb-t">{g.name}</span>
        <span className="sb-ptrail">
          {into !== null ? <span className="sb-gdrop">{t("group.drop", { name: g.name })}</span>
            : showing ? <span className="sb-chev" aria-hidden><Icon name="chevron" size={14} /></span>
            : state ? <span className={`sb-word ${state}`}>{stateWord(state)}</span>
            : words && <span className="sb-pcount">{words}</span>}
        </span>
        <span className="sb-acts" onClick={(e) => e.stopPropagation()} onKeyDown={(e) => e.stopPropagation()}>
          <button type="button" className="iconbtn small quiet sb-geye" onClick={() => onFocus(g.id)} aria-label={t("group.focus.named", { name: g.name })} title={t("group.focus")}><Icon name="eye" size={14} /></button>
          <OverflowMenu small className="quiet" label={t("group.menu", { name: g.name })} items={items} />
        </span>
      </div>
      {(showing || into !== null) && (
        <div className="sb-gkids">
          {showing ? <GroupItems {...props} line={into} /> : <div className="sb-gline" aria-hidden />}
        </div>
      )}
      {layers}
    </section>
  );
}

/** One row per line a list draws: a chat, then the forks taken from it, then theirs, and under a chat
 *  whose helpers are unfolded, each of them (`sub`, with `last` on the one that ends the tree). The
 *  nesting is in the model and not in the DOM, so the rows can be windowed as one list. */
type Line = { row: RowModel; fork?: { of: string; seq: number }; sub?: SessionSummary; last?: boolean };

// Which chats have their subagents unfolded in the column. A convenience of this browser, kept per
// chat: the helpers used to be reachable only through the right-click menu, so the fold is offered on
// every row that has them and remembered, and a chat whose helper is open beside it unfolds itself.
const SUBS_KEY = "daedalus.side.subagents";
const subsListeners = new Set<() => void>();
let subsOpen: ReadonlySet<string> = readSubsOpen();

function readSubsOpen(): ReadonlySet<string> {
  try {
    const stored = JSON.parse(localStorage.getItem(SUBS_KEY) ?? "[]");
    return new Set(Array.isArray(stored) ? stored.filter((id): id is string => typeof id === "string") : []);
  } catch {
    return new Set();
  }
}

/** Fold or unfold one chat's subagents, and remember it. */
export function toggleSubagents(id: string, to?: boolean): void {
  const next = new Set(subsOpen);
  if (to ?? !next.has(id)) next.add(id);
  else next.delete(id);
  subsOpen = next;
  try {
    localStorage.setItem(SUBS_KEY, JSON.stringify([...next]));
  } catch {
    /* private mode: the fold lasts for the visit */
  }
  for (const listener of [...subsListeners]) listener();
}

function subscribeSubs(listener: () => void): () => void {
  subsListeners.add(listener);
  return () => {
    subsListeners.delete(listener);
  };
}

/** Whether a chat's subagents are drawn: unfolded by the reader, or holding the helper open beside it. */
function useSubsShown(): (row: RowModel) => boolean {
  const open = useSyncExternalStore(subscribeSubs, () => subsOpen, () => subsOpen);
  const route = useRoute();
  const sub = route.query.get("panel") === "subagents" ? route.query.get("sub") : null;
  return useCallback((row: RowModel) => row.kids.length > 0 && (open.has(row.s.id) || (!!sub && row.kids.some((k) => k.id === sub))), [open, sub]);
}

/** The lines with each unfolded chat's subagents under it. */
function withSubs(shown: Line[], unfolded: (row: RowModel) => boolean): Line[] {
  const out: Line[] = [];
  for (const line of shown) {
    out.push(line);
    if (line.sub || !unfolded(line.row)) continue;
    line.row.kids.forEach((kid, i) => out.push({ row: line.row, sub: kid, last: i === line.row.kids.length - 1 }));
  }
  return out;
}

const lineKey = (l: Line) => (l.sub ? `sub:${l.sub.id}` : l.row.s.id);

function lines(rows: RowModel[], fork?: { of: string; seq: number }): Line[] {
  const out: Line[] = [];
  for (const r of rows) {
    out.push({ row: r, fork });
    for (const f of r.forks) out.push(...lines([f], { of: r.s.title, seq: f.s.metadata!.forked_from!.seq }));
  }
  return out;
}

/** Whether the open session is in these rows, a fork of one of them, or a subagent of one. */
function holds(rows: RowModel[], id: string | undefined): boolean {
  if (!id) return false;
  return rows.some((r) => r.s.id === id || r.kids.some((k) => k.id === id) || holds(r.forks, id));
}

type EnvName = "host" | "container";
/** Where most of a group's chats run, and whether all of them do. */
type EnvRule = { env: EnvName; all: boolean };

function envOf(s: SessionSummary): EnvName {
  return s.env === "host" ? "host" : "container";
}

/** Where most of these chats run, forks included: the host when more than half of them run there.
 *  The container is what a Docker installation runs a chat in unless asked, so it wins a tie and is
 *  never said as a rule; a group without chats has no rule. */
function envRule(rows: RowModel[]): EnvRule | undefined {
  const all = lines(rows).map((l) => envOf(l.row.s));
  if (!all.length) return undefined;
  const host = all.filter((env) => env === "host").length;
  return host * 2 > all.length ? { env: "host", all: host === all.length } : { env: "container", all: host === 0 };
}

/** The rule said once, on a project's line or the Chats label: a lock while the group runs on the host. */
function EnvRuleMark({ rule }: { rule?: EnvRule }) {
  if (rule?.env !== "host") return null;
  const words = t(rule.all ? "side.env.rule.all" : "side.env.rule.most");
  return <span className="sb-env" data-env-rule={rule.all ? "all" : "most"} role="img" aria-label={words} title={words}><Icon name="lock" size={12} /></span>;
}

/** The live state a project's tile carries: a question first, then work. */
function folderState(rows: RowModel[]): "waiting" | "running" | "" {
  const all = lines(rows).flatMap((l) => [l.row.s, ...l.row.kids]);
  if (all.some((s) => s.status === "waiting")) return "waiting";
  if (all.some((s) => s.status === "running" || s.status === "compacting")) return "running";
  return "";
}

/** One day of the chats section, without a heading of its own: each row says when it last moved at its
 *  right edge, so the day's name was a row of its own saying the same. Windowed: a long history is the
 *  same few rows in the DOM. */
function DayGroup({ day, rows, onOpen, current, chatProjects, rule }: { day: SidebarDay; rows: RowModel[]; onOpen: (id: string) => void; current?: string; chatProjects: Map<string, ProjectRef>; rule?: EnvName }) {
  const host = useRef<HTMLDivElement>(null);
  const unfolded = useSubsShown();
  const shown = useMemo(() => withSubs(lines(rows), unfolded), [rows, unfolded]);
  const keys = useMemo(() => shown.map(lineKey), [shown]);
  return (
    <div ref={host} className="sb-day" data-day={day}>
      <WindowedRows keys={keys} host={host} rowSelector=":scope > .sb-row" estimate={34} render={(i) => shown[i].sub ? (
        <SubagentRow kid={shown[i].sub!} leader={shown[i].row.s} last={!!shown[i].last} />
      ) : (
        <ChatRow row={shown[i].row} fork={shown[i].fork} onOpen={onOpen} current={current} projectName={shown[i].row.s.project} pin={shown[i].fork ? undefined : "off"} subsOpen={unfolded(shown[i].row)} chat={shown[i].fork ? undefined : chatProjects.get(shown[i].row.s.project_id)} envRule={rule} />
      )} />
    </div>
  );
}

/** A pinned chat in the pinned block, or a chat in a group: its row and the forks taken from it, as
 *  under its day. Not windowed: a pin or a group is a handful of rows by intent. A chat in a group is
 *  not pinned on its own (`inGroup`): its group is. */
function PinnedChat({ folder, onOpen, current, rule, inGroup }: { folder: Folder; onOpen: (id: string) => void; current?: string; rule?: EnvName; inGroup?: boolean }) {
  const unfolded = useSubsShown();
  const shown = useMemo(() => withSubs(lines(folder.rows), unfolded), [folder.rows, unfolded]);
  return <>{shown.map((l) => l.sub
    ? <SubagentRow key={lineKey(l)} kid={l.sub} leader={l.row.s} last={!!l.last} />
    : <ChatRow key={lineKey(l)} row={l.row} fork={l.fork} onOpen={onOpen} current={current} projectName={l.row.s.project} pin={l.fork || inGroup ? undefined : "on"} subsOpen={unfolded(l.row)} chat={l.fork ? undefined : folder.project} envRule={rule} />)}</>;
}

type GroupProps = { folder: Folder; onOpen: (id: string) => void; current?: string; filtered: boolean; toast: (text: string) => void; docker: boolean;
  /** Drawn inside a sidebar group, where its own pin waits: the group is what is pinned. */
  grouped?: boolean };

/** Whether a project's group would look the same. The listing is re-fetched whole and every object in
 *  it is new each time; `sig` is built once while the folders are arranged, so this costs a string
 *  comparison where a reconcile of every row would cost the frame. */
function sameGroup(a: GroupProps, b: GroupProps): boolean {
  const l = a.folder, r = b.folder;
  if (a.filtered !== b.filtered || a.current !== b.current || a.onOpen !== b.onOpen || a.toast !== b.toast || a.docker !== b.docker || !!a.grouped !== !!b.grouped) return false;
  if (l.key !== r.key || l.name !== r.name || l.total !== r.total || l.system !== r.system || l.last_message_at !== r.last_message_at || l.pinned_at !== r.pinned_at) return false;
  if (projectPath(l.project) !== projectPath(r.project) || l.project.entity_revision !== r.project.entity_revision) return false;
  return l.sig === r.sig;
}

/**
 * A project: a one-line row with a square tile and its count, and its chats on a guide line under it
 * once it is open. Collapsed is the default and is remembered per project; the project holding the
 * open chat opens itself without remembering it, and a search or a filter opens what it found.
 * Collapsed, it still lists its live chats (waiting, working, failed).
 */
const ProjectGroup = memo(function ProjectGroup({ folder, onOpen, current, filtered, toast, docker, grouped }: GroupProps) {
  const [open, setOpen] = useState(() => folderOpen(folder.key));
  const [all, setAll] = useState(false);
  const [editing, setEditing] = useState(false);
  const section = useRef<HTMLElement | null>(null);
  const head = useRef<HTMLDivElement | null>(null);
  const mine = holds(folder.rows, current);
  const showing = open || mine || (filtered && folder.rows.length > 0);
  const toggle = useCallback((to?: boolean) => {
    const value = to ?? !showing;
    setOpen(value);
    rememberFolder(folder.key, value);
  }, [folder.key, showing]);
  const editProject = useCallback(() => setEditing(true), []);
  const newIn = useCallback(() => navigate(newAgentPath(folder.key)), [folder.key]);
  const revealer = useReveal();
  const pinned = !!folder.pinned_at;
  const backToChat = asChatCommand(folder);
  const [dropping, setDropping] = useState(false);
  const moveToGroup = useMoveToGroup(folder.key);
  const pinMoves = usePinMoves(pinned && !grouped ? folder.key : null);
  const items: MenuItem[] = [
    { label: t("side.project.newagent", { name: folder.name }), icon: "compose", onSelect: newIn },
    ...(grouped ? [] : [pinCommand(folder.key, pinned, { key: true })]),
    ...pinMoves,
    ...(moveToGroup.item ? [moveToGroup.item] : []),
    ...(folder.system ? [{ label: t("agents.folder.tocompanion"), icon: "mic" as const, onSelect: () => navigate(pathFor("companion")) }] : []),
    { label: t("project.settings.for", { name: folder.name }), icon: "settings", onSelect: editProject },
    ...(backToChat ? [backToChat] : []),
    ...(revealer ? [{ label: revealer.label, icon: "external" as const, onSelect: () => void revealer.reveal({ project_id: folder.key }) }] : []),
    { label: t(showing ? "agents.folder.hide" : "agents.folder.show", { name: folder.name }), icon: "chevron", onSelect: () => toggle() },
  ];
  useContextActions(head, items);
  const all_lines = useMemo(() => lines(folder.rows), [folder.rows]);
  // Only the lines that wait for the operator: a working chat is said by the project's own word, and
  // listing it as well made a closed folder as long as an open one. An idle fork of a waiting chat is
  // not what the collapsed row keeps in sight for.
  const peek = useMemo(() => all_lines.filter((l) => liveRow(l.row) && rowState(l.row.s, l.row.kids) === "waiting"), [all_lines]);
  const chats = showing ? (all ? all_lines : all_lines.slice(0, KIDS_SHOWN)) : peek;
  const hidden = showing ? all_lines.length - chats.length : 0;
  const unfolded = useSubsShown();
  const shown = useMemo(() => withSubs(chats, unfolded), [chats, unfolded]);
  const keys = useMemo(() => shown.map(lineKey), [shown]);
  const more = hidden > 0 || (all && all_lines.length > KIDS_SHOWN);
  // Where the project's guide line ends: at the "show more" row when there is one, else at its last
  // chat, past that chat's unfolded subagents only when another chat follows them.
  const lastChat = useMemo(() => shown.reduce((at, l, i) => (l.sub ? at : i), -1), [shown]);
  const state = folderState(folder.rows);
  // Where the project's chats run, said on its line when it is the host; a chat that runs elsewhere
  // than the rest says so in its own slot.
  const rule = useMemo(() => (docker ? envRule(folder.rows) : undefined), [docker, folder.rows]);
  const ruleWords = rule?.env === "host" ? t(rule.all ? "side.env.rule.all" : "side.env.rule.most") : "";
  const onKey = (e: React.KeyboardEvent<HTMLDivElement>) => {
    if (e.target !== e.currentTarget) return;
    const plain = !e.ctrlKey && !e.metaKey && !e.altKey && !e.shiftKey;
    if (e.key === "Enter" || e.key === " ") { e.preventDefault(); toggle(); }
    else if (latinKey(e) === "p" && plain && !grouped) { e.preventDefault(); void setPinned(folder.key, !pinned); }
    else if (e.key === "ArrowRight") {
      e.preventDefault();
      if (!showing) toggle(true);
      else section.current?.querySelector<HTMLElement>(".sb-kids [data-nav]")?.focus();
    } else if (e.key === "ArrowLeft" && showing) { e.preventDefault(); toggle(false); }
  };
  return (
    <section ref={section} data-project={folder.key} className={`sb-project ${showing ? "open" : ""} ${folder.system ? "system" : ""} ${shown.length > 0 ? "kids" : ""}`}>
      {/* A chat dragged onto the row moves into the project; the keyboard and the phone use Move. */}
      <div ref={head} className={`sb-row sb-prow ${dropping ? "drop" : ""}`} data-nav="project" data-project-head="" role="button" tabIndex={0} aria-expanded={showing}
        aria-label={[t(showing ? "agents.folder.hide" : "agents.folder.show", { name: folder.name }), ruleWords].filter(Boolean).join(", ")} title={[projectPath(folder.project), ruleWords].filter(Boolean).join("\n")}
        onClick={() => toggle()} onKeyDown={onKey}
        draggable onDragStart={(e) => startGroupDrag(e, { kind: "item", projectId: folder.key, name: folder.name })} onDragEnd={endGroupDrag}
        onDragOver={(e) => { if (!takesDrop(e, folder)) return; e.preventDefault(); e.dataTransfer.dropEffect = "move"; if (!dropping) setDropping(true); }}
        onDragLeave={(e) => { if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setDropping(false); }}
        onDrop={(e) => { setDropping(false); if (!takesDrop(e, folder)) return; e.preventDefault(); toggle(true); void dropChat(folder); }}>
        <span className="sb-tile">{folder.system ? <CompanionFace size={16} /> : <Icon name="folder" size={16} />}</span>
        <span className="sb-t">{folder.name}</span>
        <EnvRuleMark rule={rule} />
        <span className="sb-ptrail">
          {showing ? <span className="sb-chev" aria-hidden><Icon name="chevron" size={14} /></span>
            : state ? <span className={`sb-word ${state}`}>{stateWord(state)}</span>
            : folder.total > 0 && <span className="sb-pcount num" title={plural("agents.count", folder.total)}>{folder.total}</span>}
        </span>
        <span className="sb-acts" onClick={(e) => e.stopPropagation()} onKeyDown={(e) => e.stopPropagation()}>
          <button type="button" className="iconbtn small quiet sb-padd" onClick={newIn} aria-label={t("side.project.newagent", { name: folder.name })} title={t("side.project.newagent", { name: folder.name })}><Icon name="plus" size={14} /></button>
          <OverflowMenu small className="quiet" label={t("side.project.menu", { name: folder.name })} items={items} />
        </span>
      </div>
      {(shown.length > 0 || (showing && folder.rows.length === 0)) && (
        <div className={`sb-kids ${showing ? "" : "peek"}`}>
          {showing && folder.rows.length === 0 && <div className="sb-empty sub">{filtered ? t("common.nothing") : t("agents.folder.none")}</div>}
          <WindowedRows keys={keys} host={section} rowSelector=":scope > .sb-kids > .sb-row" estimate={34} render={(i) => shown[i].sub ? (
            <SubagentRow kid={shown[i].sub!} leader={shown[i].row.s} last={!!shown[i].last} nested through={more || i < lastChat} />
          ) : (
            <ChatRow row={shown[i].row} fork={shown[i].fork} nested tail={!more && i === lastChat} onOpen={onOpen} current={current} projectName={folder.name} onNewIn={newIn} onParent={() => head.current?.focus()} subsOpen={unfolded(shown[i].row)} envRule={rule?.env} />
          )} />
          {more && (
            <button type="button" className="sb-more" onClick={() => setAll((v) => !v)}>
              {hidden > 0 ? t("side.more", { n: hidden }) : t("side.fewer")}
            </button>
          )}
        </div>
      )}
      {editing && <ProjectSettingsSheet project={{ ...folder.project, sessions: folder.rows.map((r) => ({ id: r.s.id, title: r.s.title })) }} onClose={() => setEditing(false)} onRemoved={() => setEditing(false)} toast={toast} />}
      {moveToGroup.layer}
    </section>
  );
}, sameGroup);

/** "every 40m · run #4 · next in 12m", or the reason it is paused. */
function loopLine(s: SessionSummary): string {
  const loop = s.metadata?.loop;
  if (!loop) return "";
  const cadence = loop.mode === "interval" ? t("loop.every", { t: fmtInterval(loop.interval_seconds) }) : t("loop.selfpaced");
  const runs = `${t("agents.loop.runs", { n: loop.run_count })}${loop.max_runs ? `/${loop.max_runs}` : ""}`;
  if (loop.status === "active") return `${t("agents.loop.line", { cadence, runs })}${loop.next_run_at ? t("agents.loop.next", { t: untilShort(loop.next_run_at) }) : ""}`;
  const why = loop.pause_note || loop.stop_reason || "";
  return `${t("agents.loop.stopped", { status: statusWord(loop.status).toLowerCase() })}${why ? `: ${why.slice(0, 80)}` : ""} · ${runs}`;
}

type RowProps = {
  row: RowModel;
  onOpen: (id: string) => void;
  current?: string;
  fork?: { of: string; seq: number };
  /** Inside a project's fold: one step in, on the project's guide line, with a quiet dot in the slot
   *  when the chat has no glyph of its own. */
  nested?: boolean;
  /** The last row on the project's guide line, where the line ends. */
  tail?: boolean;
  projectName: string;
  onNewIn?: () => void;
  /** Where Left goes from a chat inside a project: to the project's row. */
  onParent?: () => void;
  /** Whether the row is a chat that can be pinned (its scratch project is), and whether it is: a chat
   *  inside a project is not pinned on its own, its project is. */
  pin?: "on" | "off";
  /** Whether the chat's subagents are unfolded under it. */
  subsOpen?: boolean;
  /** The chat's own project, on the row of a chat that is not in a project: "Make a project" settles it. */
  chat?: ProjectRef;
  /** Where most chats of the row's group run, on an installation where it can differ: the row marks
   *  itself only when it runs elsewhere. Absent where every chat runs on the host. */
  envRule?: EnvName;
};

/** What a row actually draws, so a fresh read of the list does not reconcile a row that did not
 *  change. The children are in it because their state is the leader's; the unread mark because a
 *  run that finishes unseen changes nothing else a row shows. */
function sameRow(a: RowProps, b: RowProps): boolean {
  const l = a.row.s, r = b.row.s;
  if (l.id !== r.id || l.title !== r.title || l.status !== r.status || !!l.unread_result !== !!r.unread_result || l.last_message_at !== r.last_message_at || l.model !== r.model || l.env !== r.env || !!l.archived !== !!r.archived || l.kind !== r.kind) return false;
  if (remoteRowWords(l) !== remoteRowWords(r) || (l.controlling ?? []).join() !== (r.controlling ?? []).join() || isPrivate(l) !== isPrivate(r) || l.imported_from !== r.imported_from) return false;
  if ((l.terminals ?? 0) !== (r.terminals ?? 0) || l.match?.snippet !== r.match?.snippet || l.project_id !== r.project_id) return false;
  if (a.projectName !== b.projectName || a.onNewIn !== b.onNewIn || a.onOpen !== b.onOpen || a.envRule !== b.envRule) return false;
  if ((a.current === l.id || a.row.kids.some((k) => k.id === a.current)) !== (b.current === r.id || b.row.kids.some((k) => k.id === b.current))) return false;
  if (a.nested !== b.nested || a.fork?.seq !== b.fork?.seq || a.fork?.of !== b.fork?.of || a.pin !== b.pin || !!a.subsOpen !== !!b.subsOpen) return false;
  if (a.chat?.id !== b.chat?.id || a.chat?.entity_revision !== b.chat?.entity_revision || !!a.chat?.settings.ephemeral !== !!b.chat?.settings.ephemeral) return false;
  if (JSON.stringify(l.metadata?.loop ?? null) !== JSON.stringify(r.metadata?.loop ?? null)) return false;
  const lk = a.row.kids, rk = b.row.kids;
  return lk.length === rk.length && lk.every((k, i) => k.id === rk[i].id && k.status === rk[i].status && k.title === rk[i].title);
}

/** The state a project's row says in place of its count, and the collapsed project keeps a chat in
 *  sight for: a question anywhere in the chat's tree, its failure, or work in it. */
function rowState(s: SessionSummary, kids: SessionSummary[]): "waiting" | "running" | "failed" | "" {
  if (s.status === "waiting" || kids.some((k) => k.status === "waiting")) return "waiting";
  if (s.status === "failed") return "failed";
  if (s.status === "running" || s.status === "compacting" || kids.some((k) => k.status === "running")) return "running";
  return "";
}

/** What a chat's own row says in a word at its right edge: a question anywhere in its tree, its own
 *  failure, its own work. Its subagents at work are said by their number there instead, which is
 *  what the reader unfolds them for. */
function wordState(s: SessionSummary, kids: SessionSummary[]): "waiting" | "running" | "failed" | "" {
  if (s.status === "waiting" || kids.some((k) => k.status === "waiting")) return "waiting";
  if (s.status === "failed") return "failed";
  return s.status === "running" || s.status === "compacting" ? "running" : "";
}

/** The word for a row's state, lower case as it trails the title: "needs you", "working", "failed". */
function stateWord(state: "waiting" | "running" | "failed"): string {
  return t(`side.state.${state}`);
}

const working = (s: SessionSummary) => s.status === "running" || s.status === "compacting";

/** The one property a chat's slot draws, the most telling first: what the chat is (a computer, a
 *  browser, a remote terminal, a program it came from), that it runs by itself, where it came from,
 *  that it is private, that it runs elsewhere than its group, that it was put away, and for a plain
 *  leader how many helpers it has. */
type Glyph = { key: string; node: ReactNode };

function glyphOf(s: SessionSummary, o: { kind: ChatKind; kindClass: string; kindTitle?: string; imported: string; fork: boolean; envOff: boolean; kids: number }): Glyph | null {
  const quiet = (key: string, icon: IconName, words: string): Glyph => ({ key, node: <span className={`sb-glyph g-${key}`} role="img" aria-label={words} title={words}><Icon name={icon} size={14} /></span> });
  const kindGlyph = kindIcon(o.kind);
  if (kindGlyph) {
    return { key: "kind", node: <span className={`sb-kind${o.kindClass}`} data-kind={o.kind} title={o.kindTitle} role="img" aria-label={o.kindTitle}><Icon name={kindGlyph} size={14} /></span> };
  }
  if (o.imported) return { key: "imported", node: <PlateMark harness={o.imported} /> };
  if (s.metadata?.loop) return quiet("loop", "loop", loopLine(s));
  if (o.fork) return quiet("fork", "fork", t("agents.fork.at", { n: s.metadata?.forked_from?.seq ?? 0 }));
  if (isPrivate(s)) return { key: "private", node: <PrivateMark on size={14} /> };
  if (o.envOff) return quiet(`env-${envOf(s)}`, envOf(s) === "host" ? "lock" : "terminal", t(`side.row.env.${envOf(s)}`));
  if (s.archived) return quiet("archived", "archive", t("side.row.archived"));
  if (o.kids) return { key: "subs", node: <span className="sb-subs-n num" aria-hidden>{o.kids}</span> };
  return null;
}

/**
 * A chat: its slot, its title, and at the right edge its state, its working helpers or its time.
 * Hovering or focusing it shows "Open beside" and the menu over the right edge; the right click opens
 * the same menu, with the commands of the phone's sheet. A leader's slot folds its helpers.
 */
const ChatRow = memo(function ChatRow({ row, onOpen, current, fork, nested, tail, projectName, onNewIn, onParent, pin, subsOpen, chat, envRule: rule }: RowProps) {
  const s = row.s;
  const kids = row.kids;
  // The project's own settings are the project row's to offer; in a chat's menu they were one more
  // entry about something other than the chat clicked. A chat made a project is opened, so the
  // project it now heads unfolds around it, selected.
  const { items, layers, run } = useSessionCommands(s, { projectName, chat, onMadeProject: () => onOpen(s.id) });
  const pinMoves = usePinMoves(pin === "on" ? s.project_id : null);
  const here = current === s.id || kids.some((k) => k.id === current);
  const unread = !!s.unread_result;
  const state = wordState(s, kids);
  const helpersWorking = kids.filter(working).length;
  const imported = importedHarness(s);
  // A computer or Chrome chat says so in its slot, the mark that lets the mixed list of every kind, or
  // a search, be read without opening the chat. An ordinary chat holding the reader's Chrome or
  // computer now borrows that mark, hollow, until it lets go (chatkind.tsx).
  const plate = kindPlate(s);
  const kind = plate.kind;
  const env = envOf(s);
  const glyph = glyphOf(s, { kind, kindClass: plate.className ? ` ${plate.className}` : "", kindTitle: plate.title, imported, fork: !!(fork || s.metadata?.forked_from), envOff: !!rule && env !== rule, kids: kids.length });
  // The live state over the glyph, so it reads at the left edge while the eye runs down the titles:
  // a question first, then a failure, then work, then a result not seen yet.
  const pip = state === "waiting" || state === "failed" ? state : state === "running" || helpersWorking ? "running" : unread ? "unread" : "";
  const open = () => onOpen(s.id);
  const beside = () => besideSession(s.id, open);
  // No entry per subagent: a chat with many helpers made the menu taller than the screen, and the
  // helpers are one click away already, in the slot that folds them out under the row.
  const menu: MenuItem[] = [
    { label: t("common.open"), icon: "open", hint: t("side.key.open"), onSelect: open },
    { label: t("side.beside"), icon: "columns", hint: t("side.key.beside"), onSelect: beside },
    { label: t("nav.ctx.newtab"), icon: "external", onSelect: () => void window.open(new URL(sessionPath(s.id), location.href).href, "_blank", "noopener") },
    ...(pin ? [pinCommand(s.project_id, pin === "on", { key: true })] : []),
    ...pinMoves,
    ...(onNewIn ? [{ label: t("side.project.newagent", { name: projectName }), icon: "compose" as const, onSelect: onNewIn }] : []),
    "-",
    ...items.map((item): MenuItem => {
      if (!isAction(item)) return item;
      const hint = item.icon === "pen" ? t("side.key.rename") : item.icon === "archive" ? t("side.key.archive") : item.icon === "trash" ? t("side.key.delete") : undefined;
      return hint ? { ...item, hint } : item;
    }),
  ];
  const withRule = menu.flatMap((item, i) => (isAction(item) && item.danger && menu[i - 1] !== "-" ? ["-" as const, item] : [item]));
  const onKey = (e: React.KeyboardEvent<HTMLDivElement>) => {
    if (e.target !== e.currentTarget) return;
    const plain = !e.ctrlKey && !e.metaKey && !e.altKey && !e.shiftKey;
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); beside(); }
    else if ((e.key === "Enter" || e.key === " ") && plain) { e.preventDefault(); open(); }
    else if (e.key === "F2" && plain) { e.preventDefault(); run.rename(); }
    else if (latinKey(e) === "e" && plain) { e.preventDefault(); void run.archive(); }
    else if (latinKey(e) === "p" && plain && pin) { e.preventDefault(); void setPinned(s.project_id, pin === "off"); }
    else if (e.key === "Delete" && plain) { e.preventDefault(); void run.remove(); }
    else if (e.key === "ArrowRight" && plain && kids.length && !subsOpen) { e.preventDefault(); toggleSubagents(s.id, true); }
    else if (e.key === "ArrowLeft" && plain && kids.length && subsOpen) { e.preventDefault(); toggleSubagents(s.id, false); }
    else if (e.key === "ArrowLeft" && plain && onParent) { e.preventDefault(); onParent(); }
  };
  // Everything about the chat in words, whatever the slot and the right edge chose to draw: the
  // tooltip for a pointer and the row's name for a screen reader, which hears no glyph.
  const name = agentName(s);
  const forkOf = fork ? t("side.row.fork", { name: fork.of, n: fork.seq }) : s.metadata?.forked_from ? t("agents.fork.at", { n: s.metadata.forked_from.seq }) : "";
  const facts = [
    state ? stateWord(state) : "",
    unread ? t("agents.unread") : "",
    plate.title ?? "",
    imported ? t("imp.mark.title", { name: harnessMeta(imported).name }) : "",
    rule && s.env !== "remote" ? t(`side.row.env.${env}`) : "",
    remoteRowWords(s),
    s.metadata?.loop ? loopLine(s) : "",
    forkOf,
    isPrivate(s) ? t("private.mark") : "",
    kids.length ? (helpersWorking ? t("side.row.subs.working", { all: plural("side.row.subs", kids.length), n: helpersWorking }) : plural("side.row.subs", kids.length)) : "",
    s.terminals ? plural("term.count", s.terminals) : "",
    s.archived ? t("side.row.archived") : "",
    s.workspace_own && !fork ? t("agents.own.chip") : "",
    s.metadata?.subagent_of ? t("agents.orphan") : "",
    s.model ?? "",
    relTimeLong(s.last_message_at),
  ].filter(Boolean);
  const slotClass = `sb-gut${glyph ? ` g-${glyph.key}` : nested ? " g-nest" : " bare"}`;
  const slotInside = <>
    {glyph ? glyph.node : nested ? <span className="sb-nest" aria-hidden /> : null}
    {pip === "unread"
      ? <span className="unread-dot" aria-hidden />
      : pip && <span className={`sb-pip ${pip}`} aria-hidden />}
  </>;
  return (
    <div data-session={s.id} data-nav="chat" className={`sb-row sb-chat ${here ? "current" : ""} ${unread ? "unread" : ""} ${nested ? "nested" : ""} ${tail ? "tail" : ""} ${fork ? "fork" : ""} ${s.match ? "match" : ""}`}
      title={`${name}\n${facts.join(" · ")}`} aria-label={`${name}, ${facts.join(", ")}`} role="link" aria-current={here ? "page" : undefined} tabIndex={0} onClick={open} onKeyDown={onKey}
      draggable onDragStart={(e) => {
        startChatDrag(e, s);
        startPaneDrag(e, { id: s.id, title: name });
        // A loose chat joins a group by its scratch project; a chat inside a project goes with its project.
        if (!nested && !fork) startGroupDrag(e, { kind: "item", projectId: s.project_id, name });
      }} onDragEnd={() => { endChatDrag(); endGroupDrag(); }}>
      {kids.length > 0 ? (
        // A leader's helpers fold out under it from its slot, the way a tree's node opens: the glyph
        // gives way to the chevron under the pointer, the keyboard's focus and while they are out.
        <button type="button" className={`${slotClass} sb-fold`} aria-expanded={!!subsOpen}
          aria-label={t(subsOpen ? "side.subs.hide" : "side.subs.show", { name })} title={t(subsOpen ? "side.subs.hide" : "side.subs.show", { name })}
          onClick={(e) => { e.stopPropagation(); toggleSubagents(s.id); }} onKeyDown={(e) => e.stopPropagation()}>
          {slotInside}
          <span className="sb-fold-chev" aria-hidden><Icon name="chevron" size={14} /></span>
        </button>
      ) : <span className={slotClass}>{slotInside}</span>}
      {s.match ? (
        <span className="sb-main">
          <span className="sb-t">{name}</span>
          <span className="sb-snip search-passage">{s.match.snippet}</span>
        </span>
      ) : <span className="sb-t">{name}</span>}
      {state
        ? <span className={`sb-word ${state}`}>{stateWord(state)}</span>
        : helpersWorking
          ? <span className="sb-subs live num" title={t("side.row.subs.working", { all: plural("side.row.subs", kids.length), n: helpersWorking })}><Icon name="spawn" size={12} />{helpersWorking}/{kids.length}</span>
          : <span className="sb-time num" title={new Date(s.last_message_at).toLocaleString()}>{relTime(s.last_message_at)}</span>}
      <span className="sb-acts session-row-menu" onClick={(e) => e.stopPropagation()} onKeyDown={(e) => e.stopPropagation()}>
        <button type="button" className="iconbtn small quiet" onClick={beside} aria-label={t("side.beside")} title={t("side.beside")}><Icon name="columns" size={14} /></button>
        <OverflowMenu contextSelector="[data-session]" small className="quiet" label={`${s.title}: ${t("dlg.menu")}`} items={withRule} />
        {layers}
      </span>
    </div>
  );
}, sameRow);

/** The dot a helper's row carries: working, waiting on a question, failed, or at rest. */
function subState(s: SessionSummary): "running" | "waiting" | "failed" | "idle" {
  if (s.status === "waiting") return "waiting";
  if (s.status === "running" || s.status === "compacting") return "running";
  return s.status === "failed" ? "failed" : "idle";
}

/**
 * A subagent under its unfolded leader: a quieter line one step in from the leader, on a guide line
 * that drops from the leader's slot, with the helper's state as the dot in its own slot. Under a chat
 * inside a project it is two steps in, and the project's line runs on past it while another chat of
 * the project follows (`through`). It opens beside the leader, in the Subagents tab; its full chat is
 * the tab's button and the row's menu. The arrows walk it like any row, and Left goes to the leader.
 */
const SubagentRow = memo(function SubagentRow({ kid, leader, last, nested, through }: { kid: SessionSummary; leader: SessionSummary; last: boolean; nested?: boolean; through?: boolean }) {
  const route = useRoute();
  const here = route.session === leader.id && route.query.get("panel") === "subagents" && route.query.get("sub") === kid.id;
  const state = subState(kid);
  const box = useRef<HTMLDivElement>(null);
  const open = () => navigate(subagentPath(leader.id, kid.id));
  const full = () => navigate(sessionPath(kid.id));
  useContextActions(box, [
    { label: t("side.sub.panel"), icon: "spawn", onSelect: open },
    { label: t("subagents.full"), icon: "expand", onSelect: full },
  ]);
  const onKey = (e: React.KeyboardEvent<HTMLDivElement>) => {
    if (e.target !== e.currentTarget || e.ctrlKey || e.metaKey || e.altKey || e.shiftKey) return;
    if (e.key === "Enter" || e.key === " ") { e.preventDefault(); open(); }
    else if (e.key === "ArrowLeft") { e.preventDefault(); box.current?.parentElement?.querySelector<HTMLElement>(`[data-session="${CSS.escape(leader.id)}"]`)?.focus(); }
  };
  // The tooltip leads with the helper's name: a step deeper than a chat, its title is the one cut first.
  const name = agentName(kid);
  const facts = [state !== "idle" ? stateWord(state) : relTimeLong(kid.last_message_at), kid.model ?? ""].filter(Boolean);
  return (
    <div ref={box} data-subagent={kid.id} data-nav="chat" role="link" tabIndex={0} aria-current={here ? "page" : undefined} aria-label={`${name}, ${facts.join(", ")}`}
      className={`sb-row sb-sub ${here ? "current" : ""} ${last ? "tail" : ""} ${nested ? "nested" : ""} ${nested && through ? "through" : ""}`} title={`${name}\n${kid.model ? `${kid.model} · ` : ""}${kid.id}`} onClick={open} onKeyDown={onKey}
      draggable onDragStart={(e) => startPaneDrag(e, { id: kid.id, title: name })}>
      <span className="sb-gut" aria-hidden><span className={`sub-dot ${state}`} /></span>
      <span className="sb-t">{name}</span>
      {state !== "idle" ? <span className={`sb-word ${state}`}>{stateWord(state)}</span> : <span className="sb-time num">{relTime(kid.last_message_at)}</span>}
    </div>
  );
});

/**
 * A session's commands, for every place that offers them: the desktop row's ⋮ menu and the phone's
 * long-press sheet list the same items and open the same sheets, so a command added here reaches both.
 * `layers` are the sheets the commands open, to be rendered beside whatever shows the items.
 */
export function useSessionCommands(session: SessionSummary, opts: { onProject?: () => void; projectName?: string; chat?: ProjectRef | null; onMadeProject?: () => void } = {}): { items: MenuItem[]; layers: ReactNode; run: { rename: () => void; archive: () => Promise<void>; remove: () => Promise<void> } } {
  const [editing, setEditing] = useState(false);
  const [moving, setMoving] = useState(false);
  const [promoting, setPromoting] = useState(false);
  // Offered beside Move, the other way out of being a lone chat: `chat` is the session's own project
  // while it is still a chat's, passed only for a chat's own row (a fork's row shares the project).
  const makeProject = makeProjectCommand(opts.chat, () => setPromoting(true));
  // A loose chat joins a group by its scratch project, as it is pinned by it; a chat inside a project
  // goes where its project goes, so it is offered only while the chat's project is still its own.
  const moveToGroup = useMoveToGroup(opts.chat?.settings?.ephemeral ? opts.chat.id : null);
  const [title, setTitle] = useState(session.title);
  const [saving, setSaving] = useState(false);
  async function rename() {
    if (!title.trim() || saving) return;
    setSaving(true);
    try {
      await api.patch(`/api/sessions/${session.id}`, { title: title.trim() });
      invalidate("/api/sessions");
      setEditing(false);
    } catch (error) { toast(errorText(error)); }
    finally { setSaving(false); }
  }
  async function remove() {
    if (!(await confirmDialog({ title: t("session.delete.title"), body: t("session.delete.body"), action: t("session.delete.action"), danger: true }))) return;
    try {
      await api.delete(`/api/sessions/${session.id}`);
      invalidate("/api/sessions");
      // Its pane closes: the focus goes to the pane beside it, or, when it was the one chat open, the
      // window goes back to the list.
      closePane(session.id);
    } catch (error) { toast(errorText(error)); }
  }
  async function archive() {
    try {
      await api.patch(`/api/sessions/${session.id}`, { archived: !session.archived });
      invalidate("/api/sessions");
    } catch (error) { toast(errorText(error)); }
  }
  const startRename = () => { setTitle(session.title); setEditing(true); };
  const items: MenuItem[] = [
    { label: t("session.rename"), icon: "pen", onSelect: startRename },
    { label: t("session.project.move"), icon: "folder", onSelect: () => setMoving(true) },
    ...(makeProject ? [makeProject] : []),
    ...(moveToGroup.item ? [moveToGroup.item] : []),
    ...(opts.onProject ? [{ label: t("project.settings.for", { name: opts.projectName ?? session.project }), icon: "settings" as const, onSelect: opts.onProject }] : []),
    { label: t(session.archived ? "agents.restore" : "agents.archive"), icon: "archive", onSelect: () => void archive() },
    { label: t("common.delete"), icon: "trash", danger: true, onSelect: () => void remove() },
  ];
  const layers = <>
    {moving && <MoveSessionSheet sessionId={session.id} current={session.project_id} currentOwn={!!session.workspace_own} onClose={() => setMoving(false)} onMoved={() => invalidate("/api/sessions")} toast={toast} />}
    {moveToGroup.layer}
    {promoting && opts.chat && <MakeProjectSheet project={opts.chat} title={session.title} onClose={() => setPromoting(false)} onMade={opts.onMadeProject} />}
    {editing && <Sheet title={t("session.rename")} onClose={() => setEditing(false)} size="sm">
      <form onSubmit={(event) => { event.preventDefault(); void rename(); }}>
        <input className="field" aria-label={t("session.rename")} autoFocus value={title} maxLength={128} onChange={(event) => setTitle(event.target.value)} />
        <button className="btn primary" type="submit" disabled={saving || !title.trim()}>{t("common.save")}</button>
      </form>
    </Sheet>}
  </>;
  return { items, layers, run: { rename: startRename, archive, remove } };
}

export function useSessionTitles(): Record<string, string> {
  const { data } = useQuery<SessionList>("/api/sessions", { staleMs: 15000 });
  return useMemo(() => Object.fromEntries((data?.sessions ?? []).map((s) => [s.id, s.title])), [data]);
}
